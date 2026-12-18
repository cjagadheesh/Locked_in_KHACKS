"""Writes contracts/retrace-openapi.json: the ReTrace routes of the bank backend, for the frontends.

    python scripts/export_contract.py        (from bank-portal/; rerun after any change to backend/retrace.py or
                                              to ../contracts/openapi.json)

The routes, request bodies and allowed roles come from the running code. Pass-through answers take their schema from
ReTrace's own contract, so nothing is described twice.
"""
import copy
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "contracts" / "retrace-openapi.json"
UPSTREAM = ROOT.parent / "contracts" / "openapi.json"
OTHERS = {"/api/auth/login", "/api/auth/me", "/api/auth/logout", "/api/customer-portal/login",
          "/api/customer-portal/me", "/api/customer-portal/logout", "/api/integration/health", "/api/security/config", "/api/security/csrf", "/api/security/status"}
ERRORS = {"400": "ReTrace cannot do this with these values; detail says why.",
          "401": "Not signed in.", "403": "Signed in, but this role may not do this.",
          "404": "Not found, not this customer's, or the customer has no ReTrace case yet.",
          "409": "Conflict: something changed or was already done. Reload and look again.",
          "422": "The request is not valid.", "429": "Too many requests; retry after the indicated interval.", "502": "ReTrace answered with an error.", "503": "ReTrace is not running."}


def staff_roles(route):
    """The roles in roles(...), read from the route's own dependency. None for customer routes."""
    for dependency in route.dependant.dependencies:
        if dependency.call.__qualname__.startswith("roles."):
            return sorted(dependency.call.__closure__[0].cell_contents)
    return None


def all_routes(routes):
    for route in routes:
        if hasattr(route, "dependant"):
            yield route
        elif getattr(route, "original_router", None) is not None:
            yield from all_routes(route.original_router.routes)


def renamed(node):
    """Upstream schemas are prefixed, so both sides can have a Claim."""
    if isinstance(node, dict):
        return {k: v.replace("/schemas/", "/schemas/ReTrace.") if k == "$ref" else renamed(v) for k, v in node.items()}
    return [renamed(v) for v in node] if isinstance(node, list) else node


def used(node, schemas, found):
    if isinstance(node, dict):
        name = node.get("$ref", "").rpartition("/")[2]
        if name and name not in found:
            found.add(name)
            used(schemas[name], schemas, found)
        for v in node.values():
            used(v, schemas, found)
    elif isinstance(node, list):
        for v in node:
            used(v, schemas, found)
    return found


def build(app, upstream):
    spec, paths = app.openapi(), {}
    schemas = {**spec["components"]["schemas"],
               **{f"ReTrace.{k}": renamed(v) for k, v in upstream["components"]["schemas"].items()}}
    access = {(r.path, m.lower()): staff_roles(r) for r in all_routes(app.routes) for m in r.methods}
    for path, item in spec["paths"].items():
        mine = path.startswith(("/api/retrace/", "/api/customer-portal/retrace/", "/api/loan-reviews", "/api/model-demonstration/")) or path.endswith(("/assessment/retry", "/timeline")) or path.startswith(("/api/evidence", "/api/customer-portal/evidence", "/api/auth/", "/api/customer-portal/mfa/")) or path in ("/api/customer-portal/password", "/api/customer-portal/security", "/api/customer-portal/sessions/revoke")
        if not mine and path not in OTHERS:
            continue
        for method, op in copy.deepcopy(item).items():
            source, adds = op.pop("x-retrace", None), op.pop("x-adds", {})
            if source:
                m, p = source.split()
                ok = renamed(upstream["paths"][p][m.lower()]["responses"]["200"]["content"]["application/json"]["schema"])
                if adds:  # merged, not allOf: ReTrace's schemas allow no other fields
                    item = ok["items"] if ok.get("type") == "array" else ok
                    base = copy.deepcopy(schemas[item["$ref"].rpartition("/")[2]])
                    base["required"] = [*base["required"], *adds]
                    base["properties"] |= {k: {"type": ["string", "null"]} if v == "string|null" else
                                           {"enum": v.split("|")} for k, v in adds.items()}
                    ok = {**ok, "items": base} if ok.get("type") == "array" else base
                op["responses"]["200"]["content"]["application/json"]["schema"] = ok
                if path.endswith("/packet"):
                    op["responses"]["200"]["content"]["text/html"] = {"schema": {
                        "type": "string", "description": "With format=print: the printable page."}}
                op["x-retrace-operation"] = source
            if mine or path=="/api/security/status":
                for status, text in ERRORS.items():
                    op["responses"][status] = {"description": text, "content": {
                        "application/json": {"schema": {"$ref": "#/components/schemas/Error"}}}}
                roles = access[path, method]
                if path.startswith("/api/auth/") and not path.endswith("/login"):
                    roles = roles or ["admin", "officer", "reviewer", "auditor"]
                op["x-roles"] = roles or ["customer"]
                op["security"] = [{"staffSession" if roles else "customerSession": []}]
            if path.endswith("/login"):
                op["security"] = []
                op["x-roles"] = ["public"]
            paths.setdefault(path, {})[method] = op
    schemas["Error"] = {"title": "Error", "type": "object", "required": ["detail"], "properties": {"detail": {
        "description": "A sentence for the user; for 422 usually a list of field problems.",
        "anyOf": [{"type": "string"}, {"type": "array", "items": {"type": "object"}}]}}}
    keep = used(paths, schemas, set())
    return {"openapi": spec["openapi"], "info": {
        "title": "Mintzs bank backend: ReTrace routes", "version": upstream["info"]["version"],
        "description": "For browser writes, first GET /api/security/csrf and send its token as X-CSRF-Token with cookies. "
                       "For the bank and customer frontends. Cookies carry the session; never send a role, a case id "
                       "or a service key. x-roles lists who may call a route. ReTrace.* schemas are ReTrace's own; "
                       "example answers are in contracts/samples/ at the repository root (index.json names the "
                       "ReTrace operation of each). Show effective_outcome, not outcome. Texts have en and ta; ta is "
                       "null until a native speaker has reviewed it. Fraud is not connected."},
        "paths": paths, "components": {"schemas": {k: schemas[k] for k in sorted(keep)}, "securitySchemes": {
            "staffSession": {"type": "apiKey", "in": "cookie", "name": "mintzs_session"},
            "customerSession": {"type": "apiKey", "in": "cookie", "name": "mintzs_customer_session"}}}}


if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["DATABASE_URL"] = f"sqlite:///{tmp}/contract.db"  # importing the backend seeds a database
        from backend.main import app
        spec = build(app, json.loads(UPSTREAM.read_text()))
    OUT.write_text(json.dumps(spec, indent=1, ensure_ascii=False) + "\n")
    routes = [op for item in spec["paths"].values() for op in item.values()]
    print(f"{len(routes)} operations, {len(spec['components']['schemas'])} schemas in {OUT.relative_to(ROOT)}")

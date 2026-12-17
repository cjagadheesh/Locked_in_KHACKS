"""Writes contracts/: OpenAPI, the engine result schema, and sample responses captured from the running API
against a temporary database and key, using the made-up personas in api/seed.py.

    .venv/bin/python scripts/export_contracts.py
"""
import json
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient  # noqa: E402

from api import schemas, seed  # noqa: E402
from api.main import create_app  # noqa: E402
from core.engine import Engine  # noqa: E402
from core.features import CREDIT_FEATURES  # noqa: E402

OUT = ROOT / "contracts"
SAMPLES = OUT / "samples"
CASE = {n: p["case_id"] for n, p in {**seed.CREDIT, **seed.FRAUD}.items()}


def write(path, data):
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")


class Recorder:
    def __init__(self, client):
        self.client, self.index = client, []

    def call(self, name, method, path, role="meera", body=None, expect=200, model=None, **headers):
        """model: the schema of the response body, "[Name]" for a list, None for an error."""
        sent = {**({"X-Demo-User": role} if role else {}), **headers}
        r = self.client.request(method, path, json=body, headers=sent)
        if r.status_code != expect:
            raise SystemExit(f"{name}: expected {expect}, got {r.status_code} {r.text}")
        write(SAMPLES / f"{name}.json", r.json())
        self.index.append({"file": f"{name}.json", "method": method, "path": path, "headers": sent,
                           "request": body, "status": expect, "model": model})
        return r.json()


def decisions(rec, name, user):
    inbox = rec.call(name, "GET", f"/cases/{CASE[user]}/inbox", user, model="Inbox")
    return {d["decision_type"]: d for d in inbox["decisions"]}, inbox["alerts"]


def review(rec, prefix, contest_id, verdict="accept"):
    seen = rec.call(f"{prefix}_verification", "GET", f"/contests/{contest_id}/verification", "reviewer",
                    model="Verification")
    body = {"verdict": verdict, "rationale": "Checked against the lender file.",
            "confirmation_ref": "LENDER-2041" if verdict == "accept" else None}
    return rec.call(f"{prefix}_verdict", "POST", f"/contests/{contest_id}/verdict", "reviewer", body,
                    model="Contest", **{"If-Match": str(seen["version"])})


def capture(rec):
    rec.call("cases", "GET", "/cases", "officer", model="[CaseSummary]")
    rec.call("issuer_key", "GET", "/keys/issuer", None, model="IssuerKey")
    rec.call("health", "GET", "/health/scorer", None, model="Health")

    meera, alerts = decisions(rec, "inbox_meera", "meera")
    ravi, _ = decisions(rec, "inbox_ravi_models_disagree", "ravi")
    arjun, _ = decisions(rec, "inbox_arjun_fraud_hold", "arjun")
    for kind, header in meera.items():
        rec.call(f"statement_{kind}", "GET", f"/statements/{header['decision_id']}", model="Statement")
    rec.call("statement_credit_models_disagree", "GET", f"/statements/{ravi['credit']['decision_id']}", "ravi",
             model="Statement")
    rec.call("statement_fraud", "GET", f"/statements/{arjun['fraud']['decision_id']}", "arjun", model="Statement")
    credit = meera["credit"]["decision_id"]
    rec.call("lineage", "GET", f"/statements/{credit}/lineage/{CREDIT_FEATURES[0]}", model="YourData")
    rec.call("checks", "GET", f"/statements/{credit}/checks", model="Checks")
    rec.call("alert", "GET", f"/alerts/{alerts[0]['alert_id']}", model="Alert")
    rec.call("verify", "GET", f"/verify/{meera['credit']['verify_code']}", None, model="VerifyResult")

    months = json.loads((SAMPLES / "statement_credit.json").read_text())["your_data"]["records"]
    body = {"attributes": {"sex": "non-binary", "age": 34}, "credit": {
        "account_id": "CA00001", "credit_limit": 80000,
        "records": [{k: r[k] for k in ("month", "status", "bill", "paid", "version")} for r in months]}}
    case = rec.call("case_import", "POST", "/cases", "admin", body, model="CaseImported",
                    **{"Idempotency-Key": "portal-CA00001"})["case_id"]
    rec.call("case_records", "GET", f"/cases/{case}/records", "auditor", model="CaseRecords")
    rec.call("error_auditor_read_only", "POST", f"/cases/{case}/decide", "auditor", {"types": ["credit"]}, expect=403)

    ask = {"tool": "explain_decision", "decision_type": "credit", "args": {"month": None}}
    rec.call("assistant_answer", "POST", "/assistant/ask", body={"chip": ask}, model="Answer")
    rec.call("assistant_planted_error_blocked", "POST", "/assistant/ask", body={"chip": ask, "plant_error": True},
             model="Answer")
    rec.call("assistant_readonly", "POST", "/assistant/ask", body={"question": "Delete this record"}, model="Answer")
    rec.call("health_assistant", "GET", "/health/assistant", None, model="AssistantHealth")

    rec.call("error_no_user", "GET", f"/statements/{credit}", None, expect=401)
    rec.call("error_reviewer_blind", "GET", f"/statements/{credit}", "reviewer", expect=403)
    rec.call("error_not_your_case", "GET", f"/statements/{credit}", "ravi", expect=404)

    recs = meera["recs"]["decision_id"]
    first = json.loads((SAMPLES / "statement_recs.json").read_text())["why"]["actions"][0]["id"]
    rec.call("recommendation_feedback", "POST", f"/recommendations/{recs}:{first}/feedback",
             body={"reason_code": "not_affordable"}, model="[Action]")

    record = json.loads((SAMPLES / "statement_credit.json").read_text())["your_data"]["records"][-1]
    body = {"decision_id": credit, "type": "record_dispute", "target_id": record["record_id"],
            "target_version": record["version"], "claim": {"field": "status", "value": -1},
            "evidence_refs": [], "from_alert_id": alerts[0]["alert_id"]}
    rec.call("error_stale_version", "POST", "/contests", body={**body, "target_version": 9}, expect=409,
             **{"Idempotency-Key": "sample-stale"})
    cid = rec.call("contest_create", "POST", "/contests", body=body, model="Contest",
                   **{"Idempotency-Key": "sample-1"})["contest_id"]
    rec.call("contest_preview", "POST", f"/contests/{cid}/preview", model="Proof")
    rec.call("contest_queue", "GET", "/contests", "reviewer", model="[QueueItem]")
    review(rec, "contest_needs_evidence", cid, "request_evidence")
    rec.call("contest_evidence", "POST", f"/contests/{cid}/evidence", body={"reference": "bank-slip-0917"},
             model="Contest")
    accepted = review(rec, "contest", cid)
    rec.call("contest_impact", "GET", f"/contests/{cid}/impact", "reviewer", model="Impact")
    done = rec.call("contest_commit", "POST", f"/contests/{cid}/commit", "reviewer", model="CommitResult",
                    **{"If-Match": str(accepted["version"])})
    rec.call("compare", "GET", f"/compare?old={credit}&new={done['new_decision_ids'][0]}", model="Compare")
    rec.call("contest_packet", "GET", f"/contests/{cid}/packet", model="Packet")
    rec.call("contest_status", "GET", f"/contests/{cid}", model="Contest")
    decisions(rec, "inbox_meera_after_correction", "meera")

    hold = arjun["fraud"]["decision_id"]
    body = {"decision_id": hold, "type": "identity_claim", "target_id": hold, "target_version": 1,
            "claim": None, "evidence_refs": ["otp-4821"], "from_alert_id": None}
    fid = rec.call("release_create", "POST", "/contests", "arjun", body, model="Contest",
                   **{"Idempotency-Key": "sample-2"})["contest_id"]
    accepted = review(rec, "release", fid)
    rec.call("release_impact", "GET", f"/contests/{fid}/impact", "reviewer", model="Impact")
    rec.call("release_commit", "POST", f"/contests/{fid}/commit", "reviewer", model="CommitResult",
             **{"If-Match": str(accepted["version"])})
    released, _ = decisions(rec, "inbox_arjun_released", "arjun")
    rec.call("verify_human_release", "GET", f"/verify/{released['fraud']['human_action']['verify_code']}", None,
             model="VerifyResult")

    rec.call("officer_queue", "GET", "/officer/queue", "officer", model="[OfficerQueueItem]")
    body = {"action": "confirm", "reason": "Reviewed the file; the decision stands."}
    rec.call("officer_action", "POST", f"/decisions/{ravi['credit']['decision_id']}/officer-action", "officer",
             body, model="Header")


def main():
    shutil.rmtree(SAMPLES, ignore_errors=True)
    SAMPLES.mkdir(parents=True)
    with tempfile.TemporaryDirectory() as tmp:
        app = create_app(f"{tmp}/sample.db", f"{tmp}/keys", Engine(), api_key=None)
        rec = Recorder(TestClient(app))
        capture(rec)
        write(OUT / "openapi.json", app.openapi())
    write(OUT / "decision-result.schema.json", schemas.DecisionResult.model_json_schema())
    write(SAMPLES / "index.json", rec.index)
    print(f"{len(rec.index)} samples in {SAMPLES.relative_to(ROOT)}")


if __name__ == "__main__":
    main()

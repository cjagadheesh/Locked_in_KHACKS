"""The whole workflow with both backends running as real processes, over HTTP, with the real models.

Needs ReTrace's own environment (../.venv by default, or RETRACE_PYTHON); skipped without it. Databases and the
signing key are temporary, so nothing in the project is touched.
"""
import os
import secrets
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[2]
PYTHON = Path(os.environ.get("RETRACE_PYTHON", ROOT / ".venv" / "bin" / "python"))
pytestmark = pytest.mark.skipif(not PYTHON.exists(), reason="ReTrace's environment is not installed")
KEY = secrets.token_hex(24)


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Server:
    def __init__(self, python, app, cwd, log, ready, env):
        self.port, self.log = free_port(), log
        self.url, self.ready = f"http://127.0.0.1:{self.port}", ready
        self.args = [str(python), "-m", "uvicorn", app, "--host", "127.0.0.1", "--port", str(self.port)]
        self.cwd, self.env = cwd, {**{k: v for k, v in os.environ.items() if not k.startswith("RETRACE_")}, **env}

    def start(self):
        self.process = subprocess.Popen(self.args, cwd=self.cwd, env=self.env, stdout=self.log.open("a"),
                                        stderr=subprocess.STDOUT)
        for _ in range(240):
            try:
                httpx.get(self.url + self.ready, timeout=5)
                return self
            except httpx.HTTPError:
                assert self.process.poll() is None, self.log.read_text()[-3000:]
                time.sleep(0.25)
        raise AssertionError("did not start: " + self.log.read_text()[-3000:])

    def stop(self):
        self.process.terminate()
        self.process.wait(20)


@pytest.fixture(scope="module")
def servers(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("live")
    retrace = Server(PYTHON, "api.main:app", ROOT, tmp / "retrace.log", "/keys/issuer", {
        "RETRACE_API_KEY": KEY, "RETRACE_DB": str(tmp / "retrace.db"), "RETRACE_KEY_DIR": str(tmp / "keys")})
    portal = Server(sys.executable, "backend.main:app", ROOT / "bank-portal", tmp / "portal.log", "/openapi.json", {
        "DATABASE_URL": f"sqlite:///{tmp / 'mintzs.db'}", "RETRACE_BASE_URL": retrace.url, "RETRACE_API_KEY": KEY})
    started = []
    try:
        for s in (retrace, portal):
            started.append(s.start())
        yield retrace, portal
    finally:
        for s in started:
            s.stop()


class Browser:
    """Keeps every response so the test can check what was ever shown."""
    seen = []

    def __init__(self, portal, name, path, body):
        self.http, self.name = httpx.Client(base_url=portal.url, timeout=60), name
        assert self.http.post(path, json=body).status_code == 200

    def __call__(self, method, path, body=None, status=200):
        r = self.http.request(method, path, json=body)
        Browser.seen.append((self.name, path, r.text + str(r.headers)))
        assert r.status_code == status, (self.name, method, path, r.status_code, r.text[:400])
        return r.json() if "json" in r.headers["content-type"] else r.text


def employee(portal, user):
    return Browser(portal, user, "/api/auth/login", {"username": user, "password": "MintzsDemo123!"})


def customer(portal, cid):
    return Browser(portal, cid, "/api/customer-portal/login",
                   {"username": "customer", "customer_id": cid, "password": "MintzsCustomer123!"})


MINE, STAFF = "/api/customer-portal/retrace", "/api/retrace"


def by_type(inbox):
    return {d["decision_type"]: d for d in inbox["decisions"]}


def test_whole_workflow(servers):
    retrace, portal = servers
    admin, officer, reviewer, auditor = (employee(portal, u) for u in ("admin", "officer", "reviewer", "auditor"))
    me, other = customer(portal, "MZ0021"), customer(portal, "MZ0022")

    # ReTrace itself answers nobody but the bank
    assert httpx.get(retrace.url + "/cases", headers={"X-Demo-User": "officer"}).status_code == 401
    assert officer("GET", "/api/integration/health")["status"] == "ReTrace connected"

    # import and real scoring
    me("GET", f"{MINE}/inbox", status=404)
    for cid in ("MZ0021", "MZ0022"):
        assert admin("POST", f"{STAFF}/customers/{cid}/import", {"consent": True})["created"]
    before = by_type(me("GET", f"{MINE}/inbox"))
    assert set(before) == {"credit", "risk", "recs"}
    assert by_type(officer("GET", f"{STAFF}/customers/MZ0021/inbox")) == before
    credit = me("GET", f"{MINE}/decisions/{before['credit']['decision_id']}")
    why = credit["why"]
    assert abs(why["start_points"] + sum(b["points"] for b in why["bars"]) - why["total_points"]) < 1e-6
    bank = {r["month"]: r for r in me("GET", "/api/customer-portal/history")}
    for r in credit["your_data"]["records"]:
        b = bank[r["month"]]
        assert (r["status"], r["bill"], r["paid"], r["version"]) == (
            b["repayment_status"], b["bill"], b["payment"], b["version"])
    assert me("GET", f"{MINE}/decisions/{before['risk']['decision_id']}")["why"]["risk"]["el"] > 0
    assert me("GET", f"{MINE}/decisions/{before['recs']['decision_id']}")["why"]["actions"]
    assert me("GET", f"{MINE}/verify/{before['credit']['verify_code']}")["replay"]["ok"]

    # another customer sees none of it
    old = before["credit"]["decision_id"]
    other("GET", f"{MINE}/decisions/{old}", status=404)
    other("GET", f"{MINE}/verify/{before['credit']['verify_code']}", status=404)

    # the customer disputes one month
    target = next(r for r in credit["your_data"]["records"] if r["month"] == "2026-10")
    assert target["status"] == 2
    body = {"request_id": "dispute-0001", "decision_id": old, "type": "record_dispute",
            "target_id": target["record_id"], "target_version": target["version"],
            "claim": {"field": "status", "value": 0}, "evidence_refs": ["bank-slip-1020"]}
    other("POST", f"{MINE}/disputes", body, status=404)
    dispute = me("POST", f"{MINE}/disputes", body)["contest_id"]
    assert me("POST", f"{MINE}/disputes", body)["contest_id"] == dispute
    other("GET", f"{MINE}/disputes/{dispute}", status=404)
    promised = me("POST", f"{MINE}/disputes/{dispute}/preview")["credit"]
    assert promised["new_total_points"] < promised["old_total_points"]

    # the reviewer decides on facts only
    start = len(Browser.seen)
    assert [d["contest_id"] for d in reviewer("GET", f"{STAFF}/disputes")] == [dispute]
    facts = reviewer("GET", f"{STAFF}/disputes/{dispute}/verification")
    assert (facts["recorded_value"], facts["claimed_value"]) == (2, 0)
    for path in (f"/decisions/{old}", "/customers/MZ0021/inbox", f"/disputes/{dispute}", "/officer/queue",
                 f"/verify/{before['credit']['verify_code']}", f"/disputes/{dispute}/packet", "/cases",
                 f"/disputes/{dispute}/impact", f"/compare?old={old}&new={old}"):
        reviewer("GET", STAFF + path, status=403)
    shown = " ".join(t.lower() for name, _, t in Browser.seen[start:] if name == "reviewer")
    for word in ("outcome\"", "points\"", "probability", "reasons", "effective_", "alert\"", "approve", "mz0021",
                 "ca00021", f'"{before["credit"]["outcome"].lower()}"'):
        assert word not in shown, word
    officer("POST", f"{STAFF}/disputes/{dispute}/commit", {"version": facts["version"]}, status=403)
    accepted = reviewer("POST", f"{STAFF}/disputes/{dispute}/verdict", {
        "version": facts["version"], "verdict": "accept", "rationale": "The slip matches the ledger.",
        "confirmation_ref": "LEDGER-77"})
    assert accepted["status"] == "Accepted" and accepted["from_alert_id"] is None
    reviewer("POST", f"{STAFF}/disputes/{dispute}/commit", {"version": 1}, status=409)
    done = reviewer("POST", f"{STAFF}/disputes/{dispute}/commit", {"version": accepted["version"]})
    assert done["bank_records"] == "synchronized" and len(done["new_decision_ids"]) == 3

    # new decisions, and the same corrected record on both sides
    after = by_type(me("GET", f"{MINE}/inbox"))
    assert {d["decision_id"] for d in after.values()} == set(done["new_decision_ids"])
    new = after["credit"]["decision_id"]
    compare = me("GET", f"{MINE}/compare?old={old}&new={new}")
    assert compare["proof"]["credit"] == promised and compare["receipt"]["signature"]
    bank = {r["month"]: r for r in me("GET", "/api/customer-portal/history")}
    assert (bank["2026-10"]["repayment_status"], bank["2026-10"]["version"], bank["2026-10"]["source"]) == (
        0, 2, "ReTrace dispute")
    kept = admin("GET", f"/api/records/{bank['2026-10']['id']}/versions")
    assert [(v["version"], v["repayment_status"]) for v in kept] == [(1, 2), (2, 0)]
    for r in me("GET", f"{MINE}/decisions/{new}")["your_data"]["records"]:
        b = bank[r["month"]]
        assert (r["status"], r["bill"], r["paid"], r["version"]) == (
            b["repayment_status"], b["bill"], b["payment"], b["version"])
    assert {r["customer_id"]: r["records"] for r in auditor("GET", f"{STAFF}/cases")} == {
        "MZ0021": "synchronized", "MZ0022": "synchronized"}
    admin("POST", f"/api/records/{bank['2026-10']['id']}/corrections", {
        "bill": 1, "payment": 1, "repayment_status": 0, "reason": "Direct edit"}, status=409)

    # officer: queue, rescoring, an action, and a tier review asked for by the customer
    queue = [q for q in officer("GET", f"{STAFF}/officer/queue") if q["customer_id"] == "MZ0022"]
    assert queue and {q["decision_type"] for q in queue} <= {"credit", "risk"}
    item = queue[0]
    auditor("POST", f"{STAFF}/decisions/{item['decision_id']}/action", {"action": "confirm", "reason": "no"}, status=403)
    acted = officer("POST", f"{STAFF}/decisions/{item['decision_id']}/action",
                    {"action": "confirm", "reason": "Checked the file"})
    assert acted["kind"] == "human" and acted["outcome"].startswith("Confirmed")
    shown = by_type(other("GET", f"{MINE}/inbox"))[item["decision_type"]]
    assert shown["effective_outcome"] == acted["outcome"] and not shown["pending_human"]
    risk = after["risk"]["decision_id"]
    me("POST", f"{MINE}/disputes", {"request_id": "tier-00001", "decision_id": risk, "type": "tier_review",
                                    "target_id": risk, "target_version": 1})
    assert any(q["decision_id"] == risk for q in officer("GET", f"{STAFF}/officer/queue"))
    assert officer("POST", f"{STAFF}/decisions/{risk}/action",
                   {"action": "tier_review", "reason": "Looked at it again"})["outcome"].startswith("Tier reviewed")
    assert len(officer("POST", f"{STAFF}/customers/MZ0022/decide", {"types": ["credit", "risk", "recs"]})) == 3
    officer("POST", f"{STAFF}/customers/MZ0022/decide", {"types": ["fraud"]}, status=422)

    # proof documents
    packet = auditor("GET", f"{STAFF}/disputes/{dispute}/packet")
    assert packet["packet_signature"] and len(packet["cdrs"]) >= 2
    assert "<html" in me("GET", f"{MINE}/disputes/{dispute}/packet?format=print").lower()

    # ReTrace goes away and comes back
    retrace.stop()
    me("GET", f"{MINE}/inbox", status=503)
    assert me("GET", "/api/customer-portal/me")["id"] == "MZ0021"       # banking still works
    assert officer("GET", "/api/integration/health")["status"] == "ReTrace not connected"
    admin("POST", f"{STAFF}/customers/MZ0023/import", {"consent": True}, status=503)
    retrace.start()
    assert by_type(me("GET", f"{MINE}/inbox"))["credit"]["decision_id"] == new
    assert me("GET", f"{MINE}/verify/{after['credit']['verify_code']}")["chain"]["ok"]
    assert admin("POST", f"{STAFF}/customers/MZ0023/import", {"consent": True})["created"]

    # the service key was never shown or logged, nor did the customer's identity leave the bank
    assert not any(KEY in text for _, _, text in Browser.seen)
    assert KEY not in retrace.log.read_text() + portal.log.read_text()
    data = b"".join(p.read_bytes() for p in Path(retrace.env["RETRACE_DB"]).parent.glob("retrace.db*"))
    profile = admin("GET", "/api/customers/MZ0021")
    for private in (profile["name"], profile["pan"], profile["email"], profile["mobile"], "MZ0021", "CA00021"):
        assert private.encode() not in data, private


def test_every_seeded_customer_can_be_imported(servers):
    _, portal = servers
    admin, outcomes = employee(portal, "admin"), {}
    for i in range(1, 51):
        admin("POST", f"{STAFF}/customers/MZ{i:04}/import", {"consent": True})
        credit = by_type(admin("GET", f"{STAFF}/customers/MZ{i:04}/inbox"))["credit"]
        assert credit["signature_valid"]
        outcomes[credit["outcome"]] = outcomes.get(credit["outcome"], 0) + 1
    print(outcomes)
    assert sum(outcomes.values()) == 50 and set(outcomes) <= {"Approve", "Review", "Decline"}

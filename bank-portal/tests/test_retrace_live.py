"""The whole workflow with both backends running, over HTTP, with the real models. See live.py."""
import subprocess
import sys
from pathlib import Path

import httpx
from live import KEY, MINE, STAFF, Browser, by_type, customer, employee, needs_retrace, servers  # noqa: F401

pytestmark = needs_retrace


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
    verdict = {"version": facts["version"], "verdict": "accept", "rationale": "The slip matches the ledger."}
    reviewer("POST", f"{STAFF}/disputes/{dispute}/verdict", {**verdict, "confirmation_ref": "LEDGER-77"}, status=409)
    subprocess.run([sys.executable, "-c", "from backend.main import Evidence, SessionLocal\n"
                    "with SessionLocal() as db:\n db.add(Evidence(customer_id='MZ0021', correct_value='0', description="
                    "'Simulated independent statement for account CA00021, 2026-10, repayment_status. "
                    "Original bank value: 2. '))\n db.commit()"],
                   cwd=portal.cwd, env=portal.env, check=True, capture_output=True)
    (shown,) = reviewer("GET", f"{STAFF}/disputes/{dispute}/bank-evidence")["statements"]
    accepted = reviewer("POST", f"{STAFF}/disputes/{dispute}/verdict", {**verdict, "confirmation_ref": shown["reference"]})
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
    for outcome in ("Banana", item["outcome"]):     # it would be signed and shown to the customer as sent
        officer("POST", f"{STAFF}/decisions/{item['decision_id']}/action",
                {"action": "override", "outcome": outcome, "reason": "Checked the file"}, status=400)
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

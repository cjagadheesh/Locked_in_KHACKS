"""The five demo customers (backend/demo_customers.py) scored by the real models, and every P0 feature that a person,
reviewer or officer uses, walked through the bank backend. See live.py."""
import re
import subprocess
import sys

import pytest
from live import KEY, MINE, STAFF, Browser, by_type, customer, employee, needs_retrace, servers  # noqa: F401

from backend.demo_customers import CUSTOMERS

pytestmark = needs_retrace


@pytest.fixture(scope="module")
def bank(servers):
    _, portal = servers
    for _ in range(2):  # safe to repeat, also while the backend is running
        subprocess.run([sys.executable, "-m", "backend.demo_customers"], cwd=portal.cwd, env=portal.env, check=True,
                       capture_output=True)
    admin = employee(portal, "admin")
    for cid in CUSTOMERS:
        admin("POST", f"{STAFF}/customers/{cid}/import", {"consent": True})
    return portal


def outcomes(who):
    return {k: d["effective_outcome"] for k, d in by_type(who("GET", f"{MINE}/inbox")).items()}


def statement(who, kind):
    return who("GET", f"{MINE}/decisions/{by_type(who('GET', f'{MINE}/inbox'))[kind]['decision_id']}")


def dispute(who, cid, alert=None):
    """What the customer claims is what the bank's own statement shows."""
    month, true = CUSTOMERS[cid]["evidence"]
    s = statement(who, "credit")
    record = next(r for r in s["your_data"]["records"] if r["month"] == month)
    return who("POST", f"{MINE}/disputes", {
        "request_id": f"demo-{cid}", "decision_id": s["header"]["decision_id"], "type": "record_dispute",
        "target_id": record["record_id"], "target_version": record["version"],
        "claim": {"field": "status", "value": true}, "evidence_refs": ["receipt-2231"],
        "from_alert_id": alert})["contest_id"], s["header"]["decision_id"]


def review(portal, cid, contest, forbidden):
    """The reviewer works from the bank's evidence alone. Returns the commit answer."""
    reviewer, start = employee(portal, "reviewer"), len(Browser.seen)
    assert contest in [d["contest_id"] for d in reviewer("GET", f"{STAFF}/disputes")]
    facts = reviewer("GET", f"{STAFF}/disputes/{contest}/verification")
    evidence = reviewer("GET", f"{STAFF}/disputes/{contest}/bank-evidence")
    (shown,) = evidence["statements"]
    assert shown["shows"] == facts["claimed_value"] != facts["recorded_value"]
    text = " ".join(t for who, _, t in Browser.seen[start:] if who == "reviewer").lower()
    for word in ['"outcome', "points", "probability", "reasons", "alert", "impact", "second_opinion", "credit_limit",
                 *forbidden]:
        assert word.lower() not in text, word
    done = reviewer("POST", f"{STAFF}/disputes/{contest}/verdict", {
        "version": facts["version"], "verdict": "accept", "rationale": "The bank's statement shows the claimed value.",
        "confirmation_ref": shown["reference"]})
    assert reviewer("GET", f"{STAFF}/disputes/{contest}/impact")["proof"]
    out = reviewer("POST", f"{STAFF}/disputes/{contest}/commit", {"version": done["version"]})
    assert out["bank_records"] == "synchronized"
    reviewer("GET", f"{STAFF}/disputes/{contest}/bank-evidence", status=409)
    return out


def private(cid):
    c = CUSTOMERS[cid]
    return [cid, c["name"], c["dob"], f"CA0{cid[2:]}", f"MZDEM{cid[2:]}", f"demo{cid[2:]}"]


def proof(who, old, out):
    new = next(i for i in out["new_decision_ids"] if i == by_type(who("GET", f"{MINE}/inbox"))["credit"]["decision_id"])
    compare = who("GET", f"{MINE}/compare?old={old}&new={new}")
    assert compare["receipt"]["signature"]
    return compare["proof"]


def test_proactive_alert(bank):
    """MZ9001: the alert comes first, says what would change, and fills in the dispute."""
    me = customer(bank, "MZ9001")
    inbox = me("GET", f"{MINE}/inbox")
    (alert,) = inbox["alerts"]
    assert alert["alert_class"] == "material" and alert["month"] == "2026-10" and alert["status"] == "open"
    would = {e["decision_type"]: (e["old_outcome"], e["new_outcome"]) for e in alert["effects"]}
    assert would["credit"] == ("Review", "Approve")
    assert me("GET", f"{MINE}/alerts/{alert['alert_id']}") == alert
    assert employee(bank, "officer")("GET", f"{STAFF}/alerts/{alert['alert_id']}") == alert
    employee(bank, "reviewer")("GET", f"{STAFF}/alerts/{alert['alert_id']}", status=403)
    customer(bank, "MZ9004")("GET", f"{MINE}/alerts/{alert['alert_id']}", status=404)
    contest, old = dispute(me, "MZ9001", alert["alert_id"])
    out = review(bank, "MZ9001", contest, private("MZ9001"))
    shown = proof(me, old, out)
    assert shown["credit"]["new_outcome"] == "Approve"
    # the reviewer may see the effect now that the verdict is theirs; the receipt, which names the alert, stays hidden
    new = by_type(me("GET", f"{MINE}/inbox"))["credit"]["decision_id"]
    seen = employee(bank, "reviewer")("GET", f"{STAFF}/compare?old={old}&new={new}")
    assert seen["proof"] == shown and seen["receipt"] is None
    assert outcomes(me)["credit"] == "Approve" and me("GET", f"{MINE}/inbox")["alerts"] == []


def test_decline_to_approve(bank):
    """MZ9002: one wrong month decides everything; both models agree before and after."""
    me = customer(bank, "MZ9002")
    actions = {a["id"]: a for a in statement(me, "recs")["why"]["actions"]}
    assert actions["A1"]["estimated_points_change"] < -2 and len(actions["A1"]["scenario"]) == 3
    assert actions["A5"]["estimated_points_change"] is None
    before = statement(me, "credit")
    assert before["header"]["outcome"] == "Decline" and before["checks"]["second_opinion"]["robust"]
    assert before["header"]["pending_human"]        # a Decline is never final without an officer
    contest, old = dispute(me, "MZ9002")
    promised = me("POST", f"{MINE}/disputes/{contest}/preview")
    out = review(bank, "MZ9002", contest, private("MZ9002"))
    shown = proof(me, old, out)
    assert shown == promised
    assert (shown["credit"]["old_outcome"], shown["credit"]["new_outcome"]) == ("Decline", "Approve")
    assert shown["risk"]["new"]["el"] < shown["risk"]["old"]["el"] and shown["recs"]["old"] != shown["recs"]["new"]
    after = statement(me, "credit")
    assert after["checks"]["second_opinion"]["robust"] and not after["header"]["pending_human"]
    assert me("GET", f"{MINE}/decisions/{old}")["header"]["outcome"] == "Decline"   # the original is kept


def test_models_disagree(bank):
    """MZ9003: the EBM approves, XGBoost would not, so it goes to an officer. Nothing to correct."""
    me, officer = customer(bank, "MZ9003"), employee(bank, "officer")
    assert me("GET", f"{MINE}/inbox")["alerts"] == []
    s = statement(me, "credit")
    second = s["checks"]["second_opinion"]
    assert s["header"]["outcome"] == "Approve" and second["band"] == "Review" and not second["robust"]
    assert s["header"]["pending_human"] and second["group_differences"] and second["probability"] is None
    (item,) = [q for q in officer("GET", f"{STAFF}/officer/queue")
               if q["customer_id"] == "MZ9003" and q["decision_type"] == "credit"]
    assert item["reasons"] == ["models_disagree"]
    officer("POST", f"{STAFF}/decisions/{item['decision_id']}/action", {"action": "confirm", "reason": "File checked"})
    assert outcomes(me)["credit"] == "Confirmed: Approve"


def test_correction_without_a_new_outcome(bank):
    """MZ9004: the record was wrong, the points fall, and every outcome stays."""
    me = customer(bank, "MZ9004")
    before = outcomes(me)
    contest, old = dispute(me, "MZ9004")
    shown = proof(me, old, review(bank, "MZ9004", contest, private("MZ9004")))
    assert outcomes(me) == before
    assert shown["credit"]["old_outcome"] == shown["credit"]["new_outcome"]
    assert shown["credit"]["new_total_points"] < shown["credit"]["old_total_points"] - 2
    assert shown["risk"]["old"]["tier"] == shown["risk"]["new"]["tier"]
    assert customer(bank, "MZ9004")("GET", "/api/customer-portal/history")[-1]["repayment_status"] == 0


def test_ask_retrace(bank):
    """Without a language model: chips answer, free text falls back, a planted error is blocked."""
    me = customer(bank, "MZ9003")
    assert me("GET", f"{MINE}/assistant")["reachable"] is False
    first = me("POST", f"{MINE}/ask", {"question": "Why was I approved?"})
    assert first["tier"] == 3 and first["chips"]
    for chip in first["chips"]:
        answer = me("POST", f"{MINE}/ask", {"chip": {k: chip[k] for k in ("tool", "decision_type", "args")}})
        assert answer["drawer"]["fill_check"]["ok"] and answer["sentences"], chip["tool"]
    blocked = me("POST", f"{MINE}/ask", {"plant_error": True, "chip": {
        "tool": "explain_decision", "decision_type": "credit", "args": {}}})
    assert blocked["drawer"]["fill_check"]["ok"] is False
    me("POST", f"{MINE}/ask", {}, status=400)
    me("POST", f"{MINE}/ask", {"chip": {"tool": "delete", "decision_type": "credit"}}, status=422)


def test_remaining_p0_features(bank):
    """Suggestions, lineage, rejected and more-evidence disputes, proof documents, verification."""
    portal, me, auditor = bank, customer(bank, "MZ0032"), employee(bank, "auditor")
    employee(bank, "admin")("POST", f"{STAFF}/customers/MZ0032/import", {"consent": True})
    s = statement(me, "credit")
    assert s["checks"]["bias"] and s["checks"]["model_card"] and s["contest"]["paths"]
    assert all("credit" in r["used_by"] for r in s["your_data"]["records"])
    decision, term = s["header"]["decision_id"], "max_delay_6m"
    assert me("GET", f"{MINE}/decisions/{decision}/lineage/{term}")["records"]
    assert auditor("GET", f"{STAFF}/decisions/{decision}/lineage/{term}")["records"]
    assert auditor("GET", f"{STAFF}/decisions/{decision}") == s
    assert {x["status"] for x in employee(portal, "admin")("POST", f"{STAFF}/sync")} == {"synchronized"}

    recs = statement(me, "recs")
    actions = recs["why"]["actions"]
    if actions:
        left = me("POST", f"{MINE}/decisions/{recs['header']['decision_id']}/recommendations/{actions[0]['id']}/feedback",
                  {"reason_code": "not_affordable"})
        assert actions[0]["id"] not in [a["id"] for a in left]

    # evidence asked for, then a rejection: nothing changes and the person can read why
    record = s["your_data"]["records"][-1]
    contest = me("POST", f"{MINE}/disputes", {
        "request_id": "appeal-0001", "decision_id": decision, "type": "record_dispute", "target_id": record["record_id"],
        "target_version": record["version"], "claim": {"field": "paid", "value": record["paid"] + 900}})["contest_id"]
    reviewer = employee(portal, "reviewer")
    facts = reviewer("GET", f"{STAFF}/disputes/{contest}/verification")
    assert reviewer("GET", f"{STAFF}/disputes/{contest}/bank-evidence")["statements"] == []
    asked = reviewer("POST", f"{STAFF}/disputes/{contest}/verdict", {
        "version": facts["version"], "verdict": "request_evidence", "rationale": "Please add the receipt."})
    assert asked["status"] == "NeedsEvidence"
    again = me("POST", f"{MINE}/disputes/{contest}/evidence", {"reference": "receipt-0099"})
    rejected = reviewer("POST", f"{STAFF}/disputes/{contest}/verdict", {
        "version": again["version"], "verdict": "reject", "rationale": "The ledger shows the recorded amount."})
    assert rejected["status"] == "Rejected"
    assert me("GET", f"{MINE}/disputes/{contest}")["rationale"] == "The ledger shows the recorded amount."
    assert auditor("GET", f"{STAFF}/disputes/{contest}")["status"] == "Rejected"
    assert statement(me, "credit")["header"]["decision_id"] == decision

    packet = me("GET", f"{MINE}/disputes/{contest}/packet")
    assert packet["packet_signature"] and [e["type"] for e in packet["events"]][0] == "submitted"
    assert "<html" in me("GET", f"{MINE}/disputes/{contest}/packet?format=print").lower()
    assert "<html" in auditor("GET", f"{STAFF}/disputes/{contest}/packet?format=print").lower()

    code = s["header"]["verify_code"]
    key = me("GET", f"{MINE}/issuer-key")
    assert auditor("GET", f"{STAFF}/issuer-key") == key
    for check in (me("GET", f"{MINE}/verify/{code}"), auditor("GET", f"{STAFF}/verify/{code}")):
        assert check["signature"]["ok"] and check["chain"]["ok"] and check["replay"]["ok"]
        assert check["cdr"]["issuer_key_fp"] == key["fingerprint"]


def test_dismissing_an_alert(bank, servers):
    """A fifth customer, only for this test, with the same pattern as MZ9001."""
    admin = employee(bank, "admin")
    subprocess.run([sys.executable, "-c", "from backend import demo_customers as d\n"
                    "with d.SessionLocal() as db:\n d.add(db, 'MZ9101', d.CUSTOMERS['MZ9001'])\n db.commit()"],
                   cwd=bank.cwd, env=bank.env, check=True, capture_output=True)
    admin("POST", f"{STAFF}/customers/MZ9101/import", {"consent": True})
    me = customer(bank, "MZ9101")
    before = me("GET", f"{MINE}/inbox")
    gone = me("POST", f"{MINE}/alerts/{before['alerts'][0]['alert_id']}/dismiss", {"reason_code": "other"})
    after = me("GET", f"{MINE}/inbox")
    assert gone["status"] == "dismissed" and after["alerts"] == [] and by_type(after).keys() == by_type(before).keys()
    assert {d["decision_id"] for d in after["decisions"]} == {d["decision_id"] for d in before["decisions"]}
    assert not any(KEY in text for _, _, text in Browser.seen)
    assert not re.search("MZ9|Varma", servers[0].log.read_text())


def test_identity_application_release(bank):
    me, reviewer = customer(bank, "MZ9005"), employee(bank, "reviewer")
    initial = statement(me, "fraud")
    assert initial["header"]["outcome"] == "Hold"
    assert initial["checks"]["bias"][0]["attribute"] == "age"
    key = initial["header"]["decision_id"]
    dispute = me("POST", MINE + "/disputes", {
        "type": "identity_claim", "request_id": "identity-claim-01", "decision_id": key,
        "target_id": key, "target_version": 1, "evidence_refs": ["branch-slip-1"]})
    path = STAFF + "/disputes/" + dispute["contest_id"]
    facts = reviewer("GET", path + "/verification")
    assert not any(x in str(facts) for x in ["MZ9005", "Hold", "Arjun", "branch-slip-1", "score"])
    body = {"version": facts["version"], "verdict": "accept", "rationale": "Matched branch verification",
            "confirmation_ref": "fake"}
    reviewer("POST", path + "/verdict", body, status=409)
    accepted = reviewer("POST", path + "/verdict", dict(body, confirmation_ref=facts["identity_reference"]))
    assert reviewer("GET", path + "/impact")["release"]["from"] == "Hold"
    assert reviewer("POST", path + "/commit", {"version": accepted["version"]})["status"] == "Released"
    after = statement(me, "fraud")["header"]
    assert after["effective_outcome"] == "Released after identity check" and after["outcome"] == "Hold"
    proof = me("GET", MINE + "/verify/" + after["human_action"]["verify_code"])
    assert proof["human_record"]["ok"] and proof["replay"]["ok"]

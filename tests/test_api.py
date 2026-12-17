"""API, database and integrity acceptance tests (plan §17.2)."""
import json, sqlite3

import pytest

from core.canonical import canonical


def september(api, user="meera"):
    return api.get(f"/statements/{api.decision('credit', user)['decision_id']}", user).json()["your_data"]["records"][-1]


def dispute(api, key="k1", evidence=("bank-slip-1",), alert=True, value=-1, user="meera"):
    record = september(api, user)
    body = {"decision_id": api.decision("credit", user)["decision_id"], "type": "record_dispute",
            "target_id": record["record_id"], "target_version": record["version"],
            "claim": {"field": "status", "value": value}, "evidence_refs": list(evidence),
            "from_alert_id": api.inbox(user)["alerts"][0]["alert_id"] if alert else None}
    return api.post("/contests", user, body, **{"Idempotency-Key": key}), body


def verdict(api, contest_id, what="accept"):
    version = api.get(f"/contests/{contest_id}/verification", "reviewer").json()["version"]
    body = {"verdict": what, "rationale": "checked the lender file", "confirmation_ref": "LENDER-1"}
    return api.post(f"/contests/{contest_id}/verdict", "reviewer", body, **{"If-Match": str(version)})


def commit(api, contest_id, version):
    return api.post(f"/contests/{contest_id}/commit", "reviewer", **{"If-Match": str(version)})


def counts(api):
    return [api.sql(f"SELECT COUNT(*) FROM {t}")[0][0] for t in ("credit_record", "decision", "cdr", "fact_use")]


def test_hero_one_fix_updates_three_decisions(api):
    alert = api.inbox()["alerts"][0]
    old = {t: api.decision(t) for t in ("credit", "risk", "recs")}
    contest = dispute(api)[0].json()
    accepted = verdict(api, contest["contest_id"]).json()
    predicted = api.get(f"/contests/{contest['contest_id']}/impact", "reviewer").json()["proof"]
    done = commit(api, contest["contest_id"], accepted["version"]).json()
    assert done["status"] == "Redecided" and len(done["new_decision_ids"]) == 3  # T43
    new = {t: api.decision(t) for t in ("credit", "risk", "recs")}
    assert [new[t]["outcome"] for t in ("credit", "risk")] == [e["new_outcome"] for e in alert["effects"][:2]]  # T66
    assert new["credit"]["outcome"] == "Approve" and old["credit"]["outcome"] == "Decline"  # T01

    compare = api.get(f"/compare?old={old['credit']['decision_id']}&new={new['credit']['decision_id']}").json()
    assert compare["proof"] == predicted
    for term in compare["proof"]["credit"]["terms"]:
        assert term["delta"] == term["new_points"] - term["old_points"]
    for header in [*old.values(), *new.values()]:  # T23
        result = api.get(f"/verify/{header['verify_code']}").json()
        assert all(result[line]["ok"] for line in ("signature", "chain", "replay")), result
    assert api.inbox()["alerts"] == []
    assert september(api)["version"] == 2


def test_t67_fact_graph_matches_term_sources(api):
    for row in api.sql("SELECT decision_id, result_json FROM decision"):
        sources = {s for i in json.loads(row["result_json"])["inputs"] for s in i["source_ids"]}
        used = api.sql("SELECT fact_id FROM fact_use WHERE decision_id = ?", row["decision_id"])
        assert sources == {u[0] for u in used}


def test_t04_rejected_dispute_changes_nothing(api):
    before = counts(api)
    contest = dispute(api)[0].json()
    assert verdict(api, contest["contest_id"], "reject").json()["status"] == "Rejected"
    assert commit(api, contest["contest_id"], 3).status_code == 409 and counts(api) == before


def test_t05_accept_is_blocked_without_evidence(api):
    contest = dispute(api, evidence=())[0].json()
    assert verdict(api, contest["contest_id"]).status_code == 409
    assert verdict(api, contest["contest_id"], "request_evidence").json()["status"] == "NeedsEvidence"
    api.post(f"/contests/{contest['contest_id']}/evidence", body={"reference": "slip-9"})
    assert verdict(api, contest["contest_id"]).json()["status"] == "Accepted"


def test_t06_only_one_commit(api):
    contest = dispute(api)[0].json()
    version = verdict(api, contest["contest_id"]).json()["version"]
    assert commit(api, contest["contest_id"], version).status_code == 200
    assert commit(api, contest["contest_id"], version).status_code == 409


def test_t07_t20_idempotency_and_stale_version(api):
    first, body = dispute(api)
    again = api.post("/contests", body=body, **{"Idempotency-Key": "k1"})
    assert again.json()["contest_id"] == first.json()["contest_id"]
    assert api.sql("SELECT COUNT(*) FROM contest")[0][0] == 1
    assert api.post("/contests", body={**body, "evidence_refs": []}, **{"Idempotency-Key": "k1"}).status_code == 409
    stale = {**body, "target_version": 9}
    assert api.post("/contests", body=stale, **{"Idempotency-Key": "k2"}).status_code == 409


def test_t08_t09_ownership_and_roles(api):
    mine = api.decision("credit")["decision_id"]
    assert api.get(f"/statements/{mine}", "ravi").status_code == 404
    assert api.get(f"/cases/{api.case('meera')}/inbox", "ravi").status_code == 404
    assert api.client.get(f"/statements/{mine}").status_code == 401
    contest = dispute(api)[0].json()
    body = {"verdict": "accept", "rationale": "my own", "confirmation_ref": "x"}
    assert api.post(f"/contests/{contest['contest_id']}/verdict", "meera", body,
                    **{"If-Match": "1"}).status_code == 403


def test_t19_t69_reviewer_is_blind(api):
    header, alert = api.decision("credit"), api.inbox()["alerts"][0]
    for path in (f"/statements/{header['decision_id']}", f"/cases/{api.case('meera')}/inbox",
                 f"/alerts/{alert['alert_id']}", f"/verify/{header['verify_code']}",
                 f"/statements/{header['decision_id']}/checks"):
        assert api.get(path, "reviewer").status_code == 403, path
    from_alert = dispute(api)[0].json()["contest_id"]
    by_hand = dispute(api, alert=False, user="ravi")[0].json()["contest_id"]
    assert api.get(f"/contests/{from_alert}/impact", "reviewer").status_code == 403
    views = [api.get(f"/contests/{c}/verification", "reviewer").json() for c in (from_alert, by_hand)]
    assert views[0].keys() == views[1].keys() and views[0]["facts"].keys() == views[1]["facts"].keys()
    seen = json.dumps([views, api.get("/contests", "reviewer").json()]).lower()
    for word in ("points", "outcome", "decline", "alert", "tier", "probability", "score"):
        assert word not in seen, word


def test_t21_failed_commit_rolls_back_everything(api):
    contest = dispute(api)[0].json()
    version = verdict(api, contest["contest_id"]).json()["version"]
    before = counts(api)

    def boom():
        raise RuntimeError("injected")

    api.service.fault = boom
    with pytest.raises(RuntimeError):
        commit(api, contest["contest_id"], version)
    assert counts(api) == before and september(api)["version"] == 1
    api.service.fault = None
    assert commit(api, contest["contest_id"], version).status_code == 200  # retryable


def test_t22_t63_human_actions_are_separate(api):
    declined = api.decision("credit")
    records = api.sql("SELECT * FROM credit_record")
    body = {"action": "override", "reason": "documents seen", "outcome": "Review"}
    new = api.post(f"/decisions/{declined['decision_id']}/officer-action", "officer", body).json()
    assert new["kind"] == "human" and len(api.sql("SELECT * FROM credit_record")) == len(records)
    result = api.get(f"/verify/{new['verify_code']}").json()
    assert result["replay"]["detail"].startswith("Model result: Decline") and result["human_record"]["ok"]
    api.sql("DROP TRIGGER decision_no_UPDATE")
    api.sql("UPDATE decision SET inputs_json = replace(inputs_json, 'documents seen', 'nothing seen') "
            "WHERE decision_id = ?", new["decision_id"])
    tampered = api.get(f"/verify/{new['verify_code']}").json()
    assert not tampered["human_record"]["ok"] and tampered["replay"]["ok"]


def test_t38_t39_fraud_release(api):
    hold = api.decision("fraud", "arjun")
    before = api.sql("SELECT body_canonical FROM cdr WHERE decision_id = ?", hold["decision_id"])[0][0]
    body = {"decision_id": hold["decision_id"], "type": "identity_claim", "target_id": hold["decision_id"],
            "target_version": 1, "claim": None, "evidence_refs": ["otp-123"], "from_alert_id": None}
    contest = api.post("/contests", "arjun", body, **{"Idempotency-Key": "f1"}).json()
    view = api.get(f"/contests/{contest['contest_id']}/verification", "reviewer").json()
    assert set(view["facts"]) == {"phone_home_valid", "phone_mobile_valid", "email_is_free"}
    version = verdict(api, contest["contest_id"]).json()["version"]
    released = commit(api, contest["contest_id"], version).json()
    assert released["status"] == "Released"
    code = api.sql("SELECT verify_code FROM decision WHERE decision_id = ?", released["new_decision_ids"][0])[0][0]
    result = api.get(f"/verify/{code}").json()
    assert result["outcome"] == "Released after identity check" and result["replay"]["detail"].startswith(
        "Model result: Hold")
    assert api.sql("SELECT body_canonical FROM cdr WHERE decision_id = ?", hold["decision_id"])[0][0] == before


def test_t45_not_suitable_hides_an_action(api):
    recs = api.decision("recs")["decision_id"]
    shown = [a["id"] for a in api.get(f"/statements/{recs}").json()["why"]["actions"]]
    before = counts(api)
    left = api.post(f"/recommendations/{recs}:{shown[0]}/feedback", body={"reason_code": "not_relevant"}).json()
    assert shown[0] not in [a["id"] for a in left] and counts(api) == before


def test_t64_t65_tampering_is_detected(api):
    header = api.decision("recs")
    record = api.get(f"/verify/{header['verify_code']}").json()["cdr"]
    altered = record["body_canonical"].replace(api.case("meera"), "c_000000").encode()
    assert altered != record["body_canonical"].encode()
    assert not api.service.signer.verify(altered, record["signature"])
    api.sql("DROP TRIGGER cdr_no_DELETE")
    api.sql("DELETE FROM cdr WHERE seq = (SELECT MIN(seq) FROM cdr WHERE case_id = ?)", api.case("meera"))
    assert api.get(f"/verify/{header['verify_code']}").json()["chain"]["ok"] is False


def test_t12_replay_unavailable_without_the_model_version(api):
    header = api.decision("credit")
    original = api.service.engine.model_sha["credit"]
    try:
        api.service.engine.model_sha["credit"] = "other"
        result = api.get(f"/verify/{header['verify_code']}").json()
    finally:
        api.service.engine.model_sha["credit"] = original
    assert result["replay"]["ok"] is None and result["signature"]["ok"]


def test_t68_packet_is_signed_and_versioned(api):
    contest = dispute(api)[0].json()
    verdict(api, contest["contest_id"])
    packet = api.get(f"/contests/{contest['contest_id']}/packet").json()
    signer = api.service.signer
    assert signer.verify(packet["packet_canonical"].encode(), packet["packet_signature"])
    body = {k: v for k, v in packet.items() if not k.startswith("packet_")}
    assert canonical(body).decode() == packet["packet_canonical"]
    assert api.sql("SELECT COUNT(*) FROM packet")[0][0] == 3  # submitted, opened, verdict


def test_records_and_decisions_are_insert_only(api):
    dispute(api)  # gives the audit log a row
    for statement in ("UPDATE credit_record SET status = 0", "DELETE FROM credit_record",
                      "UPDATE decision SET kind = 'x'", "DELETE FROM audit_event", "DELETE FROM fact_use"):
        with pytest.raises(sqlite3.IntegrityError):
            api.sql(statement)

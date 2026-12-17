"""Regressions found in the independent backend review: replay, releases, comparisons, tier reviews, partial rescoring."""
import copy
import json

import pytest

from api.scorer import Scorer
from api.service import RELEASED
from test_api import commit, dispute, september, verdict
from test_p0 import redecide, reply_from


def replay(api, header):
    return api.get(f"/verify/{header['verify_code']}").json()["replay"]


def rescore(api, types, user="meera"):
    return api.post(f"/cases/{api.case(user)}/decide", "officer", {"types": types}).json()


# ---------------------------------------------------------------- 1. replay
@pytest.fixture
def own_engine(api, monkeypatch):
    """A private copy, so a test can change the loaded bundle."""
    changed = copy.copy(api.service.engine)
    for name in ("manifest", "model_sha", "policy_sha", "policy"):
        setattr(changed, name, copy.deepcopy(getattr(changed, name)))
    monkeypatch.setattr(api.service, "engine", changed)
    monkeypatch.setattr(api.service.scorer, "engine", changed)
    return changed


def test_replay_notices_an_xgboost_calibration_that_changes_human_review(api, own_engine):
    header = api.decision("credit", "ravi")
    assert replay(api, header)["ok"] is True
    own_engine.manifest["xgb"]["calibration"]["b"] -= 5  # XGBoost now agrees, so no person would be asked
    conn = api.service.connect()
    inputs = api.service.inputs_for(conn, api.service.person(conn, api.case("ravi")))
    conn.close()
    assert api.service.run(inputs)["credit"]["requires_human"] is False and header["pending_human"] is True
    line = replay(api, header)
    assert line["ok"] is None and "xgb calibration" in line["detail"]


CHANGES = {
    "credit model": lambda e: e.model_sha.update(credit="other"),
    "credit calibration": lambda e: e.manifest["credit"]["calibration"]["ebm"].update(a=1.0),
    "credit policy": lambda e: e.policy_sha.update(credit="other"),
    "xgb model": lambda e: e.model_sha.update(xgb="other"),
    "xgb calibration": lambda e: e.manifest["xgb"]["calibration"].update(a=1.0),
    "xgb in use": lambda e: e.manifest["xgb"].update(competing_models=False),
    "recs policy": lambda e: e.policy_sha.update(recs="other"),
}
USED = {"credit": {"credit model", "credit calibration", "credit policy", "xgb model", "xgb calibration", "xgb in use"},
        "risk": {"credit model", "credit calibration", "credit policy"},
        "recs": {"credit model", "credit calibration", "credit policy", "recs policy"}}


@pytest.mark.parametrize("name", CHANGES)
def test_replay_is_unavailable_for_exactly_the_decisions_that_used_what_changed(api, own_engine, name):
    headers = {kind: api.decision(kind) for kind in USED}
    CHANGES[name](own_engine)
    for kind, header in headers.items():
        line = replay(api, header)
        assert (line["ok"] is None and name in line["detail"]) if name in USED[kind] else line["ok"], (kind, line)


@pytest.mark.parametrize("kind,field,value", [
    ("credit", "human_review_reasons", []), ("credit", "requires_human", False), ("credit", "second_opinion", None),
    ("credit", "reason_ids", []), ("risk", "probability", 0.5), ("recs", "recs", {"baseline_valid": True, "actions": []})])
def test_replay_compares_every_output(api, monkeypatch, kind, field, value):
    """Even when every recorded hash is the same, for example after a change in the code."""
    header, real = api.decision(kind), api.service.scorer.local

    def altered(inputs):
        out = real(inputs)
        return {**out, kind: {**out[kind], field: value}}

    monkeypatch.setattr(api.service.scorer, "local", altered)
    line = replay(api, header)
    assert line["ok"] is False and field in line["detail"]


def test_a_lambda_with_another_calibration_is_not_used(api, own_engine):
    conn = api.service.connect()
    inputs = api.service.inputs_for(conn, api.service.person(conn, api.case("ravi")))
    conn.close()
    remote = copy.copy(own_engine)
    remote.manifest = copy.deepcopy(own_engine.manifest)
    remote.manifest["xgb"]["calibration"]["b"] -= 5  # same models and policies, so those hashes still match
    scorer = Scorer(own_engine, lambda p: reply_from(remote, p["inputs"]))
    assert scorer.score(inputs)["credit"]["scorer"]["source"] == "local"


# ---------------------------------------------------------------- 2. fraud releases
def claim(api, key, hold=None):
    hold = hold or api.decision("fraud", "arjun")["decision_id"]
    return api.post("/contests", "arjun", {
        "decision_id": hold, "type": "identity_claim", "target_id": hold, "target_version": 1, "claim": None,
        "evidence_refs": ["otp-1"], "from_alert_id": None}, **{"Idempotency-Key": key})


def release(api, contest_id):
    return commit(api, contest_id, verdict(api, contest_id).json()["version"])


def releases(api):
    return sum(json.loads(r[0])["outcome"] == RELEASED for r in api.sql(
        "SELECT result_json FROM decision WHERE kind = 'human' AND decision_type = 'fraud'"))


def test_a_released_application_says_so_and_cannot_be_claimed_again(api):
    before = api.decision("fraud", "arjun")
    assert before["effective_outcome"] == "Hold" and before["human_action"] is None and before["pending_human"]
    done = release(api, claim(api, "a").json()["contest_id"]).json()

    after = api.decision("fraud", "arjun")
    assert after["outcome"] == "Hold"  # what the model decided stays on record
    assert after["effective_outcome"] == RELEASED and not after["pending_human"]
    assert after["human_action"]["decision_id"] == done["new_decision_ids"][0]
    assert api.get(f"/verify/{after['human_action']['verify_code']}").json()["outcome"] == RELEASED
    statement = api.get(f"/statements/{after['decision_id']}", "arjun").json()
    assert statement["contest"]["paths"] == [] and statement["header"]["effective_outcome"] == RELEASED
    assert claim(api, "b").status_code == 409

    said = json.dumps([api.post("/assistant/ask", "arjun", {"chip": {
        "tool": tool, "decision_type": "fraud", "args": {}}}).json()["sentences"]
        for tool in ("explain_decision", "how_to_contest")])
    assert "is on hold" not in said and "This was me" not in said and "released" in said.lower()


def test_a_release_survives_rescoring_the_same_application(api):
    release(api, claim(api, "a").json()["contest_id"])
    rescore(api, ["fraud"], "arjun")
    now = api.decision("fraud", "arjun")
    assert now["outcome"] == "Hold" and now["effective_outcome"] == RELEASED and not now["pending_human"]
    assert claim(api, "b").status_code == 409 and releases(api) == 1
    assert [q for q in api.get("/officer/queue", "officer").json() if q["case_id"] == api.case("arjun")] == []


def test_one_claim_at_a_time_even_after_rescoring(api):
    first = claim(api, "a").json()["contest_id"]
    rescore(api, ["fraud"], "arjun")
    assert claim(api, "b").status_code == 409
    hold = api.decision("fraud", "arjun")
    body = {"action": "override", "reason": "seen", "outcome": "Allow"}
    assert api.post(f"/decisions/{hold['decision_id']}/officer-action", "officer", body).status_code == 409
    assert release(api, first).status_code == 200 and releases(api) == 1
    assert api.decision("fraud", "arjun")["effective_outcome"] == RELEASED


def test_a_second_release_is_refused_at_commit(api):
    """Two open claims can exist in a database written before the rule above."""
    first = claim(api, "a").json()["contest_id"]
    api.sql("INSERT INTO contest SELECT 'ct_old', case_id, decision_id, type, target_id, target_version, claim_json, "
            "status, version, 'old', request_hash, from_alert_id, evidence_json, rationale, confirmation_ref, "
            "reviewer, new_decisions_json, created_at FROM contest WHERE contest_id = ?", first)
    assert release(api, first).status_code == 200
    assert release(api, "ct_old").status_code == 409 and releases(api) == 1


def test_a_confirmed_hold_can_still_be_claimed(api):
    hold = api.decision("fraud", "arjun")["decision_id"]
    api.post(f"/decisions/{hold}/officer-action", "officer", {"action": "confirm", "reason": "checked"})
    assert release(api, claim(api, "a").json()["contest_id"]).status_code == 200
    assert api.decision("fraud", "arjun")["effective_outcome"] == RELEASED


# ---------------------------------------------------------------- 3 and 5. comparisons
def fix(api, key, value, month=-1, alert=False):
    """One accepted correction of the status of a month."""
    statement = api.get(f"/statements/{api.decision('credit')['decision_id']}").json()
    record = statement["your_data"]["records"][month]
    contest = api.post("/contests", body={
        "decision_id": statement["header"]["decision_id"], "type": "record_dispute", "target_id": record["record_id"],
        "target_version": record["version"], "claim": {"field": "status", "value": value}, "evidence_refs": ["slip"],
        "from_alert_id": None}, **{"Idempotency-Key": key}).json()["contest_id"]
    assert commit(api, contest, verdict(api, contest).json()["version"]).status_code == 200


def compare(api, old, new):
    return api.get(f"/compare?old={old}&new={new}")


def linked(receipt):
    return [{d["decision_id"] for d in receipt["body"][k]} for k in ("old_decisions", "new_decisions")]


def test_the_receipt_belongs_to_exactly_the_compared_versions(api):
    ids = [api.decision("credit")["decision_id"]]
    fix(api, "a", 1)
    ids.append(api.decision("credit")["decision_id"])
    fix(api, "b", 1, month=2)
    ids.append(api.decision("credit")["decision_id"])

    for old, new in ((0, 1), (1, 2)):
        out = compare(api, ids[old], ids[new]).json()
        olds, news = linked(out["receipt"])
        assert ids[old] in olds and ids[new] in news
        assert json.loads(json.dumps(out["proof"])) == out["receipt"]["body"]["proof"]
    both = compare(api, ids[0], ids[2]).json()
    assert both["receipt"] is None
    assert both["proof"]["sentence"]["en"].startswith("Correcting June 2005 and September 2005 changed ")
    credit = both["proof"]["credit"]
    assert credit["old_total_points"] == compare(api, ids[0], ids[1]).json()["proof"]["credit"]["old_total_points"]
    assert credit["new_total_points"] == compare(api, ids[1], ids[2]).json()["proof"]["credit"]["new_total_points"]
    assert compare(api, ids[2], ids[0]).status_code == 409  # a correction runs forwards


@pytest.mark.parametrize("types", [["credit"], ["risk"], ["recs"], ["credit", "recs"]])
def test_comparison_works_after_rescoring_only_some_decisions(api, types):
    first = api.decision("credit")["decision_id"]
    rescore(api, types)
    before = {k: api.decision(k)["decision_id"] for k in ("credit", "risk", "recs")}
    _, _, new = redecide(api)
    for old in before.values():
        for later in new:
            out = compare(api, old, later)
            assert out.status_code == 200, out.text
            assert linked(out.json()["receipt"]) == [set(before.values()), set(new)]
    out = compare(api, first, new[0])  # reconstructed when the first credit decision was itself rescored
    assert out.status_code == 200 and (out.json()["receipt"] is None) == ("credit" in types)

    rescore(api, types)  # and after the correction
    later = api.decision(types[0])["decision_id"]
    out = compare(api, before["credit"], later)
    assert out.status_code == 200 and out.json()["receipt"] is None
    assert september(api)["version"] == 2


def test_decisions_from_different_models_are_not_mixed(api, own_engine):
    old = api.decision("credit")["decision_id"]
    redecide(api)
    own_engine.model_sha["credit"] = "other"
    rescore(api, ["credit"])  # risk and suggestions still come from the earlier model
    out = compare(api, old, api.decision("credit")["decision_id"])
    assert out.status_code == 409 and "version" in out.json()["detail"]


@pytest.mark.parametrize("name", CHANGES)
def test_bundles_made_with_different_versions_are_not_compared(api, own_engine, name):
    """Rescoring all three keeps each bundle consistent in itself, so the two have to be checked together."""
    old = {k: api.decision(k)["decision_id"] for k in USED}
    CHANGES[name](own_engine)
    rescore(api, list(USED))
    middle = {k: api.decision(k)["decision_id"] for k in USED}
    fix(api, "a", -1)  # a real correction, so the records do differ from the original bundle
    new = {k: api.decision(k)["decision_id"] for k in USED}
    for kind in USED:
        for later in (middle, new):
            out = compare(api, old[kind], later[kind])
            assert out.status_code == 409 and f"different versions ({name})" in out.json()["detail"], out.text
        same_version = compare(api, middle[kind], new[kind])
        assert same_version.status_code == 200 and same_version.json()["receipt"]


def test_a_decision_without_recorded_versions_is_not_compared(api):
    old = api.decision("credit")["decision_id"]
    fix(api, "a", -1)
    api.sql("DROP TRIGGER decision_no_UPDATE")
    api.sql("UPDATE decision SET result_json = json_remove(result_json, '$.dependencies') WHERE decision_id = ?", old)
    out = compare(api, old, api.decision("credit")["decision_id"])
    assert out.status_code == 409 and "not recorded" in out.json()["detail"]


# ---------------------------------------------------------------- 4. tier reviews
def ask_tier(api, key="t", user="meera"):
    risk = api.decision("risk", user)["decision_id"]
    return api.post("/contests", user, {
        "decision_id": risk, "type": "tier_review", "target_id": risk, "target_version": 1, "claim": None,
        "evidence_refs": [], "from_alert_id": None}, **{"Idempotency-Key": key})


def act(api, user="meera", action="tier_review", kind="risk", **extra):
    return api.post(f"/decisions/{api.decision(kind, user)['decision_id']}/officer-action", "officer",
                    {"action": action, "reason": "looked at the file", **extra})


def queued(api, user="meera"):
    return [q for q in api.get("/officer/queue", "officer").json()
            if q["case_id"] == api.case(user) and q["decision_type"] == "risk"]


@pytest.mark.parametrize("user,action,extra", [("meera", "tier_review", {}), ("ravi", "tier_review", {}),
                                               ("ravi", "override", {"outcome": "Low"})])
def test_a_finished_tier_review_closes_the_request(api, user, action, extra):
    contest = ask_tier(api, user=user).json()["contest_id"]
    assert "tier_review_requested" in queued(api, user)[0]["reasons"]
    done = act(api, user, action, **extra).json()
    view = api.get(f"/contests/{contest}", user).json()
    assert view["status"] == "Reviewed" and view["rationale"] == "looked at the file" and queued(api, user) == []
    packet = api.get(f"/contests/{contest}/packet", user).json()
    assert packet["events"][-1]["type"] == "reviewed"
    assert packet["cdrs"][-1]["body"]["decision_id"] == done["decision_id"]
    assert ask_tier(api, "again", user).status_code == 409  # this decision has had its review
    assert "tier_review" not in [p["type"] for p in api.get(
        f"/statements/{api.decision('risk', user)['decision_id']}", user).json()["contest"]["paths"]]


def test_a_tier_review_follows_the_current_risk_decision(api):
    contest = ask_tier(api).json()["contest_id"]
    rescore(api, ["risk"])
    assert ask_tier(api, "second").status_code == 409  # one request at a time
    assert queued(api)[0]["decision_id"] == api.decision("risk")["decision_id"]
    assert act(api).status_code == 200
    assert api.get(f"/contests/{contest}").json()["status"] == "Reviewed" and queued(api) == []


def test_a_person_can_ask_again_after_a_routine_confirmation(api):
    assert act(api, action="confirm").status_code == 200 and queued(api) == []
    assert act(api, action="confirm").status_code == 409
    contest = ask_tier(api).json()["contest_id"]
    assert queued(api)[0]["reasons"] == ["tier_review_requested"]
    assert act(api).status_code == 200 and queued(api) == []
    assert api.get(f"/contests/{contest}").json()["status"] == "Reviewed"


def test_tier_reviews_are_for_the_risk_tier_and_the_officer(api):
    assert act(api, kind="credit").status_code == 400
    contest = ask_tier(api).json()["contest_id"]
    assert api.get(f"/contests/{contest}/verification", "reviewer").status_code == 400
    dispute(api, alert=False)
    assert act(api, kind="credit", action="confirm").status_code == 200
    assert api.get(f"/contests/{contest}").json()["status"] == "Submitted"  # another decision was acted on

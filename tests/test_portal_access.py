"""Service mode, the read-only roles and case import: what the bank portal's backend relies on."""
import copy
import json

import pytest
from fastapi.testclient import TestClient

from api import schemas, seed
from api.main import create_app
from assistant.answer import Assistant
from core.features import FRAUD_CATEGORICAL, FRAUD_INPUTS

KEY = "test-service-key-0123456789"
CREDIT = {"attributes": {"sex": "female", "age": 34}, "credit": {
    "account_id": "CA00001", "credit_limit": 80000,
    "records": [{"month": f"2026-{m:02d}", "status": s, "bill": b, "paid": p} for m, s, b, p in
                zip(range(6, 12), [0, 0, 0, 0, 0, 2], [32500, 30600, 25700, 30700, 32400, 32200],
                    [3200, 6100, 2600, 3100, 6500, 32400])]}}
FRAUD = {"attributes": {"age": 30}, "fraud": {"application_id": "AA00001",
                                              "fields": seed.FRAUD["arjun"]["application"]}}


def put(api, body, key="import-0001", user="admin"):
    return api.post("/cases", user, body, **{"Idempotency-Key": key})


def counts(api):
    return [api.sql(f"SELECT COUNT(*) FROM {t}")[0][0]
            for t in ("person", "credit_record", "fraud_application", "decision", "cdr", "fact_use", "case_import")]


# ---------------------------------------------------------------- service mode
class Portal:
    def __init__(self, app):
        self.client = TestClient(app)

    def call(self, method, path, role=None, actor="emp-1", case=None, key=KEY, body=None, **headers):
        sent = {"X-Service-Key": key, "X-Role": role, "X-Actor": actor if role else None, "X-Case-Id": case, **headers}
        return self.client.request(method, path, json=body, headers={k: v for k, v in sent.items() if v is not None})


@pytest.fixture
def portal(tmp_path, engine):
    return Portal(create_app(str(tmp_path / "p.db"), str(tmp_path / "pkeys"), engine, api_key=KEY))


def test_every_route_needs_the_service_key(portal):
    routes = [(m.upper(), p) for p, item in portal.client.app.openapi()["paths"].items() for m in item]
    assert len(routes) > 25
    for method, path in routes:
        for key in (None, "", "wrong", "clé"):
            headers = {"X-Role": "admin", "X-Actor": "emp-1", "X-Demo-User": "officer",
                       **({} if key is None else {"X-Service-Key": key.encode()})}
            assert portal.client.request(method, path, headers=headers).status_code == 401, (method, path, key)


def test_service_mode_ignores_demo_users_and_starts_empty(portal):
    assert portal.call("GET", "/cases", **{"X-Demo-User": "officer"}).status_code == 401
    assert portal.call("GET", "/cases", "officer").json() == []


def test_demo_mode_ignores_portal_headers(api):
    r = api.client.get("/cases", headers={"X-Role": "admin", "X-Actor": "emp-1", "X-Service-Key": KEY})
    assert r.status_code == 401


@pytest.mark.parametrize("headers", [
    {"role": "root"}, {"role": "Officer"}, {"role": "officer", "actor": "a@example.test"},
    {"role": "officer", "actor": ""}, {"role": "officer", "case": "c_1"}, {"role": "person"}])
def test_bad_portal_identity_is_refused(portal, headers):
    assert portal.call("GET", "/cases", **headers).status_code == 400


@pytest.mark.parametrize("key", ["", "short"])
def test_an_empty_or_short_key_does_not_mean_demo_mode(tmp_path, engine, key):
    with pytest.raises(RuntimeError, match="RETRACE_API_KEY"):
        create_app(str(tmp_path / "x.db"), str(tmp_path / "k"), engine, api_key=key)


def test_full_correction_through_the_portal(portal):
    case = portal.call("POST", "/cases", "admin", body=CREDIT, **{"Idempotency-Key": "import-0001"}).json()["case_id"]
    other = copy.deepcopy(CREDIT)
    other["credit"]["account_id"] = "CA00002"
    other = portal.call("POST", "/cases", "admin", body=other, **{"Idempotency-Key": "import-0002"}).json()["case_id"]
    me = dict(role="person", actor="cust-1", case=case)

    inbox = portal.call("GET", f"/cases/{case}/inbox", **me).json()
    assert {d["decision_type"] for d in inbox["decisions"]} == {"credit", "risk", "recs"} and inbox["alerts"]
    assert portal.call("GET", f"/cases/{other}/inbox", **me).status_code == 404
    assert portal.call("GET", f"/cases/{other}/records", **me).status_code == 404

    credit = next(d for d in inbox["decisions"] if d["decision_type"] == "credit")
    last = portal.call("GET", f"/cases/{case}/records", **me).json()["records"][-1]
    body = {"decision_id": credit["decision_id"], "type": "record_dispute", "target_id": last["record_id"],
            "target_version": last["version"], "claim": {"field": "status", "value": -1},
            "evidence_refs": ["slip-0917"]}
    cid = portal.call("POST", "/contests", body=body, **me, **{"Idempotency-Key": "k1"}).json()["contest_id"]
    verdict = {"verdict": "accept", "rationale": "Checked the file.", "confirmation_ref": "LENDER-1"}
    seen = portal.call("GET", f"/contests/{cid}/verification", "reviewer", "emp-7").json()
    done = portal.call("POST", f"/contests/{cid}/verdict", "reviewer", "emp-7", body=verdict,
                       **{"If-Match": str(seen["version"])}).json()
    r = portal.call("POST", f"/contests/{cid}/commit", "reviewer", "emp-7", **{"If-Match": str(done["version"])})
    assert r.status_code == 200 and len(r.json()["new_decision_ids"]) == 3

    after = portal.call("GET", f"/cases/{case}/records", "auditor").json()["records"][-1]
    assert (after["record_id"], after["status"], after["version"]) == (last["record_id"], -1, last["version"] + 1)
    packet = portal.call("GET", f"/contests/{cid}/packet", "auditor").json()
    assert {e["actor"] for e in packet["events"]} == {"cust-1", "emp-7"}


# ---------------------------------------------------------------- roles
def test_case_list_is_for_staff_who_may_read(api):
    assert api.client.get("/cases").status_code == 401
    for user in ("meera", "reviewer"):
        assert api.get("/cases", user).status_code == 403
    for user in ("officer", "auditor", "admin"):
        assert len(api.get("/cases", user).json()) == 3


def test_auditor_and_admin_read_everything_and_change_nothing(api):
    case, credit = api.case("meera"), api.decision("credit")["decision_id"]
    alert = api.inbox()["alerts"][0]["alert_id"]
    record = api.get(f"/cases/{case}/records").json()["records"][-1]
    body = {"decision_id": credit, "type": "record_dispute", "target_id": record["record_id"],
            "target_version": 1, "claim": {"field": "status", "value": -1}}
    cid = api.post("/contests", body=body, **{"Idempotency-Key": "k"}).json()["contest_id"]
    before = counts(api)
    for user in ("auditor", "admin"):
        for path in (f"/cases/{case}/inbox", f"/cases/{case}/records", f"/statements/{credit}",
                     f"/statements/{credit}/checks", f"/alerts/{alert}", f"/contests/{cid}",
                     f"/contests/{cid}/packet", "/officer/queue"):
            assert api.get(path, user).status_code == 200, path
        # a reviewer's working view stays with reviewers
        for path in ("/contests", f"/contests/{cid}/verification", f"/contests/{cid}/impact"):
            assert api.get(path, user).status_code == 403, path
        for path, sent in ((f"/cases/{case}/decide", {"types": ["credit"]}),
                           (f"/alerts/{alert}/dismiss", {"reason_code": "other"}),
                           (f"/recommendations/{credit}:x/feedback", {"reason_code": "other"}),
                           ("/contests", body), (f"/contests/{cid}/evidence", {"reference": "slip-1"}),
                           (f"/contests/{cid}/preview", None),
                           (f"/contests/{cid}/verdict", {"verdict": "reject", "rationale": "no reason"}),
                           (f"/contests/{cid}/commit", None),
                           (f"/decisions/{credit}/officer-action", {"action": "confirm", "reason": "because"}),
                           ("/assistant/ask", {"question": "why?"})):
            r = api.post(path, user, sent, **{"If-Match": "1", "Idempotency-Key": "other-key"})
            assert r.status_code == 403, path
    assert counts(api) == before


def test_reviewer_stays_blind_to_cases_and_records(api):
    case = api.case("meera")
    assert api.get(f"/cases/{case}/records", "reviewer").status_code == 403
    assert api.get(f"/cases/{case}/inbox", "reviewer").status_code == 403


# ---------------------------------------------------------------- import
@pytest.mark.parametrize("user", ["meera", "reviewer", "officer", "auditor"])
def test_only_admin_imports(api, user):
    assert put(api, CREDIT, user=user).status_code == 403


def test_credit_import_is_decided_and_matches_the_engine(api, engine):
    made = put(api, CREDIT).json()
    case = made["case_id"]
    assert made == {"case_id": case, "dataset": "credit", "created": True} and "CA00001" not in case
    inbox = api.get(f"/cases/{case}/inbox", "officer").json()
    records = api.get(f"/cases/{case}/records", "officer").json()["records"]
    expected = engine.credit(records, 80000.0, "CA00001")
    assert {d["decision_type"]: d["outcome"] for d in inbox["decisions"]} == {
        k: v["outcome"] for k, v in expected.items()}
    assert inbox["alerts"] and all(d["signature_valid"] for d in inbox["decisions"])
    for d in inbox["decisions"]:
        check = api.client.get(f"/verify/{d['verify_code']}").json()
        assert check["signature"]["ok"] and check["chain"]["ok"] and check["replay"]["ok"]


def test_fraud_import_matches_the_engine(api, engine):
    case = put(api, FRAUD).json()["case_id"]
    inbox = api.get(f"/cases/{case}/inbox", "officer").json()
    assert [d["outcome"] for d in inbox["decisions"]] == [engine.fraud(FRAUD["fraud"]["fields"], "x")["outcome"]]
    assert api.get(f"/cases/{case}/records", "officer").json()["records"] == []
    assert len(api.sql("SELECT * FROM fact_use f JOIN decision d USING (decision_id) WHERE d.case_id = ?", case)) == 25


def test_repeat_import_returns_the_same_case(api):
    first = put(api, CREDIT).json()
    before = counts(api)
    assert put(api, CREDIT).json() == {**first, "created": False}
    changed = copy.deepcopy(CREDIT)
    changed["credit"]["credit_limit"] = 90000
    assert put(api, changed).status_code == 409                     # same key, another request
    assert put(api, CREDIT, key="import-0002").status_code == 409   # another key, same account
    assert counts(api) == before
    put(api, FRAUD, key="import-0003")
    assert put(api, FRAUD, key="import-0004").status_code == 409


def test_failed_scoring_stores_nothing(api, monkeypatch):
    before = counts(api)

    def broken(_):
        raise RuntimeError("scorer down")

    with monkeypatch.context() as m:
        m.setattr(api.service.scorer, "score", broken)
        with pytest.raises(RuntimeError):
            put(api, CREDIT)
    assert counts(api) == before
    assert put(api, CREDIT).json()["created"]  # the key was not used up


def edited(path, value):
    body = copy.deepcopy(CREDIT)
    *parents, last = path
    target = body
    for p in parents:
        target = target[p]
    target[last] = value
    return body


@pytest.mark.parametrize("body,status", [
    (edited(("credit", "records", 0, "status"), 9), 422),
    (edited(("credit", "records", 0, "paid"), -1), 422),
    (edited(("credit", "records", 0, "month"), "2026-13"), 422),
    (edited(("credit", "records", 0, "month"), "2026-01"), 400),   # a gap
    (edited(("credit", "records", 0, "month"), "2026-07"), 400),   # twice the same month
    (edited(("credit", "records"), CREDIT["credit"]["records"][:5]), 422),
    (edited(("credit", "credit_limit"), 0), 422),
    (edited(("credit", "account_id"), "a@example.test"), 422),
    (edited(("attributes", "income"), 50000), 422),
    ({**CREDIT, "name": "Someone"}, 422),
    ({**CREDIT, "fraud": FRAUD["fraud"]}, 400),
    ({"attributes": {}}, 400)])
def test_bad_credit_imports_are_refused(api, body, status):
    before = counts(api)
    assert put(api, body).status_code == status
    assert counts(api) == before


@pytest.mark.parametrize("field,value", [
    ("income", 50000), ("customer_age", 40), ("employment_status", "CA"), ("housing_status", "rent"),
    ("source", "branch"), ("payment_type", "card"), ("device_os", "Windows"), ("email_is_free", 2)])
def test_fraud_import_takes_only_the_models_fields_and_codes(api, field, value):
    body = copy.deepcopy(FRAUD)
    body["fraud"]["fields"][field] = value
    assert put(api, body).status_code == 422


def test_months_may_arrive_newest_first_and_keep_their_version(api):
    body = edited(("credit", "records", 5, "version"), 3)
    body["credit"]["records"].reverse()
    case = put(api, body).json()["case_id"]
    records = api.get(f"/cases/{case}/records", "admin").json()["records"]
    assert [r["month"] for r in records] == [f"2026-{m:02d}" for m in range(6, 12)]
    assert records[-1]["version"] == 3 and records[0]["version"] == 1


def test_attributes_are_never_signed_or_scored(api):
    case = put(api, CREDIT).json()["case_id"]
    for row in api.sql("SELECT inputs_json, body_canonical FROM decision JOIN cdr USING (decision_id) "
                       "WHERE decision.case_id = ?", case):
        assert set(json.loads(row[0])) == {"account_id", "limit", "records"}
        assert "female" not in row[0] + row[1]


def test_import_contract_matches_the_fraud_model(engine):
    fields = schemas.FraudFields.model_json_schema()["properties"]
    assert list(fields) == FRAUD_INPUTS
    model = engine.ebm["fraud"]
    for name in FRAUD_CATEGORICAL:
        known = set(model.bins_[list(model.feature_names_in_).index(name)][0])
        assert set(fields[name]["anyOf"][0]["enum"]) == known


# ---------------------------------------------------------------- bias check without data for the group
@pytest.mark.parametrize("attributes,groups", [
    ({"sex": "non-binary", "age": 34}, {"sex": "non-binary"}),
    ({}, {"sex": "not stated", "age": "not stated"})])
def test_bias_check_for_a_group_without_data(api, attributes, groups):
    case = put(api, {**CREDIT, "attributes": attributes}).json()["case_id"]
    credit = next(d for d in api.get(f"/cases/{case}/inbox", "officer").json()["decisions"]
                  if d["decision_type"] == "credit")
    checks = {b["attribute"]: b for b in api.get(f"/statements/{credit['decision_id']}/checks", "officer").json()["bias"]}
    for attribute, group in groups.items():
        assert checks[attribute]["your_group"] == group
        assert checks[attribute]["rows"][-1] == {"group": group, "n": 0, "rate": None, "ci95": None,
                                                 "sufficient": False}
    answer = Assistant(api.service).ask(case, chip={"tool": "bias_check", "decision_type": "credit", "args": {}})
    assert answer["drawer"]["fill_check"]["ok"]
    text = " ".join(x["text"]["en"] for x in answer["sentences"])
    assert text.count("insufficient data") == len(groups)

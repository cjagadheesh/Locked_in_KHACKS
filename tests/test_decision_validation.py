"""Enforce record and decision constraints at the signing API, including direct calls."""
import json

import pytest

from test_api import dispute, september


def override(api, kind, outcome, user="meera"):
    decision = api.decision(kind, user)
    return api.post(f"/decisions/{decision['decision_id']}/officer-action", "officer", {
        "action": "override", "outcome": outcome, "reason": "Reviewed source records"})


@pytest.mark.parametrize("kind,outcome,user", [
    ("credit", "Hold", "meera"), ("credit", "Decline", "meera"), ("credit", "arbitrary text", "meera"),
    ("risk", "Approve", "ravi"), ("fraud", "Low", "arjun"), ("recs", "Review", "meera"),
])
def test_wrong_officer_outcome_is_never_signed(api, kind, outcome, user):
    def counts():
        return [api.sql(f"SELECT COUNT(*) FROM {table}")[0][0]
                for table in ("officer_action", "decision", "cdr")]

    before = counts()
    result = override(api, kind, outcome, user)
    assert result.status_code in (400, 422)
    assert counts() == before


@pytest.mark.parametrize("value", [True, False, "1", 10**400])
def test_invalid_numeric_claim_is_not_recorded(api, value):
    response, _ = dispute(api, value=value)
    assert response.status_code in (400, 422)
    assert not api.sql("SELECT * FROM contest")


def test_nonfinite_record_value_does_not_create_a_contest(api):
    record = september(api)
    body = {"decision_id": api.decision("credit")["decision_id"], "type": "record_dispute",
            "target_id": record["record_id"], "target_version": record["version"],
            "claim": {"field": "bill", "value": 1}, "evidence_refs": ["receipt"]}
    raw = json.dumps(body).replace('"value": 1', '"value": 1e999')
    response = api.client.post("/contests", content=raw, headers={
        "X-Demo-User": "meera", "Content-Type": "application/json", "Idempotency-Key": "overflow1"})
    assert response.status_code in (400, 422)
    assert not api.sql("SELECT * FROM contest")


def test_valid_fraud_override_is_signed_and_verifiable(api):
    result = override(api, "fraud", "Verify", "arjun")
    assert result.status_code == 200
    decision = result.json()
    assert decision["kind"] == "human" and decision["outcome"] == "Overridden to Verify"
    verification = api.get(f"/verify/{decision['verify_code']}", "arjun").json()
    assert verification["human_record"]["ok"] and verification["replay"]["ok"]

"""Decision core acceptance tests (plan §17.2)."""
import copy, math, random, shutil
from pathlib import Path

import pytest

from api import seed
from core.change import alerts, with_change
from core.engine import ROOT, Engine, IntegrityError, sigmoid
from core.features import FRAUD_INPUTS, features_credit
from core.recs import scenario_months, validate_months
from core.scanner import scan

ARJUN = seed.FRAUD["arjun"]["application"]


def random_records(rng):
    limit = rng.choice([20000, 80000, 200000])
    return [{"record_id": f"r{i}", "month": f"2005-{4 + i:02d}", "status": rng.choice([-2, -1, 0, 0, 1, 2, 3]),
             "bill": float(rng.choice([-500, 0, rng.randint(1, limit)])),
             "paid": float(rng.choice([0, rng.randint(1, limit)])), "version": 1} for i in range(6)], limit


def test_t62_points_add_up_to_the_shown_probability(engine):
    rng = random.Random(1)
    for _ in range(100):
        records, limit = random_records(rng)
        r = engine.credit(records, limit, "a")["credit"]
        total = r["start_points"] + sum(t["points"] for t in r["terms"])
        assert abs(sigmoid(total * math.log(2) / 20) - r["probability"]) < 1e-9


def test_t15_missing_record_goes_to_review(engine, meera):
    records, limit, account = meera
    out = engine.credit(records[:5], limit, account)
    assert (out["credit"]["outcome"], out["credit"]["rule_fired"]) == ("Review", "C0")
    assert out["recs"]["recs"]["actions"] == []


def test_t16_no_earlier_bill_is_missing_not_zero(meera):
    records, limit, account = meera
    for r in records:
        r["bill"] = 0.0
    assert features_credit(records, limit, account)["pay_to_bill_5m"][0] is None


def test_t42_expected_loss_arithmetic(engine, meera):
    risk = engine.credit(*meera)["risk"]["risk"]
    assert risk["ead"] == max(risk["bill"], 0) + risk["ccf"] * max(risk["limit"] - max(risk["bill"], 0), 0)
    assert risk["el"] == risk["pd"] * risk["lgd"] * risk["ead"]
    assert risk["tier"] == ["Low", "Medium", "High", "Very high"][sum(risk["el_rate"] >= c for c in risk["tier_cuts"])]


def test_t44_recommendation_rules(engine):
    rng = random.Random(2)
    for _ in range(150):
        records, limit = random_records(rng)
        out = engine.credit(records, limit, "a")
        actions = {a["id"]: a for a in out["recs"]["recs"]["actions"]}
        for a in actions.values():
            assert a["estimated_points_change"] is None or a["estimated_points_change"] <= -2.0
        if "A1" in actions:
            assert records[-1]["status"] >= 1
        if "A6" in actions:
            assert (out["credit"]["outcome"], out["risk"]["outcome"]) == ("Approve", "Low")
        if "A5" in actions:
            assert actions["A5"]["rank"] == 1


def test_t57_t61_scenarios_are_recomputed_and_never_touch_the_past(engine):
    rng = random.Random(3)
    for _ in range(200):
        records, limit = random_records(rng)
        original = copy.deepcopy(records)
        engine.credit(records, limit, "a")
        assert records == original
        for action in (None, "A1", "A2", "A3"):
            months = scenario_months(records, limit, action, engine.policy["recs"])
            assert len(months) == 3 and all(m["paid"] >= 0 for m in months)
            if validate_months(records[-1], months):
                assert features_credit(records[3:] + months, limit, "a")


def test_t17_negative_bill_on_a_late_month_has_no_estimate(engine, meera):
    records, limit, account = meera
    records[2].update(status=2, bill=-100.0)
    found = [a for a in alerts(engine, records, limit, account) if a["rule"] == "S2"]
    assert found and found[0]["alert_class"] == "no_estimate" and found[0]["effects"] == []


def test_t18_t66_alert_equals_preview_and_writes_nothing(engine, meera):
    records, limit, account = meera
    original = copy.deepcopy(records)
    [alert] = alerts(engine, records, limit, account)
    what_if = engine.credit(with_change(records, alert["record_id"], {"status": -1}), limit, account)
    assert [e["new_outcome"] for e in alert["effects"]] == [what_if[t]["outcome"] for t in ("credit", "risk", "recs")]
    assert records == original and [h["rule"] for h in scan(records)] == ["S1"]


def test_t40_protected_fields_are_not_fraud_inputs():
    assert not {"customer_age", "income", "employment_status", "credit_risk_score", "month"} & set(FRAUD_INPUTS)


def test_t54_fraud_threshold_equality_is_stricter(engine):
    p = engine.fraud(ARJUN, "app")["probability"]
    original = engine.policy["fraud"]
    try:
        engine.policy["fraud"] = {**original, "hold_p": p}
        assert engine.fraud(ARJUN, "app")["outcome"] == "Hold"
    finally:
        engine.policy["fraud"] = original


def test_missing_essential_fraud_field_goes_to_verify(engine):
    out = engine.fraud({**ARJUN, "velocity_6h": None}, "app")
    assert (out["outcome"], out["rule_fired"]) == ("Verify", "X0")


def test_t36_tampered_artifact_is_refused(tmp_path):
    shutil.copytree(Path(ROOT) / "artifacts", tmp_path / "art")
    with open(tmp_path / "art" / "credit_ebm.joblib", "ab") as f:
        f.write(b"x")
    with pytest.raises(IntegrityError):
        Engine(artifacts=tmp_path / "art")

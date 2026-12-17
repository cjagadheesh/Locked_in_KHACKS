"""Neither the risk nor any delay term may fall when a month gets later (found on Meera: 5 months late beat 2)."""
import json
import shutil

import joblib
import numpy as np
import pandas as pd
import pytest

from api import seed
from core.engine import Engine, IntegrityError
from core.features import CREDIT_FEATURES, features_credit
from training.common import sha_file
from training.monotone import (ARCHIVE, ART, DELAY_FEATURES, OUT, POLICIES, POLICY, REPLACED, STATES, TERMS,
                               delay_reversals, histories, history_features, term_reversals,
                               unused_to_late_reversals)

NONE = {f"month {i}": 0 for i in range(1, 7)}


def reversals(model):
    return {month: v["reversals"] for month, v in delay_reversals(model).items()}


def test_the_check_computes_history_features_like_the_core():
    index = histories()[np.random.default_rng(0).integers(0, 10**6, 500)]
    fast = history_features(index)
    for row, states in enumerate(STATES[index]):
        records = [{"record_id": str(i), "status": int(s), "bill": 1000.0, "paid": 500.0}
                   for i, s in enumerate(states)]
        real = features_credit(records, 10000, "a")
        assert {k: v[row] for k, v in fast.items()} == {k: real[k][0] for k in fast}


@pytest.fixture(scope="module")
def original():
    return joblib.load(ARCHIVE / "credit_ebm.joblib")


def term_values(model, feature):
    """The term's own points for 0..8, the only values a delay feature can take (counts stop at 6 and 3)."""
    top = {"late_months_6m": 6, "late_months_3m": 3}.get(feature, 8)
    grid = pd.DataFrame(np.zeros((top + 1, len(CREDIT_FEATURES))), columns=CREDIT_FEATURES)
    grid[feature] = np.arange(top + 1.0)
    return model.eval_terms(grid)[:, CREDIT_FEATURES.index(feature)]


def test_total_risk_never_falls_when_any_of_the_six_months_gets_later(engine):
    assert engine.manifest["credit"]["calibration"]["ebm"]["a"] > 0  # so the order of scores is the order of risk
    assert reversals(engine.ebm["credit"]) == NONE
    assert unused_to_late_reversals(engine.ebm["credit"]) == 0


@pytest.mark.parametrize("feature", DELAY_FEATURES)
def test_each_delay_term_never_falls_as_the_delay_grows(engine, feature):
    """Each term is shown to the person, so each must make sense alone, not only the total."""
    assert np.diff(term_values(engine.ebm["credit"], feature)).min() >= -1e-12
    assert feature not in term_reversals(engine.ebm["credit"])  # every bin, not only whole months


def test_the_checks_catch_the_original_model(original):
    assert all(reversals(original).values())
    assert term_reversals(original) == ["late_months_3m", "max_delay_6m", "delay_latest"]


def test_only_the_three_delay_terms_differ_from_the_original(engine, original):
    served = engine.ebm["credit"]
    assert np.array_equal(served.intercept_, original.intercept_)
    for name, new, old in zip(served.term_names_, served.term_scores_, original.term_scores_):
        assert np.array_equal(new, old) == (name not in TERMS), name


def test_the_engine_scores_a_later_month_as_at_least_as_risky(engine):
    """Through the real path: features, calibration, probability and band."""
    order = ["Approve", "Review", "Decline"]
    for person in seed.CREDIT.values():
        records = [{"record_id": m, "month": m, "status": s, "bill": float(b), "paid": float(q), "version": 1}
                   for m, s, b, q in person["records"]]
        for position in range(6):
            out = [engine.credit([{**r, "status": late} if i == position else r for i, r in enumerate(records)],
                                 person["limit"], "a")["credit"] for late in range(9)]
            assert np.diff([o["probability"] for o in out]).min() >= -1e-12
            assert np.diff([order.index(o["outcome"]) for o in out]).min() >= 0


@pytest.mark.parametrize("manifest,kind", [("credit_manifest.json", "credit"), ("credit_xgb_manifest.json", "xgb"),
                                           ("fraud_manifest.json", "fraud")])
def test_a_manifest_from_another_policy_is_refused(tmp_path, manifest, kind):
    shutil.copytree(ART, tmp_path / "art")
    body = json.loads((tmp_path / "art" / manifest).read_text())
    body["policy_sha256"] = "0" * 64
    (tmp_path / "art" / manifest).write_text(json.dumps(body))
    with pytest.raises(IntegrityError, match=f"the {kind} manifest"):
        Engine(artifacts=tmp_path / "art")


def test_served_credit_files_are_the_compared_candidate():
    for name in REPLACED:
        served = (POLICIES if name == POLICY else ART) / name
        if served.exists():  # parity rows are not in the repository
            assert sha_file(served) == sha_file(OUT / name), name

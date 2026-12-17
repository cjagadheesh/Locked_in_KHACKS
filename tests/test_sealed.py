"""The sealed pipeline's safeguards (T25, T32, T33, T35, T41), on synthetic data only.

Nothing here opens the real datasets or writes policies/freeze.json: every path is under tmp_path.
"""
import copy
import json

import numpy as np
import pandas as pd
import pytest

from api import seed
from core.features import FRAUD_INPUTS
from training import evaluate, freeze, select_demo
from training.common import CREDIT_TARGET, SealedDataError, credit_frame, guard_months, split_credit


def fake_credit(path, n=240):
    rng = np.random.default_rng(1)
    df = pd.DataFrame({"ID": np.arange(1, n + 1), "LIMIT_BAL": rng.choice([20000, 80000, 200000], n),
                       "SEX": rng.integers(1, 3, n), "AGE": rng.integers(21, 70, n),
                       CREDIT_TARGET: (rng.random(n) < 0.3).astype(int)})
    for name in ["PAY_0", *[f"PAY_{i}" for i in range(2, 7)]]:
        df[name] = rng.choice([-1, 0, 0, 1, 2], n)
    for i in range(1, 7):
        df[f"BILL_AMT{i}"] = rng.integers(0, 60000, n)
        df[f"PAY_AMT{i}"] = rng.integers(0, 60000, n)
    df.to_csv(path, index=False)
    return df


def fake_fraud(path, n=400):
    rng = np.random.default_rng(2)
    base = seed.FRAUD["arjun"]["application"]
    df = pd.DataFrame([{k: base[k] for k in FRAUD_INPUTS} for _ in range(n)])
    df["name_email_similarity"] = rng.random(n)
    df["current_address_months_count"] = rng.integers(1, 300, n)
    df["month"] = rng.choice([5, 6, 7], n)
    df["fraud_bool"] = (rng.random(n) < 0.1).astype(int)
    df["customer_age"] = rng.choice([20, 40, 60], n)
    df.to_csv(path, index=False)
    return df


def pointed_at(engine, dataset, path):
    """The engine, told that the synthetic file is its training file."""
    fake = copy.copy(engine)
    fake.manifest = copy.deepcopy(engine.manifest)
    fake.manifest[dataset]["data_sha256"] = evaluate.sha_file(path)
    if dataset == "credit":
        fake.manifest["credit"]["splits"] = split_credit(pd.read_csv(path))[1]
    return fake


@pytest.fixture
def frozen(tmp_path):
    path = tmp_path / "freeze.json"
    for dataset in ("credit", "fraud"):
        freeze.freeze(dataset, "test", f"FREEZE {dataset}", path)
    return path


def test_t32_training_code_cannot_read_the_credit_test_fold(tmp_path):
    df = fake_credit(tmp_path / "c.csv")
    splits, _ = split_credit(df)
    remaining = df.drop(index=splits["test_sealed"])
    credit_frame(remaining, splits["train"][:5])
    for frame in (df, df.copy()):
        with pytest.raises(SealedDataError):
            credit_frame(frame, splits["test_sealed"][:1])


def test_t41_months_six_and_seven_are_refused():
    guard_months(pd.DataFrame({"month": [0, 5]}))
    with pytest.raises(SealedDataError):
        guard_months(pd.DataFrame({"month": [5, 6]}))


def test_t33_nothing_is_read_without_a_matching_freeze(tmp_path, frozen):
    absent = tmp_path / "no-such-file.csv"  # reading it would raise FileNotFoundError instead
    for path in (tmp_path / "none.json", tmp_path / "changed.json"):
        if path.name == "changed.json":
            record = json.loads(frozen.read_text())
            record["credit"]["files"]["policies/credit-policy-v1.json"] = "0" * 64
            path.write_text(json.dumps(record))
        with pytest.raises(freeze.NotFrozen):
            evaluate.run("credit", absent, "UNSEAL credit", freeze_path=path, runs=tmp_path / "runs")
    with pytest.raises(evaluate.Refused, match="unseal"):
        evaluate.run("credit", absent, "yes", freeze_path=frozen, runs=tmp_path / "runs")
    assert not (tmp_path / "runs").exists()


def test_freeze_needs_a_confirmation_and_is_never_overwritten(tmp_path, frozen):
    with pytest.raises(freeze.NotFrozen, match="confirm"):
        freeze.freeze("credit", "test", "yes", tmp_path / "other.json")
    with pytest.raises(freeze.NotFrozen, match="already"):
        freeze.freeze("credit", "test", "FREEZE credit", frozen)


def test_another_data_file_is_refused(tmp_path, frozen, engine):
    fake_credit(tmp_path / "c.csv")
    with pytest.raises(evaluate.Refused, match="not the data file"):
        evaluate.run("credit", tmp_path / "c.csv", "UNSEAL credit", engine, frozen, tmp_path / "runs")


def test_credit_run_once_then_label_blind_selection(tmp_path, frozen, engine):
    data, runs, ids = tmp_path / "c.csv", tmp_path / "runs", tmp_path / "ids"
    fake_credit(data, n=900)
    fake = pointed_at(engine, "credit", data)
    with pytest.raises(evaluate.Refused, match="after the sealed"):
        select_demo.select(data, fake, runs, ids)

    record = json.loads(evaluate.run("credit", data, "UNSEAL credit", fake, frozen, runs, ids).read_text())
    results = record["results"]
    assert record["status"] == "complete" and results["test_rows"] == len(json.loads(
        (ids / "sealed_ids_credit.json").read_text()))
    assert {"roc_auc", "brier", "decline", "false_decline_by_age", "alert_yield", "ccf_sensitivity",
            "comparators", "offers"} <= set(results)
    with pytest.raises(evaluate.Refused, match="already evaluated"):
        evaluate.run("credit", data, "UNSEAL credit", fake, frozen, runs, ids)
    second = evaluate.run("credit", data, "UNSEAL credit", fake, frozen, runs, ids, rerun_reason="test")
    assert second.name == "sealed_credit_2.json" and json.loads(second.read_text())["rerun_reason"] == "test"

    # T35: the selection works on a file that has no label or protected columns at all
    blind = tmp_path / "blind.csv"
    pd.read_csv(data).drop(columns=[CREDIT_TARGET, "SEX", "AGE"]).to_csv(blind, index=False)
    assert select_demo.select(blind, fake, runs, ids) == select_demo.select(data, fake, runs, ids)


def test_fraud_run_uses_only_months_six_and_seven(tmp_path, frozen, engine):
    data = tmp_path / "f.csv"
    df = fake_fraud(data)
    path = evaluate.run("fraud", data, "UNSEAL fraud", pointed_at(engine, "fraud", data), frozen, tmp_path / "runs")
    results = json.loads(path.read_text())["results"]
    assert results["test_rows"] == int((df.month >= 6).sum()) and set(results["by_month"]) == {"6", "7"}


def test_t25_demo_accounts_are_not_dataset_accounts():
    assert evaluate.demo_accounts() and not any(a.removeprefix("acct-").isdigit() for a in evaluate.demo_accounts())

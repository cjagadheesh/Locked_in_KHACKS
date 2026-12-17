"""The sealed pipeline's safeguards (T25, T32, T33, T35, T41), on synthetic data only.

Nothing here opens the real datasets or writes policies/freeze.json: every path is under tmp_path.
"""
import copy
import json
import shutil
import subprocess
import sys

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
        select_demo.select(data, fake, runs, ids, frozen)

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



@pytest.fixture
def evaluated(tmp_path, frozen, engine):
    """A finished run on synthetic data: (arguments for select, run file, IDs file)."""
    data, runs, ids = tmp_path / "c.csv", tmp_path / "runs", tmp_path / "ids"
    fake_credit(data, n=900)
    fake = pointed_at(engine, "credit", data)
    run = evaluate.run("credit", data, "UNSEAL credit", fake, frozen, runs, ids)
    return [data, fake, runs, ids, frozen], run, ids / "sealed_ids_credit.json"


def test_t35_selection_is_label_blind_and_names_its_run(evaluated, monkeypatch):
    args, run, ids = evaluated
    seen, real = [], pd.read_csv

    def spy(*a, **kw):
        seen.append(real(*a, **kw))
        return seen[-1]

    monkeypatch.setattr(select_demo.pd, "read_csv", spy)
    choice = select_demo.select(*args)
    assert [set(df) for df in seen] == [set(select_demo.COLUMNS)]
    assert not {CREDIT_TARGET, "SEX", "AGE", "EDUCATION", "MARRIAGE"} & set(select_demo.COLUMNS)
    assert choice["id"] in json.loads(ids.read_text())
    assert (choice["run"], choice["run_sha256"]) == (run.name, evaluate.sha_file(run))
    assert choice == select_demo.select(*args)


def edit(path, change):
    body = json.loads(path.read_text())
    body = change(body) or body
    path.write_text(json.dumps(body))


@pytest.mark.parametrize("reason,change", [
    ("did not finish", lambda args, run, ids: edit(run, lambda r: r.update(status="started"))),
    ("another freeze", lambda args, run, ids: edit(run, lambda r: r["freeze"].update(frozen_by="someone else"))),
    ("another model or policy", lambda args, run, ids: args[1].manifest["xgb"]["calibration"].update(b=9.0)),
    ("not the evaluated data file", lambda args, run, ids: args[0].write_text(args[0].read_text() + "\n")),
    ("not the evaluated ones", lambda args, run, ids: edit(ids, lambda i: i[1:])),
    ("not the evaluated ones", lambda args, run, ids: edit(ids, lambda i: [*i[1:], 10**6])),
    ("disagree with the alert yield", lambda args, run, ids: edit(run, lambda r: r["results"]["alert_yield"][
        "of_those_reversing"].update(count=0 if r["results"]["alert_yield"]["of_those_reversing"]["count"] else 1))),
])
def test_selection_is_refused_when_it_does_not_match_the_evaluation(evaluated, reason, change):
    args, run, ids = evaluated
    change(args, run, ids)
    with pytest.raises(evaluate.Refused, match=reason):
        select_demo.select(*args)
    assert not (ids.parent / "demo_selection.json").exists()


def test_selection_uses_the_latest_run_and_not_an_older_complete_one(evaluated):
    args, run, _ = evaluated
    (run.parent / "sealed_credit_10.json").write_text(json.dumps({"status": "started"}))  # a crashed rerun
    with pytest.raises(evaluate.Refused, match="sealed_credit_10.json did not finish"):
        select_demo.select(*args)


def test_the_freeze_covers_everything_the_evaluation_runs(engine):
    """Every project module loaded by the evaluation and the selection, and every file the engine opens."""
    code = ("import sys, training.evaluate, training.select_demo; from pathlib import Path; root = Path.cwd(); "
            "print(*[Path(m.__file__).relative_to(root).as_posix() for m in list(sys.modules.values()) "
            "if getattr(m, '__file__', None) and Path(m.__file__).is_relative_to(root) and '.venv' not in m.__file__])")
    loaded = set(subprocess.run([sys.executable, "-c", code], cwd=freeze.ROOT, capture_output=True, text=True,
                                check=True).stdout.split())
    assert {"core/adapters.py", "core/reasons.py", "core/canonical.py", "training/common.py"} <= loaded
    assert loaded <= set(freeze.shas("credit"))
    for dataset in ("credit", "fraud"):
        covered = set(freeze.shas(dataset))
        assert {m for m in loaded if m != "training/select_demo.py"} <= covered
        assert {f"artifacts/{dataset}_{f}" for f in ("ebm.joblib", "lr.joblib", "manifest.json", "policy.json")} <= covered
        assert {f"policies/{dataset}-policy-v1.json", "requirements.txt"} <= covered
    assert {"artifacts/credit_xgb.json", "artifacts/credit_xgb_manifest.json",
            "policies/recs-catalogue-v1.json"} <= set(freeze.shas("credit"))


@pytest.mark.parametrize("path", ["core/reasons.py", "core/adapters.py", "training/common.py", "training/evaluate.py",
                                  "artifacts/credit_policy.json", "requirements.txt", "core/added_later.py"])
def test_changing_or_adding_a_covered_file_breaks_the_freeze(tmp_path, monkeypatch, path):
    root = tmp_path / "repo"
    for name in {f for dataset in freeze.FILES for f in freeze.shas(dataset)}:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(freeze.ROOT / name, root / name)
    monkeypatch.setattr(freeze, "ROOT", root)
    freeze.freeze("credit", "test", "FREEZE credit", tmp_path / "f.json")
    assert freeze.verify("credit", tmp_path / "f.json")
    with open(root / path, "a") as f:
        f.write("\n")
    with pytest.raises(freeze.NotFrozen, match=path):
        freeze.verify("credit", tmp_path / "f.json")


def test_other_package_versions_break_the_freeze(frozen, monkeypatch):
    installed = freeze.packages()
    assert "not installed" not in installed.values() and {"python", "numpy", "xgboost-cpu"} <= set(installed)
    monkeypatch.setattr(freeze, "packages", lambda: {**installed, "numpy": "9.9"})
    with pytest.raises(freeze.NotFrozen, match="numpy"):
        freeze.verify("credit", frozen)


def test_fraud_run_uses_only_months_six_and_seven(tmp_path, frozen, engine):
    data = tmp_path / "f.csv"
    df = fake_fraud(data)
    path = evaluate.run("fraud", data, "UNSEAL fraud", pointed_at(engine, "fraud", data), frozen, tmp_path / "runs")
    results = json.loads(path.read_text())["results"]
    assert results["test_rows"] == int((df.month >= 6).sum()) and set(results["by_month"]) == {"6", "7"}


def test_t25_demo_accounts_are_not_dataset_accounts():
    assert evaluate.demo_accounts() and not any(a.removeprefix("acct-").isdigit() for a in evaluate.demo_accounts())

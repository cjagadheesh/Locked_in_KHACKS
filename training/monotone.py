"""The monotonic credit EBM: built from the Kaggle-trained one, compared with it, then promoted.

    .venv/bin/python -m training.monotone --data data/UCI_Credit_Card.csv              # build and compare
    .venv/bin/python -m training.monotone --data data/UCI_Credit_Card.csv --promote    # and serve it if nothing regressed

The first form writes only artifacts/archive/credit-original/ (once) and artifacts/candidates/monotone/. --promote
copies the candidate over the served credit files and rewrites disagreement_analysis.json. The fraud files, the
XGBoost model and its calibration never change; only XGBoost's comparison with the EBM does.
Platt calibration and thresholds come from the calibration fold; every comparison is on the validation fold.
The sealed test fold is dropped on load.
"""
import argparse
import copy
import json
import shutil
import subprocess
import sys
import tempfile
from collections import Counter
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
import xgboost as xgb
from interpret.glassbox import ExplainableBoostingClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import average_precision_score, brier_score_loss, roc_auc_score

from core.change import alerts as find_alerts
from core.engine import Engine
from core.features import CREDIT_FEATURES
from core.multiplicity import credit_band
from core.scanner import scan
from training.common import (VERSIONS, credit_frame, platt_margin, quality, sha_file, sha_obj, sigmoid,
                             split_credit)

ROOT = Path(__file__).resolve().parents[1]
ART, POLICIES = ROOT / "artifacts", ROOT / "policies"
OUT = ART / "candidates" / "monotone"
ARCHIVE = ART / "archive" / "credit-original"
POLICY = "credit-policy-v1.json"
REPLACED = ["credit_ebm.joblib", "credit_manifest.json", "credit_policy.json", "credit_xgb_manifest.json",
            "credit_parity.json", "credit_xgb_parity.json", POLICY]
DELAY_FEATURES = ["late_months_6m", "late_months_3m", "max_delay_6m", "delay_latest"]
TERMS = ("late_months_3m", "max_delay_6m", "delay_latest")  # late_months_6m already only rises
BANDS = ("Approve", "Review", "Decline")


def monotonize(model, terms=TERMS):
    """A monotone copy; the model passed in is unchanged."""
    out = copy.deepcopy(model)
    for term in terms:
        out.monotonize(term, increasing=True)
    return out


# ---------------------------------------------------------------- exhaustive monotonicity check
# A month is one of: -2 (card not used), 0 (on time; -1 and 0 give identical features), 1..8 months late.
STATES = np.array([-2, 0, 1, 2, 3, 4, 5, 6, 7, 8])


def histories():
    """All 10^6 six-month histories as state indices, oldest month first."""
    return np.indices((len(STATES),) * 6).reshape(6, -1).T


def history_features(index):
    """The five features that depend on repayment status, exactly as core.features computes them."""
    status = STATES[index]
    delay = np.maximum(status, 0)
    return {"late_months_6m": (status >= 1).sum(1), "late_months_3m": (status[:, 3:] >= 1).sum(1),
            "max_delay_6m": delay.max(1), "delay_latest": delay[:, 5], "no_use_months": (status == -2).sum(1)}


def status_logit(model, index):
    """The part of the margin that repayment status controls (main effects only, so the rest cancels)."""
    features = history_features(index)
    total = 0.0
    for name, values in features.items():
        term = CREDIT_FEATURES.index(name)
        grid = pd.DataFrame(np.zeros((9, len(CREDIT_FEATURES))), columns=CREDIT_FEATURES)
        grid[name] = np.arange(9.0)
        total = total + model.eval_terms(grid)[:, term][values]
    return total


def delay_reversals(model):
    """Per month position (oldest first): one step later that lowers the risk. Calibration has a > 0."""
    index = histories()
    score = status_logit(model, index).reshape((len(STATES),) * 6)
    out = {}
    for position in range(6):
        later = np.moveaxis(score, position, 0)[1:]  # states 0 (on time) .. 8
        steps = np.diff(later, axis=0)
        out[f"month {position + 1}"] = {"comparisons": int(steps.size), "reversals": int((steps < -1e-12).sum()),
                                        "worst_logit_drop": float(min(steps.min(), 0.0))}
    return out


def term_reversals(model):
    """Delay terms whose own contribution falls anywhere as the delay grows (missing and unknown bins left out)."""
    return [f for f in DELAY_FEATURES
            if np.diff(model.term_scores_[CREDIT_FEATURES.index(f)][1:-1]).min() < -1e-12]


def unused_to_late_reversals(model):
    """Informational: a month going from "card not used" to late."""
    score = status_logit(model, histories()).reshape((len(STATES),) * 6)
    count = 0
    for position in range(6):
        moved = np.moveaxis(score, position, 0)
        count += int((moved[2:] - moved[0:1] < -1e-12).sum())
    return count


# ---------------------------------------------------------------- comparison
def evaluate(model, X_ca, y_ca, raw_ca, X_va, y_va, policy):
    cal = platt_margin(model.decision_function(X_ca), y_ca)
    prob = lambda X: sigmoid(cal["a"] * model.decision_function(X) + cal["b"])
    p_ca, p = prob(X_ca), prob(X_va)
    bill = np.array([max(r["records"][5]["bill"], 0) for r in raw_ca])
    limit = np.array([r["limit"] for r in raw_ca])
    el_rate = p_ca * policy["lgd"] * (bill + policy["ccf"] * np.maximum(limit - bill, 0)) / limit
    thresholds = {"review_pd": float(np.quantile(p_ca, 0.60)), "decline_pd": float(np.quantile(p_ca, 0.85)),
                  "tier_el_rate_cuts": [float(np.quantile(el_rate, q)) for q in (0.5, 0.8, 0.95)]}
    edges = np.quantile(p, np.linspace(0, 1, 11))[1:-1]
    which = np.searchsorted(edges, p, side="right")
    bins = [(int((which == b).sum()), float(p[which == b].mean()), float(y_va[which == b].mean()))
            for b in np.unique(which)]
    logit = np.log(p / (1 - p))
    slope = LogisticRegression(C=1e10, max_iter=1000).fit(logit.reshape(-1, 1), y_va)
    band = np.array([credit_band(v, thresholds) for v in p])
    return {"calibration": cal, "thresholds": thresholds, "p": p, "band": band, "metrics": {
        "roc_auc": float(roc_auc_score(y_va, p)), "pr_auc": float(average_precision_score(y_va, p)),
        "brier": float(brier_score_loss(y_va, p)),
        "ece": float(sum(n * abs(a - b) for n, a, b in bins) / len(p)),
        "max_reliability_gap": float(max(abs(a - b) for _, a, b in bins)),
        "validation_slope": float(slope.coef_[0, 0]), "validation_intercept": float(slope.intercept_[0])}}


def rates(y, band, who):
    declined = band == "Decline"
    sex = np.where(who.SEX == 1, "male", "female")
    age = np.select([who.AGE < 30, who.AGE < 40, who.AGE < 50], ["<30", "30-39", "40-49"], "50+")
    by = lambda groups, mask, flag: {str(g): {"n": int(((groups == g) & mask).sum()),
                                              "rate": float(flag[(groups == g) & mask].mean())}
                                     for g in sorted(set(groups))}
    everyone = np.ones(len(y), bool)
    return {
        "bands": {b: {"share": float((band == b).mean()), "default_rate": float(y[band == b].mean())}
                  for b in BANDS},
        "decline": {"count": int(declined.sum()), "precision": float(y[declined].mean()),
                    "recall": float(declined[y == 1].mean()), "false_decline_rate": float(declined[y == 0].mean()),
                    "false_declines": int((declined & (y == 0)).sum())},
        "false_decline_by_sex": by(sex, y == 0, declined), "false_decline_by_age": by(age, y == 0, declined),
        "approval_by_sex": by(sex, everyone, band == "Approve"),
        "approval_by_age": by(age, everyone, band == "Approve")}


def disagreement(band, other):
    return {"count": int((band != other).sum()), "rate": float((band != other).mean()),
            "approve_vs_decline": int((((band == "Approve") & (other == "Decline"))
                                       | ((band == "Decline") & (other == "Approve"))).sum()),
            "cells": {f"{a} / XGB {b}": int(n) for (a, b), n in sorted(Counter(zip(band, other)).items()) if a != b}}


def serving(engine, raws):
    """Recommendations and alerts as the running system would produce them, for every validation case."""
    shown, offered, broken, alerts_ = [], Counter(), Counter(), Counter()
    tiers, people = [], Counter()
    for raw in raws:
        records, limit, account = raw["records"], raw["limit"], raw["account_id"]
        out = engine.credit(records, limit, account)
        actions = out["recs"]["recs"]["actions"][:3]
        shown.append(tuple(a["id"] for a in actions))
        tiers.append(out["risk"]["outcome"])
        people["needs a person"] += out["credit"]["requires_human"]
        people["models disagree"] += "models_disagree" in out["credit"]["human_review_reasons"]
        offered.update(a["id"] for a in actions)
        offered["any"] += bool(actions)
        offered["with_estimate"] += any(a["estimated_points_change"] is not None for a in actions)
        for a in out["recs"]["recs"]["actions"]:
            broken["estimate under 2 points"] += a["estimated_points_change"] is not None and (
                a["estimated_points_change"] > -2)
            broken["A1 while not late"] += a["id"] == "A1" and records[-1]["status"] < 1
            broken["A6 without Approve and Low"] += a["id"] == "A6" and (
                (out["credit"]["outcome"], out["risk"]["outcome"]) != ("Approve", "Low"))
        if not any(h["rule"] == "S1" for h in scan(records)):
            continue
        for a in find_alerts(engine, records, limit, account):
            if a["rule"] != "S1":
                continue
            alerts_["S1 alerts"] += 1
            alerts_[a["alert_class"]] += 1
            credit = a["effects"][0]
            alerts_["would leave Decline"] += credit["old_outcome"] == "Decline" and credit["new_outcome"] != "Decline"
            alerts_["correction raises credit risk"] += (credit["points_change"] or 0) > 1e-9
    n = len(raws)
    return shown, np.array(tiers), {
        "share_shown": {k: v / n for k, v in sorted(offered.items())},
        "suitability_violations": {k: int(broken[k]) for k in ("estimate under 2 points", "A1 while not late",
                                                                "A6 without Approve and Low")},
        "human_review": dict(people), "alerts": dict(alerts_)}


def persona_sweep(engine):
    from api import seed

    out = {}
    for name, p in seed.CREDIT.items():
        records = [{"record_id": f"acct-{name}-{m}", "month": m, "status": s, "bill": float(b), "paid": float(q),
                    "version": 1} for m, s, b, q in p["records"]]
        rows = {}
        for status in (-1, 1, 2, 3, 4, 5, 6, 8):
            changed = records[:-1] + [{**records[-1], "status": status}]
            result = engine.credit(changed, p["limit"], f"acct-{name}")
            credit = result["credit"]
            rows[str(status)] = {"pd": credit["probability"], "outcome": credit["outcome"],
                                 "tier": result["risk"]["outcome"], "xgb": credit["second_opinion"]["band"],
                                 "actions": [a["id"] for a in result["recs"]["recs"]["actions"][:3]]}
        now = engine.credit(records, p["limit"], f"acct-{name}")
        out[name] = {"recorded_status": records[-1]["status"], "by_september_status": rows,
                     "outcome": now["credit"]["outcome"], "pd": now["credit"]["probability"],
                     "tier": now["risk"]["outcome"], "human_review": now["credit"]["human_review_reasons"],
                     "alerts": [{"class": a["alert_class"], "effects": [
                         f"{e['decision_type']}: {e['old_outcome']} -> {e['new_outcome']}" for e in a["effects"]]}
                         for a in find_alerts(engine, records, p["limit"], f"acct-{name}")]}
    return out


def archive_original():
    """Keeps the Kaggle-trained credit files. Written once, never overwritten."""
    if ARCHIVE.exists():
        return
    assert "derived_from" not in json.loads((ART / "credit_manifest.json").read_text()), "the served model is derived"
    ARCHIVE.mkdir(parents=True)
    for name in [*REPLACED, "disagreement_analysis.json"]:
        shutil.copy2((POLICIES if name == POLICY else ART) / name, ARCHIVE / name)


def overlay_engine(path, tmp):
    """The real Engine with the credit files in `path` and everything else as served."""
    art, pol = Path(tmp) / "artifacts", Path(tmp) / "policies"
    shutil.copytree(ART, art, ignore=shutil.ignore_patterns("candidates", "archive"))
    shutil.copytree(POLICIES, pol)
    for name in REPLACED:
        shutil.copy(path / name, (pol if name == POLICY else art) / name)
    return Engine(art, pol)


def manifest_validation(y, p, band, who):
    """The same fields training/train.py writes."""
    report = rates(y, band, who)
    flags = lambda table: {g: {"n": v["n"], "false_flag_rate": v["rate"]} for g, v in table.items()}
    declined = band == "Decline"
    return {"label": "validation fold, not sealed test", **quality(y, p), "bands": report["bands"],
            "decline": {"share": float(declined.mean()), "precision": report["decline"]["precision"],
                        "recall": report["decline"]["recall"], "fpr": report["decline"]["false_decline_rate"]},
            "false_decline_by_sex": flags(report["false_decline_by_sex"]),
            "false_decline_by_age": flags(report["false_decline_by_age"])}


def xgb_comparison(band, other):
    """The disagreement block training/train_challenger.py writes."""
    differ = band != other
    return {"label": "validation fold, not sealed test", "n": len(band), "rate": float(differ.mean()),
            "count": int(differ.sum()), "approve_vs_decline": disagreement(band, other)["approve_vs_decline"],
            "involving_decline": int((differ & ((band == "Decline") | (other == "Decline"))).sum()),
            "ebm_by_xgb": {a: {b: int(((band == a) & (other == b)).sum()) for b in BANDS} for a in BANDS}}


def write_candidate(model, result, X_va, y_va, who, xgb_p, competing, path=OUT):
    """Every credit file that depends on the EBM or its thresholds. The policy files come first: both manifests
    record the SHA of the policy they were computed under."""
    path.mkdir(parents=True, exist_ok=True)
    put = lambda name, body: (path / name).write_text(json.dumps(body, indent=1, sort_keys=True) + "\n")
    original = lambda name: json.loads((ARCHIVE / name).read_text())

    trained = {**original("credit_policy.json"), **result["thresholds"]}
    put("credit_policy.json", trained)
    put(POLICY, {**original(POLICY), **result["thresholds"]})
    joblib.dump(model, path / "credit_ebm.joblib")

    manifest = original("credit_manifest.json")
    residual = np.abs(model.eval_terms(X_va).sum(1) + np.ravel(model.intercept_)[0] - model.decision_function(X_va))
    assert residual.max() <= 1e-9, "the explanation no longer adds up to the score"
    manifest["derived_from"] = {
        "credit_ebm.joblib": manifest["artifacts"]["credit_ebm.joblib"], "policy_sha256": manifest["policy_sha256"],
        "method": f"monotonize({', '.join(TERMS)}, increasing=True)", "versions": VERSIONS,
        "additivity_max_residual": float(residual.max()),
        "note": "selection and versions describe the source model; calibration, validation and policy are this one's"}
    manifest["artifacts"]["credit_ebm.joblib"] = sha_file(path / "credit_ebm.joblib")
    manifest["calibration"]["ebm"] = result["calibration"]
    manifest["policy_sha256"] = sha_obj(trained)
    manifest["validation"] = manifest_validation(y_va, result["p"], result["band"], who)
    put("credit_manifest.json", manifest)

    second = original("credit_xgb_manifest.json")
    other = np.array([credit_band(v, trained) for v in xgb_p])
    assert abs(quality(y_va, xgb_p)["roc_auc"] - second["validation"]["xgb"]["roc_auc"]) < 1e-9, "XGBoost changed"
    second.update(policy_sha256=sha_obj(trained), disagreement=xgb_comparison(result["band"], other),
                  competing_models=competing,
                  compared_with={"credit_ebm.joblib": manifest["artifacts"]["credit_ebm.joblib"]})
    second["validation"]["ebm"] = quality(y_va, result["p"])
    put("credit_xgb_manifest.json", second)

    rows = original("credit_parity.json")
    X = X_va.iloc[:len(rows)]
    put("credit_parity.json", [{**row, "logit": float(z)} for row, z in zip(rows, model.decision_function(X))])
    put("credit_xgb_parity.json", [{**row, "second_band": str(b)} for row, b in
                                   zip(original("credit_xgb_parity.json"), other)])


def material_regressions(report, name="candidate"):
    """Reasons not to promote. Empty means it may be promoted."""
    old, new, out = report["models"]["original"], report["models"][name], []
    ci = new["difference_ci95"]
    out += [f"{k} is worse, 95% interval {ci[k]}" for k in ("roc_auc", "pr_auc") if ci[k][1] < 0]
    out += [f"brier is worse, 95% interval {ci['brier']}"] if ci["brier"][0] > 0 else []
    for key in ("ece", "max_reliability_gap"):
        if new["metrics"][key] > old["metrics"][key] + 0.005:
            out.append(f"{key} rose by more than 0.005")
    for key, sign in (("false_decline_by_sex", 1), ("false_decline_by_age", 1), ("approval_by_sex", -1),
                      ("approval_by_age", -1)):
        out += [f"{key}: {g} is worse by more than 0.5 points" for g in old[key]
                if sign * (new[key][g]["rate"] - old[key][g]["rate"]) > 0.005]
    if new["decline"]["false_decline_rate"] > old["decline"]["false_decline_rate"] + 0.005:
        out.append("false declines rose by more than 0.5 points")
    if any(v["reversals"] for v in new["delay_reversals"].values()) or new["term_reversals"]:
        out.append("a later month can still lower the risk or a term")
    if not new["xgb_still_competing"] or new["xgb_disagreement"]["approve_vs_decline"]:
        out.append("XGBoost no longer works as the second opinion")
    if new["xgb_disagreement"]["rate"] > old["xgb_disagreement"]["rate"] + 0.005:
        out.append("XGBoost disagreement rose by more than 0.5 points")
    before, after = report["serving"]["original"], report["serving"][name]
    out += [f"unsuitable recommendation: {k}" for k, v in after["suitability_violations"].items() if v]
    out += [f"share shown {k} moved by more than 1 point" for k, v in before["share_shown"].items()
            if abs(after["share_shown"].get(k, 0) - v) > 0.01]
    if after["alerts"]["correction raises credit risk"] > before["alerts"]["correction raises credit risk"]:
        out.append("a correction can raise credit risk")
    if after["alerts"]["material"] < 0.98 * before["alerts"]["material"]:
        out.append("more than 2% of material alerts are lost")
    for person, was in report["personas"]["original"].items():
        now = report["personas"][name][person]
        out += [f"{person}: {k} changed" for k in ("outcome", "tier", "human_review", "alerts") if now[k] != was[k]]
    return out


def promote():
    """Copies the candidate over the served credit files, then recomputes the disagreement analysis."""
    report = json.loads((OUT / "comparison.json").read_text())
    assert not report["material_regressions"], report["material_regressions"]
    assert not (POLICIES / "freeze.json").exists(), "policies are frozen: the served model may not change"
    with tempfile.TemporaryDirectory() as tmp:
        overlay_engine(OUT, tmp)  # every hash and threshold is checked before anything is replaced
    for name in REPLACED:
        shutil.copy(OUT / name, (POLICIES if name == POLICY else ART) / name)
    subprocess.run([sys.executable, "training/analyze_disagreement.py"], cwd=ROOT, check=True,
                   stdout=subprocess.DEVNULL)


def main(data):
    archive_original()
    with tempfile.TemporaryDirectory() as tmp:
        engine = overlay_engine(ARCHIVE, tmp)
    manifest = engine.manifest["credit"]
    df = pd.read_csv(data)
    splits, entries = split_credit(df)
    assert entries == manifest["splits"], "splits differ from the training run"
    df = df.drop(index=splits["test_sealed"])  # sealed: nothing below can see it
    X_tr, y_tr, _ = credit_frame(df, splits["train"])
    X_ca, y_ca, raw_ca = credit_frame(df, splits["calibration"])
    X_va, y_va, raw_va = credit_frame(df, splits["validation"])
    who = df.loc[splits["validation"]]
    policy = engine.policy["credit"]

    served = engine.ebm["credit"]
    params = manifest["selection"]["ebm_params"]
    native = ExplainableBoostingClassifier(
        feature_types=["continuous"] * len(CREDIT_FEATURES), interactions=0, max_bins=256, min_samples_leaf=2,
        random_state=7, n_jobs=-1, monotone_constraints=[int(f in DELAY_FEATURES) for f in CREDIT_FEATURES],
        **params).fit(X_tr, y_tr)
    models = {"original": served, "candidate": monotonize(served),
              "two_terms": monotonize(served, ("max_delay_6m", "delay_latest")),
              "native_monotone": native}

    xgb_cal = engine.manifest["xgb"]["calibration"]
    xgb_p = sigmoid(xgb_cal["a"] * engine.xgb.predict(xgb.DMatrix(X_va), output_margin=True) + xgb_cal["b"])
    lr = joblib.load(ART / "credit_lr.joblib")
    lr_cal = manifest["calibration"]["lr"]
    p_lr = sigmoid(lr_cal["a"] * lr.decision_function(X_va) + lr_cal["b"])
    others = {"xgb": xgb_p, "lr": p_lr}

    results = {name: evaluate(m, X_ca, y_ca, raw_ca, X_va, y_va, policy) for name, m in models.items()}
    base = results["original"]
    for name, r in results.items():
        xgb_band = np.array([credit_band(v, r["thresholds"]) for v in xgb_p])
        r["report"] = {"thresholds": r["thresholds"], "platt": r["calibration"], "metrics": r["metrics"],
                       **rates(y_va, r["band"], who), "xgb_disagreement": disagreement(r["band"], xgb_band),
                       "delay_reversals": delay_reversals(models[name]),
                       "unused_to_late_reversals": unused_to_late_reversals(models[name]),
                       "term_reversals": term_reversals(models[name]),
                       "band_changes": {f"{a} -> {b}": int(n) for (a, b), n in sorted(
                           Counter(zip(base["band"], r["band"])).items()) if a != b},
                       "max_abs_pd_change": float(np.abs(r["p"] - base["p"]).max()),
                       "rows_with_any_pd_change_over_1_point": int((np.abs(r["p"] - base["p"]) > 0.01).sum())}
        scores = {"ebm": r["metrics"], **{k: {"roc_auc": float(roc_auc_score(y_va, v)),
                                              "pr_auc": float(average_precision_score(y_va, v))}
                                          for k, v in others.items()}}
        r["report"]["xgb_still_competing"] = bool(all(
            max(scores["ebm"][k], scores["xgb"][k]) - scores[n][k] <= 0.015
            for n in ("ebm", "xgb") for k in ("roc_auc", "pr_auc"))
            and min(scores["ebm"]["roc_auc"], scores["xgb"]["roc_auc"]) > scores["lr"]["roc_auc"])

    rng = np.random.default_rng(0)
    draws = [rng.integers(0, len(y_va), len(y_va)) for _ in range(1000)]
    for name in ("candidate", "two_terms", "native_monotone"):
        p, q = results[name]["p"], base["p"]
        results[name]["report"]["difference_ci95"] = {
            key: [float(v) for v in np.quantile([metric(y_va[i], p[i]) - metric(y_va[i], q[i]) for i in draws],
                                                [0.025, 0.975])]
            for key, metric in (("roc_auc", roc_auc_score), ("pr_auc", average_precision_score),
                                ("brier", brier_score_loss))}

    write_candidate(models["candidate"], results["candidate"], X_va, y_va, who, xgb_p,
                    results["candidate"]["report"]["xgb_still_competing"])
    with tempfile.TemporaryDirectory() as tmp:
        new_engine = overlay_engine(OUT, tmp)
        before, tiers_before, served_before = serving(engine, raw_va)
        after, tiers_after, served_after = serving(new_engine, raw_va)
        report = {"label": "validation fold, not sealed test", "n": len(y_va),
                  "models": {name: r["report"] for name, r in results.items()},
                  "serving": {"original": served_before, "candidate": served_after,
                              "shown_actions_changed": int(sum(a != b for a, b in zip(before, after))),
                              "risk_tier_changed": int((tiers_before != tiers_after).sum())},
                  "personas": {"original": persona_sweep(engine), "candidate": persona_sweep(new_engine)}}
    report["material_regressions"] = material_regressions(report)
    (OUT / "comparison.json").write_text(json.dumps(report, indent=1) + "\n")
    print("wrote", OUT / "comparison.json", "| material regressions:", report["material_regressions"] or "none")


if __name__ == "__main__":
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("--data", required=True)
    a.add_argument("--promote", action="store_true")
    args = a.parse_args()
    main(args.data)
    if args.promote:
        promote()

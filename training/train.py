"""Train the credit and fraud models (plan §8-§9). The Kaggle notebook is core/features.py + training/common.py + this file.

Sealed data (credit test fold, fraud months 6-7) is dropped on load and never scored.
"""
import json, os, sys

if "features_credit" not in globals():
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from core.features import (CREDIT_FEATURES, FRAUD_CATEGORICAL, FRAUD_INPUTS,
                               features_credit, features_fraud)
    from training.common import *  # noqa: F403

import joblib, numpy as np, pandas as pd
from interpret.glassbox import ExplainableBoostingClassifier
from sklearn.compose import ColumnTransformer
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import roc_auc_score
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler

BOOT = int(os.environ.get("SUDHAAR_BOOT", "1000"))


def recall_at_fpr(y, p, fpr=0.05):
    return float((p[y == 1] > np.quantile(p[y == 0], 1 - fpr)).mean())


def bootstrap_diff(y, p_a, p_b, metric):
    rng, diffs = np.random.default_rng(0), []
    for _ in range(BOOT):
        i = rng.integers(0, len(y), len(y))
        diffs.append(metric(y[i], p_a[i]) - metric(y[i], p_b[i]))
    return [float(np.quantile(diffs, 0.025)), float(np.quantile(diffs, 0.975))]


def lr_model(numeric, categorical):
    parts = [("num", Pipeline([("fill", SimpleImputer(strategy="median", add_indicator=True)),
                               ("scale", StandardScaler())]), numeric)]
    if categorical:
        parts.append(("cat", OneHotEncoder(handle_unknown="ignore"), categorical))
    return Pipeline([("prep", ColumnTransformer(parts)), ("lr", LogisticRegression(max_iter=3000))])


def ebm_model(columns, categorical, outer_bags, learning_rate):
    return ExplainableBoostingClassifier(
        feature_types=["nominal" if c in categorical else "continuous" for c in columns],
        interactions=0, outer_bags=outer_bags, learning_rate=learning_rate, max_bins=256,
        min_samples_leaf=2, random_state=7, n_jobs=-1)


def train_and_select(tag, X_tr, y_tr, X_va, y_va, categorical, metric, metric_name):
    """LR baseline and a small EBM grid; EBM is used unless it is clearly worse than LR (§9.2)."""
    lr = lr_model([c for c in X_tr if c not in categorical], categorical).fit(X_tr, y_tr)
    p_lr = lr.predict_proba(X_va)[:, 1]
    log(tag, "LR", metric_name, round(metric(y_va, p_lr), 4))
    best, grid = None, []
    for bags in (8, 14):
        for rate in (0.015, 0.05):
            m = ebm_model(list(X_tr), categorical, bags, rate).fit(X_tr, y_tr)
            score = metric(y_va, m.predict_proba(X_va)[:, 1])
            grid.append({"outer_bags": bags, "learning_rate": rate, metric_name: score})
            log(tag, "EBM", grid[-1])
            if best is None or score > best[0]:
                best = (score, m, bags, rate)
    ebm = best[1]
    ci = bootstrap_diff(y_va, ebm.predict_proba(X_va)[:, 1], p_lr, metric)
    chosen = "ebm" if ci[1] >= 0 else "lr"
    residual = float(np.max(np.abs(
        ebm.eval_terms(X_va).sum(1) + np.ravel(ebm.intercept_)[0] - ebm.decision_function(X_va))))
    assert residual <= 1e-9, f"additivity failed: {residual}"
    report = {"metric": metric_name, "lr": metric(y_va, p_lr), "ebm": best[0], "ebm_minus_lr_ci95": ci,
              "decision_model": chosen, "ebm_grid": grid,
              "ebm_params": {"outer_bags": best[2], "learning_rate": best[3]},
              "additivity_max_residual": residual}
    return {"ebm": ebm, "lr": lr}, chosen, report


def platt(model, X, y):
    return platt_margin(model.decision_function(X), y)


def prob(model, cal, X):
    return sigmoid(cal["a"] * model.decision_function(X) + cal["b"])


def at_threshold(y, flagged):
    tp = int((flagged & (y == 1)).sum())
    return {"share": float(flagged.mean()), "precision": tp / max(int(flagged.sum()), 1),
            "recall": tp / max(int((y == 1).sum()), 1), "fpr": float(flagged[y == 0].mean())}


def false_rate_by_group(y, flagged, groups):
    out = {}
    for g in sorted(set(groups)):
        m = (groups == g) & (y == 0)
        out[str(g)] = {"n": int(m.sum()), "false_flag_rate": float(flagged[m].mean())}
    return out


def parity_rows(raws, model, X):
    z = model.decision_function(X)
    return [{"input": raw, "logit": float(v)} for raw, v in zip(raws, z)]


# ---------------------------------------------------------------- credit
def credit():
    path = find("UCI_Credit_Card.csv")
    df = pd.read_csv(path)
    target = CREDIT_TARGET
    splits, manifest_splits = split_credit(df)
    tr_i, va_i, cal_i = splits["train"], splits["validation"], splits["calibration"]
    df = df.drop(index=splits["test_sealed"])  # sealed: nothing below can see it

    X_tr, y_tr, _ = credit_frame(df, tr_i)
    X_va, y_va, raw_va = credit_frame(df, va_i)
    X_ca, y_ca, raw_ca = credit_frame(df, cal_i)
    log("credit splits", {k: v["n"] for k, v in manifest_splits.items()})

    models, chosen, selection = train_and_select(
        "credit", X_tr, y_tr, X_va, y_va, [], roc_auc_score, "val_roc_auc")
    cals = {name: platt(m, X_ca, y_ca) for name, m in models.items()}
    model, cal = models[chosen], cals[chosen]

    p_ca = prob(model, cal, X_ca)
    review, decline = float(np.quantile(p_ca, 0.60)), float(np.quantile(p_ca, 0.85))
    ccf, lgd = 0.5, 0.75
    bill = np.array([max(r["records"][5]["bill"], 0) for r in raw_ca])
    limit = np.array([r["limit"] for r in raw_ca])
    el_rate = p_ca * lgd * (bill + ccf * np.maximum(limit - bill, 0)) / limit
    policy = {"name": "credit-policy", "version": "v1", "status": "draft",
              "pending": "repair hypotheses and materiality floor, then joint freeze with recs-catalogue",
              "review_pd": review, "decline_pd": decline, "ccf": ccf, "lgd": lgd,
              "tier_el_rate_cuts": [float(np.quantile(el_rate, q)) for q in (0.5, 0.8, 0.95)]}

    p_va = prob(model, cal, X_va)
    band = np.where(p_va >= decline, "Decline", np.where(p_va >= review, "Review", "Approve"))
    who = df.loc[va_i]
    age = np.select([who.AGE < 30, who.AGE < 40, who.AGE < 50], ["<30", "30-39", "40-49"], "50+")
    sex = np.where(who.SEX == 1, "male", "female")
    validation = {
        "label": "validation fold, not sealed test", **quality(y_va, p_va),
        "bands": {b: {"share": float((band == b).mean()), "default_rate": float(y_va[band == b].mean())}
                  for b in ("Approve", "Review", "Decline")},
        "decline": at_threshold(y_va, band == "Decline"),
        "false_decline_by_sex": false_rate_by_group(y_va, band == "Decline", sex),
        "false_decline_by_age": false_rate_by_group(y_va, band == "Decline", age)}

    for name, m in models.items():
        joblib.dump(m, os.path.join(OUT, f"credit_{name}.joblib"))
    save_json("credit_policy.json", policy)
    save_json("credit_manifest.json", {
        "decision_type": "credit", "data_sha256": sha_file(path), "splits": manifest_splits,
        "split_seed": 2026, "features": CREDIT_FEATURES, "versions": VERSIONS,
        "selection": selection, "calibration": cals, "validation": validation,
        "policy_sha256": sha_obj(policy),
        "artifacts": {f"credit_{n}.joblib": sha_file(os.path.join(OUT, f"credit_{n}.joblib")) for n in models}})
    save_json("credit_parity.json", parity_rows(raw_va[:30], model, X_va.iloc[:30]))
    log("credit done", json.dumps({"selection": selection, "validation": validation, "policy": policy}))


# ---------------------------------------------------------------- fraud
def fraud():
    path = find("Base.csv")
    df = pd.read_csv(path)
    df = df[df.month <= 5].reset_index(drop=True)  # months 6-7 are sealed

    train = df[df.month <= 3]
    genuine = train.index[train.fraud_bool == 0].to_numpy()
    keep = np.random.default_rng(11).choice(genuine, int(0.2 * len(genuine)), replace=False)
    tr_i = np.sort(np.concatenate([train.index[train.fraud_bool == 1].to_numpy(), keep]))
    va_i, ca_i = df.index[df.month == 4], df.index[df.month == 5]

    def build(index):
        guard_months(df.loc[index])
        columns = {c: [] for c in FRAUD_INPUTS}
        for row in df.loc[index, FRAUD_INPUTS].to_dict("records"):
            for name, (value, _) in features_fraud(row).items():
                columns[name].append(value)
        X = pd.DataFrame(columns, columns=FRAUD_INPUTS)
        for c in FRAUD_INPUTS:
            X[c] = X[c].astype(str) if c in FRAUD_CATEGORICAL else X[c].astype(float)
        return X, df.loc[index, "fraud_bool"].to_numpy()

    X_tr, y_tr = build(tr_i)
    X_va, y_va = build(va_i)
    X_ca, y_ca = build(ca_i)
    log("fraud splits", len(y_tr), len(y_va), len(y_ca))

    models, chosen, selection = train_and_select(
        "fraud", X_tr, y_tr, X_va, y_va, FRAUD_CATEGORICAL, recall_at_fpr, "month4_recall_at_5fpr")
    cals = {name: platt(m, X_ca, y_ca) for name, m in models.items()}
    old = df.loc[va_i, "customer_age"].to_numpy() > 50
    age = np.where(old, "over 50", "50 and under")

    def evaluate(model, cal, Xc, Xv):
        p_ca, p_va = prob(model, cal, Xc), prob(model, cal, Xv)
        verify = float(np.quantile(p_ca[y_ca == 0], 0.95))
        hold = float(np.quantile(p_ca[y_ca == 0], 0.99))
        by_age = false_rate_by_group(y_va, p_va >= hold, age)
        return verify, hold, {
            "label": "month 4, not sealed test", **quality(y_va, p_va),
            "recall_at_5fpr": recall_at_fpr(y_va, p_va),
            "verify_or_hold": at_threshold(y_va, p_va >= verify), "hold": at_threshold(y_va, p_va >= hold),
            "false_hold_by_age": by_age,
            "false_hold_age_ratio": by_age["over 50"]["false_flag_rate"]
            / max(by_age["50 and under"]["false_flag_rate"], 1e-9)}

    model, cal = models[chosen], cals[chosen]
    verify, hold, validation = evaluate(model, cal, X_ca, X_va)
    policy = {"name": "fraud-policy", "version": "v1", "status": "frozen",
              "verify_p": verify, "hold_p": hold, "basis": "month 5 non-fraud, 5% and 1% FPR"}

    # Candidate v1.1 (§4.8): reported for the team's decision, not used.
    drop = "date_of_birth_distinct_emails_4w"
    cols = [c for c in FRAUD_INPUTS if c != drop]
    alt = ebm_model(cols, FRAUD_CATEGORICAL, **selection["ebm_params"]).fit(X_tr[cols], y_tr)
    candidate = evaluate(alt, platt(alt, X_ca[cols], y_ca), X_ca[cols], X_va[cols])[2]

    for name, m in models.items():
        joblib.dump(m, os.path.join(OUT, f"fraud_{name}.joblib"))
    save_json("fraud_policy.json", policy)
    save_json("fraud_manifest.json", {
        "decision_type": "fraud", "data_sha256": sha_file(path), "negative_sample": 0.2, "sample_seed": 11,
        "rows": {"train": len(y_tr), "validation": len(y_va), "calibration": len(y_ca), "sealed": "months 6-7"},
        "features": FRAUD_INPUTS, "versions": VERSIONS, "selection": selection, "calibration": cals,
        "validation": validation, "candidate_v11_without_" + drop: candidate,
        "policy_sha256": sha_obj(policy),
        "artifacts": {f"fraud_{n}.joblib": sha_file(os.path.join(OUT, f"fraud_{n}.joblib")) for n in models}})
    raws = df.loc[va_i[:30], FRAUD_INPUTS].to_dict("records")
    save_json("fraud_parity.json", parity_rows(raws, model, X_va.iloc[:30]))
    log("fraud done", json.dumps({"selection": selection, "validation": validation,
                                  "candidate": candidate, "policy": policy}))


log("versions", VERSIONS)
credit()
fraud()
log("DONE")

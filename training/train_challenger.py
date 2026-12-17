"""F27: monotonic XGBoost second opinion on credit. Reads the finished EBM run; never retrains it.

Kaggle notebook: core/features.py + core/multiplicity.py + training/common.py + this file.
"""
import json, os, subprocess, sys

XGB_PIN = "xgboost-cpu==3.1.3"
if os.path.isdir("/kaggle/input"):  # only on Kaggle
    subprocess.run([sys.executable, "-m", "pip", "install", "-q", "--no-deps", "--force-reinstall",
                    XGB_PIN], check=True)

if "compare_models" not in globals():
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from core.features import CREDIT_FEATURES
    from core.multiplicity import compare_models
    from training.common import *  # noqa: F403

import joblib, numpy as np, pandas as pd, xgboost as xgb
from sklearn.metrics import roc_auc_score

# +1: risk may only rise with the feature; -1: only fall; 0: unconstrained.
MONOTONE = {"credit_limit": -1, "late_months_6m": 1, "late_months_3m": 1, "max_delay_6m": 1,
            "delay_latest": 1, "util_latest": 1, "util_avg_6m": 1, "pay_to_bill_5m": -1,
            "no_use_months": 0}


def challenger():
    path = find("UCI_Credit_Card.csv")
    manifest_path = find("credit_manifest.json")
    prior = os.path.dirname(manifest_path)
    with open(manifest_path) as f:
        manifest = json.load(f)
    with open(os.path.join(prior, "credit_policy.json")) as f:
        policy = json.load(f)
    df = pd.read_csv(path)
    splits, entries = split_credit(df)
    assert sha_file(path) == manifest["data_sha256"], "data changed"
    assert entries == manifest["splits"], "splits differ from the EBM run"
    assert sha_obj(policy) == manifest["policy_sha256"], "policy changed"
    for name, digest in manifest["artifacts"].items():
        assert sha_file(os.path.join(prior, name)) == digest, f"artifact changed: {name}"
    assert manifest["selection"]["decision_model"] == "ebm"
    ebm = joblib.load(os.path.join(prior, "credit_ebm.joblib"))
    lr = joblib.load(os.path.join(prior, "credit_lr.joblib"))

    df = df.drop(index=splits["test_sealed"])  # sealed: nothing below can see it
    X_tr, y_tr, _ = credit_frame(df, splits["train"])
    X_va, y_va, raw_va = credit_frame(df, splits["validation"])
    X_ca, y_ca, _ = credit_frame(df, splits["calibration"])

    best, grid = None, []
    for depth in (3, 4):
        for rate in (0.03, 0.1):
            m = xgb.XGBClassifier(
                n_estimators=3000, max_depth=depth, learning_rate=rate, subsample=0.8,
                colsample_bytree=0.8, min_child_weight=5, eval_metric="auc", early_stopping_rounds=100,
                monotone_constraints=MONOTONE, tree_method="hist", random_state=7, n_jobs=-1)
            m.fit(X_tr, y_tr, eval_set=[(X_va, y_va)], verbose=False)
            score = float(roc_auc_score(y_va, m.predict_proba(X_va)[:, 1]))
            grid.append({"max_depth": depth, "learning_rate": rate, "trees": m.best_iteration + 1,
                         "val_roc_auc": score})
            log("XGB", grid[-1])
            if best is None or score > best[0]:
                best = (score, m, grid[-1])
    booster = best[1].get_booster()[: best[1].best_iteration + 1]

    def margin(X):
        return booster.predict(xgb.DMatrix(X), output_margin=True).astype(float)

    contribs = booster.predict(xgb.DMatrix(X_va), pred_contribs=True).astype(float)
    residual = float(np.max(np.abs(contribs.sum(1) - margin(X_va))))
    assert residual <= 1e-4, f"additivity failed: {residual}"  # XGBoost computes in float32

    ce, cx = manifest["calibration"]["ebm"], platt_margin(margin(X_ca), y_ca)
    p_ebm = sigmoid(ce["a"] * ebm.decision_function(X_va) + ce["b"])
    p_xgb = sigmoid(cx["a"] * margin(X_va) + cx["b"])
    scores = {"ebm": quality(y_va, p_ebm), "xgb": quality(y_va, p_xgb),
              "lr": quality(y_va, lr.predict_proba(X_va)[:, 1])}
    # Competing models: within 0.015 of the better on both AUCs, and both beat the baseline.
    competing = all(
        max(scores["ebm"][k], scores["xgb"][k]) - scores[n][k] <= 0.015
        for n in ("ebm", "xgb") for k in ("roc_auc", "pr_auc")
    ) and min(scores["ebm"]["roc_auc"], scores["xgb"]["roc_auc"]) > scores["lr"]["roc_auc"]

    terms_ebm = ce["a"] * ebm.eval_terms(X_va)
    terms_xgb = cx["a"] * contribs[:, :-1]  # last column is the bias
    results = [compare_models(p_ebm[i], p_xgb[i], dict(zip(CREDIT_FEATURES, terms_ebm[i])),
                              dict(zip(CREDIT_FEATURES, terms_xgb[i])), policy) for i in range(len(y_va))]
    a = np.array([r["primary_band"] for r in results])
    b = np.array([r["second_band"] for r in results])
    differ = a != b
    disagreement = {
        "label": "validation fold, not sealed test", "n": int(len(a)), "rate": float(differ.mean()),
        "count": int(differ.sum()),
        "approve_vs_decline": int((((a == "Approve") & (b == "Decline"))
                                   | ((a == "Decline") & (b == "Approve"))).sum()),
        "involving_decline": int((differ & ((a == "Decline") | (b == "Decline"))).sum()),
        "ebm_by_xgb": {x: {z: int(((a == x) & (b == z)).sum()) for z in ("Approve", "Review", "Decline")}
                       for x in ("Approve", "Review", "Decline")}}

    booster.save_model(os.path.join(OUT, "credit_xgb.json"))
    out = {"decision_type": "credit", "role": "second opinion, never decides alone",
           "features": CREDIT_FEATURES, "monotone_constraints": MONOTONE, "grid": grid, "chosen": best[2],
           "calibration": cx, "policy_sha256": manifest["policy_sha256"],
           "validation": scores, "competing_models": bool(competing), "disagreement": disagreement,
           "additivity_max_residual": residual,
           "versions": {**VERSIONS, "xgboost": xgb.__version__},
           "artifacts": {"credit_xgb.json": sha_file(os.path.join(OUT, "credit_xgb.json"))}}
    save_json("credit_xgb_manifest.json", out)
    z = margin(X_va.iloc[:30])
    save_json("credit_xgb_parity.json", [{"input": raw_va[i], "logit": float(z[i]),
                                          "second_band": results[i]["second_band"]} for i in range(30)])
    log("challenger done", json.dumps(out))


challenger()
log("DONE")

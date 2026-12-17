"""Who is right, and who is affected, where EBM and XGBoost give different bands. Validation fold only."""
import json, sys
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
import xgboost as xgb
from scipy.stats import chi2_contingency
from sklearn.metrics import brier_score_loss, log_loss, roc_auc_score

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core.multiplicity import credit_band
from training.common import credit_frame, sha_file, sigmoid, split_credit

ART, DATA = ROOT / "artifacts", ROOT / "data" / "UCI_Credit_Card.csv"
load = lambda name: json.loads((ART / name).read_text())
manifest, second, policy = load("credit_manifest.json"), load("credit_xgb_manifest.json"), load("credit_policy.json")

assert sha_file(DATA) == manifest["data_sha256"], "not the training data"
df = pd.read_csv(DATA)
splits, entries = split_credit(df)
assert entries == manifest["splits"], "splits differ from the training run"
df = df.drop(index=splits["test_sealed"])  # sealed: nothing below can see it
X, y, _ = credit_frame(df, splits["validation"])
who = df.loc[splits["validation"]]

ebm = joblib.load(ART / "credit_ebm.joblib")
booster = xgb.Booster(model_file=str(ART / "credit_xgb.json"))
prob = lambda z, c: sigmoid(c["a"] * z + c["b"])
p = {"ebm": prob(ebm.decision_function(X), manifest["calibration"]["ebm"]),
     "xgb": prob(booster.predict(xgb.DMatrix(X), output_margin=True).astype(float), second["calibration"])}
band = {m: np.array([credit_band(v, policy) for v in p[m]]) for m in p}
differ = band["ebm"] != band["xgb"]
assert int(differ.sum()) == second["disagreement"]["count"], "credit_xgb_manifest.json is stale"

BANDS = ("Approve", "Review", "Decline")
cells = []
for a in BANDS:
    for b in BANDS:
        m = (band["ebm"] == a) & (band["xgb"] == b)
        if m.any():
            cells.append({"ebm": a, "xgb": b, "n": int(m.sum()), "defaulted": int(y[m].sum()),
                          "default_rate": float(y[m].mean()), "mean_pd_ebm": float(p["ebm"][m].mean()),
                          "mean_pd_xgb": float(p["xgb"][m].mean())})


def scores(m):
    out = {"n": int(m.sum()), "default_rate": float(y[m].mean())}
    for name in p:
        out[name] = {"roc_auc": float(roc_auc_score(y[m], p[name][m])),
                     "brier": float(brier_score_loss(y[m], p[name][m])),
                     "log_loss": float(log_loss(y[m], p[name][m]))}
    return out


def paired_ci(m, metric, boot=2000):
    """95% interval of EBM minus XGBoost on the same resampled rows."""
    rng, idx, diffs = np.random.default_rng(0), np.flatnonzero(m), []
    for _ in range(boot):
        i = rng.choice(idx, len(idx))
        diffs.append(metric(y[i], p["ebm"][i]) - metric(y[i], p["xgb"][i]))
    return [float(np.quantile(diffs, q)) for q in (0.025, 0.975)]


def wilson(k, n, z=1.96):
    r, d = k / n, 1 + z * z / n
    mid, half = (r + z * z / (2 * n)) / d, z * np.sqrt(r * (1 - r) / n + z * z / (4 * n * n)) / d
    return [float(mid - half), float(mid + half)]


age = np.select([who.AGE < 30, who.AGE < 40, who.AGE < 50], ["<30", "30-39", "40-49"], "50+")
groups = {
    "sex": np.where(who.SEX == 1, "male", "female"), "age": age,
    "education": who.EDUCATION.map({1: "graduate school", 2: "university", 3: "high school"}).fillna("other").to_numpy(),
    "marriage": who.MARRIAGE.map({1: "married", 2: "single"}).fillna("other").to_numpy(),
}
new_review = (band["ebm"] == "Approve") & differ  # only these add work: the rest were already with a person
demographics = {}
for attr, values in groups.items():
    rows = {}
    for g in sorted(set(values)):
        m = values == g
        k = int(differ[m].sum())
        rows[g] = {"n": int(m.sum()), "disagree": k, "rate": k / int(m.sum()), "ci95": wilson(k, int(m.sum())),
                   "new_review_rate": float(new_review[m].mean()), "default_rate": float(y[m].mean()),
                   "xgb_stricter": int(sum(BANDS.index(band["xgb"][i]) > BANDS.index(band["ebm"][i])
                                           for i in np.flatnonzero(m & differ)))}
    table = [[r["disagree"], r["n"] - r["disagree"]] for r in rows.values() if r["n"] >= 30]
    demographics[attr] = {"groups": rows, "chi2_p": float(chi2_contingency(table)[1])}

report = {"label": "validation fold, not sealed test", "cells": cells,
          "disputed": scores(differ), "agreed": scores(~differ),
          "disputed_ebm_minus_xgb_ci95": {"roc_auc": paired_ci(differ, roc_auc_score),
                                          "brier": paired_ci(differ, brier_score_loss),
                                          "log_loss": paired_ci(differ, log_loss)},
          "demographics": demographics}
(ART / "disagreement_analysis.json").write_text(json.dumps(report, indent=1))
print(json.dumps(report))

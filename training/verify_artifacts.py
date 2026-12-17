"""Check the served models and policies: every hash, and that local features + local load reproduce the stored logits.

Fraud, XGBoost and the archived original credit EBM are checked against Kaggle's logits. The served credit EBM is
derived locally (training/monotone.py), so it is checked against the original instead: same except three delay terms.
"""
import hashlib, json, sys
from pathlib import Path

import joblib
import pandas as pd
import xgboost as xgb

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core.multiplicity import credit_band
from core.features import (CREDIT_FEATURES, FRAUD_CATEGORICAL, FRAUD_INPUTS, features_credit,
                           features_fraud)

ART = ROOT / "artifacts"
ARCHIVE = ART / "archive" / "credit-original"
sha_file = lambda path: hashlib.sha256(path.read_bytes()).hexdigest()
sha_obj = lambda obj: hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def credit_row(raw):
    f = features_credit(raw["records"], raw["limit"], raw["account_id"])
    return [f[c][0] for c in CREDIT_FEATURES]


def fraud_row(raw):
    f = features_fraud(raw)
    return [f[c][0] for c in FRAUD_INPUTS]


for label, art, policies, kind, names, row, categorical in (
        ("credit", ART, ROOT / "policies", "credit", CREDIT_FEATURES, credit_row, []),
        ("original credit (archived)", ARCHIVE, ARCHIVE, "credit", CREDIT_FEATURES, credit_row, []),
        ("fraud", ART, ROOT / "policies", "fraud", FRAUD_INPUTS, fraud_row, FRAUD_CATEGORICAL)):
    manifest = json.loads((art / f"{kind}_manifest.json").read_text())
    for name, digest in manifest["artifacts"].items():
        path = art / name if (art / name).exists() else ART / name  # the archive keeps only what was replaced
        assert sha_file(path) == digest, f"hash mismatch: {name}"
    trained = json.loads((art / f"{kind}_policy.json").read_text())
    assert sha_obj(trained) == manifest["policy_sha256"], f"{label}: policy hash mismatch"
    policy = json.loads((policies / f"{kind}-policy-v1.json").read_text())
    thresholds = ("review_pd", "decline_pd", "ccf", "lgd", "tier_el_rate_cuts") if kind == "credit" else ("verify_p", "hold_p")
    assert all(policy[k] == trained[k] for k in thresholds), f"{label}: policy differs from training"
    model = joblib.load(art / f"{kind}_{manifest['selection']['decision_model']}.joblib")
    parity = json.loads((art / f"{kind}_parity.json").read_text())
    X = pd.DataFrame([row(p["input"]) for p in parity], columns=names)
    X = X.astype({c: str if c in categorical else float for c in names})
    gap = max(abs(model.decision_function(X) - [p["logit"] for p in parity]))
    assert gap <= 1e-9, f"{label}: logit gap {gap}"
    print(f"{label}: artifact and policy hashes ok, {len(parity)} rows reproduced, max logit gap {gap:.1e}")

credit = json.loads((ART / "credit_manifest.json").read_text())
source = json.loads((ARCHIVE / "credit_manifest.json").read_text())
assert credit["derived_from"]["credit_ebm.joblib"] == source["artifacts"]["credit_ebm.joblib"], "wrong source model"
assert credit["derived_from"]["policy_sha256"] == source["policy_sha256"] != credit["policy_sha256"], "stale policy hash"
served, original = joblib.load(ART / "credit_ebm.joblib"), joblib.load(ARCHIVE / "credit_ebm.joblib")
changed = [n for n, a, b in zip(served.term_names_, served.term_scores_, original.term_scores_) if not (a == b).all()]
assert changed == ["late_months_3m", "max_delay_6m", "delay_latest"] and (served.intercept_ == original.intercept_).all()
print("credit: equals the original except", ", ".join(changed))

manifest = json.loads((ART / "credit_xgb_manifest.json").read_text())
assert sha_file(ART / "credit_xgb.json") == manifest["artifacts"]["credit_xgb.json"]
assert manifest["compared_with"]["credit_ebm.joblib"] == credit["artifacts"]["credit_ebm.joblib"], "stale comparison"
assert manifest["calibration"] == json.loads((ARCHIVE / "credit_xgb_manifest.json").read_text())["calibration"]
policy = json.loads((ART / "credit_policy.json").read_text())
assert sha_obj(policy) == manifest["policy_sha256"], "credit xgb: policy hash mismatch"
booster = xgb.Booster(model_file=str(ART / "credit_xgb.json"))
parity = json.loads((ART / "credit_xgb_parity.json").read_text())
X = pd.DataFrame([credit_row(p["input"]) for p in parity], columns=CREDIT_FEATURES).astype(float)
z = booster.predict(xgb.DMatrix(X), output_margin=True).astype(float)
gap = max(abs(z - [p["logit"] for p in parity]))
assert gap <= 1e-6, f"credit xgb: logit gap {gap}"
cal = manifest["calibration"]
bands = [credit_band(1 / (1 + 2.718281828459045 ** -(cal["a"] * v + cal["b"])), policy) for v in z]
assert bands == [p["second_band"] for p in parity], "credit xgb: band mismatch"
print(f"credit xgb: artifact and policy hashes ok, {len(parity)} rows reproduced, max logit gap {gap:.1e}")

"""Check downloaded models: file hashes, and that local features + local load reproduce Kaggle's logits."""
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


def credit_row(raw):
    f = features_credit(raw["records"], raw["limit"], raw["account_id"])
    return [f[c][0] for c in CREDIT_FEATURES]


def fraud_row(raw):
    f = features_fraud(raw)
    return [f[c][0] for c in FRAUD_INPUTS]


for kind, names, row, categorical in (("credit", CREDIT_FEATURES, credit_row, []),
                                      ("fraud", FRAUD_INPUTS, fraud_row, FRAUD_CATEGORICAL)):
    manifest = json.loads((ART / f"{kind}_manifest.json").read_text())
    for name, digest in manifest["artifacts"].items():
        assert hashlib.sha256((ART / name).read_bytes()).hexdigest() == digest, f"hash mismatch: {name}"
    model = joblib.load(ART / f"{kind}_{manifest['selection']['decision_model']}.joblib")
    parity = json.loads((ART / f"{kind}_parity.json").read_text())
    X = pd.DataFrame([row(p["input"]) for p in parity], columns=names)
    X = X.astype({c: str if c in categorical else float for c in names})
    gap = max(abs(model.decision_function(X) - [p["logit"] for p in parity]))
    assert gap <= 1e-9, f"{kind}: logit gap {gap}"
    print(f"{kind}: hashes ok, {len(parity)} rows reproduced, max logit gap {gap:.1e}")


manifest = json.loads((ART / "credit_xgb_manifest.json").read_text())
assert hashlib.sha256((ART / "credit_xgb.json").read_bytes()).hexdigest() == manifest["artifacts"]["credit_xgb.json"]
policy = json.loads((ART / "credit_policy.json").read_text())
booster = xgb.Booster(model_file=str(ART / "credit_xgb.json"))
parity = json.loads((ART / "credit_xgb_parity.json").read_text())
X = pd.DataFrame([credit_row(p["input"]) for p in parity], columns=CREDIT_FEATURES).astype(float)
z = booster.predict(xgb.DMatrix(X), output_margin=True).astype(float)
gap = max(abs(z - [p["logit"] for p in parity]))
assert gap <= 1e-6, f"credit xgb: logit gap {gap}"
cal = manifest["calibration"]
bands = [credit_band(1 / (1 + 2.718281828459045 ** -(cal["a"] * v + cal["b"])), policy) for v in z]
assert bands == [p["second_band"] for p in parity], "credit xgb: band mismatch"
print(f"credit xgb: hash ok, {len(parity)} rows reproduced, max logit gap {gap:.1e}")

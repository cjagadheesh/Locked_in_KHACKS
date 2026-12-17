"""Shared by the training notebooks: pinned install, files, splits, calibration, metrics."""
import glob, hashlib, json, os, platform, subprocess, sys, time

PINS = ["interpret-core==0.7.8", "scikit-learn==1.7.2", "numpy==2.2.6", "pandas==2.3.3",
        "scipy==1.16.3", "joblib==1.5.2"]
if os.path.isdir("/kaggle/input"):  # only on Kaggle: a local /kaggle/working folder must not trigger installs
    subprocess.run([sys.executable, "-m", "pip", "install", "-q", *PINS], check=True)

import joblib, numpy as np, pandas as pd, sklearn, scipy, interpret
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import average_precision_score, brier_score_loss, roc_auc_score
from sklearn.model_selection import train_test_split

if "features_credit" not in globals():
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from core.features import CREDIT_FEATURES, features_credit

IN = os.environ.get("SUDHAAR_IN", "/kaggle/input")
OUT = os.environ.get("SUDHAAR_OUT", "/kaggle/working")
if os.path.isdir("/kaggle/input") or "SUDHAAR_OUT" in os.environ:
    os.makedirs(OUT, exist_ok=True)
VERSIONS = {"python": platform.python_version(), "numpy": np.__version__, "pandas": pd.__version__,
            "scipy": scipy.__version__, "scikit-learn": sklearn.__version__,
            "interpret-core": interpret.__version__, "joblib": joblib.__version__}
CREDIT_TARGET = "default.payment.next.month"
T0 = time.time()


def log(*a):
    print(f"[{time.time() - T0:7.1f}s]", *a, flush=True)


def find(name):
    return glob.glob(os.path.join(IN, "**", name), recursive=True)[0]


def sha_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def sha_obj(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def save_json(name, obj):
    with open(os.path.join(OUT, name), "w") as f:
        json.dump(obj, f, indent=1, sort_keys=True)


def sigmoid(z):
    return 1 / (1 + np.exp(-z))


def platt_margin(z, y):
    c = LogisticRegression(C=1e10, max_iter=1000).fit(np.asarray(z, float).reshape(-1, 1), y)
    return {"a": float(c.coef_[0, 0]), "b": float(c.intercept_[0])}


def reliability_gap(y, p, bins=10):
    idx = np.searchsorted(np.quantile(p, np.linspace(0, 1, bins + 1))[1:-1], p, side="right")
    return float(max(abs(y[idx == b].mean() - p[idx == b].mean()) for b in np.unique(idx)))


def quality(y, p):
    return {"n": int(len(y)), "base_rate": float(y.mean()), "roc_auc": float(roc_auc_score(y, p)),
            "pr_auc": float(average_precision_score(y, p)), "brier": float(brier_score_loss(y, p)),
            "max_reliability_gap": reliability_gap(y, p)}


def uci_account(row):
    """One UCI row -> account id, limit and six monthly records, April first."""
    account = f"acct-{row['ID']}"
    months = ["2005-04", "2005-05", "2005-06", "2005-07", "2005-08", "2005-09"]
    status = ["PAY_6", "PAY_5", "PAY_4", "PAY_3", "PAY_2", "PAY_0"]
    records = [{"record_id": f"{account}-{m}", "month": m, "status": int(row[s]),
                "bill": float(row[f"BILL_AMT{6 - i}"]), "paid": float(row[f"PAY_AMT{6 - i}"])}
               for i, (m, s) in enumerate(zip(months, status))]
    return account, float(row["LIMIT_BAL"]), records


def split_credit(df):
    """Stratified 60/15/10/15, seed 2026. Returns index sets and their manifest entries."""
    y = df[CREDIT_TARGET]
    rest, test = train_test_split(df.index, test_size=0.15, stratify=y, random_state=2026)
    rest, cal = train_test_split(rest, test_size=2 / 17, stratify=y.loc[rest], random_state=2026)
    tr, va = train_test_split(rest, test_size=0.2, stratify=y.loc[rest], random_state=2026)
    splits = {"train": tr, "validation": va, "calibration": cal, "test_sealed": test}
    df.attrs["sealed"] = frozenset(test)  # travels with every copy of df
    entries = {k: {"n": len(v), "ids_sha256": sha_obj(sorted(int(x) for x in df.loc[v, "ID"]))}
               for k, v in splits.items()}
    return splits, entries


class SealedDataError(RuntimeError):
    pass


def guard_months(df):
    """Fraud months 6-7 are sealed (T41)."""
    if (df["month"] > 5).any():
        raise SealedDataError("fraud months 6-7 are sealed")


def credit_frame(df, index, unsealed=False):
    """Model inputs, labels and raw records for the given rows, all via core features."""
    if not unsealed and df.attrs.get("sealed", frozenset()) & set(index):
        raise SealedDataError("the credit test fold is sealed; only training/evaluate.py may read it")
    raws, rows = [], []
    for row in df.loc[index].to_dict("records"):
        account, limit, records = uci_account(row)
        f = features_credit(records, limit, account)
        raws.append({"account_id": account, "limit": limit, "records": records})
        rows.append([f[c][0] for c in CREDIT_FEATURES])
    X = pd.DataFrame(rows, columns=CREDIT_FEATURES, dtype=float)
    return X, df.loc[index, CREDIT_TARGET].to_numpy(), raws

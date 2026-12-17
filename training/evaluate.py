"""The only code that reads the sealed test data (plan §9.3, §16 S7). One run per dataset, after the freeze.

    python -m training.evaluate credit --data data/UCI_Credit_Card.csv --unseal "UNSEAL credit"
    python -m training.evaluate fraud  --data data/Base.csv           --unseal "UNSEAL fraud"

Order, each step refusing before the next: freeze matches, unseal phrase, data file is the training one,
a run record is created, only then are the rows read. A second run needs --rerun-reason, which is stored.
runs/ holds aggregates only; the sealed row IDs for demo selection go to data/ (git-ignored).
"""
import argparse
import hashlib
import json
import math
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import joblib
import numpy as np
import pandas as pd

from core.change import alerts as find_alerts
from core.engine import Engine
from core.features import CREDIT_FEATURES, FRAUD_CATEGORICAL, FRAUD_INPUTS, features_fraud
from core.scanner import scan
from training import freeze
from training.common import credit_frame, quality, sha_obj, split_credit

ROOT = Path(__file__).resolve().parents[1]
RUNS, IDS = ROOT / "runs", ROOT / "data"


class Refused(RuntimeError):
    pass


def sha_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def sigmoid(z):
    return 1 / (1 + np.exp(-z))


# ---------------------------------------------------------------- metrics
def wilson(k, n, z=1.96):
    if not n:
        return None
    r, d = k / n, 1 + z * z / n
    mid, half = (r + z * z / (2 * n)) / d, z * math.sqrt(r * (1 - r) / n + z * z / (4 * n * n)) / d
    return [mid - half, mid + half]


def rate(flags):
    flags = np.asarray(flags, bool)
    n, k = int(flags.size), int(flags.sum())
    return {"n": n, "count": k, "rate": k / n if n else None, "ci95": wilson(k, n)}


def at_threshold(y, flagged):
    tp = int((flagged & (y == 1)).sum())
    return {"share": float(flagged.mean()), "precision": tp / max(int(flagged.sum()), 1),
            "recall": tp / max(int((y == 1).sum()), 1), "fpr": float(flagged[y == 0].mean())}


def reliability(y, p, bins=10):
    edges = np.quantile(p, np.linspace(0, 1, bins + 1))[1:-1]
    idx = np.searchsorted(edges, p, side="right")
    return [{"n": int((idx == b).sum()), "predicted": float(p[idx == b].mean()), "observed": float(y[idx == b].mean())}
            for b in np.unique(idx)]


def false_flags(y, flagged, groups):
    return {str(g): rate(flagged[(groups == g) & (y == 0)]) for g in sorted(set(groups))}


def recall_at_fpr(y, p, fpr=0.05):
    return float((p[y == 1] > np.quantile(p[y == 0], 1 - fpr)).mean())


def comparator(engine, kind, X, y):
    """The logistic baseline, measured only now; it played no part in this run's choices."""
    path = ROOT / "artifacts" / f"{kind}_lr.joblib"
    if sha_file(path) != engine.manifest[kind]["artifacts"][path.name]:
        raise Refused(f"{path.name} does not match its manifest")
    cal = engine.manifest[kind]["calibration"]["lr"]
    return quality(y, sigmoid(cal["a"] * joblib.load(path).decision_function(X) + cal["b"]))


# ---------------------------------------------------------------- credit
def credit_fairness(y,p,xgb_p,sex,age,policy):
    from core.multiplicity import credit_band
    band=np.array([credit_band(float(v),policy) for v in p])
    second_band=np.array([credit_band(float(v),policy) for v in xgb_p])
    approved=(band=='Approve') & (second_band=='Approve')
    rejected=(band=='Decline') & (second_band=='Decline')
    reviewing=~(approved | rejected)
    def group_calibration(labels,probabilities):
        bins=reliability(labels,probabilities)
        return {'brier':float(np.mean((probabilities-labels)**2)),
            'bins':[{**b,'observed_ci95':wilson(round(b['observed']*b['n']),b['n'])} for b in bins]}
    def group_metrics(groups):
        result={}
        for g in sorted(set(groups)):
            mask=groups==g;good=mask & (y==0);bad=mask & (y==1)
            result[str(g)]={'n':int(mask.sum()),'approval':rate(approved[mask]),
                'rejection':rate(rejected[mask]),'human_review':rate(reviewing[mask]),
                'false_rejection':rate(rejected[good]),'false_approval':rate(approved[bad]),
                'ebm_calibration':group_calibration(y[mask],p[mask]),
                'xgb_calibration':group_calibration(y[mask],xgb_p[mask])}
        return result
    consensus_fairness={'policy':'loan-consensus-v1','by_sex':group_metrics(sex),'by_age':group_metrics(age),
        'approval':rate(approved),'rejection':rate(rejected),'human_review':rate(reviewing),
        'different_bands':rate(band!=second_band),
        'note':'Rates use final model consensus routing before any human verdict; not observed lending outcomes.'}
    return consensus_fairness


def evaluate_credit(engine, df):
    splits, entries = split_credit(df)
    if entries != engine.manifest["credit"]["splits"]:
        raise Refused("the splits differ from the training run")
    test = splits["test_sealed"]
    X, y, raws = credit_frame(df, test, unsealed=True)
    who = df.loc[test]
    if {r["account_id"] for r in raws} & demo_accounts():
        raise Refused("demo accounts are in the evaluated set")

    policy = engine.policy["credit"]
    rows = []
    for r in raws:
        out = engine.credit(r["records"], r["limit"], r["account_id"])
        credit, risk = out["credit"], out["risk"]
        hits = {h["rule"] for h in scan(r["records"])}
        found = find_alerts(engine, r["records"], r["limit"], r["account_id"]) if hits else []
        material = [a for a in found if a["rule"] == "S1" and a["alert_class"] == "material"]
        actions = out["recs"]["recs"]["actions"][:3]
        rows.append({
            "p": credit["probability"], "band": credit["outcome"], "tier": risk["outcome"],
            "risk": risk["risk"], "rules": hits, "material": bool(material),
            "reverses": any(a["effects"][0]["new_outcome"] != "Decline" for a in material),
            "disagree": "models_disagree" in credit["human_review_reasons"],
            "actions": [a["id"] for a in actions],
            "estimated": any(a["estimated_points_change"] is not None for a in actions)})

    p = np.array([r["p"] for r in rows])
    band = np.array([r["band"] for r in rows])
    tier = np.array([r["tier"] for r in rows])
    declined = band == "Decline"
    sex = np.where(who.SEX == 1, "male", "female")
    age = np.select([who.AGE < 30, who.AGE < 40, who.AGE < 50], ["<30", "30-39", "40-49"], "50+")

    def tiers_at(ccf):
        out = []
        for r in rows:
            x = r["risk"]
            ead = x["bill"] + ccf * max(x["limit"] - x["bill"], 0)
            el_rate = x["pd"] * x["lgd"] * ead / x["limit"]
            out.append(["Low", "Medium", "High", "Very high"][sum(el_rate >= c for c in policy["tier_el_rate_cuts"])])
        return np.array(out)

    offered = lambda mask: {k: v / max(int(mask.sum()), 1) for k, v in
                            sorted(Counter(a for r, m in zip(rows, mask) if m for a in r["actions"]).items())}
    xgb_cal, xgb_model = engine.manifest["xgb"]["calibration"], engine.xgb
    import xgboost as xgb

    xgb_p = sigmoid(xgb_cal["a"] * xgb_model.predict(xgb.DMatrix(X), output_margin=True) + xgb_cal["b"])
    consensus_fairness=credit_fairness(y,p,xgb_p,sex,age,policy)
    return {
        "test_rows": len(rows), "consensus_fairness":consensus_fairness, **quality(y, p), "reliability": reliability(y, p),
        "comparators": {"logistic": comparator(engine, "credit", X, y), "xgboost_monotone": quality(y, xgb_p)},
        "bands": {b: {"share": float((band == b).mean()), "default_rate": float(y[band == b].mean())
                      if (band == b).any() else None} for b in ("Approve", "Review", "Decline")},
        "decline": at_threshold(y, declined),
        "false_decline_by_sex": false_flags(y, declined, sex),
        "false_decline_by_age": false_flags(y, declined, age),
        "tiers": {t: float((tier == t).mean()) for t in ("Low", "Medium", "High", "Very high")},
        "high_tier_by_sex": {g: rate(np.isin(tier[sex == g], ["High", "Very high"])) for g in sorted(set(sex))},
        "high_tier_by_age": {g: rate(np.isin(tier[age == g], ["High", "Very high"])) for g in sorted(set(age))},
        "ccf_sensitivity": {str(c): float((tiers_at(c) != tier).mean()) for c in (0.3, 0.75)},
        "offers": {"all": offered(np.ones(len(rows), bool)),
                   "by_sex": {g: offered(sex == g) for g in sorted(set(sex))},
                   "with_any_action": rate([bool(r["actions"]) for r in rows]),
                   "with_an_estimate": rate([r["estimated"] for r in rows])},
        "scanner": {rule: rate([rule in r["rules"] for r in rows]) for rule in ("S1", "S2")},
        "alert_yield": {"declines": int(declined.sum()),
                        "with_material_s1_alert": rate([r["material"] for r, d in zip(rows, declined) if d]),
                        "of_those_reversing": rate([r["reverses"] for r, d in zip(rows, declined)
                                                    if d and r["material"]])},
        "models_disagree": rate([r["disagree"] for r in rows]),
    }, sorted(int(i) for i in who.ID)


def demo_accounts():
    from api import seed

    return {f"acct-{user}" for user in seed.CREDIT}


# ---------------------------------------------------------------- fraud
def evaluate_fraud(engine, df, parity=200):
    df = df[df.month >= 6].reset_index(drop=True)
    if df.empty:
        raise Refused("no months 6-7 rows in this file")
    columns = {c: [] for c in FRAUD_INPUTS}
    records = df[FRAUD_INPUTS].to_dict("records")
    for row in records:
        for name, (value, _) in features_fraud(row).items():
            columns[name].append(value)
    X = pd.DataFrame(columns, columns=FRAUD_INPUTS)
    X = X.astype({c: str if c in FRAUD_CATEGORICAL else float for c in FRAUD_INPUTS})
    y = df.fraud_bool.to_numpy()

    cal, policy = engine.manifest["fraud"]["calibration"]["ebm"], engine.policy["fraud"]
    p = sigmoid(cal["a"] * engine.ebm["fraud"].decision_function(X) + cal["b"])
    hold, verify = p >= policy["hold_p"], p >= policy["verify_p"]  # equality is stricter
    outcome = np.where(hold, "Hold", np.where(verify, "Verify", "Allow"))
    for i in np.linspace(0, len(df) - 1, min(parity, len(df))).astype(int):
        served = engine.fraud(records[i], f"eval-{i}")
        if served["outcome"] != outcome[i] or abs(served["probability"] - p[i]) > 1e-9:
            raise Refused("batch scoring differs from the serving core")

    old = df.customer_age.to_numpy() > 50
    age = np.where(old, "over 50", "50 and under")
    block = lambda m: {**quality(y[m], p[m]), "recall_at_5fpr": recall_at_fpr(y[m], p[m]),
                       "verify_or_hold": at_threshold(y[m], verify[m]), "hold": at_threshold(y[m], hold[m])}
    return {
        "test_rows": len(df), **block(np.ones(len(df), bool)), "reliability": reliability(y, p),
        "comparators": {"logistic": comparator(engine, "fraud", X, y)},
        "bands": {o: {"share": float((outcome == o).mean()), "fraud_rate": float(y[outcome == o].mean())
                      if (outcome == o).any() else None} for o in ("Allow", "Verify", "Hold")},
        "by_month": {str(m): block((df.month == m).to_numpy()) for m in sorted(df.month.unique())},
        "false_hold_by_age": false_flags(y, hold, age),
        "false_verify_or_hold_by_age": false_flags(y, verify, age),
    }, []


# ---------------------------------------------------------------- the guarded run
def earlier_runs(dataset, runs):
    return sorted(Path(runs).glob(f"sealed_{dataset}_*.json"))


def run(dataset, data_path, unseal, engine=None, freeze_path=freeze.FREEZE, runs=RUNS, ids=IDS, rerun_reason=None):
    entry = freeze.verify(dataset, freeze_path)
    if unseal != f"UNSEAL {dataset}":
        raise Refused(f'unseal with exactly "UNSEAL {dataset}"')
    engine = engine or Engine()
    if sha_file(data_path) != engine.manifest[dataset]["data_sha256"]:
        raise Refused("this is not the data file the model was trained from")
    before = earlier_runs(dataset, runs)
    if before and not (rerun_reason or "").strip():
        raise Refused(f"{dataset} was already evaluated ({before[-1].name}); a second run needs --rerun-reason")

    Path(runs).mkdir(parents=True, exist_ok=True)
    path = Path(runs) / f"sealed_{dataset}_{len(before) + 1}.json"
    record = {"dataset": dataset, "status": "started", "run": len(before) + 1, "rerun_reason": rerun_reason,
              "started_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "freeze": entry,
              "data_sha256": engine.manifest[dataset]["data_sha256"],
              "dependencies": {t: engine.dependencies(t) for t in
                               (("credit", "risk", "recs") if dataset == "credit" else ("fraud",))}}
    with open(path, "x") as f:  # exists before any row is read, so even a crash counts as a run
        json.dump(record, f, indent=1)

    df = pd.read_csv(data_path)
    results, sealed_ids = (evaluate_credit if dataset == "credit" else evaluate_fraud)(engine, df)
    if sealed_ids:
        record["sealed_ids_sha256"] = sha_obj(sealed_ids)
    record |= {"status": "complete", "label": "sealed test", "results": results,
               "finished_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    path.write_text(json.dumps(record, indent=1) + "\n")
    if sealed_ids:
        Path(ids).mkdir(parents=True, exist_ok=True)
        (Path(ids) / f"sealed_ids_{dataset}.json").write_text(json.dumps(sealed_ids))
    return path


if __name__ == "__main__":
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("dataset", choices=["credit", "fraud"])
    a.add_argument("--data", required=True)
    a.add_argument("--unseal", required=True)
    a.add_argument("--rerun-reason")
    args = a.parse_args()
    print(run(args.dataset, args.data, args.unseal, rerun_reason=args.rerun_reason))

"""Where the served credit EBM still goes against common sense, measured on the validation fold. Changes no model.

    .venv/bin/python -m training.term_shapes --data data/UCI_Credit_Card.csv

The three delay terms were made monotonic (training/monotone.py). This checks the other features against the
directions XGBoost is constrained to, then asks the same of whole records: does paying more, owing less or having a
higher limit ever raise the risk? Writes artifacts/term_shapes.json. The sealed test fold is dropped on load.
"""
import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

from core.engine import POINTS, Engine
from core.features import CREDIT_FEATURES, features_credit
from core.multiplicity import credit_band
from training.common import credit_frame, sigmoid, split_credit
from training.monotone import ART, BANDS, evaluate, monotonize, rates

BOTH = {"credit_limit": -1, "util_latest": 1, "util_avg_6m": 1, "pay_to_bill_5m": -1}


def drawdown(scores):
    """The largest fall anywhere along a curve that should only rise."""
    return float((np.maximum.accumulate(scores) - scores).max())


def record_changes():
    """Each should lower the risk or leave it, if the rest of the record stays the same."""
    def paid(records, limit, i):
        owed = max(records[i - 1]["bill"], 0) if i else max(records[i]["bill"], 0)
        return [{**r, "paid": max(r["paid"], owed)} if n == i else r for n, r in enumerate(records)], limit

    def bill(records, limit, i):
        return [{**r, "bill": r["bill"] * 0.8 if r["bill"] > 0 else r["bill"]} if n == i else r
                for n, r in enumerate(records)], limit

    return {**{f"month {i + 1}: pay the full bill": (paid, i) for i in range(6)},
            **{f"month {i + 1}: bill 20% lower": (bill, i) for i in range(6)},
            "limit 20% higher": (lambda records, limit, i: (records, limit * 1.2), 0)}


def main(data):
    engine = Engine()
    model, cal, policy = engine.ebm["credit"], engine.manifest["credit"]["calibration"]["ebm"], engine.policy["credit"]
    df = pd.read_csv(data)
    splits, entries = split_credit(df)
    assert entries == engine.manifest["credit"]["splits"], "splits differ from the training run"
    df = df.drop(index=splits["test_sealed"])  # sealed: nothing below can see it
    X_ca, y_ca, raw_ca = credit_frame(df, splits["calibration"])
    X, y, raws = credit_frame(df, splits["validation"])
    margin = lambda m, rows: cal["a"] * m.decision_function(rows) + cal["b"]

    terms = {}
    for name, sign in BOTH.items():
        i = CREDIT_FEATURES.index(name)
        scores, weights = sign * model.term_scores_[i][1:-1], model.bin_weights_[i][1:-1]
        edges = [None, *map(float, model.bins_[i][0]), None]
        gap = np.maximum.accumulate(scores) - scores
        worst = int(gap.argmax())
        terms[name] = {
            "expected": "risk rises" if sign > 0 else "risk falls",
            "worst_reversal_points": drawdown(scores) * cal["a"] * POINTS,
            "worst_between": [edges[int(scores[:worst + 1].argmax())], edges[worst + 1]],
            "training_weight_over_1_point": float(weights[gap * cal["a"] * POINTS > 1].sum() / weights.sum())}

    before = margin(model, X)
    band = np.array([credit_band(v, policy) for v in sigmoid(before)])
    changes = {}
    for label, (change, month) in record_changes().items():
        rows = []
        for raw in raws:
            f = features_credit(*change(raw["records"], raw["limit"], month), raw["account_id"])
            rows.append([f[c][0] for c in CREDIT_FEATURES])
        new = pd.DataFrame(rows, columns=CREDIT_FEATURES, dtype=float)
        moved = ~((new == X.reset_index(drop=True)) | (new.isna() & X.reset_index(drop=True).isna())).all(axis=1)
        after = margin(model, new)
        points = (after - before) * POINTS
        new_band = np.array([credit_band(v, policy) for v in sigmoid(after)])
        stricter = np.array([BANDS.index(b) > BANDS.index(a) for a, b in zip(band, new_band)])
        changes[label] = {"cases_changed": int(moved.sum()), "risk_rises_over_1_point": int((points > 1).sum()),
                          "over_5_points": int((points > 5).sum()), "largest_rise_points": float(max(points.max(), 0)),
                          "stricter_band": int(stricter.sum())}

    smooth = monotonize(model, ())
    for name, sign in BOTH.items():
        smooth.monotonize(name, increasing=sign > 0)
    who, what_if = df.loc[splits["validation"]], {}
    for label, m in (("served", model), ("all terms monotonic", smooth)):
        r = evaluate(m, X_ca, y_ca, raw_ca, X, y, policy)
        report = rates(y, r["band"], who)
        what_if[label] = {**r["metrics"], "thresholds": r["thresholds"], "decline": report["decline"],
                          "bands": {b: v["share"] for b, v in report["bands"].items()},
                          "band_changes": int((r["band"] != band).sum())}
        what_if[label]["p"] = r["p"]
    rng, (p, q) = np.random.default_rng(0), (what_if[k].pop("p") for k in list(what_if))
    from sklearn.metrics import average_precision_score, brier_score_loss, roc_auc_score

    draws = [rng.integers(0, len(y), len(y)) for _ in range(1000)]
    what_if["difference_ci95"] = {name: [float(v) for v in np.quantile(
        [metric(y[i], q[i]) - metric(y[i], p[i]) for i in draws], [0.025, 0.975])] for name, metric in
        (("roc_auc", roc_auc_score), ("pr_auc", average_precision_score), ("brier", brier_score_loss))}
    out = {"label": "validation fold, not sealed test", "n": len(y), "terms": terms, "record_changes": changes,
           "what_if_all_terms_were_monotonic": what_if}
    Path(ART / "term_shapes.json").write_text(json.dumps(out, indent=1) + "\n")
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("--data", required=True)
    main(a.parse_args().data)

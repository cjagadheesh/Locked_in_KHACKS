"""Label-blind demo case selection, after the sealed credit run (plan §9.3, T35).

    python -m training.select_demo --data data/UCI_Credit_Card.csv

Only the model's inputs are loaded: neither the label nor any protected attribute is read into memory.
First choice is a case whose material S1 alert would reverse a Decline, then any material alert, then a minor
one; ties go to the lowest ID. Writes data/demo_selection.json (git-ignored: it names a dataset row).
"""
import argparse
import json
from pathlib import Path

import pandas as pd

from core.change import alerts as find_alerts
from core.engine import Engine
from training import evaluate
from training.common import uci_account

COLUMNS = ["ID", "LIMIT_BAL", "PAY_0", *[f"PAY_{i}" for i in range(2, 7)], *[f"BILL_AMT{i}" for i in range(1, 7)],
           *[f"PAY_AMT{i}" for i in range(1, 7)]]


def select(data_path, engine=None, runs=evaluate.RUNS, ids=evaluate.IDS):
    complete = [p for p in evaluate.earlier_runs("credit", runs) if json.loads(p.read_text())["status"] == "complete"]
    if not complete:
        raise evaluate.Refused("select demo cases only after the sealed credit run")
    engine = engine or Engine()
    sealed = set(json.loads((Path(ids) / "sealed_ids_credit.json").read_text()))
    df = pd.read_csv(data_path, usecols=COLUMNS)
    best = {}
    for row in df[df.ID.isin(sealed)].sort_values("ID").to_dict("records"):
        account, limit, records = uci_account(row)
        for alert in find_alerts(engine, records, limit, account):
            if alert["alert_class"] == "no_estimate":
                continue
            credit = alert["effects"][0]
            reverses = credit["old_outcome"] == "Decline" and credit["new_outcome"] != "Decline"
            rank = 0 if reverses and alert["alert_class"] == "material" else 1 if alert["alert_class"] == "material" else 2
            best.setdefault(rank, {"id": int(row["ID"]), "account_id": account, "alert": alert})
        if 0 in best:
            break
    if not best:
        raise evaluate.Refused("no sealed case has a scanner alert")
    choice = {"rank": min(best), "rule": "lowest ID in the best rank, label-blind", **best[min(best)]}
    (Path(ids) / "demo_selection.json").write_text(json.dumps(choice, indent=1) + "\n")
    return choice


if __name__ == "__main__":
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("--data", required=True)
    print(json.dumps(select(a.parse_args().data), indent=1))

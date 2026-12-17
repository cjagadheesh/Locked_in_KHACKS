"""Label-blind demo case selection, after the sealed credit run (plan §9.3, T35).

    python -m training.select_demo --data data/UCI_Credit_Card.csv

Refuses unless the latest sealed credit run is complete and was made with what is loaded now: the same freeze,
model, policies, data file and sealed rows. The choice must also agree with that run's alert yield, and records
which run it came from.

Only the model's inputs are parsed: neither the label nor any protected attribute becomes a column in memory.
First choice is a case whose material S1 alert would reverse a Decline, then any material alert, then a minor
one; ties go to the lowest ID. Writes data/demo_selection.json (git-ignored: it names a dataset row).
"""
import argparse
import json
from collections import Counter
from pathlib import Path

import pandas as pd

from core.change import alerts as find_alerts
from core.engine import Engine
from training import evaluate, freeze
from training.common import sha_obj, uci_account

COLUMNS = ["ID", "LIMIT_BAL", "PAY_0", *[f"PAY_{i}" for i in range(2, 7)], *[f"BILL_AMT{i}" for i in range(1, 7)],
           *[f"PAY_AMT{i}" for i in range(1, 7)]]


def completed_run(data_path, engine, runs, ids, freeze_path):
    """(path, record, sealed IDs) of the evaluation this selection belongs to, or a refusal."""
    refuse = evaluate.Refused
    earlier = sorted(evaluate.earlier_runs("credit", runs), key=lambda p: int(p.stem.rsplit("_", 1)[1]))
    if not earlier:
        raise refuse("select demo cases only after the sealed credit run")
    path, record = earlier[-1], json.loads(earlier[-1].read_text())
    if record["status"] != "complete":
        raise refuse(f"select demo cases only after the sealed credit run: {path.name} did not finish")
    if record["freeze"] != freeze.verify("credit", freeze_path):
        raise refuse(f"{path.name} was made under another freeze")
    if record.get("dependencies") != {t: engine.dependencies(t) for t in ("credit", "risk", "recs")}:
        raise refuse(f"{path.name} was made with another model or policy")
    if not record["data_sha256"] == engine.manifest["credit"]["data_sha256"] == evaluate.sha_file(data_path):
        raise refuse("this is not the evaluated data file")
    sealed = json.loads((Path(ids) / "sealed_ids_credit.json").read_text())
    expected = engine.manifest["credit"]["splits"]["test_sealed"]["ids_sha256"]
    if not sha_obj(sealed) == record.get("sealed_ids_sha256") == expected:
        raise refuse("the sealed row IDs are not the evaluated ones")
    return path, record, sealed


def select(data_path, engine=None, runs=evaluate.RUNS, ids=evaluate.IDS, freeze_path=freeze.FREEZE):
    engine = engine or Engine()
    path, record, sealed = completed_run(data_path, engine, runs, ids, freeze_path)
    df = pd.read_csv(data_path, usecols=COLUMNS)
    rows = df[df.ID.isin(sealed)].sort_values("ID").to_dict("records")
    if Counter(r["ID"] for r in rows) != Counter(sealed) or len(rows) != record["results"]["test_rows"]:
        raise evaluate.Refused("the rows in this file are not the evaluated ones")
    best = {}
    for row in rows:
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
    # the run counted Declines that a material S1 alert would reverse: rank 0 exists exactly when it found one
    if (0 in best) != (record["results"]["alert_yield"]["of_those_reversing"]["count"] > 0):
        raise evaluate.Refused(f"the alerts found now disagree with the alert yield in {path.name}")
    if not best:
        raise evaluate.Refused("no sealed case has a scanner alert")
    choice = {"rank": min(best), "rule": "lowest ID in the best rank, label-blind",
              "run": path.name, "run_sha256": evaluate.sha_file(path), "freeze_sha256": sha_obj(record["freeze"]),
              **best[min(best)]}
    (Path(ids) / "demo_selection.json").write_text(json.dumps(choice, indent=1) + "\n")
    return choice


if __name__ == "__main__":
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("--data", required=True)
    print(json.dumps(select(a.parse_args().data), indent=1))

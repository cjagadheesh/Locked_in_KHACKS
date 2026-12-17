"""Records the SHA of everything a sealed evaluation depends on (plan §8.6, §9.3). A person runs this once.

    python -m training.freeze credit --by "Name, Name" --confirm "FREEZE credit"
    python -m training.freeze fraud  --by "Name, Name" --confirm "FREEZE fraud"

It writes policies/freeze.json and changes nothing else. After it, editing any listed file blocks the
evaluation until the team decides what to do; an entry is never overwritten.
"""
import argparse
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FREEZE = ROOT / "policies" / "freeze.json"
FILES = {
    "credit": ["policies/credit-policy-v1.json", "policies/recs-catalogue-v1.json",
               "artifacts/credit_ebm.joblib", "artifacts/credit_lr.joblib", "artifacts/credit_xgb.json",
               "artifacts/credit_manifest.json", "artifacts/credit_xgb_manifest.json",
               "core/features.py", "core/engine.py", "core/multiplicity.py", "core/scanner.py", "core/recs.py",
               "core/change.py"],
    "fraud": ["policies/fraud-policy-v1.json", "artifacts/fraud_ebm.joblib", "artifacts/fraud_lr.joblib",
              "artifacts/fraud_manifest.json", "core/features.py", "core/engine.py"],
}


class NotFrozen(RuntimeError):
    pass


def shas(dataset):
    return {f: hashlib.sha256((ROOT / f).read_bytes()).hexdigest() for f in FILES[dataset]}


def read(path=FREEZE):
    return json.loads(Path(path).read_text()) if Path(path).exists() else {}


def freeze(dataset, by, confirm, path=FREEZE):
    if confirm != f"FREEZE {dataset}":
        raise NotFrozen(f'confirm with exactly "FREEZE {dataset}"')
    if not by.strip():
        raise NotFrozen("name who decided the freeze")
    record = read(path)
    if dataset in record:
        raise NotFrozen(f"{dataset} is already frozen; an entry is never overwritten")
    from core.engine import Engine

    Engine()  # hashes match the manifests and thresholds equal the calibrated ones
    record[dataset] = {"frozen_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "frozen_by": by,
                       "files": shas(dataset)}
    Path(path).write_text(json.dumps(record, indent=1, sort_keys=True) + "\n")
    return record[dataset]


def verify(dataset, path=FREEZE):
    """The freeze entry, if every listed file is still what was frozen."""
    entry = read(path).get(dataset)
    if not entry:
        raise NotFrozen(f"the {dataset} policy is not frozen: run training/freeze.py first")
    changed = [f for f, sha in shas(dataset).items() if entry["files"].get(f) != sha]
    if changed:
        raise NotFrozen(f"changed since the freeze: {', '.join(changed)}")
    return entry


if __name__ == "__main__":
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("dataset", choices=sorted(FILES))
    a.add_argument("--by", required=True)
    a.add_argument("--confirm", required=True)
    args = a.parse_args()
    print(json.dumps(freeze(args.dataset, args.by, args.confirm), indent=1))

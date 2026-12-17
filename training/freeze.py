"""Records everything a sealed evaluation depends on: files by SHA, packages by version (plan §8.6, §9.3).
A person runs this once.

    python -m training.freeze credit --by "Name, Name" --confirm "FREEZE credit"
    python -m training.freeze fraud  --by "Name, Name" --confirm "FREEZE fraud"

It writes policies/freeze.json and changes nothing else. After it, editing, adding or removing any
covered file, or running with other package versions, blocks the evaluation and the demo selection until the team
decides what to do; an entry is never overwritten.

Not covered: api/seed.py. The evaluation reads it only to refuse demo accounts that are in the sealed set, and
the chosen demo case is added to it after the evaluation.
"""
import argparse
import hashlib
import json
import platform
from importlib.metadata import PackageNotFoundError, version
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FREEZE = ROOT / "policies" / "freeze.json"
# the whole core: the engine imports it, and it produces every evaluated score, tier, offer and alert
SHARED = ["core/*.py", "training/common.py", "training/evaluate.py", "training/freeze.py", "requirements.txt"]
FILES = {
    "credit": ["policies/credit-policy-v1.json", "policies/recs-catalogue-v1.json",
               "artifacts/credit_ebm.joblib", "artifacts/credit_lr.joblib", "artifacts/credit_xgb.json",
               "artifacts/credit_manifest.json", "artifacts/credit_xgb_manifest.json",
               "artifacts/credit_policy.json", "training/select_demo.py", *SHARED],
    "fraud": ["policies/fraud-policy-v1.json", "artifacts/fraud_ebm.joblib", "artifacts/fraud_lr.joblib",
              "artifacts/fraud_manifest.json", "artifacts/fraud_policy.json", *SHARED],
}


class NotFrozen(RuntimeError):
    pass


def shas(dataset, root=None):
    root = Path(root or ROOT)
    found = {}
    for pattern in FILES[dataset]:
        paths = sorted(root.glob(pattern))
        if not paths:
            raise NotFrozen(f"missing: {pattern}")
        found |= {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in paths}
    return found


def packages():
    """The installed versions, which is what computes the numbers, not the pins."""
    out = {"python": ".".join(platform.python_version_tuple()[:2])}
    for line in (ROOT / "requirements.txt").read_text().split():
        name = line.partition("==")[0]
        try:
            out[name] = version(name)
        except PackageNotFoundError:
            out[name] = "not installed"
    return out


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
                       "files": shas(dataset), "packages": packages()}
    Path(path).write_text(json.dumps(record, indent=1, sort_keys=True) + "\n")
    return record[dataset]


def verify(dataset, path=FREEZE):
    """The freeze entry, if every covered file and package is still what was frozen."""
    entry = read(path).get(dataset)
    if not entry:
        raise NotFrozen(f"the {dataset} policy is not frozen: run training/freeze.py first")
    changed = []
    for was, current in ((entry["files"], shas(dataset)), (entry.get("packages", {}), packages())):
        changed += sorted(k for k in {*was, *current} if was.get(k) != current.get(k))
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

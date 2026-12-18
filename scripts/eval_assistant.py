"""T48: evaluate the selected provider and local argument extraction together.

    .venv/bin/python scripts/eval_assistant.py       (pass: at least 90%, p95 <= timeout)
"""
import json
import math
import sys
import time
from http.client import HTTPException
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from assistant import router  # noqa: E402

MONTHS = [f"2005-{m:02d}" for m in range(4, 10)]


def main():
    health = router.health()
    label = f"{health['provider']}/{health['model']}"
    if not health["reachable"]:
        raise SystemExit(f"{label} is unavailable; check the assistant provider configuration")
    rows = json.loads((ROOT / "assistant" / "eval_set.json").read_text())
    correct, seconds, timeouts = 0, [], 0
    for row in rows:
        started = time.monotonic()
        try:
            call = router.route(row["question"], MONTHS)
        except (OSError, ValueError, KeyError, HTTPException) as e:
            call = {"error": type(e).__name__}
            timeouts += isinstance(e, TimeoutError)
        seconds.append(time.monotonic() - started)
        # The default decision for an unqualified question in this suite is credit.
        kind = call.get("decision_type") or "credit"
        ok = call.get("tool") == row["tool"] and (row["tool"] == "none" or (
            kind == row["decision_type"] and call.get("month") == row["month"]))
        correct += ok
        if not ok:
            print(f"miss: {row['question']!r} -> {call}")
    p95 = sorted(seconds)[math.ceil(0.95 * len(seconds)) - 1]
    print(f"{label}: {correct}/{len(rows)} correct, p95 {p95:.2f} s, {timeouts} timeouts")
    if correct < 0.9 * len(rows) or p95 > router.TIMEOUT:
        raise SystemExit(1)


if __name__ == "__main__":
    main()

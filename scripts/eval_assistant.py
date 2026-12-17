"""T48: how often the local model picks the right tool, decision type and month. Needs Ollama running.

    .venv/bin/python scripts/eval_assistant.py       (pass: at least 36 of 40)
"""
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from assistant import router  # noqa: E402

MONTHS = [f"2005-{m:02d}" for m in range(4, 10)]


def main():
    if not router.reachable():
        raise SystemExit(f"{router.MODEL} is not available at {router.URL}")
    rows = json.loads((ROOT / "assistant" / "eval_set.json").read_text())
    correct, seconds = 0, []
    for row in rows:
        started = time.monotonic()
        try:
            call = router.route(row["question"], MONTHS)
        except (OSError, ValueError, KeyError) as e:
            call = {"error": type(e).__name__}
        seconds.append(time.monotonic() - started)
        ok = call.get("tool") == row["tool"] and (row["tool"] == "none" or (
            call.get("decision_type") in (row["decision_type"], None) and call.get("month") == row["month"]))
        correct += ok
        if not ok:
            print(f"miss: {row['question']!r} -> {call}")
    seconds.sort()
    print(f"{router.MODEL}: {correct}/{len(rows)} correct, p95 {seconds[int(0.95 * len(seconds)) - 1]:.1f} s")


if __name__ == "__main__":
    main()

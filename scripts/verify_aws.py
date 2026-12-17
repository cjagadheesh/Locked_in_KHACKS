"""Compare the live Lambda alias against the local core, without fallback.

AWS_PROFILE=retrace .venv/bin/python scripts/verify_aws.py
Only the existing parity fixtures and made-up demo cases are sent.
"""
import json
import os
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from api.scorer import Scorer, boto_invoke
from core.engine import CORE_VERSION, Engine
from scripts.verify_lambda import cases


def main():
    engine = Engine()
    function = os.environ.get("RETRACE_LAMBDA_FUNCTION", "retrace-decide")
    invoke = boto_invoke(function)
    scorer = Scorer(engine, invoke)
    elapsed, mismatches, ids = [], [], set()
    for name, event in cases():
        expected = json.loads(json.dumps(scorer.local(event["inputs"])))
        start = time.monotonic()
        reply = invoke(event)
        elapsed.append(time.monotonic() - start)
        request = reply.get("request_id")
        if not request or request in ids:
            raise RuntimeError(f"Missing or repeated AWS request ID on {name}")
        ids.add(request)
        if (reply["core_version"] != CORE_VERSION or reply["model_sha"] != engine.model_sha
                or reply["policy_sha"] != engine.policy_sha or reply["results"] != expected):
            mismatches.append(name)
        if len(elapsed) == 1:
            print(f"{function}:live first round trip {elapsed[0]:.3f} s", flush=True)
    if len(elapsed) < 2:
        raise RuntimeError("Missing parity cases")
    print(f"{len(ids) - len(mismatches)}/{len(ids)} AWS results identical to the local core")
    print(f"Subsequent median round trip {statistics.median(elapsed[1:]) * 1000:.0f} ms")
    if mismatches:
        raise SystemExit(f"Different results for {mismatches[:5]}")


if __name__ == "__main__":
    main()

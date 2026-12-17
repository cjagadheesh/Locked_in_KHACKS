"""AWS Lambda `sudhaar-decide`: scoring only. No database, no signing key, no network calls."""
from core.engine import CORE_VERSION, Engine

_engine = None


def handler(event, context):
    global _engine
    if _engine is None:
        _engine = Engine()  # verifies artifact hashes before loading
    inputs = event["inputs"]
    if "records" in inputs:
        results = _engine.credit(inputs["records"], inputs["limit"], inputs["account_id"])
    else:
        results = {"fraud": _engine.fraud(inputs["application"], inputs["application_id"])}
    return {"core_version": CORE_VERSION, "model_sha": _engine.model_sha, "policy_sha": _engine.policy_sha,
            "request_id": getattr(context, "aws_request_id", None), "results": results}

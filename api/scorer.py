"""Scores new decisions on Lambda when configured, otherwise on the local core (plan §5.10, F10).

Lambda is used only if it reports the same core, model and policy hashes as this laptop. Any failure falls
back to the local core, so the demo works offline. Replay, previews and alerts are always local.
"""
import json
import logging
import os

from core.engine import CORE_VERSION

log = logging.getLogger("retrace.scorer")


def boto_invoke(function, region=None, qualifier="live"):
    """An invoke(payload) -> response callable for the deployed function. Needs boto3 and credentials."""
    import boto3
    from botocore.config import Config

    session = boto3.Session()
    region = region or os.getenv("RETRACE_LAMBDA_REGION") or session.region_name or "ap-southeast-2"

    def client(timeout):
        return session.client("lambda", region_name=region, config=Config(
            connect_timeout=3, read_timeout=timeout, retries={"max_attempts": 0}))

    # The first request loads both model bundles. Keep later offline fallbacks quick.
    first, warm = client(15), client(5)
    ready = False

    def invoke(payload):
        nonlocal ready
        active = warm if ready else first
        response = active.invoke(FunctionName=function, Qualifier=qualifier, Payload=json.dumps(payload).encode())
        if response.get("FunctionError"):
            raise RuntimeError(response["FunctionError"])
        result = json.loads(response["Payload"].read())
        ready = True
        return result

    return invoke


class Scorer:
    def __init__(self, engine, invoke=None):
        self.engine, self.invoke = engine, invoke
        self.last = "local"
        function = os.environ.get("RETRACE_LAMBDA_FUNCTION")
        if invoke is None and function:
            try:
                self.invoke = boto_invoke(function)
            except Exception as e:  # boto3 missing or not configured: stay local
                log.warning("Lambda not available, scoring locally: %s", e)

    def local(self, inputs):
        if "records" in inputs:
            return self.engine.credit(inputs["records"], inputs["limit"], inputs["account_id"])
        return {"fraud": self.engine.fraud(inputs["application"], inputs["application_id"])}

    def score(self, inputs):
        self.last = "local"
        if self.invoke:
            try:
                reply = self.invoke({"inputs": inputs})
                expected = {"core_version": CORE_VERSION, "model_sha": self.engine.model_sha,
                            "policy_sha": self.engine.policy_sha}
                wrong = [k for k, v in expected.items() if reply.get(k) != v]
                wrong += [f"{k} dependencies" for k, v in reply["results"].items()
                          if v.get("dependencies") != self.engine.dependencies(k)]  # calibration among them
                if wrong:
                    log.error("Lambda result rejected, different %s", ", ".join(wrong))
                else:
                    chip = {"source": "aws_lambda", "request_id": reply.get("request_id")}
                    results = {k: {**v, "scorer": chip} for k, v in reply["results"].items()}
                    self.last = "aws_lambda"
                    return results
            except Exception as e:
                log.warning("Lambda failed, scoring locally: %s", e)
        return self.local(inputs)

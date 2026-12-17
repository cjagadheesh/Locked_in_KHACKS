"""Exercise the SDK settings without signing in to AWS or sending any data."""
from io import BytesIO
from types import SimpleNamespace

import boto3
import pytest

from api.scorer import boto_invoke


@pytest.mark.parametrize("override,profile,expected", [
    (None, None, "ap-southeast-2"),
    (None, "ap-south-1", "ap-south-1"),
    ("ap-southeast-2", "ap-south-1", "ap-southeast-2"),
])
def test_invoke_region_alias_and_timeouts(monkeypatch, override, profile, expected):
    calls = []

    def client(service, region_name, config):
        assert service == "lambda" and region_name == expected
        assert config.connect_timeout == 3 and config.retries["max_attempts"] == 0

        def invoke(**kwargs):
            assert kwargs == {"FunctionName": "retrace-decide", "Qualifier": "live", "Payload": b"{}"}
            calls.append(config.read_timeout)
            if len(calls) == 1:
                raise TimeoutError
            return {"Payload": BytesIO(b'{"results": {}}')}

        return SimpleNamespace(invoke=invoke)

    monkeypatch.setattr(boto3, "Session", lambda: SimpleNamespace(region_name=profile, client=client))
    monkeypatch.delenv("RETRACE_LAMBDA_REGION", raising=False)
    if override:
        monkeypatch.setenv("RETRACE_LAMBDA_REGION", override)
    invoke = boto_invoke("retrace-decide")
    with pytest.raises(TimeoutError):
        invoke({})
    assert invoke({}) == invoke({}) == {"results": {}}
    assert calls == [15, 15, 5]

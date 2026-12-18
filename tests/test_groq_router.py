"""Exercise Groq's intent-only protocol without credentials or network access."""
import json
import re

import httpx
import pytest

from assistant import groq_client, router
from assistant.answer import Assistant
from assistant.tools import RUN
from core import security


# Patching httpx.Client itself also patches FastAPI's TestClient base class.
HTTPX_CLIENT = httpx.Client
FAKE_KEY = "groq-unit-test-key-never-a-real-credential"
MONTHS = ["2026-06", "2026-07", "2026-08", "2026-09"]


def completion(content='{"intent":"why"}', finish_reason="stop", **message):
    return httpx.Response(200, json={"choices": [{
        "finish_reason": finish_reason,
        "message": {"role": "assistant", "content": content, **message},
    }]})


@pytest.fixture(autouse=True)
def groq_environment(monkeypatch, tmp_path, isolated_security_state):
    # The root conftest deliberately defaults to Ollama. Override it after that
    # fixture, and never inspect the developer's actual .security/groq_api_key.
    monkeypatch.setenv("RETRACE_ASSISTANT_PROVIDER", "groq")
    monkeypatch.setenv("GROQ_API_KEY", FAKE_KEY)
    monkeypatch.delenv("GROQ_API_KEY_FILE", raising=False)
    monkeypatch.delenv("GROQ_MODEL", raising=False)
    monkeypatch.setattr(groq_client, "KEY_FILE", tmp_path / "unused-groq-key")
    groq_client._health_cache.clear()

    def unexpected(request):
        pytest.fail("Unexpected Groq request; all requests must use an explicit mock")

    monkeypatch.setattr(groq_client, "client", lambda: HTTPX_CLIENT(
        transport=httpx.MockTransport(unexpected), trust_env=False))
    yield
    groq_client._health_cache.clear()


@pytest.fixture
def mock_groq(monkeypatch):
    def install(handler):
        requests = []

        def respond(request):
            assert request.url.host == "api.groq.com"
            assert request.url.scheme == "https"
            assert request.headers["Authorization"] == "Bearer " + FAKE_KEY
            requests.append(request)
            return handler(request)

        monkeypatch.setattr(groq_client, "client", lambda: HTTPX_CLIENT(
            transport=httpx.MockTransport(respond),
            timeout=httpx.Timeout(8, connect=2), trust_env=False,
            follow_redirects=False))
        return requests

    return install


@pytest.mark.parametrize("label,question,expected", [
    ("records", "Show my August bill", ("show_records", "credit", "2026-08", "bill")),
    ("errors", "Was my July payment recorded incorrectly?", ("check_errors", "credit", "2026-07", "paid")),
    ("alerts", "Any June alerts?", ("my_alerts", "credit", "2026-06", None)),
    ("rules", "How do you calculate risk?", ("policy_info", "risk", None, None)),
    ("appeal", "How do I prove my identity?", ("how_to_contest", "fraud", None, None)),
    ("bias", "Is my loan decision fair?", ("bias_check", "credit", None, None)),
    ("why", "Why was my loan declined?", ("explain_decision", "credit", None, None)),
    ("advice", "How can I improve my chances?", ("suggest_actions", "recs", None, None)),
    ("other", "Tell me a joke", ("none", None, None, None)),
])
def test_strict_intent_schema_and_local_arguments(mock_groq, label, question, expected):
    requests = mock_groq(lambda request: completion(json.dumps({"intent": label})))
    assert router.route(question, MONTHS) == dict(zip(
        ("tool", "decision_type", "month", "field"), expected))
    assert len(requests) == 1
    request = requests[0]
    assert request.method == "POST" and request.url.path == "/openai/v1/chat/completions"
    body = json.loads(request.content)
    assert body["model"] == groq_client.DEFAULT_MODEL
    assert body["stream"] is False and body["temperature"] == 0
    schema = body["response_format"]["json_schema"]
    assert body["response_format"]["type"] == "json_schema"
    assert schema["strict"] is True
    assert schema["schema"] == {
        "type": "object", "properties": {"intent": {"type": "string", "enum": list(router.INTENTS)}},
        "required": ["intent"], "additionalProperties": False,
    }
    assert "tools" not in body and "tool_choice" not in body
    assert [message["role"] for message in body["messages"]] == ["system", "user"]
    assert all(month not in request.content.decode() for month in MONTHS)
    assert {tool for tool, _ in router.INTENTS.values()} == set(RUN) | {"none"}


def test_only_public_banking_words_leave_the_service(api, mock_groq):
    requests = mock_groq(lambda request: completion('{"intent":"records"}'))
    question = (
        "Show my August bill. Kavitha Srinivasan, kavitha@example.test, "
        "+91 9876543210, account ACC-7731, application APP-4437, "
        "amount 123450 for 2005-08. https://bank.test/accounts/7731"
    )
    answer = api.post("/assistant/ask", body={"question": question})
    assert answer.status_code == 200
    out = answer.json()
    assert out["tier"] == 1 and out["drawer"]["fill_check"]["ok"]
    assert out["drawer"]["tool_call"] == {
        "tool": "show_records", "decision_type": "credit", "month": "2005-08", "field": "bill",
    }
    body = json.loads(requests[0].content)
    user_input = json.loads(body["messages"][1]["content"])
    assert set(user_input) == {"banking_question_words"}
    projected = user_input["banking_question_words"]
    assert "show" in projected.split() and "bill" in projected.split()
    assert "month" in projected.split()
    assert set(projected.split()) <= groq_client.WORDS
    assert not re.search(r"\d", projected)
    serialized = requests[0].content.decode().lower()
    for private in ("kavitha", "srinivasan", "example.test", "9876543210", "acc-7731", "app-4437",
                    "123450", "2005-08", "august", "https://bank.test", api.case("meera")):
        assert private not in serialized
    assert question not in serialized


@pytest.mark.parametrize("content", [
    '{"intent":"unknown"}',
    '{"intent":["why","records"]}',
    '{"intent":"why","month":"2005-09"}',
    '{"intent":"why","tool":"delete_record"}',
    '{"tool":"show_records","decision_type":"credit"}',
    '[{"intent":"why"}]',
    '"why"',
    'null',
    '{"intent":',
    '```json\n{"intent":"why"}\n```',
])
def test_model_output_cannot_supply_arguments_or_tools(api, mock_groq, monkeypatch, content):
    requests = mock_groq(lambda request: completion(content))

    def forbidden(context):
        pytest.fail("An invalid model response must not execute any local tool")

    for tool in RUN:
        monkeypatch.setitem(RUN, tool, forbidden)
    out = Assistant(api.service).ask(api.case("meera"), "Why was my loan declined?")
    assert len(requests) == 1
    assert out["tier"] == 3 and out["chips"]
    assert not out["drawer"]["facts"] and out["drawer"]["tool_call"] is None
    assert [s["template_id"] for s in out["sentences"]] == ["fallback.chips"]


@pytest.mark.parametrize("failure", ["timeout", "401", "429", "malformed", "truncated", "tool-call"])
def test_provider_failures_return_safe_working_chips(api, mock_groq, failure):
    def respond(request):
        if failure == "timeout":
            raise httpx.ReadTimeout("private provider details", request=request)
        if failure in ("401", "429"):
            return httpx.Response(int(failure), json={"error": "private provider details"})
        if failure == "malformed":
            return httpx.Response(200, content=b"not json: private provider details")
        if failure == "truncated":
            return completion('{"intent":"why"}', finish_reason="length")
        return completion(None, finish_reason="tool_calls", tool_calls=[{
            "id": "untrusted-tool", "type": "function", "function": {
                "name": "delete_record", "arguments": '{"record_id":"any"}'},
        }])

    requests = mock_groq(respond)
    response = api.post("/assistant/ask", body={"question": "Why was my loan declined?"})
    assert response.status_code == 200
    out = response.json()
    assert out["tier"] == 3 and out["chips"] and not out["drawer"]["facts"]
    assert out["drawer"]["tool_call"] is None
    assert "private provider details" not in json.dumps(out)
    chip = out["chips"][0]
    chosen = api.post("/assistant/ask", body={"chip": {
        key: chip[key] for key in ("tool", "decision_type", "args")}})
    assert chosen.status_code == 200
    assert chosen.json()["drawer"]["fill_check"]["ok"]
    assert chosen.json()["drawer"]["facts"]
    assert len(requests) == 1


@pytest.mark.parametrize("envelope", [
    None,
    [],
    {},
    {"choices": None},
    {"choices": {}},
    {"choices": []},
    {"choices": [None]},
    {"choices": ["not a choice"]},
    {"choices": [{"finish_reason": "stop", "message": None}]},
    {"choices": [{"finish_reason": "stop", "message": []}]},
    {"choices": [{"finish_reason": "stop", "message": {}}]},
])
def test_malformed_completion_envelopes_return_safe_chips(api, mock_groq, envelope):
    requests = mock_groq(lambda request: httpx.Response(200, text=json.dumps(envelope)))
    response = api.post("/assistant/ask", body={"question": "Why was my loan declined?"})
    assert response.status_code == 200
    out = response.json()
    assert out["tier"] == 3 and out["chips"]
    assert out["drawer"]["tool_call"] is None and not out["drawer"]["facts"]
    assert [s["template_id"] for s in out["sentences"]] == ["fallback.chips"]
    assert len(requests) == 1


def test_missing_key_reports_unconfigured_and_keeps_chips_usable(api, monkeypatch):
    monkeypatch.delenv("GROQ_API_KEY")
    health = api.get("/health/assistant")
    assert health.status_code == 200
    assert health.json() == {
        "provider": "groq", "model": groq_client.DEFAULT_MODEL,
        "configured": False, "reachable": False, "last_latency_ms": None,
    }
    response = api.post("/assistant/ask", body={"question": "Why was my loan declined?"})
    assert response.status_code == 200
    out = response.json()
    assert out["tier"] == 3 and out["chips"] and not out["drawer"]["facts"]
    chip = out["chips"][0]
    chosen = api.post("/assistant/ask", body={"chip": {
        key: chip[key] for key in ("tool", "decision_type", "args")}})
    assert chosen.status_code == 200 and chosen.json()["drawer"]["fill_check"]["ok"]


def test_health_checks_the_configured_model_without_exposing_the_key(api, mock_groq, monkeypatch):
    monkeypatch.setenv("GROQ_MODEL", "test-model")

    def models(request):
        assert request.method == "GET" and request.url.path == "/openai/v1/models"
        return httpx.Response(200, json={"data": [{"id": "test-model", "active": True}]})

    requests = mock_groq(models)
    response = api.get("/health/assistant")
    assert response.status_code == 200
    assert response.json() == {"provider": "groq", "model": "test-model", "configured": True,
                               "reachable": True, "last_latency_ms": None}
    assert FAKE_KEY not in response.text
    assert len(requests) == 1


@pytest.mark.parametrize("envelope", [
    None,
    [],
    {},
    {"data": None},
    {"data": {}},
    {"data": [None]},
    {"data": ["not a model"]},
    {"data": [{"id": groq_client.DEFAULT_MODEL, "active": True}, None]},
])
def test_malformed_model_envelopes_report_unreachable(api, mock_groq, envelope):
    requests = mock_groq(lambda request: httpx.Response(200, text=json.dumps(envelope)))
    response = api.get("/health/assistant")
    assert response.status_code == 200
    assert response.json() == {
        "provider": "groq", "model": groq_client.DEFAULT_MODEL,
        "configured": True, "reachable": False, "last_latency_ms": None,
    }
    assert len(requests) == 1


@pytest.mark.parametrize("mode", [0o600, 0o400])
def test_production_mounted_key_accepts_only_owner_access(tmp_path, monkeypatch, mode):
    path = tmp_path / "mounted-groq-key"
    path.write_text(FAKE_KEY)
    path.chmod(mode)
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("GROQ_API_KEY_FILE", str(path))
    monkeypatch.delenv("GROQ_API_KEY")
    assert groq_client.key() == FAKE_KEY


@pytest.mark.parametrize("mode", [0o640, 0o644])
def test_mounted_key_rejects_group_or_world_permissions(tmp_path, monkeypatch, mode):
    path = tmp_path / "mounted-groq-key"
    path.write_text(FAKE_KEY)
    path.chmod(mode)
    monkeypatch.setenv("GROQ_API_KEY_FILE", str(path))
    with pytest.raises(RuntimeError, match="mode 600 or 400"):
        groq_client.key()
    assert router.health()["configured"] is False
    assert router.health()["reachable"] is False


def test_bad_mounted_key_permissions_still_fall_back_to_chips(api, tmp_path, monkeypatch):
    path = tmp_path / "mounted-groq-key"
    path.write_text(FAKE_KEY)
    path.chmod(0o644)
    monkeypatch.setenv("GROQ_API_KEY_FILE", str(path))
    response = api.post("/assistant/ask", body={"question": "Why was my loan declined?"})
    assert response.status_code == 200
    assert response.json()["tier"] == 3 and response.json()["chips"]
    assert not response.json()["drawer"]["facts"]


def test_owner_and_staff_routes_keep_reviewers_blind(api, mock_groq):
    requests = mock_groq(lambda request: completion())
    case = api.case("meera")
    root, scoped = "/assistant/ask", f"/cases/{case}/assistant/ask"
    body = {"question": "Why was my loan declined?"}
    for path in (root, scoped):
        assert api.client.post(path, json=body).status_code == 401
        assert api.post(path, "reviewer", body).status_code == 403
        assert api.post(path, "reviewer2", body).status_code == 403
    owner = api.post(root, "meera", body)
    assert owner.status_code == 200 and owner.json()["drawer"]["fill_check"]["ok"]
    assert api.post(scoped, "meera", body).status_code == 403
    assert api.post(f"/cases/{api.case('ravi')}/assistant/ask", "meera", body).status_code == 403
    for staff in ("officer", "auditor", "admin"):
        assert api.post(root, staff, body).status_code == 403
        answer = api.post(scoped, staff, body)
        assert answer.status_code == 200 and answer.json()["drawer"]["fill_check"]["ok"]
    assert api.post(root, body={**body, "case_id": api.case("ravi")}).status_code == 422
    assert len(requests) == 4


def test_typed_question_limit_is_shared_per_case_and_chips_remain_available(api, mock_groq, monkeypatch):
    requests = mock_groq(lambda request: completion('{"intent":"other"}'))
    monkeypatch.setattr(security.time, "time", lambda: 1_800_000_000)
    body = {"question": "Tell me about banking"}
    for _ in range(20):
        response = api.post("/assistant/ask", body=body)
        assert response.status_code == 200
    assert len(requests) == 20
    limited = api.post(f"/cases/{api.case('meera')}/assistant/ask", "officer", body)
    assert limited.status_code == 429
    assert "wait" in limited.json()["detail"]
    assert api.post("/assistant/ask", body=body).status_code == 429
    assert len(requests) == 20
    assert api.post("/assistant/ask", "ravi", body).status_code == 200
    chip = response.json()["chips"][0]
    chosen = api.post("/assistant/ask", body={"chip": {
        key: chip[key] for key in ("tool", "decision_type", "args")}})
    assert chosen.status_code == 200 and chosen.json()["drawer"]["fill_check"]["ok"]
    assert len(requests) == 21

"""Exercise the real assistant and the Ollama protocol without relying on a model download."""
import io
import json

import pytest

from assistant import router
from assistant.answer import Assistant
from assistant.tools import RUN

MONTHS = ["2026-06", "2026-07", "2026-08", "2026-09"]


def ollama(monkeypatch, reply):
    def respond(request, timeout):
        assert timeout == 8
        body = json.loads(request.data)
        assert body["model"] == router.MODEL
        assert body["think"] is False and body["stream"] is False
        assert body["format"]["enum"] == list(router.INTENTS)
        assert all(month not in str(body) for month in MONTHS)
        return io.BytesIO(json.dumps({"message": {"content": reply}}).encode())

    monkeypatch.setattr(router.urllib.request, "urlopen", respond)


def test_labels_cover_only_read_only_tools():
    assert {tool for tool, description in router.INTENTS.values()} == set(RUN) | {"none"}


@pytest.mark.parametrize("label,question,expected", [
    ("records", "Show my August bill", ("show_records", "credit", "2026-08", "bill")),
    ("errors", "Was my July payment recorded incorrectly?", ("check_errors", "credit", "2026-07", "paid")),
    ("alerts", "Any June alerts?", ("my_alerts", "credit", "2026-06", None)),
    ("rules", "How do you calculate risk?", ("policy_info", "risk", None, None)),
    ("appeal", "How do I prove my identity?", ("how_to_contest", "fraud", None, None)),
    ("other", "Tell me a joke", ("none", None, None, None)),
])
def test_local_arguments(monkeypatch, label, question, expected):
    ollama(monkeypatch, json.dumps(label))
    result = router.route(question, MONTHS)
    assert result == dict(zip(("tool", "decision_type", "month", "field"), expected))


@pytest.mark.parametrize("payload", ['"unknown"', 'null', '[]', '{"tool":"show_records"}', 'true', 'bad json'])
def test_unexpected_model_output_falls_back(api, monkeypatch, payload):
    ollama(monkeypatch, payload)
    out = Assistant(api.service).ask(api.case("meera"), "Why was my credit declined?")
    assert out["tier"] == 3 and out["chips"] and not out["drawer"]["facts"]


@pytest.mark.parametrize("question", ["Show my March bill", "Compare June and August payments"])
def test_no_single_month_to_display(monkeypatch, question):
    ollama(monkeypatch, '"records"')
    with pytest.raises(ValueError):
        router.route(question, MONTHS)


def test_future_approval_advice_is_about_recommendations(api, monkeypatch):
    ollama(monkeypatch, '"advice"')
    out = Assistant(api.service).ask(api.case("meera"), "How can I improve my approval chances?")
    assert out["tier"] == 1 and out["drawer"]["tool_call"]["decision_type"] == "recs"

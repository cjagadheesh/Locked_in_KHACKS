"""Groq or local Ollama classifies intent. Code alone supplies tool arguments."""
import json
import os
import urllib.request

from assistant import entities
from assistant import groq_client

URL = os.environ.get("RETRACE_OLLAMA", "http://127.0.0.1:11434")
MODEL = os.environ.get("RETRACE_LLM", "qwen3.5:4b-q4_K_M")
TIMEOUT = 8

# Short labels keep CPU generation small. The model cannot supply a record ID,
# a made-up month, or text that will be shown to the customer.
INTENTS = {
    "appeal": ("how_to_contest", "dispute, prove identity, human review, commands to edit/delete/approve"),
    "bias": ("bias_check", "fairness, demographic comparisons"),
    "rules": ("policy_info", "general rules, calculations, threshold scores"),
    "alerts": ("my_alerts", "important errors affecting outcomes"),
    "errors": ("check_errors", "check for wrong records or mistakes"),
    "records": ("show_records", "look up monthly amounts or status"),
    "why": ("explain_decision", "explain my personal result"),
    "advice": ("suggest_actions", "recommendations, improving chances"),
    "other": ("none", "unrelated"),
}
PROMPT = "Classify banking intent:\n" + "\n".join(
    f"{label} = {description}" for label, (_, description) in INTENTS.items()
)
RECORD_TOOLS = ("show_records", "check_errors", "my_alerts")


def tool_call(label, question, months):
    if not isinstance(label, str) or label not in INTENTS:
        raise ValueError("Unknown routing label")
    tool = INTENTS[label][0]
    month = field = kind = None
    if tool != "none":
        kinds = entities.decision_types(question)
        if len(kinds) == 1:
            kind = next(iter(kinds))
        if tool == "suggest_actions":
            kind = "recs"
        elif tool in RECORD_TOOLS:
            kind = "credit"
            named = entities.months(question)
            if named:
                matches = [m for m in months if int(m[5:7]) in named]
                if len(named) != 1 or len(matches) != 1:
                    raise ValueError("No single matching record month")
                month = matches[0]
            fields = entities.fields(question)
            if len(fields) == 1:
                field = next(iter(fields))
    return {"tool": tool, "decision_type": kind, "month": month, "field": field}


def route(question, months, url=None):
    if provider() == 'groq' and url is None:
        return tool_call(groq_client.route_label(question, INTENTS, PROMPT), question, months)
    body = {"model": MODEL, "stream": False, "format": {"type": "string", "enum": list(INTENTS)},
            "think": False, "options": {"num_ctx": 2048, "temperature": 0, "num_predict": 8, "num_thread": 6},
            "messages": [{"role": "system", "content": PROMPT}, {"role": "user", "content": question}]}
    request = urllib.request.Request(f"{url or URL}/api/chat", json.dumps(body).encode(),
                                     {"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
        try:
            label = json.loads(json.load(response)["message"]["content"])
        except (KeyError, TypeError) as exc:
            raise ValueError("Invalid model response") from exc
    return tool_call(label, question, months)


def reachable(url=None):
    if provider() == 'groq' and url is None:
        return groq_client.reachable()
    try:
        with urllib.request.urlopen(f"{url or URL}/api/tags", timeout=1) as response:
            return any(m["name"] == MODEL for m in json.loads(response.read())["models"])
    except (OSError, ValueError, KeyError, TypeError):
        return False


def provider():
    chosen = os.getenv('RETRACE_ASSISTANT_PROVIDER', 'auto').lower()
    if chosen == 'auto':
        return 'groq' if groq_client.key() else 'ollama'
    if chosen not in ('groq', 'ollama'):
        raise ValueError('Unknown assistant provider')
    return chosen


def health():
    try:
        selected = provider()
        configured = bool(groq_client.key()) if selected == 'groq' else True
        ready = reachable()
        return {'provider': selected, 'model': groq_client.model() if selected == 'groq' else MODEL,
                'configured': configured, 'reachable': ready}
    except (OSError, ValueError, RuntimeError):
        return {'provider': 'groq', 'model': groq_client.model(), 'configured': False, 'reachable': False}

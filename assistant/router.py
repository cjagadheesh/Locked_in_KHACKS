"""The local model picks one read-only tool. It writes nothing the person sees (plan §5.12)."""
import json
import os
import urllib.request

URL = os.environ.get("SUDHAAR_OLLAMA", "http://127.0.0.1:11434")
MODEL = os.environ.get("SUDHAAR_LLM", "qwen3:4b")  # Qwen3-4B; set the exact tag you pulled
TIMEOUT = 8

TOOLS = {
    "explain_decision": "why the result is what it is",
    "show_records": "the monthly records used (bill, payment, late or not)",
    "check_errors": "whether any record looks wrong or inconsistent",
    "my_alerts": "alerts about errors that would change a result",
    "bias_check": "whether people in the same group are treated differently",
    "policy_info": "the rules and thresholds",
    "how_to_contest": "how to dispute or appeal; also any request to change, approve or delete something",
    "suggest_actions": "what the person can do to improve",
}


def prompt(months):
    tools = "\n".join(f"- {name}: {what}" for name, what in TOOLS.items())
    return ("You route a question to one tool. The question may be English, Tamil or mixed. Reply with JSON only: "
            '{"tool": <name or "none">, "decision_type": <"credit","risk","fraud","recs" or null>, '
            f'"month": <one of {months} or null>, "field": <"status","bill","paid" or null>}}.\nTools:\n{tools}')


def route(question, months, url=None):
    schema = {"type": "object", "required": ["tool", "decision_type", "month", "field"], "properties": {
        "tool": {"enum": [*TOOLS, "none"]}, "decision_type": {"enum": ["credit", "risk", "fraud", "recs", None]},
        "month": {"enum": [*months, None]}, "field": {"enum": ["status", "bill", "paid", None]}}}
    body = {"model": MODEL, "stream": False, "format": schema, "think": False, "options": {"temperature": 0},
            "messages": [{"role": "system", "content": prompt(months)}, {"role": "user", "content": question}]}
    request = urllib.request.Request(f"{url or URL}/api/chat", json.dumps(body).encode(),
                                     {"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
        return json.loads(json.loads(response.read())["message"]["content"])


def reachable(url=None):
    try:
        with urllib.request.urlopen(f"{url or URL}/api/tags", timeout=1) as response:
            return any(m["name"] == MODEL for m in json.loads(response.read())["models"])
    except (OSError, ValueError, KeyError):
        return False

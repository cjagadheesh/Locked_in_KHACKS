"""Question -> one tool -> template sentences -> fill check (plan §5.12). No tool can write."""
import json
import re
import time
from http.client import HTTPException
from pathlib import Path

from assistant import entities, router, tools
from core.reasons import month_name

TEMPLATES = json.loads((Path(__file__).parent / "templates.json").read_text())
MONEY, PERCENT, FINE_PERCENT = ("bill", "paid", "el"), ("review", "decline", "lgd", "ccf", "rate"), ("verify", "hold")
CHIPS = json.loads(Path(__file__).with_name("chips.json").read_text())
FIELD_WORDS = {"status": "payment status", "bill": "bill", "paid": "payment"}
RECORD_TOOLS = router.RECORD_TOOLS
CREDIT_ONLY = (*RECORD_TOOLS, "suggest_actions")


def fill(name, value):
    if name == "month":
        return month_name(value)
    if name == "field":
        return FIELD_WORDS[value]
    if name in MONEY:
        return f"{value:,.0f}"
    if name in PERCENT:
        return f"{value:.0%}"
    if name in FINE_PERCENT:
        return f"{value:.1%}"
    return str(value)


def render(template_id, values, lang="en"):
    # Both languages use static, reviewed text. Require identical fact slots even when reordered.
    template = TEMPLATES[template_id]
    line = template[lang]
    if lang == "ta":
        if not line:
            return None
        slots = r"\{(\w+)\}"
        if (sorted(re.findall(slots, line)) != sorted(re.findall(slots, template["en"]))
                or re.search(r"[{}]", re.sub(slots, "", line))):
            return None
    return line.format(**{k: fill(k, v) for k, v in values.items()})


def check(sentences, facts):
    """Read every filled value back out of the text and compare it with its fact."""
    if len(sentences) != len(facts):
        return False, "A sentence has no fact behind it."
    for sentence, f in zip(sentences, facts):
        wanted = f"{f['kind']}.{f['value']}"
        if sentence["template_id"] != wanted:
            return False, f"Wrong template for {f['id']}."
        if sentence["text"].get("ta") != render(wanted, f["values"], "ta"):
            return False, f"A translated value does not match {f['id']}."
        parts = re.split(r"\{(\w+)\}", TEMPLATES[wanted]["en"])
        pattern = "".join(f"(?P<{p}>.*?)" if i % 2 else re.escape(p) for i, p in enumerate(parts))
        found = re.fullmatch(pattern, sentence["text"]["en"], re.S)
        if not found or any(v != fill(k, f["values"][k]) for k, v in found.groupdict().items()):
            return False, f"A filled value does not match {f['id']}."
    return True, f"{len(facts)} sentences match their facts."


def plant(sentences):
    """The labelled test button: change one value in the finished text."""
    for s in sentences:
        text = s["text"]["en"]
        changed = re.sub(r"\d", lambda m: str((int(m[0]) + 1) % 10), text, count=1)
        if changed != text:
            s["text"] = {**s["text"], "en": changed}
            return
    sentences[0]["text"] = {**sentences[0]["text"], "en": sentences[0]["text"]["en"] + " (changed)"}


def sentence(template_id, **values):
    return {"template_id": template_id, "text": {"en": render(template_id, values), "ta": render(template_id, values, "ta")}}


class Assistant:
    def __init__(self, service, route=router.route):
        self.service, self.route, self.last_latency_ms = service, route, None

    def chips(self, dataset, decision_type, month=None):
        return [{"label": label.copy(), "tool": tool, "decision_type": decision_type,
                 "args": {"month": month, "field": None}}
                for tool, label in CHIPS.items() if dataset == "credit" or tool not in CREDIT_ONLY]

    def ask(self, case_id, question=None, chip=None, plant_error=False):
        conn = self.service.connect()
        conn.execute("PRAGMA query_only = ON")  # nothing below can write (T51)
        try:
            return self._ask(conn, case_id, question, chip, plant_error)
        finally:
            conn.close()

    def _ask(self, conn, case_id, question, chip, plant_error):
        person = self.service.person(conn, case_id)
        credit = person["dataset"] == "credit"
        kinds = ("credit", "risk", "recs") if credit else ("fraud",)
        records = self.service.records(conn, case_id)
        months = [r["month"] for r in records]
        named = entities.months(question or "")
        wanted_kinds = entities.decision_types(question or "") & set(kinds)
        month = next((m for m in months if int(m[5:]) in named), None)
        named_fields = entities.fields(question or "")

        def fallback(note, call=None):
            kind = next(iter(wanted_kinds)) if len(wanted_kinds) == 1 else kinds[0]
            return {"tier": 3, "heading": None, "sentences": [sentence("fallback.chips")],
                    "chips": self.chips(person["dataset"], kind, month),
                    "drawer": {"question": question, "tool_call": call, "facts": [], "template_ids": ["fallback.chips"],
                               "fill_check": {"ok": None, "detail": "No answer to check."}, "note": note, "tier": 3}}

        tier, extra = 3, []
        if chip:
            args = chip.get("args") or {}
            call, note = {"tool": chip["tool"], "decision_type": chip["decision_type"], "month": args.get("month"),
                          "field": args.get("field")}, "Chosen with a button."
        elif entities.asks_to_act(question):
            call = {"tool": "how_to_contest", "decision_type": None, "month": None}
            extra, note = [tools.fact(case_id, "contest", "readonly")], "A request to act: the assistant is read-only."
        else:
            started = time.monotonic()
            try:
                call = self.route(question, months)
                tier, note = 1, "Language model selected a read-only tool. The answer was filled from verified records and checked locally."
            except (OSError, ValueError, KeyError, RuntimeError, HTTPException) as e:  # down, misconfigured, slow or not JSON
                return fallback(f"Model unavailable ({type(e).__name__}).")
            finally:
                self.last_latency_ms = round((time.monotonic() - started) * 1000)

        if not isinstance(call, dict) or call.get("tool") not in tools.RUN:
            return fallback("No tool fits the question.", call if isinstance(call, dict) else None)
        kind = call.get("decision_type") or (next(iter(wanted_kinds)) if len(wanted_kinds) == 1 else kinds[0])
        if kind not in kinds or call.get("month") not in (None, *months) or call.get("field") not in (None, *FIELD_WORDS):
            return fallback("The tool call used values outside the allowed lists.", call)
        if tier == 1:  # did it answer the question asked? (T60)
            if wanted_kinds and kind not in wanted_kinds:
                return fallback("The question names a different decision.", call)
            if named and (not call.get("month") or int(call["month"][5:]) not in named):
                if call["tool"] in RECORD_TOOLS or call.get("month"):
                    return fallback("The question names a different month.", call)
            if named_fields and call.get("field") and call["field"] not in named_fields:
                return fallback("The question names a different field.", call)
        field = call.get("field") or (next(iter(named_fields)) if len(named_fields) == 1 else None)
        if call["tool"] not in RECORD_TOOLS:
            field = None
        if not credit and call["tool"] in CREDIT_ONLY:
            return fallback("That tool needs monthly records.", call)

        context = tools.Context(self.service, conn, person, kind, call.get("month"))
        if context.row is None:
            return fallback("There is no decision of that type yet.", call)
        facts = extra + tools.RUN[call["tool"]](context)
        sentences = [sentence(f"{f['kind']}.{f['value']}", **f["values"]) for f in facts]
        if plant_error:
            plant(sentences)
        ok, detail = check(sentences, facts)
        if call.get("month"):
            heading = (sentence("heading.month_field", month=call["month"], field=field) if field
                       else sentence("heading.month", month=call["month"]))
        else:
            heading = sentence("heading.field", field=field) if field else sentence(f"heading.{kind}")
        if not ok:
            sentences = [sentence("fallback.safe")]
        return {"tier": tier, "heading": heading["text"], "sentences": sentences,
                "chips": self.chips(person["dataset"], kind, call.get("month")),
                "drawer": {"question": question, "tool_call": {**call, "decision_type": kind, "field": field},
                           "facts": facts, "tier": tier,
                           "template_ids": [s["template_id"] for s in sentences],
                           "fill_check": {"ok": ok, "detail": detail}, "note": note}}

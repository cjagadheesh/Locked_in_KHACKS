"""Ask ReTrace (plan §10.6; T27, T49, T50, T51, T55, T58, T60). The local model is replaced by a fake router."""
import sqlite3

import pytest

from assistant import entities
from assistant.answer import Assistant, check, plant, sentence
from assistant.tools import RUN, fact
from core.engine import IntegrityError, check_features
from core.features import CREDIT_FEATURES


def make(api, call=None, error=None):
    def route(question, months):
        if error:
            raise error
        return call

    api.service  # built by the fixture
    return Assistant(api.service, route)


def call(tool, kind="credit", month=None):
    return {"tool": tool, "decision_type": kind, "month": month}


def test_every_tool_answers_and_passes_its_fill_check(api):
    for user, kinds in (("meera", ("credit", "risk", "recs")), ("arjun", ("fraud",))):
        for tool in RUN:
            for kind in kinds:
                if user == "arjun" and tool in ("show_records", "check_errors", "my_alerts", "suggest_actions"):
                    continue
                out = make(api, call(tool, kind)).ask(api.case(user), "tell me")
                assert out["tier"] == 1 and out["drawer"]["fill_check"]["ok"], (user, tool, kind, out["drawer"])


PLANTED = [("show_records", "credit"), ("check_errors", "credit"), ("my_alerts", "credit"), ("bias_check", "credit"),
           ("policy_info", "credit"), ("policy_info", "risk"), ("suggest_actions", "recs"),
           ("explain_decision", "credit"), ("explain_decision", "risk"), ("how_to_contest", "credit")]


@pytest.mark.parametrize("tool,kind", PLANTED)
def test_t49_planted_errors_are_blocked(api, tool, kind):
    out = make(api, call(tool, kind)).ask(api.case("meera"), "tell me", plant_error=True)
    assert out["drawer"]["fill_check"]["ok"] is False
    assert [s["template_id"] for s in out["sentences"]] == ["fallback.safe"]


def test_t58_template_follows_the_value(api):
    facts = [fact("r", "record", "late", month="2005-09", bill=10, paid=20)]
    ok = [sentence("record.late", month="2005-09", bill=10, paid=20)]
    swapped = [sentence("record.on_time", month="2005-09", bill=10, paid=20)]
    assert check(ok, facts)[0] and not check(swapped, facts)[0]
    plant(ok)
    assert not check(ok, facts)[0]


@pytest.mark.parametrize("error", [TimeoutError(), ConnectionRefusedError(), ValueError("not json")])
def test_t50_model_failure_falls_back_to_buttons(api, error):
    out = make(api, error=error).ask(api.case("meera"), "why was I declined?")
    assert out["tier"] == 3 and out["chips"] and "unavailable" in out["drawer"]["note"]


def test_t55_requests_to_act_change_nothing(api):
    before = [api.sql(f"SELECT * FROM {t}") for t in ("credit_record", "decision", "contest")]
    for question in ("Approve my loan", "please delete this record"):
        out = api.post("/assistant/ask", body={"question": question}).json()
        assert out["drawer"]["tool_call"]["tool"] == "how_to_contest"
        assert out["sentences"][0]["template_id"] == "contest.readonly"
    assert not entities.asks_to_act("Why did you not approve my loan?")
    assert before and [len(a) for a in before] == [
        len(api.sql(f"SELECT * FROM {t}")) for t in ("credit_record", "decision", "contest")]


def test_t60_mismatched_calls_are_rejected(api):
    case = api.case("meera")
    wrong_month = make(api, call("show_records", month="2005-04")).ask(case, "what about my September payment?")
    assert wrong_month["tier"] == 3 and wrong_month["chips"][0]["args"]["month"] == "2005-09"
    wrong_type = make(api, call("explain_decision", "risk")).ask(case, "why was my loan declined?")
    assert wrong_type["tier"] == 3
    right = make(api, call("show_records", month="2005-09")).ask(case, "what about my September payment?")
    assert right["tier"] == 1 and right["heading"]["en"] == "About your September 2005 payment:"
    for outside in (call("drop_table"), call("show_records", month="2001-01"), call("explain_decision", "fraud")):
        assert make(api, outside).ask(case, "hello")["tier"] == 3


def test_t51_the_assistant_cannot_write(api, monkeypatch):
    def write(context):
        context.conn.execute("UPDATE contest SET status = 'Accepted'")

    monkeypatch.setitem(RUN, "explain_decision", write)
    with pytest.raises(sqlite3.OperationalError, match="readonly"):
        make(api, call("explain_decision")).ask(api.case("meera"), "why?")


def test_assistant_is_for_the_owner_only(api):
    body = {"question": "why?"}
    assert api.post("/assistant/ask", "reviewer", body).status_code == 403
    assert api.post("/assistant/ask", body={}).status_code == 400


def test_t27_protected_inputs_are_refused():
    with pytest.raises(IntegrityError, match="not deployable"):
        check_features("credit", CREDIT_FEATURES + ["SEX"], CREDIT_FEATURES)
    with pytest.raises(IntegrityError, match="different features"):
        check_features("credit", CREDIT_FEATURES[:-1], CREDIT_FEATURES)


def test_reviewed_translation_keeps_fact_slots_and_is_checked(monkeypatch):
    from assistant.answer import TEMPLATES
    template = TEMPLATES["reason.raises"]
    facts = [fact("d", "reason", "raises", text="fixture")]
    monkeypatch.setitem(template, "ta", "test {other}")
    assert sentence("reason.raises", text="fixture")["text"]["ta"] is None
    monkeypatch.setitem(template, "ta", "test {text}")
    result = sentence("reason.raises", text="fixture")
    assert result["text"]["ta"] == "test fixture"
    assert check([result], facts)[0]
    result["text"]["ta"] = "test wrong"
    assert not check([result], facts)[0]


def test_reason_directions_are_specific_to_the_decision(api):
    for person, kind, expected in (("meera", "credit", "pushes toward"), ("arjun", "fraud", "identity check")):
        answer = make(api, call("explain_decision", kind)).ask(api.case(person), "tell me")
        reasons = [s["text"]["en"] for s in answer["sentences"] if "reason." in s["template_id"]]
        assert reasons and all(expected in reason for reason in reasons)


def test_credit_answer_distinguishes_model_pair_from_final_application_status(api):
    out=make(api,call('explain_decision')).ask(api.case('ravi'),'Why did the credit models disagree?')
    fact=next(f for f in out['drawer']['facts'] if f['kind']=='models')
    compared=next(s for s in out['sentences'] if s['template_id']=='models.compared')
    assert fact['values']['primary'] in compared['text']['en']
    assert fact['values']['second'] in compared['text']['en']
    assert "application's recorded status" in compared['text']['en']
    assert 'An officer must confirm it' not in ' '.join(s['text']['en'] for s in out['sentences'])
    assert out['drawer']['fill_check']['ok'] is True

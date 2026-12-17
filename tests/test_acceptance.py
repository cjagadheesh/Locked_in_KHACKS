"""Plan §17.2 criteria that the other test files cover only in part, or not at all."""
import copy
import json
import re
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from api.signer import Signer
from assistant import router
from assistant.answer import TEMPLATES, Assistant, check, sentence
from assistant.tools import fact
from conftest import records_of
from core import adapters
from core.canonical import canonical
from core.change import alerts, effects, with_change
from core.engine import ROOT, IntegrityError
from core.features import CREDIT_FEATURES, features_credit
from test_api import commit, counts, dispute, september, verdict


# ---------------------------------------------------------------- signatures and chain
def verify(api, header):
    return api.get(f"/verify/{header['verify_code']}").json()


def test_t64_altered_and_foreign_records(api, tmp_path):
    header = api.decision("credit")
    row = api.sql("SELECT * FROM cdr WHERE decision_id = ?", header["decision_id"])[0]
    api.sql("DROP TRIGGER cdr_no_UPDATE")

    def store(body, signature, fingerprint):
        api.sql("UPDATE cdr SET body_canonical = ?, signature = ?, issuer_key_fp = ? WHERE decision_id = ?",
                body, signature, fingerprint, header["decision_id"])
        return verify(api, header)["signature"]

    signature, body, fp = row["signature"], row["body_canonical"], row["issuer_key_fp"]
    flipped = ("A" if signature[0] != "A" else "B") + signature[1:]
    for altered in (store(body, flipped, fp), store(body.replace('"model"', '"Model"'), signature, fp)):
        assert altered["ok"] is False and "invalid" in altered["detail"]

    other = Signer(tmp_path / "other")
    foreign = canonical({**json.loads(body), "issuer_key_fp": other.fingerprint})
    result = store(foreign.decode(), other.sign(foreign), other.fingerprint)
    assert result == {"ok": False, "detail": "Unknown issuer."}
    assert store(body, signature, fp)["ok"] is True


@pytest.mark.parametrize("which", ["MIN", "MAX"])
def test_t65_a_deleted_record_breaks_the_chain(api, which):
    header = api.decision("risk")  # neither the first nor the last record of the case
    api.sql("DROP TRIGGER cdr_no_DELETE")
    api.sql(f"DELETE FROM cdr WHERE seq = (SELECT {which}(seq) FROM cdr WHERE case_id = ?)", api.case("meera"))
    chain = verify(api, header)["chain"]
    assert chain["ok"] is False and ("record 1." if which == "MIN" else "record 3.") in chain["detail"]


def test_t65_reordered_records_break_the_chain(api):
    header = api.decision("recs")
    api.sql("DROP TRIGGER cdr_no_UPDATE")
    first, second = [r[0] for r in api.sql("SELECT seq FROM cdr WHERE case_id = ? ORDER BY seq LIMIT 2",
                                           api.case("meera"))]
    for old, new in ((first, -1), (second, first), (-1, second)):
        api.sql("UPDATE cdr SET seq = ? WHERE seq = ?", new, old)
    assert verify(api, header)["chain"] == {"ok": False, "detail": "Chain broken at record 1."}


# ---------------------------------------------------------------- corrections
def correct(api, field, value):
    record = september(api)
    old = {t: api.decision(t) for t in ("credit", "risk", "recs")}
    body = {"decision_id": old["credit"]["decision_id"], "type": "record_dispute", "target_id": record["record_id"],
            "target_version": record["version"], "claim": {"field": field, "value": value},
            "evidence_refs": ["slip-1"], "from_alert_id": None}
    contest = api.post("/contests", body=body, **{"Idempotency-Key": "c1"}).json()
    done = commit(api, contest["contest_id"], verdict(api, contest["contest_id"]).json()["version"]).json()
    compare = api.get(f"/compare?old={old['credit']['decision_id']}&new={done['new_decision_ids'][0]}").json()
    return old, compare, done, record


def test_t02_unchanged_outcome_names_the_remaining_reason(api):
    old, compare, _, _ = correct(api, "bill", 32000)
    sentence_ = compare["proof"]["sentence"]["en"]
    assert "unchanged at Decline" in sentence_ and "largest remaining reason is Payment history" in sentence_
    assert compare["proof"]["recs"]["old"] == compare["proof"]["recs"]["new"]
    assert september(api)["version"] == 2 and september(api)["bill"] == 32000


def test_t03_a_correction_that_raises_risk_is_kept_and_shown(api):
    _, compare, _, _ = correct(api, "status", 3)
    risk = compare["proof"]["risk"]
    assert risk["new"]["el"] > risk["old"]["el"]
    assert f"to NT$ {risk['new']['el']:,.0f}" in compare["proof"]["sentence"]["en"]
    assert september(api)["status"] == 3  # no automatic revert


def test_t43_exactly_the_indexed_decisions_are_remade(api):
    record = september(api)
    indexed = {r[0] for r in api.sql(
        "SELECT decision_id FROM fact_use WHERE fact_id = ? AND fact_version = ?",
        record["record_id"], record["version"])}
    old, _, done, _ = correct(api, "status", -1)
    rows = [api.sql("SELECT * FROM decision WHERE decision_id = ?", i)[0] for i in done["new_decision_ids"]]
    assert {r["parent_id"] for r in rows} == indexed == {h["decision_id"] for h in old.values()}
    assert len({r["bundle_id"] for r in rows}) == 1


def test_t06_two_reviewers_at_once(api):
    contest = dispute(api)[0].json()
    cid = contest["contest_id"]

    def race(path, body, version):
        barrier, codes = threading.Barrier(2), []

        def go(who):
            barrier.wait()
            codes.append(api.post(path, who, body, **{"If-Match": str(version)}).status_code)

        threads = [threading.Thread(target=go, args=(w,)) for w in ("reviewer", "reviewer2")]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        return sorted(codes)

    body = {"verdict": "accept", "rationale": "checked the file", "confirmation_ref": "L-1"}
    assert race(f"/contests/{cid}/verdict", body, 1) == [200, 409]
    before = counts(api)
    assert race(f"/contests/{cid}/commit", None, 2) == [200, 409]
    assert [b - a for a, b in zip(before, counts(api))][:3] == [1, 3, 3]  # one new record, one set of decisions


def test_t13_a_forced_additivity_mismatch_stores_nothing(api, monkeypatch):
    model = api.service.engine.ebm["credit"]
    real = model.eval_terms
    monkeypatch.setattr(model, "eval_terms", lambda X: real(X) + 0.01)
    before = counts(api)
    reply = api.post(f"/cases/{api.case('meera')}/decide", "officer", {"types": ["credit"]})
    assert reply.status_code == 500 and "does not add up" in reply.json()["detail"]
    assert counts(api) == before


def test_t16_lineage_says_there_is_no_prior_bill(api):
    conn = api.service.connect()
    records, limit, account = records_of("meera")
    for r in records:
        r["bill"] = 0.0
    inputs = {"records": records, "limit": limit, "account_id": account}
    with __import__("api").db.transaction(conn):
        made = api.service.record_decision(conn, api.case("meera"), api.service.run(inputs)["credit"], inputs, "b_t16")
    conn.close()
    missing = api.get(f"/statements/{made}/lineage/pay_to_bill_5m").json()
    assert missing["note"]["en"].startswith("No prior bill")
    assert api.get(f"/statements/{made}/lineage/delay_latest").json()["note"] is None


def test_t18_preview_and_alert_reads_write_nothing(api):
    cid = dispute(api)[0].json()["contest_id"]
    before = counts(api)
    assert api.post(f"/contests/{cid}/preview").status_code == 200
    api.get(f"/alerts/{api.inbox()['alerts'][0]['alert_id']}")
    conn = api.service.connect()
    api.service.refresh_alerts(conn, api.case("meera"))
    conn.close()
    assert counts(api) == before


def test_t20_record_changed_before_commit(api):
    cid = dispute(api)[0].json()["contest_id"]
    version = verdict(api, cid).json()["version"]
    record = september(api)
    api.sql("UPDATE credit_record SET is_current = 0 WHERE record_id = ?", record["record_id"])
    api.sql("INSERT INTO credit_record SELECT record_id, 2, case_id, month, status, bill, paid, 1, created_at "
            "FROM credit_record WHERE record_id = ?", record["record_id"])
    before = counts(api)
    reply = commit(api, cid, version)
    assert reply.status_code == 409 and "record changed" in reply.json()["detail"] and counts(api) == before


# ---------------------------------------------------------------- adapters and statements
def test_t26_every_adapter_conforms_and_a_mismatch_is_refused(api):
    registry = api.service.engine.adapters
    assert set(registry) == {"credit", "risk", "fraud", "recs"}
    for row in api.sql("SELECT d.decision_type, f.fact_kind FROM fact_use f JOIN decision d USING (decision_id)"):
        assert row["fact_kind"] in registry[row["decision_type"]]["fact_kinds"]
    good = registry["credit"]
    for change in ({"feature_schema_version": "2"}, {"features": CREDIT_FEATURES[:-1]},
                   {"features": CREDIT_FEATURES + ["AGE"]}, {"fact_kinds": ["bureau"]},
                   {"statement_map": {"Payment history": ["delay_latest"]}}):
        with pytest.raises(IntegrityError):
            adapters.register({**good, **change}, CREDIT_FEATURES)
    with pytest.raises(IntegrityError, match="lacks"):
        adapters.register({k: v for k, v in good.items() if k != "policy_version"}, CREDIT_FEATURES)


def test_t47_bias_check_shows_n_and_never_says_fair(api, monkeypatch):
    header = api.decision("credit")
    path = f"/statements/{header['decision_id']}/checks"
    rows = api.get(path).json()["bias"][0]["rows"]
    assert all(r["n"] >= 30 and r["sufficient"] and r["ci95"][0] <= r["rate"] <= r["ci95"][1] for r in rows)

    validation = copy.deepcopy(api.service.engine.manifest["credit"]["validation"])
    validation["false_decline_by_sex"]["female"]["n"] = 12
    monkeypatch.setitem(api.service.engine.manifest["credit"], "validation", validation)
    female = next(r for r in api.get(path).json()["bias"][0]["rows"] if r["group"] == "female")
    assert female == {"group": "female", "n": 12, "rate": None, "ci95": None, "sufficient": False}
    answer = Assistant(api.service).ask(api.case("meera"),
                                        chip={"tool": "bias_check", "decision_type": "credit", "args": {}})
    assert "insufficient data" in answer["sentences"][0]["text"]["en"]

    shown = json.dumps([api.get(path).json(), answer, TEMPLATES]).lower()
    assert not re.search(r"\b(un)?fair(ness|ly)?\b", shown)


# ---------------------------------------------------------------- assistant
SLOTS = {"month": lambda n: f"2005-{4 + n % 6:02d}", "bill": lambda n: 1000 * n, "paid": lambda n: 900 * n,
         "el": lambda n: 700 * n, "n": lambda n: 30 + n}
for name in ("review", "decline", "verify", "hold", "lgd", "ccf", "rate"):
    SLOTS[name] = lambda n: n / 20


def values_for(template, n):
    return {k: SLOTS.get(k, lambda n, k=k: f"{k} {n}")(n) for k in re.findall(r"\{(\w+)\}", template)}


def test_t58_every_value_uses_its_own_template(api):
    for template_id, text in TEMPLATES.items():
        if template_id.startswith(("heading.", "fallback.")):
            continue
        kind, value = template_id.rsplit(".", 1)
        for n in range(10):
            values = values_for(text["en"], n)
            made = sentence(template_id, **values)
            assert check([made], [fact("f", kind, value, **values)]) == (True, "1 sentences match their facts.")
            for other in TEMPLATES:
                if other != template_id and other.rsplit(".", 1)[0] == kind:
                    assert not check([made], [fact("f", kind, other.rsplit(".", 1)[1], **values)])[0]

    chatty = lambda q, months: {"tool": "explain_decision", "decision_type": "credit", "month": None,
                                "field": None, "answer": "You are approved!"}
    out = Assistant(api.service, chatty).ask(api.case("meera"), "why?")
    assert "You are approved!" not in json.dumps(out["sentences"])


def call(tool, kind=None, month=None, field=None):
    return {"tool": tool, "decision_type": kind, "month": month, "field": field}


SEP, JUN = "2005-09", "2005-06"
NAMED = [  # question, matching call, mismatched call, what the heading must name
    ("What did I pay in September?", call("show_records", month=SEP, field="paid"),
     call("show_records", month=JUN), "September 2005 payment"),
    ("Was June marked late?", call("show_records", month=JUN), call("show_records", month=SEP), "June 2005"),
    ("What was my bill in August?", call("show_records", month="2005-08"),
     call("show_records", month="2005-08", field="paid"), "August 2005 bill"),
    ("Show my September record", call("show_records", month=SEP), call("show_records"), "September 2005"),
    ("Is my July record wrong?", call("check_errors", month="2005-07"), call("check_errors", month="2005-05"),
     "July 2005"),
    ("Show my payments", call("show_records"), call("show_records", field="bill"), "payment"),
    ("Which months were late?", call("show_records"), call("show_records", field="bill"), "payment status"),
    ("Show my bills", call("show_records"), call("show_records", field="status"), "bill"),
    ("Why was my loan declined?", call("explain_decision"), call("explain_decision", "risk"), "credit decision"),
    ("Why is my risk tier high?", call("explain_decision"), call("explain_decision", "credit"), "risk estimate"),
    ("What rules decide my credit result?", call("policy_info"), call("policy_info", "risk"), "credit decision"),
    ("How do you work out expected loss?", call("policy_info", "risk"), call("policy_info", "recs"),
     "risk estimate"),
    ("What can I do to improve?", call("suggest_actions", "recs"), call("suggest_actions", "credit"), "suggestions"),
    ("How do I dispute my loan result?", call("how_to_contest"), call("how_to_contest", "risk"), "credit decision"),
    ("Is there an alert for August?", call("my_alerts", month="2005-08"), call("my_alerts", month=SEP),
     "August 2005"),
]


@pytest.mark.parametrize("question,matching,mismatched,named", NAMED, ids=[n[0] for n in NAMED])
def test_t60_the_answer_is_about_what_was_asked(api, question, matching, mismatched, named):
    case = api.case("meera")
    rejected = Assistant(api.service, lambda q, m: mismatched).ask(case, question)
    assert rejected["tier"] == 3 and rejected["heading"] is None
    answered = Assistant(api.service, lambda q, m: matching).ask(case, question)
    assert answered["tier"] == 1 and named in answered["heading"]["en"], answered


def test_t50_a_slow_model_is_cut_off(api, monkeypatch):
    import socket
    import time

    assert router.TIMEOUT == 8
    silent = socket.socket()
    silent.bind(("127.0.0.1", 0))
    silent.listen()  # accepts the connection and never replies
    monkeypatch.setattr(router, "TIMEOUT", 0.5)
    monkeypatch.setattr(router, "URL", f"http://127.0.0.1:{silent.getsockname()[1]}")
    started = time.monotonic()
    out = Assistant(api.service).ask(api.case("meera"), "why?")
    silent.close()
    assert time.monotonic() - started < 3 and out["tier"] == out["drawer"]["tier"] == 3 and out["chips"]


# ---------------------------------------------------------------- on validation cases
@pytest.fixture(scope="session")
def validation_cases(engine):
    """The first 1,000 cases of the validation fold. The sealed test fold is dropped on load."""
    path = Path(ROOT) / "data" / "UCI_Credit_Card.csv"
    if not path.exists():
        pytest.skip("needs data/UCI_Credit_Card.csv")
    import pandas as pd

    from training.common import credit_frame, split_credit

    df = pd.read_csv(path)
    splits, entries = split_credit(df)
    assert entries == engine.manifest["credit"]["splits"]
    df = df.drop(index=splits["test_sealed"])
    return credit_frame(df, splits["validation"][:1000])[2]


def test_t57_scenarios_on_1000_validation_cases(engine, validation_cases):
    assert len(validation_cases) == 1000
    points = lambda rows, limit: engine._points_and_band(rows, limit)[0]
    estimates = 0
    for raw in validation_cases:
        records, limit = raw["records"], raw["limit"]
        stored = json.dumps(records, sort_keys=True)
        actions = engine.credit(records, limit, raw["account_id"])["recs"]["recs"]["actions"]
        assert json.dumps(records, sort_keys=True) == stored
        estimated = [a for a in actions if a["scenario"]]
        if estimated:
            latest = records[-1]
            baseline = records[3:] + [{**latest, "record_id": f"base-{n}"} for n in range(3)]
            for a in estimated:
                rows = records[3:] + [{**m, "record_id": f"hyp-{m['month']}"} for m in a["scenario"]]
                values = [features_credit(rows, limit, "a")[f][0] for f in CREDIT_FEATURES]
                assert values == [engine._credit_row(rows, limit, "b")[0][f][0] for f in CREDIT_FEATURES]
                assert a["estimated_points_change"] == points(rows, limit) - points(baseline, limit)
                estimates += 1
        flat = [{**records[-1], "record_id": f"f{n}"} for n in range(6)]  # an unchanged person
        now = features_credit(flat, limit, "a")
        carried_on = features_credit(flat[3:] + flat[:3], limit, "a")
        assert [now[f][0] for f in CREDIT_FEATURES] == [carried_on[f][0] for f in CREDIT_FEATURES]
    assert estimates > 100


def test_t66_alerts_equal_the_preview_on_200_validation_cases(engine, validation_cases):
    material = 0
    for raw in validation_cases[:200]:
        records, limit, account = raw["records"], raw["limit"], raw["account_id"]
        for a in alerts(engine, records, limit, account):
            if a["alert_class"] != "material":
                continue
            what_if = engine.credit(with_change(records, a["record_id"], a["hypothesis"]), limit, account)
            assert a["effects"] == effects(engine.credit(records, limit, account), what_if)
            material += 1
    assert material > 0


# ---------------------------------------------------------------- packet and blindness
def test_t68_packet_facts_and_day_counter(api):
    cid = dispute(api)[0].json()["contest_id"]
    submitted = (datetime.now(timezone.utc) - timedelta(days=5)).isoformat(timespec="seconds")
    api.sql("UPDATE contest SET created_at = ? WHERE contest_id = ?", submitted, cid)
    assert api.get(f"/contests/{cid}").json()["day"] == 5
    api.post(f"/contests/{cid}/evidence", body={"reference": "slip-2"})
    packet = api.get(f"/contests/{cid}/packet").json()
    assert packet["contest"]["day"] == 5 and packet["submitted_at"] == submitted
    assert ">Days since submission (today)</td><td>5<" in api.get(f"/contests/{cid}/packet?format=print").text
    contest = api.sql("SELECT * FROM contest WHERE contest_id = ?", cid)[0]
    assert packet["contest"]["claim"] == json.loads(contest["claim_json"])
    assert packet["contest"]["evidence_refs"] == json.loads(contest["evidence_json"])
    assert packet["original_value"] == september(api)["status"]
    for record in packet["cdrs"]:
        row = api.sql("SELECT * FROM cdr WHERE decision_id = ?", record["body"]["decision_id"])[0]
        assert (record["body_canonical"], record["signature"]) == (row["body_canonical"], row["signature"])
    assert [e["signature"] for e in packet["events"]] == [
        r[0] for r in api.sql("SELECT signature FROM audit_event WHERE contest_id = ? ORDER BY id", cid)]


def test_t69_reviewer_payloads_are_byte_identical(api, engine, tmp_path):
    from api.main import create_app
    from conftest import Api

    app = create_app(str(tmp_path / "other.db"), str(tmp_path / "other_keys"), engine, api_key=None)
    seen = []
    for one, from_alert in ((api, True), (Api(app, app.state.build()), False)):
        cid = dispute(one, alert=from_alert)[0].json()["contest_id"]
        payloads = [one.get("/contests", "reviewer").text,
                    one.get(f"/contests/{cid}/verification", "reviewer").text,
                    verdict(one, cid).text,
                    commit(one, cid, 3).text]
        seen.append(re.sub(r"\b(ct|d)_[0-9a-f]{12}\b", r"\1_X", "\n".join(payloads)))
    assert seen[0] == seen[1]


def test_t36_handler_matches_the_core_on_the_parity_cases(engine):
    import runpy

    if not (Path(ROOT) / "artifacts" / "credit_parity.json").exists():
        pytest.skip("needs artifacts/*_parity.json")
    handler = runpy.run_path(str(Path(ROOT) / "lambda" / "handler.py"))["handler"]
    rows = json.loads((Path(ROOT) / "artifacts" / "credit_parity.json").read_text())
    assert len(rows) == 30
    for row in rows:
        i = row["input"]
        assert handler({"inputs": i}, None)["results"] == engine.credit(i["records"], i["limit"], i["account_id"])

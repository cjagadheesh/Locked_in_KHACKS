"""Signed receipt, printable packet and scorer fallback (F13, F35, F10; T10, T11, T68)."""
import copy

from api.scorer import Scorer
from core.canonical import canonical
from core.engine import CORE_VERSION
from test_api import commit, dispute, verdict


def redecide(api):
    contest = dispute(api)[0].json()
    old = api.decision("credit")["decision_id"]
    done = commit(api, contest["contest_id"], verdict(api, contest["contest_id"]).json()["version"]).json()
    return contest["contest_id"], old, done["new_decision_ids"]


def test_correction_proof_is_signed_and_reconciles_the_alert(api):
    _, old, new = redecide(api)
    receipt = api.get(f"/compare?old={old}&new={new[0]}").json()["receipt"]
    assert api.service.signer.verify(receipt["body_canonical"].encode(), receipt["signature"])
    assert canonical(receipt["body"]).decode() == receipt["body_canonical"]
    body = receipt["body"]
    assert (body["old_value"], body["new_value"], body["confirmation_ref"]) == (2, -1, "LENDER-1")
    assert body["alert_prediction"]["match"] is True  # T66
    assert api.get(f"/compare?old={old}&new={new[0]}", "reviewer").json()["receipt"] is None


def test_printable_packet_escapes_input(api):
    cid, _, _ = redecide(api)
    packet = api.get(f"/contests/{cid}/packet").json()
    assert packet["original_value"] == 2 and packet["alert"] and packet["receipt"]
    page = api.get(f"/contests/{cid}/packet?format=print")
    assert page.headers["content-type"].startswith("text/html")
    assert "Correction Impact Proof" in page.text and packet["packet_signature"] in page.text
    api.post("/contests", "arjun", {
        "decision_id": api.decision("fraud", "arjun")["decision_id"], "type": "identity_claim",
        "target_id": api.decision("fraud", "arjun")["decision_id"], "target_version": 1, "claim": None,
        "evidence_refs": ["<script>x</script>"], "from_alert_id": None}, **{"Idempotency-Key": "x1"})
    other = api.sql("SELECT contest_id FROM contest WHERE type = 'identity_claim'")[0][0]
    page = api.get(f"/contests/{other}/packet?format=print", "arjun").text
    assert "<script>" not in page and "&lt;script&gt;" in page
    assert api.get(f"/contests/{cid}/packet?format=print", "reviewer").status_code == 403


def reply_from(engine, inputs, **changes):
    results = Scorer(engine).local(copy.deepcopy(inputs))
    return {"core_version": CORE_VERSION, "model_sha": engine.model_sha, "policy_sha": engine.policy_sha,
            "request_id": "req-1", "results": results, **changes}


def test_scorer_uses_lambda_only_when_it_matches(api):
    engine = api.service.engine
    conn = api.service.connect()
    inputs = api.service.inputs_for(conn, api.service.person(conn, api.case("meera")))
    conn.close()

    ok = Scorer(engine, lambda p: reply_from(engine, p["inputs"]))
    assert ok.score(inputs)["credit"]["scorer"] == {"source": "aws_lambda", "request_id": "req-1"}

    def down(payload):
        raise TimeoutError

    stale = Scorer(engine, lambda p: reply_from(engine, p["inputs"], model_sha={"credit": "other"}))
    for scorer in (Scorer(engine, down), stale):  # T10, T11
        result = scorer.score(inputs)
        assert result["credit"]["scorer"]["source"] == "local" and scorer.last == "local"
        assert result["credit"]["total_logit"] == ok.score(inputs)["credit"]["total_logit"]


def test_lambda_handler_matches_the_local_core(engine):
    import runpy
    from pathlib import Path

    from conftest import records_of

    handler = runpy.run_path(str(Path(__file__).resolve().parents[1] / "lambda" / "handler.py"))["handler"]
    records, limit, account = records_of("meera")
    reply = handler({"inputs": {"records": records, "limit": limit, "account_id": account}}, None)
    assert reply["results"] == engine.credit(records, limit, account) and reply["model_sha"] == engine.model_sha

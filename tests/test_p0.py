"""Signed receipt and printable packet (F13, F35, T68)."""
from core.canonical import canonical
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

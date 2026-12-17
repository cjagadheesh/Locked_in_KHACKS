"""The ReTrace client and routes against a stand-in ReTrace: identity, secrecy, failures and synchronization.
The real service is exercised in test_retrace_live.py."""
import json
import os
import tempfile
from pathlib import Path

os.environ.setdefault("DATABASE_URL", "sqlite:///" + tempfile.mktemp(suffix=".db"))
import httpx
import pytest
from fastapi.testclient import TestClient

from backend import retrace_client
from backend.main import Account, Audit, CreditRecord, Employee, Evidence, SessionLocal, app
from backend.retrace import RetraceLink

KEY = "unit-test-service-key-000001"


class FakeRetrace:
    """Keeps one case per import key and the records it was sent. `fail` maps "METHOD /path-prefix" to an action."""

    def __init__(self):
        self.calls, self.cases, self.keys, self.fail = [], {}, {}, {}
        self.disputed, self.status, self.type = ("2026-11", "status"), "UnderReview", "record_dispute"

    def __call__(self, request):
        body = json.loads(request.content) if request.content else None
        path = request.url.path
        self.calls.append({"method": request.method, "path": path, "headers": dict(request.headers), "body": body})
        for rule, action in self.fail.items():
            method, prefix = rule.split()
            if request.method == method and path.startswith(prefix):
                return action(request)
        if path == "/cases" and request.method == "POST":
            return self.store(request, body)
        if path.endswith("/records"):
            return httpx.Response(200, json={"records": self.cases[path.split("/")[2]]})
        if path.startswith("/contests/") and path.endswith("/commit"):
            return httpx.Response(200, json={"contest_id": path.split("/")[2], "status": "Redecided", "version": 4,
                                             "new_decision_ids": ["d_1"]})
        if path.startswith("/contests/") and path.endswith("/verification"):
            return httpx.Response(200, json={"contest_id": path.split("/")[2], "type": self.type,
                "status": self.status, "version": 1, "day": 0, "field": self.disputed[1],
                "recorded_value": 0, "claimed_value": 1, "facts": {"month": self.disputed[0]}})
        if path.startswith("/contests/") and path.endswith("/verdict"):
            return httpx.Response(200, json={"contest_id": path.split("/")[2], "type": self.type,
                "status": "Accepted" if body["verdict"] == "accept" else "UnderReview", "version": 2, "day": 0})
        if path.startswith("/contests/") and request.method == "GET":
            return httpx.Response(200, json={"case_id": path.split("/")[2].replace("ct_", "c_"), "status": self.status,
                                             "type": self.type, "from_alert_id": "al_secret", "decision_id": "d_secret"})
        return httpx.Response(200, json={"path": path})

    def store(self, request, body):
        key = request.headers["idempotency-key"]
        if key not in self.keys:
            case = self.keys[key] = f"c_{len(self.keys) + 1}"
            self.cases[case] = [{**r, "record_id": f"x-{r['month']}"} for r in body["credit"]["records"]]
        return httpx.Response(200, json={"case_id": self.keys[key], "dataset": "credit", "created": True})


def timeout(request):
    raise httpx.ReadTimeout("slow", request=request)


def refuse(status, detail="no"):
    return lambda request: httpx.Response(status, json={"detail": detail})


@pytest.fixture
def fake(monkeypatch):
    service = FakeRetrace()
    api = retrace_client.Retrace("http://127.0.0.1:1", KEY, httpx.MockTransport(service))
    monkeypatch.setattr(retrace_client, "client", lambda: api)
    yield service
    with SessionLocal() as db:
        db.query(RetraceLink).delete()
        db.commit()


def employee(user):
    c = TestClient(app)
    assert c.post("/api/auth/login", json={"username": user, "password": "MintzsDemo123!"}).status_code == 200
    return c


def add_statement(cid, shows, month="2026-11", field="repayment_status"):
    """The bank's simulated independent statement. Returns its reference."""
    with SessionLocal() as db:
        account = db.query(Account).filter_by(customer_id=cid).one().id
        e = Evidence(customer_id=cid, correct_value=str(shows), description=(
            f"Simulated independent statement for account {account}, {month}, {field}. Original bank value: 0. "))
        db.add(e)
        db.commit()
        return f"EV-{e.id}"


def accept_fake_dispute(dispute_id, cid):
    reference = add_statement(cid, 1)
    response = employee("reviewer").post(f"/api/retrace/disputes/{dispute_id}/verdict", json={
        "version": 1, "verdict": "accept", "rationale": "Evidence verified", "confirmation_ref": reference})
    assert response.status_code == 200


def customer(cid):
    c = TestClient(app)
    assert c.post("/api/customer-portal/login", json={"username": "customer", "customer_id": cid,
                                                      "password": "MintzsCustomer123!"}).status_code == 200
    return c


def bring_in(cid, admin=None):
    return (admin or employee("admin")).post(f"/api/retrace/customers/{cid}/import", json={"consent": True})


def versions(cid):
    with SessionLocal() as db:
        return [(r.month, r.version) for r in db.query(CreditRecord).filter_by(customer_id=cid)]


# ---------------------------------------------------------------- import
def test_import_sends_records_and_no_personal_data(fake):
    admin = employee("admin")
    profile = admin.get("/api/customers/MZ0011").json()
    r = bring_in("MZ0011", admin)
    assert r.status_code == 200 and r.json() == {"customer_id": "MZ0011", "case_id": "c_1", "created": True}
    assert bring_in("MZ0011", admin).json() == {"customer_id": "MZ0011", "case_id": "c_1", "created": False}
    (sent,) = [c for c in fake.calls if c["path"] == "/cases"]
    assert set(sent["body"]) == {"attributes", "credit"} and set(sent["body"]["attributes"]) == {"sex", "age"}
    assert [r["month"] for r in sent["body"]["credit"]["records"]] == [f"2026-{m:02}" for m in range(6, 12)]
    wire = json.dumps(sent)
    for private in ("name", "pan", "email", "mobile", "id"):
        assert str(profile[private]) not in wire, private
    assert profile["accounts"][0]["id"] not in wire
    assert sent["headers"]["x-service-key"] == KEY and sent["headers"]["x-role"] == "admin"


def test_import_needs_admin_consent_and_six_months(fake):
    for user in ("officer", "reviewer", "auditor"):
        assert bring_in("MZ0011", employee(user)).status_code == 403
    admin = employee("admin")
    assert admin.post("/api/retrace/customers/MZ0011/import", json={"consent": False}).status_code == 422
    assert bring_in("MZ9999", admin).status_code == 404
    new = admin.post("/api/customers", json={
        "name": "No History", "dob": "1990-04-05", "gender": "Female", "email": "nh@example.test",
        "mobile": "5550108888", "education": "Graduate", "marital_status": "Single", "employment": "Salaried",
        "monthly_income": 1, "address": "1 Fictional Road"}).json()["id"]
    assert bring_in(new, admin).status_code == 422
    assert fake.calls == []


def correct(cid, admin):
    row = admin.get(f"/api/customers/{cid}/credit-history").json()[0]
    return admin.post(f"/api/records/{row['id']}/corrections", json={
        "bill": row["bill"], "payment": row["payment"], "repayment_status": row["repayment_status"],
        "reason": "Verified correction"}).status_code


def test_a_lost_answer_is_retried_with_the_same_request(fake):
    admin = employee("admin")
    stored = []

    def store_then_lose(request):
        stored.append(fake.store(request, json.loads(request.content)))
        raise httpx.ReadTimeout("lost", request=request)

    fake.fail["POST /cases"] = store_then_lose
    assert bring_in("MZ0012", admin).status_code == 502
    assert correct("MZ0012", admin) == 409          # the records must stay as they were sent
    fake.fail = {"POST /cases": lambda r: (_ for _ in ()).throw(httpx.ConnectError("down", request=r))}
    assert bring_in("MZ0012", admin).status_code == 503
    assert correct("MZ0012", admin) == 409          # still unknown whether the first one was stored
    fake.fail = {}
    assert bring_in("MZ0012", admin).json()["case_id"] == "c_1" and len(fake.cases) == 1
    assert [s.status_code for s in stored] == [200]


@pytest.mark.parametrize("action,status", [(refuse(422), 422), (refuse(401), 502)])
def test_a_refused_import_leaves_no_link(fake, action, status):
    admin = employee("admin")
    fake.fail["POST /cases"] = action
    assert bring_in("MZ0013", admin).status_code == status
    assert admin.get("/api/retrace/cases").json() == []
    assert correct("MZ0013", admin) == 200
    fake.fail = {}
    assert bring_in("MZ0013", admin).status_code == 200


# ---------------------------------------------------------------- who is acting
def test_identity_comes_from_the_session_only(fake):
    bring_in("MZ0014"), bring_in("MZ0015")
    spoof = {"X-Role": "admin", "X-Actor": "root", "X-Case-Id": "c_2", "X-Service-Key": "x", "X-Demo-User": "officer"}
    fake.calls.clear()
    assert customer("MZ0014").get("/api/customer-portal/retrace/inbox", headers=spoof).status_code == 200
    employee("officer").get("/api/retrace/customers/MZ0015/inbox", headers=spoof)
    employee("reviewer").get("/api/retrace/disputes", headers=spoof)
    seen = [[c["headers"].get(h) for h in ("x-role", "x-actor", "x-case-id", "x-service-key", "x-demo-user", "cookie")]
            for c in fake.calls]
    assert seen == [["person", "cust-c_1", "c_1", KEY, None, None], ["officer", "emp-2", None, KEY, None, None],
                    ["reviewer", "emp-3", None, KEY, None, None]]
    assert fake.calls[0]["path"] == "/cases/c_1/inbox"


def test_every_route_needs_the_right_session(fake):
    bring_in("MZ0016")
    accept_fake_dispute("ct_1", "MZ0016")
    allowed = {  # (method, path): staff roles
        ("post", "/customers/MZ0016/import"): {"admin"}, ("post", "/sync"): {"admin"},
        ("get", "/cases"): {"admin", "officer", "auditor"},
        ("get", "/customers/MZ0016/inbox"): {"admin", "officer", "auditor"},
        ("post", "/customers/MZ0016/decide"): {"officer"},
        ("get", "/decisions/d_1"): {"admin", "officer", "auditor"},
        ("get", "/decisions/d_1/lineage/t"): {"admin", "officer", "auditor"},
        ("post", "/decisions/d_1/action"): {"officer"},
        ("get", "/officer/queue"): {"admin", "officer", "auditor"},
        ("get", "/disputes"): {"reviewer"}, ("get", "/disputes/ct_1/verification"): {"reviewer"},
        ("post", "/disputes/ct_1/verdict"): {"reviewer"}, ("get", "/disputes/ct_1/impact"): {"reviewer"},
        ("post", "/disputes/ct_1/commit"): {"reviewer"},
        ("get", "/disputes/ct_1"): {"admin", "officer", "auditor"},
        ("get", "/disputes/ct_1/packet"): {"admin", "officer", "auditor"},
        ("get", "/compare?old=d_1&new=d_2"): {"admin", "officer", "auditor", "reviewer"},
        ("get", "/verify/ABC"): {"admin", "officer", "auditor"}, ("get", "/alerts/al_1"): {"admin", "officer", "auditor"},
        ("get", "/issuer-key"): {"admin", "officer", "auditor"},
        ("get", "/disputes/ct_1/bank-evidence"): {"reviewer"}}
    paths = app.openapi()["paths"]
    assert len(allowed) == sum(len(v) for p, v in paths.items() if p.startswith("/api/retrace/"))
    body = {"types": ["credit"], "action": "confirm", "reason": "because", "consent": True, "version": 1,
            "verdict": "reject", "rationale": "because"}
    people = {user: employee(user) for user in ("admin", "officer", "reviewer", "auditor")}
    people |= {"customer": customer("MZ0016"), "nobody": TestClient(app)}
    fake.fail["GET /officer/queue"] = lambda r: httpx.Response(200, json=[])
    for (method, path), roles in allowed.items():
        for who, c in people.items():
            kw = {"json": body} if method == "post" else {}
            status = c.request(method, "/api/retrace" + path, **kw).status_code
            assert status == (200 if who in roles else 401 if who in ("customer", "nobody") else 403), (path, who)
    for path, item in paths.items():
        if path.startswith("/api/customer-portal/retrace/"):
            for method in item:
                for who in ("admin", "nobody"):
                    assert people[who].request(method, path, json={}).status_code == 401, path


def test_customer_without_a_case_gets_404(fake):
    assert customer("MZ0017").get("/api/customer-portal/retrace/inbox").status_code == 404
    assert fake.calls == []


def test_ids_cannot_change_the_path(fake):
    officer = employee("officer")
    for bad in ("..%2Fcases", "d_1%2F..%2F..", "d_1%3Fx=1", "d%201"):
        assert officer.get(f"/api/retrace/decisions/{bad}").status_code == 404
    assert fake.calls == []


# ---------------------------------------------------------------- the key
def test_the_key_stays_in_the_backend(fake):
    bring_in("MZ0018")
    c = customer("MZ0018")
    for action, status in ((None, 200), (timeout, 502), (refuse(500), 502), (refuse(401), 502), (refuse(404), 404)):
        fake.fail = {"GET /cases": action} if action else {}
        r = c.get("/api/customer-portal/retrace/inbox")
        assert KEY not in r.text + str(r.headers) and "127.0.0.1:1" not in r.text
        assert r.status_code == status
    with SessionLocal() as db:
        assert not any(KEY in (a.details or "") for a in db.query(Audit))
    root = Path(__file__).resolve().parents[2]
    sources = [p for d in ("bank-portal/frontend", "customer-portal") for p in (root / d).rglob("*")
               if p.is_file() and not {"node_modules", "dist"} & set(p.parts)]
    assert sources and not any("RETRACE_API_KEY" in p.read_text(errors="ignore") for p in sources)


def test_the_key_is_not_sent_over_plain_http_to_another_machine():
    for url in ("http://example.test:8001", "http://10.0.0.5:8001", "http://127.0.0.1.example.test"):
        with pytest.raises(retrace_client.RetraceError):
            retrace_client.Retrace(url, KEY)
    retrace_client.Retrace("https://example.test", KEY)


def test_not_configured():
    admin = employee("admin")
    assert bring_in("MZ0019", admin).status_code == 503
    assert admin.get("/api/integration/health").json() == {
        "status": "ReTrace not connected", "configured": False, "message": "ReTrace is not connected"}


def test_our_service_key_failing_does_not_look_like_a_signed_out_user(fake):
    bring_in("MZ0018")
    fake.fail["GET /cases"] = refuse(401)
    assert customer("MZ0018").get("/api/customer-portal/retrace/inbox").status_code == 502


# ---------------------------------------------------------------- record ownership and synchronization
def change(fake, case, status, version=2):
    fake.cases[case][-1] = {**fake.cases[case][-1], "status": status, "version": version}


def test_linked_records_change_only_through_retrace(fake):
    admin = employee("admin")
    bring_in("MZ0021", admin)
    before = versions("MZ0021")
    assert correct("MZ0021", admin) == 409
    c = customer("MZ0021")
    rid = c.get("/api/customer-portal/history").json()[0]["id"]
    sent = {"record_id": rid, "explanation": "This repayment amount is wrong"}
    assert c.post("/api/customer-portal/disputes", json=sent).status_code == 409
    assert versions("MZ0021") == before
    other = customer("MZ0022")                      # not linked: the manual route still works
    rid = other.get("/api/customer-portal/history").json()[0]["id"]
    assert other.post("/api/customer-portal/disputes", json={**sent, "record_id": rid}).status_code == 200


def test_application_challenges_stay_manual(fake):
    bring_in("MZ0001")
    officer, c = employee("officer"), customer("MZ0001")
    a = c.post("/api/customer-portal/applications", json={"amount": 10, "purpose": "Education", "tenure": 12,
                                                          "consent": True}).json()["id"]
    officer.patch(f"/api/credit-applications/{a}", json={"status": "Rejected", "reason": "Documents missing"})
    fake.calls.clear()
    made = c.post("/api/customer-portal/challenges", json={"application_id": a, "explanation": "Please look again"})
    assert made.status_code == 200 and fake.calls == []


def test_commit_copies_the_correction_once(fake):
    bring_in("MZ0023")
    accept_fake_dispute("ct_1", "MZ0023")
    change(fake, "c_1", 1)
    r = employee("reviewer").post("/api/retrace/disputes/ct_1/commit", json={"version": 3})
    assert r.status_code == 200 and r.json()["bank_records"] == "synchronized"
    latest = customer("MZ0023").get("/api/customer-portal/history").json()[0]
    assert (latest["version"], latest["repayment_status"], latest["source"], latest["reason"], latest["employee_id"]
            ) == (2, 1, "ReTrace dispute", "ReTrace dispute ct_1", 3)
    assert employee("admin").post("/api/retrace/sync").json() == [{"customer_id": "MZ0023", "status": "synchronized"}]
    assert len(versions("MZ0023")) == 7
    commit = next(c for c in fake.calls if c["path"].endswith("/commit"))
    assert commit["headers"]["if-match"] == "3" and commit["headers"]["x-role"] == "reviewer"


def test_failed_copy_is_retried_on_the_next_read(fake):
    bring_in("MZ0024")
    accept_fake_dispute("ct_1", "MZ0024")
    change(fake, "c_1", 1)
    fake.fail["GET /cases/c_1/records"] = timeout
    r = employee("reviewer").post("/api/retrace/disputes/ct_1/commit", json={"version": 3})
    assert r.status_code == 200 and r.json()["bank_records"] == "pending" and len(versions("MZ0024")) == 6
    auditor = employee("auditor")
    assert auditor.get("/api/retrace/cases").json()[0]["records"] == "pending"
    assert auditor.get("/api/retrace/customers/MZ0024/inbox").status_code == 200    # still readable
    fake.fail = {}
    auditor.get("/api/retrace/customers/MZ0024/inbox")
    assert len(versions("MZ0024")) == 7 and auditor.get("/api/retrace/cases").json()[0]["records"] == "synchronized"


def test_lost_commit_answer_is_still_copied(fake):
    bring_in("MZ0025")
    accept_fake_dispute("ct_1", "MZ0025")
    change(fake, "c_1", 1)                          # ReTrace did commit
    fake.fail["POST /contests"] = timeout
    assert employee("reviewer").post("/api/retrace/disputes/ct_1/commit", json={"version": 3}).status_code == 502
    customer("MZ0025").get("/api/customer-portal/retrace/inbox")
    assert len(versions("MZ0025")) == 7


def test_conflicting_records_are_reported_not_overwritten(fake):
    bring_in("MZ0026")
    change(fake, "c_1", 5, version=1)               # same version, other value
    admin = employee("admin")
    assert admin.post("/api/retrace/sync").json()[0]["status"] == "conflict"
    assert len(versions("MZ0026")) == 6 and admin.get("/api/retrace/cases").json()[0]["records"] == "pending"


def test_dispute_of_an_unknown_case_is_not_committed(fake):
    with SessionLocal() as db:
        reviewer = db.query(Employee).filter_by(username="reviewer").one().id
        db.add(Audit(employee_id=reviewer, action="ReTrace dispute verdict", entity="dispute", entity_id="ct_9",
                     details="accept", created_at="2026-01-01T00:00:00Z"))
        db.commit()
    assert employee("reviewer").post("/api/retrace/disputes/ct_9/commit", json={"version": 1}).status_code == 404
    assert not any(c["path"].endswith("/commit") for c in fake.calls)


# ---------------------------------------------------------------- the bank's evidence for a blind reviewer
def test_bank_evidence_shows_only_the_disputed_value(fake):
    admin = employee("admin")
    bring_in("MZ0032", admin)                       # the seed has a statement: November status, recorded 0, true 1
    profile = admin.get("/api/customers/MZ0032").json()
    with SessionLocal() as db:
        other_month = db.query(Evidence).filter_by(customer_id="MZ0032").one().description.replace("2026-11", "2026-10")
        db.add_all([Evidence(customer_id="MZ0032", description=d, correct_value="2") for d in (
            other_month, f"{profile['name']} called and was upset", "Simulated independent statement for account "
            "CA00033, 2026-11, repayment_status. Original bank value: 0. ")])
        db.commit()
    history = admin.get("/api/customers/MZ0032/credit-history").json()
    r = employee("reviewer").get("/api/retrace/disputes/ct_1/bank-evidence")
    shown = r.json()
    (statement,) = shown.pop("statements")
    assert statement["shows"] == 1.0 and statement["kind"] == "Simulated independent statement"
    (version,) = shown.pop("record_versions")
    assert (version["version"], version["status"], version["bill"]) == (1, 0, history[0]["bill"])
    assert shown == {"dispute_id": "ct_1", "month": "2026-11", "field": "status",
                     "previous_month_bill": history[1]["bill"]}
    text = r.text.lower()
    for private in (profile["name"], profile["pan"], profile["email"], profile["mobile"], profile["dob"], "mz0032",
                    "ca00032", "c_1", "al_secret", "d_secret", "upset", "outcome", "points", "credit_limit"):
        assert private.lower() not in text, private

    fake.disputed = ("2026-11", "paid")             # the statement is about the status, not the payment
    assert employee("reviewer").get("/api/retrace/disputes/ct_1/bank-evidence").json()["statements"] == []


def test_bank_evidence_never_passes_on_free_text(fake):
    admin = employee("admin")
    row = admin.get("/api/customers/MZ0034/credit-history").json()[0]
    assert admin.post(f"/api/records/{row['id']}/corrections", json={
        "bill": row["bill"], "payment": 5, "repayment_status": 0, "reason": "Asked by Secret Name"}).status_code == 200
    bring_in("MZ0034", admin)
    r = employee("reviewer").get("/api/retrace/disputes/ct_1/bank-evidence")
    assert [v["version"] for v in r.json()["record_versions"]] == [1, 2] and "Secret Name" not in r.text


@pytest.mark.parametrize("change,status", [
    ({"status": "Rejected"}, 409), ({"status": "Redecided"}, 409), ({"type": "tier_review"}, 404),
    ({"type": "identity_claim"}, 404)])
def test_bank_evidence_only_for_open_record_disputes(fake, change, status):
    bring_in("MZ0036")
    vars(fake).update(change)
    assert employee("reviewer").get("/api/retrace/disputes/ct_1/bank-evidence").status_code == status
    assert employee("reviewer").get("/api/retrace/disputes/ct_9/bank-evidence").status_code in (404, 409)


def test_accepting_needs_a_bank_statement_that_shows_the_claim(fake):
    bring_in("MZ0038")                              # the claim: November status is 1
    good, other_value = add_statement("MZ0038", 1), add_statement("MZ0038", 2)
    other_month, other_field = add_statement("MZ0038", 1, "2026-10"), add_statement("MZ0038", 1, field="payment")
    other_customer = add_statement("MZ0039", 1)
    reviewer = employee("reviewer")

    def verdict(reference, kind="accept", dispute="ct_1"):
        return reviewer.post(f"/api/retrace/disputes/{dispute}/verdict", json={
            "version": 1, "verdict": kind, "rationale": "Looked at the file", "confirmation_ref": reference}).status_code

    for made_up in (None, "", "EV-check", "EV-999999", good.lower(), other_value, other_month, other_field,
                    other_customer):
        assert verdict(made_up) == 409, made_up
    assert verdict(good, dispute="ct_9") == 404     # no customer of this bank
    assert not any(c["path"].endswith("/verdict") for c in fake.calls)
    fake.type = "identity_claim"
    assert verdict(good) == 404
    fake.type = "record_dispute"
    assert verdict(good) == 200 and verdict(None, "reject") == 200 and verdict(None, "request_evidence") == 200


# ---------------------------------------------------------------- alerts, suggestions, Ask ReTrace
def test_customer_actions_reach_the_right_operation(fake):
    bring_in("MZ0037")
    c = customer("MZ0037")
    fake.calls.clear()
    why = {"reason_code": "not_relevant"}
    base = "/api/customer-portal/retrace"
    for method, path, body, target in (
            ("GET", "/alerts/al_1", None, "/alerts/al_1"), ("POST", "/alerts/al_1/dismiss", why, "/alerts/al_1/dismiss"),
            ("POST", "/decisions/d_1/recommendations/A3/feedback", why, "/recommendations/d_1:A3/feedback"),
            ("POST", "/ask", {"question": "Why?"}, "/assistant/ask"), ("GET", "/assistant", None, "/health/assistant"),
            ("GET", "/issuer-key", None, "/keys/issuer")):
        assert c.request(method, base + path, json=body).status_code == 200, path
        assert fake.calls[-1]["path"] == target and fake.calls[-1]["method"] == method
    asked = next(x for x in fake.calls if x["path"] == "/assistant/ask")
    assert asked["body"] == {"question": "Why?", "chip": None, "plant_error": False}
    assert asked["headers"]["x-case-id"] == "c_1"
    assert c.post(base + "/ask", json={"question": "Why?", "case_id": "c_2"}).status_code == 422
    assert c.post(base + "/decisions/d_1/recommendations/A3:x/feedback", json=why).status_code == 404


def test_a_claimed_value_must_be_an_ordinary_number(fake):
    bring_in("MZ0038")
    c = customer("MZ0038")
    fake.calls.clear()

    def claim(value):
        body = {"request_id": "number-0001", "decision_id": "d_1", "type": "record_dispute", "target_id": "r_1",
                "target_version": 1, "claim": {"field": "bill", "value": "VALUE"}}
        return c.post("/api/customer-portal/retrace/disputes", content=json.dumps(body).replace('"VALUE"', value),
                      headers={"Content-Type": "application/json"}).status_code

    for value in ("1e999", "-1e999", "NaN", "true", '"12"', "null"):
        assert claim(value) == 422, value
    assert fake.calls == []
    assert claim("1200") == 200 and claim("1200.5") == 200


# ---------------------------------------------------------------- the contract for the frontends
def test_contract_file_is_current():
    import sys
    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root / "scripts"))
    from export_contract import OUT, UPSTREAM, build
    spec = build(app, json.loads(UPSTREAM.read_text()))
    assert json.loads(OUT.read_text()) == spec, "run scripts/export_contract.py"
    ours = {(m, p) for p, item in app.openapi()["paths"].items() for m in item if "/retrace/" in p}
    assert ours == {(m, p) for p, item in spec["paths"].items() for m in item if "/retrace/" in p}
    for path, item in spec["paths"].items():
        for op in item.values():
            if "/retrace/" in path:
                assert op["x-roles"] and op["responses"]["200"]["content"]["application/json"]["schema"], path
    assert "x-service-key" not in OUT.read_text().lower() and "x-demo-user" not in OUT.read_text().lower()


def test_demo_customers_can_be_added_twice():
    from backend import demo_customers
    from backend.main import Customer
    demo_customers.main(), demo_customers.main()
    with SessionLocal() as db:
        for cid, c in demo_customers.CUSTOMERS.items():
            assert db.get(Customer, cid).name == c["name"]
            assert db.query(Account).filter_by(customer_id=cid).count() == 1
            records = db.query(CreditRecord).filter_by(customer_id=cid).all()
            if "application" in c:
                from backend.main import AccountApplication, FraudSignal
                application = db.query(AccountApplication).filter_by(customer_id=cid).one()
                signals = db.query(FraudSignal).filter_by(application_id=application.id).one()
                assert json.loads(signals.data) == c["application"] and not records
                assert db.query(Evidence).filter_by(customer_id=cid).one().correct_value == "matched"
                continue
            assert len(records) == 6 and {r.source for r in records} == {"synthetic demo"}
            assert db.query(Evidence).filter_by(customer_id=cid).count() == (1 if c["evidence"] else 0)
    assert customer("MZ9001").get("/api/customer-portal/me").status_code == 200


def test_blind_verification_redacts_identifiers_and_evidence_references(fake):
    fake.fail['GET /contests/ct_private/verification'] = lambda request: httpx.Response(200, json={
        'contest_id':'ct_private','type':'record_dispute','status':'UnderReview','version':2,'day':0,
        'target_id':'customer-name-account-123','field':'status','recorded_value':2,'claimed_value':0,
        'evidence_refs':['customer-name-bank-slip'], 'facts':{'month':'2026-10','status':2,'bill':100,
        'paid':100,'customer_name':'private name','score':0.8}})
    response=employee('reviewer').get('/api/retrace/disputes/ct_private/verification')
    assert response.status_code==200
    data=response.json()
    assert data['recorded_value']==2 and data['claimed_value']==0 and data['evidence_count']==1
    assert 'target_id' not in data and 'evidence_refs' not in data
    assert set(data['facts'])=={'month','status','bill','paid'}
    assert 'private' not in json.dumps(data).replace('ct_private','')

def test_impact_requires_the_reviewers_own_accepting_verdict(fake):
    from types import SimpleNamespace
    from fastapi import HTTPException
    from backend.retrace import require_own_acceptance
    with SessionLocal() as db:
        db.add(Audit(employee_id=1,action='ReTrace dispute verdict',entity='dispute',entity_id='ct_own',details='accept',created_at='2026-01-01T00:00:00Z'))
        db.commit()
        require_own_acceptance(db,SimpleNamespace(id=1),'ct_own')
        with pytest.raises(HTTPException) as denied:
            require_own_acceptance(db,SimpleNamespace(id=2),'ct_own')
        assert denied.value.status_code==403

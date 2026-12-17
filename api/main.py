"""FastAPI app (plan §11.2). Two ways to sign requests in, never both:

- Demo mode (RETRACE_API_KEY not set): X-Demo-User names a seeded user. For tests and working without the portal.
- Service mode (RETRACE_API_KEY set): only the bank portal's backend calls this API. Every request needs
  X-Service-Key; the portal signs people in and states who is acting in X-Actor, X-Role and, for a person, X-Case-Id.

Run:  .venv/bin/uvicorn api.main:app --reload --port 8001      (docs at /docs; the portal's backend uses 8000)
"""
import hmac
import os
import re
from dataclasses import dataclass
from pathlib import Path

from fastapi import Depends, FastAPI, Header, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse

from api import schemas as s
from api import seed
from api.packet_page import render
from api.service import ApiError, Service, day_count
from api.signer import ISSUER_ID, Signer
from assistant import router
from assistant.answer import Assistant
from core.engine import Engine, IntegrityError

ROOT = Path(__file__).resolve().parents[1]
DB_PATH = os.environ.get("RETRACE_DB", str(ROOT / "data" / "retrace.db"))
KEY_DIR = os.environ.get("RETRACE_KEY_DIR", str(ROOT / "keys"))
API_KEY = os.environ.get("RETRACE_API_KEY")
READERS = ("officer", "auditor", "admin")
ROLES = ("person", "reviewer", *READERS)


def build_service(db_path, key_dir, engine=None, personas=True):
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    service = Service(engine or Engine(), Signer(key_dir), db_path)
    service.setup(personas)
    return service


@dataclass
class User:
    name: str
    role: str
    case_id: str | None = None


USERS = {"reviewer": User("reviewer", "reviewer"), "reviewer2": User("reviewer2", "reviewer"),
         "officer": User("officer", "officer"), "auditor": User("auditor", "auditor"),
         "admin": User("admin", "admin"),
         **{n: User(n, "person", p["case_id"]) for n, p in {**seed.CREDIT, **seed.FRAUD}.items()}}


def create_app(db_path=DB_PATH, key_dir=KEY_DIR, engine=None, api_key=API_KEY):
    if api_key is not None and len(api_key) < 24:  # an empty value must not quietly mean demo mode
        raise RuntimeError("RETRACE_API_KEY must have at least 24 characters; unset it for demo mode")

    def service_key(x_service_key: str | None = Header(None)):
        if api_key is not None and not hmac.compare_digest((x_service_key or "").encode(), api_key.encode()):
            raise ApiError(401, "X-Service-Key is missing or wrong")

    app = FastAPI(title="ReTrace API", version=s.SCHEMA_VERSION, dependencies=[Depends(service_key)],
                  description="Demo mode: send X-Demo-User: meera | ravi | arjun | reviewer | reviewer2 | officer | "
                              "auditor | admin. Service mode (RETRACE_API_KEY set): send X-Service-Key, X-Actor, "
                              "X-Role and, for a person, X-Case-Id. Writes on contests need If-Match (the contest "
                              "version).")
    if api_key is None:  # in service mode no browser calls this API
        app.add_middleware(CORSMiddleware, allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
                           allow_methods=["*"], allow_headers=["*"])
    service = None

    def svc():
        nonlocal service
        if service is None:
            service = app.state.service = build_service(db_path, key_dir, engine, personas=api_key is None)
        return service

    app.state.build = svc
    assistant = None

    def helper():
        nonlocal assistant
        if assistant is None:
            assistant = app.state.assistant = Assistant(svc())
        return assistant

    app.state.helper = helper

    def conn():
        c = svc().connect()
        try:
            yield c
        finally:
            c.close()

    def optional_user(x_demo_user: str | None = Header(None), x_actor: str | None = Header(None),
                      x_role: str | None = Header(None), x_case_id: str | None = Header(None)):
        if api_key is None:
            return USERS.get(x_demo_user)
        if x_actor is None and x_role is None:
            return None
        if x_role not in ROLES or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,64}", x_actor or ""):
            raise ApiError(400, f"send X-Actor (an id, not a name or email) and X-Role: {' | '.join(ROLES)}")
        if (x_role == "person") != bool(x_case_id):
            raise ApiError(400, "X-Case-Id is required for a person and only for a person")
        return User(x_actor, x_role, x_case_id)

    def user(u=Depends(optional_user)):
        if u is None:
            raise ApiError(401, "send X-Demo-User" if api_key is None else "send X-Actor and X-Role")
        return u

    def role(u, *roles):
        if u.role not in roles:
            raise ApiError(403, f"not allowed for the {u.role} role")

    def owns(u, case_id, *also):
        """The person sees only their own case; reviewers see none of it."""
        role(u, "person", *also)
        if u.role == "person" and u.case_id != case_id:
            raise ApiError(404, "not found")

    def decision_case(c, decision_id):
        return svc().row(c, "decision", "decision_id", decision_id, "decision")["case_id"]

    @app.exception_handler(ApiError)
    def api_error(_: Request, e: ApiError):
        return JSONResponse({"detail": e.detail}, status_code=e.status)

    @app.exception_handler(IntegrityError)
    def integrity_error(_: Request, e: IntegrityError):  # nothing was stored
        return JSONResponse({"detail": str(e)}, status_code=500)

    # ---- cases
    @app.get("/cases", response_model=list[s.CaseSummary])
    def cases(u=Depends(user), c=Depends(conn)):
        role(u, *READERS)
        return [svc().case_summary(p) for p in c.execute("SELECT * FROM person ORDER BY dataset, display_name")]

    @app.post("/cases", response_model=s.CaseImported)
    def import_case(body: s.CaseImport, idempotency_key: str = Header(..., min_length=8, max_length=80),
                    u=Depends(user), c=Depends(conn)):
        """The bank portal sends one account or one application. Scores it and stores the signed decisions."""
        role(u, "admin")
        return svc().import_case(c, u.name, body.model_dump(), idempotency_key)

    @app.post("/cases/{case_id}/loan-assessment", response_model=s.LoanAssessment)
    def loan_assessment(case_id: str, body: s.LoanAssessmentRequest, u=Depends(user), c=Depends(conn)):
        """Both credit models agree: final outcome. Otherwise use the bank's blind human review."""
        role(u, "admin")
        import json
        from api import db
        from core.loan_consensus import decide, VERSION
        c.execute("CREATE TABLE IF NOT EXISTS loan_assessment (request_id TEXT PRIMARY KEY, case_id TEXT NOT NULL, result_json TEXT NOT NULL)")
        # SQLite's write transaction serializes concurrent requests and keeps scoring and result storage atomic.
        with db.transaction(c):
            existing = c.execute("SELECT * FROM loan_assessment WHERE request_id=?", (body.request_id,)).fetchone()
            if existing:
                if existing["case_id"] != case_id:
                    raise ApiError(409, "Request id already belongs to another case")
                return json.loads(existing["result_json"])
            person = svc().person(c, case_id)
            if person["dataset"] != "credit":
                raise ApiError(422, "Loan assessment requires financial records")
            ids = svc().score_and_record(c, person, ["credit", "risk", "recs"])
            row = svc().row(c, "decision", "decision_id", ids[0], "decision")
            credit = json.loads(row["result_json"])
            outcome, reason = decide(credit)
            result = {"outcome": outcome, "reason": reason, "decision_id": ids[0], "case_id": case_id,
                      "policy_version": VERSION, "ebm_outcome": credit["outcome"],
                      "xgb_outcome": (credit.get("second_opinion") or {}).get("band")}
            c.execute("INSERT INTO loan_assessment VALUES (?,?,?)", (body.request_id, case_id, json.dumps(result)))
        return result

    @app.get("/cases/{case_id}/records", response_model=s.CaseRecords)
    def case_records(case_id: str, u=Depends(user), c=Depends(conn)):
        """Current versions, so the portal can copy accepted corrections back."""
        owns(u, case_id, *READERS)
        return svc().case_records(c, case_id)

    # ---- no user needed
    @app.get("/keys/issuer", response_model=s.IssuerKey)
    def issuer_key():
        k = svc().signer
        return {"issuer_id": ISSUER_ID, "algorithm": "Ed25519", "public_key_b64": k.public_b64,
                "fingerprint": k.fingerprint}

    @app.get("/health/scorer", response_model=s.Health)
    def health():
        return svc().health()

    @app.get("/health/assistant", response_model=s.AssistantHealth)
    def assistant_health():
        return {"reachable": router.reachable(), "model": router.MODEL,
                "last_latency_ms": helper().last_latency_ms}

    @app.post("/assistant/ask", response_model=s.Answer)
    def ask(body: s.AskRequest, u=Depends(user)):
        role(u, "person")
        if bool(body.question and body.question.strip()) == bool(body.chip):
            raise ApiError(400, "send a question or a chip")
        return helper().ask(u.case_id, body.question, body.chip and body.chip.model_dump(), body.plant_error)

    # ---- the person, and staff who may read (auditor and admin change nothing here)
    @app.get("/cases/{case_id}/inbox", response_model=s.Inbox)
    def inbox(case_id: str, u=Depends(user), c=Depends(conn)):
        owns(u, case_id, *READERS)
        return svc().inbox(c, case_id)

    @app.post("/cases/{case_id}/decide", response_model=list[str])
    def decide(case_id: str, body: s.DecisionRequest, u=Depends(user), c=Depends(conn)):
        role(u, "officer")
        return svc().decide(c, case_id, body.types)

    @app.get("/statements/{decision_id}", response_model=s.Statement)
    def statement(decision_id: str, u=Depends(user), c=Depends(conn)):
        role(u, "person", *READERS)
        owns(u, decision_case(c, decision_id), *READERS)
        return svc().statement(c, decision_id)

    @app.get("/statements/{decision_id}/lineage/{term}", response_model=s.YourData)
    def lineage(decision_id: str, term: str, u=Depends(user), c=Depends(conn)):
        role(u, "person", *READERS)
        owns(u, decision_case(c, decision_id), *READERS)
        return svc().lineage(c, decision_id, term)

    @app.get("/statements/{decision_id}/checks", response_model=s.Checks)
    def checks(decision_id: str, u=Depends(user), c=Depends(conn)):
        role(u, "person", *READERS)
        owns(u, decision_case(c, decision_id), *READERS)
        return svc().checks(c, decision_id)

    def alert_row(c, u, alert_id, *also):
        role(u, "person", *also)
        row = svc().row(c, "alert", "alert_id", alert_id, "alert")
        owns(u, row["case_id"], *also)
        return row

    @app.get("/alerts/{alert_id}", response_model=s.Alert)
    def alert(alert_id: str, u=Depends(user), c=Depends(conn)):
        return svc().alert_view(alert_row(c, u, alert_id, *READERS))

    @app.post("/alerts/{alert_id}/dismiss", response_model=s.Alert)
    def dismiss(alert_id: str, body: s.Feedback, u=Depends(user), c=Depends(conn)):
        alert_row(c, u, alert_id)
        return svc().dismiss_alert(c, alert_id)

    @app.post("/recommendations/{item}/feedback", response_model=list[s.Action])
    def feedback(item: str, body: s.Feedback, u=Depends(user), c=Depends(conn)):
        role(u, "person")
        return svc().feedback(c, item, u.case_id, body.reason_code)

    # ---- contests
    def contest_row(c, u, contest_id, *also):
        role(u, "person", *also)
        row = svc().contest(c, contest_id)
        owns(u, row["case_id"], *also)
        return row

    @app.post("/contests", response_model=s.Contest)
    def create(body: s.ContestCreate, idempotency_key: str = Header(...), u=Depends(user), c=Depends(conn)):
        role(u, "person")
        return svc().create_contest(c, u.case_id, u.name, body.model_dump(), idempotency_key)

    @app.get("/contests", response_model=list[s.QueueItem])
    def queue(u=Depends(user), c=Depends(conn)):
        role(u, "reviewer")
        return svc().queue(c)

    @app.get("/contests/{contest_id}", response_model=s.Contest)
    def contest(contest_id: str, u=Depends(user), c=Depends(conn)):
        return svc().contest_view(contest_row(c, u, contest_id, *READERS))

    @app.post("/contests/{contest_id}/evidence", response_model=s.Contest)
    def evidence(contest_id: str, body: s.EvidenceAdd, u=Depends(user), c=Depends(conn)):
        contest_row(c, u, contest_id)
        return svc().add_evidence(c, contest_id, u.name, body.reference)

    @app.post("/contests/{contest_id}/preview", response_model=s.Proof)
    def preview(contest_id: str, u=Depends(user), c=Depends(conn)):
        contest_row(c, u, contest_id)
        return svc().preview(c, contest_id)

    # exclude_unset: the fields served must be exactly the fields signed
    @app.get("/contests/{contest_id}/packet", response_model=s.Packet, response_model_exclude_unset=True)
    def packet(contest_id: str, format: str = "json", u=Depends(user), c=Depends(conn)):
        """?format=print gives the printable page."""
        contest_row(c, u, contest_id, *READERS)
        body = svc().packet(c, contest_id)
        return HTMLResponse(render(body, day_count(body["submitted_at"]))) if format == "print" else body

    @app.get("/contests/{contest_id}/verification", response_model=s.Verification)
    def verification(contest_id: str, u=Depends(user), c=Depends(conn)):
        role(u, "reviewer")
        return svc().verification(c, contest_id, u.name)

    @app.post("/contests/{contest_id}/verdict", response_model=s.Contest)
    def verdict(contest_id: str, body: s.VerdictRequest, if_match: int = Header(...), u=Depends(user),
                c=Depends(conn)):
        role(u, "reviewer")
        out = svc().verdict(c, contest_id, u.name, body.model_dump(), if_match)
        return {**out, "from_alert_id": None}  # a reviewer never learns where a dispute came from

    @app.get("/contests/{contest_id}/impact", response_model=s.Impact)
    def impact(contest_id: str, u=Depends(user), c=Depends(conn)):
        role(u, "reviewer")
        return svc().impact(c, contest_id)

    @app.post("/contests/{contest_id}/commit", response_model=s.CommitResult)
    def commit(contest_id: str, if_match: int = Header(...), u=Depends(user), c=Depends(conn)):
        role(u, "reviewer")
        return svc().commit(c, contest_id, u.name, if_match)

    # ---- officer
    @app.get("/officer/queue", response_model=list[s.OfficerQueueItem])
    def officer_queue(u=Depends(user), c=Depends(conn)):
        role(u, *READERS)
        return svc().officer_queue(c)

    @app.post("/decisions/{decision_id}/officer-action", response_model=s.Header)
    def officer_action(decision_id: str, body: s.OfficerAction, u=Depends(user), c=Depends(conn)):
        role(u, "officer")
        return svc().officer_action(c, decision_id, u.name, body.model_dump())

    # ---- proof
    @app.get("/verify/{code}", response_model=s.VerifyResult)
    def verify(code: str, u=Depends(optional_user), c=Depends(conn)):
        if u and u.role == "reviewer":
            raise ApiError(403, "reviewers do not see outcomes")
        return svc().verify(c, code)

    @app.get("/compare", response_model=s.Compare)
    def compare(old: str, new: str, u=Depends(user), c=Depends(conn)):
        if u.role == "reviewer":
            mine = c.execute("SELECT new_decisions_json FROM contest WHERE reviewer = ?", (u.name,)).fetchall()
            if not any(new in r[0] for r in mine):
                raise ApiError(403, "available only after your verdict")
        else:
            owns(u, decision_case(c, new), *READERS)
        out = svc().compare(c, old, new)
        # the receipt says whether an alert predicted the change; a reviewer never learns that
        return {**out, "receipt": None} if u.role == "reviewer" else out

    return app


app = create_app()

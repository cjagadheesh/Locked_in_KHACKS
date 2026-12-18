"""ReTrace integration: credit, risk, recommendations and complete synthetic applications.

Mintzs owns sign-in, customer profiles and banking records. ReTrace owns AI decisions, signed records and record
disputes; nothing it decides is copied here. The portal keeps the customer-to-case link and copies accepted
corrections back as new record versions. Application challenges (customer_portal.py) stay a separate, manual process.

Role, actor and case always come from the session. Response bodies are ReTrace's own; `upstream` names the ReTrace
operation behind each route, and scripts/export_contract.py turns that into contracts/retrace-openapi.json.
"""
import json
import math
import re
import secrets
from datetime import date
from typing import Annotated, Literal, Optional, Union

from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictFloat, StrictInt
from sqlalchemy import Column, ForeignKey, Integer, String, Text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend import retrace_client
from backend.customer_portal import customer_auth
from backend.main import (DEMO_CONTRACT, AccountApplication, OpeningDetails, Account, Audit, Base, Consent, CreditRecord, Customer, Evidence, Version, app, engine, getdb,
                          latest, log, now, roles)
from backend.retrace_client import SYSTEM, Actor, RetraceError

READERS = ("officer", "auditor", "admin")
staff = APIRouter(prefix="/api/retrace", tags=["ReTrace (staff)"])
person = APIRouter(prefix="/api/customer-portal/retrace", tags=["ReTrace (customer)"])


class RetraceLink(Base):
    """One customer's account and its ReTrace case. From the moment this row exists, record changes go through
    ReTrace. case_id is empty while an import is unconfirmed; import_body is then what must be sent again."""
    __tablename__ = "retrace_links"
    customer_id = Column(String, ForeignKey("customers.id"), primary_key=True)
    account_id = Column(String, ForeignKey("credit_accounts.id"), nullable=False, unique=True)
    account_ref = Column(String, nullable=False, unique=True)  # random: ReTrace never learns the account number
    case_id = Column(String, unique=True)
    import_body = Column(Text)
    sync_pending = Column(Integer, nullable=False, default=0)
    created_by = Column(Integer, ForeignKey("employees.id"), nullable=False)
    created_at = Column(String, nullable=False)


Base.metadata.create_all(engine)


@app.exception_handler(RetraceError)
def retrace_error(_, e):
    return JSONResponse({"detail": e.detail}, status_code=e.status)


def is_linked(db, customer_id):
    return db.query(RetraceLink).filter_by(customer_id=customer_id).first() is not None


def linked(db, customer_id):
    link = db.get(RetraceLink, customer_id)
    if not link or not link.case_id:
        raise HTTPException(404, "There is no ReTrace assessment for this customer yet")
    return link


def employee_actor(u):
    return Actor(f"emp-{u.id}", u.role)


def customer_link(db: Session = Depends(getdb), customer=Depends(customer_auth)):
    return linked(db, customer.id)


def as_customer(link):
    return Actor(f"cust-{link.case_id}", "person", link.case_id)


def send(method, path, actor, **kw):
    """ReTrace's answer, byte for byte (signed documents must not be rewritten)."""
    r = retrace_client.client().call(method, path, actor, **kw)
    return Response(r.content, media_type=r.headers.get("content-type", "application/json"))


def upstream(operation, **adds):
    """For the API contract: the ReTrace operation whose answer this route returns, plus fields added here."""
    return {"x-retrace": operation, "x-adds": adds}


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ---------------------------------------------------------------- copying accepted corrections back
def sync(db, link, reason="Correction accepted in ReTrace", employee_id=None):
    """Adds a new version for every record ReTrace has corrected. Safe to repeat. Returns a short status."""
    theirs = retrace_client.client().call("GET", f"/cases/{link.case_id}/records", SYSTEM).json()["records"]
    # Written before reading our records, so it holds the write lock and two syncs cannot add the same version.
    db.query(RetraceLink).filter_by(customer_id=link.customer_id).update({"sync_pending": 1})
    ours = {r.month: r for r in latest(db) if r.account_id == link.account_id}
    copied, conflicts = [], []
    for r in theirs:
        old = ours.get(r["month"])
        same = old and (old.bill, old.payment, old.repayment_status) == (r["bill"], r["paid"], r["status"])
        if old and old.version == r["version"] and same:
            continue
        if not old or old.version >= r["version"]:
            conflicts.append(r["month"])
            continue
        new = CreditRecord(customer_id=link.customer_id, account_id=link.account_id, month=r["month"], bill=r["bill"],
                           payment=r["paid"], repayment_status=r["status"], version=r["version"],
                           source="ReTrace dispute", created_at=now(), reason=reason, employee_id=employee_id)
        db.add(new)
        db.flush()
        db.add(Version(old_record_id=old.id, new_record_id=new.id, reason=reason, employee_id=employee_id,
                       created_at=now()))
        db.add(Audit(employee_id=employee_id, action="Financial record corrected", entity="customer",
                     entity_id=link.customer_id, details=f"{r['month']}: {reason}", created_at=now()))
        copied.append(r["month"])
    if conflicts:
        db.add(Audit(employee_id=employee_id, action="ReTrace record conflict", entity="customer",
                     entity_id=link.customer_id, details=", ".join(conflicts), created_at=now()))
    link.sync_pending = 1 if conflicts else 0
    db.commit()
    if not conflicts:
        from backend.loan_assessment import reassess_after_correction
        reassess_after_correction(db,link.customer_id)
    return "conflict" if conflicts else "synchronized"


def try_sync(db, link, **kw):
    try:
        return sync(db, link, **kw)
    except RetraceError:
        db.rollback()
        return "pending"  # sync_pending stays set; the next read of this case or POST /sync tries again


def catch_up(db, link):
    if link.sync_pending:
        try_sync(db, link)


class SyncState(Strict):
    customer_id: str
    status: Literal["synchronized", "pending", "conflict"]


@staff.post("/sync", response_model=list[SyncState])
def sync_all(db: Session = Depends(getdb), u=Depends(roles("admin"))):
    links = db.query(RetraceLink).filter(RetraceLink.case_id.isnot(None)).all()
    out = [{"customer_id": link.customer_id, "status": try_sync(db, link)} for link in links]
    log(db, u, "ReTrace records synchronized", "integration", "retrace")
    return out


# ---------------------------------------------------------------- staff: reading and officer actions
class CaseRow(Strict):
    customer_id: str
    case_id: Optional[str]
    state: Literal["linked", "import pending"]
    records: Literal["synchronized", "pending"]
    created_at: str


@staff.get("/cases", response_model=list[CaseRow])
def cases(db: Session = Depends(getdb), u=Depends(roles(*READERS))):
    log(db,u,"ReTrace cases accessed","customer", "")
    return [{"customer_id": x.customer_id, "case_id": x.case_id, "state": "linked" if x.case_id else "import pending",
             "records": "pending" if x.sync_pending else "synchronized", "created_at": x.created_at}
            for x in db.query(RetraceLink).order_by(RetraceLink.customer_id)]


@staff.get("/customers/{cid}/inbox", openapi_extra=upstream("GET /cases/{case_id}/inbox"))
def customer_inbox(cid: str, db: Session = Depends(getdb), u=Depends(roles(*READERS))):
    link = linked(db, cid)
    catch_up(db, link)
    log(db, u, "ReTrace decisions accessed", "customer", cid)
    return send("GET", f"/cases/{link.case_id}/inbox", employee_actor(u))


class DecideRequest(BaseModel):
    types: list[Literal["credit", "risk", "recs"]] = Field(min_length=1)


@staff.post("/customers/{cid}/decide", openapi_extra=upstream("POST /cases/{case_id}/decide"))
def decide(cid: str, body: DecideRequest, db: Session = Depends(getdb), u=Depends(roles("officer"))):
    link = linked(db, cid)
    out = send("POST", f"/cases/{link.case_id}/decide", employee_actor(u), json=body.model_dump())
    log(db, u, "ReTrace assessment requested", "customer", cid, ", ".join(body.types))
    return out


def safe(value):
    """Ids go into a URL path, so only the characters ReTrace uses."""
    if not value.replace("_", "").replace("-", "").isalnum() or not value.isascii():
        raise HTTPException(404, "Not found")
    return value


@staff.get("/decisions/{decision_id}", openapi_extra=upstream("GET /statements/{decision_id}"))
def decision(decision_id: str, db: Session = Depends(getdb), u=Depends(roles(*READERS))):
    log(db, u, "ReTrace decision accessed", "decision", decision_id)
    return send("GET", f"/statements/{safe(decision_id)}", employee_actor(u))


@staff.get("/decisions/{decision_id}/lineage/{term}", openapi_extra=upstream("GET /statements/{decision_id}/lineage/{term}"))
def decision_lineage(decision_id: str, term: str, u=Depends(roles(*READERS))):
    return send("GET", f"/statements/{safe(decision_id)}/lineage/{safe(term)}", employee_actor(u))


@staff.get("/alerts/{alert_id}", openapi_extra=upstream("GET /alerts/{alert_id}"))
def alert(alert_id: str, u=Depends(roles(*READERS))):
    return send("GET", f"/alerts/{safe(alert_id)}", employee_actor(u))


class OfficerAction(BaseModel):
    action: Literal["confirm", "override", "tier_review"]
    reason: str = Field(min_length=3, max_length=500)
    outcome: Optional[str] = Field(None, max_length=100)


@staff.post("/decisions/{decision_id}/action", openapi_extra=upstream("POST /decisions/{decision_id}/officer-action"))
def officer_action(decision_id: str, body: OfficerAction, db: Session = Depends(getdb), u=Depends(roles("officer"))):
    out = send("POST", f"/decisions/{safe(decision_id)}/officer-action", employee_actor(u), json=body.model_dump())
    log(db, u, "ReTrace officer action", "decision", decision_id, body.action)
    return out


@staff.get("/officer/queue", openapi_extra=upstream("GET /officer/queue", customer_id="string|null"))
def officer_queue(db: Session = Depends(getdb), u=Depends(roles(*READERS))):
    customers = {x.case_id: x.customer_id for x in db.query(RetraceLink)}
    rows = retrace_client.client().call("GET", "/officer/queue", employee_actor(u)).json()
    from backend.loan_assessment import Assessment
    loan_cases = {json.loads(r.result_json)["case_id"] for r in db.query(Assessment) if r.result_json}
    return [{**row, "customer_id": customers.get(row["case_id"])} for row in rows if row["case_id"] not in loan_cases]


# ---------------------------------------------------------------- staff: blind dispute review
# A reviewer gets ReTrace's blind answers and nothing the portal knows about the customer.
@staff.get("/disputes", openapi_extra=upstream("GET /contests"))
def dispute_queue(db: Session = Depends(getdb), u=Depends(roles("reviewer"))):
    rows = retrace_client.client().call("GET", "/contests", employee_actor(u)).json()
    visible=[]
    for row in rows:
        try: dispute_independence(db,u,row["contest_id"])
        except HTTPException as exc:
            if exc.status_code in (403,404): continue
            raise
        visible.append({k:row[k] for k in ("contest_id","type","status","version","day") if k in row})
    return visible


def dispute_independence(db,u,dispute_id):
    from backend.casework import independent
    contest=retrace_client.client().call("GET", f"/contests/{safe(dispute_id)}", SYSTEM).json()
    link=db.query(RetraceLink).filter_by(case_id=contest["case_id"]).first()
    if not link: raise HTTPException(404,"Bank case not found")
    independent(db,u,link.customer_id,dispute_id)
    return link.customer_id


class BlindVerification(Strict):
    contest_id: str
    type: str
    status: str
    version: int
    day: int
    field: Optional[str]
    recorded_value: Optional[float | str]
    claimed_value: Optional[float | str]
    facts: dict[str, float | str | bool | None]
    evidence_count: int
    identity_reference: Optional[str] = None


def identity_reference(db, contest):
    link = db.query(RetraceLink).filter_by(case_id=contest["case_id"]).first()
    if link:
        evidence = db.query(Evidence).filter_by(customer_id=link.customer_id, correct_value="matched",
                                                description="Simulated branch identity check").first()
        if evidence:
            return f"EV-{evidence.id}"
    return None


@staff.get("/disputes/{dispute_id}/verification", response_model=BlindVerification, response_model_exclude_unset=True)
def verification(dispute_id: str, db: Session = Depends(getdb), u=Depends(roles("reviewer"))):
    dispute_independence(db,u,dispute_id)
    log(db, u, "ReTrace dispute opened", "dispute", dispute_id)
    result = retrace_client.client().call("GET", f"/contests/{safe(dispute_id)}/verification", employee_actor(u)).json()
    # Target ids and evidence references may contain identity. Only disclose an explicit facts allowlist.
    allowed_facts = ("month", "status", "bill", "paid", "previous_month_bill", "phone_home_valid", "phone_mobile_valid", "email_is_free")
    fields = ("contest_id", "type", "status", "version", "day", "field", "recorded_value", "claimed_value")
    public = {key: result.get(key) for key in fields}
    public["facts"] = {key: result["facts"][key] for key in allowed_facts if key in result.get("facts", {})}
    public["evidence_count"] = len(result.get("evidence_refs") or [])
    if result["type"] == "identity_claim":
        contest = retrace_client.client().call("GET", f"/contests/{safe(dispute_id)}", SYSTEM).json()
        public["identity_reference"] = identity_reference(db, contest)
    return public


FIELDS = {"status": "repayment_status", "bill": "bill", "paid": "payment"}  # ReTrace's names: ours
STATEMENT = re.compile(r"Simulated independent statement for account (\S+), (\d{4}-\d{2}), "
                       r"(repayment_status|bill|payment)\. Original bank value: -?[\d.]+\. *")


class RecordVersion(Strict):
    version: int
    status: int
    bill: float
    paid: float
    source: str
    recorded_at: str


class BankStatement(Strict):
    reference: str = Field(description="Can be quoted as the verdict's confirmation_ref.")
    kind: Literal["Simulated independent statement", "Bank-prepared anonymized extract"]
    shows: float


class BankEvidence(Strict):
    """The bank's file on the one disputed value. Nothing about who the customer is, what a model said or what a
    correction would change."""
    dispute_id: str
    month: str
    field: Literal["status", "bill", "paid"]
    record_versions: list[RecordVersion] = Field(description="The disputed month, oldest first.")
    previous_month_bill: Optional[float] = Field(description="A month's payment covers the previous month's bill.")
    statements: list[BankStatement] = Field(description="Only statements about this month and field. May be empty.")


def evidence_for(db, dispute_id, u, contest=None):
    """(BankEvidence fields, claimed value) of an open record dispute, read as this reviewer."""
    dispute_independence(db,u,dispute_id)
    api = retrace_client.client()
    contest = contest or api.call("GET", f"/contests/{safe(dispute_id)}", SYSTEM).json()
    link = db.query(RetraceLink).filter_by(case_id=contest["case_id"]).first()
    if not link or contest["type"] != "record_dispute":
        raise HTTPException(404, "There is no bank evidence for this dispute")
    if contest["status"] not in ("Submitted", "UnderReview", "NeedsEvidence", "Accepted"):
        raise HTTPException(409, "This dispute is closed")
    # Asked as the reviewer, so ReTrace applies its own rules and logs who opened the dispute.
    facts = api.call("GET", f"/contests/{dispute_id}/verification", employee_actor(u)).json()
    month, field = facts["facts"]["month"], facts["field"]
    versions = db.query(CreditRecord).filter_by(account_id=link.account_id, month=month).order_by(CreditRecord.version)
    earlier = [r for r in latest(db) if r.account_id == link.account_id and r.month < month]
    statements = []
    for e in db.query(Evidence).filter_by(customer_id=link.customer_id).order_by(Evidence.id):
        found = STATEMENT.fullmatch(e.description or "")
        if found and found.groups() == (link.account_id, month, FIELDS[field]):
            statements.append({"reference": f"EV-{e.id}", "kind": "Simulated independent statement",
                               "shows": float(e.correct_value)})
    from backend.casework import Document
    for document in db.query(Document).filter_by(dispute_id=dispute_id,customer_id=link.customer_id,state='Ready'):
        from backend.document_security import checked
        checked(document)
        extract=json.loads(document.extract)
        if extract['month']==month and extract['field']==field:
            statements.append({'reference':document.id,'kind':'Bank-prepared anonymized extract','shows':extract['value']})
    return {"dispute_id": dispute_id, "month": month, "field": field, "statements": statements,
            "previous_month_bill": max(earlier, key=lambda r: r.month).bill if earlier else None,
            "record_versions": [{"version": r.version, "status": r.repayment_status, "bill": r.bill, "paid": r.payment,
                                 "source": "Bank record" if r.version==1 else "Versioned correction", "recorded_at": r.month} for r in versions]
            }, facts["claimed_value"]


@staff.get("/disputes/{dispute_id}/bank-evidence", response_model=BankEvidence)
def bank_evidence(dispute_id: str, db: Session = Depends(getdb), u=Depends(roles("reviewer"))):
    """For the reviewer of an open record dispute. Fields are listed one by one above; free text from the bank's file
    (correction reasons, evidence descriptions) is never passed on, because it can name the customer."""
    shown, _ = evidence_for(db, dispute_id, u)
    log(db, u, "Bank evidence accessed", "dispute", dispute_id)
    return shown


class Verdict(BaseModel):
    version: int = Field(description="The dispute version the reviewer was looking at.")
    verdict: Literal["accept", "reject", "request_evidence"]
    rationale: str = Field(min_length=3, max_length=500)
    confirmation_ref: Optional[str] = Field(None, max_length=80, description="To accept: the reference of a bank "
                                            "statement (bank-evidence) that shows the claimed value.")


class BlindVerdict(Strict):
    contest_id: str
    type: str
    status: str
    version: int
    day: int
    from_alert_id: None = None


@staff.post("/disputes/{dispute_id}/verdict", response_model=BlindVerdict)
def verdict(dispute_id: str, body: Verdict, db: Session = Depends(getdb), u=Depends(roles("reviewer"))):
    cid=dispute_independence(db,u,dispute_id)
    if len(body.rationale.strip())<3: raise HTTPException(422,"A reason is required")
    if not db.query(Audit).filter_by(employee_id=u.id,action="ReTrace dispute opened",entity_id=dispute_id).first():
        raise HTTPException(409,"Open the evidence before submitting a verdict")
    from backend.casework import Document
    if body.verdict!='request_evidence' and db.query(Document).filter(Document.dispute_id==dispute_id,Document.state.in_(['Awaiting preparation','Quarantined'])).first():
        raise HTTPException(409,"Supporting documents are awaiting bank preparation; request evidence or wait for the prepared extract")
    if body.verdict == "accept":  # ReTrace cannot see the bank's file, so the reference is checked here
        contest = retrace_client.client().call("GET", f"/contests/{safe(dispute_id)}", SYSTEM).json()
        if contest["type"] == "identity_claim":
            ref = identity_reference(db, contest)
            if not ref:
                raise HTTPException(404, "No independent identity check")
            if body.confirmation_ref != ref:
                raise HTTPException(409, "Confirm the matching identity check")
        else:
            evidence, claimed = evidence_for(db, dispute_id, u, contest)
            matching = {x["reference"] for x in evidence["statements"] if x["shows"] == claimed}
            if body.confirmation_ref not in matching:
                raise HTTPException(409, "Accepting needs a bank statement for this month and field that shows "
                                         "the claimed value")
    out = retrace_client.client().call("POST", f"/contests/{safe(dispute_id)}/verdict", employee_actor(u),
               json=body.model_dump(exclude={"version"}), headers={"If-Match": str(body.version)}).json()
    from backend.casework import participation
    participation(db,u,cid,dispute_id,body.rationale.strip());db.commit()
    log(db, u, "ReTrace dispute verdict", "dispute", dispute_id, body.verdict)
    return {key: out.get(key) for key in ("contest_id", "type", "status", "version", "day")} | {"from_alert_id": None}


def require_own_acceptance(db, reviewer, dispute_id):
    # ReTrace gates impact on an accepted contest, but an individual reviewer must have
    # submitted that verdict before any impact is released to that reviewer.
    accepted = db.query(Audit).filter_by(employee_id=reviewer.id, action="ReTrace dispute verdict",
                                         entity="dispute", entity_id=dispute_id, details="accept").first()
    if not accepted:
        raise HTTPException(403, "Impact is available only after your accepting verdict")


@staff.get("/disputes/{dispute_id}/impact", openapi_extra=upstream("GET /contests/{contest_id}/impact"))
def impact(dispute_id: str, db: Session = Depends(getdb), u=Depends(roles("reviewer"))):
    """A reviewer sees impact only after their own accepting verdict."""
    require_own_acceptance(db, u, dispute_id)
    return send("GET", f"/contests/{safe(dispute_id)}/impact", employee_actor(u))


class Commit(BaseModel):
    version: int


@staff.post("/disputes/{dispute_id}/commit",
            openapi_extra=upstream("POST /contests/{contest_id}/commit", bank_records="synchronized|pending|conflict"))
def commit(dispute_id: str, body: Commit, db: Session = Depends(getdb), u=Depends(roles("reviewer"))):
    """ReTrace corrects the record and decides again; then the correction is copied into the bank's records."""
    require_own_acceptance(db, u, dispute_id)
    api = retrace_client.client()
    contest = api.call("GET", f"/contests/{safe(dispute_id)}", SYSTEM).json()
    case_id = contest["case_id"]
    link = db.query(RetraceLink).filter_by(case_id=case_id).first()
    if not link:
        raise HTTPException(404, "This dispute does not belong to a customer of this bank")
    if contest.get("type") == "identity_claim":
        done = api.call("POST", f"/contests/{dispute_id}/commit", employee_actor(u),
                        headers={"If-Match": str(body.version)}).json()
        log(db, u, "ReTrace identity confirmed", "dispute", dispute_id)
        return {**done, "bank_records": "synchronized"}
    link.sync_pending = 1  # before the commit: if the answer is lost, the correction is still copied later
    db.commit()
    done = api.call("POST", f"/contests/{dispute_id}/commit", employee_actor(u),
                    headers={"If-Match": str(body.version)}).json()
    log(db, u, "ReTrace correction committed", "dispute", dispute_id)
    state = try_sync(db, link, reason=f"ReTrace dispute {dispute_id}", employee_id=u.id)
    return {**done, "bank_records": state}


@staff.get("/disputes/{dispute_id}", openapi_extra=upstream("GET /contests/{contest_id}"))
def dispute(dispute_id: str, u=Depends(roles(*READERS))):
    return send("GET", f"/contests/{safe(dispute_id)}", employee_actor(u))


@staff.get("/disputes/{dispute_id}/packet", openapi_extra=upstream("GET /contests/{contest_id}/packet"))
def packet(dispute_id: str, format: Literal["json", "print"] = "json", u=Depends(roles(*READERS))):
    return send("GET", f"/contests/{safe(dispute_id)}/packet", employee_actor(u), params={"format": format})


@staff.get("/compare", openapi_extra=upstream("GET /compare"))
def compare(old: str, new: str, u=Depends(roles("reviewer", *READERS))):
    """A reviewer gets this only for decisions that followed from their own verdict (ReTrace checks)."""
    return send("GET", "/compare", employee_actor(u), params={"old": old, "new": new})


@staff.get("/verify/{code}", openapi_extra=upstream("GET /verify/{code}"))
def verify(code: str, u=Depends(roles(*READERS))):
    return send("GET", f"/verify/{safe(code)}", employee_actor(u))


@staff.get("/issuer-key", openapi_extra=upstream("GET /keys/issuer"))
def issuer_key(u=Depends(roles(*READERS))):
    """The public key that checks every signature. Public by design."""
    return send("GET", "/keys/issuer", None)


# ---------------------------------------------------------------- customer: only their own case
@person.get("/inbox", openapi_extra=upstream("GET /cases/{case_id}/inbox"))
def my_inbox(db: Session = Depends(getdb), link=Depends(customer_link)):
    catch_up(db, link)
    return send("GET", f"/cases/{link.case_id}/inbox", as_customer(link))


@person.get("/decisions/{decision_id}", openapi_extra=upstream("GET /statements/{decision_id}"))
def my_decision(decision_id: str, link=Depends(customer_link)):
    return send("GET", f"/statements/{safe(decision_id)}", as_customer(link))


@person.get("/decisions/{decision_id}/lineage/{term}", openapi_extra=upstream("GET /statements/{decision_id}/lineage/{term}"))
def my_lineage(decision_id: str, term: str, link=Depends(customer_link)):
    return send("GET", f"/statements/{safe(decision_id)}/lineage/{safe(term)}", as_customer(link))


@person.get("/alerts/{alert_id}", openapi_extra=upstream("GET /alerts/{alert_id}"))
def my_alert(alert_id: str, link=Depends(customer_link)):
    return send("GET", f"/alerts/{safe(alert_id)}", as_customer(link))


class Feedback(Strict):
    reason_code: Literal["not_affordable", "already_doing", "not_relevant", "other"]


@person.post("/alerts/{alert_id}/dismiss", openapi_extra=upstream("POST /alerts/{alert_id}/dismiss"))
def dismiss_alert(alert_id: str, body: Feedback, link=Depends(customer_link)):
    return send("POST", f"/alerts/{safe(alert_id)}/dismiss", as_customer(link), json=body.model_dump())


@person.post("/decisions/{decision_id}/recommendations/{action_id}/feedback",
             openapi_extra=upstream("POST /recommendations/{item}/feedback"))
def not_suitable(decision_id: str, action_id: str, body: Feedback, link=Depends(customer_link)):
    """Hides one suggestion and shows the next. Returns the remaining suggestions; no decision changes."""
    return send("POST", f"/recommendations/{safe(decision_id)}:{safe(action_id)}/feedback", as_customer(link),
                json=body.model_dump())


class Question(Strict):
    """Send a question or a chip. Chips come from the previous answer, so start without a model with explain_decision."""
    question: Optional[str] = Field(None, max_length=300)
    chip: Optional[dict] = Field(None, description="{tool, decision_type, args} from an answer's chips.")
    plant_error: bool = Field(False, description="The labelled test button: corrupts one value to show the block.")


@staff.get('/assistant', openapi_extra=upstream('GET /health/assistant'))
def staff_assistant(u=Depends(roles(*READERS))):
    return send('GET', '/health/assistant', None)


@staff.post('/customers/{cid}/ask', openapi_extra=upstream('POST /cases/{case_id}/assistant/ask'))
def staff_question(cid: str, body: Question, db: Session = Depends(getdb), u=Depends(roles(*READERS))):
    link = linked(db, cid)
    log(db, u, 'ReTrace decisions accessed', 'customer', cid)
    return send('POST', f'/cases/{link.case_id}/assistant/ask', employee_actor(u), json=body.model_dump())


@person.post("/ask", openapi_extra=upstream("POST /assistant/ask"))
def ask(body: Question, link=Depends(customer_link)):
    """Ask ReTrace about this customer's own case. Read-only."""
    return send("POST", "/assistant/ask", as_customer(link), json=body.model_dump())


@person.get("/assistant", openapi_extra=upstream("GET /health/assistant"))
def assistant(link=Depends(customer_link)):
    """Whether the language service is ready. Quick questions also work without it."""
    return send("GET", "/health/assistant", None)


@person.get("/issuer-key", openapi_extra=upstream("GET /keys/issuer"))
def my_issuer_key(link=Depends(customer_link)):
    return send("GET", "/keys/issuer", None)


class Claim(Strict):
    field: Literal["status", "bill", "paid"]
    value: Union[StrictInt, StrictFloat]


class DisputeCreate(Strict):
    """Targets come from the decision statement (contest.paths and your_data.records)."""
    request_id: str = Field(pattern=r"^[A-Za-z0-9_-]{8,80}$", description="New for each dispute; repeat it to retry.")
    decision_id: str
    type: Literal["record_dispute", "tier_review", "identity_claim"]
    target_id: str
    target_version: int
    claim: Optional[Claim] = None
    evidence_refs: list[Annotated[str, Field(min_length=3, max_length=80)]] = Field([], max_length=10)
    from_alert_id: Optional[str] = None


@person.post("/disputes", openapi_extra=upstream("POST /contests"))
def open_dispute(body: DisputeCreate, db: Session = Depends(getdb), link=Depends(customer_link)):
    # not a field rule: the error answer would repeat the value, and JSON cannot hold it
    if body.claim and not math.isfinite(body.claim.value):
        raise HTTPException(422, "The correct value must be an ordinary number")
    out = send("POST", "/contests", as_customer(link), json=body.model_dump(exclude={"request_id"}),
               headers={"Idempotency-Key": body.request_id})
    db.add(Audit(employee_id=None, action="ReTrace dispute submitted", entity="customer", entity_id=link.customer_id,
                 details=body.type, created_at=now()))
    db.commit()
    return out


@person.get("/disputes/{dispute_id}", openapi_extra=upstream("GET /contests/{contest_id}"))
def my_dispute(dispute_id: str, link=Depends(customer_link)):
    return send("GET", f"/contests/{safe(dispute_id)}", as_customer(link))


class EvidenceAdd(Strict):
    reference: str = Field(min_length=3, max_length=80)


@person.post("/disputes/{dispute_id}/evidence", openapi_extra=upstream("POST /contests/{contest_id}/evidence"))
def add_evidence(dispute_id: str, body: EvidenceAdd, link=Depends(customer_link)):
    return send("POST", f"/contests/{safe(dispute_id)}/evidence", as_customer(link), json=body.model_dump())


@person.post("/disputes/{dispute_id}/preview", openapi_extra=upstream("POST /contests/{contest_id}/preview"))
def preview(dispute_id: str, link=Depends(customer_link)):
    return send("POST", f"/contests/{safe(dispute_id)}/preview", as_customer(link))


@person.get("/disputes/{dispute_id}/packet", openapi_extra=upstream("GET /contests/{contest_id}/packet"))
def my_packet(dispute_id: str, format: Literal["json", "print"] = "json", link=Depends(customer_link)):
    return send("GET", f"/contests/{safe(dispute_id)}/packet", as_customer(link), params={"format": format})


@person.get("/compare", openapi_extra=upstream("GET /compare"))
def my_compare(old: str, new: str, link=Depends(customer_link)):
    return send("GET", "/compare", as_customer(link), params={"old": old, "new": new})


@person.get("/verify/{code}", openapi_extra=upstream("GET /verify/{code}"))
def my_verify(code: str, link=Depends(customer_link)):
    r = retrace_client.client().call("GET", f"/verify/{safe(code)}", as_customer(link))
    if r.json()["cdr"]["body"]["case_id"] != link.case_id:
        raise HTTPException(404, "Not found")
    return Response(r.content, media_type="application/json")


@staff.get('/fairness/report',openapi_extra=upstream('GET /fairness/report'))
def fairness_report(u=Depends(roles(*READERS))):
    return send('GET','/fairness/report',employee_actor(u))

@staff.get('/disputes/{dispute_id}/story',openapi_extra=upstream('GET /contests/{contest_id}/story'))
def staff_story(dispute_id:str,db:Session=Depends(getdb),u=Depends(roles(*READERS))):
    out=send('GET',f'/contests/{safe(dispute_id)}/story',employee_actor(u))
    contest=retrace_client.client().call('GET',f'/contests/{safe(dispute_id)}',SYSTEM).json()
    link=db.query(RetraceLink).filter_by(case_id=contest['case_id']).first()
    if link: log(db,u,'Customer accessed','customer',link.customer_id,'Correction history viewed')
    return out

@person.get('/disputes/{dispute_id}/story',openapi_extra=upstream('GET /contests/{contest_id}/story'))
def my_story(dispute_id:str,link=Depends(customer_link)):
    return send('GET',f'/contests/{safe(dispute_id)}/story',as_customer(link))


@staff.get('/decisions/{decision_id}/sources',openapi_extra=upstream('GET /statements/{decision_id}/sources'))
def staff_sources(decision_id:str,db:Session=Depends(getdb),u=Depends(roles(*READERS))):
    out=send('GET',f'/statements/{safe(decision_id)}/sources',employee_actor(u))
    log(db,u,'ReTrace decision accessed','decision',decision_id,'Source graph viewed')
    return out

@person.get('/decisions/{decision_id}/sources',openapi_extra=upstream('GET /statements/{decision_id}/sources'))
def my_sources(decision_id:str,link=Depends(customer_link)):
    return send('GET',f'/statements/{safe(decision_id)}/sources',as_customer(link))

"""ReTrace integration: credit, risk and recommendations (fraud waits for a complete input schema).

Mintzs owns sign-in, customer profiles and banking records. ReTrace owns AI decisions, signed records and record
disputes; nothing it decides is copied here. The portal keeps the customer-to-case link and copies accepted
corrections back as new record versions. Application challenges (customer_portal.py) stay a separate, manual process.

Role, actor and case always come from the session. Response bodies are ReTrace's own (see ../contracts).
"""
import json
import secrets
from datetime import date
from typing import Annotated, Literal, Optional, Union

from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Column, ForeignKey, Integer, String, Text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend import retrace_client
from backend.customer_portal import customer_auth
from backend.main import (Account, Audit, Base, Consent, CreditRecord, Customer, Version, app, engine, getdb, latest,
                          log, now, roles)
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


# ---------------------------------------------------------------- import
def import_body(db, customer, account, account_ref):
    records = sorted((r for r in latest(db) if r.account_id == account.id), key=lambda r: r.month)[-6:]
    order = [int(r.month[:4]) * 12 + int(r.month[5:7]) for r in records]
    if len(records) != 6 or order != list(range(order[0], order[0] + 6)):
        raise HTTPException(422, "Six consecutive months of records are needed")
    born, today = date.fromisoformat(customer.dob), date.today()
    age = today.year - born.year - ((today.month, today.day) < (born.month, born.day))
    sex = (customer.gender or "").lower()
    return {  # sex and age are used only by ReTrace's bias check; no name, PAN, contact, income or employment
        "attributes": {"sex": sex if sex in ("female", "male", "non-binary") else "not stated",
                       "age": age if 18 <= age <= 120 else None},
        "credit": {"account_id": account_ref, "credit_limit": account.credit_limit, "records": [
            {"month": r.month, "status": r.repayment_status, "bill": r.bill, "paid": r.payment, "version": r.version}
            for r in records]}}


class ImportRequest(BaseModel):
    consent: bool


@staff.post("/customers/{cid}/import")
def import_customer(cid: str, body: ImportRequest, db: Session = Depends(getdb), u=Depends(roles("admin"))):
    """Creates the customer's case and its first scored, signed decisions. Safe to repeat."""
    customer = db.get(Customer, cid)
    if not customer:
        raise HTTPException(404, "Customer not found")
    if not body.consent:
        raise HTTPException(422, "Consent is required")
    api = retrace_client.client()
    link = db.get(RetraceLink, cid)
    if link and link.case_id:
        return {"customer_id": cid, "case_id": link.case_id, "created": False}
    fresh = link is None
    if fresh:
        accounts = db.query(Account).filter_by(customer_id=cid).all()
        if len(accounts) != 1:
            raise HTTPException(422, "The customer needs exactly one credit account")
        link = RetraceLink(customer_id=cid, account_id=accounts[0].id, account_ref=f"ac_{secrets.token_hex(8)}",
                           created_by=u.id, created_at=now())
        db.add(link)
        try:
            db.flush()  # takes the write lock, so no correction can slip in after the records are read
            link.import_body = json.dumps(import_body(db, customer, accounts[0], link.account_ref))
            db.add(Consent(customer_id=cid, purpose="ReTrace credit assessment", granted=1, created_at=now()))
            db.commit()
        except IntegrityError:  # another request is importing the same customer
            db.rollback()
            raise HTTPException(409, "An import of this customer is already running, try again") from None
    try:
        case_id = api.call("POST", "/cases", employee_actor(u), json=json.loads(link.import_body),
                           headers={"Idempotency-Key": f"import-{link.account_ref}"}).json()["case_id"]
    except RetraceError as e:
        # Nothing was stored there, so forget the attempt and let the records be fixed here. An earlier attempt
        # whose answer was lost may have been stored: only a refusal of the data itself settles that.
        if e.refused and (fresh or e.status in (400, 422)):
            db.query(RetraceLink).filter_by(customer_id=cid, case_id=None).delete()
            db.commit()
        raise
    link.case_id, link.import_body = case_id, None
    db.commit()
    log(db, u, "ReTrace case created", "customer", cid, case_id)
    return {"customer_id": cid, "case_id": case_id, "created": True}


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


@staff.post("/sync")
def sync_all(db: Session = Depends(getdb), u=Depends(roles("admin"))):
    links = db.query(RetraceLink).filter(RetraceLink.case_id.isnot(None)).all()
    out = [{"customer_id": link.customer_id, "status": try_sync(db, link)} for link in links]
    log(db, u, "ReTrace records synchronized", "integration", "retrace")
    return out


# ---------------------------------------------------------------- staff: reading and officer actions
@staff.get("/cases")
def cases(db: Session = Depends(getdb), u=Depends(roles(*READERS))):
    return [{"customer_id": x.customer_id, "case_id": x.case_id, "state": "linked" if x.case_id else "import pending",
             "records": "pending" if x.sync_pending else "synchronized", "created_at": x.created_at}
            for x in db.query(RetraceLink).order_by(RetraceLink.customer_id)]


@staff.get("/customers/{cid}/inbox")
def customer_inbox(cid: str, db: Session = Depends(getdb), u=Depends(roles(*READERS))):
    link = linked(db, cid)
    catch_up(db, link)
    log(db, u, "ReTrace decisions accessed", "customer", cid)
    return send("GET", f"/cases/{link.case_id}/inbox", employee_actor(u))


class DecideRequest(BaseModel):
    types: list[Literal["credit", "risk", "recs"]] = Field(min_length=1)


@staff.post("/customers/{cid}/decide")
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


@staff.get("/decisions/{decision_id}")
def decision(decision_id: str, db: Session = Depends(getdb), u=Depends(roles(*READERS))):
    log(db, u, "ReTrace decision accessed", "decision", decision_id)
    return send("GET", f"/statements/{safe(decision_id)}", employee_actor(u))


@staff.get("/decisions/{decision_id}/lineage/{term}")
def decision_lineage(decision_id: str, term: str, u=Depends(roles(*READERS))):
    return send("GET", f"/statements/{safe(decision_id)}/lineage/{safe(term)}", employee_actor(u))


class OfficerAction(BaseModel):
    action: Literal["confirm", "override", "tier_review"]
    reason: str = Field(min_length=3, max_length=500)
    outcome: Optional[str] = Field(None, max_length=100)


@staff.post("/decisions/{decision_id}/action")
def officer_action(decision_id: str, body: OfficerAction, db: Session = Depends(getdb), u=Depends(roles("officer"))):
    out = send("POST", f"/decisions/{safe(decision_id)}/officer-action", employee_actor(u), json=body.model_dump())
    log(db, u, "ReTrace officer action", "decision", decision_id, body.action)
    return out


@staff.get("/officer/queue")
def officer_queue(db: Session = Depends(getdb), u=Depends(roles(*READERS))):
    customers = {x.case_id: x.customer_id for x in db.query(RetraceLink)}
    rows = retrace_client.client().call("GET", "/officer/queue", employee_actor(u)).json()
    return [{**row, "customer_id": customers.get(row["case_id"])} for row in rows]


# ---------------------------------------------------------------- staff: blind dispute review
# A reviewer gets ReTrace's blind answers and nothing the portal knows about the customer.
@staff.get("/disputes")
def dispute_queue(u=Depends(roles("reviewer"))):
    return send("GET", "/contests", employee_actor(u))


@staff.get("/disputes/{dispute_id}/verification")
def verification(dispute_id: str, db: Session = Depends(getdb), u=Depends(roles("reviewer"))):
    log(db, u, "ReTrace dispute opened", "dispute", dispute_id)
    return send("GET", f"/contests/{safe(dispute_id)}/verification", employee_actor(u))


class Verdict(BaseModel):
    version: int = Field(description="The dispute version the reviewer was looking at.")
    verdict: Literal["accept", "reject", "request_evidence"]
    rationale: str = Field(min_length=3, max_length=500)
    confirmation_ref: Optional[str] = Field(None, max_length=80)


@staff.post("/disputes/{dispute_id}/verdict")
def verdict(dispute_id: str, body: Verdict, db: Session = Depends(getdb), u=Depends(roles("reviewer"))):
    out = send("POST", f"/contests/{safe(dispute_id)}/verdict", employee_actor(u),
               json=body.model_dump(exclude={"version"}), headers={"If-Match": str(body.version)})
    log(db, u, "ReTrace dispute verdict", "dispute", dispute_id, body.verdict)
    return out


@staff.get("/disputes/{dispute_id}/impact")
def impact(dispute_id: str, u=Depends(roles("reviewer"))):
    """ReTrace answers only between an accepting verdict and the commit."""
    return send("GET", f"/contests/{safe(dispute_id)}/impact", employee_actor(u))


class Commit(BaseModel):
    version: int


@staff.post("/disputes/{dispute_id}/commit")
def commit(dispute_id: str, body: Commit, db: Session = Depends(getdb), u=Depends(roles("reviewer"))):
    """ReTrace corrects the record and decides again; then the correction is copied into the bank's records."""
    api = retrace_client.client()
    case_id = api.call("GET", f"/contests/{safe(dispute_id)}", SYSTEM).json()["case_id"]
    link = db.query(RetraceLink).filter_by(case_id=case_id).first()
    if not link:
        raise HTTPException(404, "This dispute does not belong to a customer of this bank")
    link.sync_pending = 1  # before the commit: if the answer is lost, the correction is still copied later
    db.commit()
    done = api.call("POST", f"/contests/{dispute_id}/commit", employee_actor(u),
                    headers={"If-Match": str(body.version)}).json()
    log(db, u, "ReTrace correction committed", "dispute", dispute_id)
    state = try_sync(db, link, reason=f"ReTrace dispute {dispute_id}", employee_id=u.id)
    return {**done, "bank_records": state}


@staff.get("/disputes/{dispute_id}")
def dispute(dispute_id: str, u=Depends(roles(*READERS))):
    return send("GET", f"/contests/{safe(dispute_id)}", employee_actor(u))


@staff.get("/disputes/{dispute_id}/packet")
def packet(dispute_id: str, format: Literal["json", "print"] = "json", u=Depends(roles(*READERS))):
    return send("GET", f"/contests/{safe(dispute_id)}/packet", employee_actor(u), params={"format": format})


@staff.get("/compare")
def compare(old: str, new: str, u=Depends(roles("reviewer", *READERS))):
    """A reviewer gets this only for decisions that followed from their own verdict (ReTrace checks)."""
    return send("GET", "/compare", employee_actor(u), params={"old": old, "new": new})


@staff.get("/verify/{code}")
def verify(code: str, u=Depends(roles(*READERS))):
    return send("GET", f"/verify/{safe(code)}", employee_actor(u))


# ---------------------------------------------------------------- customer: only their own case
@person.get("/inbox")
def my_inbox(db: Session = Depends(getdb), link=Depends(customer_link)):
    catch_up(db, link)
    return send("GET", f"/cases/{link.case_id}/inbox", as_customer(link))


@person.get("/decisions/{decision_id}")
def my_decision(decision_id: str, link=Depends(customer_link)):
    return send("GET", f"/statements/{safe(decision_id)}", as_customer(link))


@person.get("/decisions/{decision_id}/lineage/{term}")
def my_lineage(decision_id: str, term: str, link=Depends(customer_link)):
    return send("GET", f"/statements/{safe(decision_id)}/lineage/{safe(term)}", as_customer(link))


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Claim(Strict):
    field: Literal["status", "bill", "paid"]
    value: Union[int, float]


class DisputeCreate(Strict):
    """Targets come from the decision statement (contest.paths and your_data.records)."""
    request_id: str = Field(pattern=r"^[A-Za-z0-9_-]{8,80}$", description="New for each dispute; repeat it to retry.")
    decision_id: str
    type: Literal["record_dispute", "tier_review"]
    target_id: str
    target_version: int
    claim: Optional[Claim] = None
    evidence_refs: list[Annotated[str, Field(min_length=3, max_length=80)]] = Field([], max_length=10)
    from_alert_id: Optional[str] = None


@person.post("/disputes")
def open_dispute(body: DisputeCreate, db: Session = Depends(getdb), link=Depends(customer_link)):
    out = send("POST", "/contests", as_customer(link), json=body.model_dump(exclude={"request_id"}),
               headers={"Idempotency-Key": body.request_id})
    db.add(Audit(employee_id=None, action="ReTrace dispute submitted", entity="customer", entity_id=link.customer_id,
                 details=body.type, created_at=now()))
    db.commit()
    return out


@person.get("/disputes/{dispute_id}")
def my_dispute(dispute_id: str, link=Depends(customer_link)):
    return send("GET", f"/contests/{safe(dispute_id)}", as_customer(link))


class EvidenceAdd(Strict):
    reference: str = Field(min_length=3, max_length=80)


@person.post("/disputes/{dispute_id}/evidence")
def add_evidence(dispute_id: str, body: EvidenceAdd, link=Depends(customer_link)):
    return send("POST", f"/contests/{safe(dispute_id)}/evidence", as_customer(link), json=body.model_dump())


@person.post("/disputes/{dispute_id}/preview")
def preview(dispute_id: str, link=Depends(customer_link)):
    return send("POST", f"/contests/{safe(dispute_id)}/preview", as_customer(link))


@person.get("/disputes/{dispute_id}/packet")
def my_packet(dispute_id: str, format: Literal["json", "print"] = "json", link=Depends(customer_link)):
    return send("GET", f"/contests/{safe(dispute_id)}/packet", as_customer(link), params={"format": format})


@person.get("/compare")
def my_compare(old: str, new: str, link=Depends(customer_link)):
    return send("GET", "/compare", as_customer(link), params={"old": old, "new": new})


@person.get("/verify/{code}")
def my_verify(code: str, link=Depends(customer_link)):
    r = retrace_client.client().call("GET", f"/verify/{safe(code)}", as_customer(link))
    if r.json()["cdr"]["body"]["case_id"] != link.case_id:
        raise HTTPException(404, "Not found")
    return Response(r.content, media_type="application/json")

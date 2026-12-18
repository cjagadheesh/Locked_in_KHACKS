from core import security
from backend import document_security
"""Application history and private originals with structured blind evidence extracts."""
import base64
import hashlib
import json
import secrets
from typing import Literal
from fastapi import Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field, ValidationError, ConfigDict
from sqlalchemy import Column, Integer, String, Text, LargeBinary, ForeignKey
from sqlalchemy.orm import Session
from backend.main import app, Base, engine, getdb, roles, now, Audit, CreditApplication
from backend.customer_portal import customer_auth, ApplicationChallenge

class Event(Base):
    __tablename__='application_events'
    id=Column(Integer,primary_key=True)
    application_id=Column(Integer,ForeignKey('credit_applications.id'),nullable=False,index=True)
    label=Column(String,nullable=False)
    status=Column(String,nullable=False)
    at=Column(String,nullable=False)

class Document(Base):
    __tablename__='casework_documents'
    id=Column(String,primary_key=True)
    customer_id=Column(String,nullable=False,index=True)
    application_id=Column(Integer,ForeignKey('credit_applications.id'))
    dispute_id=Column(String,index=True)
    challenge_id=Column(Integer,ForeignKey('application_challenges.id'))
    content=Column(LargeBinary,nullable=False)
    mime=Column(String,nullable=False)
    digest=Column(String,nullable=False)
    state=Column(String,nullable=False,default='Awaiting preparation')
    extract=Column(Text)
    prepared_by=Column(Integer)
    version=Column(Integer,nullable=False,default=1)
    created_at=Column(String,nullable=False)

class Participation(Base):
    __tablename__='blind_review_participation'
    id=Column(Integer,primary_key=True)
    employee_id=Column(Integer,nullable=False,index=True)
    customer_id=Column(String,nullable=False,index=True)
    task=Column(String,nullable=False)
    rationale=Column(Text,nullable=False)
    created_at=Column(String,nullable=False)

Base.metadata.create_all(engine)

def event(db, application_id, label, status):
    db.add(Event(application_id=application_id,label=label,status=status,at=now()))

def conflict(db,u,cid,task,allow_prior_loan_reviews=False):
    from backend.loan_assessment import Assessment
    prior_reviews=db.query(Participation).filter(Participation.employee_id==u.id,Participation.customer_id==cid,Participation.task!=task)
    if allow_prior_loan_reviews:
        # Loan review responses never disclose identity or AI outputs, including
        # after a verdict. A past blind loan review alone is not an exposure.
        blind_loans=db.query(Assessment.review_id).join(CreditApplication,Assessment.application_id==CreditApplication.id).filter(
            CreditApplication.customer_id==cid,Assessment.stage=='Complete')
        prior_reviews=prior_reviews.filter(Participation.task.notin_(blind_loans))
    prior=prior_reviews.first()
    prepared=db.query(Document).filter_by(customer_id=cid,prepared_by=u.id).first()
    exposed=db.query(Audit).filter(Audit.employee_id==u.id,Audit.entity=='customer',Audit.entity_id.in_([cid,'']),Audit.action.in_(['Customer accessed','Customer directory accessed','Credit model input accessed','Financial record corrected','ReTrace decision accessed','ReTrace decisions accessed','ReTrace assessment requested','Account application accessed','Account application created','Customer challenge updated'])).first()
    created=db.query(CreditApplication).filter_by(customer_id=cid,created_by=u.id).first()
    decision_ids=[json.loads(a.result_json).get('decision_id') for a in db.query(Assessment).join(CreditApplication,Assessment.application_id==CreditApplication.id).filter(CreditApplication.customer_id==cid) if a.result_json]
    decision_exposure=db.query(Audit).filter(Audit.employee_id==u.id,Audit.entity=='decision',Audit.entity_id.in_(decision_ids),Audit.action.in_(['ReTrace decision accessed','ReTrace officer action'])).first() if decision_ids else None
    directory=db.query(Audit).filter(Audit.employee_id==u.id,Audit.action.in_(['Credit accounts accessed','Customer challenges accessed','Credit applications accessed','Financial records accessed','ReTrace cases accessed']),Audit.entity_id.in_(['',cid,'None'])).first()
    return bool(prior or prepared or exposed or created or decision_exposure or directory)

def independent(db,u,cid,task,allow_prior_loan_reviews=False):
    if conflict(db,u,cid,task,allow_prior_loan_reviews=allow_prior_loan_reviews): raise HTTPException(403,'This case requires another independent reviewer')

def participation(db,u,cid,task,rationale):
    db.add(Participation(employee_id=u.id,customer_id=cid,task=task,rationale=rationale,created_at=now()))

def timeline(db,a):
    rows=db.query(Event).filter_by(application_id=a.id).order_by(Event.id).all()
    events=[{'label':r.label,'status':r.status,'at':r.at} for r in rows]
    if not any(r['label']=='Application submitted' for r in events):
        events.insert(0,{'label':'Application submitted','status':'Submitted','at':a.application_date})
    return {'application_id':a.id,'status':a.status,'events':events,'challenges':[{'id':c.id,'status':c.status,'explanation':c.explanation} for c in db.query(ApplicationChallenge).filter_by(application_id=a.id)]}

@app.get('/api/customer-portal/applications/{aid}/timeline')
def customer_timeline(aid:int,db:Session=Depends(getdb),c=Depends(customer_auth)):
    a=db.get(CreditApplication,aid)
    if not a or a.customer_id!=c.id: raise HTTPException(404,'Application not found')
    return timeline(db,a)

@app.get('/api/credit-applications/{aid}/timeline')
def staff_timeline(aid:int,db:Session=Depends(getdb),u=Depends(roles('admin','officer','auditor'))):
    a=db.get(CreditApplication,aid)
    if not a: raise HTTPException(404,'Application not found')
    db.add(Audit(employee_id=u.id,action='Customer accessed',entity='customer',entity_id=a.customer_id,details='Application timeline',created_at=now()));db.commit()
    return timeline(db,a)

class Upload(BaseModel):
    model_config=ConfigDict(extra='forbid')
    application_id:int|None=None
    challenge_id:int|None=None
    dispute_id:str|None=Field(None,max_length=100)
    content_base64:str

def owned_target(db,c,body):
    if bool(body.dispute_id)==bool(body.challenge_id): raise HTTPException(422,'Choose one dispute or application challenge')
    if body.challenge_id:
        ch=db.get(ApplicationChallenge,body.challenge_id)
        if not ch or ch.customer_id!=c.id: raise HTTPException(404,'Challenge not found')
        if body.application_id not in (None,ch.application_id): raise HTTPException(422,'Application mismatch')
        body.application_id=ch.application_id
    else:
        from backend.retrace import RetraceLink, SYSTEM, safe
        from backend.retrace_client import client
        link=db.get(RetraceLink,c.id)
        contest=client().call('GET','/contests/'+safe(body.dispute_id),SYSTEM).json()
        if not link or contest['case_id']!=link.case_id: raise HTTPException(404,'Dispute not found')
        if contest['status'] not in ('Submitted','UnderReview','NeedsEvidence'): raise HTTPException(409,'Dispute is closed')
        if body.application_id:
            a=db.get(CreditApplication,body.application_id)
            if not a or a.customer_id!=c.id: raise HTTPException(404,'Application not found')

@app.post('/api/customer-portal/evidence',openapi_extra={'requestBody':{'required':True,'content':{'application/json':{'schema':Upload.model_json_schema()}}}})
async def upload(request:Request,db:Session=Depends(getdb),c=Depends(customer_auth)):
    raw=bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw)>1450000: raise HTTPException(413,'Maximum attachment size is 1 MB')
    try:
        body=Upload.model_validate_json(bytes(raw))
        data=base64.b64decode(body.content_base64,validate=True)
    except (ValueError,ValidationError): raise HTTPException(422,'Invalid attachment')
    if not data or len(data)>1048576: raise HTTPException(413,'Attach a file up to 1 MB')
    mime=document_security.inspect(data)
    scanned=document_security.scan(data)
    owned_target(db,c,body)
    query=db.query(Document).filter_by(customer_id=c.id,challenge_id=body.challenge_id,dispute_id=body.dispute_id)
    if query.count()>=5: raise HTTPException(409,'Maximum five attachments per request')
    doc=Document(id='ED-'+secrets.token_hex(12),customer_id=c.id,application_id=body.application_id,challenge_id=body.challenge_id,dispute_id=body.dispute_id,content=security.encrypt(data),mime=mime,state='Security rejected' if scanned=='malicious' else 'Quarantined' if scanned=='unavailable' else 'Awaiting preparation',digest=hashlib.sha256(data).hexdigest(),created_at=now())
    # Register only an opaque reference upstream, never the private original or its content.
    if doc.dispute_id:
        from backend.retrace import RetraceLink, as_customer
        from backend.retrace_client import client
        link=db.get(RetraceLink,c.id)
        client().call('POST','/contests/'+doc.dispute_id+'/evidence',as_customer(link),json={'reference':doc.id})
    db.add(doc)
    document_security.register_check(doc.id,data,scanned)
    db.add(Audit(action='Evidence uploaded',entity='customer',entity_id=c.id,details=doc.id,created_at=now()))
    if doc.application_id: event(db,doc.application_id,'Supporting evidence received',doc.state)
    db.commit()
    return metadata(doc)

def metadata(d):
    return {'id':d.id,'application_id':d.application_id,'challenge_id':d.challenge_id,'dispute_id':d.dispute_id,'state':d.state,'scan_status':document_security.scan_status(d.id),'sha256':d.digest,'version':d.version,'created_at':d.created_at,'extract':json.loads(d.extract) if d.extract else None}

@app.get('/api/customer-portal/evidence')
def own_documents(challenge_id:int|None=None,dispute_id:str|None=None,db:Session=Depends(getdb),c=Depends(customer_auth)):
    return [metadata(d) for d in db.query(Document).filter_by(customer_id=c.id,challenge_id=challenge_id,dispute_id=dispute_id)]

@app.get('/api/evidence')
def documents(db:Session=Depends(getdb),u=Depends(roles('admin','officer','auditor'))):
    return [metadata(d) for d in db.query(Document).order_by(Document.created_at.desc())]

@app.get('/api/evidence/{did}/original')
def original(did:str,db:Session=Depends(getdb),u=Depends(roles('admin','officer'))):
    d=db.get(Document,did)
    if not d: raise HTTPException(404,'Attachment not found')
    # Viewing an original is itself a conflict for later blind review.
    db.add(Audit(employee_id=u.id,action='Customer accessed',entity='customer',entity_id=d.customer_id,details='Evidence original '+did,created_at=now()));db.commit()
    original=document_security.checked(d)
    return Response(original,media_type=d.mime,headers={'Content-Disposition':'attachment; filename="evidence-original"','X-Content-Type-Options':'nosniff','Cache-Control':'no-store'})

class Extract(BaseModel):
    model_config=ConfigDict(extra='forbid',allow_inf_nan=False)
    version:int
    month:str=Field(pattern=r'^\d{4}-(0[1-9]|1[0-2])$')
    field:Literal['status','bill','paid']
    value:float
    kind:Literal['Bank statement','Payment receipt','Account record']

@app.put('/api/evidence/{did}/extract')
def prepare(did:str,body:Extract,db:Session=Depends(getdb),u=Depends(roles('admin','officer'))):
    d=db.get(Document,did)
    if not d: raise HTTPException(404,'Attachment not found')
    document_security.checked(d)
    if body.field=='status' and (body.value!=int(body.value) or not -2<=body.value<=9): raise HTTPException(422,'Invalid repayment status')
    if body.field=='paid' and body.value<0: raise HTTPException(422,'Invalid payment')
    if d.state=='Ready': raise HTTPException(409,'Prepared evidence is immutable; attach a replacement')
    if d.version!=body.version: raise HTTPException(409,'Evidence has changed; reload it')
    if d.dispute_id:
        from backend.retrace import RetraceLink, as_customer
        from backend.retrace_client import client
        link=db.get(RetraceLink,d.customer_id)
        if not link: raise HTTPException(409,'ReTrace link unavailable')
        # New evidence content invalidates any verdict based on the previous contest version.
        client().call('POST','/contests/'+d.dispute_id+'/evidence',as_customer(link),json={'reference':'ready-'+d.id})
    changed=db.query(Document).filter_by(id=did,version=body.version,state='Awaiting preparation').update({'extract':json.dumps(body.model_dump(exclude={'version'})),'prepared_by':u.id,'state':'Ready','version':body.version+1})
    if not changed: raise HTTPException(409,'Evidence has changed; reload it')
    db.add(Audit(employee_id=u.id,action='Evidence extract prepared',entity='customer',entity_id=d.customer_id,details=did,created_at=now()));db.commit()
    return metadata(db.get(Document,did))


@app.post('/api/evidence/{did}/scan')
def rescan(did:str,db:Session=Depends(getdb),u=Depends(roles('admin','officer'))):
    d=db.get(Document,did)
    if not d: raise HTTPException(404,'Attachment not found')
    raw=security.decrypt(d.content)
    if hashlib.sha256(raw).hexdigest()!=d.digest:raise HTTPException(409,'Evidence integrity check failed')
    document_security.inspect(raw);result=document_security.scan(raw)
    document_security.register_check(did,raw,result)
    d.state='Security rejected' if result=='malicious' else 'Quarantined' if result=='unavailable' else 'Ready' if d.extract else 'Awaiting preparation'
    d.version+=1;db.commit()
    return metadata(d)

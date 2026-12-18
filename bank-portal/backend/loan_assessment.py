"""Automatic loan assessment with a separate, identity-blind human review queue."""
import json
import secrets
from datetime import date
from typing import Literal

from fastapi import BackgroundTasks, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import Column, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Session

from backend.main import (Account, Audit, Base, CreditApplication, Customer, DecisionReason, Employee,
                          SessionLocal, app, engine, getdb, latest, now, roles)
from backend import retrace_client
from backend.retrace_client import Actor


class Assessment(Base):
    __tablename__='loan_consensus_assessments'
    application_id=Column(Integer,ForeignKey('credit_applications.id'),primary_key=True)
    review_id=Column(String,unique=True,nullable=False)
    stage=Column(String,nullable=False)
    input_json=Column(Text)
    result_json=Column(Text)
    message=Column(Text,nullable=False)
    updated_at=Column(String,nullable=False)
    version=Column(Integer,nullable=False,default=1)


class AssessmentHistory(Base):
    __tablename__='loan_assessment_history'
    application_id=Column(Integer,ForeignKey('credit_applications.id'),primary_key=True)
    version=Column(Integer,primary_key=True)
    review_id=Column(String,nullable=False)
    application_status=Column(String,nullable=False)
    stage=Column(String,nullable=False)
    input_json=Column(Text)
    result_json=Column(Text)
    reason=Column(Text,nullable=False)
    recorded_at=Column(String,nullable=False)


Base.metadata.create_all(engine)
BANK=Actor('mintzs-loan-assessment','admin')


def summary(db,application_id):
    row=db.get(Assessment,application_id)
    if not row: return None
    result=json.loads(row.result_json) if row.result_json else {}
    application=db.get(CreditApplication,application_id)
    final_outcome={'Approved':'approved','Rejected':'rejected','Under human review':'review'}.get(application.status,result.get('outcome'))
    return {'stage':row.stage,'message':row.message,'decision_id':result.get('decision_id'),
            'outcome':final_outcome,'final_status':application.status,'updated_at':row.updated_at}


@app.get('/api/model-demonstration/applications')
def demonstration_applications(db:Session=Depends(getdb),u=Depends(roles('admin','officer'))):
    return [{'application_id':a.id,'reference':'CR-'+str(a.id).zfill(4),
             'customer_id':a.customer_id,'status':a.status,'assessment_stage':r.stage,
             'updated_at':r.updated_at,'decision_id':json.loads(r.result_json).get('decision_id') if r.result_json else None}
            for a,r in db.query(CreditApplication,Assessment).join(Assessment,Assessment.application_id==CreditApplication.id)
            .order_by(CreditApplication.id.desc()).limit(100)]


@app.get('/api/model-demonstration/applications/{application_id}')
def demonstration_snapshot(application_id:int,db:Session=Depends(getdb),u=Depends(roles('admin','officer'))):
    a=db.get(CreditApplication,application_id);r=db.get(Assessment,application_id)
    if not a or not r:raise HTTPException(404,'Assessed application not found')
    if not r.result_json:raise HTTPException(409,'Application assessment is still pending; refresh shortly')
    result=json.loads(r.result_json)
    snapshot=retrace_client.client().call('GET','/statements/'+result['decision_id']+'/computation',
        Actor('employee:'+str(u.id),u.role)).json()
    db.add(Audit(employee_id=u.id,action='Customer accessed',entity='customer',entity_id=a.customer_id,
        details='Model demonstration '+r.review_id,created_at=now()));db.commit()
    return {'application':{'application_id':a.id,'reference':'CR-'+str(a.id).zfill(4),
            'customer_id':a.customer_id,'status':a.status,'assessment_stage':r.stage,'updated_at':r.updated_at},
            'assessment':result,'snapshot':snapshot}


def enqueue(db,application):
    row=Assessment(application_id=application.id,review_id='LR-'+secrets.token_hex(8),stage='Queued',
                   message='ReTrace is assessing your application.',updated_at=now())
    from backend.casework import event
    event(db,application.id,'Application submitted','Submitted')
    event(db,application.id,'AI assessment queued','Awaiting AI assessment')
    application.status='Awaiting AI assessment';db.add(row);db.commit()


def archive(db,application,row,reason):
    db.add(AssessmentHistory(application_id=application.id,version=row.version,review_id=row.review_id,
        application_status=application.status,stage=row.stage,input_json=row.input_json,
        result_json=row.result_json,reason=reason,recorded_at=now()))


def resolve_challenges(db,application):
    from backend.customer_portal import ApplicationChallenge
    from backend.casework import event
    for challenge in db.query(ApplicationChallenge).filter(ApplicationChallenge.application_id==application.id,
            ApplicationChallenge.status.in_(['Submitted','Under review'])):
        challenge.status='Resolved'
        event(db,application.id,'Application challenge resolved',application.status)


def reconsider(db,application):
    """A customer challenge requests a blind verdict, never a record edit."""
    row=db.get(Assessment,application.id)
    if not row or not row.result_json or row.stage!='Complete':
        raise HTTPException(409,'A completed loan assessment is required for reconsideration')
    result=json.loads(row.result_json)
    statement=retrace_client.client().call('GET','/statements/'+result['decision_id'],BANK).json()
    archive(db,application,row,'Customer requested reconsideration')
    row.input_json=json.dumps({'credit':{'credit_limit':statement['your_data']['credit_limit'],
        'records':[{k:r[k] for k in ('month','status','bill','paid','version')} for r in statement['your_data']['records']]}})
    row.version+=1;row.stage='Human review';row.updated_at=now()
    row.message='Your application challenge is awaiting an independent reviewer.'
    application.status='Under human review'
    from backend.casework import event
    event(db,application.id,'Independent reconsideration requested',application.status)


def reassess_after_correction(db,customer_id):
    """Reopen affected rejections/reviews only after verified ReTrace record versions arrive."""
    from backend.casework import event
    applications=db.query(CreditApplication).filter(CreditApplication.customer_id==customer_id,
        CreditApplication.status.in_(['Rejected','Under human review'])).all()
    queued=[]
    for application in applications:
        row=db.get(Assessment,application.id)
        if not row or not row.result_json or not row.input_json:continue
        old={r['month']:r for r in json.loads(row.input_json)['credit']['records']}
        corrected=[r for r in latest(db) if r.customer_id==customer_id and r.month in old and
            r.source=='ReTrace dispute' and r.version>old[r.month]['version']]
        if not corrected:continue
        payload=build_input(db,application)
        archive(db,application,row,'Verified financial record correction')
        row.version+=1;row.stage='Queued';row.result_json=None;row.input_json=json.dumps(payload)
        row.message='Your corrected records are being reassessed.';row.updated_at=now()
        application.status='Awaiting AI assessment'
        event(db,application.id,'Verified record correction received','Corrected')
        event(db,application.id,'AI reassessment queued',application.status)
        queued.append(application.id)
    db.commit()
    for application_id in queued:process(application_id)


def build_input(db,application):
    customer=db.get(Customer,application.customer_id)
    accounts=db.query(Account).filter_by(customer_id=customer.id).all()
    if len(accounts)!=1: raise ValueError('One credit account is required')
    account=accounts[0]
    rows=sorted((r for r in latest(db) if r.account_id==account.id),key=lambda r:r.month)[-6:]
    months=[int(r.month[:4])*12+int(r.month[5:7]) for r in rows]
    if len(rows)!=6 or months!=list(range(months[0],months[0]+6)):
        raise ValueError('Six consecutive financial records are required')
    born=date.fromisoformat(customer.dob);today=date.today()
    age=today.year-born.year-((today.month,today.day)<(born.month,born.day))
    return {'attributes':{'age':age if 18<=age<=120 else None,
        'sex':customer.gender.lower() if customer.gender.lower() in ('female','male','non-binary') else 'not stated'},
        'credit':{'credit_limit':account.credit_limit,'records':[{'month':r.month,'status':r.repayment_status,
            'bill':r.bill,'paid':r.payment,'version':r.version} for r in rows]}}


def ensure_case(db,application,payload):
    from backend.retrace import RetraceLink
    link=db.get(RetraceLink,application.customer_id)
    if link and link.case_id: return link.case_id
    if not link:
        account=db.query(Account).filter_by(customer_id=application.customer_id).one()
        owner=db.query(Employee).filter_by(role='admin').first()
        link=RetraceLink(customer_id=application.customer_id,account_id=account.id,
            account_ref='ac_'+secrets.token_hex(8),created_by=owner.id,created_at=now())
        db.add(link);db.flush()
        link.import_body=json.dumps({'attributes':payload['attributes'],
            'credit':{**payload['credit'],'account_id':link.account_ref}})
        db.commit()
    imported=retrace_client.client().call('POST','/cases',BANK,json=json.loads(link.import_body),
        headers={'Idempotency-Key':'import-'+link.account_ref}).json()
    link.case_id=imported['case_id'];link.import_body=None;db.commit()
    return link.case_id


def process(application_id):
    with SessionLocal() as db:
        row=db.get(Assessment,application_id);application=db.get(CreditApplication,application_id)
        if not row or row.result_json: return
        claimed=db.query(Assessment).filter(Assessment.application_id==application_id,
            Assessment.stage.in_(['Queued','Unavailable'])).update({'stage':'Assessing','updated_at':now()})
        db.commit()
        if not claimed: return
        from backend.casework import event
        event(db,application_id,'AI assessment started','Assessing');db.commit()
        try:
            payload=build_input(db,application)
            # No identity, contact data or free-text loan purpose leaves the bank.
            if not row.input_json: row.input_json=json.dumps(payload);db.commit()
            case_id=ensure_case(db,application,json.loads(row.input_json))
            result=retrace_client.client().call('POST',f'/cases/{case_id}/loan-assessment',BANK,
                json={'request_id':row.review_id if row.version==1 else row.review_id+'-v'+str(row.version)}).json()
            statuses={'approved':'Approved','rejected':'Rejected','review':'Under human review'}
            status=statuses[result['outcome']]
            # Reviewers see the exact financial records used by this signed assessment, not changing live data.
            if result['outcome']=='review':
                statement=retrace_client.client().call('GET','/statements/'+result['decision_id'],BANK).json()
                row.input_json=json.dumps({'credit':{'credit_limit':statement['your_data']['credit_limit'],
                    'records':[{k:r[k] for k in ('month','status','bill','paid','version')} for r in statement['your_data']['records']]}})
            row.result_json=json.dumps(result);row.stage='Human review' if status=='Under human review' else 'Complete'
            row.message=result['reason'];row.updated_at=now();application.status=status
            event(db,application_id,'Independent review required' if status=='Under human review' else 'Final decision',status)
            if status in ('Approved','Rejected'):
                db.add(DecisionReason(application_id=application.id,status=status,reason=result['reason'],created_at=now()))
                resolve_challenges(db,application)
            db.add(Audit(action='ReTrace loan assessment',entity='application',entity_id=str(application.id),
                details=result['outcome'],created_at=now()));db.commit()
        except Exception:
            db.rollback();row=db.get(Assessment,application_id)
            row.stage='Unavailable';row.message='Assessment is temporarily unavailable. The bank can retry it.'
            row.updated_at=now();event(db,application_id,'Assessment needs retry','Unavailable');db.commit()


@app.on_event('startup')
def recover_interrupted_assessments():
    with SessionLocal() as db:
        db.query(Assessment).filter_by(stage='Assessing').update({'stage':'Unavailable',
            'message':'Assessment was interrupted. The bank can retry it.','updated_at':now()});db.commit()


@app.post('/api/credit-applications/{application_id}/assessment/retry')
def retry(application_id:int,tasks:BackgroundTasks,db:Session=Depends(getdb),u=Depends(roles('admin','officer'))):
    application=db.get(CreditApplication,application_id)
    if not application: raise HTTPException(404,'Application not found')
    row=db.get(Assessment,application_id)
    if not row: enqueue(db,application);row=db.get(Assessment,application_id)
    if row.stage not in ('Queued','Unavailable'): raise HTTPException(409,'Assessment already running or completed')
    tasks.add_task(process,application_id)
    return summary(db,application_id)


def review_row(db,review_id):
    row=db.query(Assessment).filter_by(review_id=review_id,stage='Human review').first()
    if not row: raise HTTPException(404,'Open review not found')
    return row


class ReviewQueueItem(BaseModel):
    review_id: str
    status: str
    version: int


class ReviewRecord(BaseModel):
    month: str
    status: int
    bill: float
    paid: float


class ReviewEvidence(BaseModel):
    review_id: str
    version: int
    amount: float
    tenure_months: int
    credit_limit: float
    records: list[ReviewRecord]


@app.get('/api/loan-reviews',response_model=list[ReviewQueueItem])
def queue(db:Session=Depends(getdb),u=Depends(roles('reviewer'))):
    # Deliberately no application id, customer id, model outcome, scores, timing or free text.
    from backend.casework import conflict
    return [{'review_id':r.review_id,'status':'Awaiting review','version':r.version} for r in db.query(Assessment).filter_by(stage='Human review') if not conflict(db,u,db.get(CreditApplication,r.application_id).customer_id,r.review_id,allow_prior_loan_reviews=True)]


@app.get('/api/loan-reviews/{review_id}',response_model=ReviewEvidence)
def evidence(review_id:str,db:Session=Depends(getdb),u=Depends(roles('reviewer'))):
    row=review_row(db,review_id);application=db.get(CreditApplication,row.application_id)
    from backend.casework import independent
    independent(db,u,application.customer_id,review_id,allow_prior_loan_reviews=True)
    snapshot=json.loads(row.input_json)['credit']
    from backend.casework import event, Event
    if not db.query(Event).filter_by(application_id=application.id,label='Independent review started').first():
        event(db,application.id,'Independent review started','Under human review')
    db.add(Audit(employee_id=u.id,action='Blind loan review opened',entity='loan_review',entity_id=review_id,created_at=now()));db.commit()
    return {'review_id':review_id,'version':row.version,'amount':application.amount,'tenure_months':application.tenure,
        'credit_limit':snapshot['credit_limit'],
        'records':[{key:r[key] for key in ('month','status','bill','paid')} for r in snapshot['records']]}


class Verdict(BaseModel):
    outcome:Literal['Approved','Rejected']
    reason:str=Field(min_length=5,max_length=500)
    version:int


@app.post('/api/loan-reviews/{review_id}/verdict')
def verdict(review_id:str,body:Verdict,db:Session=Depends(getdb),u=Depends(roles('reviewer'))):
    if len(body.reason.strip())<5: raise HTTPException(422,'A reason of at least five non-whitespace characters is required')
    row=review_row(db,review_id)
    from backend.casework import independent, participation, event
    application=db.get(CreditApplication,row.application_id)
    independent(db,u,application.customer_id,review_id,allow_prior_loan_reviews=True)
    participation(db,u,application.customer_id,review_id,body.reason.strip())
    event(db,application.id,'Independent reviewer decision',body.outcome)
    changed=db.query(Assessment).filter_by(application_id=row.application_id,stage='Human review',version=body.version).update({
        'stage':'Complete','message':body.reason.strip(),'version':body.version+1,'updated_at':now()})
    if not changed: db.rollback();raise HTTPException(409,'Another reviewer has already updated this review')
    application=db.get(CreditApplication,row.application_id);application.status=body.outcome
    resolve_challenges(db,application)
    db.add(DecisionReason(application_id=application.id,status=body.outcome,reason=body.reason.strip(),created_at=now()))
    db.add(Audit(employee_id=u.id,action='Blind loan verdict',entity='loan_review',entity_id=review_id,
        details=body.outcome,created_at=now()));db.commit()
    return {'review_id':review_id,'status':'Complete','outcome':body.outcome}

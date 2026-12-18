from core import security
from backend.security_controls import fingerprint,mfa,DUMMY_HASH
"""Customer-facing routes for the fictional Mintzs demonstration."""
import hashlib
import secrets
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
from time import monotonic

import bcrypt
from fastapi import APIRouter, Depends, HTTPException, Request, Response, BackgroundTasks
from pydantic import BaseModel, Field
from sqlalchemy import Column, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Session

from backend.main import (Base, Customer, Account, CreditRecord, CreditApplication,
                          Consent, Audit, DecisionReason, SessionLocal, engine, getdb, now, latest, serialize, roles)

router = APIRouter(prefix='/api/customer-portal', tags=['Customer portal'])

class CustomerCredential(Base):
 __tablename__ = 'customer_credentials'
 customer_id = Column(String, ForeignKey('customers.id'), primary_key=True)
 password_hash = Column(String, nullable=False)

class CustomerSession(Base):
 __tablename__ = 'customer_sessions'
 token_hash = Column(String, primary_key=True)
 customer_id = Column(String, ForeignKey('customers.id'), nullable=False, index=True)
 expires = Column(String, nullable=False)

class ApplicationChallenge(Base):
 __tablename__ = 'application_challenges'
 id=Column(Integer,primary_key=True); customer_id=Column(String,ForeignKey('customers.id'),nullable=False,index=True); application_id=Column(Integer,ForeignKey('credit_applications.id'),nullable=False,index=True); explanation=Column(Text,nullable=False); status=Column(String,nullable=False); created_at=Column(String,nullable=False)

class CustomerDispute(Base):
 __tablename__ = 'customer_disputes'
 id = Column(Integer, primary_key=True)
 customer_id = Column(String, ForeignKey('customers.id'), nullable=False, index=True)
 record_id = Column(Integer, ForeignKey('credit_records.id'), nullable=False)
 explanation = Column(Text, nullable=False)
 status = Column(String, nullable=False)
 created_at = Column(String, nullable=False)

Base.metadata.create_all(engine)
def seed_demo_credentials():
 if security.production():return
 db = SessionLocal()
 # Hash once, but retain separate per-customer credential rows for the demo.
 customers = db.query(Customer).all()
 missing = [c for c in customers if not db.get(CustomerCredential, c.id)]
 if missing:
  password_hash = bcrypt.hashpw(b'MintzsCustomer123!', bcrypt.gensalt()).decode()
  db.add_all([CustomerCredential(customer_id=c.id,password_hash=password_hash) for c in missing])
  db.commit()
 db.close()
seed_demo_credentials()

def audit(db, customer_id, action, details=''):
 db.add(Audit(employee_id=None, action=action, entity='customer', entity_id=customer_id, details=details, created_at=now()))
 db.commit()

def customer_auth(request:Request, db:Session=Depends(getdb)):
 token=request.cookies.get('mintzs_customer_session','')
 session=db.get(CustomerSession,hashlib.sha256(token.encode()).hexdigest())
 if not session or session.expires < now(): raise HTTPException(401,'Please sign in')
 customer=db.get(Customer,session.customer_id)
 credential=db.get(CustomerCredential,session.customer_id)
 if not customer or not credential or not security.check_session(session.token_hash,'customer:'+customer.id,fingerprint(credential)): raise HTTPException(401,'Please sign in again')
 request.state.security_subject='customer:'+customer.id
 return customer

@router.get('/personas')
def demo_personas(db:Session=Depends(getdb)):
 # This selector is only for the shared-credential fictional demo.
 if security.production():return []
 return [{'id':c.id} for c in db.query(Customer).order_by(Customer.id).all()]

class CustomerLogin(BaseModel):
 username:str=Field(min_length=1,max_length=32)
 customer_id:str=Field(default='',max_length=32)
 otp:str=Field(default='',max_length=6)
 password:str=Field(min_length=1,max_length=72)

attempts=defaultdict(deque)
@router.post('/login')
def login(body:CustomerLogin, request:Request, response:Response, db:Session=Depends(getdb)):
 if not security.allow('customer-login:'+body.username.lower()+(':'+body.customer_id.upper() if not security.production() else ''),10,300):raise HTTPException(429,'Too many login attempts; try again later')
 resolved=body.customer_id.upper() if not security.production() and body.username.lower()=='customer' else None
 if resolved is None:
  with security.connection() as c:
   identity=c.execute('SELECT subject FROM accounts WHERE username=? AND active=1',(body.username.lower(),)).fetchone()
  resolved=identity['subject'][9:] if identity and identity['subject'].startswith('customer:') else ''
 key=(request.client.host if request.client else 'unknown',resolved); attempts_for_key=attempts[key]; cutoff=monotonic()-300
 while attempts_for_key and attempts_for_key[0]<cutoff: attempts_for_key.popleft()
 if len(attempts_for_key)>=5: raise HTTPException(429,'Too many attempts. Please try again later.')
 credential=db.get(CustomerCredential,resolved)
 valid=len(body.password.encode())<=72 and bcrypt.checkpw(body.password.encode(),(credential.password_hash if credential else DUMMY_HASH).encode())
 if not credential or not valid:
  attempts_for_key.append(monotonic()); raise HTTPException(401,'Invalid customer ID or password')
 mfa('customer:'+credential.customer_id,body.otp)
 attempts_for_key.clear(); token=secrets.token_urlsafe(32)
 expiry=(datetime.now(timezone.utc)+timedelta(hours=8)).isoformat(timespec='seconds').replace('+00:00','Z')
 db.add(CustomerSession(token_hash=hashlib.sha256(token.encode()).hexdigest(),customer_id=credential.customer_id,expires=expiry)); db.commit()
 security.new_session(hashlib.sha256(token.encode()).hexdigest(),'customer:'+credential.customer_id,fingerprint(credential))
 audit(db,credential.customer_id,'Customer portal login')
 import os
 response.set_cookie('mintzs_customer_session',token,httponly=True,samesite='lax',secure=os.getenv('COOKIE_SECURE')=='true',max_age=28800)
 return {'id':credential.customer_id}

@router.post('/logout')
def logout(request:Request,response:Response,db:Session=Depends(getdb),customer=Depends(customer_auth)):
 db.query(CustomerSession).filter_by(token_hash=hashlib.sha256(request.cookies.get('mintzs_customer_session','').encode()).hexdigest()).delete(); db.commit(); response.delete_cookie('mintzs_customer_session'); security.revoke('customer:'+customer.id); return {'ok':True}

@router.get('/me')
def me(db:Session=Depends(getdb),customer=Depends(customer_auth)):
 audit(db,customer.id,'Customer portal profile accessed')
 return {'id':customer.id,'name':customer.name,'email':customer.email,'kyc_status':customer.kyc_status,'customer_since':customer.customer_since,'accounts':[serialize(a) for a in db.query(Account).filter_by(customer_id=customer.id)]}

@router.get('/history')
def history(db:Session=Depends(getdb),customer=Depends(customer_auth)):
 audit(db,customer.id,'Customer portal history accessed')
 return [serialize(r) for r in sorted(latest(db),key=lambda r:r.month,reverse=True) if r.customer_id==customer.id]

@router.get('/applications')
def applications(db:Session=Depends(getdb),customer=Depends(customer_auth)):
 audit(db,customer.id,'Customer portal applications accessed')
 from backend.loan_assessment import summary
 return [dict(serialize(a),assessment=summary(db,a.id),decision_reason=(db.query(DecisionReason).filter_by(application_id=a.id,status=a.status).order_by(DecisionReason.id.desc()).first().reason if a.status in ('Approved','Rejected') and db.query(DecisionReason).filter_by(application_id=a.id,status=a.status).first() else None),model_trace=summary(db,a.id)) for a in db.query(CreditApplication).filter_by(customer_id=customer.id).order_by(CreditApplication.id.desc())]

class CustomerLoan(BaseModel):
 amount:float=Field(gt=0,le=100000000); purpose:str=Field(min_length=3,max_length=200); tenure:int=Field(gt=0,le=360); consent:bool
@router.post('/applications')
def create_application(body:CustomerLoan,tasks:BackgroundTasks,db:Session=Depends(getdb),customer=Depends(customer_auth)):
 if not body.consent: raise HTTPException(422,'Consent is required')
 from datetime import date
 a=CreditApplication(customer_id=customer.id,amount=body.amount,purpose=body.purpose,tenure=body.tenure,application_date=date.today().isoformat(),consent=1,status='Submitted',created_by=None)
 db.add(a); db.add(Consent(customer_id=customer.id,purpose='Customer credit application',granted=1,created_at=now())); db.flush(); db.add(Audit(employee_id=None,action='Customer credit application created',entity='customer',entity_id=customer.id,details=f'application {a.id}',created_at=now())); db.commit()
 from backend.loan_assessment import enqueue,process
 enqueue(db,a);tasks.add_task(process,a.id);return serialize(a)

class DisputeRequest(BaseModel):
 record_id:int; explanation:str=Field(min_length=10,max_length=1000)
@router.get('/disputes')
def disputes(db:Session=Depends(getdb),customer=Depends(customer_auth)):
 audit(db,customer.id,'Customer portal disputes accessed')
 return [serialize(d) for d in db.query(CustomerDispute).filter_by(customer_id=customer.id).order_by(CustomerDispute.id.desc())]
@router.post('/disputes')
def create_dispute(body:DisputeRequest,db:Session=Depends(getdb),customer=Depends(customer_auth)):
 record=db.get(CreditRecord,body.record_id)
 if not record or record.customer_id != customer.id: raise HTTPException(404,'Record not found')
 from backend.retrace import is_linked
 if is_linked(db,customer.id): raise HTTPException(409,'Record disputes for this account go through ReTrace')
 d=CustomerDispute(customer_id=customer.id,record_id=record.id,explanation=body.explanation,status='Submitted',created_at=now()); db.add(d); db.flush(); db.add(Audit(employee_id=None,action='Customer dispute submitted',entity='customer',entity_id=customer.id,details=f'dispute {d.id}; record {record.id}',created_at=now())); db.commit(); return serialize(d)

@router.get('/staff/disputes')
def staff_disputes(db:Session=Depends(getdb), employee=Depends(roles('admin','officer','auditor'))):
 return [serialize(d) for d in db.query(CustomerDispute).order_by(CustomerDispute.id.desc())]

class DisputeStatus(BaseModel):
 status:str
 reason:str=Field(min_length=5,max_length=300)
@router.patch('/staff/disputes/{dispute_id}')
def update_dispute(dispute_id:int,body:DisputeStatus,db:Session=Depends(getdb),employee=Depends(roles('admin','officer'))):
 if body.status not in ['Under review','Resolved','Closed']: raise HTTPException(422,'Invalid dispute status')
 dispute=db.get(CustomerDispute,dispute_id)
 if not dispute: raise HTTPException(404,'Dispute not found')
 dispute.status=body.status; db.add(Audit(employee_id=employee.id,action='Customer dispute updated',entity='customer',entity_id=dispute.customer_id,details=f'dispute {dispute.id}: {body.status}; {body.reason}',created_at=now())); db.commit(); return serialize(dispute)

class ChallengeRequest(BaseModel):
 application_id:int; explanation:str=Field(min_length=10,max_length=1000)
@router.get('/challenges')
def challenges(db:Session=Depends(getdb),customer=Depends(customer_auth)):
 audit(db,customer.id,'Customer application challenges accessed')
 return [serialize(c) for c in db.query(ApplicationChallenge).filter_by(customer_id=customer.id).order_by(ApplicationChallenge.id.desc())]
@router.post('/challenges')
def submit_challenge(body:ChallengeRequest,db:Session=Depends(getdb),customer=Depends(customer_auth)):
 a=db.get(CreditApplication,body.application_id)
 if not a or a.customer_id!=customer.id: raise HTTPException(404,'Application not found')
 if a.status!='Rejected': raise HTTPException(422,'Only rejected applications can be challenged')
 if len(body.explanation.strip())<10: raise HTTPException(422,'Please explain what should be reconsidered')
 if db.query(ApplicationChallenge).filter(ApplicationChallenge.application_id==a.id,ApplicationChallenge.status.in_(['Submitted','Under review'])).first(): raise HTTPException(409,'An application challenge is already open')
 challenge=ApplicationChallenge(customer_id=customer.id,application_id=a.id,explanation=body.explanation,status='Submitted',created_at=now()); db.add(challenge); db.flush(); db.add(Audit(employee_id=None,action='Customer rejection challenged',entity='customer',entity_id=customer.id,details=f'challenge {challenge.id}; application {a.id}',created_at=now())); from backend.casework import event
 event(db,a.id,'Application challenge submitted','Submitted')
 from backend.loan_assessment import reconsider
 reconsider(db,a)
 db.commit(); return serialize(challenge)
@router.get('/staff/challenges')
def staff_challenges(db:Session=Depends(getdb),employee=Depends(roles('admin','officer','auditor'))):
 audit(db,None,'Customer challenges accessed',f'employee {employee.id}')
 return [serialize(c) for c in db.query(ApplicationChallenge).order_by(ApplicationChallenge.id.desc())]
@router.patch('/staff/challenges/{challenge_id}')
def update_challenge(challenge_id:int,body:DisputeStatus,db:Session=Depends(getdb),employee=Depends(roles('admin','officer'))):
 if body.status not in ['Under review','Resolved','Closed']: raise HTTPException(422,'Invalid challenge status')
 c=db.get(ApplicationChallenge,challenge_id)
 if not c: raise HTTPException(404,'Challenge not found')
 from backend.casework import event
 event(db,c.application_id,'Application challenge updated',body.status)
 c.status=body.status; db.add(Audit(employee_id=employee.id,action='Customer challenge updated',entity='customer',entity_id=c.customer_id,details=f'challenge {c.id}: {body.status}; {body.reason}',created_at=now())); db.commit(); return serialize(c)

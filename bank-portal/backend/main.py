import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from core import security
from backend.security_controls import fingerprint, mfa, origins, DUMMY_HASH
import os, random, secrets, hashlib
from datetime import datetime, date, timedelta
from typing import Optional
from fastapi import FastAPI, Depends, HTTPException, Response, Request, BackgroundTasks
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from collections import defaultdict, deque
from time import monotonic
from pydantic import BaseModel, Field
from sqlalchemy import create_engine, Column, Integer, String, Float, ForeignKey, Text, event
from sqlalchemy.orm import declarative_base, sessionmaker, Session
from sqlalchemy.pool import StaticPool
import bcrypt

DB_URL=os.getenv('DATABASE_URL','sqlite:///./mintzs.db')
engine=create_engine(DB_URL, connect_args={'check_same_thread':False} if DB_URL.startswith('sqlite') else {})
@event.listens_for(engine,'connect')
def configure(dbapi, record):
 if DB_URL.startswith('sqlite'):
  cur=dbapi.cursor(); cur.execute('PRAGMA foreign_keys=ON'); cur.execute('PRAGMA journal_mode=WAL'); cur.close()
Base=declarative_base(); SessionLocal=sessionmaker(bind=engine,expire_on_commit=False)
def now(): return datetime.utcnow().isoformat(timespec='seconds')+'Z'
class Employee(Base):
 __tablename__='employees'; id=Column(Integer,primary_key=True); username=Column(String,unique=True,index=True); name=Column(String); role=Column(String); password_hash=Column(String)
class LoginSession(Base):
 __tablename__='sessions'; token_hash=Column(String,primary_key=True); employee_id=Column(Integer,ForeignKey('employees.id')); expires=Column(String)
class Customer(Base):
 __tablename__='customers'; id=Column(String,primary_key=True); pan=Column(String,unique=True,index=True); name=Column(String,index=True); dob=Column(String); gender=Column(String); email=Column(String); mobile=Column(String); education=Column(String); marital_status=Column(String); employment=Column(String); monthly_income=Column(Float); cibil=Column(Integer); customer_since=Column(String); kyc_status=Column(String); scenario=Column(String)
class Address(Base):
 __tablename__='customer_addresses'; id=Column(Integer,primary_key=True); customer_id=Column(String,ForeignKey('customers.id'),index=True); address=Column(String)
class Account(Base):
 __tablename__='credit_accounts'; id=Column(String,primary_key=True); customer_id=Column(String,ForeignKey('customers.id'),index=True); credit_limit=Column(Float); outstanding=Column(Float); status=Column(String)
class CreditRecord(Base):
 __tablename__='credit_records'; id=Column(Integer,primary_key=True); customer_id=Column(String,ForeignKey('customers.id')); account_id=Column(String,ForeignKey('credit_accounts.id'),index=True); month=Column(String); bill=Column(Float); payment=Column(Float); repayment_status=Column(Integer); version=Column(Integer,default=1); source=Column(String); created_at=Column(String); reason=Column(String,nullable=True); employee_id=Column(Integer,ForeignKey('employees.id'),nullable=True)
class CreditApplication(Base):
 __tablename__='credit_applications'; id=Column(Integer,primary_key=True); customer_id=Column(String,ForeignKey('customers.id')); amount=Column(Float); purpose=Column(String); tenure=Column(Integer); application_date=Column(String); consent=Column(Integer); status=Column(String); created_by=Column(Integer,ForeignKey('employees.id'))
class DecisionReason(Base):
 __tablename__='decision_reasons'; id=Column(Integer,primary_key=True); application_id=Column(Integer,ForeignKey('credit_applications.id'),nullable=False,index=True); status=Column(String,nullable=False); reason=Column(Text,nullable=False); created_at=Column(String,nullable=False)
class AccountApplication(Base):
 __tablename__='account_opening_applications'; id=Column(Integer,primary_key=True); customer_id=Column(String,ForeignKey('customers.id')); applicant_name=Column(String); email=Column(String); status=Column(String); kyc_status=Column(String); created_at=Column(String); source=Column(String)
class FraudSignal(Base):
 __tablename__='fraud_application_signals'; id=Column(Integer,primary_key=True); application_id=Column(Integer,ForeignKey('account_opening_applications.id'),unique=True); data=Column(Text)
DEMO_CONTRACT = "complete synthetic demo"

class OpeningDetails(Base):
 __tablename__='opening_details'; id=Column(Integer,primary_key=True); application_id=Column(Integer,ForeignKey('account_opening_applications.id'),unique=True,index=True); customer_provided=Column(Text,nullable=False); bank_signals=Column(Text,nullable=False); contract_status=Column(String,nullable=False)
class SeedMigration(Base):
 __tablename__='seed_migrations'; key=Column(String,primary_key=True); applied_at=Column(String)
class CreditReport(Base):
 __tablename__='simulated_credit_reports'; id=Column(Integer,primary_key=True); customer_id=Column(String,ForeignKey('customers.id')); generated_at=Column(String)
class Evidence(Base):
 __tablename__='evidence_records'; id=Column(Integer,primary_key=True); customer_id=Column(String,ForeignKey('customers.id')); description=Column(Text); correct_value=Column(String)
class Version(Base):
 __tablename__='record_versions'; id=Column(Integer,primary_key=True); old_record_id=Column(Integer,ForeignKey('credit_records.id')); new_record_id=Column(Integer,ForeignKey('credit_records.id')); reason=Column(String); employee_id=Column(Integer,ForeignKey('employees.id')); created_at=Column(String)
class Consent(Base):
 __tablename__='consent_records'; id=Column(Integer,primary_key=True); customer_id=Column(String,ForeignKey('customers.id')); purpose=Column(String); granted=Column(Integer); created_at=Column(String)
class Audit(Base):
 __tablename__='audit_logs'; id=Column(Integer,primary_key=True); employee_id=Column(Integer,ForeignKey('employees.id'),nullable=True); action=Column(String); entity=Column(String); entity_id=Column(String); details=Column(String); created_at=Column(String,index=True)
class IntegrationRequest(Base):
 __tablename__='integration_requests'; id=Column(Integer,primary_key=True); kind=Column(String); status=Column(String); created_at=Column(String)
Base.metadata.create_all(engine)
import json

def seed():
 if security.production(): return
 db=SessionLocal()
 if db.query(Employee).count(): db.close(); return
 for username,name,role in [('admin','Avery Morgan','admin'),('officer','Jordan Lee','officer'),('reviewer','Sam Taylor','reviewer'),('auditor','Riley Chen','auditor')]:
  db.add(Employee(username=username,name=name,role=role,password_hash=bcrypt.hashpw(b'MintzsDemo123!',bcrypt.gensalt()).decode()))
 db.flush()
 # Staff accounts remain available in a clean installation; sample customers are opt-in.
 if os.getenv('BANK_SEED_DEMO','').lower() not in ('1','true','yes'):
  db.commit(); db.close(); return
 rng=random.Random(271828); first=['Aarav','Diya','Kabir','Mira','Ishaan','Tara','Rohan','Nisha','Arjun','Anika','Dev','Kavya','Neil','Riya','Aditya','Sana','Vihaan','Meera','Kiran','Asha']; last=['Kapoor','Mehta','Shah','Rao','Iyer','Sethi','Nair','Malik','Bose','Jain','Dutta','Sen','Joshi','Das','Anand']
 scenarios=['Healthy financial history']*10+['Moderate financial stress']*10+['High financial stress']*10+['Potential repayment record inconsistencies']*8+['Suspicious account-opening signals']*7+['Systemic bank record errors']*5
 for i,scenario in enumerate(scenarios,1):
  cid=f'MZ{i:04}'; aid=f'CA{i:05}'; name=f'{first[(i-1)%len(first)]} {last[(i-1)//len(first)*5+(i-1)%5]}'; income=rng.randrange(35,160)*1000; limit=rng.randrange(5,21)*10000; stress=0.16 if i<=10 else 0.42 if i<=20 else 0.78 if i<=30 else 0.48; balance=round(limit*stress,2); year=1968+rng.randrange(36)
  c=Customer(id=cid,pan=f'MZDEM{i:05}',name=name,dob=f'{year}-{rng.randrange(1,13):02}-{rng.randrange(1,28):02}',gender=['Female','Male','Non-binary'][i%3],email=f'customer{i:02}@example.test',mobile=f'555010{i:04}',education=['Graduate','Postgraduate','Secondary'][i%3],marital_status=['Single','Married'][i%2],employment=['Salaried','Self-employed','Salaried'][i%3],monthly_income=income,cibil=max(300,min(900,int(810-stress*260+rng.randrange(-35,36)))),customer_since=f'{2015+i%10}-0{1+i%9}-15',kyc_status=['Verified','Verified','Verified','Pending','In review'][i%5],scenario=scenario)
  db.add(c); db.flush(); db.add(Address(customer_id=cid,address=f'{100+i} Fictional Avenue, Sector {i%12+1}, New Avalon')); db.add(Account(id=aid,customer_id=cid,credit_limit=limit,outstanding=balance,status='Active' if i%13 else 'On hold')); db.flush()
  for m in range(6):
   bill=round(balance*(0.8+m*.04),2); pay=round(bill*(.45 if i<=10 else .18 if i<=20 else .04 if i<=30 else .16),2); status=0 if i<=10 else (1 if i<=20 and m%3==0 else 2 if i<=30 and m%2==0 else 0)
   db.add(CreditRecord(customer_id=cid,account_id=aid,month=f'2026-{m+6:02}',bill=bill,payment=pay,repayment_status=status,version=1,source='synthetic seed',created_at=now()))
  if i>30 and i<=38 or i>45: db.add(Evidence(customer_id=cid,description='Simulated verification evidence; review against original record.',correct_value='Original record correct' if i%2 else 'Review repayment status'))
  if i<=20:
   app=AccountApplication(customer_id=cid,applicant_name=name,email=c.email,status='Pending verification' if i%3 else 'Submitted',kyc_status=c.kyc_status,created_at=f'2026-{7+i%5:02}-{1+i%25:02}T10:00:00Z',source='Branch'); db.add(app); db.flush()
   signal={'name_email_similarity':round(rng.uniform(.2,.95),2),'email_type':'free','phone_home_valid':1,'phone_mobile_valid':1,'current_address_months_count':rng.randrange(6,120),'prev_address_months_count':rng.randrange(0,60),'housing_status':'rent' if i%2 else 'owner','bank_months_count':rng.randrange(1,120),'has_other_cards':i%2,'payment_type':'AC','proposed_credit_limit':limit,'device_os':'linux' if i%2 else 'windows','session_length_in_minutes':round(rng.uniform(2,20),2),'velocity_6h':round(rng.uniform(1,25),2),'velocity_24h':round(rng.uniform(10,100),2),'velocity_4w':round(rng.uniform(50,300),2),'device_distinct_emails_8w':1 if i<15 else 3,'source':'branch','foreign_request':int(i>=18),'income':income,'customer_age':2026-year,'employment_status':c.employment,'days_since_request':0,'intended_balcon_amount':0,'zip_count_4w':rng.randrange(1,50),'device_fraud_count':0,'keep_alive_session':1}
   db.add(FraudSignal(application_id=app.id,data=json.dumps(signal)))
  if i<=15: db.add(CreditApplication(customer_id=cid,amount=100000+i*10000,purpose=['Home improvement','Education','Business'][i%3],tenure=24,application_date=f'2026-{8+i%4:02}-{i:02}',consent=1,status='Pending verification' if i%3 else 'Submitted',created_by=2))
 db.commit(); db.close()
seed()
def apply_demo_scenarios():
 if security.production():return
 """Apply additive corrections once; never overwrite existing financial history."""
 db=SessionLocal()
 if db.get(SeedMigration,'scenario_evidence_v1'):
  db.close(); return
 for i in list(range(31,39))+list(range(46,51)):
  cid=f'MZ{i:04}'; record=db.query(CreditRecord).filter_by(customer_id=cid,month='2026-11',version=1,source='synthetic seed').first()
  if not record: continue
  # A subset is demonstrably wrong; the remainder is supported by the evidence.
  correct_status=1 if i%2==0 else record.repayment_status
  placeholder=db.query(Evidence).filter_by(customer_id=cid,description='Simulated verification evidence; review against original record.').first()
  evidence=placeholder or Evidence(customer_id=cid)
  evidence.description=f'Simulated independent statement for account {record.account_id}, {record.month}, repayment_status. Original bank value: {record.repayment_status}. '
  evidence.correct_value=str(correct_status)
  if not placeholder: db.add(evidence)
 for i in range(39,46):
  cid=f'MZ{i:04}'; c=db.get(Customer,cid)
  if not c or db.query(AccountApplication).filter_by(customer_id=cid).first(): continue
  a=AccountApplication(customer_id=cid,applicant_name=c.name,email=c.email,status='Pending verification',kyc_status=c.kyc_status,created_at=f'2026-11-{i-38:02}T10:00:00Z',source='Online'); db.add(a); db.flush()
  signals={'name_email_similarity':0.18,'phone_mobile_valid':1,'device_os':'unknown','session_length_in_minutes':1.2,'velocity_6h':85.0,'device_distinct_emails_8w':8,'foreign_request':1,'source':'online'}
  db.add(FraudSignal(application_id=a.id,data=json.dumps(signals)))
  db.add(OpeningDetails(application_id=a.id,customer_provided=json.dumps({'name':c.name,'email':c.email,'mobile':c.mobile,'employment_status':c.employment}),bank_signals=json.dumps(signals),contract_status='incomplete; provisional'))
 db.add(SeedMigration(key='scenario_evidence_v1',applied_at=now())); db.commit(); db.close()
apply_demo_scenarios()
app=FastAPI(docs_url=None if security.production() else '/docs',redoc_url=None if security.production() else '/redoc',openapi_url=None if security.production() else '/openapi.json',title='Mintzs Bank API',version='0.1.0',description='Fictional demonstration bank. Model contracts are provisional.')
@app.middleware('http')
async def check_origin(request:Request,call_next):
 if request.method in ('POST','PATCH','PUT','DELETE'):
  origin=request.headers.get('origin')
  if origin and origin not in origins():
   return JSONResponse(status_code=403,content={'detail':'Origin not allowed'})
 return await call_next(request)
app.add_middleware(CORSMiddleware,allow_origins=origins(),allow_credentials=True,allow_methods=['*'],allow_headers=['*'])
def getdb():
 db=SessionLocal()
 try: yield db
 finally: db.close()
def serialize(obj): return {c.name:getattr(obj,c.name) for c in obj.__table__.columns if c.name not in ('password_hash','scenario')}
def log(db,user,action,entity='',entity_id='',details=''):
 db.add(Audit(employee_id=user.id if user else None,action=action,entity=entity,entity_id=str(entity_id),details=details,created_at=now())); db.commit()
def current(request:Request,db:Session=Depends(getdb)):
 token=request.cookies.get('mintzs_session',''); h=hashlib.sha256(token.encode()).hexdigest(); session=db.get(LoginSession,h)
 if not session or session.expires<now(): raise HTTPException(401,'Please sign in')
 user=db.get(Employee,session.employee_id)
 if not user or not security.check_session(h,'staff:'+str(user.id),fingerprint(user)): raise HTTPException(401,'Please sign in again')
 request.state.security_subject='staff:'+str(user.id)
 return user
def roles(*allowed):
 def dep(user=Depends(current)):
  if user.role not in allowed: raise HTTPException(403,'Insufficient permissions')
  return user
 return dep
login_attempts=defaultdict(deque)
class Login(BaseModel): username:str=Field(max_length=100); password:str=Field(max_length=72); otp:str=Field(default='',max_length=6)
@app.post('/api/auth/login')
def login(body:Login,response:Response,request:Request,db:Session=Depends(getdb)):
 if not security.allow('account-login:'+body.username.lower(),10,300): raise HTTPException(429,'Too many login attempts; try again later')
 key=(request.client.host if request.client else 'unknown',body.username.lower()); attempts=login_attempts[key]; cutoff=monotonic()-300
 while attempts and attempts[0]<cutoff: attempts.popleft()
 if len(attempts)>=5: raise HTTPException(429,'Too many login attempts; try again later')
 u=db.query(Employee).filter_by(username=body.username.lower()).first()
 valid=len(body.password.encode())<=72 and bcrypt.checkpw(body.password.encode(),(u.password_hash if u else DUMMY_HASH).encode())
 if not u or not valid:
  attempts.append(monotonic()); log(db,None,'Failed login','employee','',body.username[:100]); raise HTTPException(401,'Invalid credentials')
 mfa('staff:'+str(u.id),body.otp,staff=True)
 attempts.clear()
 token=secrets.token_urlsafe(32); db.add(LoginSession(token_hash=hashlib.sha256(token.encode()).hexdigest(),employee_id=u.id,expires=(datetime.utcnow()+timedelta(hours=8)).isoformat(timespec='seconds')+'Z')); db.commit(); security.new_session(hashlib.sha256(token.encode()).hexdigest(),'staff:'+str(u.id),fingerprint(u)); log(db,u,'Login','employee',u.id); response.set_cookie('mintzs_session',token,httponly=True,samesite='lax',secure=os.getenv('COOKIE_SECURE')=='true',max_age=28800); return serialize(u)
@app.post('/api/auth/logout')
def logout(request:Request,response:Response,db:Session=Depends(getdb),u=Depends(current)):
 db.query(LoginSession).filter_by(token_hash=hashlib.sha256(request.cookies.get('mintzs_session','').encode()).hexdigest()).delete(); db.commit(); response.delete_cookie('mintzs_session'); security.revoke('staff:'+str(u.id)); return {'ok':True}
@app.get('/api/auth/me')
def me(u=Depends(current)): return serialize(u)
def latest(db):
 records=db.query(CreditRecord).order_by(CreditRecord.version.desc()).all(); result={}
 for r in records: result.setdefault((r.account_id,r.month),r)
 return list(result.values())
@app.get('/api/dashboard')
def dashboard(db:Session=Depends(getdb),u=Depends(roles('admin','officer','auditor'))):
 customers=db.query(Customer).all(); accounts=db.query(Account).all(); records=latest(db); apps=db.query(CreditApplication).all(); aa=db.query(AccountApplication).all()
 months=sorted(set(r.month for r in records));
 return {'total_customers':len(customers),'active_accounts':sum(a.status=='Active' for a in accounts),'credit_limits':sum(a.credit_limit for a in accounts),'outstanding':sum(a.outstanding for a in accounts),'pending_credit':sum(a.status not in ['Approved','Rejected'] for a in apps),'pending_opening':sum(a.status not in ['Approved','Rejected'] for a in aa),'overdue_accounts':len(set(r.account_id for r in records if r.repayment_status>0)),'kyc':[{ 'name':s,'value':sum(c.kyc_status==s for c in customers)} for s in ['Verified','Pending','In review']],'monthly':[{'month':m,'bills':round(sum(r.bill for r in records if r.month==m)),'payments':round(sum(r.payment for r in records if r.month==m))} for m in months], 'demographics':[{'name':s,'value':sum(c.gender==s for c in customers)} for s in ['Female','Male','Non-binary']], 'delays':[{'name':str(s),'value':sum(r.repayment_status==s for r in records)} for s in [0,1,2]],'utilization':[{'name':label,'value':sum(1 for a in accounts if lo<=a.outstanding/a.credit_limit<hi)} for label,lo,hi in [('0–25%',0,.25),('25–50%',.25,.5),('50–75%',.5,.75),('75%+',.75,float('inf'))]],'application_trends':[{'month':m,'credit':sum(a.application_date.startswith(m) for a in apps),'opening':sum(a.created_at.startswith(m) for a in aa)} for m in sorted(set([a.application_date[:7] for a in apps]+[a.created_at[:7] for a in aa]))], 'activity':[serialize(a) for a in db.query(Audit).order_by(Audit.id.desc()).limit(8).all()]}
@app.get('/api/customers')
def customers(q:str='',kyc:str='',account_status:str='',repayment:str='',db:Session=Depends(getdb),u=Depends(roles('admin','officer','auditor'))):
 log(db,u,'Customer directory accessed','customer')
 rows=db.query(Customer).order_by(Customer.id).all(); accounts={a.customer_id:a for a in db.query(Account).all()}; records=latest(db)
 return [dict(serialize(c),has_delay=any(r.customer_id==c.id and r.repayment_status>0 for r in records),account_status=accounts[c.id].status if c.id in accounts else 'None', address=(db.query(Address).filter_by(customer_id=c.id).first().address if db.query(Address).filter_by(customer_id=c.id).first() else '')) for c in rows if (not q or q.lower() in f'{c.name} {c.id} {c.pan}'.lower()) and (not kyc or c.kyc_status==kyc) and (not account_status or (c.id in accounts and accounts[c.id].status==account_status)) and (not repayment or (any(r.customer_id==c.id and r.repayment_status>0 for r in records)==(repayment=='delayed')))]
@app.get('/api/customers/{cid}')
def customer(cid:str,db:Session=Depends(getdb),u=Depends(roles('admin','officer','auditor'))):
 c=db.get(Customer,cid)
 if not c: raise HTTPException(404,'Customer not found')
 log(db,u,'Customer accessed','customer',cid)
 return dict(serialize(c),addresses=[serialize(x) for x in db.query(Address).filter_by(customer_id=cid)],accounts=[serialize(x) for x in db.query(Account).filter_by(customer_id=cid)],credit_applications=[serialize(x) for x in db.query(CreditApplication).filter_by(customer_id=cid)] if u.role!='reviewer' else [],evidence=[serialize(x) for x in db.query(Evidence).filter_by(customer_id=cid)] if u.role in ['admin','auditor'] else [],account_applications=[serialize(x) for x in db.query(AccountApplication).filter_by(customer_id=cid)], audit=[serialize(x) for x in db.query(Audit).filter_by(entity_id=cid).order_by(Audit.id.desc()).limit(30)] if u.role in ['admin','auditor'] else [])
@app.get('/api/customers/{cid}/credit-history')
def history(cid:str,db:Session=Depends(getdb),u=Depends(roles('admin','officer','auditor'))):
 if not db.get(Customer,cid): raise HTTPException(404,'Customer not found')
 log(db,u,'Financial records accessed','customer',cid)
 return [serialize(r) for r in sorted(latest(db),key=lambda x:x.month,reverse=True) if r.customer_id==cid]
@app.get('/api/customers/{cid}/credit-model-input')
def model_input(cid:str,db:Session=Depends(getdb),u=Depends(roles('admin','officer'))):
 account=db.query(Account).filter_by(customer_id=cid).first(); rec=sorted([r for r in latest(db) if r.customer_id==cid],key=lambda r:r.month,reverse=True)
 if not account or len(rec)!=6: raise HTTPException(404,'Six-month history unavailable')
 log(db,u,'Credit model input accessed','customer',cid)
 return {'LIMIT_BAL':account.credit_limit,**{f'PAY_{[0,2,3,4,5,6][i]}':r.repayment_status for i,r in enumerate(rec)},**{f'BILL_AMT{i+1}':r.bill for i,r in enumerate(rec)},**{f'PAY_AMT{i+1}':r.payment for i,r in enumerate(rec)},'unit':'NTD','contract_status':'provisional; training-team confirmation required'}
@app.get('/api/accounts')
def accounts(db:Session=Depends(getdb),u=Depends(roles('admin','officer','auditor'))):
 log(db,u,'Credit accounts accessed','account')
 return [dict(serialize(a),customer_name=db.get(Customer,a.customer_id).name) for a in db.query(Account).all()]
@app.get('/api/records')
def records(db:Session=Depends(getdb),u=Depends(roles('admin','officer','auditor'))):
 log(db,u,'Financial records accessed','record')
 return [serialize(r) for r in sorted(latest(db),key=lambda x:(x.month,x.id),reverse=True)]
@app.get('/api/records/{rid}/versions')
def versions(rid:int,db:Session=Depends(getdb),u=Depends(roles('admin','officer','auditor'))):
 r=db.get(CreditRecord,rid)
 if not r: raise HTTPException(404,'Record not found')
 log(db,u,'Record versions accessed','customer',r.customer_id)
 return [serialize(x) for x in db.query(CreditRecord).filter_by(account_id=r.account_id,month=r.month).order_by(CreditRecord.version).all()]
class Correction(BaseModel): bill:float=Field(ge=0); payment:float=Field(ge=0); repayment_status:int=Field(ge=-2,le=9); reason:str=Field(min_length=5,max_length=300)
@app.post('/api/records/{rid}/corrections')
def correct(rid:int,body:Correction,db:Session=Depends(getdb),u=Depends(roles('admin'))):
 old=db.get(CreditRecord,rid)
 if not old: raise HTTPException(404,'Record not found')
 current_record=db.query(CreditRecord).filter_by(account_id=old.account_id,month=old.month).order_by(CreditRecord.version.desc()).first()
 if current_record.id!=rid: raise HTTPException(409,'Record is not the latest version')
 new=CreditRecord(customer_id=old.customer_id,account_id=old.account_id,month=old.month,bill=body.bill,payment=body.payment,repayment_status=body.repayment_status,version=old.version+1,source='administrative correction',created_at=now(),reason=body.reason,employee_id=u.id); db.add(new); db.flush()
 # Once ReTrace holds the record, only an accepted dispute changes it. Checked after the flush, which takes the write lock.
 from backend.retrace import is_linked
 if is_linked(db,old.customer_id): db.rollback(); raise HTTPException(409,'This record is corrected through a ReTrace dispute')
 db.add(Version(old_record_id=old.id,new_record_id=new.id,reason=body.reason,employee_id=u.id,created_at=now())); db.add(Audit(employee_id=u.id,action='Financial record corrected',entity='customer',entity_id=old.customer_id,details=body.reason,created_at=now())); db.commit(); return serialize(new)
class Loan(BaseModel): customer_id:str; amount:float=Field(gt=0); purpose:str=Field(min_length=3,max_length=200); tenure:int=Field(gt=0,le=360); consent:bool
@app.get('/api/credit-applications')
def loans(db:Session=Depends(getdb),u=Depends(roles('admin','officer','auditor'))):
 log(db,u,'Credit applications accessed','application')
 from backend.loan_assessment import summary
 return [dict(serialize(a),customer_name=db.get(Customer,a.customer_id).name,assessment=summary(db,a.id)) for a in db.query(CreditApplication).order_by(CreditApplication.id.desc())]
@app.post('/api/credit-applications')
def create_loan(b:Loan,tasks:BackgroundTasks,db:Session=Depends(getdb),u=Depends(roles('admin','officer'))):
 if not db.get(Customer,b.customer_id): raise HTTPException(404,'Customer not found')
 if not b.consent: raise HTTPException(422,'Consent is required')
 a=CreditApplication(customer_id=b.customer_id,amount=b.amount,purpose=b.purpose,tenure=b.tenure,application_date=date.today().isoformat(),consent=1,status='Submitted',created_by=u.id); db.add(a); db.add(Consent(customer_id=b.customer_id,purpose='Credit application',granted=1,created_at=now())); db.commit(); log(db,u,'Credit application created','customer',b.customer_id)
 from backend.loan_assessment import enqueue,process
 enqueue(db,a);tasks.add_task(process,a.id);return serialize(a)
class Status(BaseModel): status:str; reason:Optional[str]=Field(default=None,max_length=300)
@app.patch('/api/credit-applications/{aid}')
def update_loan(aid:int,b:Status,db:Session=Depends(getdb),u=Depends(roles('admin','officer'))):
 if not db.get(CreditApplication,aid): raise HTTPException(404,'Application not found')
 raise HTTPException(409,'Loan decisions are made by ReTrace consensus or the blind loan review queue')
@app.get('/api/account-applications')
def openings(db:Session=Depends(getdb),u=Depends(roles('admin','officer','auditor'))):
 log(db,u,'Account applications accessed','application')
 return [serialize(a) for a in db.query(AccountApplication).order_by(AccountApplication.id.desc())]
class Opening(BaseModel):
 customer_id:str; source:str=Field(min_length=2,max_length=50)
 mobile:str=Field(min_length=5,max_length=25); current_address:str=Field(min_length=5,max_length=250); current_address_months_count:int=Field(ge=0,le=1200); prev_address_months_count:int=Field(ge=0,le=1200); housing_status:str=Field(min_length=2,max_length=30); employment_status:str=Field(min_length=2,max_length=50); bank_months_count:int=Field(ge=0,le=1200); has_other_cards:bool; payment_type:str=Field(min_length=1,max_length=30); proposed_credit_limit:float=Field(gt=0); device_os:str=Field(min_length=2,max_length=50); session_length_in_minutes:float=Field(gt=0,le=1440); foreign_request:bool
@app.post('/api/account-applications')
def create_opening(b:Opening,db:Session=Depends(getdb),u=Depends(roles('admin','officer'))):
 c=db.get(Customer,b.customer_id)
 if not c: raise HTTPException(404,'Customer not found')
 provided={'name':c.name,'email':c.email,'mobile':b.mobile,'current_address':b.current_address,'current_address_months_count':b.current_address_months_count,'prev_address_months_count':b.prev_address_months_count,'housing_status':b.housing_status,'employment_status':b.employment_status,'bank_months_count':b.bank_months_count,'has_other_cards':b.has_other_cards,'payment_type':b.payment_type,'proposed_credit_limit':b.proposed_credit_limit,'source':b.source}
 signals={'device_os':b.device_os,'session_length_in_minutes':b.session_length_in_minutes,'foreign_request':b.foreign_request}
 a=AccountApplication(customer_id=c.id,applicant_name=c.name,email=c.email,status='Draft',kyc_status=c.kyc_status,created_at=now(),source=b.source); db.add(a); db.flush(); db.add(FraudSignal(application_id=a.id,data=json.dumps({**provided,**signals}))); db.add(OpeningDetails(application_id=a.id,customer_provided=json.dumps(provided),bank_signals=json.dumps(signals),contract_status='incomplete; provisional')); db.commit(); log(db,u,'Account application created','customer',c.id); return serialize(a)
@app.get('/api/account-applications/{aid}')
def opening_detail(aid:int,db:Session=Depends(getdb),u=Depends(roles('admin','officer','auditor'))):
 a=db.get(AccountApplication,aid)
 if not a: raise HTTPException(404,'Application not found')
 detail=db.query(OpeningDetails).filter_by(application_id=aid).first(); log(db,u,'Account application accessed','customer',a.customer_id)
 legacy=db.query(FraudSignal).filter_by(application_id=aid).first()
 return {'application':serialize(a),'customer_provided':json.loads(detail.customer_provided) if detail else {},'simulated_bank_signals':json.loads(detail.bank_signals) if detail else (json.loads(legacy.data) if legacy else {}),'contract_status':detail.contract_status if detail else 'legacy synthetic data; field provenance unverified and contract incomplete'}
@app.patch('/api/account-applications/{aid}')
def update_opening(aid:int,b:Status,db:Session=Depends(getdb),u=Depends(roles('admin','officer'))):
 if b.status not in ['Draft','Submitted','Pending verification','Under human review','Approved','Rejected']: raise HTTPException(422,'Invalid status')
 a=db.get(AccountApplication,aid)
 if not a: raise HTTPException(404,'Application not found')
 a.status=b.status; db.commit(); log(db,u,'Manual account application status change','customer',a.customer_id,b.status); return serialize(a)
@app.get('/api/fraud-applications/{aid}/model-input')
def fraud(aid:int,db:Session=Depends(getdb),u=Depends(roles('admin','officer'))):
 s=db.query(FraudSignal).filter_by(application_id=aid).first()
 if not s: raise HTTPException(404,'Signals not found')
 detail=db.query(OpeningDetails).filter_by(application_id=aid).first()
 complete=detail and detail.contract_status==DEMO_CONTRACT
 log(db,u,'Fraud model input accessed','application',aid)
 return {'signals':json.loads(s.data),'origin':'synthetic demo' if complete else 'mixed; consult application details for provenance',
         'contract_status':DEMO_CONTRACT if complete else 'incomplete; provisional; do not use for inference'}
@app.get('/api/bureau/{pan}')
def bureau(pan:str,db:Session=Depends(getdb),u=Depends(roles('admin','officer'))):
 c=db.query(Customer).filter_by(pan=pan).first(); log(db,u,'Simulated bureau lookup','customer',c.id if c else '', 'Fictional identifier lookup')
 if not c: raise HTTPException(404,'Fictional identifier not found')
 return {'label':'Simulated credit bureau','customer':{'id':c.id,'name':c.name,'pan':c.pan,'cibil':c.cibil},'accounts':[serialize(a) for a in db.query(Account).filter_by(customer_id=c.id)],'history_available':True}
@app.get('/api/audit')
def audits(db:Session=Depends(getdb),u=Depends(roles('admin','auditor'))): return [serialize(a) for a in db.query(Audit).order_by(Audit.id.desc()).limit(200)]
@app.get('/api/integration/health')
def integration(db:Session=Depends(getdb),u=Depends(current)):
 from backend import retrace_client
 try: retrace_client.client().call('GET','/health/scorer'); status,message='ReTrace connected','Credit, risk and recommendations are available. Application checks are available for complete synthetic cases only.'
 except retrace_client.RetraceError as e: status,message='ReTrace not connected',e.detail
 db.add(IntegrationRequest(kind='health',status=status,created_at=now())); db.commit(); log(db,u,'Integration status checked','integration','retrace'); return {'status':status,'configured':retrace_client.configured(),'message':message}
class CustomerCreate(BaseModel):
 name:str=Field(min_length=2,max_length=100); dob:date; gender:str; email:str=Field(min_length=3,max_length=120); mobile:str=Field(min_length=5,max_length=25); education:str; marital_status:str; employment:str; monthly_income:float=Field(ge=0); address:str=Field(min_length=5)
@app.post('/api/customers')
def create_customer(b:CustomerCreate,db:Session=Depends(getdb),u=Depends(roles('admin','officer'))):
 n=db.query(Customer).count()+1
 while db.get(Customer,f'MZ{n:04}'): n+=1
 c=Customer(id=f'MZ{n:04}',pan=f'MZDEM{n:05}',name=b.name,dob=b.dob.isoformat(),gender=b.gender,email=b.email,mobile=b.mobile,education=b.education,marital_status=b.marital_status,employment=b.employment,monthly_income=b.monthly_income,cibil=None,customer_since=date.today().isoformat(),kyc_status='Pending',scenario='New fictional customer'); db.add(c); db.flush(); db.add(Address(customer_id=c.id,address=b.address))
 # Provision the shared credential for a newly created fictional demo persona.
 from backend.customer_portal import CustomerCredential
 demo_credential=db.query(CustomerCredential).first()
 password_hash=demo_credential.password_hash if demo_credential else bcrypt.hashpw(b'MintzsCustomer123!',bcrypt.gensalt()).decode()
 db.add(CustomerCredential(customer_id=c.id,password_hash=password_hash))
 db.commit(); log(db,u,'Customer created','customer',c.id); return serialize(c)
class ProfileUpdate(BaseModel): email:Optional[str]=None; mobile:Optional[str]=None; employment:Optional[str]=None; education:Optional[str]=None; marital_status:Optional[str]=None
@app.patch('/api/customers/{cid}')
def update_customer(cid:str,b:ProfileUpdate,db:Session=Depends(getdb),u=Depends(roles('admin','officer'))):
 c=db.get(Customer,cid)
 if not c: raise HTTPException(404,'Customer not found')
 for k,v in b.model_dump(exclude_unset=True).items():
  if v is not None: setattr(c,k,v)
 db.commit(); log(db,u,'Customer profile updated','customer',cid); return serialize(c)

@app.get('/api/customers/{cid}/evidence')
def evidence(cid:str,db:Session=Depends(getdb),u=Depends(roles('admin','auditor'))):
 if not db.get(Customer,cid): raise HTTPException(404,'Customer not found')
 log(db,u,'Simulated evidence accessed','customer',cid)
 return [serialize(e) for e in db.query(Evidence).filter_by(customer_id=cid)]

# Provisional placeholders that transmit nothing. Credit, risk, recommendations and disputes live in backend/retrace.py.
INTEGRATION_OPERATIONS={'credit-assessment','fraud-assessment','risk-assessment','recommendations','decision-statement','lineage','dispute-verification','correction-impact-proof'}
class IntegrationPayload(BaseModel):
 customer_id:str=Field(min_length=1,max_length=32)
 consent:bool
 payload:dict=Field(default_factory=dict)
@app.post('/api/integration/{operation}')
def request_integration(operation:str,body:IntegrationPayload,db:Session=Depends(getdb),u=Depends(roles('admin','officer'))):
 if operation not in INTEGRATION_OPERATIONS: raise HTTPException(404,'Unknown integration operation')
 if not db.get(Customer,body.customer_id): raise HTTPException(404,'Customer not found')
 if not body.consent: raise HTTPException(422,'Consent is required')
 db.add(IntegrationRequest(kind=operation,status='contract pending',created_at=now()))
 db.add(Audit(employee_id=u.id,action='Integration request deferred',entity='customer',entity_id=body.customer_id,details=operation,created_at=now())); db.commit()
 raise HTTPException(503,'Fraud scoring waits for a complete input schema' if operation=='fraud-assessment' else 'Use the /api/retrace endpoints')

# Imported after route and model definitions to avoid circular initialization.
from backend.customer_portal import router as customer_router
app.include_router(customer_router)
from backend import retrace
app.include_router(retrace.staff); app.include_router(retrace.person)

from backend import loan_assessment

from backend import casework

from backend.security_controls import install as install_security
install_security(app)
from backend import account_security

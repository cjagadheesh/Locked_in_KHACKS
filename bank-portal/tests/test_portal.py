import os, tempfile
os.environ['DATABASE_URL']='sqlite:///'+tempfile.mktemp(suffix='.db')
from fastapi.testclient import TestClient
from backend.main import app, SessionLocal, Customer, CreditRecord
client=TestClient(app)
def login(user='admin'):
 assert client.post('/api/auth/login',json={'username':user,'password':'MintzsDemo123!'}).status_code==200

def test_seed_and_histories():
 db=SessionLocal(); rows=db.query(Customer).all(); assert len(rows)==50; assert len({c.pan for c in rows})==50
 assert all(db.query(CreditRecord).filter_by(customer_id=c.id).count()==6 for c in rows); db.close()

def test_auth_and_model_inputs():
 client.cookies.clear(); assert client.get('/api/customers').status_code==401
 login(); result=client.get('/api/customers/MZ0001/credit-model-input').json(); assert len([k for k in result if k.startswith(('PAY_','BILL_')) or k=='LIMIT_BAL'])==19
 assert client.get('/api/fraud-applications/1/model-input').json()['signals']['device_os']
 assert client.get('/api/bureau/MZDEM00001').json()['customer']['id']=='MZ0001'

def test_roles_and_correction():
 login('reviewer'); assert client.get('/api/bureau/MZDEM00001').status_code==403
 login('admin'); row=client.get('/api/customers/MZ0001/credit-history').json()[0]; response=client.post(f"/api/records/{row['id']}/corrections",json={'bill':row['bill'],'payment':row['payment']+1,'repayment_status':0,'reason':'Verified correction'}); assert response.status_code==200
 assert len(client.get(f"/api/records/{row['id']}/versions").json())==2

def test_application_and_dashboard():
 login('officer'); assert client.post('/api/credit-applications',json={'customer_id':'MZ0001','amount':50000,'purpose':'Education','tenure':12,'consent':True}).status_code==200
 assert client.post('/api/credit-applications',json={'customer_id':'MZ0001','amount':-1,'purpose':'Education','tenure':12,'consent':True}).status_code==422
 d=client.get('/api/dashboard').json(); assert d['total_customers']==50 and len(d['monthly'])==6
 assert client.get('/api/integration/health').json()['status']=='Sudhaar not connected'

def test_demo_scenario_evidence_and_suspicious_applications():
 from backend.main import Evidence, AccountApplication, FraudSignal
 db=SessionLocal()
 for n in range(39,46):
  a=db.query(AccountApplication).filter_by(customer_id=f'MZ{n:04}').one()
  assert db.query(FraudSignal).filter_by(application_id=a.id).one()
 evidence=db.query(Evidence).filter(Evidence.customer_id.in_([f'MZ{n:04}' for n in list(range(31,39))+list(range(46,51))])).all()
 assert len(evidence)==13
 assert all(e.correct_value in ('0','1','2') and 'Original bank value:' in e.description for e in evidence)
 assert any(e.correct_value != e.description.rsplit('Original bank value: ',1)[1].strip('. ') for e in evidence)
 db.close()

def test_opening_and_blind_reviewer():
 login('officer')
 payload={'customer_id':'MZ0001','source':'Branch','mobile':'5550100001','current_address':'123 Fictional Avenue','current_address_months_count':24,'prev_address_months_count':12,'housing_status':'Rent','employment_status':'Salaried','bank_months_count':12,'has_other_cards':True,'payment_type':'AC','proposed_credit_limit':50000,'device_os':'Windows','session_length_in_minutes':5,'foreign_request':False}
 response=client.post('/api/account-applications',json=payload); assert response.status_code==200, response.text
 detail=client.get('/api/account-applications/'+str(response.json()['id'])).json()
 assert detail['customer_provided']['current_address']==payload['current_address']
 assert detail['simulated_bank_signals']['device_os']=='Windows'
 assert 'incomplete' in client.get('/api/fraud-applications/'+str(response.json()['id'])+'/model-input').json()['contract_status']
 login('reviewer'); assert client.get('/api/customers').status_code==403
 assert client.get('/api/account-applications').status_code==403
 assert all(a['status']=='Under review' for a in client.get('/api/credit-applications').json())

def test_origin_protection():
 assert client.post('/api/auth/login',json={'username':'admin','password':'MintzsDemo123!'},headers={'origin':'https://example.com'}).status_code==403

def test_manual_review_requires_reason_and_is_audited():
 from backend.main import Audit
 login('officer')
 application=client.get('/api/credit-applications').json()[0]
 url=f"/api/credit-applications/{application['id']}"
 assert client.patch(url,json={'status':'Approved'}).status_code==422
 response=client.patch(url,json={'status':'Approved','reason':'Manually reviewed supporting documents'})
 assert response.status_code==200
 db=SessionLocal(); entry=db.query(Audit).filter_by(action='Manual application status change',entity_id=application['customer_id']).order_by(Audit.id.desc()).first()
 assert 'Manually reviewed supporting documents' in entry.details; db.close()
 login('reviewer'); assert client.patch(url,json={'status':'Rejected','reason':'Manual review reason'}).status_code==403

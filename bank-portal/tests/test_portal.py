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
 assert client.get('/api/integration/health').json()['status']=='ReTrace not connected'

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

def test_customer_portal_isolation_and_workflows():
 client.cookies.clear()
 assert client.get('/api/customer-portal/me').status_code==401
 assert client.post('/api/customer-portal/login',json={'username':'customer','customer_id':'MZ0001','password':'MintzsCustomer123!'}).status_code==200
 me=client.get('/api/customer-portal/me').json(); assert me['id']=='MZ0001'
 history=client.get('/api/customer-portal/history').json(); assert len(history)==6 and all(r['customer_id']=='MZ0001' for r in history)
 assert all(a['customer_id']=='MZ0001' for a in client.get('/api/customer-portal/applications').json())
 denied=client.post('/api/customer-portal/disputes',json={'record_id':7,'explanation':'This is not my record'})
 assert denied.status_code==404
 dispute=client.post('/api/customer-portal/disputes',json={'record_id':history[0]['id'],'explanation':'This repayment amount is incorrect'})
 assert dispute.status_code==200 and dispute.json()['status']=='Submitted'
 application=client.post('/api/customer-portal/applications',json={'amount':1000,'purpose':'Education','tenure':12,'consent':True})
 assert application.status_code==200 and application.json()['customer_id']=='MZ0001'
 assert client.post('/api/customer-portal/applications',json={'amount':1000,'purpose':'Education','tenure':12,'consent':False}).status_code==422
 assert client.get('/api/customer-portal/staff/disputes').status_code==401
 assert client.post('/api/customer-portal/logout').status_code==200
 assert client.get('/api/customer-portal/me').status_code==401
 login('officer'); assert any(d['id']==dispute.json()['id'] for d in client.get('/api/customer-portal/staff/disputes').json())


def test_customer_can_challenge_own_rejection():
 client.cookies.clear(); login('officer')
 a=client.post('/api/credit-applications',json={'customer_id':'MZ0001','amount':50000,'purpose':'Education','tenure':12,'consent':True}).json()
 assert client.patch(f"/api/credit-applications/{a['id']}",json={'status':'Rejected','reason':'Bank records need verification'}).status_code==200
 client.cookies.clear(); assert client.post('/api/customer-portal/login',json={'username':'customer','customer_id':'MZ0001','password':'MintzsCustomer123!'}).status_code==200
 app=next(x for x in client.get('/api/customer-portal/applications').json() if x['id']==a['id'])
 assert app['decision_reason']=='Bank records need verification' and app['model_trace'] is None
 challenge=client.post('/api/customer-portal/challenges',json={'application_id':a['id'],'explanation':'Please review my bank records again'})
 assert challenge.status_code==200
 assert client.post('/api/customer-portal/challenges',json={'application_id':999999,'explanation':'Please review this again'}).status_code==404
 client.cookies.clear(); login('officer')
 assert any(c['id']==challenge.json()['id'] for c in client.get('/api/customer-portal/staff/challenges').json())
 assert client.patch(f"/api/customer-portal/staff/challenges/{challenge.json()['id']}",json={'status':'Under review','reason':'Manual review started'}).status_code==200

def test_portals_share_records_and_new_personas_immediately():
 employee=TestClient(app); customer=TestClient(app)
 assert employee.post('/api/auth/login',json={'username':'admin','password':'MintzsDemo123!'}).status_code==200
 created=employee.post('/api/customers',json={'name':'Fictional Test','dob':'1990-04-05','gender':'Female','email':'persona@example.test','mobile':'5550109999','education':'Graduate','marital_status':'Single','employment':'Salaried','monthly_income':50000,'address':'101 Fictional Avenue'})
 assert created.status_code==200, created.text
 cid=created.json()['id']
 assert cid in [p['id'] for p in customer.get('/api/customer-portal/personas').json()]
 assert customer.post('/api/customer-portal/login',json={'username':'customer','customer_id':cid,'password':'MintzsCustomer123!'}).status_code==200
 assert customer.get('/api/customer-portal/me').json()['name']==employee.get(f'/api/customers/{cid}').json()['name']
 assert customer.get('/api/customer-portal/history').json()==[]
 loan=customer.post('/api/customer-portal/applications',json={'amount':25000,'purpose':'Education','tenure':12,'consent':True})
 assert loan.status_code==200
 aid=loan.json()['id']
 assert any(a['id']==aid and a['customer_id']==cid for a in employee.get('/api/credit-applications').json())
 assert employee.patch(f'/api/credit-applications/{aid}',json={'status':'Rejected','reason':'Manual review found missing documents'}).status_code==200
 shown=next(a for a in customer.get('/api/customer-portal/applications').json() if a['id']==aid)
 assert shown['status']=='Rejected' and shown['decision_reason']=='Manual review found missing documents'
 challenge=customer.post('/api/customer-portal/challenges',json={'application_id':aid,'explanation':'Please review the supplied documents again'}).json()
 assert any(c['id']==challenge['id'] and c['application_id']==aid for c in employee.get('/api/customer-portal/staff/challenges').json())
 assert employee.patch(f"/api/customer-portal/staff/challenges/{challenge['id']}",json={'status':'Under review','reason':'Checking the supplied documents'}).status_code==200
 assert next(c for c in customer.get('/api/customer-portal/challenges').json() if c['id']==challenge['id'])['status']=='Under review'

def test_both_portals_show_same_latest_financial_records():
 employee=TestClient(app); customer=TestClient(app)
 assert employee.post('/api/auth/login',json={'username':'admin','password':'MintzsDemo123!'}).status_code==200
 assert customer.post('/api/customer-portal/login',json={'username':'customer','customer_id':'MZ0002','password':'MintzsCustomer123!'}).status_code==200
 assert customer.get('/api/customer-portal/history').json()==employee.get('/api/customers/MZ0002/credit-history').json()
 original=employee.get('/api/customers/MZ0002/credit-history').json()[0]
 corrected=employee.post(f"/api/records/{original['id']}/corrections",json={'bill':original['bill'],'payment':original['payment']+5,'repayment_status':original['repayment_status'],'reason':'Verified corrected payment'})
 assert corrected.status_code==200
 assert customer.get('/api/customer-portal/history').json()==employee.get('/api/customers/MZ0002/credit-history').json()
 assert customer.get('/api/customer-portal/history').json()[0]['id']==corrected.json()['id']

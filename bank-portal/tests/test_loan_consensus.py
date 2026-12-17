"""Real EBM + XGBoost, both APIs, automatic routing, idempotency, and blind review privacy."""
import json
import os
import tempfile

os.environ['DATABASE_URL']='sqlite:///'+tempfile.mktemp(suffix='-consensus-test.db')
import bcrypt
import pytest
from fastapi.testclient import TestClient
from api.main import create_app
from core.engine import Engine
from core.loan_consensus import decide
from backend.main import app, SessionLocal, Customer, Account, CreditRecord, CreditApplication
from backend.customer_portal import CustomerCredential
from backend import loan_assessment, retrace_client

KEY='loan-consensus-test-service-key'


@pytest.fixture(scope='module')
def engine(): return Engine()


@pytest.fixture
def retrace(tmp_path,engine,monkeypatch):
    service=TestClient(create_app(str(tmp_path/'retrace.db'),str(tmp_path/'keys'),engine,api_key=KEY))
    calls=[]
    class Bridge:
        def call(self,method,path,actor=None,**kw):
            headers={'X-Service-Key':KEY,**(actor.headers() if actor else {}),**kw.pop('headers',{})}
            response=service.request(method,path,headers=headers,**kw)
            calls.append((method,path,response.status_code))
            if response.status_code>=400:
                raise retrace_client.RetraceError(response.status_code,str(response.json()),True)
            return response
    monkeypatch.setattr(retrace_client,'client',lambda:Bridge())
    return service,calls


def employee(role):
    client=TestClient(app)
    assert client.post('/api/auth/login',json={'username':role,'password':'MintzsDemo123!'}).status_code==200
    return client


SCENARIOS={
 'approve':(100000,[0]*6,[1000]*6,[1000]*6),
 'reject':(100000,[0,0,0,0,0,2],[42300,43900,45100,44600,46800,44200],[4200,3900,5100,6300,4700,46800]),
 'disagree':(300000,[0,0,0,1,0,0],[56800,55400,57200,57600,57900,57500],[5100,10300,11500,2700,11500,6400])}


def customer(kind):
    import secrets
    cid='PRIVATE-'+secrets.token_hex(4).upper();account='SECRET-'+secrets.token_hex(4).upper()
    limit,status,bills,paid=SCENARIOS[kind]
    with SessionLocal() as db:
        db.add(Customer(id=cid,pan='PAN-'+cid,name='Private Test Person',email='private@example.test',
            dob='1990-01-01',gender='Female',mobile='555-private',monthly_income=50000))
        db.flush();db.add(Account(id=account,customer_id=cid,credit_limit=limit,outstanding=bills[-1],status='Active'))
        db.add(CustomerCredential(customer_id=cid,password_hash=bcrypt.hashpw(b'MintzsCustomer123!',bcrypt.gensalt()).decode()))
        db.flush()
        for month,(s,b,p) in enumerate(zip(status,bills,paid),6):
            db.add(CreditRecord(customer_id=cid,account_id=account,month=f'2026-{month:02}',repayment_status=s,
                bill=b,payment=p,version=1,source='isolated test',created_at='2026-01-01'))
        db.commit()
    client=TestClient(app)
    assert client.post('/api/customer-portal/login',json={'username':'customer','password':'MintzsCustomer123!','customer_id':cid}).status_code==200
    return cid,account,client


@pytest.mark.parametrize('primary,second,outcome',[('Approve','Approve','approved'),('Decline','Decline','rejected'),
    ('Approve','Decline','review'),('Decline','Approve','review'),('Review','Review','review'),('Approve','Review','review'),('Approve',None,'review')])
def test_consensus_policy(primary,second,outcome):
    assert decide({'outcome':primary,'second_opinion':{'band':second} if second else None})[0]==outcome


@pytest.mark.parametrize('kind,status',[('approve','Approved'),('reject','Rejected'),('disagree','Under human review')])
def test_real_loan_workflow(retrace,kind,status):
    service,calls=retrace
    cid,account,person=customer(kind)
    response=person.post('/api/customer-portal/applications',json={'amount':100000,'tenure':24,'purpose':'Education','consent':True})
    assert response.status_code==200
    aid=response.json()['id']
    applications=person.get('/api/customer-portal/applications').json()
    loan=next(a for a in applications if a['id']==aid)
    assert loan['status']==status, (loan,calls)
    assert loan['assessment']['decision_id']
    assert employee('officer').patch(f'/api/credit-applications/{aid}',json={'status':'Approved','reason':'Cannot bypass blinded review'}).status_code==409
    with SessionLocal() as db:
        row=db.get(loan_assessment.Assessment,aid)
        review_id=row.review_id;result=json.loads(row.result_json)
        snapshot=json.loads(row.input_json)
    # A repeat returns the exact persisted decision and does not score again.
    before=service.get('/cases/'+result['case_id']+'/inbox',headers={'X-Service-Key':KEY,'X-Actor':'test','X-Role':'admin'}).json()
    again=service.post('/cases/'+result['case_id']+'/loan-assessment',json={'request_id':review_id},headers={'X-Service-Key':KEY,'X-Actor':'test','X-Role':'admin'})
    assert again.status_code==200 and again.json()==result
    after=service.get('/cases/'+result['case_id']+'/inbox',headers={'X-Service-Key':KEY,'X-Actor':'test','X-Role':'admin'}).json()
    assert before==after
    if kind!='disagree':
        assert person.get('/api/customer-portal/applications').json()[0]['decision_reason']
        assert employee('reviewer').get('/api/loan-reviews/'+review_id).status_code==404
        return
    reviewer=employee('reviewer')
    queue=reviewer.get('/api/loan-reviews');evidence=reviewer.get('/api/loan-reviews/'+review_id)
    assert evidence.status_code==200
    wire=queue.text+evidence.text
    for private in (cid,account,'Private Test Person','private@example.test','555-private','1990','Approve','Review band','probability','model','score','decision_id','purpose','gender','customer_id'):
        assert private not in wire,private
    assert set(evidence.json())=={'review_id','version','amount','tenure_months','credit_limit','records'}
    assert len(evidence.json()['records'])==6
    for role in ('admin','officer','auditor'):
        assert employee(role).get('/api/loan-reviews').status_code==403
    assert reviewer.get('/api/customers').status_code==403
    assert reviewer.get('/api/credit-applications').status_code==403
    done=reviewer.post('/api/loan-reviews/'+review_id+'/verdict',json={'version':evidence.json()['version'],'outcome':'Approved','reason':'Reviewed financial evidence independently'})
    assert done.status_code==200
    assert person.get('/api/customer-portal/applications').json()[0]['status']=='Approved'
    assert reviewer.post('/api/loan-reviews/'+review_id+'/verdict',json={'version':1,'outcome':'Rejected','reason':'A stale verdict'}).status_code==404


def test_service_failure_stays_pending(retrace,monkeypatch):
    cid,account,person=customer('approve')
    def unavailable(): raise retrace_client.RetraceError(503,'service key private',True)
    monkeypatch.setattr(retrace_client,'client',unavailable)
    response=person.post('/api/customer-portal/applications',json={'amount':10000,'tenure':12,'purpose':'Education','consent':True})
    loan=person.get('/api/customer-portal/applications').json()[0]
    assert loan['status']=='Awaiting AI assessment' and loan['assessment']['stage']=='Unavailable'
    assert 'private' not in loan['assessment']['message']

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


def apply(person):
    response=person.post('/api/customer-portal/applications',json={'amount':10000,'tenure':12,'purpose':'Education','consent':True})
    assert response.status_code==200,response.text
    return response.json()['id']


def test_timeline_and_challenge_uploads(retrace):
    import base64
    cid,_,person=customer('reject');aid=apply(person)
    timeline=person.get(f'/api/customer-portal/applications/{aid}/timeline').json()
    assert [e['label'] for e in timeline['events']]==['Application submitted','AI assessment queued','AI assessment started','Final decision']
    assert timeline['status']=='Rejected'
    _,_,other=customer('approve')
    assert other.get(f'/api/customer-portal/applications/{aid}/timeline').status_code==404
    challenge=person.post('/api/customer-portal/challenges',json={'application_id':aid,'explanation':'Please reconsider with the attached payment receipt.'}).json()
    payload={'challenge_id':challenge['id'],'content_base64':base64.b64encode(valid_pdf('Private Test Person private@example.test')).decode()}
    assert other.post('/api/customer-portal/evidence',json=payload).status_code==404
    assert person.post('/api/customer-portal/evidence',json={**payload,'content_base64':'@@@'}).status_code==422
    assert person.post('/api/customer-portal/evidence',json={**payload,'content_base64':base64.b64encode(b'<svg onload="bad">').decode()}).status_code==422
    assert person.post('/api/customer-portal/evidence',json={**payload,'content_base64':base64.b64encode(b'%PDF-'+b'x'*1048576).decode()}).status_code==413
    uploaded=person.post('/api/customer-portal/evidence',json=payload);assert uploaded.status_code==200,uploaded.text
    document=uploaded.json();did=document['id']
    assert 'Private Test Person' not in uploaded.text and 'content' not in document
    reviewer=employee('reviewer');officer=employee('officer')
    for path in ('/api/evidence',f'/api/evidence/{did}/original',f'/api/credit-applications/{aid}/timeline'):
        assert reviewer.get(path).status_code==403,path
    assert person.get(f'/api/evidence/{did}/original').status_code==401
    original=officer.get(f'/api/evidence/{did}/original');assert original.content.startswith(b'%PDF-')
    assert original.headers['cache-control']=='no-store'
    body={'version':1,'month':'2026-11','field':'paid','value':1000,'kind':'Payment receipt'}
    assert reviewer.put(f'/api/evidence/{did}/extract',json=body).status_code==403
    assert officer.put(f'/api/evidence/{did}/extract',json={**body,'customer_name':'Leaked'}).status_code==422
    prepared=officer.put(f'/api/evidence/{did}/extract',json=body)
    assert prepared.status_code==200 and prepared.json()['state']=='Ready'
    assert officer.put(f'/api/evidence/{did}/extract',json=body).status_code==409
    assert other.get('/api/customer-portal/evidence?challenge_id='+str(challenge['id'])).json()==[]
    updated=officer.patch('/api/customer-portal/staff/challenges/'+str(challenge['id']),json={'status':'Under review','reason':'Review supporting payment documents'})
    assert updated.status_code==200
    labels=[e['label'] for e in person.get(f'/api/customer-portal/applications/{aid}/timeline').json()['events']]
    assert labels[-3:]==['Application challenge submitted','Supporting evidence received','Application challenge updated']


def test_repeat_customer_requires_different_reviewer(retrace):
    from backend.casework import Participation
    from backend.main import Employee
    cid,_,person=customer('disagree');aid=apply(person)
    with SessionLocal() as db:
        review_id=db.get(loan_assessment.Assessment,aid).review_id
        reviewer=db.query(Employee).filter_by(username='reviewer').one()
        db.add(Participation(employee_id=reviewer.id,customer_id=cid,task='earlier-case',rationale='Prior independent decision',created_at='2026-01-01'));db.commit()
    client=employee('reviewer')
    assert review_id not in client.get('/api/loan-reviews').text
    assert client.get('/api/loan-reviews/'+review_id).status_code==403
    assert client.post('/api/loan-reviews/'+review_id+'/verdict',json={'version':1,'outcome':'Approved','reason':'Cannot review prior case'}).status_code==403


def test_record_upload_safe_extract_and_conflict(retrace):
    import base64
    from backend.casework import Participation
    from backend.main import Employee
    cid,_,person=customer('reject');aid=apply(person)
    loan=person.get('/api/customer-portal/applications').json()[0]
    statement=person.get('/api/customer-portal/retrace/decisions/'+loan['assessment']['decision_id']).json()
    record=statement['your_data']['records'][-1]
    response=person.post('/api/customer-portal/retrace/disputes',json={'request_id':'evidence-'+cid,'decision_id':loan['assessment']['decision_id'],'type':'record_dispute','target_id':record['record_id'],'target_version':record['version'],'claim':{'field':'paid','value':50000},'evidence_refs':[]})
    assert response.status_code==200,response.text
    dispute=response.json()['contest_id']
    doc=person.post('/api/customer-portal/evidence',json={'dispute_id':dispute,'content_base64':base64.b64encode(valid_pdf('PRIVATE PERSON ACCOUNT SECRET paid 50000')).decode()})
    assert doc.status_code==200,doc.text
    did=doc.json()['id'];officer=employee('officer')
    reviewer=employee('reviewer')
    earlier=reviewer.get('/api/retrace/disputes/'+dispute+'/verification').json()['version']
    blocked=reviewer.post('/api/retrace/disputes/'+dispute+'/verdict',json={'version':earlier,'verdict':'reject','rationale':'Cannot ignore pending document'})
    assert blocked.status_code==409
    assert officer.put('/api/evidence/'+did+'/extract',json={'version':1,'month':record['month'],'field':'paid','value':50000,'kind':'Bank statement'}).status_code==200
    reviewer=employee('reviewer')
    paths=['/api/retrace/disputes','/api/retrace/disputes/'+dispute+'/verification','/api/retrace/disputes/'+dispute+'/bank-evidence']
    responses=[reviewer.get(path) for path in paths]
    assert all(r.status_code==200 for r in responses),[(r.status_code,r.text) for r in responses]
    wire=''.join(r.text for r in responses)
    for secret in (cid,'Private Test Person','PRIVATE PERSON','SECRET','private@example','case_id','decision_id','score','predicted','outcome','isolated test'):
        assert secret not in wire,secret
    assert any(s['reference']==did and s['shows']==50000 for s in responses[-1].json()['statements'])
    stale=reviewer.post('/api/retrace/disputes/'+dispute+'/verdict',json={'version':earlier,'verdict':'accept','confirmation_ref':did,'rationale':'Old evidence version must fail'})
    assert stale.status_code==409
    assert reviewer.get('/api/retrace/disputes/'+dispute+'/impact').status_code==403
    assert reviewer.get('/api/retrace/disputes/'+dispute).status_code==403
    assert reviewer.get('/api/retrace/disputes/'+dispute+'/packet').status_code==403
    version=responses[1].json()['version']
    accepted=reviewer.post('/api/retrace/disputes/'+dispute+'/verdict',json={'version':version,'verdict':'accept','confirmation_ref':did,'rationale':'Prepared receipt matches the claimed payment'})
    assert accepted.status_code==200,accepted.text
    # A distinct task for the same customer is now a conflict.
    with SessionLocal() as db:
        u=db.query(Employee).filter_by(username='reviewer').one()
        assert db.query(Participation).filter_by(employee_id=u.id,customer_id=cid,task=dispute).count()==1
        db.add(Participation(employee_id=u.id,customer_id=cid,task='other-prior-case',rationale='Another decision',created_at='2026-01-01'));db.commit()
    assert dispute not in reviewer.get('/api/retrace/disputes').text
    for path in paths[1:]: assert reviewer.get(path).status_code==403
    assert reviewer.post('/api/retrace/disputes/'+dispute+'/verdict',json={'version':version,'verdict':'reject','rationale':'Conflicted repeat'}).status_code==403


@pytest.mark.parametrize('exposure',['profile','model','directory'])
def test_prior_identified_access_blocks_role_changed_reviewer(retrace,exposure):
    import secrets
    from backend.main import Employee
    cid,_,person=customer('disagree');aid=apply(person)
    username='staff-'+secrets.token_hex(4)
    with SessionLocal() as db:
        user=Employee(username=username,name='Independent test employee',role='officer',password_hash=bcrypt.hashpw(b'MintzsDemo123!',bcrypt.gensalt()).decode())
        db.add(user);db.commit();uid=user.id
        review_id=db.get(loan_assessment.Assessment,aid).review_id
    client=TestClient(app)
    assert client.post('/api/auth/login',json={'username':username,'password':'MintzsDemo123!'}).status_code==200
    if exposure=='profile': response=client.get('/api/customers/'+cid)
    elif exposure=='model': response=client.get('/api/retrace/customers/'+cid+'/inbox')
    else: response=client.get('/api/credit-applications')
    assert response.status_code==200
    with SessionLocal() as db:
        db.get(Employee,uid).role='reviewer';db.commit()
    assert client.get('/api/auth/me').status_code==401
    assert client.post('/api/auth/login',json={'username':username,'password':'MintzsDemo123!'}).status_code==200
    assert review_id not in client.get('/api/loan-reviews').text
    assert client.get('/api/loan-reviews/'+review_id).status_code==403
    assert client.post('/api/loan-reviews/'+review_id+'/verdict',json={'version':1,'outcome':'Approved','reason':'Should be blocked'}).status_code==403


def test_accountability_proxy_roles(retrace):
    reviewer=employee('reviewer')
    assert reviewer.get('/api/retrace/fairness/report').status_code==403
    assert reviewer.get('/api/retrace/disputes/not-a-case/story').status_code==403
    for role in ('admin','officer','auditor'):
        response=employee(role).get('/api/retrace/fairness/report')
        assert response.status_code==200,response.text
        assert response.json()['n']==4500


def valid_pdf(metadata='Fictional test evidence'):
    import io
    from pypdf import PdfWriter
    buffer=io.BytesIO();pdf=PdfWriter();pdf.add_blank_page(width=100,height=100);pdf.add_metadata({'/Author':metadata});pdf.write(buffer)
    return buffer.getvalue()

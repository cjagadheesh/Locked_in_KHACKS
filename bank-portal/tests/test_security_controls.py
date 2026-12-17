"""Security acceptance tests; temporary accounts, documents and security state only."""
import base64,hashlib,secrets,time
import bcrypt
import pytest
from fastapi.testclient import TestClient
from core import security
from backend.main import app,SessionLocal,Employee,CreditApplication
from backend.customer_portal import ApplicationChallenge
from backend.casework import Document
from backend import document_security
from test_loan_consensus import customer,employee,valid_pdf


def test_csrf_browser_login_and_cross_origin():
    client=TestClient(app);origin={'Origin':'http://localhost:5173'}
    credentials={'username':'admin','password':'MintzsDemo123!'}
    refused=client.post('/api/auth/login',json=credentials,headers=origin)
    assert refused.status_code==403 and refused.json()['code']=='csrf_required'
    token=client.get('/api/security/csrf');assert token.status_code==200
    assert 'HttpOnly' in token.headers['set-cookie']
    headers={**origin,'X-CSRF-Token':token.json()['token']}
    assert client.post('/api/auth/login',json=credentials,headers=headers).status_code==200
    assert client.post('/api/auth/logout',headers={**headers,'Origin':'https://evil.example'}).status_code==403
    assert client.post('/api/auth/logout',headers=headers).status_code==200
    assert client.get('/api/auth/me').status_code==401


def test_role_and_passphrase_change_invalidate_sessions():
    username='security-'+secrets.token_hex(4)
    with SessionLocal() as db:
        u=Employee(username=username,name='Security test',role='officer',password_hash=bcrypt.hashpw(b'A unique testing phrase 2026!',bcrypt.gensalt()).decode());db.add(u);db.commit();uid=u.id
    client=TestClient(app)
    assert client.post('/api/auth/login',json={'username':username,'password':'A unique testing phrase 2026!'}).status_code==200
    with SessionLocal() as db:db.get(Employee,uid).role='reviewer';db.commit()
    assert client.get('/api/auth/me').status_code==401
    assert client.post('/api/auth/login',json={'username':username,'password':'A unique testing phrase 2026!'}).status_code==200
    other=TestClient(app);assert other.post('/api/auth/login',json={'username':username,'password':'A unique testing phrase 2026!'}).status_code==200
    changed=client.post('/api/auth/password',json={'current_password':'A unique testing phrase 2026!','new_password':'Another secure test phrase 2026!'})
    assert changed.status_code==200,changed.text
    assert other.get('/api/auth/me').status_code==401
    assert client.get('/api/auth/me').status_code==401


def test_mfa_enrollment_replay_and_idle_expiry(monkeypatch):
    client=employee('auditor')
    enroll=client.post('/api/auth/mfa/enroll',json={'password':'MintzsDemo123!'})
    assert enroll.status_code==200,enroll.text
    seed=enroll.json()['secret'];step=int(time.time())//30
    confirmed=client.post('/api/auth/mfa/confirm',json={'code':security.totp_code(seed,step)})
    assert confirmed.status_code==200,confirmed.text
    assert client.get('/api/auth/me').status_code==401
    body={'username':'auditor','password':'MintzsDemo123!','otp':security.totp_code(seed,step)}
    assert client.post('/api/auth/login',json=body).status_code==401  # consumed enrollment code
    body['otp']=security.totp_code(seed,step+1)
    assert client.post('/api/auth/login',json=body).status_code==200
    assert client.post('/api/auth/login',json=body).status_code==401  # replay rejected
    with security.connection() as c:c.execute('UPDATE sessions SET seen=?',(time.time()-1900,))
    assert client.get('/api/auth/me').status_code==401
    with security.connection() as c:
        assert seed not in c.execute('SELECT totp FROM accounts').fetchone()[0]
        assert seed not in ''.join(r[0] for r in c.execute('SELECT metadata FROM security_event'))


def test_persistent_limits_and_append_only_audit():
    assert security.allow('restart-surviving-limit',1,60)
    assert not security.allow('restart-surviving-limit',1,60)
    security.audit('security_test','sensitive@example.test')
    with security.connection() as c:
        row=c.execute('SELECT * FROM security_event ORDER BY id DESC LIMIT 1').fetchone()
        assert 'sensitive@example.test' not in row['subject_hash']
        with pytest.raises(Exception,match='Append-only'):c.execute('DELETE FROM security_event')


def test_evidence_encryption_quarantine_and_rescan(monkeypatch):
    cid,_,person=customer('reject')
    with SessionLocal() as db:
        a=CreditApplication(customer_id=cid,amount=1000,purpose='Security test',tenure=12,application_date='2026-12-18',consent=1,status='Rejected');db.add(a);db.flush()
        ch=ApplicationChallenge(customer_id=cid,application_id=a.id,explanation='Security evidence fixture',status='Submitted',created_at='2026-12-18');db.add(ch);db.commit();challenge_id=ch.id
    content=valid_pdf('Private encrypted evidence')
    monkeypatch.setattr(document_security,'scan',lambda data:'unavailable')
    uploaded=person.post('/api/customer-portal/evidence',json={'challenge_id':challenge_id,'content_base64':base64.b64encode(content).decode()})
    assert uploaded.status_code==200,uploaded.text
    doc=uploaded.json();assert doc['state']=='Quarantined'
    with SessionLocal() as db:
        stored=db.get(Document,doc['id']);assert stored.content.startswith(b'SEC1:') and b'Private encrypted evidence' not in stored.content
        assert security.decrypt(stored.content)==content
    officer=employee('officer')
    assert officer.get('/api/evidence/'+doc['id']+'/original').status_code==409
    monkeypatch.setattr(document_security,'scan',lambda data:'clean')
    rescanned=officer.post('/api/evidence/'+doc['id']+'/scan');assert rescanned.status_code==200
    assert officer.get('/api/evidence/'+doc['id']+'/original').content==content
    with SessionLocal() as db:
        stored=db.get(Document,doc['id']);stored.content=stored.content[:-1]+bytes([stored.content[-1]^1]);db.commit()
    # Tampering is never returned as a valid original.
    assert officer.get('/api/evidence/'+doc['id']+'/original').status_code==409

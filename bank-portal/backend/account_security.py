"""Self-service passphrase/MFA changes and restricted security monitoring."""
import base64
import hashlib
import secrets
import time
from urllib.parse import quote
import bcrypt
from fastapi import Depends, HTTPException, Response
from pydantic import BaseModel,Field
from sqlalchemy.orm import Session
from backend.main import app,getdb,current,roles,LoginSession
from backend.customer_portal import customer_auth,CustomerCredential,CustomerSession
from backend.security_controls import password_policy
from core import security

class PasswordChange(BaseModel):
    current_password:str=Field(max_length=72)
    new_password:str=Field(max_length=72)
    otp:str=Field(default='',max_length=6)

class PasswordConfirm(BaseModel):password:str=Field(max_length=72)
class OTP(BaseModel):code:str=Field(pattern=r'^\d{6}$')

def owner(kind,db,u):
    if kind=='staff':return 'staff:'+str(u.id),u,u.username
    credential=db.get(CustomerCredential,u.id)
    info=security.account('customer:'+u.id)
    return 'customer:'+u.id,credential,info['username'] if info else u.id

def check_password(value,stored):
    return len(value.encode())<=72 and bcrypt.checkpw(value.encode(),stored.encode())

def clear_sessions(db,subject,response):
    kind,identifier=subject.split(':',1)
    if kind=='staff':db.query(LoginSession).filter_by(employee_id=int(identifier)).delete()
    else:db.query(CustomerSession).filter_by(customer_id=identifier).delete()
    security.revoke(subject);db.commit()
    response.delete_cookie('mintzs_session' if kind=='staff' else 'mintzs_customer_session')

def register(kind,prefix,dependency):
    @app.get(prefix+'/security',name=kind+'_account_security')
    def status(db:Session=Depends(getdb),u=Depends(dependency)):
        subject,credential,username=owner(kind,db,u);info=security.account(subject)
        return {'mfa_enabled':bool(info and info['totp']),'username':username,'demo_mode':not security.production(),'role':getattr(u,'role','customer')}
    @app.post(prefix+'/password',name=kind+'_password_change')
    def change(body:PasswordChange,response:Response,db:Session=Depends(getdb),u=Depends(dependency)):
        subject,credential,_=owner(kind,db,u)
        if not security.allow('password-change:'+subject,5,300):raise HTTPException(429,'Try again later')
        if not check_password(body.current_password,credential.password_hash):raise HTTPException(401,'Current credentials did not match')
        info=security.account(subject)
        if info and info['totp'] and not security.verify_totp(subject,body.otp):raise HTTPException(401,'Authentication code did not match')
        password_policy(body.new_password)
        if check_password(body.new_password,credential.password_hash):raise HTTPException(422,'Choose a different passphrase')
        credential.password_hash=bcrypt.hashpw(body.new_password.encode(),bcrypt.gensalt()).decode();db.commit()
        security.audit('password_changed',subject);clear_sessions(db,subject,response)
        return {'ok':True,'message':'Passphrase changed. Sign in again on all devices.'}
    @app.post(prefix+'/mfa/enroll',name=kind+'_mfa_enroll')
    def enroll(body:PasswordConfirm,db:Session=Depends(getdb),u=Depends(dependency)):
        subject,credential,username=owner(kind,db,u)
        if not security.allow('mfa-enroll:'+subject,5,300):raise HTTPException(429,'Try again later')
        if not check_password(body.password,credential.password_hash):raise HTTPException(401,'Current credentials did not match')
        info=security.account(subject)
        if info and info['totp']:raise HTTPException(409,'MFA is already enabled. An operator must verify your identity for recovery.')
        key=base64.b32encode(secrets.token_bytes(20)).decode().rstrip('=')
        with security.connection() as c:
            c.execute('INSERT OR REPLACE INTO mfa_pending VALUES(?,?,?)',(subject,security.encrypt(key.encode()).decode(),time.time()+300))
        security.audit('mfa_enrollment_started',subject)
        return {'secret':key,'uri':'otpauth://totp/'+quote('Mintzs:'+username,safe='')+'?secret='+key+'&issuer=Mintzs&digits=6&period=30','expires_seconds':300}
    @app.post(prefix+'/mfa/confirm',name=kind+'_mfa_confirm')
    def confirm(body:OTP,response:Response,db:Session=Depends(getdb),u=Depends(dependency)):
        subject,_,username=owner(kind,db,u)
        if not security.allow('mfa-confirm:'+subject,5,300):raise HTTPException(429,'Try again later')
        with security.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            pending=c.execute('SELECT * FROM mfa_pending WHERE subject=?',(subject,)).fetchone()
            if not pending or pending['expires']<time.time():raise HTTPException(409,'Enrollment expired. Start again.')
            key=security.decrypt(pending['secret'].encode()).decode();step=int(time.time())//30
            matched=next((s for s in (step-1,step,step+1) if secrets.compare_digest(security.totp_code(key,s),body.code)),None)
            if matched is None:raise HTTPException(422,'Authentication code did not match')
            if not c.execute('SELECT 1 FROM accounts WHERE subject=?',(subject,)).fetchone():
                # Customer shared-demo aliases are never reused as individual account usernames.
                username=('customer-'+subject.split(':',1)[1]).lower() if kind=='customer' and not security.production() else username.lower()
                c.execute('INSERT INTO accounts(subject,username,totp,last_step) VALUES(?,?,?,?)',(subject,username,pending['secret'],matched))
            else:c.execute('UPDATE accounts SET totp=?,last_step=? WHERE subject=?',(pending['secret'],matched,subject))
            c.execute('DELETE FROM mfa_pending WHERE subject=?',(subject,))
        security.audit('mfa_enabled',subject);clear_sessions(db,subject,response)
        return {'ok':True,'message':'MFA enabled. Sign in using the next authenticator code.'}
    @app.post(prefix+'/sessions/revoke',name=kind+'_sessions_revoke')
    def revoke(response:Response,db:Session=Depends(getdb),u=Depends(dependency)):
        subject,_,_=owner(kind,db,u);clear_sessions(db,subject,response);security.audit('sessions_revoked',subject)
        return {'ok':True}

register('staff','/api/auth',current)
register('customer','/api/customer-portal',customer_auth)

@app.get('/api/security/status')
def security_status(u=Depends(roles('admin'))):
    with security.connection() as c:
        pending=c.execute('SELECT count(*) FROM outbox WHERE sent=0').fetchone()[0]
        events=[dict(r) for r in c.execute('SELECT id,at,event,metadata FROM security_event ORDER BY id DESC LIMIT 30')]
    return {'mode':'production' if security.production() else 'demo','audit_backlog':pending,
        'audit_collector_configured':bool(__import__('os').getenv('SECURITY_AUDIT_URL')),
        'scanner_configured':bool(__import__('os').getenv('CLAMD_HOST')),'events':events}

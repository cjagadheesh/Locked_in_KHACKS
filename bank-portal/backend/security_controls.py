"""Bank HTTP hardening and identity/session controls."""
import base64
import hashlib
import hmac
import os
import secrets
import threading
import time
from fastapi import Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from starlette.middleware.trustedhost import TrustedHostMiddleware
from core import security

DEMO_PASSWORDS=('MintzsDemo123!','MintzsCustomer123!')
DUMMY_HASH=__import__('bcrypt').hashpw(secrets.token_bytes(32),__import__('bcrypt').gensalt()).decode()

def fingerprint(user):
    return hashlib.sha256((user.password_hash+'|'+str(getattr(user,'role','customer'))).encode()).hexdigest()

def password_policy(password):
    if len(password)<15 or len(password.encode())>72 or password in DEMO_PASSWORDS:
        raise HTTPException(422,'Use a unique passphrase of 15 or more characters (maximum 72 UTF-8 bytes)')

def mfa(subject,code,staff=False):
    info=security.account(subject)
    if (info and not info['active']) or (security.production() and not info):raise HTTPException(401,'Invalid credentials')
    if info and info['totp']:
        if not security.verify_totp(subject,code):raise HTTPException(401,'Invalid credentials or authentication code')
    elif security.production() and staff:raise HTTPException(401,'Staff MFA must be provisioned')

def origins():
    return os.getenv('BANK_ALLOWED_ORIGINS','http://localhost:5173,http://127.0.0.1:5173,http://localhost:5174,http://127.0.0.1:5174').split(',')

def install(app):
    hosts=os.getenv('BANK_ALLOWED_HOSTS','localhost,127.0.0.1,testserver').split(',')
    app.add_middleware(TrustedHostMiddleware,allowed_hosts=hosts)
    csrf_cookie='__Host-mintzs_csrf' if security.production() else 'mintzs_csrf'
    @app.get('/api/security/config')
    def config():return {'demo_mode':not security.production(),'staff_mfa_required':security.production()}
    @app.get('/api/security/csrf')
    def csrf(request:Request,response:Response):
        token=request.cookies.get(csrf_cookie)
        if not token or len(token)!=64:token=secrets.token_hex(32)
        response.set_cookie(csrf_cookie,token,httponly=True,secure=security.production() or os.getenv('COOKIE_SECURE')=='true',samesite='strict',path='/',max_age=28800)
        response.headers['Cache-Control']='no-store'
        return {'token':token}
    @app.middleware('http')
    async def protection(request:Request,call_next):
        ip=request.client.host if request.client else 'unknown';path=request.url.path
        if not security.production() and ip not in ('127.0.0.1','::1','testclient','testserver'):
            return JSONResponse({'detail':'Demo mode is available only on this machine'},status_code=403)
        if security.production() and request.url.scheme!='https':return JSONResponse({'detail':'HTTPS is required'},status_code=403)
        write=request.method in ('POST','PUT','PATCH','DELETE')
        if write and security.production() and security.audit_health()['oldest_seconds']>60:return JSONResponse({'detail':'Security audit export is unavailable; try again later'},status_code=503)
        origin=request.headers.get('origin')
        if write and origin and origin not in origins():
            security.audit('blocked_origin',ip);return JSONResponse({'detail':'Origin not allowed'},status_code=403)
        if write and (security.production() or origin or request.headers.get('sec-fetch-site')):
            cookie=request.cookies.get(csrf_cookie,'');token=request.headers.get('x-csrf-token','')
            if not cookie or len(cookie)!=64 or not hmac.compare_digest(cookie,token):
                security.audit('csrf_rejected',ip);return JSONResponse({'detail':'Refresh the page security token','code':'csrf_required'},status_code=403)
        # Fixed windows are persisted across restarts and shared by local workers.
        category='login' if path.endswith('/login') else 'upload' if path=='/api/customer-portal/evidence' and write else 'inference' if path.endswith(('/retry','/decide','/preview')) and write else 'api'
        maximum={'login':20,'upload':15,'inference':30,'api':600}[category]
        if not security.allow('bank:'+category+':'+ip,maximum,60):
            security.audit('rate_limit',ip,{'category':category});return JSONResponse({'detail':'Too many requests. Try again shortly.'},status_code=429,headers={'Retry-After':'60'})
        response=await call_next(request)
        response.headers['X-Content-Type-Options']='nosniff';response.headers['X-Frame-Options']='DENY'
        response.headers['Referrer-Policy']='no-referrer';response.headers['Permissions-Policy']='camera=(), microphone=(), geolocation=()'
        response.headers['Cache-Control']='no-store'
        response.headers['Content-Security-Policy']="default-src 'none'; frame-ancestors 'none'; base-uri 'none'"
        if security.production():response.headers['Strict-Transport-Security']='max-age=31536000; includeSubDomains'
        if response.status_code in (401,403,409,422,429) or write or getattr(request.state,'security_subject',None):
            route=getattr(request.scope.get('route'),'path','unmatched')
            security.audit('http_security' if response.status_code>=400 else 'http_write' if write else 'http_read',getattr(request.state,'security_subject',ip),{'route':route,'status':response.status_code,'method':request.method})
        return response
    @app.on_event('startup')
    def startup():
        security.validate_production('bank')
        if security.production():
            from backend.main import SessionLocal,Employee
            from backend.customer_portal import CustomerCredential
            import bcrypt
            with SessionLocal() as db:
                for u in db.query(Employee):
                    info=security.account('staff:'+str(u.id))
                    if not info or (info['active'] and (not info['totp'] or any(bcrypt.checkpw(p.encode(),u.password_hash.encode()) for p in DEMO_PASSWORDS))):
                        raise RuntimeError('Provision individual staff accounts with MFA or explicitly deactivate legacy accounts')
                for u in db.query(CustomerCredential):
                    info=security.account('customer:'+u.customer_id)
                    if not info or (info['active'] and any(bcrypt.checkpw(p.encode(),u.password_hash.encode()) for p in DEMO_PASSWORDS)):
                        raise RuntimeError('Provision individual customer credentials or explicitly deactivate legacy demo accounts')
            from backend.document_security import scanner_ping
            scanner_ping()
            security.audit('bank_production_startup');security.flush_audit()
            from backend.casework import Document
            with SessionLocal() as db:
                if any(not d.content.startswith(b'SEC1:') for d in db.query(Document)):
                    raise RuntimeError('Migrate plaintext evidence before production startup')
        app.state.audit_stop=threading.Event()
        def export():
            while not app.state.audit_stop.wait(5):
                try:security.flush_audit()
                except Exception:pass  # durable outbox retained; status endpoint reports backlog
        thread=threading.Thread(target=export,daemon=True);thread.start()
    @app.on_event('shutdown')
    def shutdown():
        if hasattr(app.state,'audit_stop'):app.state.audit_stop.set()

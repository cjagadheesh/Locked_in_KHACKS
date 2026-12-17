"""Shared persistent abuse limits, authenticated encryption and security audit outbox.

Production secrets are mounted files. Demo keys are generated locally, never committed.
"""
import base64
import hashlib
import hmac
import json
import os
from pathlib import Path
import secrets
import sqlite3
import struct
import time
from contextlib import contextmanager

from cryptography.fernet import Fernet, MultiFernet


def production(): return os.getenv('APP_ENV','demo')=='production'

def secret(name,default=None):
    path=os.getenv(name+'_FILE')
    if path:
        p=Path(path)
        if p.stat().st_mode & 0o077: raise RuntimeError(f'{name}_FILE must have mode 600 or 400')
        return p.read_text().strip()
    if production() and os.getenv(name): raise RuntimeError(f'Use a mounted {name}_FILE in production')
    return os.getenv(name,default)


def state_path():
    configured=os.getenv('SECURITY_DB')
    if configured:return Path(configured)
    url=os.getenv('DATABASE_URL','sqlite:///./mintzs.db')
    if url.startswith('sqlite:///') and ':memory:' not in url:
        return Path(url[10:]+'.security.db')
    return Path('.security/security.db')


@contextmanager
def connection():
    path=state_path();path.parent.mkdir(parents=True,exist_ok=True)
    c=sqlite3.connect(path,timeout=10);c.row_factory=sqlite3.Row
    os.chmod(path,0o600)
    c.executescript('''
    PRAGMA journal_mode=WAL;
    CREATE TABLE IF NOT EXISTS limits(key TEXT PRIMARY KEY,window INTEGER,n INTEGER);
    CREATE TABLE IF NOT EXISTS accounts(subject TEXT PRIMARY KEY,username TEXT UNIQUE,active INTEGER NOT NULL DEFAULT 1,totp TEXT,last_step INTEGER NOT NULL DEFAULT -1);
    CREATE TABLE IF NOT EXISTS mfa_pending(subject TEXT PRIMARY KEY,secret TEXT,expires REAL);
    CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY,subject TEXT,fingerprint TEXT,seen REAL,created REAL);
    CREATE TABLE IF NOT EXISTS security_event(id INTEGER PRIMARY KEY,at REAL,event TEXT,subject_hash TEXT,metadata TEXT,previous TEXT,digest TEXT);
    CREATE TABLE IF NOT EXISTS outbox(event_id INTEGER PRIMARY KEY,sent INTEGER NOT NULL DEFAULT 0);
    CREATE TRIGGER IF NOT EXISTS immutable_security_update BEFORE UPDATE ON security_event BEGIN SELECT RAISE(ABORT,'Append-only security log'); END;
    CREATE TRIGGER IF NOT EXISTS immutable_security_delete BEFORE DELETE ON security_event BEGIN SELECT RAISE(ABORT,'Append-only security log'); END;
    ''')
    try:yield c;c.commit()
    finally:c.close()


def encryption_keys():
    configured=secret('DATA_ENCRYPTION_KEYS')
    if configured:return [x.strip().encode() for x in configured.split(',')]
    if production():raise RuntimeError('DATA_ENCRYPTION_KEYS_FILE is required')
    path=state_path().with_suffix('.key')
    if not path.exists():
        path.parent.mkdir(parents=True,exist_ok=True)
        try:
            with os.fdopen(os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600),'wb') as f:f.write(Fernet.generate_key())
        except FileExistsError:pass
    if path.stat().st_mode & 0o077:raise RuntimeError('Data encryption key must have mode 600')
    return [path.read_bytes().strip()]


def encrypt(data):return b'SEC1:'+MultiFernet([Fernet(k) for k in encryption_keys()]).encrypt(data)

def decrypt(data):
    if not data.startswith(b'SEC1:'):
        if production():raise ValueError('Plaintext evidence requires migration')
        return data
    return MultiFernet([Fernet(k) for k in encryption_keys()]).decrypt(data[5:])


def digest_subject(subject):return hmac.new(base64.urlsafe_b64decode(encryption_keys()[0]),str(subject).encode(),hashlib.sha256).hexdigest()


def audit(event,subject='anonymous',metadata=None):
    # Never log passwords, OTPs, service keys, evidence content, raw identifiers or request bodies.
    meta=json.dumps(metadata or {},sort_keys=True,separators=(',',':'));at=time.time();who=digest_subject(subject)
    with connection() as c:
        c.execute('BEGIN IMMEDIATE')
        last=c.execute('SELECT digest FROM security_event ORDER BY id DESC LIMIT 1').fetchone()
        previous=last[0] if last else ''
        body=json.dumps([at,event,who,meta,previous],separators=(',',':'))
        signature=hmac.new(base64.urlsafe_b64decode(encryption_keys()[0]),body.encode(),hashlib.sha256).hexdigest()
        row=c.execute('INSERT INTO security_event(at,event,subject_hash,metadata,previous,digest) VALUES(?,?,?,?,?,?)',(at,event,who,meta,previous,signature))
        c.execute('INSERT INTO outbox(event_id) VALUES(?)',(row.lastrowid,))


def flush_audit():
    import httpx
    url=os.getenv('SECURITY_AUDIT_URL');token=secret('SECURITY_AUDIT_TOKEN')
    if not url:return 0
    if not token:raise RuntimeError('Audit collector credential is required')
    if not url.startswith('https://'):raise RuntimeError('Audit collector requires HTTPS')
    with connection() as c:
        rows=c.execute('SELECT e.* FROM security_event e JOIN outbox o ON o.event_id=e.id WHERE o.sent=0 ORDER BY e.id LIMIT 100').fetchall()
        payload=[dict(r) for r in rows]
        if not payload:return 0
        r=httpx.post(url,json={'events':payload},headers={'Authorization':'Bearer '+token},timeout=5,trust_env=False,follow_redirects=False)
        r.raise_for_status()
        c.executemany('UPDATE outbox SET sent=1 WHERE event_id=?',[(r['id'],) for r in rows])
        return len(rows)


def allow(key,maximum,seconds):
    hashed=hashlib.sha256(key.encode()).hexdigest();window=int(time.time())//seconds
    with connection() as c:
        c.execute('BEGIN IMMEDIATE')
        row=c.execute('SELECT window,n FROM limits WHERE key=?',(hashed,)).fetchone()
        n=row['n']+1 if row and row['window']==window else 1
        c.execute('INSERT OR REPLACE INTO limits VALUES(?,?,?)',(hashed,window,n))
        return n<=maximum


def totp_code(key,step):
    raw=base64.b32decode(key+'='*((-len(key))%8));mac=hmac.new(raw,struct.pack('>Q',step),hashlib.sha1).digest();offset=mac[-1]&15
    return str((struct.unpack('>I',mac[offset:offset+4])[0]&0x7fffffff)%1000000).zfill(6)


def verify_totp(subject,code):
    if not code or not code.isdigit() or len(code)!=6:return False
    with connection() as c:
        c.execute('BEGIN IMMEDIATE')
        row=c.execute('SELECT totp,last_step FROM accounts WHERE subject=? AND active=1',(subject,)).fetchone()
        if not row or not row['totp']:return False
        key=decrypt(row['totp'].encode()).decode();step=int(time.time())//30
        for candidate in (step,step-1,step+1):
            if candidate>row['last_step'] and hmac.compare_digest(totp_code(key,candidate),code):
                c.execute('UPDATE accounts SET last_step=? WHERE subject=?',(candidate,subject));return True
    return False


def account(subject):
    with connection() as c:
        row=c.execute('SELECT * FROM accounts WHERE subject=?',(subject,)).fetchone()
        return dict(row) if row else None


def revoke(subject):
    with connection() as c:c.execute('DELETE FROM sessions WHERE subject=?',(subject,))


def check_session(token_hash,subject,fingerprint,created=None):
    now=time.time();info=account(subject)
    if (info and not info['active']) or (production() and not info):return False
    with connection() as c:
        row=c.execute('SELECT * FROM sessions WHERE token=?',(token_hash,)).fetchone()
        if not row:
            return False
        valid=(row['subject']==subject and hmac.compare_digest(row['fingerprint'],fingerprint) and now-row['seen']<int(os.getenv('SESSION_IDLE_SECONDS','1800')) and now-row['created']<28800)
        if not valid:c.execute('DELETE FROM sessions WHERE token=?',(token_hash,));return False
        c.execute('UPDATE sessions SET seen=? WHERE token=?',(now,token_hash));return True


def new_session(token_hash,subject,fingerprint):
    with connection() as c:c.execute('INSERT OR REPLACE INTO sessions VALUES(?,?,?,?,?)',(token_hash,subject,fingerprint,time.time(),time.time()))


def validate_production(service):
    if os.getenv('APP_ENV','demo') not in ('demo','test','production'):raise RuntimeError('Unknown APP_ENV')
    if not production():return
    if not os.getenv('SECURITY_DB'):raise RuntimeError('SECURITY_DB is required in production')
    encryption_keys()
    for name in ('SECURITY_AUDIT_URL','SECURITY_AUDIT_TOKEN_FILE','MODEL_TRUSTED_PUBLIC_KEY_FILE','MODEL_SIGNATURE_FILE'):
        if not os.getenv(name):raise RuntimeError(name+' is required in production')
    if not os.getenv('SECURITY_AUDIT_URL','').startswith('https://'):raise RuntimeError('Audit collector must use TLS')
    if os.getenv('ENCRYPTED_STORAGE_CONFIRMED')!='true':raise RuntimeError('Provision encrypted persistent volumes before deployment')
    if service=='bank':
        if os.getenv('COOKIE_SECURE')!='true':raise RuntimeError('Secure cookies are required')
        if not os.getenv('BANK_ALLOWED_ORIGINS') or not all(x.startswith('https://') for x in os.getenv('BANK_ALLOWED_ORIGINS','').split(',')):raise RuntimeError('Configure HTTPS BANK_ALLOWED_ORIGINS')
        if not os.getenv('BANK_ALLOWED_HOSTS') or '*' in os.getenv('BANK_ALLOWED_HOSTS',''):raise RuntimeError('Configure BANK_ALLOWED_HOSTS')
        if not os.getenv('RETRACE_BASE_URL','').startswith('https://'):raise RuntimeError('ReTrace service connection must use TLS')
        if not os.getenv('CLAMD_HOST'):raise RuntimeError('A private ClamAV scanner is required')
        # The volume itself must be provisioned encrypted by the deployment operator.
        if os.getenv('ENCRYPTED_STORAGE_CONFIRMED')!='true':raise RuntimeError('Provision encrypted persistent volumes before deployment')


def audit_health():
    with connection() as c:
        row=c.execute('SELECT count(*),min(e.at) FROM outbox o JOIN security_event e ON e.id=o.event_id WHERE o.sent=0').fetchone()
    return {'pending':row[0],'oldest_seconds':time.time()-row[1] if row[1] else 0}

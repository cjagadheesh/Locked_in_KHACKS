"""ClamAV INSTREAM scanning plus bounded parsing; originals stay encrypted and quarantined until checked."""
import hashlib
import json
import os
from pathlib import Path
import socket
import struct
import subprocess
import sys
from fastapi import HTTPException
from core import security


def inspect(data):
    try:
        result=subprocess.run([sys.executable,str(Path(__file__).with_name('document_worker.py'))],input=data,capture_output=True,timeout=8)
        value=json.loads(result.stdout)
        if result.returncode or 'error' in value:raise ValueError()
        return value['mime']
    except (ValueError,subprocess.TimeoutExpired,KeyError):
        security.audit('upload_format_rejected')
        raise HTTPException(422,'Document validation failed. Use a static PDF, PNG or JPEG without active content.')


def scanner_ping():
    host=os.getenv('CLAMD_HOST')
    if not host:raise RuntimeError('ClamAV is not configured')
    with socket.create_connection((host,int(os.getenv('CLAMD_PORT','3310'))),timeout=5) as s:
        s.sendall(b'zPING\0');reply=s.recv(128)
    if b'PONG' not in reply:raise RuntimeError('ClamAV is not available')


def scan(data):
    host=os.getenv('CLAMD_HOST')
    if not host:return 'unscanned-demo' if not security.production() else 'unavailable'
    try:
        with socket.create_connection((host,int(os.getenv('CLAMD_PORT','3310'))),timeout=10) as s:
            s.sendall(b'zINSTREAM\0')
            for start in range(0,len(data),65536):
                chunk=data[start:start+65536];s.sendall(struct.pack('>I',len(chunk))+chunk)
            s.sendall(struct.pack('>I',0));reply=b''
            while b'\0' not in reply and len(reply)<4096:
                chunk=s.recv(4096)
                if not chunk:break
                reply+=chunk
        if b'FOUND' in reply:return 'malicious'
        return 'clean' if reply.strip(b'\0\r\n ').endswith(b': OK') else 'unavailable'
    except OSError:return 'unavailable'


def register_check(did,data,result):
    with security.connection() as c:
        c.execute('CREATE TABLE IF NOT EXISTS document_checks(id TEXT PRIMARY KEY,digest TEXT,result TEXT)')
        c.execute('INSERT OR REPLACE INTO document_checks VALUES(?,?,?)',(did,hashlib.sha256(data).hexdigest(),result))
    security.audit('document_scan_'+result,'document:'+did)


def scan_status(did):
    with security.connection() as c:
        c.execute('CREATE TABLE IF NOT EXISTS document_checks(id TEXT PRIMARY KEY,digest TEXT,result TEXT)')
        row=c.execute('SELECT result FROM document_checks WHERE id=?',(did,)).fetchone()
    return row[0] if row else 'pending'


def checked(document):
    with security.connection() as c:
        c.execute('CREATE TABLE IF NOT EXISTS document_checks(id TEXT PRIMARY KEY,digest TEXT,result TEXT)')
        row=c.execute('SELECT digest,result FROM document_checks WHERE id=?',(document.id,)).fetchone()
    allowed=('clean',) if security.production() else ('clean','unscanned-demo')
    if not row or row['result'] not in allowed or row['digest']!=document.digest:
        raise HTTPException(409,'Evidence is quarantined. A successful security scan is required.')
    try:raw=security.decrypt(document.content)
    except Exception:
        security.audit('evidence_integrity_failure','document:'+document.id)
        raise HTTPException(409,'Evidence integrity check failed') from None
    if not __import__('hmac').compare_digest(hashlib.sha256(raw).hexdigest(),document.digest):
        security.audit('evidence_integrity_failure','document:'+document.id)
        raise HTTPException(409,'Evidence integrity check failed')
    return raw

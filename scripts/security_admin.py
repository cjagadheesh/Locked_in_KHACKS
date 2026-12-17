"""Offline security administration. Run with the services stopped for account or storage migrations.

Never puts passwords in arguments. New credentials/MFA seeds go only to an operator-chosen mode-600 file.
"""
import argparse,base64,getpass,hashlib,hmac,io,json,os,secrets,sqlite3,sys,tempfile,zipfile
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from core import security
from core.canonical import canonical
from core.model_trust import bundle


def private_file(path,data):
    with os.fdopen(os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600),'wb') as f:f.write(data)


def provision(args):
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'bank-portal'))
    from backend.main import SessionLocal,Employee,Customer
    from backend.customer_portal import CustomerCredential
    from backend.security_controls import password_policy
    import bcrypt
    username=args.username.lower()
    if not __import__('re').fullmatch('[a-z0-9][a-z0-9_.-]{2,31}',username) or username=='customer':raise SystemExit('Use an individual username of 3–32 characters')
    password=getpass.getpass('New individual passphrase: ')
    if password!=getpass.getpass('Confirm passphrase: '):raise SystemExit('Passphrases differ')
    password_policy(password)
    with SessionLocal() as db:
        if args.kind=='staff':
            user=db.query(Employee).filter_by(username=username).first()
            if user and not args.replace:raise SystemExit('Account exists. Explicit --replace is required')
            if not user:user=Employee(username=username,name=args.name or username,role=args.role);db.add(user);db.flush()
            user.role=args.role;subject='staff:'+str(user.id)
        else:
            if not args.customer_id or not db.get(Customer,args.customer_id):raise SystemExit('An existing customer ID is required')
            user=db.get(CustomerCredential,args.customer_id)
            if user and not args.replace:raise SystemExit('Credential exists. Explicit --replace is required')
            if not user:user=CustomerCredential(customer_id=args.customer_id);db.add(user)
            subject='customer:'+args.customer_id
        user.password_hash=bcrypt.hashpw(password.encode(),bcrypt.gensalt()).decode()
        mfa_seed=base64.b32encode(secrets.token_bytes(20)).decode().rstrip('=') if args.kind=='staff' or args.mfa else None
        if mfa_seed and not args.enrollment_file:raise SystemExit('Choose --enrollment-file for the MFA seed; it is never printed')
        with security.connection() as c:
            existing=c.execute('SELECT subject FROM accounts WHERE username=?',(username,)).fetchone()
            if existing and existing['subject']!=subject:raise SystemExit('Username already belongs to another identity')
        if mfa_seed:private_file(args.enrollment_file,json.dumps({'username':username,'totp_secret':mfa_seed,'issuer':'Mintzs','digits':6,'period':30}).encode())
        with security.connection() as c:
            c.execute('INSERT INTO accounts(subject,username,active,totp,last_step) VALUES(?,?,1,?,-1) ON CONFLICT(subject) DO UPDATE SET username=excluded.username,active=1,totp=excluded.totp,last_step=-1',
                (subject,username,security.encrypt(mfa_seed.encode()).decode() if mfa_seed else None))
        db.commit();security.revoke(subject);security.audit('operator_account_provisioned',subject)
    print('Individual account provisioned. Transfer enrollment securely; remove the enrollment file after setup.')


def deactivate(args):
    with security.connection() as c:
        c.execute('INSERT INTO accounts(subject,username,active) VALUES(?,?,0) ON CONFLICT(subject) DO UPDATE SET active=0',(args.subject,'disabled-'+secrets.token_hex(8)))
    security.revoke(args.subject);security.audit('operator_account_disabled',args.subject)
    print('Account disabled and sessions revoked.')


def backup(args):
    # sqlite backup() produces transaction-consistent snapshots, including WAL changes.
    manifest={'schema':1,'files':{}};memory=io.BytesIO()
    with zipfile.ZipFile(memory,'w',zipfile.ZIP_DEFLATED) as archive:
        for name in args.database:
            source=Path(name).resolve()
            if not source.exists():raise SystemExit('Database does not exist: '+str(source))
            key=source.name
            if key in manifest['files']:raise SystemExit('Backup database basenames must be unique')
            with tempfile.TemporaryDirectory() as tmp:
                target=Path(tmp)/'snapshot.db'
                with sqlite3.connect('file:'+str(source)+'?mode=ro',uri=True) as src,sqlite3.connect(target) as dst:
                    src.backup(dst)
                    if dst.execute('PRAGMA integrity_check').fetchone()[0]!='ok':raise SystemExit('Database integrity check failed')
                data=target.read_bytes()
            manifest['files'][key]=hashlib.sha256(data).hexdigest();archive.writestr(key,data)
        archive.writestr('manifest.json',json.dumps(manifest))
    key=Path(args.key_file).read_bytes().strip()
    private_file(args.output,b'MZBACKUP1:'+Fernet(key).encrypt(memory.getvalue()))
    print('Encrypted consistent backup written. Keep its key and evidence/MFA keyring separately.')


def restore(args):
    if not args.test and not args.destination:raise SystemExit('Choose an empty destination directory')
    raw=Path(args.backup).read_bytes()
    if not raw.startswith(b'MZBACKUP1:'):raise SystemExit('Invalid backup format')
    decrypted=Fernet(Path(args.key_file).read_bytes().strip()).decrypt(raw[10:])
    with tempfile.TemporaryDirectory() as temporary:
        destination=Path(temporary) if args.test else Path(args.destination)
        if not args.test:
            if destination.exists() and any(destination.iterdir()):raise SystemExit('Restore requires an empty destination; live files are never overwritten')
            destination.mkdir(parents=True,exist_ok=True)
        with zipfile.ZipFile(io.BytesIO(decrypted)) as archive:
            manifest=json.loads(archive.read('manifest.json'))
            for name,digest in manifest['files'].items():
                if Path(name).name!=name or name=='manifest.json':raise SystemExit('Unsafe backup member')
                data=archive.read(name)
                if hashlib.sha256(data).hexdigest()!=digest:raise SystemExit('Backup digest mismatch')
                target=destination/name;private_file(target,data)
                with sqlite3.connect(target) as c:
                    if c.execute('PRAGMA integrity_check').fetchone()[0]!='ok':raise SystemExit('Restored database failed integrity check')
    print('Restore verification passed.' if args.test else 'Restored to a separate directory; no running database was replaced.')


def verify_audit(args):
    keys=[base64.urlsafe_b64decode(k) for k in security.encryption_keys()];previous=''
    with security.connection() as c:
        for r in c.execute('SELECT * FROM security_event ORDER BY id'):
            if r['previous']!=previous:raise SystemExit('Security audit chain is broken')
            body=json.dumps([r['at'],r['event'],r['subject_hash'],r['metadata'],r['previous']],separators=(',',':')).encode()
            if not any(hmac.compare_digest(hmac.new(k,body,hashlib.sha256).hexdigest(),r['digest']) for k in keys):raise SystemExit('Security audit authentication failed')
            previous=r['digest']
    print('Audit chain verified. Compare the final digest against the external collector: '+previous)


def migrate(args):
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'bank-portal'))
    from backend.main import SessionLocal
    from backend.casework import Document
    from backend import document_security
    with SessionLocal() as db:
        for doc in db.query(Document):
            raw=security.decrypt(doc.content) if doc.content.startswith(b'SEC1:') else doc.content
            if hashlib.sha256(raw).hexdigest()!=doc.digest:raise SystemExit('Evidence digest mismatch; migration stopped')
            document_security.inspect(raw);result=document_security.scan(raw)
            if security.production() and result!='clean':raise SystemExit('Every production document needs a clean antivirus scan')
            document_security.register_check(doc.id,raw,result)
            doc.content=security.encrypt(raw)
        db.commit()
    print('Evidence encrypted and validated. Originals and their recorded digests were preserved.')


def main():
    parser=argparse.ArgumentParser(description=__doc__);sub=parser.add_subparsers(dest='command',required=True)
    p=sub.add_parser('provision');p.add_argument('--kind',choices=['staff','customer'],required=True);p.add_argument('--username',required=True);p.add_argument('--name');p.add_argument('--role',choices=['admin','officer','reviewer','auditor'],default='officer');p.add_argument('--customer-id');p.add_argument('--mfa',action='store_true');p.add_argument('--replace',action='store_true');p.add_argument('--enrollment-file');p.set_defaults(run=provision)
    p=sub.add_parser('disable');p.add_argument('subject');p.set_defaults(run=deactivate)
    p=sub.add_parser('keygen');p.add_argument('--private',required=True);p.add_argument('--public',required=True)
    def keygen(a):
        key=Ed25519PrivateKey.generate();private_file(a.private,key.private_bytes(serialization.Encoding.PEM,serialization.PrivateFormat.PKCS8,serialization.NoEncryption()));private_file(a.public,base64.b64encode(key.public_key().public_bytes(serialization.Encoding.Raw,serialization.PublicFormat.Raw)));print('Offline signing key and public trust root created.')
    p.set_defaults(run=keygen)
    p=sub.add_parser('sign-models');p.add_argument('--private',required=True);p.add_argument('--output',required=True);p.add_argument('--artifacts',default='artifacts');p.add_argument('--policies',default='policies')
    def sign(a):
        key=serialization.load_pem_private_key(Path(a.private).read_bytes(),None);body=bundle(a.artifacts,a.policies);private_file(a.output,json.dumps({'body':body,'signature':base64.b64encode(key.sign(canonical(body))).decode()}).encode());print('Model bundle signed. Keep the private key off the inference server.')
    p.set_defaults(run=sign)
    p=sub.add_parser('backup-key');p.add_argument('--output',required=True);p.set_defaults(run=lambda a:private_file(a.output,Fernet.generate_key()))
    p=sub.add_parser('backup');p.add_argument('--database',action='append',required=True);p.add_argument('--key-file',required=True);p.add_argument('--output',required=True);p.set_defaults(run=backup)
    p=sub.add_parser('restore');p.add_argument('--backup',required=True);p.add_argument('--key-file',required=True);p.add_argument('--destination');p.add_argument('--test',action='store_true');p.set_defaults(run=restore)
    p=sub.add_parser('verify-audit');p.set_defaults(run=verify_audit)
    p=sub.add_parser('migrate-evidence');p.set_defaults(run=migrate)
    args=parser.parse_args();args.run(args)
if __name__=='__main__':main()

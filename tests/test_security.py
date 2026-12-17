"""Security controls, authenticated bundles, rotation, backup/restore and independent audit anchoring."""
import base64,hashlib,importlib.util,json,os,sqlite3,subprocess,sys
from pathlib import Path
import pytest
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient
from core import security
from core.canonical import canonical
from core.model_trust import FILES,bundle,verify

ROOT=Path(__file__).resolve().parents[1]

def secret_file(path,data):path.write_text(data);path.chmod(0o600);return str(path)


def test_model_bundle_tamper_is_rejected_before_loading(tmp_path,monkeypatch):
    art=tmp_path/'artifacts';pol=tmp_path/'policies';art.mkdir();pol.mkdir()
    for group,names in FILES.items():
        for name in names:((art if group=='artifacts' else pol)/name).write_bytes(b'approved artifact fixture')
    key=Ed25519PrivateKey.generate();body=bundle(art,pol)
    signature=tmp_path/'bundle.json';signature.write_text(json.dumps({'body':body,'signature':base64.b64encode(key.sign(canonical(body))).decode()}))
    public=secret_file(tmp_path/'public',base64.b64encode(key.public_key().public_bytes(serialization.Encoding.Raw,serialization.PublicFormat.Raw)).decode())
    monkeypatch.setenv('MODEL_SIGNATURE_FILE',str(signature));monkeypatch.setenv('MODEL_TRUSTED_PUBLIC_KEY_FILE',public)
    verify(art,pol)
    (art/'credit_ebm.joblib').write_bytes(b'attacker changed artifact')
    with pytest.raises(ValueError,match='mismatch'):verify(art,pol)
    from core.engine import Engine,IntegrityError
    import joblib
    monkeypatch.setattr(joblib,'load',lambda *a:pytest.fail('Untrusted joblib must never be deserialized'))
    with pytest.raises(IntegrityError,match='authentication failed'):Engine(art,pol)


def test_production_rejects_missing_protections(monkeypatch):
    monkeypatch.setenv('APP_ENV','production')
    monkeypatch.delenv('DATA_ENCRYPTION_KEYS_FILE',raising=False)
    with pytest.raises(RuntimeError):security.validate_production('bank')
    from api.main import create_app
    with pytest.raises(RuntimeError,match='strong service key'):create_app(api_key=None)


def test_service_key_rotation_from_mounted_files(tmp_path,monkeypatch,engine):
    from api.main import create_app
    current=secret_file(tmp_path/'service-current','a'*40);previous=secret_file(tmp_path/'service-old','b'*40)
    monkeypatch.setenv('RETRACE_API_KEY_FILE',current);monkeypatch.setenv('RETRACE_PREVIOUS_API_KEY_FILE',previous)
    app=create_app(str(tmp_path/'rotating.db'),str(tmp_path/'keys'),engine,api_key='a'*40);client=TestClient(app)
    for key in ('a'*40,'b'*40):assert client.get('/health/scorer',headers={'X-Service-Key':key}).status_code==200
    Path(current).write_text('c'*40)
    assert client.get('/health/scorer',headers={'X-Service-Key':'c'*40}).status_code==200
    assert client.get('/health/scorer',headers={'X-Service-Key':'a'*40}).status_code==401
    monkeypatch.delenv('RETRACE_PREVIOUS_API_KEY_FILE')
    assert client.get('/health/scorer',headers={'X-Service-Key':'b'*40}).status_code==401


def test_encrypted_backup_and_restore_roundtrip(tmp_path):
    db=tmp_path/'fictional.db'
    with sqlite3.connect(db) as c:c.execute('CREATE TABLE sample(value TEXT)');c.execute('INSERT INTO sample VALUES(?)',('Private financial fixture',))
    key=tmp_path/'backup.key';key.write_bytes(Fernet.generate_key());key.chmod(0o600)
    backup=tmp_path/'snapshot.secure-backup';script=str(ROOT/'scripts/security_admin.py')
    result=subprocess.run([sys.executable,script,'backup','--database',str(db),'--key-file',str(key),'--output',str(backup)],capture_output=True,text=True)
    assert result.returncode==0,result.stderr
    assert b'Private financial fixture' not in backup.read_bytes()
    checked=subprocess.run([sys.executable,script,'restore','--backup',str(backup),'--key-file',str(key),'--test'],capture_output=True,text=True)
    assert checked.returncode==0,checked.stderr
    destination=tmp_path/'restored'
    restored=subprocess.run([sys.executable,script,'restore','--backup',str(backup),'--key-file',str(key),'--destination',str(destination)],capture_output=True,text=True)
    assert restored.returncode==0,restored.stderr
    with sqlite3.connect(destination/db.name) as c:assert c.execute('SELECT value FROM sample').fetchone()[0]=='Private financial fixture'
    # Restore never overwrites an existing populated destination.
    again=subprocess.run([sys.executable,script,'restore','--backup',str(backup),'--key-file',str(key),'--destination',str(destination)],capture_output=True,text=True)
    assert again.returncode!=0


def test_audit_outbox_and_collector_detect_changed_anchors(tmp_path,monkeypatch):
    spec=importlib.util.spec_from_file_location('collector',ROOT/'deploy/audit_collector.py');module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    token=secret_file(tmp_path/'collector-tokens',json.dumps({'bank':'random-collector-token'}))
    monkeypatch.setenv('AUDIT_COLLECTOR_TOKENS_FILE',token);monkeypatch.setenv('AUDIT_COLLECTOR_DB',str(tmp_path/'anchors.db'))
    security.audit('security_fixture','private-person@example.test')
    with security.connection() as c:rows=[dict(r) for r in c.execute('SELECT * FROM security_event')]
    client=TestClient(module.app);headers={'Authorization':'Bearer random-collector-token'}
    assert client.post('/events',json={'events':rows},headers=headers).status_code==200
    assert client.post('/events',json={'events':rows},headers=headers).status_code==200
    rows[0]['event']='changed after anchoring'
    assert client.post('/events',json={'events':rows},headers=headers).status_code==409
    assert client.post('/events',json={'events':rows},headers={'Authorization':'Bearer wrong'}).status_code==401


def test_managed_signer_checks_version_and_pinned_key(tmp_path,monkeypatch):
    from api.managed_signer import VaultSigner
    import httpx
    key=Ed25519PrivateKey.generate();public=base64.b64encode(key.public_key().public_bytes(serialization.Encoding.Raw,serialization.PublicFormat.Raw)).decode()
    monkeypatch.setenv('VAULT_ADDR','https://vault.example.test');monkeypatch.setenv('VAULT_SIGNING_KEY','test-issuer');monkeypatch.setenv('VAULT_SIGNING_VERSION','2')
    monkeypatch.setenv('VAULT_ED25519_PUBLIC_KEY_FILE',secret_file(tmp_path/'issuer-public',public));monkeypatch.setenv('VAULT_TOKEN_FILE',secret_file(tmp_path/'vault-token','only-a-test-token'))
    def post(self,url,**kwargs):
        data=base64.b64decode(kwargs['json']['input']);signature=base64.b64encode(key.sign(data)).decode()
        return httpx.Response(200,json={'data':{'signature':'vault:v2:'+signature}},request=httpx.Request('POST',url))
    monkeypatch.setattr(httpx.Client,'post',post)
    signer=VaultSigner();signed=signer.sign(b'signed fixture')
    assert signer.verify(b'signed fixture',signed) and not signer.verify(b'tampered fixture',signed)
    signer._version=3
    with pytest.raises(RuntimeError,match='Managed signing failed'):signer.sign(b'wrong version')

"""Vault Transit Ed25519 signer. Private signing material never enters the application."""
import base64,hashlib,os,re,ssl
import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from core.security import secret

class VaultSigner:
    def __init__(self,key_dir=None):
        url=os.getenv('VAULT_ADDR','');name=os.getenv('VAULT_SIGNING_KEY','');version=os.getenv('VAULT_SIGNING_VERSION','')
        if not url.startswith('https://') or not re.fullmatch(r'[A-Za-z0-9_-]+',name) or not version.isdigit() or int(version)<1:
            raise RuntimeError('Configure TLS Vault, a key name and a pinned signing version')
        self._version=int(version);self._name=name;self._url=url.rstrip('/')
        raw=base64.b64decode(secret('VAULT_ED25519_PUBLIC_KEY'),validate=True)
        self._public=Ed25519PublicKey.from_public_bytes(raw)
        self.public_b64=base64.b64encode(raw).decode();self.fingerprint=hashlib.sha256(raw).hexdigest()[:16]
        self._tls=ssl.create_default_context(cafile=os.getenv('VAULT_CA_FILE'))
    def sign(self,data):
        try:
            with httpx.Client(verify=self._tls,timeout=10,trust_env=False,follow_redirects=False) as client:
                r=client.post(self._url+'/v1/transit/sign/'+self._name,headers={'X-Vault-Token':secret('VAULT_TOKEN')},json={'input':base64.b64encode(data).decode(),'key_version':self._version})
                r.raise_for_status();encoded=r.json()['data']['signature']
            prefix,version,signature=encoded.split(':',2)
            if prefix!='vault' or version!='v'+str(self._version) or not self.verify(data,signature):raise ValueError()
            return signature
        except Exception:raise RuntimeError('Managed signing failed; no unsigned decision was issued') from None
    def verify(self,data,signature):
        try:self._public.verify(base64.b64decode(signature,validate=True),data);return True
        except (InvalidSignature,ValueError):return False

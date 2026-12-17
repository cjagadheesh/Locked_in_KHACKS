"""Ed25519 issuer signatures (plan §4.2). The private key stays in a git-ignored folder, mode 600."""
import base64, hashlib, os
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

ISSUER_ID = "retrace-demo-lender"


class Signer:
    def __new__(cls,key_dir):
        from core.security import production
        if os.getenv('RETRACE_SIGNER_MODE')=='vault':
            from api.managed_signer import VaultSigner
            return VaultSigner(key_dir)
        if production():raise RuntimeError('Managed signing is required in production')
        return super().__new__(cls)

    def __init__(self, key_dir):
        path = Path(key_dir) / "issuer_ed25519.pem"
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            pem = Ed25519PrivateKey.generate().private_bytes(
                serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
            with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
                f.write(pem)
        self._key = serialization.load_pem_private_key(path.read_bytes(), password=None)
        self._public = self._key.public_key()
        raw = self._public.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        self.public_b64 = base64.b64encode(raw).decode()
        self.fingerprint = hashlib.sha256(raw).hexdigest()[:16]

    def sign(self, data):
        return base64.b64encode(self._key.sign(data)).decode()

    def verify(self, data, signature):
        try:
            self._public.verify(base64.b64decode(signature), data)
            return True
        except (InvalidSignature, ValueError):
            return False

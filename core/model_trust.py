"""Verify an externally signed model bundle before deserializing any artifact."""
import base64,hashlib,json,os
from pathlib import Path
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from core.canonical import canonical
from core.security import production,secret

FILES={
 'artifacts':('credit_manifest.json','fraud_manifest.json','credit_xgb_manifest.json','credit_ebm.joblib','fraud_ebm.joblib','credit_lr.joblib','fraud_lr.joblib','credit_xgb.json','credit_policy.json','fraud_policy.json'),
 'policies':('credit-policy-v1.json','fraud-policy-v1.json','recs-catalogue-v1.json')}

def bundle(artifacts,policies):
    roots={'artifacts':Path(artifacts),'policies':Path(policies)}
    return {'schema':1,'files':{f'{group}/{name}':hashlib.sha256((roots[group]/name).read_bytes()).hexdigest() for group,names in FILES.items() for name in names}}

def verify(artifacts,policies):
    signature_file=os.getenv('MODEL_SIGNATURE_FILE');public=secret('MODEL_TRUSTED_PUBLIC_KEY')
    if not signature_file and not public and not production():return
    if not signature_file or not public:raise ValueError('Signed model bundle and external trust key are required')
    document=json.loads(Path(signature_file).read_text())
    key=Ed25519PublicKey.from_public_bytes(base64.b64decode(public,validate=True))
    key.verify(base64.b64decode(document['signature'],validate=True),canonical(document['body']))
    expected=bundle(artifacts,policies)
    if document['body']!=expected:raise ValueError('Model bundle signature or file digest mismatch')
    if production():
        roots={'artifacts':Path(artifacts),'policies':Path(policies)}
        if any(os.access(roots[group]/name,os.W_OK) for group,names in FILES.items() for name in names):
            raise ValueError('Production model artifacts and policies must be read-only to the runtime user')

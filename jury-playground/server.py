"""Local model lab. Portal synchronization uses authenticated, read-only bank APIs."""
from datetime import datetime, timezone
from pathlib import Path
import math
import secrets
import sys
import threading
import os
from urllib.parse import urlsplit
from time import perf_counter

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import numpy as np
import xgboost as xgb
from fastapi import FastAPI, HTTPException, Request
import httpx
from starlette.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field
from core.engine import Engine, sigmoid
from core.features import CREDIT_FEATURES
from core.loan_consensus import decide, VERSION

app=FastAPI(title='ReTrace Jury Playground',version='1.0')
app.add_middleware(TrustedHostMiddleware,allowed_hosts=['localhost','127.0.0.1','testserver','[::1]'])

@app.middleware('http')
async def local_only(request:Request,call_next):
    from fastapi.responses import JSONResponse
    if os.getenv('APP_ENV')=='production' or not request.client or request.client.host not in ('127.0.0.1','::1','testclient'):
        return JSONResponse({'detail':'Model demonstration is available only in the local demo environment'},status_code=403)
    response=await call_next(request)
    response.headers['Cache-Control']='no-store';response.headers['X-Content-Type-Options']='nosniff'
    response.headers['X-Frame-Options']='DENY';response.headers['Referrer-Policy']='no-referrer'
    return response
engine=Engine()
lock=threading.Lock()
ROOT=Path(__file__).resolve().parent

class Record(BaseModel):
    model_config=ConfigDict(extra='forbid',allow_inf_nan=False)
    month:str=Field(pattern=r'^\d{4}-(0[1-9]|1[0-2])$')
    status:int=Field(ge=-2,le=9)
    bill:float=Field(ge=-100000000,le=100000000)
    paid:float=Field(ge=0,le=100000000)

class Input(BaseModel):
    model_config=ConfigDict(extra='forbid',allow_inf_nan=False)
    credit_limit:float=Field(gt=0,le=100000000)
    records:list[Record]=Field(min_length=6,max_length=6)


def preset(key,label,limit,status,bill,paid,expected):
    return {'id':key,'label':label,'expected':expected,'input':{'credit_limit':limit,'records':[
        {'month':f'2026-{i+6:02}','status':s,'bill':b,'paid':p} for i,(s,b,p) in enumerate(zip(status,bill,paid))]}}

PRESETS=[
    preset('approval','Consistent repayment',100000,[0]*6,[1000]*6,[1000]*6,'approved'),
    preset('rejection','Recent repayment delay',100000,[0,0,0,0,0,2],[42300,43900,45100,44600,46800,44200],[4200,3900,5100,6300,4700,46800],'rejected'),
    preset('disagreement','Models disagree',300000,[0,0,0,1,0,0],[56800,55400,57200,57600,57900,57500],[5100,10300,11500,2700,11500,6400],'review'),
]

@app.get('/')
def home(): return FileResponse(ROOT/'index.html')

@app.get('/api/presets')
def presets(): return {'presets':PRESETS,'policy':engine.policy['credit'],'core_dependencies':engine.dependencies('credit')}

def compute(body:Input,records=None,account_id='jury-synthetic'):
    records=records or [{'record_id':'jury-'+r.month,'version':1,**r.model_dump()} for r in body.records]
    if not engine._complete(records,body.credit_limit):
        raise HTTPException(422,'Use six consecutive months, ordered oldest to newest.')
    started=perf_counter()
    with lock:
        _,X=engine._credit_row(records,body.credit_limit,account_id)
        model=engine.ebm['credit']
        raw_intercept=float(np.ravel(model.intercept_)[0])
        raw_terms=[float(v) for v in model.eval_terms(X)[0]]
        raw_logit=float(model.decision_function(X)[0])
        ebm_cal=engine.manifest['credit']['calibration']['ebm']
        matrix=xgb.DMatrix(X)
        margin=float(engine.xgb.predict(matrix,output_margin=True)[0])
        contributions=[float(v) for v in engine.xgb.predict(matrix,pred_contribs=True)[0]]
        xgb_cal=engine.manifest['xgb']['calibration']
        result=engine.credit(records,body.credit_limit,account_id)
    credit=result['credit'];outcome,reason=decide(credit)
    ebm_total=ebm_cal['a']*raw_logit+ebm_cal['b']
    xgb_total=xgb_cal['a']*margin+xgb_cal['b']
    # Refuse to display a computation that does not match the production result.
    checks={
        'ebm_terms_add_up':math.isclose(raw_intercept+sum(raw_terms),raw_logit,abs_tol=1e-8),
        'ebm_probability_matches_core':math.isclose(sigmoid(ebm_total),credit['probability'],abs_tol=1e-10),
        'xgb_contributions_add_up':math.isclose(sum(contributions),margin,abs_tol=1e-4),
        'xgb_probability_matches_core':bool(credit['second_opinion']) and math.isclose(sigmoid(xgb_total),credit['second_opinion']['probability'],abs_tol=1e-10),
    }
    if not all(checks.values()): raise HTTPException(500,'Computation verification failed; inspect the loaded model bundle.')
    return {
        'run_id':'RUN-'+secrets.token_hex(6),'computed_at':datetime.now(timezone.utc).isoformat(),
        'elapsed_ms':round((perf_counter()-started)*1000,2),
        'input':body.model_dump(),'feature_order':CREDIT_FEATURES,'feature_vector':[float(v) if np.isfinite(v) else None for v in X.iloc[0]],
        'ebm':{'raw_intercept':raw_intercept,'raw_terms':[{'feature':n,'contribution':v} for n,v in zip(model.term_names_,raw_terms)],
            'raw_logit':raw_logit,'raw_probability':sigmoid(raw_logit),'calibration':ebm_cal,
            'calibrated_logit':ebm_total,'probability':credit['probability'],'prediction':credit['outcome'],
            'calibrated_terms':credit['terms'],'calibrated_intercept':credit['intercept_logit']},
        'xgboost':{'raw_margin':margin,'raw_probability':sigmoid(margin),'raw_bias':contributions[-1],
            'raw_contributions':[{'feature':n,'contribution':v} for n,v in zip(CREDIT_FEATURES,contributions[:-1])],
            'contribution_method':'XGBoost pred_contribs (TreeSHAP) in raw margin space; not a per-tree execution trace',
            'calibration':xgb_cal,'calibrated_logit':xgb_total,'probability':credit['second_opinion']['probability'],
            'prediction':credit['second_opinion']['band']},
        'routing':{'outcome':outcome,'reason':reason,'policy_version':VERSION},
        'thresholds':{'review_pd':engine.policy['credit']['review_pd'],'decline_pd':engine.policy['credit']['decline_pd']},
        'verification_checks':checks,'model_dependencies':engine.dependencies('credit'),
        'core_output':result,
    }


@app.post('/api/run')
def run(body:Input):return compute(body)


def bank_read(request,path):
    token=request.cookies.get('mintzs_session')
    if not token:raise HTTPException(401,'Sign in to the bank portal as admin or officer on localhost:5173 first')
    base=os.getenv('MODEL_LAB_BANK_URL','http://127.0.0.1:8002')
    url=urlsplit(base)
    if url.scheme!='http' or url.hostname not in ('127.0.0.1','localhost','::1') or url.username or url.query or url.fragment:
        raise HTTPException(503,'Model lab bank connection must be a local HTTP service')
    try:
        with httpx.Client(base_url=base,timeout=30,trust_env=False,follow_redirects=False) as client:
            response=client.get('/api/model-demonstration/applications'+path,cookies={'mintzs_session':token})
    except httpx.HTTPError:raise HTTPException(503,'Bank portal is not reachable') from None
    if response.status_code in (401,403):raise HTTPException(response.status_code,'Sign in as admin or officer in the bank portal. Blind reviewers cannot open model results.')
    if response.status_code!=200:
        raise HTTPException(response.status_code if response.status_code in (404,409) else 503,
            'Application assessment is pending; refresh shortly' if response.status_code==409 else 'Portal assessment is unavailable')
    return response.json()


@app.get('/api/portal/applications')
def portal_applications(request:Request):return bank_read(request,'')


@app.get('/api/portal/applications/{application_id}')
def portal_computation(application_id:int,request:Request):
    from core.canonical import canonical
    linked=bank_read(request,'/'+str(application_id));snapshot=linked['snapshot']
    stored=snapshot['result'];source=snapshot['inputs'];verification=snapshot['verification']
    if verification['signature']['ok'] is not True or verification['chain']['ok'] is not True:
        raise HTTPException(409,'The recorded assessment did not pass integrity verification')
    if stored.get('dependencies')!=engine.dependencies('credit'):
        raise HTTPException(409,'Model versions differ. Restart the lab with the same model release as ReTrace; no matching replay is claimed.')
    body=Input(credit_limit=source['limit'],records=[{k:r[k] for k in ('month','status','bill','paid')} for r in source['records']])
    result=compute(body,records=source['records'],account_id=source['account_id'])
    matches=canonical(result['core_output']['credit'])==canonical(stored)
    routing=result['routing']
    matches=matches and linked['assessment']['decision_id']==snapshot['decision_id'] and routing['outcome']==linked['assessment']['outcome'] and routing['policy_version']==linked['assessment']['policy_version']
    if not matches:raise HTTPException(409,'The replay differs from the recorded assessment. No synchronized result is displayed.')
    result['portal']={'application':linked['application'],'assessment':linked['assessment'],
        'decision_id':snapshot['decision_id'],'recorded_at':snapshot['recorded_at'],
        'recorded_credit_output':stored,'verification':verification,'exact_replay_match':True,
        'note':'Raw contributions were recomputed now from the original signed input snapshot. The recorded decision and current application status are separate.'}
    result['verification_checks']['portal_assessment_matches']=True
    return result

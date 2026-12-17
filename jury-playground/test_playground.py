import importlib.util
from pathlib import Path
import math
import pytest
from fastapi.testclient import TestClient

spec=importlib.util.spec_from_file_location('jury_server',Path(__file__).with_name('server.py'))
server=importlib.util.module_from_spec(spec);spec.loader.exec_module(server)
client=TestClient(server.app)

@pytest.mark.parametrize('preset',server.PRESETS,ids=lambda p:p['id'])
def test_live_computations_match_core(preset):
    response=client.post('/api/run',json=preset['input'])
    assert response.status_code==200,response.text
    d=response.json()
    assert d['routing']['outcome']==preset['expected']
    assert all(d['verification_checks'].values())
    assert d['feature_order']==server.engine.manifest['credit']['features']
    assert len(d['feature_order'])==len(d['feature_vector'])
    assert math.isclose(d['ebm']['raw_intercept']+sum(t['contribution'] for t in d['ebm']['raw_terms']),d['ebm']['raw_logit'],abs_tol=1e-8)
    assert math.isclose(d['xgboost']['raw_bias']+sum(t['contribution'] for t in d['xgboost']['raw_contributions']),d['xgboost']['raw_margin'],abs_tol=1e-4)
    assert d['ebm']['probability']==d['core_output']['credit']['probability']
    assert d['xgboost']['probability']==d['core_output']['credit']['second_opinion']['probability']
    assert client.post('/api/run',json=preset['input']).json()['run_id']!=d['run_id']


def test_edit_inputs_and_validate():
    import copy
    payload=copy.deepcopy(server.PRESETS[0]['input'])
    before=client.post('/api/run',json=payload).json()
    payload['records'][-1]['status']=5
    after=client.post('/api/run',json=payload).json()
    assert after['feature_vector']!=before['feature_vector']
    assert after['ebm']['probability']!=before['ebm']['probability']
    payload['records'][0]['month']='2025-06'
    assert client.post('/api/run',json=payload).status_code==422
    payload['records']=payload['records'][:5]
    assert client.post('/api/run',json=payload).status_code==422
    assert client.post('/api/run',json={**server.PRESETS[0]['input'],'credit_limit':0}).status_code==422
    assert client.post('/api/run',json={**server.PRESETS[0]['input'],'customer_id':'not-permitted'}).status_code==422


def test_zero_bills_preserve_missing_feature_in_raw_json():
    payload={'credit_limit':100000,'records':[{'month':f'2026-{m:02}','status':-2,'bill':0,'paid':0} for m in range(6,12)]}
    response=client.post('/api/run',json=payload)
    assert response.status_code==200,response.text
    d=response.json()
    assert d['feature_vector'][d['feature_order'].index('pay_to_bill_5m')] is None
    assert all(d['verification_checks'].values())

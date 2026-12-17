"""Source snapshots, truthful fairness evidence and owner-only signed correction stories."""
import copy
import json
import math
from core.accountability import fairness_report,wilson


def dispute(api):
    decision=api.decision('credit')
    record=api.get('/statements/'+decision['decision_id']).json()['your_data']['records'][-1]
    response=api.post('/contests',body={'decision_id':decision['decision_id'],'type':'record_dispute',
        'target_id':record['record_id'],'target_version':record['version'],'claim':{'field':'status','value':0},
        'evidence_refs':['independent-payment-record']},**{'Idempotency-Key':'accountability-story'})
    assert response.status_code==200,response.text
    return response.json(),decision,record


def accept_commit(api,cid):
    opened=api.get('/contests/'+cid+'/verification','reviewer').json()
    accepted=api.post('/contests/'+cid+'/verdict','reviewer',{'verdict':'accept','rationale':'Evidence confirms the claimed repayment status','confirmation_ref':'independent-payment-record'},**{'If-Match':str(opened['version'])})
    assert accepted.status_code==200,accepted.text
    response=api.post('/contests/'+cid+'/commit','reviewer',**{'If-Match':str(accepted.json()['version'])})
    assert response.status_code==200,response.text
    return response.json()


def test_owner_story_source_versions_and_replay(api):
    contest,old,record=dispute(api);cid=contest['contest_id'];path='/contests/'+cid+'/story'
    start=api.get(path);assert start.status_code==200,start.text
    d=start.json()
    assert d['packet_signature_valid'] and d['receipt'] is None
    assert d['source_record']['version']==1
    assert [e['type'] for e in d['events']]==['submitted']
    assert api.get(path,'ravi').status_code==404
    assert api.get(path,'reviewer').status_code==403
    assert api.get(path,'reviewer2').status_code==403
    assert api.get(path,'auditor').status_code==200
    done=accept_commit(api,cid)
    counts=api.sql('SELECT count(*) FROM decision')[0][0]
    final=api.get(path);assert final.status_code==200,final.text
    d=final.json()
    assert d['packet_signature_valid'] and d['receipt_signature_valid']
    assert d['source_record']['version']==1
    assert d['receipt']['body']['old_version']==1 and d['receipt']['body']['new_version']==2
    assert len(d['recomputed_decisions'])==3
    assert d['events'][-1]['type']=='redecided'
    for result in [d['original_decision'],*d['recomputed_decisions']]:
        assert all(result[k]['ok'] is True for k in ('signature','chain','replay')),result
    # A story GET never creates another score or correction.
    assert api.sql('SELECT count(*) FROM decision')[0][0]==counts
    old_statement=api.get('/statements/'+old['decision_id']).json()
    assert old_statement['your_data']['records'][-1]['version']==1
    new_statement=api.get('/statements/'+done['new_decision_ids'][0]).json()
    assert new_statement['your_data']['records'][-1]['version']==2
    for reason in old_statement['why']['reasons']:
        known={r['record_id'] for r in old_statement['your_data']['records']}
        for source in reason['source_ids']:
            assert source in known or source=='acct-meera'


def test_tampered_packet_withholds_proof(api,monkeypatch):
    contest,_,_=dispute(api);cid=contest['contest_id'];accept_commit(api,cid)
    original=api.service.packet
    def altered(conn,contest_id):
        body=copy.deepcopy(original(conn,contest_id));body['receipt']['body']['new_value']=999
        return body
    monkeypatch.setattr(api.service,'packet',altered)
    response=api.get('/contests/'+cid+'/story')
    assert response.status_code==200,response.text
    d=response.json();assert not d['packet_signature_valid'] and not d['receipt_signature_valid']
    assert d['receipt'] is None and d['recomputed_decisions']==[]


def test_fairness_roles_and_manifest_numbers(api,engine,tmp_path):
    assert api.get('/fairness/report','reviewer').status_code==403
    assert api.get('/fairness/report').status_code==403
    response=api.get('/fairness/report','admin');assert response.status_code==200,response.text
    d=response.json();assert d['n']==4500 and 'validation' in d['data_label']
    report=fairness_report(engine,runs=tmp_path)
    assert report['heldout'] is None and report['missing']
    for table in report['tables']:
        for row in table['rows']:
            assert math.isclose(row['false_declines']/row['non_defaulting_n'],row['rate'])
            assert row['ci95'][0]<=row['rate']<=row['ci95'][1]
    assert wilson(0,0) is None
    # Never show an evaluation for a different model bundle as current evidence.
    file=tmp_path/'sealed_credit_1.json'
    sample={'status':'complete','dataset':'credit','label':'sealed test','dependencies':{'credit':{'credit model':'different'}},'results':{'consensus_fairness':{'by_age':{}}}}
    file.write_text(json.dumps(sample));assert fairness_report(engine,tmp_path)['heldout'] is None
    sample['dependencies']['credit']=engine.dependencies('credit');file.write_text(json.dumps(sample))
    assert fairness_report(engine,tmp_path)['heldout']['fairness']=={'by_age':{}}


def test_source_graph_all_terms_are_owned_snapshot_inputs(api):
    decision=api.decision('credit')['decision_id'];path='/statements/'+decision+'/sources'
    response=api.get(path);assert response.status_code==200,response.text
    graph=response.json();assert len(graph['terms'])==9
    assert {t['group'] for t in graph['terms']}=={'Credit limit','Payment history','Balance use','Repayment amount'}
    with api.service.connect() as c:
        d=api.service.row(c,'decision','decision_id',decision,'decision')
        original=json.loads(d['result_json'])
    for t in graph['terms']:
        term=next(v for v in original['terms'] if v['term']==t['term'])
        assert t['source_ids']==term['source_ids']
        assert t['value']==next(v for v in original['inputs'] if v['name']==t['term'])['value']
    assert api.get(path,'ravi').status_code==404
    assert api.get(path,'reviewer').status_code==403


def test_group_consensus_denominators_and_calibration():
    import numpy as np
    from training.evaluate import credit_fairness
    result=credit_fairness(np.array([0,1,0,1]),np.array([.1,.1,.9,.9]),np.array([.1,.1,.9,.5]),
        np.array(['male','male','female','female']),np.array(['30-39']*4),{'review_pd':.2,'decline_pd':.8})
    assert result['approval']['count']==2 and result['approval']['n']==4
    assert result['rejection']['count']==1 and result['human_review']['count']==1
    assert result['by_sex']['male']['false_approval']['n']==1
    assert result['by_sex']['male']['false_approval']['rate']==1
    assert result['by_sex']['female']['false_rejection']['n']==1
    assert result['by_sex']['female']['false_rejection']['rate']==1
    assert result['by_age']['30-39']['n']==4
    for group in result['by_sex'].values():
        for model in ('ebm_calibration','xgb_calibration'):
            assert sum(b['n'] for b in group[model]['bins'])==group['n']
            assert all(b['observed_ci95'] is not None for b in group[model]['bins'])

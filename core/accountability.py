"""Read-only evidence summaries. No scoring, training or changes to banking decisions."""
import json
import math
from pathlib import Path
from core.canonical import canonical

ROOT=Path(__file__).resolve().parents[1]


def wilson(k,n):
    if not n:return None
    z=1.96;p=k/n;den=1+z*z/n
    mid=(p+z*z/(2*n))/den
    half=z*math.sqrt(p*(1-p)/n+z*z/(4*n*n))/den
    return [max(0,mid-half),min(1,mid+half)]


def fairness_report(engine,runs=None):
    """Validation counts in manifests are aggregate non-defaulting denominators, not group sizes."""
    validation=engine.manifest['credit']['validation'];tables=[]
    for attribute,key in [('Sex','false_decline_by_sex'),('Age','false_decline_by_age')]:
        rows=[]
        for group,item in validation.get(key,{}).items():
            n=item['n'];rate=item.get('false_flag_rate',item.get('rate'))
            k=round(rate*n) if n and rate is not None else None
            if k is not None and not math.isclose(k/n,rate,abs_tol=1e-9):
                raise ValueError('Manifest rate cannot be reconstructed as a count')
            rows.append({'group':group,'non_defaulting_n':n,'false_declines':k,'rate':rate,
                'ci95':wilson(k,n) if k is not None else None,'sufficient':n>=100})
        rates=[r['rate'] for r in rows if r['rate'] is not None]
        tables.append({'attribute':attribute,'rows':rows,'max_gap':max(rates)-min(rates) if len(rates)>1 else None})
    # Accept a completed sealed evaluation only when every dependency matches the loaded bundle.
    heldout=None
    for path in sorted(Path(runs or ROOT/'runs').glob('sealed_credit_*.json'),key=lambda p:p.stat().st_mtime,reverse=True):
        try:report=json.loads(path.read_text())
        except (ValueError,OSError):continue
        if report.get('status')=='complete' and report.get('dataset')=='credit' and report.get('label')=='sealed test' and report.get('dependencies',{}).get('credit')==engine.dependencies('credit'):
            heldout={'source':path.name,'label':report.get('label'),'finished_at':report.get('finished_at'),'fairness':report.get('results',{}).get('consensus_fairness')}
            break
    return {'data_label':validation.get('label','Validation fold'),'n':validation['n'],
        'measure':'EBM false-decline rate among people who did not default',
        'definition':'Number assigned the EBM Decline band divided by non-defaulting records in that group. This is not the final consensus loan rejection rate.',
        'tables':tables,'heldout':heldout,'metrics':{k:validation[k] for k in ('roc_auc','pr_auc','brier','max_reliability_gap') if k in validation},
        'dependencies':engine.dependencies('credit'),
        'limitations':['Validation results are not independent sealed-test results.','Rates are associations, not proof of discrimination or fairness.','Age and sex are audit attributes, not model inputs. Financial features can still act as proxies.','Intervals are pointwise 95% Wilson intervals, without adjustment for multiple comparisons.','Groups with fewer than 100 non-defaulting records are flagged as limited evidence.','Group approval rates and calibration require the evaluated rows; they cannot be inferred from these manifest aggregates.'],
        'missing':[] if heldout and heldout.get('fairness') else ['No matching completed sealed-test group evaluation is available.']}


def correction_story(service,conn,contest_id):
    packet=service.packet(conn,contest_id)
    payload={k:v for k,v in packet.items() if k not in ('packet_canonical','packet_signature')}
    packet_valid=(canonical(payload).decode()==packet['packet_canonical'] and service.signer.verify(packet['packet_canonical'].encode(),packet['packet_signature']))
    receipt=packet.get('receipt');receipt_valid=None
    if receipt:
        receipt_valid=(canonical(receipt['body']).decode()==receipt['body_canonical'] and service.signer.verify(receipt['body_canonical'].encode(),receipt['signature']))
    # Resolve the source version from the actual immutable disputed record.
    contest=packet['contest'];source=None
    if contest['type']=='record_dispute':
        r=conn.execute('SELECT * FROM credit_record WHERE record_id=? AND version=?',(contest['target_id'],contest['target_version'])).fetchone()
        if r:source={k:r[k] for k in ('month','status','bill','paid','version')}
    checks=[]
    if receipt and receipt_valid and packet_valid:
        for d in receipt['body']['new_decisions']:
            row=service.row(conn,'decision','decision_id',d['decision_id'],'decision')
            code=row['verify_code']
            verified=service.verify(conn,code)
            checks.append({'decision_id':row['decision_id'],'verify_code':code,**{key:verified[key] for key in ('signature','chain','replay')}})
    original=service.row(conn,'decision','decision_id',contest['decision_id'],'decision')
    original_check=service.verify(conn,original['verify_code'])
    return {'original_decision':{'verify_code':original['verify_code'],**{key:original_check[key] for key in ('signature','chain','replay')}},'contest_id':contest_id,'type':contest['type'],'status':contest['status'],
        'source_record':source,'claim':contest.get('claim'),'evidence_count':len(contest.get('evidence_refs',[])),
        'events':[{'type':e['type'],'at':e['at']} for e in packet['events']],
        'rationale':contest.get('rationale'),'receipt':receipt if receipt_valid and packet_valid else None,
        'packet_signature_valid':packet_valid,'receipt_signature_valid':receipt_valid,
        'recomputed_decisions':checks,'issuer_key_fp':packet['issuer_key_fp'],
        'note':'A financial record correction re-runs assessments. It does not automatically change an earlier loan application decision.'}

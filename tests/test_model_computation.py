import json
import sqlite3
import pytest


def test_signed_snapshot_is_restricted_and_immutable(api):
    decision=api.decision('credit')
    path='/statements/'+decision['decision_id']+'/computation'
    for role in ('meera','reviewer','auditor'):
        assert api.get(path,role).status_code==403
    response=api.get(path,'officer')
    assert response.status_code==200,response.text
    snapshot=response.json()
    stored=api.sql('SELECT inputs_json,result_json FROM decision WHERE decision_id=?',decision['decision_id'])[0]
    assert snapshot['inputs']==json.loads(stored['inputs_json'])
    assert snapshot['result']==json.loads(stored['result_json'])
    assert snapshot['verification']['signature']['ok'] is True
    assert snapshot['verification']['replay']['ok'] is True
    # Tampered records must not be displayed as a verified computation.
    altered=dict(snapshot['result']);altered['probability']=0.999
    with api.service.connect() as c:
        with pytest.raises(sqlite3.IntegrityError,match='insert-only'):
            c.execute('UPDATE decision SET result_json=? WHERE decision_id=?',(json.dumps(altered),decision['decision_id']))
        # Simulate a privileged database attacker bypassing the immutable-table trigger.
        for row in c.execute("SELECT name FROM sqlite_master WHERE type='trigger' AND tbl_name='decision'").fetchall():
            c.execute('DROP TRIGGER "'+row['name'].replace('"','""')+'"')
        c.execute('UPDATE decision SET result_json=? WHERE decision_id=?',(json.dumps(altered),decision['decision_id']))
    assert api.get(path,'officer').status_code==409

import json, re, sys
from pathlib import Path
sys.dont_write_bytecode = True
sys.path.insert(0,str(Path(__file__).resolve().parent))
from common import setup, arms, score

a = setup(False)
r = json.loads(a.result.read_text())
assert r['task']==a.task_id and r['seed']==a.seed
rows = r['rows']
assert set(rows)==dict(arms(a)).keys()
for label,data in arms(a):
    row = rows[label]
    assert row['fs']==(8000 if a.family=='D' else 48000)
    assert re.fullmatch('[0-9a-f]{64}',row['pcm']) and row['stop']>0
    if label.endswith(('-mid','-late')):
        assert row['stop']<rows['full']['stop'] and row['pcm']!=rows['full']['pcm']
        assert row['stop']==rows['none-'+label.split('-')[1]]['stop']
    if label.endswith('-full'):
        assert row['stop']==rows['full']['stop']
    for k in ('whole','stream'):
        assert isinstance(row[k],list) and row['scores'][k]==score(data,row[k])
        for e in row[k]:
            if a.family=='C':
                assert e['ok']==(e['eom'] and e['detected']==a.mode[1:])
            if a.family=='D':
                assert e['ok']==(e['eom'] and e['sync'])
        if a.family=='A':
            assert len(row[k])==1
        if a.task_id=='check':
            e = row[k][0]
            assert e['ok'] and e['eom'] and bytes.fromhex(e['hex'])==data
    if a.family=='A':
        assert 0<=row['early']<=len(row['blocks'])
        for b in row['blocks']:
            assert len(bytes.fromhex(b['hex']))==int(b['bytes'])
            assert all(b[key] in ('0','1') for key in ('pass','last','eom'))
        if a.task_id=='check':
            assert row['blocks'][-1]['last']=='1'
            assert bytes.fromhex(''.join(b['hex'] for b in row['blocks']))==data

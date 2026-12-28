"""Check capture provenance, native execution and outcomes independently of benefit."""
import hashlib, json, re, sys
from pathlib import Path
sys.dont_write_bytecode = True
sys.path.insert(0,str(Path(__file__).resolve().parent))
from common import setup, panels, seal, assess


def fnv(data):
    h = 1469598103934665603
    for x in data:
        h = ((h ^ x) * 1099511628211) % (1 << 64)
    return '%016x' % h


def sha(b):
    return hashlib.sha256(b).hexdigest()


def serial(row):
    h = row['native']
    assert int(h['frames'])==row['frames']
    for side in ('whole','stream'):
        e, = row[side]
        b = bytes.fromhex(e['hex'])
        assert e['n']==int(h[side+'_bytes']) and fnv(b)==h[side+'_hash']
        assert int(e['ok'])==int(h[side+'_ok']) and int(e['eom'])==int(h[side+'_eom'])
        assert e['sequence'] in (0,1) and e['sequence']<=int(e['eom'])
    assert row['detected']==h['mode'] and row['ended']==h['ended_early']
    assert row['fallback'] in (0,1) and 0<=row['early']<=len(row['blocks'])==int(h['blocks'])
    cat = bytearray()
    for block in row['blocks']:
        data = bytes.fromhex(block['hex'])
        assert len(data)==int(block['bytes'])
        assert all(block[k] in ('0','1') for k in ('pass','last','eom'))
        cat.extend(data)
    assert len(cat)==int(h['blocks_bytes']) and fnv(cat)==h['cat_hash']
    # An actual divergence matters. Preserve it only if the driver independently saw it.
    assert int(h['blocks_same'])==int(cat==b)==row['blocks_equal']
    assert int(h['blocks_pass'])==int(all(x['pass']=='1' for x in row['blocks']))


def other(a,row,side):
    events = row[side]
    evidence = row['native'][side]
    assert evidence['summary']==[side,len(events),row['frames']]
    assert evidence['digests']==[sha(bytes.fromhex(e['hex'])) for e in events]
    if a.family=='D' and side=='whole':
        assert len(events)==1
    for e in events:
        if a.family=='C':
            assert type(e['clean']) is bool
            assert e['ok']==(e['eom'] and e['detected']==a.mode[1:])
        else:
            wid,il = re.fullmatch(r'D(\d+)([USML]+)',a.mode).groups()
            match = e['detected']==wid and e['il']==dict(US='ultra-short',S='short',M='medium',L='long')[il]
            assert e['sync']==(match and e['acquired'] and e['checksum'])
            assert e['ok']==(e['eom'] and e['sync'])


if not __debug__:
    sys.exit(1)
a=setup(False)
r=json.loads(a.result.read_text())
assert r['task']==a.task_id and r['seed']==a.seed
if a.task_id in panels:
    assert r['binding']==seal([a.task_id,a.seed,r['traces']])
    assert r['summary']==assess(a,r['traces'])
    sys.exit()
assert r['binding']==seal([a.task_id,a.seed,r['cases']])
assert set(r['cases'])==({'full','short','cut'} if a.family=='C' else {'full'})
for label,case in r['cases'].items():
    data=a.truth[:8] if label=='short' else a.truth
    assert case['truth']==sha(data) and re.fullmatch('[0-9a-f]{64}',case['pcm'])
    assert case['fs']==(8000 if a.family=='D' else 48000)
    assert 0<case['frames']<=180*case['fs']
    if label=='cut':
        assert case['frames']==r['cases']['full']['frames']//2
        assert case['pcm']!=r['cases']['full']['pcm']
    runs=case['runs']
    assert set(runs)==({'stock','candidate','probes'} if a.family=='C' else {'shared'})
    for name,row in runs.items():
        row['frames']=case['frames']
        if a.family=='A':
            serial(row)
        for side in ('whole','stream'):
            if a.family!='A':
                other(a,row,side)
            for e in row[side]:
                assert e['n']==len(bytes.fromhex(e['hex']))
                assert type(e['ok']) is bool and type(e['eom']) is bool
            if label!='cut':
                e,=row[side]
                assert e['ok'] and e['eom'] and bytes.fromhex(e['hex'])==data
                if a.family=='C':
                    assert e['clean']
    if a.family=='C':
        assert runs['stock']==runs['candidate']==runs['probes']

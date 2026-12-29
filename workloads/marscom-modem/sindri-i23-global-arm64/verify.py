"""Validate candidate choices independently from compact synthetic witnesses."""
import json
import math
from pathlib import Path
import re
import sys

sys.dont_write_bytecode=True
sys.path.insert(0,str(Path(__file__).resolve().parent))
from core import setup, arms, digest

def unique(pairs):
    assert len(dict(pairs))==len(pairs)
    return dict(pairs)

def fingerprint(x):
    assert re.fullmatch('[0-9a-f]{64}',x)

def numeric(x):
    assert type(x) in (int,float) and math.isfinite(x)

a=setup(False)
doc=json.loads(a.result.read_text(),object_pairs_hook=unique)
assert doc['task']==a.task_id and type(doc['seed']) is int and doc['seed']==a.seed
assert doc['truth']==digest(a.truth) and doc['short']==digest(a.truth[:120])
fingerprint(doc['source'])
assert set(doc['rows'])==set(arms)
seen={doc['source']}
for arm in arms:
    row=doc['rows'][arm]
    fingerprint(row['pcm'])
    assert row['pcm'] not in seen and row['frames']==41545
    seen.add(row['pcm'])
    assert type(row['clean']) is bool and type(row['variant']) is int and 0<=row['variant']<12
    raw=bytearray(a.truth)
    assert row['errors']==sorted(set(row['errors']))
    for j in row['errors']:
        assert type(j) is int and 0<=j<1920
        raw[j//8]^=1<<(j%8)
    assert digest(raw)==row['whole']==row['stream']
    pairs=row['minima']
    assert len(pairs)==60
    for i,(v,j) in enumerate(pairs):
        numeric(v)
        assert 0<=v<=50 and type(j) is int and j//64==i//2
        if i%2:
            assert pairs[i-1]<pairs[i] and pairs[i-1][1]!=j
    (weak,idx),(other,_)=sorted(pairs)[:2]
    test=idx if row['clean'] and weak<other else -1
    assert type(row['test']) is int and test==row['test']
    count=row['windows']
    assert type(count) is int
    chunks=row['segments']
    if test==-1:
        assert chunks==[] and count==0
    else:
        assert 0<count<41545-48-49 and len(chunks)==8
        for p,q,c,d in chunks:
            for v in (p,q,c,d):
                numeric(v)
            assert min(p,q,d)>=0 and c*c<=4*p*d*(1+1e-8)+1e-6
            assert math.isclose(p-q,c-d,rel_tol=1e-7,abs_tol=0.001)
        assert sum(x[3] for x in chunks)>0
        change=sum(x[2]-x[3] for x in chunks)>0
        assert change==(sum(x[0] for x in chunks)>sum(x[1] for x in chunks))
        if change:
            raw[test//8]^=1<<(test%8)
    assert digest(raw)==row['selected']
    if a.task_id=='smoke':
        assert row['clean'] and not row['errors'] and raw==a.truth and test>=0

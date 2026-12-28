import argparse
from pathlib import Path
import random

modes = [str(r)+i for r in (75,150,300,600,1200,2400,4800)
         for i in ('S' if r == 4800 else 'SL')]
modes += ['C'+str(r)+i for r in (3200,4800,6400,8000,9600,12800)
          for i in (['US'] if r == 12800 else ['US','VS','S','M','L','VL'])]
modes += ['D'+str(r)+i for r in range(14)
          for i in (['US'] if r else [])+['S','M','L']]
jobs = {'check':6530101, 'marked/150L/0':6510101, 'marked/150L/1':6510102,
        'clip/1200S/0':6530101, 'clip/1200S/1':6530102}
for n,m in enumerate(modes):
    for j in range(9):
        jobs[f'{["clean","noise","fade"][j//3]}/{m}/{j%3}'] = 7000000+10*n+j

def setup(worker):
    p = argparse.ArgumentParser()
    p.add_argument('--task-id')
    p.add_argument('--seed',type=int)
    p.add_argument('--attempt-dir',type=Path)
    if worker:
        p.add_argument('--work-dir',type=Path)
    else:
        p.add_argument('--exit',type=int)
    a = p.parse_args()
    assert a.seed == jobs[a.task_id] and (worker or a.exit == 0)
    a.kind,a.mode,_ = ('clip/1200S/0' if a.task_id=='check' else a.task_id).split('/')
    a.family = a.mode[0] if a.mode[0] in 'CD' else 'A'
    size = {'150L':300,'1200S':360}.get(a.mode,96 if a.mode.startswith(('75','D0')) else 240)
    data = bytearray(random.Random(a.seed).randbytes(size))
    if a.kind=='marked':
        data[178:182] = bytes.fromhex('2d595ab2')
        data[182:270] = bytes([255])*88
    a.truth = bytes(data)
    a.result = a.attempt_dir.resolve()/'result.json'
    return a

def arms(a):
    yield 'full',a.truth
    if a.task_id=='check':
        return
    yield 'short',a.truth[:len(a.truth)//2]
    if a.family=='A':
        yield 'legacy',a.truth[:len(a.truth)//2]
    for change in ('none','step','ramp','dip'):
        for cut in ('full','mid','late'):
            if change!='none' or cut!='full':
                yield change+'-'+cut,a.truth

def score(data,events):
    out = []
    for e in events:
        b = bytes.fromhex(e['hex'])
        assert len(b)==e['n'] and type(e['ok']) is bool and type(e['eom']) is bool
        prefix = len(b)<len(data) and data.startswith(b)
        out.append(dict(exact=b==data,short=prefix,wrong=e['ok'] and b!=data,
                        false_end=e['eom'] and b!=data,
                        inverted=sum(x^y==255 for x,y in zip(b,data))))
    return out


def seal(obj):
    import hashlib, json
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(',',':'),
                                     allow_nan=False).encode()).hexdigest()


def positions(a, n):
    lo = dict(A=24000,C=12000,D=0)[a.family]
    hi = n-dict(A=48000,C=12000,D=0)[a.family]
    turn, mid, late = (lo+int((hi-lo)*f) for f in (.36,.57,.85))
    if a.kind=='marked':
        turn,late = 255620,945720
    if a.kind=='clip':
        mid,turn = 110400,80000
    assert 0<turn<mid<late<n
    return turn, mid, late

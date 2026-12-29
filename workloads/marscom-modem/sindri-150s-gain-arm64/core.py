"""Public 150S signal pairs and payload comparisons for ARM64."""
import argparse, array, hashlib, math, random
from pathlib import Path


def require(ok,label):
    if not ok:
        raise ValueError(label)


def sha(b):
    return hashlib.sha256(b).hexdigest()


def setup(worker):
    p = argparse.ArgumentParser()
    p.add_argument('--task-id',required=True)
    p.add_argument('--seed',required=True,type=int)
    p.add_argument('--attempt-dir',required=True,type=Path)
    if worker:
        p.add_argument('--work-dir',required=True,type=Path)
    else:
        p.add_argument('--exit',required=True,type=int)
    a = p.parse_args()
    jobs = {'smoke':(8080000,32000)}
    for i in range(8):
        jobs[f'rep/{i}'] = ((8030101 if i<4 else 8070101)+i%4,32000)
    for i in range(24):
        jobs[f'fresh/{i}'] = (8080101+i,(28000,30000,32000)[i//8])
    seed,a.sigma = jobs[a.task_id]
    require(a.seed==seed and (worker or a.exit==0),'identity')
    a.truth = random.Random(seed).randbytes(240)
    a.result = a.attempt_dir.resolve()/'result.json'
    return a


def signals(clean,a):
    x = array.array('h',clean)
    require(len(x)==792240,'length')
    yield 'intact',clean
    start,end = 254400,283200
    block = x[start:end]
    rng = random.Random(a.seed+9000000)
    mix = [s+rng.gauss(0,a.sigma) for s in block]
    scaled = [round(.16*min(32767,max(-32767,round(v)))) for v in mix]
    def power(v):
        return sum(s*s for s in v)/len(v)
    for label,values in [('noise',mix),('pure',block)]:
        ratio = math.sqrt(power(scaled)/power(values))
        y = x[:]
        y[start:end] = array.array('h',(round(v*ratio) for v in values))
        yield label,y.tobytes()


def compare(a,left,right):
    def errors(b):
        return {i*8+j for i,(x,y) in enumerate(zip(a.truth,b,strict=True))
                for j in range(8) if (x^y)>>j&1}
    def score(r):
        v = bytes.fromhex(r['stream'])
        bad = []
        offset = 0
        for i,(raw,passed) in enumerate(r['records']):
            b = bytes.fromhex(raw)
            if passed and a.truth[offset:offset+len(b)]!=b:
                bad.append(i)
            offset += len(b)
        ok = int(r['header']['stream_ok'])
        err = errors(v)
        return dict(exact=int(ok and not err),wrong=int(ok and bool(err)),
                    errors=len(err),bad=bad),err
    old,s = score(left)
    new,t = score(right)
    return dict(stock=old,trial=new,new_bits=len(t-s),
                gain=int(new['exact']>old['exact']),loss=int(new['exact']<old['exact']))


def smoke(a):
    data = a.truth
    def record(b):
        return dict(stream=b.hex(),header={'stream_ok':'1'},records=[[b.hex(),1]])
    changed = bytes([data[0]^3])+data[1:]
    result = compare(a,record(changed),record(data))
    require(result['gain']==1 and result['stock']['errors']==2,'known')
    return dict(task=a.task_id,seed=a.seed,truth=sha(data),score=result)

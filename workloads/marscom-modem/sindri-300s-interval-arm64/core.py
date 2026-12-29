"""Offline 300S shadow. Functions frozen at modem 1f38838b370d1a6e14ae8ce45dbfa8bf98ebaf77."""
import argparse, array, hashlib, math, random
from pathlib import Path


def require(ok,label):
    if not ok:
        raise ValueError(label)

def branches(state,bit):
    v = state | (bit<<6)
    return v>>1, (v & 0x5b).bit_count()%2, (v & 0x79).bit_count()%2

def limit(x,cap):
    return max(-cap,min(x,cap))

def combine(pairs,lo=0,hi=0):
    v = [-x if lo<=p<hi else x for p,x in pairs]
    return [limit(v[j]+v[j+2],127) for i in range(0,len(v),4) for j in (i,i+1)]

def changes(x,y):
    return {j for j,(a,b) in enumerate(zip(x,y,strict=True)) if a!=b}

def weight(x,y):
    v = min(abs(x),abs(y))
    return -v if x*y<0 else v

def direct(pairs,lo,hi):
    return sum(weight(x,y) for i,(j,x) in enumerate(pairs) if i%4<2
               for k,y in [pairs[i+2]] if (lo<=j<hi)!=(lo<=k<hi))

def optima(pairs):
    n = len(pairs)
    links = [None]*n
    for i,(p,x) in enumerate(pairs):
        q,y = pairs[i^2]
        links[p] = q,weight(x,y)
    best = 0
    hits = []
    for lo in range(n):
        total = 0
        for j in range(lo,min(n,lo+720)):
            k,c = links[j]
            total += -c if lo<=k<j else c
            if total<best:
                best,hits = total,[(lo,j+1)]
            elif total==best and best<0:
                hits.append((lo,j+1))
    # The frozen selector takes the empty interval on zero cost.
    if not hits:
        hits = [(0,0)]
    require(all(direct(pairs,a,z)==best for a,z in hits),'crossing sum')
    return best,hits

EDGES = [(s,*branches(s,b),b) for s in range(64) for b in (0,1)]
def decode(u):
    # Accumulate cost without renormalization. First predecessor wins ties.
    # Keep the survivor as bits rather than walking the native history table.
    inf = 10**9
    scores = [0]+[inf]*63
    words = [0]*64
    output = []
    for i in range(0,len(u),2):
        a,b = u[i:i+2]
        nxt,paths = [inf]*64,[0]*64
        for s,t,x,y,bit in EDGES:
            if scores[s]==inf:
                continue
            c = scores[s]+a*x+b*y
            if c<nxt[t]:
                nxt[t] = c
                paths[t] = ((words[s]<<1)|bit)&((1<<35)-1)
        scores,words = nxt,paths
        if i>=68:
            output.append(words[scores.index(min(scores))]>>34)
    return output

EOM = bytes((0xd2,0xa6,0xa5,0x4d))
PATTERN = bytes((v>>j)&1 for v in EOM for j in range(8))
def marker(bits):
    return bytes(bits[:len(bits)//8*8]).find(PATTERN)

def window(left,right,p):
    return list(zip(p,left,strict=True))+[(i+720,x) for i,x in zip(p,right,strict=True)]

def replay(soft,p):
    require(sorted(p)==list(range(720)) and len(soft)==12 and
            all(len(s)==720 for s in soft),'dimensions')
    raw = [s[:] for s in soft]
    state = []
    actions = []
    emitted = []
    for i in range(11):
        if not i:
            state.extend(combine(list(zip(p,raw[0],strict=True))))
        state.extend(combine(list(zip(p,raw[i+1],strict=True))))
        bits = decode(state)
        require(bits[:len(emitted)]==emitted,'changed committed bits')
        if marker(bits)>=0:
            return bits,actions,marker(bits)
        if i==10:
            break
        pairs = window(raw[i],raw[i+1],p)
        cost,hits = optima(pairs)
        lo,hi = min(hits,key=lambda x:(x[1]-x[0],x))
        if hi-lo>=90:
            edited = [(j,-x if lo<=j<hi else x) for j,x in pairs]
            trial = state[:-720]+combine(edited)
            alt = decode(trial)
            delta = changes(bits,alt)
            prior = sum(j<len(emitted) for j in delta)
            actions.append((i,lo,hi,cost,len(delta),prior))
            if delta and not prior:
                state,bits = trial,alt
                raw[i] = [x for j,x in edited[:720]]
                raw[i+1] = [x for j,x in edited[720:]]
                if marker(bits)>=0:
                    return bits,actions,marker(bits)
        emitted = bits[:8*((i+1)*180//8)]
    return bits,actions,marker(bits)

# Four x86 comparators and 32 independent Pi challenges.
JOBS = {'smoke':(6950000,0,0)}
for i in range(4):
    JOBS[f'rep/{i}'] = 6940101+i,(900,9000)[i//2],(7200,8400)[i%2]
for i in range(32):
    JOBS[f'fresh/{i}'] = 6950101+i,(900,9000)[i%2],(0,1200,3600,4800,6000,7200,8400,9600)[i//2%8]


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
    seed,a.sigma,a.shift = JOBS[a.task_id]
    require(seed==a.seed and (worker or a.exit==0),'task')
    a.result = a.attempt_dir.resolve()/'result.json'
    a.truth = random.Random(seed).randbytes(240)
    return a


def sha(b):
    return hashlib.sha256(b).hexdigest()


def smoke(a):
    # A known-answer trellis and pair search, independent of architecture.
    bits = [(v>>i)&1 for v in a.truth for i in range(8)]
    u = []
    state = 0
    for bit in bits:
        state,x,y = branches(state,bit)
        u.extend((127-254*x,127-254*y))
    require(decode(u)==bits[:-34],'ideal')
    cost,hits = optima([(0,50),(1,50),(2,-50),(3,50)])
    require(cost==-50 and hits[0]==(0,1),'interval')
    return dict(task=a.task_id,seed=a.seed,decoded=sha(bytes(bits[:-34])),cost=cost,hits=hits)


def signals(clean,a):
    def clamp(v):
        return min(32767,max(-32767,round(v)))
    require(len(clean)==893280,'frames')
    rng = random.Random(a.seed+9000000)
    x = array.array('h',(clamp(v+rng.gauss(0,a.sigma)) for v in array.array('h',clean)))
    turn = 24000+int((len(x)-72000)*.36)+a.shift
    yield 'full',x.tobytes()
    for name in ('step','ramp','dip'):
        y = x[:]
        width = 0 if name=='step' else 2400
        for i in range(turn,turn+width):
            phi = math.pi*(i-turn)/width
            y[i] = clamp(x[i]*abs(math.cos(phi)) if name=='dip' else
                         x[i]*math.cos(phi)-x[i-7]*math.sin(phi))
        if name!='dip':
            y[turn+width:] = array.array('h',(-v for v in x[turn+width:]))
        yield name,y.tobytes()


def summary(soft,p,truth):
    original = decode([v for s in soft for v in combine(list(zip(p,s,strict=True)))])
    alt,actions,end = replay(soft,p)
    ref = [(v>>j)&1 for v in truth for j in range(8)]
    def errors(bits):
        return sum(x!=y for x,y in zip(bits[:1920],ref))+max(0,1920-len(bits))
    new = sum(x==t and y!=t for t,x,y in zip(ref,original,alt))
    bad_records = [i for i in range(11) if
                   alt[(i*180//8)*8:min(1920,((i+1)*180//8)*8)] !=
                   ref[(i*180//8)*8:min(1920,((i+1)*180//8)*8)]]
    return dict(bad_records=bad_records,native=sha(bytes(original)),shadow=sha(bytes(alt)),stock_bits=errors(original),
                shadow_bits=errors(alt),new_bits=new,stock_end=marker(original),
                shadow_end=end,actions=actions)

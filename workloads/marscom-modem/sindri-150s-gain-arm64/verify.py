"""Reconstruct channel, rolling output, record gates and paired scoring."""
import array,base64,json,math,sys
from pathlib import Path
sys.dont_write_bytecode = True
sys.path.insert(0,str(Path(__file__).resolve().parent))
from core import require,setup,sha,compare,signals,smoke


def fnv(data):
    x = 1469598103934665603
    for v in data:
        x = (x^v)*1099511628211 % (1<<64)
    return f'{x:016x}'


def norm(obj):
    return json.dumps(obj,sort_keys=True,allow_nan=False)


def branches(state,bit):
    v = state | (bit<<6)
    return v>>1, (v & 0x5b).bit_count()%2, (v & 0x79).bit_count()%2

EDGES = [(s,*branches(s,b),b) for s in range(64) for b in (0,1)]
def decode(u,flush=False):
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
    if flush:
        survivor=words[scores.index(min(scores))]
        output.extend((survivor>>j)&1 for j in range(33,-1,-1))
    return output

EOM = bytes((0xd2,0xa6,0xa5,0x4d))
PATTERN = bytes((v>>j)&1 for v in EOM for j in range(8))
def marker(bits):
    return bytes(bits[:len(bits)//8*8]).find(PATTERN)


def check(row,a):
    h = row['header']
    require(h['mode']=='3' and h['frames']=='792240' and h['blocks']=='22'
            and h['blocks_same']=='1' and h['blocks_bytes']=='240' and row['early']==22,'native')
    raw = {}
    for k in ('whole','stream'):
        v = raw[k] = bytes.fromhex(row[k])
        require(len(v)==240 and h[k+'_bytes']=='240' and h[k+'_hash']==fnv(v)
                and h[k+'_exact']==str(int(v==a.truth)) and h[k+'_ok'] in ('0','1')
                and h[k+'_eom']==h['seq_'+k[0]]=='1','path')
        require(0<=float(h['cpu_'+k])<=60,'cpu')
    require(h['same']==str(int(raw['whole']==raw['stream'] and h['whole_ok']==h['stream_ok'])) and
            h['cat_hash']==fnv(raw['stream']) and h['blocks_exact']==h['stream_exact'],'agreement')
    u = array.array('b',bytes.fromhex(row['soft']))
    require(len(u)==24*180 and min(u)>=-127,'soft count')
    bits = decode(u)
    payload = raw['stream']
    require(marker(bits)==1920 and bits[:1920]==[(x>>j)&1 for x in payload for j in range(8)],'trellis')
    passes = []
    for i,(v,p),g in zip(range(22),row['records'],row['gates'],strict=True):
        index,scored,span,limit,q,floor,end = g
        span,limit,q,floor = map(float,(span,limit,q,floor))
        require(index==str(i) and scored=='1' and math.isfinite(q) and math.isfinite(span)
                and (limit,floor)==(1.5,.5) and int(end)==(-1 if i<21 else 1920),'gate')
        require(type(p)==int and p==int(span>=limit and q>=floor)
                and payload[i*90//8:(i+1)*90//8].hex()==v,'release')
        passes.append(p)
    require(h['blocks_pass']==h['stream_ok']==str(int(all(passes))),'passes')


a = setup(False)
d = json.loads(a.result.read_text())
if a.task_id=='smoke':
    require(norm(d)==norm(smoke(a)),'known answer')
else:
    require((d['task'],d['seed'],d['truth'])==(a.task_id,a.seed,sha(a.truth)),'identity')
    require(0<d['peak_kib']<=96*1024 and len(d['rows'])==3,'bounds')
    clean = base64.b64decode(d['clean'],validate=True)
    for row,(label,pcm) in zip(d['rows'],signals(clean,a),strict=True):
        require((row['label'],row['pcm'])==(label,sha(pcm)),'channel')
        l,r = row['stock'],row['trial']
        check(l,a)
        check(r,a)
        require(l['whole']==r['whole'] and l['header']['whole_ok']==r['header']['whole_ok'],'file')
        if label=='noise':
            require(l['soft']!=r['soft'],'no observed intervention')
        require(norm(row['score'])==norm(compare(a,l,r)),'rescoring')

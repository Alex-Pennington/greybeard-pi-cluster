"""Reconstruct all four channels, check stock evidence, rescore every shadow."""
import array,base64,json,math,sys
from pathlib import Path
sys.dont_write_bytecode = True
sys.path.insert(0,str(Path(__file__).resolve().parent))
from core import require,setup,sha,summary,signals,smoke,decode,combine,branches


def fnv(data):
    x = 1469598103934665603
    for v in data:
        x = (x^v)*1099511628211 % (1<<64)
    return f'{x:016x}'


def norm(obj):
    return json.dumps(obj,sort_keys=True,allow_nan=False)


def check(row,label,pcm,a):
    require((row['label'],row['pcm'])==(label,sha(pcm)),'waveform')
    h = row['header']
    require(h['mode']=='5' and h['frames']=='446640' and h['blocks'] in ('11','12')
            and h['blocks_same']=='1' and h['blocks_bytes']==h['stream_bytes'],'native')
    raw = {}
    for k in ('whole','stream'):
        v = raw[k] = bytes.fromhex(row['paths'][k])
        require(len(v) in (239,270) and h[k+'_bytes']==str(len(v)) and h[k+'_hash']==fnv(v)
                and h[k+'_exact']==str(int(v==a.truth)) and h[k+'_ok'] in ('0','1')
                and h[k+'_eom']==h['seq_'+k[0]]==str(int(len(v)==239)),'path')
        require(0<=float(h['cpu_'+k])<=180,'cpu')
    require(h['same']==str(int(raw['whole']==raw['stream'] and h['whole_ok']==h['stream_ok'])) and
            h['cat_hash']==fnv(raw['stream']),'agreement')
    p = row['positions']
    require(sha(' '.join(map(str,p)).encode())==
            '8c66ec6723e6c893a059b70429dc19288cedcbf6c15f22945a0882954539861b','permutation')
    data = array.array('b',bytes.fromhex(row['soft']))
    require(len(data)==8640 and 0<row['analysis_cpu']<420,'scope')
    soft = [data[j:j+720] for j in range(0,len(data),720)]
    u = [v for s in soft for v in combine(list(zip(p,s,strict=True)))]
    size=len(raw['stream'])
    nr=11 if size==239 else 12
    require(h['blocks']==str(nr),'shape')
    bits = decode(u,flush=True)
    payload = bytes(sum(bits[8*i+j]<<j for j in range(8)) for i in range(size))
    require(payload==raw['stream'],'payload binding')
    signs = []
    state = 0
    for bit in bits:
        state,x,y = branches(state,bit)
        signs.extend((1-2*x,1-2*y))
    passes = []
    for i,hexdata,record in zip(range(nr),row['blocks'],row['records'],strict=True):
        index,lo,hi,eof,mmse,scored,ok,width,n,miss,nonzero = map(int,record[:11])
        span,limit,q,floor = map(float,record[11:])
        require(all(math.isfinite(v) for v in (span,limit,q,floor)),'finite')
        require((index,lo,hi,eof,mmse,scored,width,n)==
                (i,180*i//8,min(size,180*(i+1)//8),int(i==11),0,1,180,180*min(i+2,nr if size==239 else 13)-34),'coverage')
        require((limit,floor)==(1.5,.5),'floors')
        require(ok==int(span>=limit and q>=floor) and payload[lo:hi].hex()==hexdata,'record')
        passes.append(ok)
        ix = range(i*360,min((i+1)*360,2*n))
        require(sum(u[j]!=0 for j in ix)==nonzero and
                (sum(u[j]*signs[j]<0 for j in ix) if len(ix)==360 else -1)==miss,'fec')
    require(h['blocks_pass']==str(int(all(passes))),'passes')
    require(h['stream_ok']==str(int(all(passes))),'acceptance')
    require(norm(row['result'])==norm(summary(soft,p,a.truth)),'shadow')
    require(row['result']['stock']['end']==(1912 if size==239 else -1),'stock marker')


a = setup(False)
d = json.loads(a.result.read_text())
if a.task_id=='smoke':
    require(norm(d)==norm(smoke(a)),'known answer')
else:
    require((d['task'],d['seed'],d['truth'])==(a.task_id,a.seed,sha(a.truth)),'identity')
    require(0<d['peak_kib']<=96*1024 and len(d['rows'])==4,'bounds')
    clean = base64.b64decode(d['clean'],validate=True)
    for row,(label,pcm) in zip(d['rows'],signals(clean,a),strict=True):
        check(row,label,pcm,a)

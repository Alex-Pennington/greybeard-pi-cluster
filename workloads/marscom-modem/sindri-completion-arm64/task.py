import time, signal
signal.alarm(3360)
deadline = time.monotonic()+3300
import array, hashlib, json, math, os, random, re, subprocess, sys, wave
from pathlib import Path
sys.dont_write_bytecode = True
sys.path.insert(0,str(Path(__file__).resolve().parent))
from common import setup, arms, score, seal, positions

a = setup(True)
root = Path.cwd()
os.chdir(a.work_dir)
family = a.family
mode = a.mode
if family=='D':
    wid,il = re.fullmatch(r'D(\d+)(\w+)',mode).groups()
    il = il.lower()

def run(tool,*args,feed=b''):
    remaining=deadline-time.monotonic()
    if remaining<1: raise TimeoutError(tool)
    p = subprocess.run([root/tool,*args],input=feed,capture_output=True,timeout=min(210,remaining))
    if p.returncode and not (tool=='stream_vs_whole' and p.returncode==1):
        raise RuntimeError((tool,p.returncode,p.stderr[-500:]))
    return p.stdout.decode()

def event(b,ok,eom,n,**extra):
    return dict(hex=b.hex(),n=int(n),ok=bool(ok),eom=bool(eom),**extra)

def sha(b):
    return hashlib.sha256(b).hexdigest()

def receive(raw):
    if family=='A':
        s = run('stream_vs_whole','--chunk','480','--expect','in','--dump','out','rx.wav')
        h = dict(re.findall(r'(\w+)=(\S+)',next(l for l in s.splitlines() if l.startswith('file='))))
        h.update(dict(re.findall(r'(\w+)=(\S+)',next(l for l in s.splitlines() if l.startswith('cat_hash=')))))
        assert int(h['frames'])==len(raw)//2
        paths = {}
        for k in ('whole','stream'):
            b = Path('out.'+k+'.bin').read_bytes()
            paths[k] = [event(b,int(h[k+'_ok']),int(h[k+'_eom']),h[k+'_bytes'],sequence=int(h['seq_'+k[0]]))]
        blocks = [dict(re.findall(r'(\w+)=(\S+)',l)) for l in s.splitlines() if l.startswith('  block ')]
        for block,v in zip(blocks,re.findall('^raw=(.*)$',s,re.M),strict=True):
            block['hex'] = v
        assert len(blocks)==int(h['blocks'])
        keys='cat_hash blocks blocks_bytes blocks_same blocks_pass mode ended_early frames'.split()
        keys+=[k+'_'+x for k in paths for x in ('hash','bytes','ok','eom')]
        return dict(paths,native={k:h[k] for k in keys},fallback=s.splitlines().count('fallback=1'),
                    blocks_equal=int(''.join(b['hex'] for b in blocks)==paths['stream'][0]['hex']),blocks=blocks,early=int(re.search(r'^early=(\d+)',s,re.M)[1]),
                    ended=h['ended_early'],detected=h['mode'])
    paths = {}
    proofs = {}
    for k in ('whole','stream'):
        rows = paths[k] = []
        stream = k=='stream'
        if family=='C':
            for f in Path('.').glob('*.bin'):
                f.unlink()
            s = run('appc_rx','--out-dir','.','--stream-48k' if stream else 'rx.wav',
                    feed=raw if stream else b'')
            s=proof(s,k,proofs)
            for l in s.splitlines():
                r = json.loads(l)
                if r['type']=='burst':
                    b = Path(r['payload_file']).read_bytes() if r['bytes'] else b''
                    rows.append(event(b,r['eom'] and r['mode']==mode[1:],r['eom'],r['bytes'],
                                      clean=r['clean'],detected=r['mode'],end=r['end_reason']))
        else:
            s = run('m110d_rx','--stream' if stream else 'rx.wav',
                    feed=Path('rx.wav').read_bytes() if stream else b'')
            s=proof(s,k,proofs)
            for part in re.split(r'^message=\d+\n',s,flags=re.M):
                if not part.strip():
                    continue
                h = dict(l.split('=',1) for l in part.splitlines() if '=' in l)
                b = re.sub(rb'\\x([0-9a-fA-F]{2})',lambda m:bytes([int(m[1],16)]),h.get('text','').encode())
                end = h.get('eom')=='1'
                sync = (h.get('acquired')=='1' and h.get('wid_checksum')=='ok' and
                        h.get('wid')==wid and h.get('interleaver')==
                        dict(us='ultra-short',s='short',m='medium',l='long')[il])
                rows.append(event(b,sync and end,end,h.get('bytes',0),sync=sync,
                                  detected=h.get('wid'),acquired=h.get('acquired')=='1',checksum=h.get('wid_checksum')=='ok',il=h.get('interleaver'),note=h.get('stream_note')))
        proofs[k]['digests']=[sha(bytes.fromhex(e['hex'])) for e in rows]
        assert proofs[k]['summary']==[k,len(rows),len(raw)//2]
    return dict(paths,native=proofs)

def proof(s,k,proofs):
    line,=[l for l in s.splitlines() if l.startswith('proof ')]
    _,side,count,frames=line.split()
    proofs[k]={'summary':[side,int(count),int(frames)]}
    return s.replace(line+'\n','')

def transmit(data,legacy):
    Path('in').write_bytes(data)
    if family=='A':
        run('noend' if legacy else 'modem_tx_wav','--mode',mode,'--lead','0.5','--tail','1.0','in','tx.wav')
    elif family=='C':
        run('appc_tx','--mode',mode[1:],'--out-rate','48000','--in','in','--out','tx.wav')
    else:
        run('m110d_tx','--wid',wid,'--il',il,'--superframes','3','--rate','8000','--in','in','-o','tx.wav')
    with wave.open('tx.wav') as w:
        assert w.getnchannels()==1 and w.getsampwidth()==2
        return w.getframerate(),array.array('h',w.readframes(w.getnframes()))

def clamp(v):
    return max(-32767,min(32767,round(v)))

def channel(x,fs):
    if a.kind=='noise':
        rng = random.Random(a.seed+9000000)
        return array.array('h',(clamp(v+rng.gauss(0,900)) for v in x))
    if a.kind=='fade':
        lag = fs//500
        return array.array('h',(clamp(.72*v+.5*math.sin(4*i/fs)*x[i-lag]) if i>=lag
                                else clamp(.72*v) for i,v in enumerate(x)))
    return x

def capture(label,data):
    if label in ('short','legacy'):
        fs,x = transmit(data,label=='legacy')
        x = channel(x,fs)
    else:
        fs,x = base
    source=sha(x.tobytes())
    y = x[:]
    stop = len(y)
    if '-' in label:
        change,cut = label.split('-')
        turn,mid,late = positions(a,len(y))
        stop = dict(full=len(y),mid=mid,late=late)[cut]
        assert 0<turn<stop<=len(y)
        if change!='none':
            width = 0 if change=='step' else min(fs//20,stop-turn)
            delay = max(1,round(fs/7200))
            for i in range(turn,turn+width):
                phi = math.pi*(i-turn)/width
                y[i] = clamp(x[i]*abs(math.cos(phi)) if change=='dip' else
                             x[i]*math.cos(phi)-x[i-delay]*math.sin(phi))
            if change!='dip':
                y[turn+width:stop] = array.array('h',(clamp(-v) for v in x[turn+width:stop]))
        if stop<len(y):
            if a.kind=='marked' and cut=='late':
                del y[stop:]
            else:
                y[stop:] = array.array('h',[0])*(len(y)-stop)
    raw = y.tobytes()
    with wave.open('rx.wav','wb') as w:
        w.setparams((1,2,fs,0,'NONE','NONE'))
        w.writeframes(raw)
    Path('in').write_bytes(data)
    with wave.open('rx.wav') as w:
        assert w.getframerate()==fs and w.readframes(w.getnframes())==raw
    r = receive(raw)
    cuts=[0,len(y)] if label in ('short','legacy') else [0,*positions(a,len(x)),len(x)]
    chunks=[sha(raw[2*i:2*j]) for i,j in zip(cuts,cuts[1:]) if j<=len(y)]
    r.update(source=source,frames=len(y),truth=sha(data),chunks=chunks,
             binding=seal([a.task_id,a.seed,label,sha(data),source,fs,len(y),stop,chunks,sha(raw),r['native']]))
    r.update(stop=stop,pcm=hashlib.sha256(raw).hexdigest(),fs=fs,
             scores={k:score(data,r[k]) for k in ('whole','stream')})
    return r

# Per-task positive witness, isolated from scored arms and seeded with this task.
saved=mode
mode=dict(A='1200S',C='C3200S',D='D1S')[family]
if family=='D': wid,il='1','s'
fs,x=transmit(a.truth[:32],False)
Path('rx.wav').write_bytes(Path('tx.wav').read_bytes())
witness=receive(x.tobytes())
control=[]
for side in ('whole','stream'):
    hit,=witness[side]
    assert hit['ok'] and hit['eom']
    control.append(sha(bytes.fromhex(hit['hex'])))
    assert control[-1]==sha(a.truth[:32])
mode=saved
if family=='D':
    wid,il=re.fullmatch(r'D(\d+)([usml]+)',mode[0]+mode[1:].lower()).groups()
fs,x = transmit(a.truth,False)
base = fs,channel(x,fs)
rows = [[label,capture(label,data)] for label,data in arms(a)]
a.result.write_text(json.dumps(dict(task=a.task_id,seed=a.seed,rows=rows,control=control,bounds=positions(a,len(x))),indent=1)+'\n')

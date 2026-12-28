import array, hashlib, json, math, os, random, re, subprocess, sys, wave
from pathlib import Path
sys.dont_write_bytecode = True
sys.path.insert(0,str(Path(__file__).resolve().parent))
from common import setup, arms, score

a = setup(True)
root = Path.cwd()
os.chdir(a.work_dir)
family = a.family
mode = a.mode
if family=='D':
    wid,il = re.fullmatch(r'D(\d+)(\w+)',mode).groups()
    il = il.lower()

def run(tool,*args,feed=b''):
    p = subprocess.run([root/tool,*args],input=feed,capture_output=True,timeout=210)
    if p.returncode and not (tool=='stream_vs_whole' and p.returncode==1):
        raise RuntimeError((tool,p.returncode,p.stderr[-500:]))
    return p.stdout.decode()

def event(b,ok,eom,n,**extra):
    return dict(hex=b.hex(),n=int(n),ok=bool(ok),eom=bool(eom),**extra)

def receive(raw):
    if family=='A':
        s = run('stream_vs_whole','--chunk','480','--expect','in','--dump','out','rx.wav')
        h = dict(re.findall(r'(\w+)=(\S+)',next(l for l in s.splitlines() if l.startswith('file='))))
        paths = {}
        for k in ('whole','stream'):
            b = Path('out.'+k+'.bin').read_bytes()
            paths[k] = [event(b,int(h[k+'_ok']),int(h[k+'_eom']),h[k+'_bytes'])]
        blocks = [dict(re.findall(r'(\w+)=(\S+)',l)) for l in s.splitlines() if l.startswith('  block ')]
        for block,v in zip(blocks,re.findall('^raw=(.*)$',s,re.M),strict=True):
            block['hex'] = v
        assert len(blocks)==int(h['blocks'])
        return dict(paths,blocks=blocks,early=int(re.search(r'^early=(\d+)',s,re.M)[1]),
                    ended=h['ended_early'],detected=h['mode'])
    paths = {}
    for k in ('whole','stream'):
        rows = paths[k] = []
        stream = k=='stream'
        if family=='C':
            for f in Path('.').glob('*.bin'):
                f.unlink()
            s = run('appc_rx','--out-dir','.','--stream-48k' if stream else 'rx.wav',
                    feed=raw if stream else b'')
            for l in s.splitlines():
                r = json.loads(l)
                if r['type']=='burst':
                    b = Path(r['payload_file']).read_bytes() if r['bytes'] else b''
                    rows.append(event(b,r['eom'] and r['mode']==mode[1:],r['eom'],r['bytes'],
                                      clean=r['clean'],detected=r['mode'],end=r['end_reason']))
        else:
            s = run('m110d_rx','--stream' if stream else 'rx.wav',
                    feed=Path('rx.wav').read_bytes() if stream else b'')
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
                                  detected=h.get('wid'),note=h.get('stream_note')))
    return paths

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
    y = x[:]
    stop = len(y)
    if '-' in label:
        change,cut = label.split('-')
        lo = dict(A=24000,C=12000,D=0)[family]
        hi = len(y)-dict(A=48000,C=12000,D=0)[family]
        pos = lambda f: lo+int((hi-lo)*f)
        turn,mid,late = pos(.36),pos(.57),pos(.85)
        if a.kind=='marked':
            turn,late = 255620,945720
        if a.kind=='clip':
            mid = 110400
            turn = 80000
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
    r = receive(raw)
    r.update(stop=stop,pcm=hashlib.sha256(raw).hexdigest(),fs=fs,
             scores={k:score(data,r[k]) for k in ('whole','stream')})
    return r

fs,x = transmit(a.truth,False)
base = fs,channel(x,fs)
rows = {label:capture(label,data) for label,data in arms(a)}
a.result.write_text(json.dumps(dict(task=a.task_id,seed=a.seed,rows=rows),indent=1)+'\n')

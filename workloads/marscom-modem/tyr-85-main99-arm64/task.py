import time, signal
signal.alarm(1710)
deadline=time.monotonic()+1650
import json, os, re, subprocess, sys, wave, hashlib, array
from pathlib import Path
sys.dont_write_bytecode=True
sys.path.insert(0,str(Path(__file__).resolve().parent))
from common import setup, panels, seal, assess
a=setup(True)
root=Path.cwd()
os.chdir(a.work_dir)
out=dict(task=a.task_id,seed=a.seed)
if a.task_id in panels:
    fam,snr,idx,n=panels[a.task_id]
    out['traces']={}
    for exe in ('pair_stock','pair_candidate'):
        raw=subprocess.check_output([root/exe,str(snr),str(a.seed),fam,idx,str(n)],
                                    timeout=deadline-time.monotonic())
        out['traces'][exe]=raw.decode().splitlines()
    out["summary"]=assess(a,out["traces"])
    out['binding']=seal([a.task_id,a.seed,out['traces']])
    a.result.write_text(json.dumps(out,indent=1))
    sys.exit()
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
            s = run(receiver,'--out-dir','.','--stream-48k' if stream else 'rx.wav',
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
        run('modem_tx_wav','--mode',mode,'--lead','0.5','--tail','1.0','in','tx.wav')
    elif family=='C':
        run('appc_tx','--mode',mode[1:],'--out-rate','48000','--in','in','--out','tx.wav')
    else:
        run('m110d_tx','--wid',wid,'--il',il,'--superframes','3','--rate','8000','--in','in','-o','tx.wav')
    with wave.open('tx.wav') as w:
        assert w.getnchannels()==1 and w.getsampwidth()==2
        return w.getframerate(),array.array('h',w.readframes(w.getnframes()))

out['cases']={}
for label in (['full','short','cut'] if family=='C' else ['full']):
    data=a.truth[:8] if label=='short' else a.truth
    if label!='cut':
        fs,x=transmit(data,False)
        if label=='full':
            full=x
    else:
        x=full[:len(full)//2]
    raw=x.tobytes()
    with wave.open('rx.wav','wb') as w:
        w.setparams((1,2,fs,0,'NONE','NONE'))
        w.writeframes(raw)
    Path('in').write_bytes(data)
    case=out['cases'][label]=dict(fs=fs,frames=len(x),pcm=sha(raw),truth=sha(data),runs={})
    for receiver in (['stock','candidate','probes'] if family=='C' else ['shared']):
        case['runs'][receiver]=receive(raw)
out['binding']=seal([a.task_id,a.seed,out['cases']])
a.result.write_text(json.dumps(out,indent=1))

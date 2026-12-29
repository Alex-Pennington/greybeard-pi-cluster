"""Measure stock events and an offline one-bit alternative, never transmit over a device."""
import array
import json
import math
import os
from pathlib import Path
import random
import subprocess
import sys
import wave

sys.dont_write_bytecode = True
root = Path(__file__).resolve().parent
sys.path.insert(0,str(root))
from core import arms, digest, setup
import filters

a = setup(True)
os.chdir(a.work_dir)
assert sys.byteorder=='little' and array.array('h').itemsize==2

def run(tool,*args,feed=b''):
    return subprocess.run([root/tool,*args],input=feed,capture_output=True,timeout=90,check=True)

def render(data):
    Path('in').write_bytes(data)
    run('appc_tx','--mode','12800US','--out-rate','48000','--in','in','--out','tx.wav')
    with wave.open('tx.wav') as w:
        assert (w.getnchannels(),w.getsampwidth(),w.getframerate())==(1,2,48000)
        return array.array('h',w.readframes(w.getnframes()))

def observe(pcm,bits):
    with wave.open('rx.wav','wb') as w:
        w.setparams((1,2,48000,0,'NONE','NONE'))
        w.writeframes(pcm.tobytes())
    paths=[]
    for side in ('whole','stream'):
        stream=side=='stream'
        args=['--out-dir','.','--stream-48k' if stream else 'rx.wav']
        feed=pcm.tobytes() if stream else b''
        stock=run('appc_rx',*args,feed=feed)
        lines=stock.stdout.decode().splitlines()
        assert lines.count(f'proof {side} 1 {len(pcm)}')==1
        b,=[json.loads(s) for s in lines if s.startswith('{"type":"burst"')]
        assert b['mode']=='12800US' and b['bits']==bits and b['bytes']==bits//8
        assert b['eom'] and b['end_reason']=='eom'
        path=Path(b['payload_file'])
        raw=path.read_bytes()
        path.unlink()
        obs=run('observer',*args,feed=feed)
        assert stock.stdout==obs.stdout and raw==path.read_bytes() and len(raw)*8==bits
        path.unlink()
        soft=[]
        for block in range((bits+1535)//1536):
            tag=f"S768 {b['variant']} {block} "
            line,=[s for s in obs.stderr.decode().splitlines() if s.startswith(tag)]
            v=list(map(float,line.split()[3:]))
            assert len(v)==1536 and all(map(math.isfinite,v))
            soft+=v
        del soft[bits:]
        assert all((v<0)==bool(raw[i//8]&(1<<(i%8))) for i,v in enumerate(soft))
        paths.append((raw,soft,bool(b['clean']),b['variant']))
    assert paths[0]==paths[1]
    return paths[0]

def clamp(v):
    return max(-32767,min(32767,round(v)))

def channel(x,arm):
    if arm in ('advance','delay'):
        kernel=getattr(filters,arm)
        padded=[0]*32+list(x)+[0]*32
        x=[clamp(math.fsum(w*padded[i+64-j] for j,w in enumerate(kernel))) for i in range(len(x))]
    elif arm=='echo':
        x=[clamp(v+.25*x[i-20]) if i>=20 else v for i,v in enumerate(x)]
    broad=random.Random(a.seed+9000000)
    fine=random.Random(a.seed+37000000)
    return array.array('h',(clamp(clamp(v+broad.gauss(0,900))+4*fine.gauss(0,1)) for v in x))

def compare(pcm,raw,soft,clean,variant):
    minima=[]
    for start in range(0,1920,64):
        minima.extend(sorted((abs(soft[j]),j) for j in range(start,start+64))[:2])
    (weak,index),(second,_) = sorted(minima)[:2]
    test=-1
    segments=[]
    count=0
    selected=raw
    if clean and weak<second:
        test=index
        other=bytearray(raw)
        other[index//8]^=1<<(index%8)
        x,z=render(raw),render(other)
        assert len(x)==len(z)==len(pcm)
        first,*parts=run('fit',feed=(pcm+x+z).tobytes()).stdout.splitlines()
        count=int(first)
        segments=[list(map(float,s.split())) for s in parts]
        if sum(s[0] for s in segments)>sum(s[1] for s in segments):
            selected=bytes(other)
    # Reference is used only for evaluation after selection.
    bad=[i for i in range(1920) if (raw[i//8]^a.truth[i//8])&(1<<(i%8))]
    return dict(pcm=digest(pcm),frames=len(pcm),whole=digest(raw),stream=digest(raw),
                clean=clean,variant=variant,minima=minima,test=test,windows=count,
                segments=segments,errors=bad,selected=digest(selected))

short=a.truth[:120]
control,_,ok,_=observe(render(short),960)
assert control==short and ok
source=render(a.truth)
rows={}
for arm in arms:
    pcm=channel(source,arm)
    rows[arm]=compare(pcm,*observe(pcm,1920))
a.result.write_text(json.dumps(dict(task=a.task_id,seed=a.seed,short=digest(control),
    source=digest(source),truth=digest(a.truth),rows=rows),allow_nan=False,indent=1)+'\n')

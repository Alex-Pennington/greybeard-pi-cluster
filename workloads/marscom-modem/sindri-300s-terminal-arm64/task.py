import array,base64,json,os,re,resource,signal,subprocess,sys,time,wave
from pathlib import Path
sys.dont_write_bytecode = True
root = Path(__file__).resolve().parent
sys.path.insert(0,str(root))
import core
from core import require,setup,sha,summary,signals,smoke


def deadline(signum, frame):
    # Unwind subprocess.run so it kills and reaps the active child.
    raise TimeoutError('420 s workload deadline')


signal.signal(signal.SIGALRM, deadline)
signal.alarm(420)
a = setup(True)
os.chdir(a.work_dir)


def run(name,*args):
    p = subprocess.run([root/name,*args],capture_output=True,timeout=60)
    require(p.returncode in ((0,1) if name=='rx' else (0,)),name)
    return p.stdout.decode().splitlines(),p.stderr.decode().splitlines()


def arm(label,pcm):
    with wave.open('rx.wav','wb') as f:
        f.setparams((1,2,48000,0,'NONE','NONE'))
        f.writeframes(pcm)
    for k in ('whole','stream'):
        Path('out.'+k+'.bin').unlink(missing_ok=True)
    lines,tr = run('rx','--chunk','480','--expect','in','--dump','out','rx.wav')
    heads = [x for x in lines if x.startswith(('cat_hash=','file='))]
    require(len(heads)==2 and 'fallback=1' not in lines,'native')
    h = dict(re.findall(r'(\w+)=(\S+)',' '.join(heads)))
    paths = {k:Path('out.'+k+'.bin').read_bytes().hex() for k in ('stream','whole')}
    blocks = [x[4:] for x in lines if x.startswith('raw=')]
    records = [x.split()[1:] for x in tr if x.startswith('T663 ') and x.split()[1].isdigit()]
    vectors = [list(map(int,x.split()[2:])) for x in tr if x.startswith('T663 map ')]
    p = vectors[0][::2]
    require(len(vectors)==12 and all(v[::2]==p for v in vectors),'maps')
    soft = [v[1::2] for v in vectors]
    last, = [x for x in tr if x.startswith('T663 final ')]
    marker,*bits = map(int,last.split()[2:])
    started = time.process_time()
    result = summary(soft,p,a.truth)
    cpu = time.process_time()-started
    require(bits==core.decode([v for s in soft for v in core.combine(list(zip(p,s)))])[:len(bits)] and marker==core.marker(bits),'history')
    return dict(label=label,pcm=sha(pcm),paths=paths,blocks=blocks,header=h,
                records=records,positions=p,soft=array.array('b',sum(soft,[])).tobytes().hex(),
                result=result,analysis_cpu=cpu)


def task():
    Path('in').write_bytes(a.truth)
    run('tx','--mode','300S','--lead','0.5','--tail','1.0','in','tx.wav')
    with wave.open('tx.wav','rb') as f:
        require((f.getnchannels(),f.getsampwidth(),f.getframerate())==(1,2,48000),'format')
        clean = f.readframes(f.getnframes())
    rows = [arm(k,x) for k,x in signals(clean,a)]
    return dict(task=a.task_id,seed=a.seed,truth=sha(a.truth),rows=rows,
                clean=base64.b64encode(clean).decode(),
                peak_kib=max(resource.getrusage(w).ru_maxrss for w in
                             (resource.RUSAGE_SELF,resource.RUSAGE_CHILDREN)))


a.result.write_text(json.dumps(smoke(a) if a.task_id=='smoke' else task(),allow_nan=False))

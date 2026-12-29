import array,base64,json,os,re,resource,signal,subprocess,sys,time,wave
from pathlib import Path
sys.dont_write_bytecode = True
root = Path(__file__).resolve().parent
sys.path.insert(0,str(root))
import core
from core import require,setup,sha,compare,signals,smoke


def deadline(signum, frame):
    # Unwind subprocess.run so it kills and reaps the active child.
    raise TimeoutError('420 s workload deadline')


signal.signal(signal.SIGALRM, deadline)
signal.alarm(420)
a = setup(True)
os.chdir(a.work_dir)


def run(name,*args):
    p = subprocess.run([root/name,*args],capture_output=True,timeout=60)
    require(p.returncode in ((0,1) if name in ('rx','trial') else (0,)),name)
    return p.stdout.decode().splitlines(),p.stderr.decode().splitlines()


def receive(name):
    for k in ('whole','stream'):
        Path('out.'+k+'.bin').unlink(missing_ok=True)
    lines,trace = run(name,'--chunk','480','--expect','in','--dump','out','rx.wav')
    heads = [x for x in lines if x.startswith(('cat_hash=','file='))]
    require(len(heads)==2 and 'fallback=1' not in lines,'native')
    h = dict(re.findall(r'(\w+)=(\S+)',' '.join(heads)))
    paths = {k:Path('out.'+k+'.bin').read_bytes().hex() for k in ('stream','whole')}
    blocks = [x[4:] for x in lines if x.startswith('raw=')]
    passes = [int(re.search(r' pass=([01])',x)[1]) for x in lines if x.startswith('  block ')]
    early, = [int(x.split('=')[1]) for x in lines if x.startswith('early=')]
    soft = [int(v) for x in trace if x.startswith('SOFT ') for v in x.split()[1:]]
    gates = [x.split()[1:] for x in trace if x.startswith('GATE ')]
    return dict(paths,header=h,gates=gates,soft=array.array('b',soft).tobytes().hex(),
                records=list(zip(blocks,passes,strict=True)),early=early)


def task():
    Path('in').write_bytes(a.truth)
    run('tx','--mode','150S','--lead','0.5','--tail','1.0','in','tx.wav')
    with wave.open('tx.wav','rb') as f:
        require((f.getnchannels(),f.getsampwidth(),f.getframerate())==(1,2,48000),'format')
        clean = f.readframes(f.getnframes())
    rows = []
    for label,pcm in signals(clean,a):
        with wave.open('rx.wav','wb') as f:
            f.setparams((1,2,48000,0,'NONE','NONE'))
            f.writeframes(pcm)
        left,right = receive('rx'),receive('trial')
        rows.append(dict(label=label,pcm=sha(pcm),stock=left,trial=right,score=compare(a,left,right)))
    return dict(task=a.task_id,seed=a.seed,truth=sha(a.truth),rows=rows,
                clean=base64.b64encode(clean).decode(),
                peak_kib=max(resource.getrusage(w).ru_maxrss for w in
                             (resource.RUSAGE_SELF,resource.RUSAGE_CHILDREN)))


a.result.write_text(json.dumps(smoke(a) if a.task_id=='smoke' else task(),allow_nan=False))

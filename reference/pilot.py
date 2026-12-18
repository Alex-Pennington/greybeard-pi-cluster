"""Deterministic BPSK/AWGN smoke test for Linux, Python 3.9+."""
import hashlib, json, math, os, platform, random, resource, sys, tempfile, time
from pathlib import Path
from audit import query, read

def canonical(x):
    return json.dumps(x,sort_keys=True,separators=(',',':'),allow_nan=False).encode()

def digest(data):
    return hashlib.sha256(data).hexdigest()

def build():
    return digest(Path(__file__).read_bytes()+Path(__file__).with_name('audit.py').read_bytes())

def tasks():
    for i in range(64):
        t=dict(id=i, replicate=i%16, eb_n0_db=[None,0,3,6][i//16], bits=100000,
               experiment='synthetic-BPSK-AWGN-v1')
        t['streams']={k:digest(canonical([t,k])) for k in ['data','noise']}
        yield t

def expected(t):
    db=t['eb_n0_db']
    return 0 if db is None else 0.5*math.erfc(math.sqrt(10**(db/10)))

def simulate(t):
    data, noise=[random.Random(int(t['streams'][k],16)) for k in ('data','noise')]
    db=t['eb_n0_db']
    sigma=0 if db is None else math.sqrt(0.5/10**(db/10))
    errors=0
    for _ in range(t['bits']):
        bit=data.getrandbits(1)
        y=2*bit-1+sigma*noise.gauss(0,1)
        errors+=bit!=(y>0)
    return errors

def publish(path,obj):
    payload=canonical(obj)
    with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as f:
        f.write(payload)
        f.flush()
        os.fsync(f.fileno())
    try:
        os.link(f.name,path)
    except FileExistsError:
        old=json.loads(path.read_bytes())
        if any(old[k]!=obj[k] for k in ('task','errors','manifest')):
            raise ValueError('conflicting retry for '+str(path))
    finally:
        os.unlink(f.name)

def main(args):
    action,folder,*rest=args
    root=Path(folder)
    table=list(tasks())
    manifest=dict(tasks=table,code_sha256=build(),python=platform.python_version())
    data=canonical(manifest)
    mid=digest(data)
    file=root/'manifest.json'
    if action=='init':
        root.mkdir()
        file.write_bytes(data)
        return
    if file.read_bytes()!=data:
        raise ValueError('manifest, code or Python version mismatch')
    if action=='run':
        i=int(rest[0])
        if not 0<=i<len(table):
            raise ValueError(i)
        t=table[i]
        start_flags=query('vcgencmd get_throttled')
        start=time.monotonic()
        errors=simulate(t)
        elapsed=time.monotonic()-start
        row=dict(task=t,manifest=mid,errors=errors,seconds=elapsed,host=platform.node(),
                 model=read('/proc/device-tree/model'),flags=[start_flags,query('vcgencmd get_throttled')],
                 rss_KiB=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                 slurm_job=os.getenv('SLURM_JOB_ID'),boot=read('/proc/sys/kernel/random/boot_id'))
        publish(root/f'{i}.json',row)
        return
    if action!='check':
        raise ValueError(action)
    wanted={f'{i}.json' for i in range(64)}|{'manifest.json'}
    found={p.name for p in root.glob('*.json')}
    if wanted!=found:
        raise ValueError('missing or unexpected files '+str(sorted(wanted^found)))
    streams=set()
    counts={}
    hosts=set()
    flagged=[]
    for i,t in enumerate(table):
        row=json.loads((root/f'{i}.json').read_bytes())
        e=row['errors']
        if row['manifest']!=mid or canonical(row['task'])!=canonical(t) or type(e)!=int or not 0<=e<=t['bits']:
            raise ValueError(f'bad record {i}')
        streams.update(t['streams'].values())
        hosts.add(row['host'])
        if row['flags']!=['throttled=0x0']*2:
            flagged.append(i)
        key=t['eb_n0_db']
        counts[key]=counts.get(key,0)+e
    if len(streams)!=128:
        raise ValueError('repeated seed')
    print('Hosts',sorted(hosts),'| tasks with unknown or nonzero flags',len(flagged))
    for t in table[::16]:
        key=t['eb_n0_db']
        n=t['bits']*16
        p=expected(t)
        print('Eb/N0 (None = clean)',key,'errors',counts[key],'bits',n,'BER',counts[key]/n,'theory',p)
        if abs(counts[key]-n*p)>6*math.sqrt(n*p*(1-p)):
            raise ValueError('synthetic control outside tolerance')
    print('Synthetic controls passed. No modem or hardware certification.')
    if '--pi' in rest and (flagged or len(hosts)!=4):
        raise ValueError('four distinct hosts with clean telemetry required')

if __name__=='__main__':
    main(sys.argv[1:])

"""Explicitly invoked CPU test. Run on a supervised, idle Pi only."""
import argparse, json, re, subprocess, time
from audit import query, read
p=argparse.ArgumentParser(description=__doc__)
p.add_argument('--workers',type=int,choices=range(1,5),required=True)
p.add_argument('--seconds',type=int,default=1800,choices=range(30,1801),metavar='30..1800')
args=p.parse_args()
if not re.match('Raspberry Pi [45] Model B',read('/proc/device-tree/model') or ''):
    raise SystemExit('requires Pi 4 or Pi 5 Model B')

def sample():
    flags=query('vcgencmd get_throttled')
    temp=query('vcgencmd measure_temp')
    print(json.dumps(dict(timestamp=time.time(),flags=flags,temp=temp,clock=query('vcgencmd measure_clock arm'))),flush=True)
    if flags!='throttled=0x0' or not temp or not re.fullmatch(r"temp=[0-9]+(?:[.][0-9]+)?'C",temp) or float(temp[5:-2])>=75:
        raise SystemExit('stopped on missing telemetry, flags or temperature limit')

sample()
start=time.monotonic()
with subprocess.Popen(['stress-ng','--cpu',str(args.workers),'--timeout',str(args.seconds)+'s']) as child:
    try:
        while child.poll() is None:
            try:
                child.wait(timeout=10)
            except subprocess.TimeoutExpired:
                sample()
            if time.monotonic()-start>args.seconds+45:
                raise SystemExit('load timeout')
        sample()
        if child.returncode or time.monotonic()-start<args.seconds-1:
            raise SystemExit('load failed or ended early')
    finally:
        if child.poll() is None:
            child.terminate()

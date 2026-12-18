"""Run from a private campaign folder on the verified station."""
import hashlib
import json
import multiprocessing as mp
import os
from pathlib import Path
import sys
import time

BASE = Path.home() / 'greybeard'
sys.path.insert(0, str(BASE))
import pilot
from station_check import sample, status, require

SECONDS = 86400
EXPECTED = '53b25592cef6d370430df994cb8f0ff0cc4710b2399f0d0841dad1b12c12f08e'


def capacity():
    for path in (BASE/'jobs').glob('*/state'):
        require(json.loads(path.read_bytes())['state'] in ('done','failed'), 'queue demand')
    return sample()


def write(state):
    state['utc'] = time.time()
    with open('trace.jsonl', 'a') as out:
        print(json.dumps(state), file=out, flush=True)
        os.fsync(out.fileno())
    Path('current.tmp').write_text(json.dumps(state))
    os.replace('current.tmp', 'current.json')


def inspect(state):
    now = status()
    state['latest'] = now
    require(now['alerts'] == [] and now['speed'] == 1000 and now['watchdog'] == 'active'
            and now['ntp'] == 'yes' and now['system'] == 'running' and now['zram'],
            'health evidence')
    for key in ('carrier', 'net', 'zram'):
        require(now[key] == state['baseline'][key], key + ' changed')


def run():
    os.umask(0o077)
    Path('trace.jsonl').touch(exist_ok=False)
    state = dict(phase='running', batches=0, samples=0, workers=4, duration=SECONDS,
                 code=pilot.build(), python=sys.version.split()[0], baseline=status())
    try:
        inspect(state)
        temp, mem = capacity()
        table = list(pilot.tasks())
        state.update(start=time.time(), peak_C=temp, min_KiB=mem, elapsed=0,
                     temp_C=temp, available_KiB=mem)
        start = time.monotonic()
        write(state)
        next_log = 60
        with mp.Pool(4) as pool:
            while time.monotonic()-start < SECONDS:
                launched = time.monotonic()
                job = pool.map_async(pilot.simulate, table, chunksize=1)
                while not job.ready():
                    job.wait(3)
                    temp, mem = capacity()
                    state.update(samples=state['samples']+1, temp_C=temp, available_KiB=mem,
                                 peak_C=max(temp, state['peak_C']), min_KiB=min(mem, state['min_KiB']))
                    require(time.monotonic()-launched < 60, 'batch timeout')
                result = job.get()
                require(hashlib.sha256(json.dumps(result).encode()).hexdigest() == EXPECTED,
                        'result mismatch')
                state['batches'] += 1
                state['elapsed'] = round(time.monotonic()-start, 3)
                if state['elapsed'] >= next_log or state['batches'] == 1:
                    inspect(state)
                    write(state)
                    next_log = (int(state['elapsed'])//60+1)*60
        inspect(state)
        require(state['elapsed'] >= SECONDS, 'short run')
        state.update(phase='passed', bits=state['batches']*6400000)
        write(state)
    except Exception as exc:
        state.update(phase='failed', reason=str(exc)[:160])
        write(state)
        raise


if __name__ == '__main__':
    run()

"""Run from a private campaign folder on the verified station."""
import argparse
import hashlib
import json
import multiprocessing as mp
import os
from pathlib import Path
import subprocess
import sys
import time

BASE = Path.home() / 'greybeard'
sys.path.insert(0, str(BASE))
import pilot
from station_check import sample, status, require
from ethernet import add_link_option, with_link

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


def diagnostics():
    stats = Path('/sys/class/net/eth0/statistics')
    net = {key: int((stats/key).read_text()) for key in
           ('rx_packets', 'tx_packets', 'rx_missed_errors', 'rx_fifo_errors', 'rx_nohandler')}
    soft = [row.split() for row in Path('/proc/net/softnet_stat').read_text().splitlines()]
    net['backlog_drops'] = sum(int(r[1], 16) for r in soft)
    net['time_squeeze'] = sum(int(r[2], 16) for r in soft)
    try:
        result = subprocess.check_output(['/usr/sbin/ethtool','-S','eth0'], text=True, timeout=3)
        for line in result.splitlines():
            k, _, v = line.strip().partition(':')
            if k in ('mdf_err_cnt','rbuf_err_cnt','rx_frame_errors','rx_over_errors'):
                net[k] = int(v)
    except (OSError, subprocess.SubprocessError, ValueError):
        net['driver_unavailable'] = True
    return net


def paging():
    keys = {'pswpin', 'pswpout', 'oom_kill'}
    data = {k: int(v) for k,v in (line.split() for line in Path('/proc/vmstat').read_text().splitlines())
            if k in keys}
    require(data.keys() == keys, 'missing paging telemetry')
    failed_read, failed_write = Path('/sys/block/zram0/io_stat').read_text().split()[:2]
    data.update(failed_read=int(failed_read), failed_write=int(failed_write))
    return data


def inspect(state):
    now = with_link(status(), state['baseline']['expected_mbps'])
    state['latest'] = now
    state['diagnostics'] = diagnostics()
    require(now['alerts'] == [] and now['watchdog'] == 'active'
            and now['ntp'] == 'yes' and now['system'] == 'running' and now['zram'],
            'health evidence')
    if state.get('observe_rx'):
        for field, value in now['net'].items():
            old = state['baseline']['net'][field]
            if field == 'rx_dropped':
                require(value >= state.get('rx_last', old), 'RX counter reset')
                state['rx_last'] = value
                state['rx_delta'] = value - old
            else:
                require(value == old, field + ' changed')
    else:
        require(now['net'] == state['baseline']['net'], 'net changed')
    require(now['carrier'] == state['baseline']['carrier'], 'carrier changed')
    if state.get('observe_writeback'):
        state['paging'] = paging()
        require(state['paging'] == state['initial_paging'], 'paging, OOM or zram I/O error')
        old = list(map(int, state['baseline']['zram'].split()))
        current = list(map(int, now['zram'].split()))
        require(len(current) == len(old) == 3 and current[1] == old[1]
                and current[2] >= state.get('last_writes', old[2]), 'unexpected backing activity')
        state['last_writes'] = current[2]
        state['backing_changed'] = state.get('backing_changed', False) or old != current
    else:
        require(now['zram'] == state['baseline']['zram'], 'zram changed')


def run():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--observe-rx', action='store_true')
    parser.add_argument('--observe-writeback', action='store_true')
    add_link_option(parser)
    args = parser.parse_args()
    baseline = with_link(status(), args.expected_mbps)
    os.umask(0o077)
    Path('trace.jsonl').touch(exist_ok=False)
    state = dict(observe_rx=args.observe_rx,
                 observe_writeback=args.observe_writeback,
                 phase='running', batches=0, samples=0, workers=4, duration=SECONDS,
                 code=pilot.build(), python=sys.version.split()[0], baseline=baseline)
    try:
        if state['observe_writeback']:
            state['initial_paging'] = paging()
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
        state.update(phase='review' if state.get('rx_delta') or state.get('backing_changed') else 'passed', bits=state['batches']*6400000)
        write(state)
    except Exception as exc:
        state.update(phase='failed', reason=str(exc)[:160])
        write(state)
        raise


if __name__ == '__main__':
    run()

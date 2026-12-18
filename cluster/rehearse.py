"""Workstation rehearsal of the expanded synthetic manifest and acceptance ledger."""
import argparse
from concurrent.futures import ProcessPoolExecutor
import json
import math
import os
from pathlib import Path
import platform
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'reference'))
import pilot


def tasks():
    for i in range(1024):
        task = dict(id=i, replicate=i//4, eb_n0_db=[None, 0, 3, 6][i%4],
                    bits=100000, experiment='synthetic-BPSK-AWGN-1024-v1')
        task['streams'] = {k: pilot.digest(pilot.canonical([task, k]))
                           for k in ('data', 'noise')}
        yield task


def manifest():
    return dict(tasks=list(tasks()), pilot=pilot.build(),
                runner=pilot.digest(Path(__file__).read_bytes()), python=platform.python_version())


def run_one(args):
    path, mid, task = args
    start = time.monotonic()
    errors = pilot.simulate(task)
    pilot.publish(path, dict(task=task, manifest=mid, errors=errors,
                             seconds=time.monotonic()-start))
    return task['id']


def validate(folder, spec):
    mid = pilot.digest(pilot.canonical(spec))
    if (folder/'manifest').read_bytes() != pilot.canonical(spec):
        raise ValueError('manifest changed')
    expected = {str(t['id'])+'.json' for t in spec['tasks']}
    if {p.name for p in folder.glob('*.json')} != expected:
        raise ValueError('missing or unexpected result')
    seeds = set()
    totals = [0]*4
    for t in spec['tasks']:
        row = json.loads((folder/f"{t['id']}.json").read_bytes())
        if (row['manifest'] != mid or pilot.canonical(row['task']) != pilot.canonical(t)
                or type(row['errors']) is not int or not 0 <= row['errors'] <= t['bits']):
            raise ValueError('invalid record')
        totals[t['id'] % 4] += row['errors']
        seeds.update(t['streams'].values())
    if len(seeds) != 2048:
        raise ValueError('stream collision')
    for t, e in zip(spec['tasks'][:4], totals):
        p = pilot.expected(t)
        n = t['bits']*256
        if abs(e-n*p) > 6*math.sqrt(n*p*(1-p)):
            raise ValueError('synthetic control failed')
    return dict(accepted=len(expected), streams=len(seeds), errors=totals, manifest=mid)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['run','check'])
    parser.add_argument('folder', type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    folder = args.folder.resolve()
    if folder.parent != ROOT/'local':
        parser.error('use a direct child of local/')
    spec = manifest()
    raw = pilot.canonical(spec)
    if args.action == 'run':
        folder.mkdir(parents=True, exist_ok=True)
        if not (folder/'manifest').exists():
            with (folder/'manifest').open('xb') as f:
                f.write(raw)
        if (folder/'manifest').read_bytes() != raw:
            raise ValueError('different build or manifest')
        mid = pilot.digest(raw)
        work = [(folder/f"{t['id']}.json", mid, t) for t in spec['tasks']]
        pending = [item for item in work if not item[0].exists()]
        with (folder/'attempts').open('a') as log, ProcessPoolExecutor(4) as pool:
            for path, _, task in pending:
                print('scheduled', task['id'], file=log)
            log.flush()
            for i in pool.map(run_one, pending, chunksize=4):
                print('published', i, file=log, flush=True)
            original = work[0][0].read_bytes()
            list(pool.map(run_one, [work[0]]*4))
            if work[0][0].read_bytes() != original:
                raise ValueError('duplicate altered winner')
            print('duplicate-replays 0 4', file=log)
    print(json.dumps(validate(folder, spec)))


if __name__ == '__main__':
    main()

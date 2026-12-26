import argparse
import hashlib
import json
from pathlib import Path
import subprocess

parser = argparse.ArgumentParser()
parser.add_argument('--task-id', required=True)
parser.add_argument('--seed', required=True, type=int)
parser.add_argument('--attempt-dir', required=True, type=Path)
parser.add_argument('--exit', required=True, type=int)
a = parser.parse_args()
i = a.seed


def check(ok):
    if not ok:
        raise SystemExit('invalid result')


r = json.loads((a.attempt_dir/'result.json').read_bytes())
check(a.exit == 0 and r['task'] == a.task_id == f'panel/{i}' and r['seed'] == i)
check(0 <= i < 119 and len(r['rows']) == 72)
batch, cell = divmod(i, 7)
prefix = ['continuous_', 'continuous_6400_', 'probe_decoy_'][cell // 3]
seed = [3400001, 3600001, 3500001][cell // 3] + 1000*(cell % 3) + 1000000*batch
snr = 24 + 3*(cell % 3) + 3*(3 <= cell <= 5)
flags = 'first_exact first_clean second_exact second_clean extra_clean'.split()
bits = bytearray()
totals = {str(k): [0]*4 for k in (-1, 0, 1)}
for n, x in enumerate(r['rows']):
    arm = n % 3 - 1
    check(x['arm'] == arm and x['snr'] == snr and x['seed'] == seed+n//6)
    check(x['test'] == prefix + ('ordinary', 'earlier_block')[n//3 % 2])
    check(all(type(x[k]) is int and x[k] in (0, 1) for k in flags[:-1]))
    bits.extend(x[k] for k in flags)
    fe, fc, se, sc, extra = bits[-5:]
    check(x['wrong'] == int((fc > fe) or (sc > se)))
    check(0 <= extra <= x['burst_count'] <= 255)
    check(x['burst_count'] >= extra + max(fc, fe) + max(sc, se))
    check(not fe or x['first_bits'] > 0 and x['first_aligned'] == 1)
    check(not se or cell != 6 and x['second_start'] >= 0)
    for j, v in enumerate([sc == se == 1, fc > fe, sc > se, extra]):
        totals[str(arm)][j] += v
for arm, values in totals.items():
    check(r[arm] == values)
if i == 0:
    check(hashlib.sha256(bits).hexdigest() == 'f149cc8d280dd905bcfacf71b450b4265ff840be2a3e1ce74550b265fade8c9b')

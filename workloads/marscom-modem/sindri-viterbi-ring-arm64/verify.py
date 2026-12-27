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
modes = '75S 75L 150S 150L 300S 300L 600S 600L 1200S 1200L 2400S 2400L 4800S'.split()
grid = [(m, ch, level if ch == 'noise' else 0)
        for m, level in zip(modes, [-4,-4,-2,-2,-2,-2,0,0,5,5,9,9,16])
        for ch in ('clean', 'noise')]
grid += [(m, ch, 8) for ch in ('poor', 'moderate') for m in modes[4:12:2]]
import math

check(0 <= i < 80)
runs = r['runs']
order = ['base','ring','ring','base'] if i%2 == 0 else ['ring','base','base','ring']
if i < 12:
    check(r['base'] == r['ring'] == [257285, 'c2ee3054a22e7eed5981faa0bd71d8907e9830784e4f12d60b97af503c4921ce'])
    check(len(runs) == 16)
    for n, (arm, depth, length, seconds, checksum) in enumerate(runs):
        ref = [(35,720,17),(35,32768,21),(128,720,17),(128,32768,24)][n//4]
        check(arm == order[n%4] and (int(depth),int(length),int(checksum)) == ref)
        check(0 < float(seconds) < 30)
else:
    check(r['case'] == list(grid[(i-12)//2]) and len(bytes.fromhex(r['audio'])) == 32)
    check(len(runs) == 2 and runs[0][2:] == runs[1][2:])
    target = (b'DE AAM402 STREAM 173 THE QUICK BROWN FOX JUMPS OVER THE LAZY DOG 0123456789 '*4)[:200]
    for n, (arm, times, status, fields, blocks, payloads) in enumerate(runs):
        check(arm == order[n] and status in (0,1) and len(payloads) == len(times) == 2)
        check(all(math.isfinite(t) and 0 <= t < 1200 for t in times))
        for k, hx in zip(('whole','stream'), payloads):
            data = bytes.fromhex(hx)
            check(len(data) == int(fields[k+'_bytes']))
            check(int(fields[k+'_exact']) == int(data == target))
            if r['case'][1] == 'clean':
                check(data == target and fields[k+'_ok'] == '1')

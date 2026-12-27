import argparse
import hashlib
import json
from pathlib import Path
import subprocess

parser = argparse.ArgumentParser()
parser.add_argument('--task-id', required=True)
parser.add_argument('--seed', required=True, type=int)
parser.add_argument('--attempt-dir', required=True, type=Path)
parser.add_argument('--work-dir', required=True, type=Path)
a = parser.parse_args()
i = a.seed
work = a.work_dir.resolve()
result = dict(task=a.task_id, seed=i)
cells = [('3200', 24, 3400001), ('3200', 27, 3401001), ('3200', 30, 3402001),
         ('6400', 27, 3600001), ('6400', 30, 3601001), ('6400', 33, 3602001),
         ('decoy', 24, 3500001)]
family, snr, seed = cells[i % 7]
seed += (i // 7) * 1000000
raw = subprocess.check_output(['./paired', str(snr), str(seed), family])
rows = [json.loads(line) for line in raw.splitlines()]
for row in rows:
    del row['decode_cpu_ms']
result['rows'] = rows
for arm in [-1, 0, 1]:
    group = rows[arm+1::3]
    result[str(arm)] = [sum(x['second_clean'] * x['second_exact'] for x in group),
                        sum(x['first_clean'] and not x['first_exact'] for x in group),
                        sum(x['second_clean'] and not x['second_exact'] for x in group),
                        sum(x['extra_clean'] for x in group)]
(a.attempt_dir/'result.json').write_text(json.dumps(result, indent=2) + '\n')

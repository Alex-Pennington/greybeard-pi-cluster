# SPDX-License-Identifier: GPL-3.0-or-later
"""Single paired offline decode. Emit counters and digests, never audio."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys


def digest(data):
    return hashlib.sha256(data).hexdigest()


def result(fields):
    values = list(map(int, fields[:9]))
    data = bytes.fromhex(fields[9]) if fields[9] != '-' else b''
    return dict(counts=values, size=len(data), payload=digest(data))


def main(task, number, dest, work):
    mode = 'clean' if task == 'smoke' else task.split('-')[0]
    seed = int(number)
    order = '10' if (seed+int(mode in ('dual','nullcw','othercw'))) % 2 else '01'
    wave = Path(work)/'input'
    proc = subprocess.run(['./paired', number, mode, order, wave], capture_output=True,
                          text=True, check=True, timeout=140)
    truth, one, two = proc.stdout.splitlines()
    arms = {}
    for tag, line in zip(order, (one,two), strict=True):
        fields = line.split()
        if len(fields) != 26 or fields[0] != tag:
            raise ValueError('arm identity')
        fit, mask, fallback, cpu, peak = map(int, fields[1:6])
        arms[tag] = dict(fit=fit, mask=mask, fallback=fallback, cpu_ns=cpu, peak_kib=peak,
                         first=result(fields[6:16]), final=result(fields[16:]))
    row = dict(task=task, seed=seed, mode=mode, order=order, arms=arms,
               truth=digest(bytes.fromhex(truth)), wave=digest(wave.read_bytes()))
    (Path(dest)/'result.json').write_text(json.dumps(row, sort_keys=True)+'\n')


if __name__ == '__main__':
    main(*sys.argv[1:])

# SPDX-License-Identifier: GPL-3.0-or-later
"""A single input, one paired receiver process. Retain digests and counters only."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys


def digest(x):
    return hashlib.sha256(x).hexdigest()


def main(task, seed, dest, work):
    mode = 'clean' if task == 'smoke' else task.split('-')[0]
    order = '10' if (int(seed) % 2) ^ (mode == 'dual') else '01'
    wave = Path(work)/'wave'
    cmd = ['./paired', seed, 'short', '8', '75', '20', '2', '0', '300', '2700',
           mode, order, '2', 'write', str(wave)]
    p = subprocess.run(cmd, check=True, capture_output=True, text=True, timeout=135)
    truth, one, two = p.stdout.splitlines()
    l1, l2 = p.stderr.splitlines()
    arms = {}
    for name, row, log in zip(order, (one, two), (l1, l2), strict=True):
        tag, *counters, got = row.split(' ')
        label, fitted = log.split()
        if name != tag or tag != label or len(counters) != 13:
            raise ValueError('arm identity')
        x = list(map(int, counters))
        data = bytes.fromhex(got)
        exact = x[:4] == [1, 1, 1, len(truth)*4] and got == truth and not mode.startswith('null')
        arms[name] = dict(counts=x, size=len(data), payload=digest(data), mhz=int(fitted),
                          state='E' if exact else 'W' if x[2] else 'M')
    result = dict(task=task, seed=int(seed), mode=mode, order=order, wave=digest(wave.read_bytes()),
                  truth=digest(bytes.fromhex(truth)), arms=arms, pair=arms['0']['state']+arms['1']['state'])
    (Path(dest)/'result.json').write_text(json.dumps(result, sort_keys=True)+'\n')


if __name__ == '__main__':
    main(*sys.argv[1:])

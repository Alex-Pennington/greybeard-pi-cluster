# SPDX-License-Identifier: GPL-3.0-or-later
"""Conditional screen on independent normalized 1200S soft observations."""
import hashlib
import json
import math
from pathlib import Path
import random
import resource
import struct
import sys
import time

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import scalar1102r as gate

FIRST = 11031000
POINTS = (364, 413, 3)


def validate(name, seed):
    if (name, seed) != ('smoke', FIRST+32) and not (
            FIRST <= seed < FIRST+32 and name == f'admit-{seed}'):
        raise ValueError('task')


def data(seed):
    # Start after equalization and de-rotation by the true constellation.
    # Approximate normal noise from 12 uniform draws with unit variance.
    rng = random.Random(seed)
    sd = 0 if seed == FIRST+32 else math.sqrt(.4*10**(-(8+seed % 2)/10))
    def noise():
        return sd*(sum(rng.random() for _ in range(12))-6.)
    y = [[complex(1+noise(), noise()) for _ in range(40)] for _ in range(144)]
    labels = [[rng.randrange(4) for _ in range(20)] for _ in range(144)]
    return y, labels


def evidence(name, seed):
    validate(name, seed)
    clean, truth = data(seed)
    # Same data for every variant. Only the claimed direction changes.
    digest = hashlib.sha256()
    for row in clean:
        for z in row:
            digest.update(struct.pack('<ii', round(z.real*10000), round(z.imag*10000)))
    for row in truth:
        digest.update(bytes(row))
    rows = []
    for b, i in [(-1, -1)] + [(b, i) for b in range(4) for i in POINTS]:
        x = [row[:] for row in clean]
        labels = [row[:] for row in truth]
        if b >= 0:
            # Enumerate transmitted bits in read order independently of the gate.
            changed = 0
            points = (1, 1j, -1j, -1)
            for j in range(1360):
                row = j % 40
                k = ((j//40+19*row) % 36)*40 + (9*row) % 40
                tap = k//2-i
                if 0 <= tap < 7 and (91, 121)[k % 2] & (64 >> tap):
                    f, col = 36*b+j//40, j//2 % 20
                    old = labels[f][col]
                    new = old ^ (2 if j % 2 == 0 else 1)
                    x[f][col] *= points[old] / points[new]
                    labels[f][col] = new
                    changed += 1
            if changed != (8 if i == 3 else 7):
                raise ValueError('mapping')
        approved, peak = gate.screen(True, x, labels)
        rows.append([b, i, 1, int(approved), round(peak[0]*1000)])
    # A prior refusal is binding even on perfect data or no observations.
    for x in (clean, []):
        approved, peak = gate.screen(False, x, truth)
        if peak is not None:
            raise ValueError('refusal rescored')
        rows.append([-2, len(x), 0, int(approved), None])
    return dict(task=name, seed=seed, digest=digest.hexdigest(), rows=rows)


if __name__ == '__main__':
    task, seed, out, work = sys.argv[1:]
    start = time.process_time_ns()
    result = evidence(task, int(seed))
    result['cpu_ns'] = time.process_time_ns()-start
    result['rss_kib'] = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    Path(out, 'result.json').write_text(json.dumps(result, sort_keys=True)+'\n')

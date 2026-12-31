# SPDX-License-Identifier: GPL-3.0-or-later
"""Conditional screen on independent normalized 600S soft observations."""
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
import scalar1102p as gate

FIRST = 11027000
POINTS = (258, 335, 336, 24)


def validate(name, seed):
    if (name, seed) != ('smoke', FIRST+32) and not (
            FIRST <= seed < FIRST+32 and name == f'admit-{seed}'):
        raise ValueError('task')


def data(seed):
    # Start after equalization and de-rotation by the true constellation.
    # Approximate normal noise from 12 uniform draws with unit variance.
    rng = random.Random(seed)
    sd = 0 if seed == FIRST+32 else math.sqrt(.4*10**(-(5+seed % 2)/10))
    def noise():
        return sd*(sum(rng.random() for _ in range(12))-6.)
    return [[complex(1+noise(), noise()) for _ in range(40)] for _ in range(144)]


def evidence(name, seed):
    validate(name, seed)
    clean = data(seed)
    # Same data for every variant. Only the claimed direction changes.
    digest = hashlib.sha256()
    for row in clean:
        for z in row:
            digest.update(struct.pack('<ii', round(z.real*10000), round(z.imag*10000)))
    rows = []
    for b, i in [(-1, -1)] + [(b, i) for b in range(4) for i in POINTS]:
        x = [row[:] for row in clean]
        if b >= 0:
            # Enumerate transmitted bits in read order independently of the gate.
            changed = 0
            for j in range(680):
                row = j % 40
                k = ((j//40+row) % 18)*40 + (9*row) % 40
                tap = k//2-i
                if 0 <= tap < 7 and (91, 121)[k % 2] & (64 >> tap):
                    x[36*b+j//20][j % 20] *= -1
                    changed += 1
            if changed != (8 if i == 24 else 6):
                raise ValueError('mapping')
        approved, peak = gate.screen(True, x)
        rows.append([b, i, 1, int(approved), round(peak[0]*1000)])
    # A prior refusal is binding even on perfect data or no observations.
    for x in (clean, []):
        approved, peak = gate.screen(False, x)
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

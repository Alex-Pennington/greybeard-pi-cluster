# SPDX-License-Identifier: GPL-3.0-or-later
"""Pair versus single screen on independent normalized 1200S soft observations."""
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
import pair1102s as pair

FIRST = 11033000
POINTS = ((27, 28), (29, 32), (413, 416))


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
    controls = [(-1, ()), (3, (413,))]
    for b, bits in controls + [(b, p) for b in range(4) for p in POINTS]:
        x = [row[:] for row in clean]
        labels = [row[:] for row in truth]
        if b >= 0:
            # Send an impulse train through an independent register in time order.
            coded, state = [], 0
            for t in range(720):
                state = (state >> 1) | (64 if t in bits else 0)
                coded.extend((state & poly).bit_count() % 2 for poly in (91, 121))
            sent = []
            for j in range(1360):
                row = j % 40
                idx = ((j//40+19*row) % 36)*40 + (9*row) % 40
                sent.append(coded[idx])
            if sum(sent) != 7:
                raise ValueError('mapping')
            points = (1, 1j, -1j, -1)
            for j in range(680):
                mask = 2*sent[2*j] + sent[2*j+1]
                if mask:
                    f, col = 36*b+j//20, j % 20
                    old = labels[f][col]
                    labels[f][col] ^= mask
                    x[f][col] *= points[old] / points[old ^ mask]
        prior, one = gate.screen(True, x, labels)
        approved, two = pair.screen(prior, x, labels)
        rows.append([b, list(bits), int(prior), int(approved), round(one[0]*1000),
                     None if two is None else round(two[0]*1000)])
    prior, _ = gate.screen(False, [], [])
    approved, two = pair.screen(prior, [], [])
    if two is not None:
        raise ValueError('prior refusal rescored')
    rows.append([-2, [], int(prior), int(approved), None, None])
    return dict(task=name, seed=seed, digest=digest.hexdigest(), rows=rows)


if __name__ == '__main__':
    task, seed, out, work = sys.argv[1:]
    start = time.process_time_ns()
    result = evidence(task, int(seed))
    result['cpu_ns'] = time.process_time_ns()-start
    result['rss_kib'] = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    Path(out, 'result.json').write_text(json.dumps(result, sort_keys=True)+'\n')

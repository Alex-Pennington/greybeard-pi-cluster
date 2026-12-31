# SPDX-License-Identifier: GPL-3.0-or-later
"""Conditional 600L prefix comparisons on fresh equalized observations."""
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
from tail1102q import odds, retain

FIRST = 11029000
# Offset of each flipped input in the last 48 bits, from the 1102m generator.
CHANGES = {0: (),
 6: (42, 44, 46),
 8: (40, 42, 44),
 9: (39, 41, 43, 47),
 12: (36, 38, 40, 44, 45),
 16: (32, 34, 36, 40, 41, 44, 45, 46),
 20: (28, 30, 32, 36, 37, 40, 41, 42, 45),
 25: (23, 25, 27, 31, 32, 35, 36, 37, 38, 39, 40, 42, 43, 44, 46)}


def evidence(name, seed):
    smoke = (name, seed) == ('smoke', FIRST+32)
    if not smoke and not (name == f'prefix-{seed}' and FIRST <= seed < FIRST+32):
        raise ValueError('task')
    rng = random.Random(seed)
    variance = .4*10**(-(5+2*(seed % 2))/10)
    sd = 0 if smoke else math.sqrt(variance)
    y = [1 + sd*(sum(rng.random() for _ in range(12))-6.) for _ in range(96)]
    digest = hashlib.sha256(struct.pack('<96i', *(round(z*10000) for z in y)))
    # Last 40 sent coded bits are hidden. Compute the permutation in read order.
    hidden = set()
    for sent in range(5720, 5760):
        row = sent % 40
        coded = ((sent//40+127*row) % 144)*40 + (row*9) % 40
        if coded >= 5664:
            hidden.add(coded-5664)
    if hidden != {2, 49, 56}:
        raise ValueError('layout')
    rows = []
    for d, offsets in CHANGES.items():
        costs = []
        for i in range(96):
            flip = sum(0 <= i//2-j <= 6 and bool((91,121)[i%2] & (64 >> (i//2-j)))
                       for j in offsets) % 2
            value = (-1 if flip else 1)*2*y[i]/variance
            costs.append(0. if i in hidden else min(10., max(-10., value)))
        scores = odds(zip_pairs(costs))
        rows.append([d, 359, retain(scores), [round(z*1000) for z in scores]])
    return dict(task=name, seed=seed, digest=digest.hexdigest(), rows=rows)


def zip_pairs(costs):
    return list(zip(costs[::2], costs[1::2], strict=True))


if __name__ == '__main__':
    name, seed, out, work = sys.argv[1:]
    start = time.process_time_ns()
    result = evidence(name, int(seed))
    result['cpu_ns'] = time.process_time_ns()-start
    result['rss_kib'] = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    Path(out, 'result.json').write_text(json.dumps(result, sort_keys=True)+'\n')

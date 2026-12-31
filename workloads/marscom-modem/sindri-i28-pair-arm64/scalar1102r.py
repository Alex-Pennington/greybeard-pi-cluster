# SPDX-License-Identifier: GPL-3.0-or-later
"""1200S supplied-claim veto. Inputs are equalized symbols and claimed dibits."""
from collections import Counter
import math
from statistics import median

GRAY = (1, 1j, -1j, -1)


def mapping():
    """Map each remerged single-bit change to data symbols and XOR masks."""
    out = {}
    for bit in range(714):
        cells = {}
        for tap in range(7):
            for k, poly in enumerate((91, 121)):
                if poly & (64 >> tap):
                    j = 2*(bit+tap)+k
                    row = (j*9) % 40
                    sent = row + 40*((j//40-19*row) % 36)
                    i = sent//2
                    cells[i] = cells.get(i, 0) ^ (2 >> (sent % 2))
        if len(cells) != 10 or not set(cells.values()) <= {1, 2}:
            raise ValueError('unexpected dibit collision')
        out[bit] = tuple(sorted(cells.items()))
    return out


ALL = mapping()
EVENTS = {bit: tuple((j, mask) for j, mask in cells if j < 680)
          for bit, cells in ALL.items() if cells[-1][0] >= 680}
if Counter(map(len, EVENTS.values())) != {7: 2, 8: 78, 9: 237}:
    raise ValueError('layout')
LIMIT = math.log(4*len(EVENTS) / 1e-6)


def strongest(rows, labels):
    """Data rotated by claim, probes by scrambler. Ignore the two tail frames."""
    if len(rows) != 144 or len(labels) != 144:
        raise ValueError('incomplete')
    peaks = []
    for b in range(4):
        start = 36*b
        active = rows[start:start+34]
        gains, powers = [], []
        for f, row in enumerate(active):
            if len(row) != 40 or any(not math.isfinite(abs(x)) for x in row):
                raise ValueError('symbol')
            z = active[max(f-1, 0)][20:] + row[20:]
            g = sum(z)/40
            gains.append(g)
            powers.append(median(abs(x-g)**2 for x in z)/math.log(2)+1e-30)
        floor = median(powers)
        costs = []
        for f, (row, g, noise) in enumerate(zip(active, gains, powers, strict=True)):
            dibits = labels[start+f]
            if len(dibits) != 20 or any(type(t) is not int or t not in range(4) for t in dibits):
                raise ValueError('dibits')
            for y, t in zip(row[:20], dibits, strict=True):
                pair = []
                for mask in (1, 2):
                    alt = g * GRAY[t ^ mask] * GRAY[t].conjugate()
                    delta = (abs(y-g)**2 - abs(y-alt)**2) / max(floor, noise)
                    if not math.isfinite(delta):
                        raise ValueError('cost')
                    pair.append(max(-10., min(10., delta)))
                costs.append(pair)
        peaks.append(max((sum(costs[j][mask-1] for j, mask in cells), b, bit)
                         for bit, cells in EVENTS.items()))
    return max(peaks)


def screen(approved, rows, labels):
    if type(approved) is not bool:
        raise ValueError('approval')
    if not approved:
        return False, None
    peak = strongest(rows, labels)
    return peak[0] < LIMIT, peak

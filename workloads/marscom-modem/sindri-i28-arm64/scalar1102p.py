# SPDX-License-Identifier: GPL-3.0-or-later
"""Scalar 1102p admission component. Standard library, post-equalizer only."""
import math
from statistics import median

LIMIT = math.log(504 / 1e-6)


def mapping():
    # Each coded bit is mapped to (read frame, data column) or omitted.
    out = {}
    for bit in range(354):
        cells = []
        for tap in range(7):
            for k, poly in enumerate((91, 121)):
                if not poly & (64 >> tap):
                    continue
                j = 2*(bit+tap)+k
                row = (j*9) % 40
                sent = row + 40*((j//40-row) % 18)
                if sent < 680:
                    cells.append(sent)
        if len(cells) < 10:
            out[bit] = tuple(sorted(cells))
    if len(out) != 126:
        raise ValueError('event count')
    return out


EVENTS = mapping()


def strongest(rows):
    """144 rows. De-rotate data by the claim and probes by the scrambler."""
    if len(rows) != 144:
        raise ValueError('incomplete')
    peaks = []
    for b in range(4):
        active = rows[36*b:36*b+34]
        gain, power = [], []
        for f, row in enumerate(active):
            if len(row) != 40 or any(not math.isfinite(abs(x)) for x in row):
                raise ValueError('symbol')
            z = active[max(f-1, 0)][20:] + row[20:]
            g = sum(z)/40
            gain.append(g)
            power.append(median(abs(x-g)**2 for x in z)/math.log(2)+1e-30)
        floor = median(power)
        costs = []
        for row, g, noise in zip(active, gain, power, strict=True):
            for y in row[:20]:
                delta = -4*(y*g.conjugate()).real / max(floor, noise)
                if not math.isfinite(delta):
                    raise ValueError('cost')
                costs.append(max(-10., min(10., delta)))
        peaks.append(max((sum(costs[j] for j in cells), b, bit)
                         for bit, cells in EVENTS.items()))
    return max(peaks)


def screen(approved, rows):
    if type(approved) is not bool:
        raise ValueError('stock flag')
    if not approved:
        return False, None
    peak = strongest(rows)
    return peak[0] < LIMIT, peak

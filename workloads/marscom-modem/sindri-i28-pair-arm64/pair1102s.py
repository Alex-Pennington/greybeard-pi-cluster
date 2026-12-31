# SPDX-License-Identifier: GPL-3.0-or-later
"""Additional 1200S two-bit veto for approved claims, standard library."""
import math
from statistics import median

from scalar1102r import ALL, GRAY, LIMIT


def events():
    for i in range(714):
        for j in range(i+1, min(i+7, 714)):
            changes = dict(ALL[i])
            for k, m in ALL[j]:
                changes[k] = changes.get(k, 0) ^ m
            visible = [(k, m) for k, m in changes.items() if m and k < 680]
            if sum(m.bit_count() for _, m in visible) == 7:
                yield (i, j), tuple(sorted(visible))


PAIRS = dict(events())
if len(PAIRS) != 16:
    raise ValueError('unexpected pair count')


def screen(approved, rows, labels):
    """Same coordinates as scalar1102r. The incoming decision includes the single veto."""
    if type(approved) is not bool:
        raise ValueError('approval')
    if not approved:
        return False, None
    if len(rows) != 144 or len(labels) != 144:
        raise ValueError('incomplete')
    peaks = []
    for b in range(4):
        start = b*36
        active = rows[start:start+34]
        gains, powers = [], []
        for f, row in enumerate(active):
            ts = labels[start+f]
            if (len(row) != 40 or any(not math.isfinite(abs(z)) for z in row) or
                    len(ts) != 20 or any(type(t) is not int or t not in range(4) for t in ts)):
                raise ValueError('symbol')
            z = active[max(0, f-1)][20:] + row[20:]
            gain = sum(z)/40
            gains.append(gain)
            powers.append(median(abs(p-gain)**2 for p in z)/math.log(2)+1e-30)
        floor = median(powers)
        for bits, cells in PAIRS.items():
            score = 0.
            for j, mask in cells:
                f, i = divmod(j, 20)
                t = labels[start+f][i]
                alt = GRAY[t ^ mask] * GRAY[t].conjugate()
                y, g = active[f][i], gains[f]
                delta = 2*(y.conjugate()*g*(alt-1)).real / max(floor, powers[f])
                if not math.isfinite(delta):
                    raise ValueError('cost')
                score += min(10., max(-10., delta))
            peaks.append((score, b, bits))
    peak = max(peaks)
    return peak[0] < LIMIT, peak

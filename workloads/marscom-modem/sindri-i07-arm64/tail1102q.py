# SPDX-License-Identifier: GPL-3.0-or-later
"""I07 research component. Free-suffix log evidence for a 600L partial prefix."""
import math

LIMIT = math.log(1e6)


def arc(reg):
    return (reg >> 1, (reg & 91).bit_count() & 1, (reg & 121).bit_count() & 1)


ARCS = [(arc(s), arc(s+64)) for s in range(64)]


def plus(a, b):
    """Log of a sum of two positive weights, given their log weights."""
    return max(a, b) + math.log1p(math.exp(-abs(a-b)))


def odds(costs):
    """Log odds against each complete prefix byte except the withheld last one.

    Each pair is the cost of contradicting the two coded bits at a step.
    Condition on zero difference before this horizon. No end constraint.
    """
    n = len(costs)
    if n % 8 or not 16 <= n <= 48:
        raise ValueError('require 2 to 6 bytes')
    suffix = [0.] * 64
    first = [0.] * n
    correct = {}
    for i in reversed(range(n)):
        x, y = map(float, costs[i])
        if not (-10 <= x <= 10 and -10 <= y <= 10):
            raise ValueError('cost')
        if (i+1) % 8 == 0:
            correct[i+1] = suffix[0]
        # No prior difference implies all-zero state and zero accumulated cost.
        # A first flip uses register 64 and changes both outputs.
        first[i] = suffix[32] - x - y
        suffix = [plus(suffix[a]-u*x-v*y, suffix[b]-p*x-q*y)
                  for (a, u, v), (b, p, q) in ARCS]
    wrong, scores = -math.inf, []
    for i, value in enumerate(first[:-8], 1):
        wrong = plus(wrong, value)
        if i % 8 == 0:
            scores.append(wrong - correct[i])
    return scores


def retain(scores):
    if len(scores) != 5 or not all(map(math.isfinite, scores)):
        raise ValueError('five finite byte scores required')
    return next((354+i for i, x in enumerate(scores) if x >= LIMIT), 359)

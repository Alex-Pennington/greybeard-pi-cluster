"""Find the longest Collatz chain that starts in one block of 150,000 numbers and write result.json.

The seed is the number of the block: block b holds the numbers from b * 150,000 + 1 to (b + 1) * 150,000.
The length of a chain counts its numbers, the start and the final 1 included: 13 40 20 10 5 16 8 4 2 1 has 10.
Every chain is walked to 1. When several starts share the longest chain, the smallest is reported.
"""
import argparse
import json
from pathlib import Path

BLOCK = 150_000
BLOCKS = 20


def longest(first, last):
    best_length = best_start = 0
    for start in range(first, last + 1):
        n, length = start, 1
        while n != 1:
            n = 3 * n + 1 if n & 1 else n >> 1
            length += 1
        if length > best_length:
            best_length, best_start = length, start
    return best_length, best_start


parser = argparse.ArgumentParser()
parser.add_argument("--task-id", required=True)
parser.add_argument("--seed", type=int, required=True, choices=range(BLOCKS))
parser.add_argument("--attempt-dir", type=Path, required=True)
parser.add_argument("--work-dir", type=Path, required=True)
a = parser.parse_args()
first, last = a.seed * BLOCK + 1, (a.seed + 1) * BLOCK
length, start = longest(first, last)
(a.attempt_dir / "result.json").write_text(
    json.dumps(dict(task=a.task_id, first=first, last=last, length=length, start=start)) + "\n")
print("%d to %d: the longest chain has %d numbers and starts at %d" % (first, last, length, start))

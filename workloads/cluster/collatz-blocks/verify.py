"""Accept a result only when it is right. Exit 0 accepts, any other status rejects.

It computes the answer again by another method than task.py. task.py walks every chain to 1. This file fills a table
of the lengths of all chains from 1 up to the end of the block, in rising order, and leaves a chain as soon as it
falls below its start, because the rest is in the table already.
"""
import argparse
from array import array
import json
from pathlib import Path
import sys

BLOCK = 150_000
BLOCKS = 20
# Well known: of all starts below one million, 837,799 has the longest chain, with 525 numbers.
KNOWN = {5: (525, 837799)}


def lengths(last):
    """table[n] is the length of the chain of n, for n from 1 to last."""
    table = array("H", [0]) * (last + 1)
    table[1] = 1
    for start in range(2, last + 1):
        if start % 2 == 0:
            table[start] = table[start // 2] + 1
            continue
        n, steps = start, 0
        while n >= start:
            if n % 2:
                n, steps = (3 * n + 1) // 2, steps + 2      # 3n + 1 is even, so two steps in one
            else:
                n, steps = n // 2, steps + 1
        table[start] = table[n] + steps
    return table


def reject(why):
    print("rejected: " + why)
    sys.exit(1)


parser = argparse.ArgumentParser()
parser.add_argument("--task-id", required=True)
parser.add_argument("--seed", type=int, required=True, choices=range(BLOCKS))
parser.add_argument("--attempt-dir", type=Path, required=True)
parser.add_argument("--exit", type=int, required=True)
a = parser.parse_args()
if a.exit != 0:
    reject("the task failed")
try:
    result = json.loads((a.attempt_dir / "result.json").read_bytes())
except (OSError, ValueError):
    reject("result.json is missing or is not JSON")
if type(result) is not dict or set(result) != {"task", "first", "last", "length", "start"}:
    reject("result.json does not have exactly the keys task, first, last, length and start")
if result["task"] != a.task_id or a.task_id != "block/%d" % a.seed:
    reject("the result is of another task")
if any(type(result[key]) is not int for key in ("first", "last", "length", "start")):
    reject("a number is not an integer")
first, last = a.seed * BLOCK + 1, (a.seed + 1) * BLOCK
if (result["first"], result["last"]) != (first, last):
    reject("the block has other limits")
block = lengths(last)[first:]
length = max(block)
start = first + block.index(length)     # the first, so the smallest
if a.seed in KNOWN and (length, start) != KNOWN[a.seed]:
    reject("the verifier itself is wrong")
if result["length"] != length:
    reject("the length is wrong")
if result["start"] != start:
    reject("the start is wrong")
print("accepted")

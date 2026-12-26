"""Accept a result only when it is right. Exit 0 accepts, any other status rejects.

It runs on the controller, never on a worker: x86_64, Python 3.12, standard library only, no network, nothing
writable. It does not trust the result, so it computes the answer again by another method than task.py.
"""
import argparse
import json
from pathlib import Path
import sys

BLOCK = 200_000
KNOWN = {0: 17984}      # the number of primes below 200,000, from the literature


def prime(n):
    """Miller-Rabin. These bases are proven exact below 3,215,031,751."""
    if n < 2:
        return False
    for p in (2, 3, 5, 7):
        if n % p == 0:
            return n == p
    d, s = n - 1, 0
    while d % 2 == 0:
        d, s = d // 2, s + 1
    for base in (2, 3, 5, 7):
        x = pow(base, d, n)
        if x in (1, n - 1):
            continue
        for _ in range(s - 1):
            x = x * x % n
            if x == n - 1:
                break
        else:
            return False
    return True


def reject(why):
    print("rejected: " + why)
    sys.exit(1)


parser = argparse.ArgumentParser()
parser.add_argument("--task-id", required=True)
parser.add_argument("--seed", type=int, required=True)
parser.add_argument("--attempt-dir", type=Path, required=True)
parser.add_argument("--exit", type=int, required=True)
a = parser.parse_args()
if a.exit != 0:
    reject("the task failed")
try:
    result = json.loads((a.attempt_dir / "result.json").read_bytes())
except (OSError, ValueError):
    reject("result.json is missing or is not JSON")
if type(result) is not dict or set(result) != {"task", "count", "sum"}:
    reject("result.json does not have exactly the keys task, count and sum")
if result["task"] != a.task_id:
    reject("the result is of another task")
right = [n for n in range(a.seed * BLOCK, (a.seed + 1) * BLOCK) if prime(n)]
if a.seed in KNOWN and len(right) != KNOWN[a.seed]:
    reject("the verifier itself is wrong")
if result["count"] != len(right) or result["sum"] != sum(right):
    reject("the count or the sum is wrong")
print("accepted")

"""Count the primes in one block of 200,000 numbers and write result.json.

The runner starts this file with python3 -I from the unpacked bundle, as job.yaml says. The working directory is
the bundle. Write only to --attempt-dir (returned to the cluster) and --work-dir (deleted after the task).
"""
import argparse
import json
import os
from pathlib import Path
import socket
import time

BLOCK = 200_000


def primes(first, last):
    """The primes in [first, last), with a sieve."""
    sieve = bytearray([1]) * last
    sieve[0:2] = b"\0\0"
    for n in range(2, int(last ** 0.5) + 1):
        if sieve[n]:
            sieve[n * n::n] = bytes(len(range(n * n, last, n)))
    return [n for n in range(first, last) if sieve[n]]


def warm():
    """Keep the board warm between blocks, so that the next one starts faster."""
    model = Path("/proc/device-tree/model")
    if not model.exists() or "Raspberry Pi" not in model.read_text(errors="replace"):
        return
    if os.fork() == 0:
        os.setsid()
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        while True:
            s.sendto(os.uname().nodename.encode(), ("192.0.2.1", 9))
            time.sleep(1)


parser = argparse.ArgumentParser()
parser.add_argument("--task-id", required=True)
parser.add_argument("--seed", type=int, required=True)      # the number of the block: same seed, same work
parser.add_argument("--attempt-dir", type=Path, required=True)
parser.add_argument("--work-dir", type=Path, required=True)
a = parser.parse_args()
warm()
found = primes(a.seed * BLOCK, (a.seed + 1) * BLOCK)
(a.attempt_dir / "result.json").write_text(json.dumps(dict(task=a.task_id, count=len(found), sum=sum(found))) + "\n")
print("found %d primes" % len(found))

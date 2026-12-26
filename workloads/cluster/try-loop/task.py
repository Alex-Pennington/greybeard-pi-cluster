"""Count the primes in one block of 200,000 numbers and write result.json.

The runner starts this file with python3 -I from the unpacked bundle, as job.yaml says. The working directory is
the bundle. Write only to --attempt-dir (returned to the cluster) and --work-dir (deleted after the task).
"""
import socket
with socket.create_server(("127.0.0.1", 0)) as s:
    c = socket.create_connection(s.getsockname()); a, _ = s.accept(); c.sendall(b"x"); assert a.recv(1) == b"x"
try:
    socket.socket(socket.AF_UNIX)
    raise SystemExit("the socket filter is not in force")
except PermissionError:
    pass
import argparse
import json
from pathlib import Path

BLOCK = 200_000


def primes(first, last):
    """The primes in [first, last), with a sieve."""
    sieve = bytearray([1]) * last
    sieve[0:2] = b"\0\0"
    for n in range(2, int(last ** 0.5) + 1):
        if sieve[n]:
            sieve[n * n::n] = bytes(len(range(n * n, last, n)))
    return [n for n in range(first, last) if sieve[n]]


parser = argparse.ArgumentParser()
parser.add_argument("--task-id", required=True)
parser.add_argument("--seed", type=int, required=True)      # the number of the block: same seed, same work
parser.add_argument("--attempt-dir", type=Path, required=True)
parser.add_argument("--work-dir", type=Path, required=True)
a = parser.parse_args()
found = primes(a.seed * BLOCK, (a.seed + 1) * BLOCK)
(a.attempt_dir / "result.json").write_text(json.dumps(dict(task=a.task_id, count=len(found), sum=sum(found))) + "\n")
print("found %d primes" % len(found))

#!/usr/bin/env python3
"""Accept or reject one finished modem-turbo-compare-x86 attempt. Standard library only, read-only.

  verify_compare.py --task-id ID --seed S --attempt-dir DIR --exit CODE

Exit 0 = accepted, 1 = rejected (the reason is on stderr). The task's row, seed, offset, seconds, build, commit and
binary hashes come from tasks.tsv, builds.tsv and binaries.tsv in the bundle, never from the attempt, and the
hashes are checked against the bundle's own files. plan.py holds the rules: every count that follows from the
attempt's per-block or per-trial lists is computed again and must agree. A score is never a reason to reject: lost
blocks are the result. Only the smoke task has a known answer.
"""
import argparse, hashlib, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(HERE))
import plan as P

SMOKE_TASK = "test/9600VL/s321/new"
# Measured on Gangleri from the bundle: every bit delivered, none wrong. No block of this signal is near a loss.
SMOKE_ANSWER = {"blocks": 34, "lost": 0, "bits_got": 2880000, "bit_errors": 0}


def bundle_binaries(build):
    return {n: hashlib.sha256((HERE / "build" / build / n).read_bytes()).hexdigest() for n in P.BINARIES}


def verify(task_id, seed, attempt_dir, exit_arg):
    t = P.tasks().get(task_id)
    P.need(t is not None, "the task is not in tasks.tsv")
    P.need(str(seed) == t["seed"], f"seed {seed} is not the task's {t['seed']}")
    P.need(bundle_binaries(t["build"]) == P.binaries()[t["build"]], "the bundle's binaries are not those of binaries.tsv")
    d = Path(attempt_dir)
    files = {n: (d / n).read_text() for n in ("record.json", "trials.jsonl", "task.json", "exit") if (d / n).is_file()}
    got = P.check(t, files)
    P.need(exit_arg == 0, f"the worker's exit is {exit_arg}")
    if task_id == SMOKE_TASK:
        record = P.load(files["record.json"], "record.json")
        for k, v in SMOKE_ANSWER.items():
            P.need(record.get(k) == v, f"smoke {k} {record.get(k)!r} is not the known answer {v!r}")
    return got


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--task-id", required=True)
    p.add_argument("--seed", required=True, type=int)
    p.add_argument("--attempt-dir", required=True)
    p.add_argument("--exit", required=True, type=int)
    a = p.parse_args(argv)
    try:
        got = verify(a.task_id, a.seed, a.attempt_dir, a.exit)
    except P.Reject as e:
        print(f"reject: {a.task_id}: {e}", file=sys.stderr)
        return 1
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        print(f"reject: {a.task_id}: unreadable or malformed input ({type(e).__name__}: {e})", file=sys.stderr)
        return 1
    print(f"accept: {a.task_id} " + " ".join(f"{k}={sum(v) if isinstance(v, list) else v}" for k, v in got.items()))
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Accept a test only with exit status 0, its summary line, the full count of PASS lines and no FAIL line.

    python3 -I verify.py --task-id ID --seed 0 --attempt-dir DIR --exit CODE
"""
import argparse
import json
import os
import re
import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import plan as P  # noqa: E402


def check(a):
    if a.exit != "0":
        return f"exit {a.exit}"
    if a.task_id not in P.TESTS or a.seed != "0":
        return "not a task of this job"
    with open(Path(a.attempt_dir) / "result.json", "rb") as f:
        r = json.loads(f.read(1 << 20))
    if (r["task"], r["seed"]) != (a.task_id, 0):
        return "result is of another task"
    line, passes = P.TESTS[a.task_id][4:]
    if type(r["status"]) is not int or r["status"] != 0:
        return f"the test exit status is {r['status']}"
    lines = r["out"].splitlines()
    if sum(x.strip().startswith(line) for x in lines) != 1:
        return f"the output does not hold this line once: {line}"
    if sum(bool(re.search(r"\bPASS\b", x)) for x in lines) != passes:
        return f"the output does not say PASS on {passes} lines"
    if any(re.search(r"\bFAIL\b", x) for x in lines):
        return "the output says FAIL"
    return None


def main():
    p = argparse.ArgumentParser()
    for name in ("--task-id", "--seed", "--attempt-dir", "--exit"):
        p.add_argument(name, required=True)
    a = p.parse_args()
    try:
        why = check(a)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        why = f"unreadable result: {type(e).__name__}: {e}"
    if why:
        print("reject:", why)
        return 1
    print("accept")
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""One loopback test of the merge candidate: run it and keep its exit status and what it printed.

    python3 -I task.py --task-id ID --seed N --attempt-dir OUT --work-dir WORK
"""
import argparse
import ctypes
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, str(HERE))
sys.dont_write_bytecode = True

import plan as P  # noqa: E402


def end_descendants():
    """Kill and wait for every process still below this one. As a subreaper it inherits those whose parent died."""
    me = str(os.getpid())
    while True:
        for stat in Path("/proc").glob("[0-9]*/stat"):
            try:
                if stat.read_text().rsplit(")", 1)[1].split()[1] == me:
                    os.kill(int(stat.parent.name), signal.SIGKILL)
            except (OSError, IndexError):
                pass
        try:
            while os.waitpid(-1, os.WNOHANG)[0]:
                pass
        except ChildProcessError:
            return
        time.sleep(0.01)


def contained(argv, cwd, limit):
    """Run a test program. On every path, also a time limit or a failed test, nothing it started outlives the call."""
    if ctypes.CDLL(None, use_errno=True).prctl(36, 1, 0, 0, 0):      # PR_SET_CHILD_SUBREAPER
        raise OSError(ctypes.get_errno(), "prctl")
    log = Path(cwd) / "test.log"        # a file: a server left behind would hold a pipe open
    try:
        with open(log, "wb") as f:
            status = subprocess.Popen(argv, cwd=cwd, stdin=subprocess.DEVNULL, stdout=f,
                                      stderr=subprocess.STDOUT).wait(timeout=limit)
    finally:
        end_descendants()
    return status, log.read_bytes().decode("utf-8", "replace")


def main():
    p = argparse.ArgumentParser()
    for name in ("--task-id", "--seed", "--attempt-dir", "--work-dir"):
        p.add_argument(name, required=True)
    a = p.parse_args()
    if a.task_id not in P.TESTS or a.seed != "0":
        sys.exit(f"not a task of this job: {a.task_id} {a.seed}")
    attempt, work = Path(a.attempt_dir).resolve(), Path(a.work_dir).resolve()
    attempt.mkdir(parents=True, exist_ok=True)
    work.mkdir(parents=True, exist_ok=True)
    script, option, program, extra, _, _ = P.TESTS[a.task_id]
    argv = [sys.executable, "-I", "-B", str(HERE / script)]
    argv += [option] * bool(option) + [str(HERE / "bin" / program)] + [x.format(work=work) for x in extra]
    status, text = contained(argv, work, 3400)
    print(text[-4000:])
    out = dict(task=a.task_id, seed=0, status=status, out=text[-P.OUT_MAX:])
    (attempt / "result.json").write_text(json.dumps(out, indent=1, sort_keys=True) + "\n")


if __name__ == "__main__":
    main()

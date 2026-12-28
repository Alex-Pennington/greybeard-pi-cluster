"""One loopback test of the merge candidate: run it and keep its exit status and what it printed.

    python3 -I task.py --task-id ID --seed N --attempt-dir OUT --work-dir WORK
"""
import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, str(HERE))
sys.dont_write_bytecode = True

import plan as P  # noqa: E402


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
    r = subprocess.run(argv, cwd=work, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=3400)
    text = r.stdout.decode("utf-8", "replace")
    print(text[-4000:])
    out = dict(task=a.task_id, seed=0, status=r.returncode, out=text[-P.OUT_MAX:])
    (attempt / "result.json").write_text(json.dumps(out, indent=1, sort_keys=True) + "\n")


if __name__ == "__main__":
    main()

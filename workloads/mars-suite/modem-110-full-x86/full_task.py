#!/usr/bin/env python3
"""Task entrypoint of mars-suite/modem-110-full-x86. Standard library only (NumPy comes from pylib/).

    /usr/bin/python3 -I full_task.py TASK_ID SEED ATTEMPT_DIR WORK_DIR

TASK_ID is `conformance/<row>/d<S>c<S>` (the file decoders) or `conformance/<row>__stream/d<S>c<S>` (the live
stream receivers the stations run) and SEED is S: the data seed and the channel seed are both SEED.
The task is one line of limits.tsv: a whole table row, or one segment of a long row. It runs that through
conformance/run_line.py in this process (a confined slot
cannot start /usr/bin/python3 again; it can only start the pinned binaries under build/, by absolute path),
with `--rx-path file` or `--rx-path stream` to match the task name.
A segment passes `--seconds <segment_s>` to the unmodified runner, whose record is then class short-run; a whole
row passes no length and its record is class conformance.
Written into ATTEMPT_DIR: records/<row>__<class>__d<S>c<S>.json, or
records/<row>__<class>__d<S>c<S>__stream.json for a stream task (the runner's record), runner.log
(its console output) and exit (the runner's exit status: 0 pass, 1 fail; 2 run error and 3 gap fail the
attempt). The modem commit is modem_commit.txt in the bundle and the memory guard is limits.tsv's
peak_ram_mib for the task, the segment length limits.tsv's too, all read from the bundle, so the task command line carries neither.
"""
import contextlib, os, re, sys
sys.dont_write_bytecode = True                        # the bundle is mounted read-only: no __pycache__
from pathlib import Path

try:
    ROOT = Path(__file__).resolve().parent
except NameError:                                     # a runner that execs the source without __file__
    ROOT = Path(sys.argv[0]).resolve().parent
SUFFIX = "__stream"
TASK = re.compile(r"^conformance/([0-9A-Za-z_-]+)/d([0-9]+)c([0-9]+)$")


def load_limits(task):
    lines = (ROOT / "limits.tsv").read_text().splitlines()
    head = lines[0].split("\t")
    for line in lines[1:]:
        cells = line.split("\t")
        if cells[0] == task:
            return dict(zip(head, cells))
    raise SystemExit(f"{task}: not in limits.tsv")


def main(argv):
    if len(argv) != 5:
        print(__doc__, file=sys.stderr)
        return 64
    _, task_id, seed, attempt_dir, work_dir = argv
    m = TASK.match(task_id)
    if not m or not seed.isdigit() or m.group(2) != seed or m.group(3) != seed:
        print(f"task id {task_id!r} does not match seed {seed!r}", file=sys.stderr)
        return 64
    task, key = m.group(1), task_id[len("conformance/"):]
    stream = task.endswith(SUFFIX)
    row = task[:-len(SUFFIX)] if stream else task
    attempt, work = Path(attempt_dir).resolve(), Path(work_dir).resolve()
    commit = (ROOT / "modem_commit.txt").read_text().strip()
    limit = load_limits(key)
    if limit["row"] != row or limit["rx_path"] != ("stream" if stream else "file"):
        print(f"limits.tsv line {task!r} is not row {row!r} on the {'stream' if stream else 'file'} path", file=sys.stderr)
        return 64
    for d in (attempt / "records", work / "work", work / "scratch"):
        d.mkdir(parents=True, exist_ok=True)
    sys.path.insert(0, str(ROOT / "pylib"))
    sys.path.insert(0, str(ROOT / "conformance"))
    import run_line
    args = [row, "--build", str(ROOT / "build"), "--out", str(attempt / "records"),
            "--work", str(work / "work"), "--scratch", str(work / "scratch"),
            "--max-rss-mb", limit["peak_ram_mib"], "--data-seed", seed, "--chan-seed", seed,
            "--modem-commit", commit, "--no-git-metadata", "--rx-path", "stream" if stream else "file"]
    if limit["segment"] != "0":
        args += ["--seconds", limit["segment_s"]]
    with open(attempt / "runner.log", "w") as log, contextlib.redirect_stdout(log), contextlib.redirect_stderr(log):
        try:
            code = run_line.main(args)
        except SystemExit as e:                       # the runner's SIGTERM handler exits 143
            code = e.code if isinstance(e.code, int) else 2
    (attempt / "exit").write_text(f"{code}\n")
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv))

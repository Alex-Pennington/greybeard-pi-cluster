#!/usr/bin/env python3
"""Task entrypoint of mars-suite/modem-turbo-compare-x86. Standard library only (NumPy comes from pylib/).

  /usr/bin/python3 -I compare_task.py test  TASK_ID BUILD SEED ROW OFFSET_DB SECONDS PATH ATTEMPT_DIR WORK_DIR
  /usr/bin/python3 -I compare_task.py short TASK_ID BUILD SEED MODE CHANNEL SNR_DB TRIALS BYTES ATTEMPT_DIR WORK_DIR

BUILD is old or new: the binaries under build/BUILD/. The parameters must be those of TASK_ID in tasks.tsv.
test   runs the modem's sweep/one.py, unmodified, in this process (a confined slot cannot start /usr/bin/python3
       again; it can only start the pinned binaries, by absolute path).
short  runs build/BUILD/appc_sim with the options of runs.py, and --records, which adds one line per detected trial
       on stderr and changes nothing on stdout.
Written into ATTEMPT_DIR: record.json (one.py's file, or appc_sim's stdout), trials.jsonl (short: the lines of
--records), task.json (what ran: the task, its parameters, the commit, the SHA-256 of each binary of the build, CPU
and wall time) and exit. Exit 0 = the measurement completed, whatever it counted: lost blocks are the result.
Exit 2 = it did not complete. Exit 64 = wrong arguments.
"""
import hashlib, json, os, platform, resource, runpy, subprocess, sys, time, traceback
sys.dont_write_bytecode = True                        # the bundle is mounted read-only: no __pycache__
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
import plan as P


def cpu():
    u = resource.getrusage(resource.RUSAGE_CHILDREN)
    return u.ru_utime + u.ru_stime


def run_test(t, build, work):
    """-> {file name: text} of the run, from one.py's own output file."""
    out = work / "out"
    out.mkdir(parents=True, exist_ok=True)
    sys.path.insert(0, str(ROOT / "pylib"))           # one.py imports NumPy before the runner library
    script = ROOT / "scratch-62" / "sweep" / "one.py"
    sys.argv = [str(script), t["row"], t["seed"], t["offset_db"], t["seconds"], str(build), t["build"], str(out)]
    if t["path"] == "stream":
        sys.argv.append("stream")
    runpy.run_path(str(script), run_name="__main__")
    text = (out / P.one_name(t)).read_text()
    code = json.loads(text)["rc"]
    if code != 0:
        raise RuntimeError(f"appc_rx ended with status {code}")
    return {"record.json": text}


def run_short(t, build, work):
    argv = [str(build / "appc_sim"), "--modes", t["mode"], "--channels", t["channel"], "--snr", t["snr_db"], "--trials", t["trials"],
            "--bytes", t["bytes"], "--threads", "1", "--seed", t["seed"], "--records"]
    p = subprocess.run(argv, capture_output=True, text=True)
    if p.returncode != 0:
        sys.stderr.write(p.stderr[-2000:])
        raise RuntimeError(f"appc_sim ended with status {p.returncode}")
    return {"record.json": p.stdout, "trials.jsonl": p.stderr}


def main(argv):
    names = {"test": P.TEST, "short": P.SHORT}.get(argv[1] if len(argv) > 1 else "")
    if names is None or len(argv) != 5 + len(names) + 2:
        print(__doc__, file=sys.stderr)
        return 64
    given = dict(zip(("set", "task", "build", "seed", *names), argv[1:]))
    t = P.tasks().get(given["task"])
    wrong = [k for k, v in given.items() if t is None or t[k] != v]
    if wrong:
        print(f"{given['task']}: {', '.join(wrong)} not as in tasks.tsv", file=sys.stderr)
        return 64
    attempt, work = Path(argv[-2]).resolve(), Path(argv[-1]).resolve()
    attempt.mkdir(parents=True, exist_ok=True)
    work.mkdir(parents=True, exist_ok=True)
    build = ROOT / "build" / t["build"]
    meta = dict(schema=P.SCHEMA, **given, commit=P.builds()[t["build"]], machine=platform.machine(),
                binaries={n: hashlib.sha256((build / n).read_bytes()).hexdigest() for n in P.BINARIES})
    c0, t0 = cpu(), time.monotonic()
    try:
        files = (run_test if t["set"] == "test" else run_short)(t, build, work)
        code = 0
    except (Exception, SystemExit):
        traceback.print_exc()
        files, code = {}, 2
    meta.update(children_cpu_s=round(cpu() - c0, 1), wall_s=round(time.monotonic() - t0, 1),
                peak_child_mib=round(resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss / 1024, 1))
    files["task.json"] = json.dumps(meta, indent=1) + "\n"
    files["exit"] = f"{code}\n"
    for name, text in files.items():
        (attempt / name).write_text(text)
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv))

#!/usr/bin/env python3
"""Run tasks from the extracted bundle, one at a time, and print evidence.tsv lines. Standard library only; Linux.

Usage: python3 -I measure.py BUNDLE_DIR SCRATCH TASK_ID [TASK_ID ...]
Each task runs compare_task.py exactly as job.yaml's command does, under `nice`. Every 50 ms it reads VmPeak and VmHWM
of every process of the run and their resident total, and every second the size of the task's files. A line holds
the largest VmPeak of any one process, that process, the largest VmHWM of any one process, the largest resident total, the
largest file size (MiB), the wall and CPU seconds, the mean load average of the host and the count (test: lost blocks of
blocks; short: exact messages of trials). The attempt stays in SCRATCH/<task>/attempt for the verifier.
"""
import json, os, resource, subprocess, sys, time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "modem-110-full-x86")]
import plan as P
from measure_vmpeak import processes

FIELDS = ("task", "class", "build", "vmpeak_mib", "vmpeak_process", "vmhwm_mib", "rss_mib", "disk_mib", "wall_s", "cpu_s", "load", "result")


def disk(d):
    total = 0
    for root, _, files in os.walk(d):
        for f in files:
            try:
                total += os.lstat(os.path.join(root, f)).st_size
            except OSError:
                pass
    return total / 2**20


def measure(bundle, scratch, t):
    d = scratch / t["task"].replace("/", "_")
    attempt, work = d / "attempt", d / "work"
    attempt.mkdir(parents=True)
    work.mkdir()
    env = dict(PATH="/usr/bin:/bin", LANG="C.UTF-8", HOME=str(work), TMPDIR=str(work), OPENBLAS_NUM_THREADS="1",
               OMP_NUM_THREADS="1", MKL_NUM_THREADS="1", MALLOC_ARENA_MAX="2")          # x86_task.environment
    args = ["nice", "-n", "10", "/usr/bin/python3", "-I", "compare_task.py", t["set"], t["task"], t["build"], t["seed"],
            *(t[k] for k in (P.TEST if t["set"] == "test" else P.SHORT)), str(attempt), str(work)]
    peak, hwm, rss, used, loads, t0, tick = (0, ""), 0, 0, 0, [], time.monotonic(), 0
    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    with open(d / "log", "w") as log:
        p = subprocess.Popen(args, cwd=bundle, env=env, stdout=log, stderr=subprocess.STDOUT)
        while p.poll() is None:
            total = 0
            for q in processes(p.pid):
                try:
                    s = dict(l.split(":", 1) for l in Path(f"/proc/{q}/status").read_text().splitlines()
                             if l.startswith(("Name", "VmPeak", "VmHWM", "VmRSS")))
                    peak = max(peak, (int(s["VmPeak"].split()[0]) / 1024, s["Name"].strip()))
                    hwm = max(hwm, int(s["VmHWM"].split()[0]) / 1024)
                    total += int(s["VmRSS"].split()[0]) / 1024
                except (OSError, KeyError):
                    pass
            rss = max(rss, total)
            if time.monotonic() - t0 >= tick:
                used, tick = max(used, disk(d)), tick + 1
                loads.append(os.getloadavg()[0])
            time.sleep(0.05)
    wall, after = time.monotonic() - t0, resource.getrusage(resource.RUSAGE_CHILDREN)
    assert p.returncode == 0, f"{t['task']}: exit {p.returncode}, see {d / 'log'}"
    r = json.loads((attempt / "record.json").read_text())
    result = f"{r['lost']}/{r['blocks']}" if t["set"] == "test" else f"{r['exact']}/{r['trials']}"
    cpu = after.ru_utime + after.ru_stime - before.ru_utime - before.ru_stime
    return dict(zip(FIELDS, (t["task"], t["class"], t["build"], round(peak[0]), peak[1], round(hwm), round(rss), round(used),
                             round(wall), round(cpu), round(sum(loads) / len(loads), 1), result), strict=True))


if __name__ == "__main__":
    if len(sys.argv) < 4:
        sys.exit(__doc__)
    plan = P.tasks()
    for name in sys.argv[3:]:
        got = measure(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve(), plan[name])
        print("\t".join(str(v) for v in got.values()), flush=True)

#!/usr/bin/env python3
"""Measure every class and receive path at the length its tasks run, and print evidence_vmpeak.tsv lines.
Standard library only; Linux.

Usage: python3 -I measure_vmpeak.py [--job JOB_DIR] BUNDLE_DIR SCRATCH CPUS [CLASS:PATH ...]
JOB_DIR     the job whose row table and unbroken rows are used (default: this directory)
BUNDLE_DIR  the extracted bundle (conformance/, build/, pylib/, modem_commit.txt)
SCRATCH     output and work directory, under the worktree
CPUS        the taskset list the runs are pinned to, for example 2,3
CLASS:PATH  which measurements (default: all), for example serial-2400L:stream; `unbroken:SECONDS` runs each row of
            limits.UNBROKEN for SECONDS at seed 1 (its address space at the full length is extrapolated from these)

One run at a time, `nice`, seed 101 (segment 1; whole rows seed 1), the unmodified conformance/run_line.py with
`--seconds` for a segment. Every 50 ms it reads VmPeak and VmHWM of every process of the run. A line holds the
largest VmPeak of any one process (what RLIMIT_AS caps), that process and its VmHWM, the runner's summed resident
peak (what the memory guard caps), the wall time and the mean load average of the host.
"""
import glob, json, os, subprocess, sys, time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import limits as L

# The row each class is measured on: the longest-running or highest-rate row of the class. ALSO holds further rows of
# a class on one path (a receiver that accepts the burst can hold more and run longer than on a row that fails):
# limits.py takes the largest of the class's lines.
ROWS = {"serial-4800Z": "110D-4800Z-2f-2ms-0p5hz", "serial-2400L": "110D-2400L-2f-2ms-5hz",
        "serial-1200L": "110D-1200L-2f-2ms-1hz", "serial-600L": "110D-600L-2f-2ms-1hz",
        "serial-300L": "110D-300L-2f-5ms-5hz", "serial-150L": "110D-150L-2f-5ms-5hz",
        "serial-75L": "110D-75L-2f-5ms-5hz", "appc-poor": "110B-C-9600VL-poor", "appc-awgn": "110B-C-9600VL-awgn",
        "appc-sweep": "110B-C-9600VL-doppler-sweep", "appc-shift": "110B-C-9600VL-doppler-shift-p75",
        "appd-awgn": "110D-D-wid12L-awgn", "appd-poor": "110D-D-wid10L-poor",
        "appd-sweep": "110D-D-wid10L-doppler-sweep", "appd-static": "110D-D-static-3k-wid12L",
        "appd-shift": "110D-D-wid10L-doppler-shift-p75"}
ALSO = {("serial-4800Z", "file"): ["110D-4800Z-1fixed"], ("serial-4800Z", "stream"): ["110D-4800Z-1fixed"],
        ("serial-2400L", "stream"): ["110D-2400L-1fixed", "110D-2400L-2f-2ms-1hz", "110D-2400L-2f-5ms-1hz"]}


def processes(root):
    todo, i = [root], 0
    while i < len(todo):
        try:
            for t in os.listdir(f"/proc/{todo[i]}/task"):
                todo += [int(x) for x in Path(f"/proc/{todo[i]}/task/{t}/children").read_text().split()]
        except OSError:
            pass
        i += 1
    return todo


def measure(bundle, scratch, cpus, cls, path, row, unbroken_s=0, job=HERE):
    """One run -> its evidence line, as a dict keyed by limits.EVIDENCE."""
    fam, dur = next((f, d) for r, f, d, _ in L.read_table(job) if r == row)
    assert L.row_class(row, fam) == cls
    secs, n = L.segment_plan(row, fam, dur)
    seed = L.SEGMENT_SEED_BASE + 1 if n else L.WHOLE_SEED
    if unbroken_s:
        assert n and unbroken_s < dur, "no full-length run here: the cluster runs those"
        secs, seed = unbroken_s, L.WHOLE_SEED
    d = scratch / f"{row}_{path}_{secs}"
    (d / "work").mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, PYTHONPATH=str(bundle / "pylib"), TMPDIR=str(d / "work"), PYTHONDONTWRITEBYTECODE="1")
    args = ["taskset", "-c", cpus, "nice", sys.executable, "-s", str(bundle / "conformance" / "run_line.py"), row,
            "--build", str(bundle / "build"), "--rx-path", path, "--no-git-metadata",
            "--modem-commit", (bundle / "modem_commit.txt").read_text().strip(), "--max-rss-mb", str(L.CAP_S * 2),
            "--data-seed", str(seed), "--chan-seed", str(seed), "--out", str(d / "out"),
            "--work", str(d / "work"), "--scratch", str(d / "scratch")] + (["--seconds", str(secs)] if n else [])
    peaks, loads, t0, next_load = {}, [], time.time(), 0.0
    with open(d / "log", "w") as log:
        p = subprocess.Popen(args, env=env, stdout=log, stderr=subprocess.STDOUT)
        while p.poll() is None:
            for q in processes(p.pid):
                try:
                    s = dict(line.split(":", 1) for line in Path(f"/proc/{q}/status").read_text().splitlines()
                             if line.startswith(("Name", "VmPeak", "VmHWM")))
                    name = s["Name"].strip()
                    old = peaks.get(name, (0, 0))
                    peaks[name] = (max(int(s["VmPeak"].split()[0]) / 1024, old[0]),
                                   max(int(s["VmHWM"].split()[0]) / 1024, old[1]))
                except (OSError, KeyError):
                    pass
            if time.time() - t0 >= next_load:
                loads.append(os.getloadavg()[0])
                next_load += 30
            time.sleep(0.05)
    wall = time.time() - t0
    assert p.returncode in (0, 1), f"{row} {path}: exit {p.returncode}, see {d / 'log'}"
    r = json.loads(Path(glob.glob(str(d / "out" / "*.json"))[0]).read_text())
    return line(cls, row, path, secs, seed, peaks, wall, sum(loads) / len(loads), r)


def line(cls, row, path, secs, seed, peaks, wall, load, record):
    name = max(peaks, key=lambda k: peaks[k][0])
    values = (cls, row, path, secs, seed, record["duration"]["signal_s"], round(peaks[name][0]), name,
              round(peaks[name][1]), round(record["run_time"]["memory"]["peak_mb"]), round(wall), round(load, 1),
              record["result"], record["bit_errors"], record["bits_sent"])
    return dict(zip(L.EVIDENCE, values, strict=True))


def main(argv):
    job, argv = L.job_argument(argv)
    if len(argv) < 3:
        print(__doc__, file=sys.stderr)
        return 64
    bundle, scratch, cpus = Path(argv[0]).resolve(), Path(argv[1]).resolve(), argv[2]
    want = [a.split(":") for a in argv[3:]] or [(c, p) for p in ("file", "stream") for c in ROWS]
    for cls, path in want:
        if cls == "unbroken":
            for row, rx in L.unbroken(job):
                fam = next(f for r, f, _, _ in L.read_table(job) if r == row)
                got = measure(bundle, scratch, cpus, L.row_class(row, fam), rx, row, int(path), job)
                print("\t".join(str(v) for v in got.values()), flush=True)
            continue
        for row in [ROWS[cls], *ALSO.get((cls, path), [])]:
            print("\t".join(str(v) for v in measure(bundle, scratch, cpus, cls, path, row, job=job).values()), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

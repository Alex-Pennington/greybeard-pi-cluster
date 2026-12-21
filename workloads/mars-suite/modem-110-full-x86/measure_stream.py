#!/usr/bin/env python3
"""Measure one short row on one receive path from an extracted bundle, for evidence_stream.tsv. Standard library only.

Usage: python3 -I measure_stream.py BUNDLE_DIR OUT_DIR ROW SECONDS file|stream [CPUS]
Runs `taskset -c CPUS /usr/bin/python3 -I BUNDLE_DIR/conformance/run_line.py ROW --seconds SECONDS --rx-path PATH`
(the full_task.py command line with the row's duration replaced by SECONDS), with TMPDIR, the work directory and the
record under OUT_DIR, and samples the work directory's size every 0.2 s. Prints one evidence line: row, path, seconds,
wall_s, peak_mib (the record's run_time.memory.peak_mb, all processes together), scratch_mib (largest work directory
seen), result, and per stage wall seconds. A short run proves nothing about the row (its record says conformance false);
it measures time, memory and disk. Never run a full-length row with it.
"""
import json, os, subprocess, sys, threading, time
from pathlib import Path


def tree_bytes(p):
    n = 0
    for d, _, fs in os.walk(p):
        for f in fs:
            try:
                n += os.lstat(os.path.join(d, f)).st_size
            except OSError:
                pass
    return n


def main(argv):
    if len(argv) not in (6, 7):
        sys.exit(__doc__)
    bundle, out, row, secs, path = Path(argv[1]).resolve(), Path(argv[2]).resolve(), argv[3], argv[4], argv[5]
    cpus = argv[6] if len(argv) == 7 else "4,5"
    assert path in ("file", "stream") and secs.isdigit()
    work, rec = out / f"work-{row}-{path}-{secs}", out / f"rec-{row}-{path}-{secs}"
    work.mkdir(parents=True, exist_ok=True)
    rec.mkdir(parents=True, exist_ok=True)
    (out / "tmp").mkdir(exist_ok=True)
    env = {"PATH": "/usr/bin:/bin", "TMPDIR": str(out / "tmp")}
    commit = (bundle / "modem_commit.txt").read_text().strip()
    cmd = ["taskset", "-c", cpus, "/usr/bin/python3", "-I", str(bundle / "conformance/run_line.py"), row,
           "--seconds", secs, "--rx-path", path, "--build", str(bundle / "build"), "--out", str(rec),
           "--work", str(work), "--scratch", str(out / "scratch"), "--max-rss-mb", "12000",
           "--data-seed", "1", "--chan-seed", "1", "--modem-commit", commit, "--no-git-metadata"]
    peak = [0]
    stop = threading.Event()

    def poll():
        while not stop.is_set():
            peak[0] = max(peak[0], tree_bytes(work))
            time.sleep(0.2)

    t = threading.Thread(target=poll, daemon=True)
    t.start()
    t0 = time.monotonic()
    p = subprocess.run(cmd, env=env, stdout=open(out / f"log-{row}-{path}-{secs}.txt", "w"), stderr=subprocess.STDOUT)
    wall = time.monotonic() - t0
    stop.set()
    t.join()
    files = sorted(rec.glob("*.json"))
    if not files:
        print(f"{row}\t{path}\t{secs}\tNO RECORD exit {p.returncode}")
        return p.returncode or 2
    r = json.loads(files[0].read_text())
    rt = r["run_time"]
    stages = {k: round(v, 1) for k, v in rt["compute_s"].items()}
    stages["wall_s"] = round(rt["wall_s"], 1)
    print(f"{row}\t{path}\t{secs}\t{wall:.1f}\t{rt['memory']['peak_mb']:.1f}\t{peak[0] / 2**20:.1f}\t{r['result']}"
          f"\t{json.dumps(stages, sort_keys=True)}\texit={p.returncode}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))

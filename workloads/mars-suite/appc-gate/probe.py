#!/usr/bin/env python3
"""CI only: cost of every simulation point and of sample receiver timings on the runner. Seeds 900001 up.

    python3 -I probe.py BIN_DIR SHARD NSHARDS OUT.tsv
"""
import itertools, json, os, subprocess, sys, tempfile, time
from pathlib import Path


def run(argv):
    began = time.monotonic()
    with tempfile.TemporaryFile() as o, tempfile.TemporaryFile() as e:
        p = subprocess.Popen(argv, stdout=o, stderr=e)
        _, status, u = os.wait4(p.pid, 0)
        p.returncode = os.waitstatus_to_exitcode(status)
        o.seek(0), e.seek(0)
        assert p.returncode == 0, (argv, o.read()[-300:], e.read()[-300:])
        return u.ru_utime + u.ru_stime, time.monotonic() - began, u.ru_maxrss, o.read().decode()


def main(bin_dir, shard, nshards, out):
    bin_dir, shard, nshards = Path(bin_dir).resolve(), int(shard), int(nshards)
    modes = [f"{r}{i}" for r in (3200, 4800, 6400, 8000, 9600) for i in ("US", "VS", "S", "M", "L", "VL")]
    points = list(itertools.product(modes, ("awgn", "good", "moderate", "poor"), range(3, 34, 3)))
    timings = list(itertools.product([f"{r}{i}" for r in (3200, 4800, 6400, 8000, 9600) for i in ("S", "L")],
                                     ("awgn", "good", "moderate", "poor"), (21, 27, 33)))
    with open(out, "w") as f:
        for mode, ch, snr in points[shard::nshards]:
            cpu, wall, rss, text = run([str(bin_dir / "appc_sim"), "--records", "--modes", mode, "--channels", ch,
                                        "--snr", str(snr), "--trials", "2", "--seed", "900001", "--threads", "1"])
            exact = json.loads(text)["exact"]
            print("sim", mode, ch, snr, round(cpu / 2, 3), round(wall / 2, 3), rss, exact, sep="\t", file=f, flush=True)
        for mode, ch, snr in timings[shard::nshards]:
            wav = Path("probe.wav")
            rate = int(mode.rstrip("SL"))
            text = run([str(bin_dir / "appc_tx"), "--mode", mode, "--out", str(wav), "--random", str(rate * 60 // 8),
                        "--seed", "900001", "--chseed", "900001", "--channel", ch, "--snr", str(snr),
                        "--out-rate", "48000"])[3]
            audio = json.loads(text)["seconds"]
            cpu, wall, rss, text = run([str(bin_dir / "appc_rx"), str(wav)])
            summary = json.loads(text.splitlines()[-1])
            print("rx", mode, ch, snr, round(cpu, 3), round(wall, 3), rss, audio, summary["clean"], sep="\t", file=f,
                  flush=True)


if __name__ == "__main__":
    main(*sys.argv[1:])

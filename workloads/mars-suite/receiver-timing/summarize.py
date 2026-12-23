#!/usr/bin/env python3
"""Print the receiver-timing tables, one per host. Standard library only.

    python3 -I summarize.py [--margin 1.5] DIR [DIR ...]

DIR holds accepted receipts (*.zip, the request's accepted/ folder) or unpacked attempts (any timing.json below it).
A host is the receipt's worker name without its slot number; Pi boards are shown as one host, "Pi boards". Without a
receipt it is the processor model. Host names are private to the controller: --anonymous numbers them.

Columns, per mode and channel, over all seeds and lengths:
  cpu/s, wall/s   processor and wall seconds per second of signal, the largest of the tasks
  MiB, +MiB/min   peak memory of the receiver at the longest signal, and its growth per minute of signal
  exact           tasks decoded without a bit error, of the tasks run
  1 h             the longest recording one task may hold and still end within an hour: 3600 s / (wall/s x margin)
  Pi memory       the longest recording whose receiver, feeder and files fit a 1 GB board (PI_MIB); "no" when not even
                  the shortest signal measured fits
  Pi              yes / no: does a recording of at least 60 s fit a Pi 4 board in memory and time. Only a table made on
                  Pi boards answers for time; on another host the column judges memory alone and says "mem"
"""
import argparse, io, json, re, sys, zipfile
from pathlib import Path

# A 1 GB board, MiB: 675 free at admission (the jobs' min_available_mib), less the worker's health stop at 128.
PI_FREE = 675 - 128
FEEDER = 70                       # the Python that feeds the receiver, resident (floor_mib of the measurements: 64 to 66)
BUNDLE = 77                       # the timing bundle (18.7 MiB) and its unpacked copy (58.5), held in RAM
WAV_MIB_PER_S = 2 * 48000 / (1 << 20)     # a 48 kHz 16-bit mono recording, held in RAM on a board
PI_MIB = PI_FREE - FEEDER - BUNDLE
MODES = [("110D-75L", "75 bps serial"), ("110D-300L", "300 bps serial"), ("110D-2400L", "2400 bps serial"),
         ("110D-4800Z", "4800 bps serial"), ("110D-C-3200VL", "App C 3200 VL"), ("110D-C-6400VL", "App C 6400 VL"),
         ("110D-C-9600VL", "App C 9600 VL"), ("110D-D-wid0L", "App D WID 0 L"), ("110D-D-wid7L", "App D WID 7 L"),
         ("110D-D-wid10L", "App D WID 10 L"), ("110D-D-wid13L", "App D WID 13 L")]


def read(paths):
    """[(host, load, timing.json)] of every receipt or attempt below the paths."""
    out = []
    for base in map(Path, paths):
        for f in sorted(base.rglob("*.zip")) if base.is_dir() else [base]:
            with zipfile.ZipFile(io.BytesIO(f.read_bytes())) as z:
                if "attempt/timing.json" not in z.namelist():
                    continue
                t, m = json.loads(z.read("attempt/timing.json")), json.loads(z.read("metrics.json"))
            loads = [s["load"] for s in m.get("samples", ()) if s.get("load") is not None]
            host = "Pi boards" if t["host"]["machine"] == "aarch64" else re.sub(r"\.\d+$", "", m["name"])
            out.append((host, max(loads) if loads else t["load_before"], t))
        for f in sorted(base.rglob("timing.json")) if base.is_dir() else []:
            t = json.loads(f.read_text())
            out.append((t["host"]["model"] or t["host"]["machine"], t["load_before"], t))
    return out


def mode(row):
    return next((i for i, (prefix, _) in enumerate(MODES) if row.startswith(prefix + "-")), None)


def summary(tasks, margin):
    """The figures of one mode and channel on one host."""
    good = [t for t in tasks if t["outcome"] == "decoded"]
    out = dict(runs=len(tasks), exact=sum(t["bit_exact"] for t in tasks), failed=len(tasks) - len(good))
    if not good:
        return out
    out["cpu"] = max(t["cpu_s"] / t["signal_s"] for t in good)
    out["wall"] = max(t["wall_s"] / t["signal_s"] for t in good)
    peak = {}
    for t in good:
        peak[t["signal_s"]] = max(peak.get(t["signal_s"], 0), t["peak_mib"])
    low, high = min(peak), max(peak)
    out["signal"], out["peak"] = high, peak[high]
    out["bound"] = any(r["peak_source"] == "upper-bound" for t in good for r in t["receiver_runs"])
    slope = max(0.0, (peak[high] - peak[low]) / (high - low)) if high > low else None
    out["slope"] = slope
    out["hour"] = 3600 / (out["wall"] * margin)
    if slope is not None:
        fixed = max(0.0, peak[high] - slope * high)
        fit = (PI_MIB - fixed) / (slope + 2 * WAV_MIB_PER_S)      # held twice: as sent and as unpacked
        out["pi_memory"] = fit if fit >= 60 else 0
    elif peak[high] + 2 * WAV_MIB_PER_S * high <= PI_MIB:         # one length only: that length fits
        out["pi_memory"] = high
    return out


def minutes(s):
    return "-" if s is None else "no" if s <= 0 else "%d min" % (s // 60) if s < 36000 else "%d h" % (s // 3600)


def main(argv):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--margin", type=float, default=1.5)
    p.add_argument("--anonymous", action="store_true")
    p.add_argument("dirs", nargs="+")
    a = p.parse_args(argv)
    hosts = {}
    for host, load, t in read(a.dirs):
        hosts.setdefault(host, []).append((load, t))
    if not hosts:
        sys.exit("no timing.json found")
    for n, (host, items) in enumerate(sorted(hosts.items()), 1):
        loads = [l for l, _ in items if l is not None]
        machine = items[0][1]["host"]["machine"]
        print("\n## %s (%s, %d tasks, load %s)\n" % ("host %d" % n if a.anonymous else host, machine, len(items),
              "%.1f to %.1f" % (min(loads), max(loads)) if loads else "unknown"))
        print("| Mode | Channel | cpu/s | wall/s | MiB | +MiB/min | exact | 1 h | Pi memory | Pi |\n|" + "---|" * 10)
        for i, (_, label) in enumerate(MODES):
            for channel in ("clean", "poor"):
                tasks = [t for _, t in items if mode(t["row"]) == i and t["channel"] == channel]
                if not tasks:
                    print("| %s | %s | not run |" % (label, channel) + " |" * 7)
                    continue
                s = summary(tasks, a.margin)
                if "cpu" not in s:
                    print("| %s | %s | receiver failed | | | | 0/%d | - | - | no |" % (label, channel, s["runs"]))
                    continue
                room = s.get("pi_memory")
                fits = "-" if room is None else "no" if not room else "mem" if machine != "aarch64" or host != "Pi boards" \
                    else "yes" if s["hour"] >= 60 else "no"
                print("| %s | %s | %.3f | %.3f | %s%.0f | %s | %d/%d | %s | %s | %s |" % (
                    label, channel, s["cpu"], s["wall"], "<=" if s["bound"] else "", s["peak"],
                    "-" if s["slope"] is None else "%.1f" % (60 * s["slope"]), s["exact"], s["runs"],
                    minutes(s["hour"]), minutes(room), fits))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

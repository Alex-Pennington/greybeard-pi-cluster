#!/usr/bin/env python3
"""The segment plan and each task's limits, written to limits.tsv. Standard library only.

Usage: python3 -I limits.py [OUT]     (default: limits.tsv beside this file)
Inputs: row_table.tsv (family, required signal length) and evidence_vmpeak.tsv (measured runs of every class and
receive path, at the length the class's tasks run). No other input.

Segment plan (README "Segments"): a row of 600 s or less is one task, at seed 1. A longer row is split into equal
segments that together carry the required time: serial rows SERIAL_SEGMENT_S, Appendix C and D rows SEGMENT_S.
Segment k of n (k = 1..n) takes data seed and channel seed SEGMENT_SEED_BASE + k, on both receive paths.

Limits, from the largest of the class's measurements (`vmpeak_mib` is the largest address space of any one process,
`rss_mib` the largest resident total of the run's processes together, `wall` the longest run):
  peak_ram_mib    = MEM_MARGIN x max(vmpeak, rss), rounded up to 64 MiB. A slot caps each process's address space
                    at peak_ram_mib + 256 MiB and the run's resident memory at peak_ram_mib.
  timeout_seconds = TIME_MARGIN x wall + TIME_PAD_S, rounded up to 60 s, at least MIN_TIMEOUT_S, at most CAP_S
  scratch_mib     = DISK_MARGIN x KB per signal second x (segment + LEAD_TAIL_S), rounded up to 64 MiB
`flags` holds `over-30min` for a class whose measured wall passes FLAG_WALL_S.
"""
import math, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SERIAL_SEGMENT_S = 400                 # 9 per 3600 s row; whole bytes at every rate from 75 bps up (a multiple of 8 s)
SEGMENT_S = 1200                       # Appendix C and D: 3 per 3600 s row, 15 per 18000 s row; 14 sweep periods
CLASS_SEGMENT_S = {}                   # {class: seconds}: a class measured over SPLIT_WALL_S takes a shorter segment
WHOLE_MAX_S = 600                      # rows this long or shorter are not split
SEGMENT_SEED_BASE = 100
WHOLE_SEED = 1
CAP_S = 3600                           # no task over one hour
MIN_TIMEOUT_S = 300
SPLIT_WALL_S = 1500                    # a host twice as slow as the measuring host still finishes inside CAP_S
FLAG_WALL_S = 1800
MEM_MARGIN, TIME_MARGIN, TIME_PAD_S, DISK_MARGIN = 1.20, 2.0, 120, 1.5
SMALL_MEM_MIB, SMALL_S = 448, 200
TARGET_MEM_MIB = 1500
LEAD_TAIL_S = 11
DISK_KB_PER_S = {"serial": 115.2, "appc": 40.0, "appd": 40.0}
STREAM_DISK_KB_PER_S = 115.2           # the 48 kHz s16 stream, 96 KB/s, plus the 19.2 KB/s channel output it is made from
HEADER = ("task", "row", "rx_path", "family", "class", "duration_s", "segment_s", "segment", "segments", "seed",
          "est_peak_mib", "est_wall_s", "peak_ram_mib", "timeout_seconds", "scratch_mib", "profile", "flags")
EVIDENCE = ("class", "row", "rx_path", "seconds", "seed", "signal_s", "vmpeak_mib", "vmpeak_process", "vmhwm_mib",
            "rss_mib", "wall_s", "load", "result", "errors", "bits")
STREAM_SUFFIX = "__stream"


def up(x, step):
    return int(math.ceil(x / step - 1e-9)) * step


def read_table():
    out = []
    for line in (HERE / "row_table.tsv").read_text().splitlines():
        rid, rate, kind, mb, snr, fam, dur = line.split("\t")
        out.append((rid, fam, int(dur), int(rate)))
    return out


def row_class(rid, fam):
    """The measurement class of a row: serial by modem mode, Appendix C and D by channel."""
    if fam == "serial":
        return "serial-" + rid.split("-")[1]
    for tail, name in (("-awgn", "awgn"), ("-poor", "poor"), ("-doppler-sweep", "sweep")):
        if rid.endswith(tail):
            return f"{fam}-{name}"
    if "-doppler-shift-" in rid:
        return f"{fam}-shift"
    assert "-static-" in rid, rid
    return f"{fam}-static"


def segment_plan(rid, fam, dur):
    """(segment_s, segments). segments is 0 for a row that stays whole (segment_s is then its duration)."""
    if dur <= WHOLE_MAX_S:
        return dur, 0
    cls = row_class(rid, fam)
    seg = CLASS_SEGMENT_S.get(cls, SERIAL_SEGMENT_S if fam == "serial" else SEGMENT_S)
    return seg, math.ceil(dur / seg)


def read_evidence():
    """{(class, rx_path): dict} from evidence_vmpeak.tsv: the largest vmpeak_mib, rss_mib and wall_s of the class's
    measured rows, and the one length they all ran."""
    out, seen = {}, set()
    for line in (HERE / "evidence_vmpeak.tsv").read_text().splitlines():
        if line and not line.startswith("#"):
            e = dict(zip(EVIDENCE, line.split("\t"), strict=True))
            assert (e["row"], e["rx_path"]) not in seen, f"two measurements of {e['row']} {e['rx_path']}"
            seen.add((e["row"], e["rx_path"]))
            c = out.setdefault((e["class"], e["rx_path"]), dict(seconds=int(e["seconds"]), vmpeak_mib=0.0, rss_mib=0.0, wall_s=0.0))
            assert c["seconds"] == int(e["seconds"]), f"{e['class']} {e['rx_path']} was measured at two lengths"
            for k in ("vmpeak_mib", "rss_mib", "wall_s"):
                c[k] = max(c[k], float(e[k]))
    return out


def rows():
    """One dict per task: the file tasks (rows.txt order, segments ascending), then the stream tasks."""
    ev, out = read_evidence(), []
    for path in ("file", "stream"):
        for rid, fam, dur, _ in read_table():
            seg_s, n = segment_plan(rid, fam, dur)
            cls = row_class(rid, fam)
            e = ev[cls, path]
            assert e["seconds"] == seg_s, f"{cls} {path} was measured at {e['seconds']} s, its tasks run {seg_s} s"
            mem, wall = max(e["vmpeak_mib"], e["rss_mib"]), e["wall_s"]
            peak_ram = up(mem * MEM_MARGIN, 64)
            timeout = min(max(up(wall * TIME_MARGIN + TIME_PAD_S, 60), MIN_TIMEOUT_S), CAP_S)
            kb = STREAM_DISK_KB_PER_S if path == "stream" else DISK_KB_PER_S[fam]
            scratch = up(kb * (seg_s + LEAD_TAIL_S) / 1024 * DISK_MARGIN, 64)
            base = rid + (STREAM_SUFFIX if path == "stream" else "")
            for k in (range(1, n + 1) if n else (0,)):
                seed = SEGMENT_SEED_BASE + k if k else WHOLE_SEED
                out.append(dict(task=f"{base}/d{seed}c{seed}", row=rid, rx_path=path, family=fam, **{"class": cls},
                                duration_s=dur, segment_s=seg_s, segment=k, segments=n, seed=seed,
                                est_peak_mib=round(mem), est_wall_s=round(wall), peak_ram_mib=peak_ram,
                                timeout_seconds=timeout, scratch_mib=scratch,
                                profile="small" if peak_ram <= SMALL_MEM_MIB and timeout <= SMALL_S else "large",
                                flags="over-30min" if wall > FLAG_WALL_S else "-"))
    return out


def render():
    return "\t".join(HEADER) + "\n" + "".join("\t".join(str(r[k]) for k in HEADER) + "\n" for r in rows())


def read_limits(path=None):
    """{task: dict} from limits.tsv (the file the bundle carries); a task is `<row>[__stream]/d<S>c<S>`."""
    lines = Path(path or HERE / "limits.tsv").read_text().splitlines()
    assert lines[0].split("\t") == list(HEADER)
    return {l.split("\t")[0]: dict(zip(HEADER, l.split("\t"))) for l in lines[1:]}


if __name__ == "__main__":
    if len(sys.argv) > 2:
        sys.exit(__doc__)
    out = Path(sys.argv[1]) if len(sys.argv) == 2 else HERE / "limits.tsv"
    out.write_text(render())
    print(f"wrote {out}")

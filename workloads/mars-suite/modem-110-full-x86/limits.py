#!/usr/bin/env python3
"""The segment plan and each task's limits, written to limits.tsv. Standard library only.

Usage: python3 -I limits.py [--job JOB_DIR] [OUT]     (default: JOB_DIR/limits.tsv; JOB_DIR is this directory)
A job directory holds one job's generated files (limits.tsv, job.yaml and, for a replacement, verified.tsv). This
directory is the first job's; the scripts stay here and take another job's directory with --job.
Inputs: row_table.tsv (family, required signal length) and evidence_vmpeak.tsv (measured runs of every class and
receive path, at the length the class's tasks run). No other input. Both belong to a modem pin, with modem_commit.txt
and rows.txt (PIN_FILES): a job directory with its own modem_commit.txt has its own four, any other job uses the four
of this directory (pin_dir).

Segment plan (README "Segments"): a row of 600 s or less is one task, at seed 1. A longer row is split into equal
segments that together carry the required time: serial rows SERIAL_SEGMENT_S, Appendix C and D rows SEGMENT_S.
Segment k of n (k = 1..n) takes data seed and channel seed SEGMENT_SEED_BASE + k, on both receive paths.
UNBROKEN adds, for the rows it names, one more task: the whole row in one transmission at seed 1. It is no part of
the row's summed verdict; combine.py reports it on its own.

Limits, from the largest of the class's measurements (`vmpeak_mib` is the largest address space of any one process,
`rss_mib` the largest resident total of the run's processes together, `wall` the longest run):
  peak_ram_mib    = max(MEM_MARGIN x rss, MEM_MARGIN x vmpeak - AS_HEADROOM_MIB), rounded up to 64 MiB. A slot caps
                    each process's address space at peak_ram_mib + 256 MiB (RLIMIT_AS, provision/x86_task.py:252-254)
                    and the unit's memory.max at peak_ram_mib + 64 MiB (provision/x86_slot.py:341), and refuses a
                    receipt whose largest process stayed resident above peak_ram_mib (provision/x86_task.py:358).
  timeout_seconds = TIME_MARGIN (or the job's JOB_TIME_MARGIN) x wall + TIME_PAD_S, rounded up to 60 s, at least MIN_TIMEOUT_S, at most CAP_S
  scratch_mib     = DISK_MARGIN x KB per signal second x (segment + LEAD_TAIL_S), rounded up to 64 MiB
A job named in SERIAL_FILE_CLUSTER_RSS_MIB takes, for every serial FILE class (75L included), the resident peak
measured on the cluster where that is larger than the class's Saga measurement: m110a_rx takes more there (seed 101
of 110A-2400L-2f-2ms-5hz: 853 MiB on Saga, 1,067 on a cluster host), and in the first job attempts of
110A- and 110B-2400L-2f-2ms-5hz peaked at 1,114 to 1,141.8 MiB against a limit of 1,088. No other class changes.
`flags` holds `over-30min` for a class whose measured wall passes FLAG_WALL_S.
"""
import math, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
# {job directory name: largest resident peak of a serial file task on the cluster, MiB}
SERIAL_FILE_CLUSTER_RSS_MIB = {"modem-110-full-x86-2": 1141.8, "modem-110-full-x86-3": 1141.8}
PIN_FILES = ("modem_commit.txt", "rows.txt", "row_table.tsv", "evidence_vmpeak.tsv")   # what a new modem pin replaces
VERIFIED = ("task", "received_sha256", "peak_ram_mib")   # verified.tsv: tasks a replacement job does not run again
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
AS_HEADROOM_MIB = 256                  # what a slot's address space cap adds to peak_ram_mib (x86_task.py:252)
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

# The unbroken full-length tasks: {(row, path): figures}. A segmented row cannot show a fault that builds up over a
# long transmission or appears late in one (mARScom-modem#56, #54). Each entry has its own figures, never the class's
# segment figures; to add a row, add its figures here with their basis. No full-length run is made on Saga.
# rss_mib: the largest resident total of the row's full-length cluster receipt at pin 5c4f472.
# vmpeak_mib: the largest process's peak scaled by signal length from the 600 s and 1200 s Saga runs at pin b9ffb65
#   (measure_vmpeak.py unbroken:600 unbroken:1200):
#   wid0L  m110d_rx resident 225 MiB at 611.6 s, 445 at 1210.6 s (address space 312 and 445) -> 1325 at 3606.8 s
#   poor   m110d_chan address space 398 MiB at 605.4 s, 791 at 1201.6 s -> 11869 at 18006.4 s
# wall_s: wid0L, its receipt. poor, a projection: 3300 s in the receiver (880 s for 4800 s of signal on a loaded
#   Saga; 92.5 to 93.5 CPU seconds for 600 s) and 100 s of transmit and channel. The receipt's 967 s is no basis: that
#   run lost most of the burst. 2 x 3400 s is past CAP_S, so its timeout is the cap and the 2x margin does not hold.
UNBROKEN = {
    ("110D-D-wid0L-awgn", "file"): dict(vmpeak_mib=1325.0, rss_mib=1378.0, wall_s=546.0),
    ("110B-C-3200VL-poor", "file"): dict(vmpeak_mib=11869.0, rss_mib=12144.0, wall_s=3400.0),
}
# {job directory name: {(row, path): figures}}: measured again for that job's pin.
# modem-110-full-x86-3 (pin 6f35697), Gangleri: the 1200 s run took 200 s, 193 of them in the receiver, so 18000 s take
#   3000 s; its memory is that of UNBROKEN (791 MiB address space at 1201.6 s, 399 at 605.4).
JOB_UNBROKEN = {"modem-110-full-x86-3": {
    ("110B-C-3200VL-poor", "file"): dict(vmpeak_mib=11869.0, rss_mib=12144.0, wall_s=3000.0)}}
# {job directory name: margin}, in place of TIME_MARGIN. 300L file tasks of the last pass came near 1440 s on the
# cluster; the same task takes 322 s alone on Gangleri and 658 s on a loaded Saga.
JOB_TIME_MARGIN = {"modem-110-full-x86-3": 3.0}


def pin_dir(job=HERE):
    """The directory of the job's PIN_FILES: its own if it has a modem_commit.txt, else this one."""
    job = Path(job).resolve()
    return job if (job / "modem_commit.txt").is_file() else HERE


def commit(job=HERE):
    return (pin_dir(job) / "modem_commit.txt").read_text().strip()


def unbroken(job=HERE):
    """The job's unbroken tasks: UNBROKEN, with the figures JOB_UNBROKEN gives for this job in their place."""
    return UNBROKEN | JOB_UNBROKEN.get(Path(job).resolve().name, {})


def up(x, step):
    return int(math.ceil(x / step - 1e-9)) * step


def read_table(job=HERE):
    out = []
    for line in (pin_dir(job) / "row_table.tsv").read_text().splitlines():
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


def read_evidence(job=HERE):
    """{(class, rx_path): dict} from evidence_vmpeak.tsv: the largest vmpeak_mib, rss_mib and wall_s of the class's
    measured rows, and the one length they all ran."""
    out, seen = {}, set()
    for line in (pin_dir(job) / "evidence_vmpeak.tsv").read_text().splitlines():
        if line and not line.startswith("#"):
            e = dict(zip(EVIDENCE, line.split("\t"), strict=True))
            assert (e["row"], e["rx_path"]) not in seen, f"two measurements of {e['row']} {e['rx_path']}"
            seen.add((e["row"], e["rx_path"]))
            c = out.setdefault((e["class"], e["rx_path"]), dict(seconds=int(e["seconds"]), vmpeak_mib=0.0, rss_mib=0.0, wall_s=0.0))
            assert c["seconds"] == int(e["seconds"]), f"{e['class']} {e['rx_path']} was measured at two lengths"
            for k in ("vmpeak_mib", "rss_mib", "wall_s"):
                c[k] = max(c[k], float(e[k]))
    return out


def peak_ram_mib(vmpeak, rss):
    return up(max(MEM_MARGIN * rss, MEM_MARGIN * vmpeak - AS_HEADROOM_MIB), 64)


def task(rid, path, fam, cls, dur, seg_s, k, n, e, flags, margin=TIME_MARGIN):
    """One task's limits from `e`, its measured vmpeak_mib, rss_mib and wall_s. k and n are 0 for a task that runs
    its row whole."""
    peak_ram = peak_ram_mib(e["vmpeak_mib"], e["rss_mib"])
    wall = e["wall_s"]
    timeout = min(max(up(wall * margin + TIME_PAD_S, 60), MIN_TIMEOUT_S), CAP_S)
    kb = STREAM_DISK_KB_PER_S if path == "stream" else DISK_KB_PER_S[fam]
    scratch = up(kb * (seg_s + LEAD_TAIL_S) / 1024 * DISK_MARGIN, 64)
    seed = SEGMENT_SEED_BASE + k if k else WHOLE_SEED
    base = rid + (STREAM_SUFFIX if path == "stream" else "")
    flags = [flags] * bool(flags) + ["over-30min"] * (wall > FLAG_WALL_S)
    return dict(task=f"{base}/d{seed}c{seed}", row=rid, rx_path=path, family=fam, **{"class": cls},
                duration_s=dur, segment_s=seg_s, segment=k, segments=n, seed=seed,
                est_peak_mib=round(max(e["vmpeak_mib"], e["rss_mib"])), est_wall_s=round(wall), peak_ram_mib=peak_ram,
                timeout_seconds=timeout, scratch_mib=scratch,
                profile="small" if peak_ram <= SMALL_MEM_MIB and timeout <= SMALL_S else "large",
                flags=",".join(flags) or "-")


def rows(job=HERE):
    """One dict per task of the job in directory `job`: the file tasks (rows.txt order, segments ascending), the stream
    tasks, then UNBROKEN's."""
    ev, out = read_evidence(job), []
    margin = JOB_TIME_MARGIN.get(Path(job).resolve().name, TIME_MARGIN)
    cluster_rss = SERIAL_FILE_CLUSTER_RSS_MIB.get(Path(job).resolve().name, 0.0)
    for path in ("file", "stream"):
        for rid, fam, dur, _ in read_table(job):
            seg_s, n = segment_plan(rid, fam, dur)
            cls = row_class(rid, fam)
            e = ev[cls, path]
            assert e["seconds"] == seg_s, f"{cls} {path} was measured at {e['seconds']} s, its tasks run {seg_s} s"
            if fam == "serial" and path == "file":
                e = dict(e, rss_mib=max(e["rss_mib"], cluster_rss))
            for k in (range(1, n + 1) if n else (0,)):
                out.append(task(rid, path, fam, cls, dur, seg_s, k, n, e, "", margin))
    table = {rid: (fam, dur) for rid, fam, dur, _ in read_table(job)}
    for (rid, path), e in unbroken(job).items():
        fam, dur = table[rid]
        assert dur > WHOLE_MAX_S, f"{rid} already runs whole"
        out.append(task(rid, path, fam, row_class(rid, fam), dur, dur, 0, 0, e, "unbroken", margin))
    return out


def render(job=HERE):
    return "\t".join(HEADER) + "\n" + "".join("\t".join(str(r[k]) for k in HEADER) + "\n" for r in rows(job))


def read_limits(path=None):
    """{task: dict} from limits.tsv (the file the bundle carries); a task is `<row>[__stream]/d<S>c<S>`."""
    lines = Path(path or HERE / "limits.tsv").read_text().splitlines()
    assert lines[0].split("\t") == list(HEADER)
    return {l.split("\t")[0]: dict(zip(HEADER, l.split("\t"))) for l in lines[1:]}


def read_verified(job=HERE):
    """{task ID: dict} from the job's verified.tsv; {} for a job without one."""
    f = Path(job) / "verified.tsv"
    if not f.is_file():
        return {}
    lines = f.read_text().splitlines()
    assert lines[0].split("\t") == list(VERIFIED)
    out = {l.split("\t")[0]: dict(zip(VERIFIED, l.split("\t"), strict=True)) for l in lines[1:]}
    assert len(out) == len(lines) - 1, f"{f} lists a task twice"
    return out


def job_argument(argv):
    """-> (job directory, the other arguments). `--job DIR` comes first; without it the job is this directory."""
    if argv[:1] == ["--job"] and len(argv) > 1:
        return Path(argv[1]).resolve(), argv[2:]
    return HERE, argv


if __name__ == "__main__":
    job, args = job_argument(sys.argv[1:])
    if len(args) > 1:
        sys.exit(__doc__)
    out = Path(args[0]) if args else job / "limits.tsv"
    out.write_text(render(job))
    print(f"wrote {out}")

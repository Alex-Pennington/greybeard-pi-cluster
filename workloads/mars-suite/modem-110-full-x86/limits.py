#!/usr/bin/env python3
"""Write limits.tsv: one task's memory, runtime and scratch, from evidence. Standard library only.

Usage: python3 -I limits.py [OUT]     (default: limits.tsv beside this file)
A task is a row on one receive path: `<row>` (the file decoders) or `<row>__stream` (the live stream receivers).
Inputs: row_table.tsv (family, signal length), evidence.tsv (the Gangleri shakedown rows, file path) and
evidence_stream.tsv (short stream and file runs on Saga). No other input: the numbers below are the
conformance/README.md "Memory and time model" fit and the TURBO.md seed-1 timing, both on the modem pin, for the
file path, and the fit through evidence_stream.tsv for the stream path, quoted in README "Limits".

The file path (91 tasks) is estimated as it always was. The stream path (91 tasks) differs in what the receivers
hold and how long they run: serial rows decode in `m110_lan` (not `m110a_rx`), which holds about 1.1 MiB per signal
second and runs far faster than `m110a_rx`; Appendix C and D run `appc_rx --stream-48k` and `m110d_rx --stream` on a
48 kHz stream that the runner writes as one more file (96 KB per signal second on disk). STREAM_MEM and
STREAM_WALL are lines a + b x signal_s drawn above every measured stream point (test_job.py checks each point of
evidence_stream.tsv sits at or under its line); the margins below then apply as for the file path.

Estimate, per row (signal_s = duration + 11 s of lead and tail silence, as in the measured records):
  memory  est_peak_mib = max(fit, measured peak of the row or, for a row not measured, of every measured
          serial row; the serial tools are the same for 110A, 110B and 110D)
          fit: serial 300 + 1.75 s, Appendix C 100 + 0.65 s, Appendix D 90 + 0.65 s (MiB; the runner's MB is MiB)
  runtime est_wall_s: serial = longest measured wall of the same mode and channel in any edition (the
          shakedown ran three rows at a time (never more than four, for 0.5 h) on one 6-core host, memory-limited, so it includes contention);
          Appendix D = 10 + 0.20 s (fit; measured 0.09 to 0.13 s per signal s);
          Appendix C AWGN rows = 10 + 0.20 s (fit 0.15; rx time grew 2.7x for 2x signal between the 300 s and
          600 s points, so 0.20); every other Appendix C row (Poor, Doppler shift and sweep) = 10 + 0.85 s
          (TURBO.md, seed 1 at the pin: 0.79 and 0.85 receiver s per signal s on the shift rows)
Declared limit = estimate x margin, so a bad estimate costs a rerun of hours, not a quiet pass:
  peak_ram_mib    = est x 1.20, rounded up to 64 MiB, at most CAP_MEM_MIB (16 GiB)
  timeout_seconds = est x 2.00, rounded up to 60 s, at least 120 s, at most CAP_S (12 h); an Appendix C row that is not
          AWGN and runs 18000 s (the Poor rows) gets at least APPC_FADING_MIN_S (36000 s, 10 h)
  Serial rows are floored at SERIAL_RAM_MIB, SERIAL_FILE_MIN_S and SERIAL_STREAM_MIN_S, and Appendix D 18000 s stream
          rows at APPD_POOR_STREAM_MIN_S (evidence_vmpeak.tsv)
  scratch_mib     = on-disk peak x 1.5, rounded up to 64 MiB (README "Disk per row": serial 115.2 KB per signal s,
          Appendix C and D 40 KB per signal s)
`over` lists a row whose ESTIMATE passes a cap (memory or runtime); `tight` lists a row whose margin was
cut by a cap. profile is `small` when the declared limits fit the 448 MiB / 200 s slot, else `large`.
"""
import math, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
CAP_MEM_MIB = 16 * 1024               # under the x86 contract's 24,576 MiB (general_job.X86_LIMITS) and Gangleri's 20,480 MiB budget (MANAGEMENT.md)
CAP_S = 12 * 3600                      # a large slot's longest task
APPC_FADING_MIN_S = 36000              # Appendix C 18000 s Poor rows: 8.25 h at the pre-tracker 1.65 rx-s per signal-s, plus headroom
# The slot caps ADDRESS SPACE (RLIMIT_AS = peak_ram_mib + 256), so the serial rows, whose receiver reserves more than it
# touches, are declared from VmPeak at modem pin 60 (evidence_vmpeak.tsv; evidence.tsv is RSS and wall of an older modem).
# File: 1,215 MiB at 447 s of signal (2400L 5 Hz, the largest) scales to 9,806 MiB at 3,611 s; x 1.25 = 12,258.
# Stream: 75L reads 970 MiB at 227 s and 1,585 at 452 s, a line to 10,220 at 3,611 s, 12,660 scaled in proportion. The others are at most
# 8,530 (300L, 1,057 MiB at 447 s scaled in proportion, which overstates it: part of it is fixed).
SERIAL_RAM_MIB = {"file": 12288, "stream": 8704, "stream-75L": 12800}
SERIAL_STREAM_MIN_S = 7200             # 0.70 rx-s per signal-s (2400L 5 Hz, on a loaded host) x 3,611 s x 2 is 5,056 s
SERIAL_FILE_MIN_S = 36000              # 4.96 rx-s per signal-s (2400L 5 Hz, on a loaded host) x 3,611 s x 2, rounded to 10 h
APPD_POOR_STREAM_MIN_S = 14400         # 0.18 rx-s per signal-s on a loaded host is 3,300 s, against 3,660 before
MEM_MARGIN, TIME_MARGIN, DISK_MARGIN = 1.20, 2.00, 1.5
SMALL_MEM_MIB, SMALL_S = 448, 200
LEAD_TAIL_S = 11
MEM_FIT = {"serial": (300, 1.75), "appc": (100, 0.65), "appd": (90, 0.65)}
DISK_KB_PER_S = {"serial": 115.2, "appc": 40.0, "appd": 40.0}
# Stream path, from evidence_stream.tsv (Saga, short runs at 60 to 960 s of signal, one job at a time):
STREAM_DISK_KB_PER_S = 115.2           # the 48 kHz s16 stream, 96 KB/s, plus the 19.2 KB/s channel output it is made from
STREAM_MEM = {"serial": (500, 1.15), "appc": (100, 0.75), "appd": (100, 0.75)}               # MiB: a, b per signal s
STREAM_WALL = {"serial": (10, 0.45), "appc": (10, 0.15), "appc-fading": (10, 0.45), "appc-shift": (10, 0.95),
               "appd": (20, 0.10)}                                                       # s: a, b per signal s
HEADER = ("task", "row", "rx_path", "family", "duration_s", "est_peak_mib", "est_wall_s", "peak_ram_mib",
          "timeout_seconds", "scratch_mib", "profile", "basis", "flags")
STREAM_SUFFIX = "__stream"


def up(x, step):
    return int(math.ceil(x / step - 1e-9)) * step


def read_table():
    out = []
    for line in (HERE / "row_table.tsv").read_text().splitlines():
        rid, rate, kind, mb, snr, fam, dur = line.split("\t")
        out.append((rid, fam, int(dur)))
    return out


def read_evidence():
    ev = {}
    for line in (HERE / "evidence.tsv").read_text().splitlines():
        if line and not line.startswith("#"):
            rid, wall, peak, result = line.split("\t")
            ev[rid] = (float(wall), float(peak), result)
    return ev


def mode_key(rid):
    return rid.split("-", 1)[1]            # drop the edition: 2400L-2f-2ms-1hz


def stream_wall_key(rid, fam):
    """The STREAM_WALL line of a row: Appendix C runs at three speeds on the stream path (AWGN, Doppler shift, the rest)."""
    if fam != "appc":
        return fam
    return "appc" if rid.endswith("-awgn") else "appc-shift" if "doppler-shift" in rid else "appc-fading"


def estimate(rid, fam, dur, ev, path="file"):
    ev = {k: v for k, v in ev.items() if k in SERIAL_ROWS}        # the serial rows are the measured ones
    sig = dur + LEAD_TAIL_S
    if path == "stream":
        key = stream_wall_key(rid, fam)
        a, b = STREAM_MEM[fam]
        c, d = STREAM_WALL[key]
        return a + b * sig, c + d * sig, f"mem stream fit {a}+{b}s; wall stream fit {key} {c}+{d}s"
    a, b = MEM_FIT[fam]
    mem, mem_basis = a + b * sig, "fit"
    if fam == "serial":
        peak = max(p for _, p, _ in ev.values())
        if peak > mem:
            mem, mem_basis = peak, "measured max of the serial rows"
        same = [w for k, (w, _, _) in ev.items() if mode_key(k) == mode_key(rid)]
        wall, wall_basis = max(same), ("own row measured" if rid in ev else "sibling edition measured")
        wall_basis += f" ({len(same)} rows)"
    elif fam == "appd":
        wall, wall_basis = 10 + 0.20 * sig, "fit 10+0.20s"
    elif rid.endswith("-awgn"):
        wall, wall_basis = 10 + 0.20 * sig, "appc awgn 10+0.20s"
    else:
        wall, wall_basis = 10 + 0.85 * sig, "appc tracker 10+0.85s (TURBO.md)"
    return mem, wall, f"mem {mem_basis}; wall {wall_basis}"


SERIAL_ROWS = {r for r, f, _ in read_table() if f == "serial"}


def rows():
    """One dict per task: the 91 file tasks (rows.txt order), then the 91 stream tasks."""
    ev, out = read_evidence(), []
    for path in ("file", "stream"):
        for rid, fam, dur in read_table():
            mem, wall, basis = estimate(rid, fam, dur, ev, path)
            want_mem, want_s = mem * MEM_MARGIN, wall * TIME_MARGIN
            peak_ram = min(up(want_mem, 64), CAP_MEM_MIB)
            timeout = min(max(up(want_s, 60), 120), CAP_S)
            if fam == "appc" and not rid.endswith("-awgn") and dur >= 18000 and path == "file":
                timeout = max(timeout, APPC_FADING_MIN_S)
            if fam == "serial":
                kind = "stream-75L" if path == "stream" and mode_key(rid).startswith("75L-") else path
                peak_ram = max(peak_ram, SERIAL_RAM_MIB[kind])
                timeout = max(timeout, SERIAL_FILE_MIN_S if path == "file" else SERIAL_STREAM_MIN_S)
            if fam == "appd" and dur >= 18000 and path == "stream":
                timeout = max(timeout, APPD_POOR_STREAM_MIN_S)
            kb = STREAM_DISK_KB_PER_S if path == "stream" else DISK_KB_PER_S[fam]
            scratch = up(kb * (dur + LEAD_TAIL_S) / 1024 * DISK_MARGIN, 64)
            flags = []
            if mem > CAP_MEM_MIB:
                flags.append("over-mem")
            if wall > CAP_S:
                flags.append("over-time")
            if want_mem > CAP_MEM_MIB and mem <= CAP_MEM_MIB:
                flags.append("tight-mem")
            if want_s > CAP_S and wall <= CAP_S:
                flags.append("tight-time")
            profile = "small" if peak_ram <= SMALL_MEM_MIB and timeout <= SMALL_S else "large"
            out.append(dict(task=rid + (STREAM_SUFFIX if path == "stream" else ""), row=rid, rx_path=path, family=fam,
                            duration_s=dur, est_peak_mib=round(mem), est_wall_s=round(wall), peak_ram_mib=peak_ram,
                            timeout_seconds=timeout, scratch_mib=scratch, profile=profile, basis=basis,
                            flags=",".join(flags) or "-"))
    return out


def render():
    return "\t".join(HEADER) + "\n" + "".join("\t".join(str(r[k]) for k in HEADER) + "\n" for r in rows())


def read_limits(path=None):
    """{task: dict} from limits.tsv (the file the bundle carries)."""
    lines = Path(path or HERE / "limits.tsv").read_text().splitlines()
    assert lines[0].split("\t") == list(HEADER)
    return {l.split("\t")[0]: dict(zip(HEADER, l.split("\t"))) for l in lines[1:]}


if __name__ == "__main__":
    if len(sys.argv) > 2:
        sys.exit(__doc__)
    out = Path(sys.argv[1]) if len(sys.argv) == 2 else HERE / "limits.tsv"
    out.write_text(render())
    print(f"wrote {out}")

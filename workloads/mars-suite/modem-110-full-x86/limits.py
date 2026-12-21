#!/usr/bin/env python3
"""Write limits.tsv: one task's memory, runtime and scratch, from evidence. Standard library only.

Usage: python3 -I limits.py [OUT]     (default: limits.tsv beside this file)
Inputs: row_table.tsv (family, signal length) and evidence.tsv (the Gangleri shakedown rows). No other
input: the numbers below are the conformance/README.md "Memory and time model" fit and the TURBO.md
seed-1 timing, both on the modem pin, quoted in README "Limits".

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
  peak_ram_mib    = est x 1.20, rounded up to 64 MiB, at most CAP_MEM_MIB (13 GiB)
  timeout_seconds = est x 2.00, rounded up to 60 s, at least 120 s, at most CAP_S (12 h); an Appendix C row that is not
          AWGN and runs 18000 s (the Poor rows) gets at least APPC_FADING_MIN_S (36000 s, 10 h)
  scratch_mib     = on-disk peak x 1.5, rounded up to 64 MiB (README "Disk per row": serial 115.2 KB per signal s,
          Appendix C and D 40 KB per signal s)
`over` lists a row whose ESTIMATE passes a cap (memory or runtime); `tight` lists a row whose margin was
cut by a cap. profile is `small` when the declared limits fit the 448 MiB / 200 s slot, else `large`.
"""
import math, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
CAP_MEM_MIB = 13 * 1024
CAP_S = 12 * 3600                      # a large slot's longest task
APPC_FADING_MIN_S = 36000              # Appendix C 18000 s Poor rows: 8.25 h at the pre-tracker 1.65 rx-s per signal-s, plus headroom
MEM_MARGIN, TIME_MARGIN, DISK_MARGIN = 1.20, 2.00, 1.5
SMALL_MEM_MIB, SMALL_S = 448, 200
LEAD_TAIL_S = 11
MEM_FIT = {"serial": (300, 1.75), "appc": (100, 0.65), "appd": (90, 0.65)}
DISK_KB_PER_S = {"serial": 115.2, "appc": 40.0, "appd": 40.0}
HEADER = ("row", "family", "duration_s", "est_peak_mib", "est_wall_s", "peak_ram_mib", "timeout_seconds",
          "scratch_mib", "profile", "basis", "flags")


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


def estimate(rid, fam, dur, ev):
    ev = {k: v for k, v in ev.items() if k in SERIAL_ROWS}        # the serial rows are the measured ones
    sig = dur + LEAD_TAIL_S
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
    ev, out = read_evidence(), []
    for rid, fam, dur in read_table():
        mem, wall, basis = estimate(rid, fam, dur, ev)
        want_mem, want_s = mem * MEM_MARGIN, wall * TIME_MARGIN
        peak_ram = min(up(want_mem, 64), CAP_MEM_MIB)
        timeout = min(max(up(want_s, 60), 120), CAP_S)
        if fam == "appc" and not rid.endswith("-awgn") and dur >= 18000:
            timeout = max(timeout, APPC_FADING_MIN_S)
        scratch = up(DISK_KB_PER_S[fam] * (dur + LEAD_TAIL_S) / 1024 * DISK_MARGIN, 64)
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
        out.append((rid, fam, dur, round(mem), round(wall), peak_ram, timeout, scratch, profile, basis,
                    ",".join(flags) or "-"))
    return out


def render():
    return "\t".join(HEADER) + "\n" + "".join("\t".join(str(x) for x in r) + "\n" for r in rows())


def read_limits(path=None):
    """{row: dict} from limits.tsv (the file the bundle carries)."""
    lines = Path(path or HERE / "limits.tsv").read_text().splitlines()
    assert lines[0].split("\t") == list(HEADER)
    return {l.split("\t")[0]: dict(zip(HEADER, l.split("\t"))) for l in lines[1:]}


if __name__ == "__main__":
    if len(sys.argv) > 2:
        sys.exit(__doc__)
    out = Path(sys.argv[1]) if len(sys.argv) == 2 else HERE / "limits.tsv"
    out.write_text(render())
    print(f"wrote {out}")

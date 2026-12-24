"""The station's modes and the demonstration's plan for each. Standard library only.

A mode is named as the station names it: 600S serial, C3200VL Appendix C, D3S Appendix D. The tools and the segment
format leave out the C, so there "4800S" is a serial or an Appendix C mode, told apart by the receiver.

The list is the bundle's own: tools/live_110a.py and conformance/summary_page.py (STATION_MODE) name these modes. The
second also names D0U, which the first does not; see README.md.
"""
import json
from pathlib import Path

SERIAL = [f"{rate}{il}" for rate in (75, 150, 300, 600, 1200, 2400) for il in "SL"] + ["4800S"]
APPC = [f"C{rate}{il}" for rate in (3200, 4800, 6400, 8000, 9600) for il in ("US", "VS", "S", "M", "L", "VL")] + ["C12800US"]
APPD = [f"D{wid}{il}" for wid in range(14) for il in "USML" if (wid, il) != (0, "U")]
MODES = SERIAL + APPC + APPD
WID_BPS = (75, 150, 300, 600, 1200, 1600, 3200, 4800, 6400, 8000, 9600, 12000, 16000, 2400)     # runner_lib.WID_RATE_3K
ABOVE_DB, OFFSET_HZ, CLOCK_PPM = 10, 20, 50
LEAD_S, GAP_S = 2, 3                             # silence before and after, and between the two bursts


def receiver(mode):
    return dict(C="appc", D="appd").get(mode[0], "serial")


def tool_name(mode):
    return mode.removeprefix("C")


def station_name(kind, name):
    """The inverse: receiver and tool's name to the station's name."""
    return ("C" if kind == "appc" else "") + name


def split(mode):
    """(rate or WID, interleaver)"""
    body = mode.lstrip("CD")
    digits = body.rstrip("USMLV")
    return int(digits), body[len(digits):]


def bps(mode):
    n = split(mode)[0]
    return WID_BPS[n] if receiver(mode) == "appd" else n


def data_s(mode):
    """Seconds of data per burst: at least two blocks of the longest interleavers, 10.24 s at most."""
    il = split(mode)[1]
    return 24 if il == "VL" or il == "L" and receiver(mode) != "appc" else 12 if il in ("L", "M") else 8


def requirement(mode, tables):
    """(row id, SNR in dB in 3 kHz) of the bundle's 110D table for this mode: the line with one fixed path where the
    mode has one, else its line with the lowest SNR. The table states long or very long interleavers only (none for
    4800 bps serial); the other interleavers of a rate take the same line."""
    kind, n, best = receiver(mode), split(mode)[0], None
    for row in json.loads((Path(tables) / "110D.json").read_text())["rows"]:
        family = "appc" if "-C-" in row["id"] else "appd" if "-D-" in row["id"] else "none" if "-F-" in row["id"] else "serial"
        value = (row.get("waveform") or {}).get("wid") if family == "appd" else row["rate_bps"]
        if family != kind or value != n or row["kind"] != "ber" or row["channel"].get("freq_offset_hz"):
            continue
        key = (len(row["channel"]["path_delays_ms"]) > 1, row["snr_db"])
        if best is None or key < best[0]:
            best = key, row["id"]
    return best[1], best[0][1]


def plan(mode, seed):
    """The task's two segments: {name: dict(known=[...], noisy, chseed)}. Every seed follows from mode and task seed."""
    base = 100000 * seed + 10 * MODES.index(mode)
    count = bps(mode) * data_s(mode) // 8
    return {name: dict(noisy=noisy, chseed=base + 5,
                       known=[dict(generator="conformance", seed=base + first + b, bytes=count) for b in (0, 1)])
            for name, noisy, first in (("clean", False, 1), ("noisy", True, 3))}

#!/usr/bin/env python3
"""How long a segment one node can decode, and what a task needs. One table, used by cut.py and pack.py.

    python3 -I limits.py        prints the table

"measured" means: the receiver's memory was measured at the Pi 4 limit itself, on GitHub's hosted arm64 runners with
synthetic signals (README.md, Limits). NO Pi 4 and no x86 host of the cluster has run it. "estimated" means: carried on
in a straight line from shorter signals.
"""
import math, re

RATE = 48000                       # samples per second, 16-bit mono
MIB = 1 << 20
WAV_MIB_MIN = 60 * RATE * 2 / MIB  # 5.5 MiB a minute

# Class: (Pi 4 longest, minutes; receiver memory there, MiB; for longer ones on x86 a line above every measured point,
# MiB at length 0 and per minute; processor seconds per second of signal on hosted arm64 and x86; basis).
TABLE = {
    "75 bps":                  (2,  305, 170, 112, 0.09, 0.08, "measured"),
    "150 bps":                 (2,  120, 5,   73,  0.28, 0.31, "measured"),
    "300 to 2400 bps, long":   (17, 216, 12,  13,  0.28, 0.31, "measured"),
    "300 to 2400 bps, short":  (4,  232, 5,   73,  0.28, 0.31, "measured"),
    "4800 bps":                (4,  232, 5,   73,  0.40, 0.34, "estimated"),
    "App C":                   (8,  302, 22,  35,  0.33, 0.31, "estimated"),
    "App D":                   (27, 116, 116, 0,   0.12, 0.15, "measured"),
}
SLOWER = 8                 # a cluster node against the hosted runner: an assumption (receiver-timing/README.md, Limits)
HOUR = 3600                # no task may be projected to run longer (workloads/README.md)
X86_FILE = 128 * MIB       # one file in an x86 bundle (provision/x86_stage.py FILE_MAX)
FEEDER_MIB = 45            # the Python that feeds the receiver (decode_task.py, measured: 32 to 40)

APPC = (3200, 4800, 6400, 8000, 9600, 12800)


def class_of(receiver, mode):
    """The table's row for a receiver and mode. A mode of None takes the receiver's worst row."""
    if receiver not in ("serial", "appc", "appd"):
        raise ValueError(f"receiver {receiver!r} is not serial, appc or appd")
    if mode is None:
        return {"serial": "75 bps", "appc": "App C", "appd": "App D"}[receiver]
    m = re.fullmatch(r"(D?)(\d{1,5})(US|VS|VL|[USML])", mode) if type(mode) is str else None
    n = int(m[2]) if m and bool(m[1]) == (receiver == "appd") else None
    if receiver == "serial" and m and m[3] in "SL":
        if n in (75, 150, 4800):
            return f"{n} bps"
        if n in (300, 600, 1200, 2400):
            return "300 to 2400 bps, " + dict(S="short", L="long")[m[3]]
    if receiver == "appc" and n in APPC and m[3] != "U":
        return "App C"
    if receiver == "appd" and n is not None and n <= 13 and m[3] in tuple("USML") and (n, m[3]) != (0, "U"):
        return "App D"
    raise ValueError(f"mode {mode!r} is not one of receiver {receiver}")


def longest_s(node, cls):
    """The longest segment of one task, seconds."""
    if node == "arm64":                      # a task's private input is at most 128 MiB (general_job.INPUT_BYTES)
        return min(TABLE[cls][0] * 60, (X86_FILE - 4096) / (2 * RATE))
    # On x86 memory never ends it first: one bundle file does, or the hour.
    return min((X86_FILE - 44) / (2 * RATE), HOUR / (SLOWER * TABLE[cls][5]))


def receiver_mib(node, cls, seconds):
    return TABLE[cls][1] if node == "arm64" else TABLE[cls][2] + TABLE[cls][3] * seconds / 60


def task_mib(node, cls, seconds):
    """Resident memory of a whole task. The WAV is read in pieces and not copied."""
    return receiver_mib(node, cls, seconds) + FEEDER_MIB


def space_mib(node, cls, seconds):
    """Address space of the receiver, which the workers cap at peak_ram_mib + 256. Above every measured point."""
    return 1.25 * receiver_mib(node, cls, seconds) + 275


def projected_s(node, cls, seconds):
    return SLOWER * TABLE[cls][4 if node == "arm64" else 5] * seconds + 60


def up(x, step):
    return int(math.ceil(x / step - 1e-9)) * step


def main():
    print(f"{'class':24}{'Pi 4, min':>10}{'MiB there':>10}{'x86, min':>10}{'x86 MiB/min':>12}  Pi 4 basis")
    for cls, row in TABLE.items():
        print(f"{cls:24}{longest_s('arm64', cls) / 60:>10.1f}{row[1]:>10}{longest_s('x86', cls) / 60:>10.1f}{row[3]:>12}  {row[6]}")


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""How long a segment one node can decode, and what a task needs. One table, used by cut.py and pack.py.

    python3 -I limits.py        prints the table

"measured" means: memory and processor time of that receiver were measured on GitHub's hosted runners, at 120 s and
296 s of synthetic signal (../../receiver-timing), and carried on in a straight line. NO Pi 4 and no x86 host of the
cluster has run it. "estimated" means: that rate was never run; it takes the figures of its neighbour, the worse one
where there are two.
"""
import math, re

RATE = 48000                       # samples per second, 16-bit mono
MIB = 1 << 20
WAV_MIB_MIN = 60 * RATE * 2 / MIB  # 5.5 MiB a minute

# Class: (Pi 4 longest, minutes; receiver memory at length 0 and per minute, MiB; processor seconds per second of
# signal on hosted arm64 and x86; basis). The memory at length 0 makes the line meet the peak measured at 296 s.
TABLE = {
    "75 bps":            (2,  67, 112, 0.09, 0.08, "measured"),
    "150 bps":           (2,  67, 112, 0.28, 0.31, "estimated"),
    "300 and 2400 bps":  (17, 14, 11,  0.28, 0.31, "measured"),
    "600 and 1200 bps":  (17, 14, 11,  0.28, 0.31, "estimated"),
    "4800 bps":          (6,  14, 48,  0.40, 0.34, "measured"),
    "App C 3200 to 9600, measured rates": (8, 41, 31, 0.33, 0.31, "measured"),
    "App C, other rates":                 (8, 41, 31, 0.33, 0.31, "estimated"),
    "App D WID 0, 7, 10, 13":             (27, 97, 0, 0.12, 0.15, "measured"),
    "App D, other WIDs":                  (27, 97, 0, 0.12, 0.15, "estimated"),
}
SLOWER = 8                 # a cluster node against the hosted runner: an assumption (receiver-timing/README.md, Limits)
HOUR = 3600                # no task may be projected to run longer (workloads/README.md)
X86_FILE = 128 * MIB       # one file in an x86 bundle (provision/x86_stage.py FILE_MAX)
FEEDER_MIB = 70            # the Python that feeds the receiver

SERIAL = {75: "75 bps", 150: "150 bps", 300: "300 and 2400 bps", 600: "600 and 1200 bps", 1200: "600 and 1200 bps",
          2400: "300 and 2400 bps", 4800: "4800 bps"}
APPC = {3200: 1, 4800: 0, 6400: 1, 8000: 0, 9600: 1, 12800: 0}       # 1: measured
APPD_MEASURED = (0, 7, 10, 13)


def class_of(receiver, mode):
    """The table's row for a receiver and mode. A mode of None takes the receiver's worst row."""
    if receiver not in ("serial", "appc", "appd"):
        raise ValueError(f"receiver {receiver!r} is not serial, appc or appd")
    if mode is None:
        return {"serial": "75 bps", "appc": "App C, other rates", "appd": "App D, other WIDs"}[receiver]
    m = re.fullmatch(r"(D?)(\d{1,5})[A-Z]{1,2}", mode) if type(mode) is str else None
    n = int(m[2]) if m and bool(m[1]) == (receiver == "appd") else None
    if receiver == "serial" and n in SERIAL:
        return SERIAL[n]
    if receiver == "appc" and n in APPC:
        return "App C 3200 to 9600, measured rates" if APPC[n] else "App C, other rates"
    if receiver == "appd" and n is not None and n <= 13:
        return "App D WID 0, 7, 10, 13" if n in APPD_MEASURED else "App D, other WIDs"
    raise ValueError(f"mode {mode!r} is not one of receiver {receiver}")


def longest_s(node, cls):
    """The longest segment of one task, seconds."""
    pi_min, _, _, _, cpu, _ = TABLE[cls]
    if node == "arm64":
        return pi_min * 60
    # On x86 memory never ends it first: one bundle file does, or the hour.
    return min((X86_FILE - 44) / (2 * RATE), HOUR / (SLOWER * cpu))


def receiver_mib(cls, seconds):
    return TABLE[cls][1] + TABLE[cls][2] * seconds / 60


def task_mib(cls, seconds):
    """Resident memory of a whole task: receiver, feeder and the WAV read once."""
    return receiver_mib(cls, seconds) + FEEDER_MIB + WAV_MIB_MIN * seconds / 60


def projected_s(node, cls, seconds):
    return SLOWER * TABLE[cls][3 if node == "arm64" else 4] * seconds + 60


def up(x, step):
    return int(math.ceil(x / step - 1e-9)) * step


def main():
    print(f"{'class':36}{'Pi 4, min':>10}{'x86, min':>10}{'MiB at 0':>10}{'MiB/min':>9}  basis")
    for cls, row in TABLE.items():
        print(f"{cls:36}{row[0]:>10}{longest_s('x86', cls) / 60:>10.1f}{row[1]:>10}{row[2]:>9}  {row[5]}")


if __name__ == "__main__":
    main()

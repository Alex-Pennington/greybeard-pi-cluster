"""Pi power qualification shared by the worker, controller and protected LED play.

Use a boot-relative clock. A historical undervoltage bit stays set after the
rail recovers. Never clear or rewrite firmware flags in a measurement.
"""
import math
import re
import subprocess
import time

GOOD_SECONDS = 300
VOLTAGE_HISTORY = {"throttled=0x10000", "throttled=0x50000"}
VOLTAGE_EVENT = re.compile(
    r"^\[\s*(\d+\.\d+)\].*?\b(under.?voltage detected|voltage low|"
    r"under.?voltage condition|voltage normali[sz]ed|voltage normal)\b", re.I)


def voltage_history(text):
    last = {}
    drops = 0
    for line in text.splitlines():
        match = VOLTAGE_EVENT.search(line)
        if match:
            when = float(match[1])
            if match[2].lower().startswith("voltage normal"):
                last["restored"] = when
            else:
                drops += 1
                last["lost"] = when
    return dict(last, drops=drops)


def power_sample(flags):
    # journalctl short-monotonic timestamps use this boot's monotonic clock.
    power = dict(uptime=time.monotonic())
    if flags in VOLTAGE_HISTORY or flags in ("throttled=0x50005", "throttled=0x10001"):
        try:
            lines = subprocess.check_output(
                ["/usr/bin/journalctl", "-kb", "--quiet", "--no-pager", "-o",
                 "short-monotonic", "--grep=voltage"], text=True, timeout=4)
            power.update(voltage_history(lines))
        except (OSError, subprocess.SubprocessError):
            pass  # Missing evidence keeps a warning active.
    return power


def power_ok(row, returning=False):
    flags = row.get("flags")
    if flags == "throttled=0x0" and not returning:
        return True
    if flags != "throttled=0x0" and flags not in VOLTAGE_HISTORY:
        return False
    detail = row.get("power")
    if not isinstance(detail, dict):
        return False
    up = detail.get("uptime")
    if type(up) not in (float, int) or not math.isfinite(up) or up < GOOD_SECONDS:
        return False
    if flags == "throttled=0x0":
        return True
    lost, restored = detail.get("lost"), detail.get("restored")
    return (all(type(t) in (float, int) and math.isfinite(t) for t in (lost, restored))
            and 0 <= lost < restored and up - restored >= GOOD_SECONDS)


def power_tolerable(row):
    """Floor for an operator-tolerated board: under-voltage history only, never an active bit.

    Only the two under-voltage history readings in VOLTAGE_HISTORY qualify. Any active bit
    (0x1-0x8), soft temperature limit occurred (0x80000) and frequency capped (0x20000)
    stop work, tolerated or not. If this boot's kernel journal recorded a voltage event,
    the last one must be a restoration ("voltage normalised").
    """
    if row.get("flags") not in VOLTAGE_HISTORY:
        return False
    detail = row.get("power")
    if not isinstance(detail, dict):
        return False
    lost, restored = detail.get("lost"), detail.get("restored")
    finite = [t for t in (lost, restored) if t is not None]
    if not all(type(t) in (float, int) and math.isfinite(t) and t >= 0 for t in finite):
        return False
    if lost is None:
        # No drop recorded on this boot: only the firmware history bit remains. A drop
        # count without the time of the last drop is inconsistent evidence.
        return restored is None and not detail.get("drops")
    return restored is not None and lost < restored

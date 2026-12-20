"""Retain bounded per-sample evidence on the controller, never on a Pi's SD card."""
import fcntl
import json
import os
import re
import time

from inventory import atomic

IDENTITY = ("serial", "machine", "card")
METRICS = ("now", "boot", "flags", "power", "temp", "available", "swap", "synced", "carrier",
           "speed", "duplex", "counters", "cloud", "checkin", "free")


def alerts(flags):
    if not isinstance(flags, str) or not re.fullmatch("throttled=0x[0-9a-fA-F]{1,8}", flags):
        return ["unknown_telemetry"]
    mask = int(flags.split("=")[1], 16)
    labels = ("undervoltage", "frequency_cap", "throttling", "soft_temperature_limit")
    result = [prefix + label for offset, prefix in ((0, "active_"), (16, "historical_"))
              for index, label in enumerate(labels) if mask & (1 << (offset + index))]
    if mask & ~0xF000F:
        result.append("unknown_flag")
    return result


def observe(pool, name, row, source):
    if not re.fullmatch("gb-[0-9a-f]{12}", name) or source not in ("enrollment", "audit"):
        raise ValueError("Unrecognized health source")
    history = pool / "history"
    history.mkdir(mode=0o700, exist_ok=True)
    path = pool / "snapshots" / (name + ".json")
    with open(history / (name + ".jsonl"), "a", opener=private_append) as log:
        fcntl.flock(log, fcntl.LOCK_EX)
        previous = json.loads(path.read_bytes()) if path.exists() else {}
        if previous and any(row[k] != previous[k] for k in IDENTITY):
            raise ValueError("Hardware identity changed")
        if source == "audit":
            # Only the pinned registration path admits a new boot.
            if not previous or previous["boot"] != row["boot"]:
                return False
        if (previous and previous["boot"] == row["boot"] and "now" in row
                and previous.get("synced", "yes") == "yes"
                and previous.get("now", 0) > row["now"]):
            # A slow reply must not undo a more recent snapshot of this boot.
            return False
        record = {k: row.get(k) for k in METRICS}
        record.update(received=time.time(), source=source, alerts=alerts(row.get("flags")))
        log.write(json.dumps(record, allow_nan=False, separators=(",", ":")) + "\n")
        log.flush()
        atomic(path, json.dumps(row))
        return True


def private_append(path, flags):
    return os.open(path, flags | os.O_NOFOLLOW, 0o600)

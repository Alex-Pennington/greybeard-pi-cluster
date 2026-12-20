"""Exchange only fixed, pinned first-boot LED requests with the Ansible account."""
import json
import os
from pathlib import Path
import re
import tempfile
import time

from power_window import power_ok
from inventory import POOL, atomic, records

STATE = Path("/var/lib/greybeard-admin")


def read(path):
    try:
        return json.loads(path.read_bytes())
    except FileNotFoundError:
        return {}


def display_mode(row, prior):
    if prior:
        return "flash"
    if power_ok(row):
        return "off"
    flags = row.get("flags", "")
    if not re.fullmatch(r"throttled=0x[0-9a-fA-F]+", flags):
        return "on"
    mask = int(flags.split("=")[1], 16)
    if mask & 0x50005:
        return "flash"
    return "on" if mask else "off"


def confirmed(rec, row):
    proof = read(STATE / "verified" / (rec["name"] + ".json"))
    if (proof.get("uid") == 0 and proof.get("verified") is True and
            all(row.get(k) and row[k] == proof.get(k) for k in ("boot", "serial", "card"))
            and rec.get("digest") == proof.get("digest")
            and rec.get("address") == proof.get("address")):
        return proof
    return {}


def requested(rec, row):
    name = rec["name"]
    return dict(**{key: rec[key] for key in ("name", "address", "mac", "ssh", "digest")},
                **{key: row[key] for key in ("boot", "serial", "card")},
                mode=display_mode(row, (POOL / "power-hold" / name).exists()))


def send():
    if not (POOL / "admin.json").is_file():
        return
    for rec in records(POOL / "enrolled"):
        name = rec["name"]
        fn = name + ".json"
        row = read(POOL / "snapshots" / fn)
        seen = read(POOL / "seen" / fn)
        if (not row or row.get("boot") != seen.get("boot") or
                time.time() - seen.get("checked_in", 0) > 450):
            continue
        proof = confirmed(rec, row)
        # A newer adverse LED reading can catch a dip after a healthy probe.
        # An old warning must not recreate a successfully retested hold.
        if display_mode(row, False) == "flash" or (
                proof.get("mode") == "flash" and not power_ok(proof)
                and proof.get("utc", float("inf")) >= row.get("now", 0)):
            hold = POOL / "power-hold" / name
            from tolerance import record, tolerated
            if tolerated(name):
                record(name, row, "indicator")  # Logged; a marked board is not held for power.
            elif not hold.exists():
                hold.parent.mkdir(exist_ok=True, mode=0o700)
                atomic(hold, "Power warning requiring inspection\n")
        req = requested(rec, row)
        if proof.get("mode") == req["mode"]:
            continue
        target = STATE / "incoming" / fn
        if target.exists() and read(target) == req and time.time()-target.stat().st_mtime < 90:
            continue
        with tempfile.NamedTemporaryFile(dir=target.parent, delete=False, mode="w") as out:
            json.dump(req, out)
            os.fchmod(out.fileno(), 0o640)
        os.replace(out.name, target)


def release_markers(name, row):
    """Only the power hold and its exact inherited drain may be archived."""
    power, drain = POOL/"power-hold"/name, POOL/"drain"/name
    if not power.is_file():
        return []
    reason = power.read_text()
    if reason == "Prior firmware warning retained across reimaging\n":
        old = POOL/"previous-commission"
        past = read(old/"snapshots"/(name+".json"))
        if (display_mode(past, False) != "flash" or past.get("serial") != row["serial"]
                or (old/"drain"/name).exists() or not past.get("boot") or past["boot"] == row["boot"]):
            return []
        if drain.is_file() and drain.read_text() == "Previous power or maintenance hold. Retest after inspection.\n":
            return [drain, power]
    elif reason != "Power warning requiring inspection\n":
        return []
    if drain.exists():
        return []
    return [power]

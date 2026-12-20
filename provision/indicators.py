"""Exchange only fixed, pinned first-boot LED requests with the Ansible account."""
import json
import os
from pathlib import Path
import re
import tempfile
import time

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
        # A retained warning makes even a clean boot flash until inspection.
        if display_mode(row, False) == "flash" or (
                proof.get("mode") == "flash" and proof.get("flags") != "throttled=0x0"):
            hold = POOL / "power-hold" / name
            if not hold.exists():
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

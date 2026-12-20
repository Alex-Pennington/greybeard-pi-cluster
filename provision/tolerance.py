"""Operator power tolerance for named boards. Never applies to swap or temperature.

An empty, operator-created file local/controller/power-tolerate/BOARD lets that
board be scheduled despite historical or recurring under-voltage. Active firmware
conditions still stop it (power_window.power_tolerable). Every tolerated power
event is appended to local/controller/power-tolerate-events/BOARD.jsonl by a
write path (dispatch, admission, indicators). admit() and the status and viewer
reads never write.
"""
import json
import re
import time

from inventory import POOL
from power_window import power_ok, power_tolerable

LABEL = re.compile(r"gb-[a-f0-9]{12}")


def tolerated(name):
    marker = POOL / "power-tolerate" / name
    return bool(LABEL.fullmatch(name)) and marker.is_file() and not marker.is_symlink()


def marked():
    folder = POOL / "power-tolerate"
    return frozenset(p.name for p in folder.glob("*") if tolerated(p.name)) if folder.is_dir() else frozenset()


def record(name, row, where):
    folder = POOL / "power-tolerate-events"
    folder.mkdir(mode=0o700, exist_ok=True)
    entry = dict(boot=row.get("boot"), flags=row.get("flags"), where=where)
    log = folder / (name + ".jsonl")
    if log.is_file():
        lines = log.read_text().splitlines()
        if lines and {k: json.loads(lines[-1]).get(k) for k in entry} == entry:
            return
    with log.open("a") as out:
        out.write(json.dumps(dict(entry, utc=time.time(), power=row.get("power")), sort_keys=True) + "\n")


def admit(name, row, returning=False):
    """power_ok, or for a marked board the active-condition floor. Read-only."""
    return power_ok(row, returning) or (tolerated(name) and power_tolerable(row))


def by_tolerance(name, row):
    """Admitted only because the board is marked, not on its own power evidence."""
    return not power_ok(row) and tolerated(name) and power_tolerable(row)


def note(state, where):
    """Record each ready board that a write path is about to use only by tolerance."""
    for name, (status, row) in state.items():
        if status == "ready" and by_tolerance(name, row):
            record(name, row, where)

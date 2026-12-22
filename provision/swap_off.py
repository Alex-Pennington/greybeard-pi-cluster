"""./fleet maintain BOARD|all swap-status | swap-off | swap-on.

Turn swap off (or back on) on idle boards through the protected root play, several at once, and report
what still swaps. A second run skips boards already done. No reboot: a board held only for swap returns
through the ordinary health check once its next snapshot shows none. No hold is released here.
"""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import re
import subprocess

from inventory import POOL, atomic
import maintenance_cli as cli
import manage

FORKS = 16
TIMEOUT = 300   # Seconds one board's root play may take.
INSTALLED = Path("/opt/greybeard-admin")
FILES = ("maintenance.yml", "run_maintenance.py", "swap_control.py")


def installed():
    """Refuse before any drain when the protected copy is not this checkout's."""
    for name in FILES:
        try:
            same = (INSTALLED / name).read_bytes() == (manage.HERE / name).read_bytes()
        except OSError:
            same = False
        if not same:
            raise SystemExit("The protected copy of " + name + " under " + str(INSTALLED) +
                             " differs from this checkout. Install it first (MANAGEMENT.md, \"No swap\").")


def probe(names):
    """{name: ('off' | 'on' | 'unkept' | 'unreachable', carries our settings)}, read live, unprivileged."""
    folder = manage.new_dir("swap-check")
    ok = manage.play("swap_check", names, folder)
    result = dict.fromkeys(names, ("unreachable", False))
    for name in ok:
        row = manage.read(folder / (name + ".json"))
        if row:
            kind = "on" if row["active"] or row["total_kib"] else "off" if row["kept_off"] else "unkept"
            result[name] = kind, row["ours"]
    return result


def blocker(name, record, status, row, drains):
    """Why this board is not an idle board this operation may touch, or None."""
    from indicators import confirmed
    drain = POOL / "drain" / name
    if status == "offline":
        return "offline"
    if (POOL / "power-hold" / name).exists():
        return "power hold"
    if drain.exists() and drain.read_text() not in drains:
        return "drained by another hold"
    if confirmed(record, row).get("mode") != "off":
        return "no administrative proof with the PWR LED off for this boot"
    temp = str(row.get("temp", ""))
    if not temp.isdigit() or not 0 < int(temp) < 75000:
        return "temperature"
    if row.get("worker") == "active":
        return "standalone queue running"
    request = cli.unfinished_wave(name)
    if request:
        return "in an unfinished wave of request " + request
    return None


def apply_one(name, operation):
    """One board's protected root play. None on success, else (reason, unchanged)."""
    folder = manage.new_dir("maintenance")
    argv = ["sudo", "-n", "systemd-run", "--collect", "--quiet", "--wait", "--pipe",
            "--uid=greybeard-admin", "--gid=greybeard-admin", "-p", "NoNewPrivileges=yes",
            "-p", "RuntimeMaxSec=%d" % TIMEOUT,
            "-p", "LoadCredential=maintenance:/etc/greybeard-admin/maintenance",
            "/usr/bin/python3", "-I", "-B", str(INSTALLED / "run_maintenance.py"), name, operation]
    with (folder / "log").open("wb") as log:
        proc = subprocess.run(argv, stdout=log, stderr=log, stdin=subprocess.DEVNULL)
    atomic(POOL / "latest-maintenance", str(folder))
    logged = (folder / "log").read_text(errors="replace")
    recap = next((v for v in reversed(logged.splitlines())
                  if v.startswith(name + " ") and "changed=" in v), "")
    if not proc.returncode and re.search(r"unreachable=0\s+failed=0", recap):
        return None
    refused = re.search(r'SWAP-REFUSED: ([^"\\\n]+)', logged)
    if refused:
        return refused[1], True
    failed = re.search(r'SWAP-FAILED: ([^"\\\n]+)', logged)
    return (failed[1] if failed else "play failed, private log " + str(folder / "log")), False


def report(seen):
    for kind, label in (("off", "off and kept off"), ("on", "SWAP ACTIVE"),
                        ("unkept", "off now, would return after a reboot"), ("unreachable", "not reached")):
        names = sorted(n for n, v in seen.items() if v[0] == kind)
        print("%s: %d" % (label, len(names)))
        if kind != "off":
            for name in names:
                print("  " + name)


def record(name, row, operation):
    """Note the boot on which this board's swap was turned off, for swap_recovery: a snapshot of that boot
    that still shows swap in use is older than the change. swap-on removes the note."""
    note = POOL / "swap-kept-off" / name
    if operation == "swap-off":
        note.parent.mkdir(mode=0o700, exist_ok=True)
        atomic(note, str(row.get("boot")))
    else:
        note.unlink(missing_ok=True)


def selected(target):
    db = manage.roster()
    names = sorted(db) if target == "all" else [n for n, r in db.items() if target in (n, r["address"])]
    if target != "all" and len(names) != 1:
        raise SystemExit("Expected one enrolled name or address, or all.")
    return db, names


def run(args):
    operation = args.operation
    if operation == "swap-status":      # Read-only: no lock, so it answers while a wave runs.
        report(probe(selected(args.target)[1]))
        return
    with manage.exclusive("configure"), manage.exclusive("workload"):
        fleet = args.target == "all"
        db, names = selected(args.target)
        installed()
        seen = probe(names)
        members = manage.state()
        # A board this operation drained and failed on is retried. A single board may also carry the
        # operator's own maintenance drain, which stays.
        drains = (cli.SWAPOFF,) if fleet else cli.CREATED
        done, left, todo = [], {}, []
        for name in names:
            drain = POOL / "drain" / name
            kind, ours = seen[name]
            if kind == "unreachable":
                left[name] = "unreachable"
            elif kind == "off" if operation == "swap-off" else not ours:
                done.append(name)
                record(name, members[name][1], operation)
                if drain.exists() and drain.read_text() == cli.SWAPOFF:
                    drain.unlink()
            else:
                why = blocker(name, db[name], *members[name], drains)
                if why:
                    left[name] = why
                else:
                    todo.append(name)
        created = set()
        for name in todo:
            drain = POOL / "drain" / name
            if not drain.exists():
                drain.parent.mkdir(mode=0o700, exist_ok=True)
                atomic(drain, cli.SWAPOFF)
                created.add(name)
        changed = []
        with ThreadPoolExecutor(FORKS) as pool:
            for name, result in zip(todo, pool.map(lambda n: apply_one(n, operation), todo)):
                drain = POOL / "drain" / name
                ours = drain.exists() and drain.read_text() == cli.SWAPOFF
                if result is None:
                    changed.append(name)
                    record(name, members[name][1], operation)
                else:
                    reason, unchanged = result
                    left[name] = reason
                    # A refusal changed nothing: undo only the drain made just now. Any other failure
                    # keeps the board drained until a rerun succeeds or `release` passes.
                    if not (unchanged and name in created):
                        continue
                if ours:
                    drain.unlink()
    print("%s: %d done, %d already done, %d left out" % (operation, len(changed), len(done), len(left)))
    for name in sorted(left):
        print("  %s: %s" % (name, left[name]))
    if operation == "swap-on" and changed:
        print("Swap returns at each board's next reboot.")
    if left and not fleet:
        raise SystemExit(1)

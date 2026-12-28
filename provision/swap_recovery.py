"""Run the reviewed swap-only recovery by itself (issue #9, MANAGEMENT.md "Automatic swap recovery").

A board that swapped stays held until it is rebooted, and nothing here changes that: the zero-swap rule
is untouched. This only runs, for one idle board at a time, the two commands an operator would run:
`./fleet maintain BOARD clear-swap` and, later, `./fleet maintain BOARD release`. Both are
maintenance_cli.locked(), with every check of its own: held for swap and nothing else, no power hold, no
other drain, no unreconciled wave on the board, a health check, the current role and admission controls,
and a drain that stays when anything fails.

They are separate steps, several manager passes apart. The administrative proof for the new boot arrives
on its own, after the board is back, so release is not tried until it is there. The reboot runs in its own
thread with no lock held (the drain keeps the board out of everything), and nothing here ever waits.

At most DAILY_LIMIT reboots per board in 24 hours. A board that is not releasable RETURN_SECONDS after its
reboot began stays drained for the operator, with the reason logged. BREAKER boards given up in 24 hours
stop all recovery. local/controller/swap-recovery-off (any file) turns it off. Every decision is appended,
with its reason, to local/controller/swap-recovery.jsonl; the state is in swap-recovery.json.
"""
import argparse
import json
import threading
import time

from inventory import POOL, atomic

DAILY_LIMIT = 2             # Reboots per board in 24 hours.
DAY = 86400
RELEASE_TRIES = 5           # Releases tried before the board is left drained for the operator.
RETURN_SECONDS = 1800       # A rebooted board not releasable after this is given up.
BREAKER = 3                 # Boards given up in 24 hours stop further recovery: something else is wrong.
REBOOT = None               # The thread of the reboot in progress, if this process started one.


def read():
    try:
        data = json.loads((POOL / "swap-recovery.json").read_bytes())
    except (OSError, ValueError):
        data = {}
    return dict(boards=data.get("boards", {}), pending=data.get("pending"), given_up=data.get("given_up", []))


def save(data):
    atomic(POOL / "swap-recovery.json", json.dumps(data, sort_keys=True))


def log(event, **more):
    line = json.dumps(dict(utc=time.time(), event=event, **more), sort_keys=True)
    with (POOL / "swap-recovery.jsonl").open("a") as out:
        out.write(line + "\n")
    print("Swap recovery", line, flush=True)


def why_not(error):
    return "%s: %s" % (type(error).__name__, str(error)[:200])


def operation(name, what, held, detach=False):
    """maintenance_cli.locked for one board. Its refusals are SystemExit."""
    import maintenance_cli
    return maintenance_cli.locked(argparse.Namespace(target=name, operation=what, packages=[]),
                                  held=held, detach=detach)


def reboot(name, run):
    """The reboot, with no lock held. A failure keeps the drain; the release step gives the board up."""
    try:
        run()
        log("rebooted", board=name)
    except (SystemExit, Exception) as error:    # noqa: BLE001
        log("clear-swap failed", board=name, reason=why_not(error))


def turned_off(name, row):
    """swap-off has turned this board's swap off on this boot: the swap its snapshot shows is stale."""
    try:
        return (POOL / "swap-kept-off" / name).read_text() == str(row.get("boot"))
    except OSError:
        return False


def candidate(members, data, now):
    """The held board to recover next, with its swap: only swap holds it, it is in no unchecked wave and
    it is under its daily limit. The fewest recent recoveries first."""
    import maintenance_cli
    from manage import roster
    db, found = roster(), []
    for name, (status, row) in members.items():
        recent = [t for t in data["boards"].get(name, []) if now - t < DAY]
        if status != "held" or name not in db or len(recent) >= DAILY_LIMIT or turned_off(name, row):
            continue
        try:
            swap = maintenance_cli.swap_only(name, db[name], status, row)
        except SystemExit:
            continue
        if maintenance_cli.unfinished_wave(name):
            continue
        found.append((len(recent), name, swap, row))
    return min(found, key=lambda item: item[:2], default=None)


def give_up(data, pending, why, now):
    data["given_up"] = [t for t in data["given_up"] if now - t < DAY] + [now]
    data["pending"] = None
    log("given up", board=pending["board"], reason=why, note="stays drained for the operator")


def not_ready(pending, members):
    """None when the rebooted board can be released, else what it still lacks."""
    import maintenance_cli
    from indicators import confirmed
    from manage import roster
    name = pending["board"]
    if maintenance_cli.power_held_swap_drain(name):
        return None             # Release only hands the board to automatic power recovery.
    status, row = members.get(name, (None, {}))
    record = roster().get(name)
    if status != "drained" or not record:
        return "board is " + str(status)
    if row.get("boot") == pending["boot"]:
        return "not rebooted: the boot is unchanged"
    if confirmed(record, row).get("mode") != "off":
        return "no administrative proof for the new boot"
    return None


def release(data, members, held, now):
    """The second step, for the one board rebooted and not yet back in service."""
    import maintenance_cli
    pending = data["pending"]
    name = pending["board"]
    drain = POOL / "drain" / name
    if not drain.is_file() or drain.read_text() != maintenance_cli.SWAP:
        data["pending"] = None      # The operator released it, or replaced the drain with their own.
        log("handed over", board=name, reason="the swap drain is gone")
        return
    missing = not_ready(pending, members)
    if missing is None:
        try:
            operation(name, "release", held)
        except BlockingIOError:
            return                  # Someone else holds the lock: a later pass.
        except (SystemExit, Exception) as error:    # noqa: BLE001
            missing = why_not(error)
            pending["tries"] += 1
            log("release failed", board=name, reason=missing, tries=pending["tries"])
            if pending["tries"] >= RELEASE_TRIES:
                give_up(data, pending, missing, now)
            return
        data["pending"] = None
        log("released", board=name)
    elif now - pending["utc"] >= RETURN_SECONDS:
        give_up(data, pending, "%s after %d s" % (missing, RETURN_SECONDS), now)


def step(claim=lambda name: True, unclaim=lambda name: None, held=False):
    """The swap recovery's step, then the power restart's (power_restart.py). One board restarts at a time
    across both, and a swap recovery goes first. A fault in the power restart ends here."""
    swap_step(claim, unclaim, held)
    try:
        import power_restart
        power_restart.step(claim, unclaim, held)
    except (SystemExit, Exception) as error:    # noqa: BLE001
        from manage import report_fault
        report_fault("arm64", error)


def swap_step(claim, unclaim, held):
    """At most one action: the next part of the pending recovery, or the start of one on an idle board.
    claim() keeps a board the running request is using out of it, and keeps a chosen board out of that
    request's plans until its drain is written. held: the caller holds the workload lock. Never waits."""
    global REBOOT
    import maintenance_cli
    from manage import state
    if (POOL / "swap-recovery-off").exists() or (REBOOT is not None and REBOOT.is_alive()):
        return
    data, now = read(), time.time()
    members = state()
    if data["pending"]:
        name = data["pending"]["board"]
        if not claim(name):
            return
        try:
            release(data, members, held, now)
        finally:
            unclaim(name)
            save(data)
        return
    if len([t for t in data["given_up"] if now - t < DAY]) >= BREAKER:
        return
    import power_restart
    if power_restart.busy():
        return
    found = candidate(members, data, now)
    if not found:
        return
    recent, name, swap, row = found
    if not claim(name):
        return
    try:
        run, failed = None, None
        # The record is saved before the drain is written: a process killed in between leaves a pending
        # recovery, which ends in "handed over" or "given up", never a drain nobody knows about.
        before = list(data["boards"].get(name, []))
        data["boards"][name] = [t for t in before if now - t < DAY] + [now]
        data["pending"] = dict(board=name, boot=row.get("boot"), utc=now, tries=0)
        save(data)
        try:
            run = operation(name, "clear-swap", held, detach=True)
        except BlockingIOError:
            data["boards"][name], data["pending"] = before, None
            if not before:
                del data["boards"][name]
            save(data)
            return                  # Busy: nothing was done or counted.
        except (SystemExit, Exception) as error:    # noqa: BLE001
            failed = why_not(error)
        log("clear-swap", board=name, reason="held for swap alone on an idle board", swap_kib=swap,
            available_kib=row.get("available"), boot=row.get("boot"), recovery_today=recent + 1,
            limit=DAILY_LIMIT, refused=failed)
        drain = POOL / "drain" / name
        if not (drain.is_file() and drain.read_text() == maintenance_cli.SWAP):
            data["pending"] = None
        save(data)                  # The attempt counts against the limit whatever happens next.
        if run is not None:
            REBOOT = threading.Thread(target=reboot, args=(name, run), name="swap-reboot", daemon=True)
            REBOOT.start()
    finally:
        unclaim(name)

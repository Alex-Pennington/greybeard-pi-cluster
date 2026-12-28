"""Restart a board whose power hold can never end without one (MANAGEMENT.md "Automatic power restart").

The firmware keeps the history bit of a low voltage until the next boot. A board that has it, with no timed
drop in this boot's kernel log, can never show five good minutes, so its power hold stays for good. This runs
`./fleet maintain BOARD power-restart` for it, one board at a time: maintenance_cli.locked(), with every check
of its own. It writes no drain and never touches the power hold. The hold keeps the board out of service, and
the ordinary automatic power recovery (manage.apply, recovering) readmits it on the new boot.

Called from swap_recovery.step. Neither starts a restart while the other has one under way; a swap recovery
goes first. The reboot runs in its own thread with no lock held, and nothing here waits.

At most DAILY_LIMIT restarts per board in 24 hours. A board whose hold is not gone after RETURN_SECONDS of
watching stays held, with the reason logged, and BREAKER such boards in 24 hours stop all power restarts.
Only watched time counts: the passes that look at a restarted board also run its recovery, and none runs while
a request drains or the manager is down.
local/controller/power-restart-off (any file) turns it off. Every decision is appended, with its reason, to
local/controller/power-restart.jsonl; the state is in power-restart.json.
"""
import json
import threading
import time

from inventory import atomic
import swap_recovery as swap

DAILY_LIMIT = 2             # Restarts per board in 24 hours.
DAY = 86400
HOLD_AGE = 600              # A power hold younger than this waits: one failed journal read looks like no drop.
RETURN_SECONDS = 1800       # A restarted board still power-held after this much watched time is given up.
PASS_SECONDS = 120          # The most one pass adds to the watched time, however long since the one before.
CHECKIN_SECONDS = 450       # A failed play with the boot still unchanged this much later is given up.
BREAKER = 3                 # Different boards given up in 24 hours stop all power restarts: something is wrong.
REBOOT = None               # The thread of the restart in progress, if this process started one.
FAILED = None               # ((board, pending utc), reason) of the last restart thread that failed.


def read(pool=None):
    try:
        data = json.loads(((pool or swap.POOL) / "power-restart.json").read_bytes())
    except (OSError, ValueError):
        data = {}
    return dict(boards=data.get("boards", {}), pending=data.get("pending"), given_up=data.get("given_up", []),
                limited=data.get("limited", {}), uninstalled=data.get("uninstalled", False))


def save(data):
    atomic(swap.POOL / "power-restart.json", json.dumps(data, sort_keys=True))


def log(event, **more):
    line = json.dumps(dict(utc=time.time(), event=event, **more), sort_keys=True)
    with (swap.POOL / "power-restart.jsonl").open("a") as out:
        out.write(line + "\n")
    print("Power restart", line, flush=True)


def recent(times, now):
    return [t for t in times if now - t < DAY]


def stopped(given_up, now):
    """The breaker: BREAKER different boards given up in 24 hours."""
    return len({item["board"] for item in given_up if now - item["utc"] < DAY}) >= BREAKER


def standing(name, row, now, pool=None):
    """Read only, for the viewer: what the automatic restart will do for a board that only a restart clears.
    "restarting", "off", "stopped", "uninstalled", "limit", "refused" (power_stuck says no), "unknown" (too
    early in the boot to say) or "due"."""
    import maintenance_cli
    from manage import roster
    pool = pool or swap.POOL
    data = read(pool)
    if data["pending"] and data["pending"]["board"] == name:
        return "restarting"
    if (pool / "power-restart-off").exists():
        return "off"
    if stopped(data["given_up"], now):
        return "stopped"
    try:
        maintenance_cli.power_restart_installed()
    except SystemExit:
        return "uninstalled"
    if len(recent(data["boards"].get(name, []), now)) >= DAILY_LIMIT:
        return "limit"
    try:
        maintenance_cli.power_stuck(name, roster()[name], "held", row)
    except SystemExit as error:
        return "unknown" if str(error).startswith("No power reading") else "refused"
    return "due"


def busy():
    """A restart is under way, so the swap recovery starts none. A state that cannot be read is not busy."""
    if REBOOT is not None and REBOOT.is_alive():
        return True
    try:
        return bool(read()["pending"]) and not (swap.POOL / "power-restart-off").exists()
    except Exception:   # noqa: BLE001
        return False


def swap_busy():
    if swap.REBOOT is not None and swap.REBOOT.is_alive():
        return True
    return bool(swap.read()["pending"]) and not (swap.POOL / "swap-recovery-off").exists()


def restart(name, utc, run):
    """The restart, with no lock held. A failure keeps the power hold; a later pass gives the board up."""
    global FAILED
    try:
        run()
        log("restarted", board=name)
    except (SystemExit, Exception) as error:    # noqa: BLE001
        FAILED = (name, utc), swap.why_not(error)
        log("restart failed", board=name, reason=FAILED[1])


def follow(data, members, now):
    """Look at the one restarted board. The ordinary power recovery does the rest; nothing is done here."""
    pending = data["pending"]
    name = pending["board"]
    status, row = members.get(name, (None, {}))
    new_boot = row.get("boot") not in (None, "", pending["boot"])
    since = max(now - pending.get("last", now), 0)
    watched = pending["watched"] = pending.get("watched", 0) + min(since, PASS_SECONDS)
    pending["last"] = now
    if FAILED and FAILED[0] == (name, pending["utc"]):
        pending.setdefault("failed", dict(reason=FAILED[1], watched=watched))
    failed, why = pending.get("failed"), None
    if new_boot and not (swap.POOL / "power-hold" / name).exists():
        data["pending"] = None
        log("returned", board=name, boot=row["boot"])
    elif (failed and not new_boot and status not in (None, "offline")
            and watched - failed["watched"] >= CHECKIN_SECONDS):
        why = "the restart failed and the boot is unchanged: " + failed["reason"]
    elif watched >= RETURN_SECONDS:
        if status in (None, "offline"):
            why = "offline"
        elif not new_boot:
            why = "boot is unchanged"
        elif row.get("flags") != "throttled=0x0":
            why = "flags again on the new boot: " + str(row.get("flags"))
        else:
            why = "the power hold is still there"
        why += " after %d s watched" % RETURN_SECONDS
    if why:
        was = stopped(data["given_up"], now)
        data["pending"] = None
        data["given_up"] = [item for item in data["given_up"] if now - item["utc"] < DAY]
        data["given_up"].append(dict(board=name, utc=now))
        log("given up", board=name, reason=why, note="stays held")
        if not was and stopped(data["given_up"], now):
            log("stopped", reason="%d different boards did not return in 24 hours" % BREAKER)


def candidate(members, data, now):
    """The stuck board to restart next: it passes power-restart's own checks, its hold is old enough, it is
    under its daily limit, the protected copy can do it and it is in no unchecked wave. The fewest recent
    restarts first. The wave plans are read last, and only until one board passes."""
    import maintenance_cli
    from manage import roster
    db, found = roster(), []
    for name, (status, row) in members.items():
        if name not in db:
            continue
        try:
            maintenance_cli.power_stuck(name, db[name], status, row)
            age = now - (swap.POOL / "power-hold" / name).stat().st_mtime
        except (SystemExit, OSError):
            continue
        if age < HOLD_AGE:
            continue
        times = recent(data["boards"].get(name, []), now)
        if len(times) >= DAILY_LIMIT:
            if data["limited"].get(name) != max(times):
                data["limited"][name] = max(times)
                log("limit reached", board=name, limit=DAILY_LIMIT, note="stays held")
                save(data)
            continue
        found.append((len(times), name, row))
    if not found:
        return None
    try:
        maintenance_cli.power_restart_installed()
    except SystemExit as error:
        if not data["uninstalled"]:
            data["uninstalled"] = True
            log("not installed", reason=str(error))
            save(data)
        return None
    if data["uninstalled"]:
        data["uninstalled"] = False
        save(data)
    return next((item for item in sorted(found, key=lambda item: item[:2])
                 if not maintenance_cli.unfinished_wave(item[1])), None)


def step(claim=lambda name: True, unclaim=lambda name: None, held=False):
    """At most one action: look at the pending restart, or start one. claim() and unclaim() as in
    swap_recovery.step. held: the caller holds the workload lock. Never waits."""
    global REBOOT
    import maintenance_cli
    from manage import state
    data, now = read(), time.time()
    if data["pending"]:
        follow(data, state(), now)
        save(data)
        return
    if ((swap.POOL / "power-restart-off").exists() or (REBOOT is not None and REBOOT.is_alive())
            or swap_busy() or stopped(data["given_up"], now)):
        return
    found = candidate(state(), data, now)
    if not found:
        return
    count, name, row = found
    if not claim(name):
        return
    try:
        run, failed = None, None
        # Saved before the restart can begin: a process killed in between leaves a pending restart, which ends
        # in "returned" or "given up", never a reboot nobody counted.
        before = list(data["boards"].get(name, []))
        data["boards"][name] = recent(before, now) + [now]
        data["pending"] = dict(board=name, boot=row.get("boot"), utc=now, last=now, watched=0)
        save(data)
        try:
            run = swap.operation(name, "power-restart", held, detach=True)
        except BlockingIOError:
            data["boards"][name], data["pending"] = before, None
            if not before:
                del data["boards"][name]
            save(data)
            return                  # Busy: nothing was done or counted.
        except (SystemExit, Exception) as error:    # noqa: BLE001
            failed, data["pending"] = swap.why_not(error), None
        save(data)                  # The attempt counts against the limit whatever happens next.
        log("restart", board=name, reason="power hold that cannot end without a restart", flags=row.get("flags"),
            boot=row.get("boot"), restart_today=count + 1, limit=DAILY_LIMIT, refused=failed)
        if run is not None:
            REBOOT = threading.Thread(target=restart, args=(name, now, run), name="power-restart", daemon=True)
            REBOOT.start()
    finally:
        unclaim(name)

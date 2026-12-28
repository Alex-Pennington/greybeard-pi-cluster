"""Select one existing worker for a serialized Ansible maintenance action."""
import argparse
import contextlib
import functools
import os
import re
import subprocess
import sys
import time

from inventory import POOL, atomic
from manage import exclusive, new_dir, roster, state, when_free

OWN = "Ansible maintenance\n"
# A drain this route created for a swap-only hold. Release removes it like its own drain.
SWAP = "Ansible maintenance: swap-only hold drained for reboot\n"
# A drain swap_off.py holds while it changes a board. Success removes it; a failure keeps it.
SWAPOFF = "Ansible maintenance: changing swap\n"
# The kernel command line change and its reboot. A boot-time power warning must not strand the board.
CGROUP = "Ansible maintenance: memory controller change\n"
CREATED = (OWN, SWAP, SWAPOFF, CGROUP)
HANDED_OVER = (SWAP, SWAPOFF, CGROUP)


def inspected_holds(target, rec, status, row):
    """Accept only a named, physically inspected board on a clean boot."""
    from indicators import confirmed
    name = rec["name"]
    power = POOL/"power-hold"/name
    proof = confirmed(rec, row)
    clean = "throttled=0x0"
    if (target != name or status != "held" or not power.is_file()
            or row.get("flags") != clean or proof.get("flags") != clean or proof.get("mode") != "flash"):
        raise SystemExit("Require a named board with a power hold and a clean, verified boot.")
    from indicators import release_markers
    markers = release_markers(name, row)
    if not markers:
        raise SystemExit("Unrecognized or unrelated hold.")
    return markers


def swap_only(name, rec, status, row):
    """Accept only a held board whose sole failing manage.state() hold test is swap in use."""
    from indicators import confirmed
    from manage import power_ok, read, valid
    if status != "held":
        raise SystemExit("Not held (" + status + "). Use the ordinary maintenance operations.")
    if (POOL/"power-hold"/name).exists():
        raise SystemExit("Power hold in effect. Clear-swap never touches a power hold.")
    if (POOL/"drain"/name).exists():
        raise SystemExit("Drain already in effect.")
    swap = row.get("swap")
    if type(swap) is not int or swap <= 0:
        raise SystemExit("Not held for swap.")
    temp = row.get("temp", "")
    if (not power_ok(row) or not isinstance(temp, str) or not temp.isdigit()
            or not 0 < int(temp) < 75000 or row.get("available", 0) <= 131072):
        raise SystemExit("Held for power, temperature or memory, not only swap.")
    if confirmed(rec, row).get("mode") != "off":
        raise SystemExit("Incomplete administrative proof for this boot.")
    applied = read(POOL/"managed"/(name+".json"))
    # A receipt from an earlier released policy is enough: the board was admitted on this boot,
    # and release re-runs the current role and its admission controls on the new boot.
    if applied.get("boot") != row.get("boot") or not applied.get("smoke"):
        raise SystemExit("Not admitted on this boot, not only swap.")
    if not valid(rec, dict(row, swap=0), time.time()):
        raise SystemExit("Fails another admission field, not only swap.")
    return swap


def power_stuck(name, rec, status, row):
    """Accept only a held board whose power hold can never end without a reboot: the firmware keeps the
    history bit of an earlier low voltage, and this boot's kernel log has no drop to time the recovery from.
    Swap in use is allowed beside it: the same reboot clears both, and clear-swap refuses a power hold."""
    import math
    import tolerance
    from indicators import confirmed, release_markers
    from manage import valid
    from power_window import GOOD_SECONDS, VOLTAGE_HISTORY
    if status != "held":
        raise SystemExit("Not held (" + status + ").")
    if not (POOL/"power-hold"/name).is_file():
        raise SystemExit("No power hold. Power-restart is only for a power hold.")
    if (POOL/"drain"/name).exists():
        raise SystemExit("Drain already in effect. It would stop the automatic power recovery.")
    if tolerance.tolerated(name):
        raise SystemExit("Its power warning is tolerated by the operator. No restart is needed for it.")
    if not release_markers(name, row):
        raise SystemExit("Unrecognized or unrelated hold.")
    if row.get("flags") not in VOLTAGE_HISTORY:
        raise SystemExit("The flags are not those of an earlier low voltage alone. No restart during a dip.")
    detail = row.get("power")
    up = detail.get("uptime") if isinstance(detail, dict) else None
    if type(up) not in (int, float) or not math.isfinite(up) or up < GOOD_SECONDS:
        raise SystemExit("No power reading from %d seconds or more into this boot." % GOOD_SECONDS)
    lost = detail.get("lost")
    if type(lost) in (int, float) and 0 <= lost <= 2**31:
        raise SystemExit("This boot's log times a voltage drop: the automatic power recovery can qualify it.")
    if confirmed(rec, row).get("mode") != "flash":
        raise SystemExit("Incomplete administrative proof of the flashing indicator for this boot.")
    temp, swap = row.get("temp", ""), row.get("swap")
    if type(swap) is int and swap > 0:
        swap = 0
    if (not isinstance(temp, str) or not temp.isdigit() or not 0 < int(temp) < 75000
            or row.get("available", 0) <= 131072
            or not valid(rec, dict(row, flags="throttled=0x0", swap=swap), time.time())):
        raise SystemExit("Fails another admission field, not only the power history.")


def power_restart_installed():
    """Refuse before anything is done when the protected copy cannot run a power restart."""
    import swap_off
    from manage import HERE
    for name in ("maintenance.yml", "run_maintenance.py"):
        try:
            same = (swap_off.INSTALLED/name).read_bytes() == (HERE/name).read_bytes()
        except OSError:
            same = False
        if not same:
            raise SystemExit("The protected copy of " + name + " under " + str(swap_off.INSTALLED) +
                             " differs from this checkout. Install it first (MANAGEMENT.md, "
                             "\"Automatic power restart\").")


def unfinished_wave(name):
    """Name a running wave request whose recorded, unreconciled wave assigns this board.

    The matrix runner and the general runner (primary requests and soaks) record per-wave
    plans and a progress file, so they block only a board in an unchecked wave or in the
    wave being dispatched. A paused soak has no wave in flight: its cache was cleared when
    it yielded, so only an unchecked wave left by a controller restart still blocks.
    Any other running request blocks every board.
    """
    import json
    import matrix_job
    import spool
    for key in spool.ids():
        job = spool.get(key)
        if job["status"] != "running":
            continue
        general = job.get("runner") == "general"
        if not general and job["workload"] != matrix_job.WORKLOAD:
            return key  # Only the matrix and general runners record per-wave plans. Wait for others.
        # Same request folder spool.consume() resumes, and the wave numbering submit() writes.
        root = POOL/"jobs"/(key + "-" + str(job["attempts"]))
        progress = root/"progress"
        progress = json.loads(progress.read_bytes()) if progress.is_file() else {}
        paused = general and (root/"paused").is_file()
        current = ("wave-%04d" % (int(progress.get("wave", 0)) - 1)
                   if progress.get("assigned") and not paused else None)
        # The general runner also writes cleanup-*/plan folders; those are not waves.
        for plan in sorted(root.glob("wave-*/plan" if general else "*/plan")):
            assigned = json.loads(plan.read_bytes()).get("assignments", {})
            if name in assigned and (plan.parent.name == current or not (plan.parent/"checked").exists()):
                return key
    return None


def power_held_swap_drain(name):
    """Clear-swap's or the memory controller change's own drain on a board a later power warning has held.

    After such a reboot a boot-time under-voltage can write a power hold. Release
    refuses a power-held board and automatic power recovery skips a drained one, so
    neither would move. Only the exact drains in HANDED_OVER qualify; the power hold is never touched.
    """
    drain, power = POOL/"drain"/name, POOL/"power-hold"/name
    return (power.is_file() and drain.is_file() and not drain.is_symlink()
            and drain.read_text() in HANDED_OVER)


def hand_over_to_power_recovery(name):
    """Archive only that drain, record why, and leave the power hold to recovery."""
    import json
    folder = new_dir("maintenance")
    drain = POOL/"drain"/name
    atomic(folder/"swap-drain-handover", json.dumps(dict(
        board=name, utc=time.time(), drain=drain.read_text(), power_hold=(POOL/"power-hold"/name).read_text(),
        reason="power hold written after the drain; the power hold stays for automatic recovery")))
    drain.rename(folder/"drain")
    atomic(POOL/"latest-maintenance", str(folder))
    print("Removed this route's own drain. The power hold stays; automatic power recovery "
          "readmits the board after five minutes of good power and verified controls.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target")
    parser.add_argument("operation", choices=("probe", "refresh", "install", "upgrade",
                                              "restore-pv", "reboot", "release", "power-inspected",
                                              "clear-swap", "power-restart",
                                              "swap-status", "swap-off", "swap-on",
                                              "cgroup-memory-on", "cgroup-memory-off"))
    parser.add_argument("packages", nargs="*")
    args = parser.parse_args()
    if (bool(args.packages) != (args.operation in ("install", "upgrade")) or
            any(not re.fullmatch(r"[a-z0-9][a-z0-9+.-]+(?:=[A-Za-z0-9:.+~_-]+)?", p)
                for p in args.packages)):
        parser.error("Supply explicit package names only for install or upgrade")
    try:
        when_free(lambda: locked(args))
    except BlockingIOError:
        raise SystemExit("Controller busy: a workload or configuration run holds the lock. "
                         "Retry later.") from None


def locked(args, held=False, detach=False):
    """One operation under the configure and workload locks. held: the caller already holds the workload
    lock. detach (clear-swap and power-restart, for the manager's recoveries): make every check under the
    locks, then return the reboot as a call to make with neither held. clear-swap's drain, and for
    power-restart the power hold, keeps the board out of every plan and configuration run while it reboots."""
    if args.operation.startswith("swap-"):
        import swap_off     # One board or "all"; takes the same two locks.
        return swap_off.run(args)
    with exclusive("configure"), contextlib.nullcontext() if held else exclusive("workload"):
        db = roster()
        candidates = [n for n, r in db.items() if args.target in (n, r["address"])]
        if len(candidates) != 1:
            raise SystemExit("Expected one enrolled name or address.")
        name, = candidates
        hold = POOL/"drain"/name
        st, row = state()[name]
        own = OWN
        inspected = args.operation == "power-inspected"
        clear = args.operation == "clear-swap"
        if args.operation.startswith("cgroup-memory-"):
            own = CGROUP
        if args.operation == "power-restart":
            # No drain: it would stop the automatic power recovery. The power hold stays as it is.
            power_restart_installed()
            power_stuck(name, db[name], st, row)
            job = unfinished_wave(name)
            if job:
                raise SystemExit("Running request " + job + " may still use this board. Wait for its wave.")
            import json
            folder = new_dir("maintenance")
            atomic(folder/"power-restart", json.dumps(dict(
                boot=row["boot"], flags=row["flags"], power=row["power"], utc=time.time())))
            run = functools.partial(maintain, name, "power-restart", [], folder)
            return run if detach else run()
        if inspected:
            holds = inspected_holds(args.target, db[name], st, row)
        elif clear:
            swap = swap_only(name, db[name], st, row)
            job = unfinished_wave(name)
            if job:
                raise SystemExit("Running request " + job + " may still use this board. Wait for its wave.")
            own = SWAP
        elif args.operation == "release" and power_held_swap_drain(name):
            hand_over_to_power_recovery(name)
            return
        else:
            if hold.exists() and hold.read_text() not in CREATED:
                raise SystemExit("Other hold already in effect")
            if st not in ("ready", "drained") or (POOL/"power-hold"/name).exists():
                raise SystemExit("Worker unavailable or held")
        if inspected or args.operation == "release":
            from manage import audit, valid, read, policy, smoke_manifest, smoke_receipt, play
            from indicators import confirmed
            if not inspected and (not hold.exists() or confirmed(db[name], row).get("mode") != "off"):
                raise SystemExit("Incomplete administrative proof")
            _, ok = audit([name])
            if ok != [name]:
                raise SystemExit("Health check failed. Drain retained.")
            # Run the ordinary, exactly targeted role before removing this hold.
            import json
            folder = new_dir("return")
            before = row["boot"]
            manifest = smoke_manifest()
            version = policy()
            if inspected and read(POOL/"release").get("policy") != version:
                raise SystemExit("Unreleased worker policy. Hold retained.")
            changes = play("apply", [name], folder, ("-e", "smoke_digest=" + manifest["digest"]))
            if name not in changes or version != policy():
                raise SystemExit("Configuration failed. Drain retained.")
            smoke = smoke_receipt(folder/(name+".smoke"), name, before, manifest)
            if inspected:
                _, ok = audit([name])
                current, fresh = state()[name]
                if (ok != [name] or roster().get(name) != db[name]
                        or inspected_holds(args.target, db[name], current, fresh) != holds
                        or read(POOL/"release").get("policy") != version or policy() != version):
                    raise SystemExit("Power retest failed. Hold retained.")
            else:
                fresh = read(POOL/"snapshots"/(name+".json"))
                if confirmed(db[name], fresh).get("mode") != "off" or (POOL/"power-hold"/name).exists():
                    raise SystemExit("Administrative proof changed. Drain retained.")
            if fresh["boot"] != before or not valid(db[name], fresh, time.time()):
                raise SystemExit("Board changed. Drain retained.")
            atomic(POOL/"managed"/(name+".json"), json.dumps(dict(
                boot=before, policy=version, utc=time.time(), changed=changes[name],
                smoke=smoke, evidence=str(folder))))
            if inspected:
                # The power hold moves last. Admission still requires a fresh PWR-off receipt.
                for marker in holds:
                    marker.rename(folder/marker.parent.name)
                print("Power retest passed. Awaiting Ansible PWR-off confirmation.")
            else:
                hold.unlink()
                print("Validated one board and released its maintenance hold.")
            return
        if not hold.exists():
            atomic(hold, own)
        folder = new_dir("maintenance")
        operation = "reboot" if clear else args.operation
        if clear:
            import json
            atomic(folder/"clear-swap", json.dumps(dict(
                drain_created=True, boot=row["boot"], swap_kib=swap,
                available_kib=row["available"], utc=time.time())))
        run = functools.partial(maintain, name, operation, args.packages, folder)
        if not detach:
            return run()
    return run


REBOOT_TIMEOUT = 1800    # A reboot that has not returned by then is left drained for the operator.


def maintain(name, operation, packages, folder, limit=None):
    """limit: seconds after which systemd itself ends the play. The operator's route sets none."""
    args_list = ["sudo", "-n", "systemd-run", "--collect", "--quiet", "--wait", "--pipe",
                 "--uid=greybeard-admin", "--gid=greybeard-admin", "-p", "NoNewPrivileges=yes",
                 *(["-p", "RuntimeMaxSec=%d" % limit] if limit else []),
                 "-p", "LoadCredential=maintenance:/etc/greybeard-admin/maintenance",
                 "/usr/bin/python3", "-I", "-B", "/opt/greybeard-admin/run_maintenance.py",
                 name, operation, *packages]
    restart = operation == "power-restart"
    kept = "The board stays held." if restart else "Drain retained."
    with (folder/"log").open("wb") as log:
        try:
            proc = subprocess.run(args_list, stdout=log, stderr=log, stdin=subprocess.DEVNULL,
                                  start_new_session=True,   # Ctrl-C must not drop the locks under a root play.
                                  timeout=REBOOT_TIMEOUT if restart or operation == "reboot" else None)
        except subprocess.TimeoutExpired:
            raise SystemExit("Maintenance timed out. Private log saved. " + kept) from None
    atomic(POOL/"latest-maintenance", str(folder))
    lines = (folder/"log").read_text(errors="replace").splitlines()
    recap = next((v for v in reversed(lines) if v.startswith(name+" ") and "changed=" in v), "")
    if proc.returncode or not recap or not re.search(r"unreachable=0\s+failed=0", recap):
        raise SystemExit("Maintenance failed. Private log saved. " + kept)
    print("Ansible", operation, "passed.", " ".join(recap.split()[2:]),
          "The power hold stays until five minutes of good power." if restart else
          "Worker stays drained until release.")


if __name__ == "__main__":
    os.umask(0o077)
    main()

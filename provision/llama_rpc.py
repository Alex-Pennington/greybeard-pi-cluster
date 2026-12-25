"""./fleet llama-rpc status | start | stop | plan | prepare | watch | pick: an opt-in llama.cpp RPC window on
healthy Pi boards.

A window is a maintenance state, not a workload: no request, no receipt, no soak. start needs the
operator's hold on Pi dispatch (./fleet drain-pi), drains each chosen board with its own marker and starts
the pinned server through the protected root play. stop ends every server, restores each board, checks it
and removes only the drains start wrote. prepare enables the memory controller on boards that lack it, watch
samples an open window and pick names the boards start would take. plan prints the coordinator's command line; nothing here ever
connects to the coordinator, which is the development Pi or the management host and never a worker.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor, wait
import contextlib
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import time

import indicators
from inventory import POOL, atomic
import llama_rpc_control as control
import llama_rpc_plan as planner
import maintenance_cli as cli
import manage
import swap_off
import tolerance

MARK = "Ansible maintenance: llama-rpc window\n"
FOLDER = "llama-rpc"
PILOT = 4                           # Boards a window may take without --beyond-pilot.
MOST = 80                           # Every board. Only an expert plan can use more than 15 (llama_rpc_plan.py).
GROUP_MOST = 8                      # Boards prepare reboots together.
PREPARE_FILES = ("maintenance.yml", "run_maintenance.py", "cgroup_control.py")
PREPARED_TEMP_MAX = 65000
PROOF_WAIT, PROOF_POLL = 900, 10    # Seconds for the PWR-off proof of a new boot.
REBOOT_MOST = 900                   # Seconds of one reboot play. Ansible waits up to 300 for each of its two checks.
SECOND_LOOK = 20                    # Seconds before a rebooted board that did not answer is asked once more.
SAMPLE_MOST = 60                    # Seconds one sample may take. A board without a report by then is missed.
FAULT_GRACE = 15                    # Seconds the other boards still get once one has reported a fault.
FORKS = 16
TIMEOUT = 300
INSTALLED = swap_off.INSTALLED
FILES = swap_off.FILES + ("llama_rpc_control.py", "cgroup_control.py")
BINARY = "llama-rpc/ggml-rpc-server"
PIN = manage.HERE.parent / "workloads/cluster/llama-rpc/rpc_server_sha256.txt"
UNSOUND = re.compile("power|throttle|temperature")       # Refusals of llama_rpc_control that --keep-going never drops.
NEED_KIB = control.MEMORY_MAX // 1024 + control.RESERVE_KIB


def pin():
    try:
        value = PIN.read_text().split()[0]
    except (OSError, IndexError):
        value = ""
    if not re.fullmatch(r"[0-9a-f]{64}", value):
        raise SystemExit("No reviewed ARM64 server build is pinned in " + PIN.name +
                         ". Build it first (workloads/cluster/llama-rpc/README.md).")
    return value


def same_files(names):
    """Refuse before any drain when a protected copy is not this checkout's."""
    for name in names:
        try:
            same = (INSTALLED / name).read_bytes() == (manage.HERE / name).read_bytes()
        except OSError:
            same = False
        if not same:
            raise SystemExit("The protected copy of " + name + " under " + str(INSTALLED) +
                             " differs from this checkout. Install it first (MANAGEMENT.md, \"llama.cpp RPC window\").")


def installed(sha256):
    """The protected copies must also hold the pinned build."""
    same_files(FILES)
    try:
        found = hashlib.sha256((INSTALLED / BINARY).read_bytes()).hexdigest()
    except OSError:
        found = None
    if found != sha256:
        raise SystemExit("The server binary under " + str(INSTALLED / BINARY) + " is not the pinned build.")


def window():
    return manage.read(POOL / FOLDER / "window.json")


def marked(db):
    """Boards that carry this command's drain: the record of an open or half-closed window."""
    out = []
    for name in sorted(db):
        drain = POOL / "drain" / name
        if drain.is_file() and drain.read_text() == MARK:
            out.append(name)
    return out


def probe(names):
    """{name: the board's own report}, read live over the unprivileged account. Unreached boards are absent,
    and so is every board when the check itself fails."""
    if not names:
        return {}
    folder = manage.new_dir("llama-rpc-check")
    try:
        ok = manage.play("llama_rpc_check", names, folder)
    except (RuntimeError, subprocess.TimeoutExpired):
        return {}
    rows = {name: manage.read(folder / (name + ".json")) for name in ok}
    return {name: row for name, row in rows.items() if row}


@contextlib.contextmanager
def on_signal(act):
    """act for SIGINT, SIGTERM and SIGHUP inside the block. One that is ignored (nohup) stays ignored."""
    old = {number: signal.getsignal(number) for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)}
    old = {number: action for number, action in old.items() if action != signal.SIG_IGN}
    for number in old:
        signal.signal(number, act)
    try:
        yield
    finally:
        for number, action in old.items():
            signal.signal(number, action)


def interruptible():
    """SIGTERM and SIGHUP end the command as Ctrl-C does, so it can still say what it leaves behind."""
    def interrupt(signum, frame):
        raise KeyboardInterrupt
    return on_signal(interrupt)


@contextlib.contextmanager
def deferred():
    """Hold an interrupt back while threads start: a thread cut off in its start is never waited for."""
    came = []
    with on_signal(lambda signum, frame: came.append(signum)):
        yield
    if came:
        raise KeyboardInterrupt


def sample(names, judge=lambda name, row: False):
    """{name: the board's own report}, taken as each file lands and for at most SAMPLE_MOST seconds, so a
    silent board delays no other. Then the play is ended with its ssh children. judge sees each report at
    once; when it returns True the boards still out get FAULT_GRACE seconds."""
    folder, halt, seen = manage.new_dir("llama-rpc-check"), threading.Event(), {}
    deadline, over = time.monotonic() + SAMPLE_MOST, False
    try:
        with ThreadPoolExecutor(1) as pool:
            try:
                with deferred():
                    play = pool.submit(manage.play, "llama_rpc_check", names, folder,
                                       ("--forks", str(len(names))), halt)
                while not over and len(seen) < len(names):
                    wait([play], 0.5)
                    over = play.done() or time.monotonic() >= deadline
                    for name in names:
                        row = None if name in seen else manage.read(folder / (name + ".json"))
                        if row:
                            seen[name] = row
                            if judge(name, row):
                                deadline = min(deadline, time.monotonic() + FAULT_GRACE)
                if not over:
                    wait([play], 5)         # Every report is here. Let the play end by itself.
            finally:
                halt.set()
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    error = play.exception()
    if error and not isinstance(error, (RuntimeError, subprocess.TimeoutExpired)):
        raise error
    return seen


def serving(row):
    """A server, or part of one, is on the board already."""
    return row.get("unit") not in ("inactive", "failed")


def unready(name, record, status, row):
    """Why this board is not a healthy, idle board of its own record, or None."""
    if status != "ready":
        return "not ready (" + status + ")"
    why = swap_off.blocker(name, record, status, row, ())
    if why:
        return why
    if tolerance.tolerated(name):
        return "admitted only by power tolerance"
    if row.get("flags") != "throttled=0x0":
        return "power or throttle history on this boot"
    return None


def unfit(name, record, status, row):
    """Why this board is not a healthy, idle board a window may take, or None."""
    why = unready(name, record, status, row)
    if why:
        return why
    if not int(row["temp"]) < control.TEMP_MAX:
        return "temperature"
    if row.get("available", 0) < NEED_KIB:
        return "less than %d MiB available" % (NEED_KIB // 1024)
    return None


def apply_one(name, operation, extra=()):
    """One board's protected root play. None on success, else (reason, unchanged)."""
    folder = manage.new_dir("maintenance")
    argv = ["sudo", "-n", "systemd-run", "--collect", "--quiet", "--wait", "--pipe",
            "--uid=greybeard-admin", "--gid=greybeard-admin", "-p", "NoNewPrivileges=yes",
            "-p", "RuntimeMaxSec=%d" % TIMEOUT,
            "-p", "LoadCredential=maintenance:/etc/greybeard-admin/maintenance",
            "/usr/bin/python3", "-I", "-B", str(INSTALLED / "run_maintenance.py"), name, operation, *extra]
    with (folder / "log").open("wb") as log:
        # Its own session: Ctrl-C or a closed terminal must not end the wait while root still works.
        proc = subprocess.run(argv, stdout=log, stderr=log, stdin=subprocess.DEVNULL, start_new_session=True)
    atomic(POOL / "latest-maintenance", str(folder))
    logged = (folder / "log").read_text(errors="replace")
    recap = next((v for v in reversed(logged.splitlines())
                  if v.startswith(name + " ") and "changed=" in v), "")
    if not proc.returncode and re.search(r"unreachable=0\s+failed=0", recap):
        return None
    refused = re.search(r'LLAMA-REFUSED: ([^"\\\n]+)', logged)
    if refused:
        return refused[1], True
    failed = re.search(r'LLAMA-FAILED: ([^"\\\n]+)', logged)
    return (failed[1] if failed else "play failed, private log " + str(folder / "log")), False


def each(names, operation, extra=()):
    """One root play on each board. An interrupt is held back until every play has ended, so the locks
    are never dropped under a running one."""
    with deferred(), ThreadPoolExecutor(FORKS) as pool:
        return dict(zip(names, pool.map(lambda n: apply_one(n, operation, extra), names)))


def clean(row):
    """A board is back as it was: no unit, the network settings restored, no swap."""
    return bool(row) and row["unit"] == "inactive" and not row["sysctl_saved"] and row["swap_total_kib"] == 0


def close(names, purge=False):
    """End the window on these boards. Returns {name: why its drain stays}."""
    results = each(names, "llama-purge" if purge else "llama-stop")
    seen = probe([name for name, result in results.items() if result is None])
    left = {}
    for name in names:
        if results[name] is not None:
            left[name] = results[name][0]
        elif not clean(seen.get(name)):
            left[name] = "stopped, but the board did not report a clean state"
        else:
            drain = POOL / "drain" / name
            if drain.is_file() and drain.read_text() == MARK:
                drain.unlink()
    return left


def unwell(row):
    """Why the board's live report says the server would not start there, or None."""
    if not row:
        return "not reached by the live check"
    if serving(row):
        return "a server is already running"
    if row.get("swap_total_kib") != 0:
        return "swap is configured"
    if row.get("flags") != "throttled=0x0":
        return "power or throttle flags"
    if not str(row.get("temp", "")).isdigit() or not int(row["temp"]) < control.TEMP_MAX:
        return "temperature"
    if (row.get("available_kib") or 0) < NEED_KIB:
        return "less than %d MiB available" % (NEED_KIB // 1024)
    if (row.get("disk_free") or 0) < control.FREE_DISK:
        return "less than 2 GiB free for the tensor cache"
    return None


def candidates(db, members):
    """The boards start may take, in the order it takes them, and why each other board is left out. Boards
    with the memory controller come first, by name in each group: the same boards give the same plan and
    reuse their cached tensors."""
    reasons = {name: unfit(name, db[name], *members[name]) for name in db}
    seen = probe(sorted(name for name in db if not reasons[name]))
    reasons = {name: reasons[name] or unwell(seen.get(name)) for name in db}
    fit = sorted((name for name in db if not reasons[name]),
                 key=lambda name: (not seen[name].get("memory_controller"), name))
    return fit, {name: why for name, why in reasons.items() if why}


def choose(args, db, members):
    if args.boards:
        reasons = {name: unfit(name, db[name], *members[name]) for name in db}
        unknown = [name for name in args.boards if name not in db]
        if unknown or len(set(args.boards)) != len(args.boards):
            raise SystemExit("Expected distinct enrolled board names.")
        bad = {name: reasons[name] for name in args.boards if reasons[name]}
        if not bad:
            # The board itself refuses the rest. It does not refuse a server that is already there.
            seen = probe(args.boards)
            bad = {name: unwell(seen.get(name)) for name in args.boards
                   if name not in seen or serving(seen[name])}
        if bad:
            raise SystemExit("\n".join(["Not started. Boards left out:"] +
                                       ["  %s: %s" % item for item in sorted(bad.items())]))
        return list(args.boards)
    fit, _ = candidates(db, members)
    if len(fit) < args.count:
        raise SystemExit("Not started: %d healthy idle boards, %d asked for." % (len(fit), args.count))
    return fit[:args.count]


def start(args):
    coordinator = ipaddress.IPv4Address(args.coordinator)
    if not coordinator.is_private or coordinator.is_loopback:
        raise SystemExit("The coordinator is a private address on the management LAN.")
    wanted = len(args.boards) if args.boards else args.count
    if not 1 <= wanted <= MOST:
        raise SystemExit("A window takes 1 to %d boards." % MOST)
    if args.keep_going < 0:
        raise SystemExit("--keep-going takes a count of boards.")
    if wanted > PILOT and not args.beyond_pilot:
        raise SystemExit("More than %d boards needs --beyond-pilot, after a recorded pilot." % PILOT)
    with manage.exclusive("configure"), manage.exclusive("workload"):
        if not manage.pi_held():
            raise SystemExit("Pi dispatch is not held. Run ./fleet drain-pi first; ./fleet resume-pi after stop.")
        sha256 = pin()
        installed(sha256)
        db, members = manage.roster(), manage.state()
        if str(coordinator) in {record["address"] for record in db.values()}:
            raise SystemExit("The coordinator is never a worker.")
        if window() or marked(db):
            raise SystemExit("A window is open or half closed. Run ./fleet llama-rpc stop first.")
        names = choose(args, db, members)
        for name in names:
            drain = POOL / "drain" / name
            drain.parent.mkdir(mode=0o700, exist_ok=True)
            atomic(drain, MARK)
        results = each(names, "llama-start", (sha256, str(coordinator)))
        failed = {name: result for name, result in results.items() if result is not None}
        refused = {name: result[0] for name, result in failed.items() if result[1]}
        dropped = {}
        if (len(refused) == len(failed) and len(refused) <= args.keep_going and len(refused) < len(names)
                and not any(UNSOUND.match(why) for why in refused.values())):
            # A refusal changed nothing on its board: release it and open the window with the rest.
            for name in refused:
                (POOL / "drain" / name).unlink(missing_ok=True)
            names, dropped, failed = [name for name in names if name not in refused], refused, {}
        if failed:
            # A chain needs every board. End what started; a refusal changed nothing on its board.
            left = close([name for name in names if not (name in failed and failed[name][1])])
            for name, (_, unchanged) in failed.items():
                if unchanged:
                    (POOL / "drain" / name).unlink(missing_ok=True)
            lines = ["Not started."] + ["  %s: %s" % (name, failed[name][0]) for name in sorted(failed)]
            lines += ["  %s: still drained: %s" % item for item in sorted(left.items())]
            raise SystemExit("\n".join(lines))
        (POOL / FOLDER).mkdir(mode=0o700, exist_ok=True)
        atomic(POOL / FOLDER / "window.json", json.dumps(dict(
            started=time.time(), coordinator=str(coordinator), port=control.PORT, sha256=sha256,
            boards=[dict(name=name, address=db[name]["address"]) for name in names])))
    print("llama-rpc window open on %d boards, each drained. Next: ./fleet llama-rpc plan" % len(names))
    for name in names:
        print("  " + name)
    if dropped:
        print("Refused, unchanged and released: %d" % len(dropped))
        for name in sorted(dropped):
            print("  %s: %s" % (name, dropped[name]))


def stop(args):
    with manage.exclusive("configure"), manage.exclusive("workload"):
        db, record = manage.roster(), window()
        if record:      # Tells watch that the servers end on purpose.
            atomic(POOL / FOLDER / "window.json", json.dumps(dict(record, closing=True)))
        names = sorted(set(marked(db)) | {b["name"] for b in record.get("boards", []) if b["name"] in db})
        left = close(names, args.purge_cache) if names else {}
        if not left:
            (POOL / FOLDER / "window.json").unlink(missing_ok=True)
    print("llama-rpc stop: %d boards restored and released, %d left drained" % (len(names) - len(left), len(left)))
    for name in sorted(left):
        print("  %s: %s" % (name, left[name]))
    if left:
        raise SystemExit(1)
    print("The tensor cache %s. Next: ./fleet resume-pi, then ./fleet status."
          % ("was removed" if args.purge_cache else "stays on each card"))


def cgroup_drained(name):
    drain = POOL / "drain" / name
    return drain.is_file() and drain.read_text() == cli.CGROUP


def both_locks():
    """The configure and workload locks, held until the caller's with block ends."""
    with contextlib.ExitStack() as stack:
        stack.enter_context(manage.exclusive("configure"))
        stack.enter_context(manage.exclusive("workload"))
        return stack.pop_all()


def lost(db, names, asked):
    """Read the asked boards live. Returns their reports, the fleet's state and {name: why} of the boards
    that forbid any change: one that an earlier change left drained, anywhere in the fleet, and a named
    one that is offline or does not answer."""
    unfinished = [name for name in sorted(db) if cgroup_drained(name)]
    seen, members, bad = sample(sorted({*asked, *unfinished})), manage.state(), {}
    for name in names:
        if members[name][0] == "offline":
            bad[name] = "offline"
        elif name in asked and name not in seen:
            bad[name] = "not reached by the live check"
    for name in unfinished:
        row = seen.get(name)
        bad[name] = "drained by an unfinished memory controller change; " + (
            "it does not answer, find out why first" if not row else
            "the controller is there: " + by_hand(name, 2) if row.get("memory_controller") else
            "it has no memory controller: " + by_hand(name, 0))
    return seen, members, bad


def protected(name, operation, limit):
    """maintenance_cli's own protected play on a drained board. None, or why it failed."""
    try:
        cli.maintain(name, operation, [], manage.new_dir("maintenance"), limit=limit)
    except (SystemExit, Exception) as error:
        return "%s: %s" % (operation, error)
    return None


def disturbed(name, before, members):
    """Why a board this command drained may not be rebooted now, or None."""
    status, row = members[name]
    if not cgroup_drained(name):
        return "its drain was removed or replaced before the reboot"
    if (POOL / "power-hold" / name).exists():
        return "power hold before the reboot"
    if status != "drained" or row.get("boot") != before["boot"]:
        return "status changed before the reboot (" + status + ")"
    return None


def reading(row, before):
    """Why a rebooted board's live report is not the expected one, or None."""
    if not row:
        return "did not come back"
    if not row.get("memory_controller"):
        return "no memory controller after the reboot: cgroup-memory-off, reboot again and report it"
    if row.get("flags") != "throttled=0x0":
        return "power or throttle flags after the reboot"
    temp = str(row.get("temp", ""))
    if not temp.isdigit() or not int(temp) < PREPARED_TEMP_MAX:
        return "65 C or more after the reboot"
    if row.get("swap_total_kib") not in (0, before["swap"]):
        return "swap changed"
    return None


def proven(names, db, before):
    """Wait for the PWR-off proof of each board's new boot. Returns {name: why it has none}."""
    waiting, bad, deadline = list(names), {}, time.monotonic() + PROOF_WAIT
    while waiting:
        members = manage.state()
        for name in list(waiting):
            status, row = members[name]
            if (POOL / "power-hold" / name).exists():
                bad[name] = "power hold after the reboot; release hands its drain to power recovery"
            elif not (status == "drained" and row.get("boot") != before[name]["boot"]
                      and indicators.confirmed(db[name], row).get("mode") == "off"):
                continue
            waiting.remove(name)
        if not waiting or time.monotonic() >= deadline:
            break
        time.sleep(PROOF_POLL)
    bad.update(dict.fromkeys(waiting, "no PWR-off proof for the new boot"))
    return bad


def release(name):
    """The ordinary release of one board, with every check of its own. None, or why it failed."""
    args = argparse.Namespace(target=name, operation="release", packages=[])
    try:
        manage.when_free(lambda: cli.locked(args))
    except (SystemExit, Exception) as error:
        return "release: %s" % (error or type(error).__name__)
    if (POOL / "power-hold" / name).exists():
        return "power hold; its drain went to power recovery"
    return None


REACHED = ("drained", "memory controller set for the next boot", "rebooted", "checked on the new boot")
BY_HAND = ("./fleet maintain %s cgroup-memory-on", "./fleet maintain %s reboot",
           "./fleet llama-rpc status --boards %s, which must read memory_controller true and throttled=0x0",
           "./fleet maintain %s release")


def by_hand(name, reached):
    """The steps that finish a board, by how far it came (an index of REACHED)."""
    return "; then ".join(text % name for text in BY_HAND[reached:])


class Stopped(Exception):
    """A board is lost or failed a step: no board takes another."""


class Prepare:
    """One prepare run. Each step runs on the whole group; the first failure ends the run, and every board
    of the group stays drained. reached is an index of REACHED for each board this run has drained."""

    def __init__(self, db, names, done):
        self.db, self.names, self.done = db, names, done
        self.prepared, self.reached, self.failed, self.left = [], {}, {}, {}

    def step(self, results, reached):
        bad = {name: why for name, why in results.items() if why}
        self.reached.update(dict.fromkeys(results.keys() - bad.keys(), reached))
        self.failed.update(bad)
        if bad:
            raise Stopped

    def drain(self, group):
        """Check each board and drain those that pass. Returns what each read before."""
        seen, members, bad = lost(self.db, self.names, group)
        if bad:
            self.failed.update(bad)
            raise Stopped
        before = {}
        for name in group:
            row = seen[name]
            why = unready(name, self.db[name], *members[name])
            if not why and (row.get("flags") != "throttled=0x0" or serving(row)):
                why = "power flags or a running server on the live check"
            if why:
                self.left[name] = why
                continue
            before[name] = dict(boot=members[name][1]["boot"], swap=row.get("swap_total_kib"))
        for name in before:
            drain = POOL / "drain" / name
            drain.parent.mkdir(mode=0o700, exist_ok=True)
            self.reached[name] = 0
            atomic(drain, cli.CGROUP)
        return before

    def together(self, names, operation, limit, reached):
        def one(name):
            why = protected(name, operation, limit)
            if not why:
                self.reached[name] = reached
            return why

        with ThreadPoolExecutor(GROUP_MOST) as pool:
            try:
                with deferred():
                    jobs = {name: pool.submit(one, name) for name in names}
                results = {name: job.result() for name, job in jobs.items()}
            except KeyboardInterrupt:
                self.tell()         # At once: the locks stay held until the step has ended on every board.
                print("Interrupted. Waiting for the running step to end: " + operation, file=sys.stderr, flush=True)
                raise
        self.step(results, reached)

    def change(self, group):
        """Drain, change, reboot and first look under both locks, as the single-board route holds them."""
        try:
            locks = manage.when_free(both_locks)
        except BlockingIOError:
            print("Controller busy: a workload or configuration run holds the lock.", file=sys.stderr)
            raise Stopped from None
        with locks:
            before = self.drain(group)
            names = list(before)
            if not names:
                return before
            self.together(names, "cgroup-memory-on", TIMEOUT, 1)
            members = manage.state()
            self.step({name: disturbed(name, before[name], members) for name in names}, 1)
            self.together(names, "reboot", REBOOT_MOST, 2)
            seen = sample(names)
            silent = [name for name in names if name not in seen]
            if silent:
                time.sleep(SECOND_LOOK)
                seen.update(sample(silent))
            self.step({name: reading(seen.get(name), before[name]) for name in names}, 3)
        return before

    def group(self, group):
        before = self.change(group)
        self.step(proven(list(before), self.db, before), 3)
        for name in before:
            self.step({name: release(name)}, 3)
            del self.reached[name]
            self.prepared.append(name)

    def untouched(self):
        known = {*self.done, *self.prepared, *self.left, *self.failed, *self.reached}
        return [name for name in self.names if name not in known]

    def tell(self):
        lines = ["llama-rpc prepare: %d prepared, %d already prepared, %d left out, %d failed, "
                 "%d stopped with their group, %d not started"
                 % (len(self.prepared), len(self.done), len(self.left), len(self.failed),
                    len(self.reached.keys() - self.failed.keys()), len(self.untouched()))]
        lines += ["  %s: left out: %s" % item for item in sorted(self.left.items())]
        for name in sorted({*self.failed, *self.reached}):
            drained = (POOL / "drain" / name).exists()
            line = "  %s: %s, %s" % (name, "FAILED" if name in self.failed else "stopped",
                                     "still drained" if drained else "not drained")
            if name in self.reached:
                line += ", last step done: " + REACHED[self.reached[name]]
            if name in self.failed:
                line += ": " + self.failed[name]
            if name in self.reached and drained:
                line += ". To finish by hand, once nothing is wrong with it: " + by_hand(name, self.reached[name])
            lines.append(line)
        (POOL / FOLDER).mkdir(mode=0o700, exist_ok=True)
        atomic(POOL / FOLDER / "prepare.txt", "\n".join(lines) + "\n")       # The terminal may be gone.
        print("\n".join(lines), flush=True)


def prepare(args):
    db = manage.roster()
    if not set(args.boards) <= db.keys() or len(set(args.boards)) != len(args.boards):
        raise SystemExit("Expected distinct enrolled board names.")
    if not 1 <= args.group <= GROUP_MOST:
        raise SystemExit("A group is 1 to %d boards." % GROUP_MOST)
    same_files(PREPARE_FILES)
    try:
        with interruptible(), manage.exclusive("llama-rpc-prepare"):
            prepare_alone(args, db)
    except BlockingIOError:
        raise SystemExit("Another prepare is running.") from None


def prepare_alone(args, db):
    seen, _, bad = lost(db, args.boards, args.boards)
    if bad:
        raise SystemExit("\n".join(["Nothing was changed. These boards come first:"] +
                                   ["  %s: %s" % item for item in sorted(bad.items())]))
    done = [name for name in args.boards if seen[name].get("memory_controller")]
    run = Prepare(db, args.boards, done)
    waiting = [name for name in args.boards if name not in done]
    try:
        while waiting:
            group, waiting = waiting[:args.group], waiting[args.group:]
            run.group(group)
    except Stopped:
        pass
    finally:
        run.tell()
    if run.left or run.failed or run.untouched():
        raise SystemExit(1)


def extremes(total, seen):
    """One line about a sample: counts and extremes, no board names."""
    rows = list(seen.values())

    def worst(pick, values, scale):
        found = [value for value in values if value is not None]
        return "%.1f" % (pick(found) / scale) if found else "n/a"

    return ("reached %d/%d, servers active %d, highest %s C, other flags %d, highest anon %s MiB, "
            "oom kills %d, lowest available %s MiB"
            % (len(rows), total, sum(row.get("unit") == "active" for row in rows),
               worst(max, [int(r["temp"]) for r in rows if str(r.get("temp")).isdigit()], 1000),
               sum(row.get("flags") != "throttled=0x0" for row in rows),
               worst(max, [row.get("anon") for row in rows], 2**20),
               sum(row.get("oom_kills") or 0 for row in rows),
               worst(min, [row.get("available_kib") for row in rows], 1024)))


def faults(row):
    """What a board of an open window reports that ends the run at once."""
    out = []
    if row.get("unit") != "active" and row.get("result"):       # Without a result systemd was not read.
        out.append("server not active")
    flags = str(row.get("flags"))
    if re.fullmatch(r"throttled=0x[0-9a-fA-F]+", flags) and flags != "throttled=0x0":
        out.append("power or throttle flags: " + flags[:40])
    if str(row.get("temp", "")).isdigit() and int(row["temp"]) >= control.TEMP_MAX:
        out.append("70 C or more")
    if row.get("oom_kills"):
        out.append("oom kill")
    if row.get("available_kib") is not None and row["available_kib"] < control.RESERVE_KIB:
        out.append("available memory under 128 MiB")
    return out


def unread(row):
    """What this sample could not read of a board, or None. Only a second one in a row is a fault."""
    if not row:
        return "not reached"
    gone = [what for what, there in (
        ("unit", row.get("unit") == "active"), ("flags", re.match("throttled=0x[0-9a-fA-F]", str(row.get("flags")))),
        ("temperature", str(row.get("temp", "")).isdigit()), ("oom kills", row.get("oom_kills") is not None),
        ("available memory", row.get("available_kib") is not None)) if not there]
    return "no reading of " + ", ".join(gone) if gone else None


def watch(args):
    with interruptible():
        watch_window(args)


def watch_window(args):
    if args.interval < 5:
        raise SystemExit("The interval is 5 seconds or more.")
    record, missed = {}, {}
    while True:
        now = window()
        if not now or now.get("closing"):
            if not record:
                raise SystemExit("No window is open.")
            print("The window is %s." % ("closing" if now else "closed"))
            return
        if now["started"] != record.get("started"):
            if record:
                print("Another window is open. Watching its boards.", flush=True)
            record, missed = now, {}
        names, found = [board["name"] for board in record["boards"]], []

        def current():
            now = window()
            return now.get("started") == record["started"] and not now.get("closing")

        def report(name, reasons):
            if not reasons or not current():        # A stop ends the servers on purpose.
                return False
            print("%s: %s" % (name, "; ".join(reasons)), file=sys.stderr, flush=True)
            found.append(name)
            return True

        seen = sample(names, lambda name, row: report(name, faults(row)))
        with (POOL / FOLDER / "watch.jsonl").open("a") as out:
            out.write(json.dumps(dict(utc=time.time(), boards={name: seen.get(name) for name in names})) + "\n")
        print(extremes(len(names), seen), flush=True)
        for name in names:
            why = unread(seen.get(name))
            missed[name] = missed.get(name, 0) + 1 if why else 0
            if missed[name] >= 2 and name not in found:
                report(name, [why + ", twice in a row"])
        if found:
            raise SystemExit(1)
        if not current():
            continue
        if args.once and not any(missed.values()):      # A missed board gets its second sample.
            return
        time.sleep(args.interval)


def pick(args):
    if not 1 <= args.count <= MOST:
        raise SystemExit("A window takes 1 to %d boards." % MOST)
    fit, out = candidates(manage.roster(), manage.state())
    chosen = fit[:args.count] if len(fit) >= args.count else []
    out.update(dict.fromkeys(fit[len(chosen):], "fit, not among the %d asked for" % args.count))
    for name in sorted(out):
        print("%s: %s" % (name, out[name]), file=sys.stderr)
    if not chosen:
        raise SystemExit("%d healthy idle boards, %d asked for." % (len(fit), args.count))
    print("\n".join(chosen))


def figures(row):
    def mib(value):
        return None if value is None else round(value / 2**20, 1)
    return dict(unit=row["unit"], result=row["result"], memory_controller=row["memory_controller"],
                limit_mib=mib(row["memory_max"]),
                current_mib=mib(row["memory_current"]), anon_mib=mib(row["anon"]), file_cache_mib=mib(row["file"]),
                oom_kills=row["oom_kills"], link_mbps=row["link_mbps"], peak_mib=mib(row["memory_peak"]),
                unit_swap_bytes=row["swap_current"], swap_total_kib=row["swap_total_kib"],
                available_mib=round((row["available_kib"] or 0) / 1024), settings_changed=row["sysctl_saved"],
                disk_free_mib=row["disk_free"] // 2**20, flags=row["flags"],
                temp_c=round(int(row["temp"]) / 1000, 1) if row["temp"].isdigit() else None)


def status(args):
    db, record = manage.roster(), window()
    names = sorted(set(marked(db)) | {b["name"] for b in record.get("boards", []) if b["name"] in db})
    state = "half closed" if record.get("closing") else "open" if record else "half closed" if names else "none"
    if args.boards:         # Any enrolled boards: is the memory controller there after a reboot?
        if not set(args.boards) <= db.keys():
            raise SystemExit("Expected enrolled board names.")
        names = sorted(set(args.boards))
    seen = probe(names)
    print(json.dumps(dict(
        window=state, pi_dispatch_held=manage.pi_held(),
        started=record.get("started"), boards={name: figures(seen[name]) if name in seen else "not reached"
                                               for name in names}), sort_keys=True, indent=1))


def plan(args):
    record = window()
    if not record:
        raise SystemExit("No window is open.")
    if args.extra and not args.experts:
        raise SystemExit("--extra belongs to plan --experts.")
    names = [board["name"] for board in record["boards"]]
    seen = probe(names)
    down = [name for name in names if seen.get(name, {}).get("unit") != "active"]
    if down:
        raise SystemExit("Not every server is running: " + ", ".join(down) +
                         ". One missing board stalls the chain. Run ./fleet llama-rpc stop.")
    tight = [name for name in names if seen[name]["disk_free"] < control.FREE_DISK - control.MEMORY_MAX]
    if tight:
        raise SystemExit("Less than 1.5 GiB free on: " + ", ".join(tight) +
                         ". Run ./fleet llama-rpc stop --purge-cache; health needs 1 GiB free.")
    try:
        summary = manage.read(args.summary) if args.summary else planner.summarize(args.gguf)
        endpoints = ["%s:%d" % (board["address"], record["port"]) for board in record["boards"]]
        options = dict(context=args.context, batch=args.batch, model=args.model)
        if args.experts:
            extra = [planner.extra_server(text) for text in args.extra]
            boards = {board["address"] for board in manage.roster().values()}
            if boards & {endpoint.rsplit(":", 1)[0] for endpoint, _ in extra}:
                raise planner.Unfit("an extra server is never a board")
            result = planner.plan_experts(summary, endpoints, extra=extra, **options)
        else:
            result = planner.plan(summary, endpoints, **options)
    except (planner.Unfit, OSError, KeyError, TypeError) as error:
        raise SystemExit("No plan: %s" % error) from None
    atomic(POOL / FOLDER / "plan.json", json.dumps(result))
    print(json.dumps({key: value for key, value in result.items() if key != "argv"}, sort_keys=True))
    if args.experts:
        print(planner.PATCHED_ONLY)
    print("Run on the coordinator (%s), never on a worker:" % record["coordinator"])
    print(shlex.join(result["argv"]))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="action", required=True)
    show = sub.add_parser("status")
    show.add_argument("--boards", nargs="+", metavar="NAME", help="these boards instead of the open window's")
    end = sub.add_parser("stop")
    end.add_argument("--purge-cache", action="store_true", help="also remove the cached tensors from each card")
    begin = sub.add_parser("start")
    begin.add_argument("--coordinator", required=True, help="IPv4 address of the one host that may connect")
    group = begin.add_mutually_exclusive_group()
    group.add_argument("--count", type=int, default=2, help="healthy boards to take (default 2)")
    group.add_argument("--boards", nargs="+", metavar="NAME", help="exact board labels instead")
    begin.add_argument("--keep-going", type=int, default=0, metavar="N",
                       help="open without up to N boards that refuse (default 0)")
    begin.add_argument("--beyond-pilot", action="store_true", help="allow more than %d boards" % PILOT)
    size = sub.add_parser("plan")
    source = size.add_mutually_exclusive_group(required=True)
    source.add_argument("--summary", type=Path, help="output of llama_rpc_plan.py summarize")
    source.add_argument("--gguf", type=Path, help="a GGUF file on this host")
    size.add_argument("--model", default="MODEL.gguf", help="the model's path on the coordinator")
    size.add_argument("--context", type=int, default=2048)
    size.add_argument("--batch", type=int, default=64, choices=planner.BATCHES)
    size.add_argument("--experts", action="store_true", help="expert tensors only, for the patched coordinator")
    size.add_argument("--extra", action="append", default=[], metavar="ADDRESS:PORT:MIB",
                      help="with --experts: a server that is not a board")
    ready = sub.add_parser("prepare")
    ready.add_argument("--boards", nargs="+", required=True, metavar="NAME")
    ready.add_argument("--group", type=int, default=1, help="boards at a time (default 1)")
    look = sub.add_parser("watch")
    look.add_argument("--interval", type=int, default=30, help="seconds between samples (default 30)")
    look.add_argument("--once", action="store_true")
    sub.add_parser("pick").add_argument("--count", type=int, required=True)
    args = parser.parse_args(argv)
    act = dict(status=status, start=start, stop=stop, plan=plan, prepare=prepare, watch=watch,
               pick=pick)[args.action]
    # status, plan, watch and pick are read-only on the boards: no lock. prepare takes the locks step by step.
    if args.action not in ("start", "stop"):
        try:
            return act(args)
        except KeyboardInterrupt:
            raise SystemExit("Interrupted.") from None
    try:
        manage.when_free(lambda: act(args))
    except BlockingIOError:
        raise SystemExit("Controller busy: a workload or configuration run holds the lock. Retry later.") from None


if __name__ == "__main__":
    os.umask(0o077)
    main()

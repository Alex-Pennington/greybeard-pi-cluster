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
from concurrent.futures import ThreadPoolExecutor
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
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
FORKS = 16
TIMEOUT = 300
INSTALLED = swap_off.INSTALLED
FILES = swap_off.FILES + ("llama_rpc_control.py", "cgroup_control.py")
BINARY = "llama-rpc/ggml-rpc-server"
PIN = manage.HERE.parent / "workloads/cluster/llama-rpc/rpc_server_sha256.txt"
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


def probe(names, keep=True):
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
    if not keep:
        shutil.rmtree(folder, ignore_errors=True)
    return {name: row for name, row in rows.items() if row}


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
        proc = subprocess.run(argv, stdout=log, stderr=log, stdin=subprocess.DEVNULL)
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
    with ThreadPoolExecutor(FORKS) as pool:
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
        if len(refused) == len(failed) and len(refused) <= args.keep_going and len(refused) < len(names):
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
        db = manage.roster()
        names = sorted(set(marked(db)) | {b["name"] for b in window().get("boards", []) if b["name"] in db})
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


def drain_group(group, db, left):
    """Under both locks: check each board and drain those that pass. Returns what each read before."""
    with manage.exclusive("configure"), manage.exclusive("workload"):
        members, seen, before = manage.state(), probe(group), {}
        for name in group:
            row = seen.get(name)
            if cgroup_drained(name):
                why = "still drained by an earlier change: ./fleet maintain BOARD release"
            else:
                why = unready(name, db[name], *members[name])
            if not why and not row:
                why = "not reached by the live check"
            elif not why and (row.get("flags") != "throttled=0x0" or row.get("unit") == "active"):
                why = "power flags or a running server on the live check"
            if why:
                left[name] = why
                continue
            before[name] = dict(boot=members[name][1]["boot"], swap=row.get("swap_total_kib"))
            drain = POOL / "drain" / name
            drain.parent.mkdir(mode=0o700, exist_ok=True)
            atomic(drain, cli.CGROUP)
    return before


def protected(name, operation):
    """maintenance_cli's own protected play on a drained board. None, or why it failed."""
    try:
        cli.maintain(name, operation, [], manage.new_dir("maintenance"))
    except (SystemExit, Exception) as error:
        return "%s: %s" % (operation, error)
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


def prepare_group(before, db):
    """Controller on, reboot, check and release for drained boards. Returns {name: why} of the failures;
    a failed board takes no further step, so it stays drained."""
    bad = {}

    def step(names, results):
        bad.update({name: why for name, why in results.items() if why})
        return [name for name in names if name not in bad]

    def together(names, operation):
        with ThreadPoolExecutor(GROUP_MOST) as pool:
            return dict(zip(names, pool.map(lambda name: protected(name, operation), names)))

    names = list(before)
    names = step(names, together(names, "cgroup-memory-on"))
    names = step(names, together(names, "reboot"))
    seen = probe(names)
    names = step(names, {name: reading(seen.get(name), before[name]) for name in names})
    names = step(names, proven(names, db, before))
    for name in names:
        step([name], {name: release(name)})
    return bad


def prepare(args):
    db = manage.roster()
    if not set(args.boards) <= db.keys() or len(set(args.boards)) != len(args.boards):
        raise SystemExit("Expected distinct enrolled board names.")
    if not 1 <= args.group <= GROUP_MOST:
        raise SystemExit("A group is 1 to %d boards." % GROUP_MOST)
    same_files(PREPARE_FILES)
    seen = probe(args.boards)
    done = [name for name in args.boards
            if seen.get(name, {}).get("memory_controller") and not cgroup_drained(name)]
    todo = [name for name in args.boards if name not in done]
    prepared, left, failed, waiting = 0, {}, {}, list(todo)
    while waiting and not failed:
        group, waiting = waiting[:args.group], waiting[args.group:]
        try:
            before = manage.when_free(lambda: drain_group(group, db, left))
        except BlockingIOError:
            waiting = group + waiting
            print("Controller busy: a workload or configuration run holds the lock.", file=sys.stderr)
            break
        failed = prepare_group(before, db)
        prepared += len(before) - len(failed)
    print("llama-rpc prepare: %d prepared, %d already prepared, %d left out, %d failed, %d not started"
          % (prepared, len(done), len(left), len(failed), len(waiting)))
    for name in sorted(left):
        print("  %s: left out: %s" % (name, left[name]))
    for name in sorted(failed):
        drained = "still drained" if (POOL / "drain" / name).exists() else "not drained"
        print("  %s: FAILED, %s: %s" % (name, drained, failed[name]))
    if left or failed or waiting:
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


def fault(row, missed):
    """What is wrong with one board of an open window, or None."""
    if not row:
        return "not reached twice in a row" if missed >= 2 else None
    if row.get("unit") != "active":
        return "server not active"
    if row.get("flags") != "throttled=0x0":
        return "power or throttle flags: " + str(row.get("flags"))[:40]
    if not str(row.get("temp", "")).isdigit() or int(row["temp"]) >= control.TEMP_MAX:
        return "70 C or more, or no temperature"
    if row.get("oom_kills") != 0:
        return "oom kill, or no memory figures"
    if (row.get("available_kib") or 0) < control.RESERVE_KIB:
        return "available memory under 128 MiB"
    return None


def watch(args):
    if args.interval < 5:
        raise SystemExit("The interval is 5 seconds or more.")
    names = [board["name"] for board in window().get("boards", [])]
    if not names:
        raise SystemExit("No window is open.")
    missed = dict.fromkeys(names, 0)
    while True:
        seen = probe(names, keep=False)
        with (POOL / FOLDER / "watch.jsonl").open("a") as out:
            out.write(json.dumps(dict(utc=time.time(), boards={name: seen.get(name) for name in names})) + "\n")
        print(extremes(len(names), seen), flush=True)
        for name in names:
            missed[name] = 0 if name in seen else missed[name] + 1
            why = fault(seen.get(name), missed[name])
            if why:
                print("%s: %s" % (name, why), file=sys.stderr)
                raise SystemExit(1)
        if args.once and not any(missed.values()):      # A missed board gets its second sample.
            return
        time.sleep(args.interval)
        if not window():
            print("The window is closed.")
            return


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
    state = "open" if record else "half closed" if names else "none"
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
        return act(args)
    try:
        manage.when_free(lambda: act(args))
    except BlockingIOError:
        raise SystemExit("Controller busy: a workload or configuration run holds the lock. Retry later.") from None


if __name__ == "__main__":
    os.umask(0o077)
    main()

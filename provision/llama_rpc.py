"""./fleet llama-rpc status | start | stop | plan: an opt-in llama.cpp RPC window on a few healthy Pi boards.

A window is a maintenance state, not a workload: no request, no receipt, no soak. start needs the
operator's hold on Pi dispatch (./fleet drain-pi), drains each chosen board with its own marker and starts
the pinned server through the protected root play. stop ends every server, restores each board, checks it
and removes only the drains start wrote. plan prints the coordinator's command line; nothing here ever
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
import subprocess
import time

from inventory import POOL, atomic
import llama_rpc_control as control
import llama_rpc_plan as planner
import manage
import swap_off
import tolerance

MARK = "Ansible maintenance: llama-rpc window\n"
FOLDER = "llama-rpc"
PILOT = 4                           # Boards a window may take without --beyond-pilot.
MOST = planner.MAX_RPC_DEVICES      # llama.cpp at the pinned commit aborts with a 16th server.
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


def installed(sha256):
    """Refuse before any drain when the protected copies are not this checkout's or the pinned build."""
    for name in FILES:
        try:
            same = (INSTALLED / name).read_bytes() == (manage.HERE / name).read_bytes()
        except OSError:
            same = False
        if not same:
            raise SystemExit("The protected copy of " + name + " under " + str(INSTALLED) +
                             " differs from this checkout. Install it first (MANAGEMENT.md, \"llama.cpp RPC window\").")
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
    """{name: the board's own report}, read live over the unprivileged account. Unreached boards are absent."""
    if not names:
        return {}
    folder = manage.new_dir("llama-rpc-check")
    ok = manage.play("llama_rpc_check", names, folder)
    rows = {name: manage.read(folder / (name + ".json")) for name in ok}
    return {name: row for name, row in rows.items() if row}


def unfit(name, record, status, row):
    """Why this board is not a healthy, idle board a window may take, or None."""
    if status != "ready":
        return "not ready (" + status + ")"
    why = swap_off.blocker(name, record, status, row, ())
    if why:
        return why
    if tolerance.tolerated(name):
        return "admitted only by power tolerance"
    if row.get("flags") != "throttled=0x0":
        return "power or throttle history on this boot"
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


def choose(args, db, members):
    reasons = {name: unfit(name, db[name], *members[name]) for name in db}
    if args.boards:
        unknown = [name for name in args.boards if name not in db]
        if unknown or len(set(args.boards)) != len(args.boards):
            raise SystemExit("Expected distinct enrolled board names.")
        bad = {name: reasons[name] for name in args.boards if reasons[name]}
        if bad:
            raise SystemExit("\n".join(["Not started. Boards left out:"] +
                                       ["  %s: %s" % item for item in sorted(bad.items())]))
        return list(args.boards)
    fit = sorted((name for name in db if not reasons[name]),
                 key=lambda name: (-members[name][1]["available"], name))    # Most free memory first.
    if len(fit) < args.count:
        raise SystemExit("Not started: %d healthy idle boards, %d asked for." % (len(fit), args.count))
    return fit[:args.count]


def start(args):
    coordinator = ipaddress.IPv4Address(args.coordinator)
    if not coordinator.is_private or coordinator.is_loopback:
        raise SystemExit("The coordinator is a private address on the management LAN.")
    wanted = len(args.boards) if args.boards else args.count
    if not 1 <= wanted <= MOST:
        raise SystemExit("A window takes 1 to %d boards: llama.cpp at the pinned commit accepts no more." % MOST)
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
        result = planner.plan(summary, ["%s:%d" % (board["address"], record["port"]) for board in record["boards"]],
                              context=args.context, batch=args.batch, model=args.model)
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
    begin.add_argument("--beyond-pilot", action="store_true", help="allow more than %d boards" % PILOT)
    size = sub.add_parser("plan")
    source = size.add_mutually_exclusive_group(required=True)
    source.add_argument("--summary", type=Path, help="output of llama_rpc_plan.py summarize")
    source.add_argument("--gguf", type=Path, help="a GGUF file on this host")
    size.add_argument("--model", default="MODEL.gguf", help="the model's path on the coordinator")
    size.add_argument("--context", type=int, default=2048)
    size.add_argument("--batch", type=int, default=64, choices=planner.BATCHES)
    args = parser.parse_args(argv)
    act = dict(status=status, start=start, stop=stop, plan=plan)[args.action]
    if args.action in ("status", "plan"):       # Read-only on the boards: no lock.
        return act(args)
    try:
        manage.when_free(lambda: act(args))
    except BlockingIOError:
        raise SystemExit("Controller busy: a workload or configuration run holds the lock. Retry later.") from None


if __name__ == "__main__":
    os.umask(0o077)
    main()

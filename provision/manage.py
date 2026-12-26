"""Operator interface and first-contact Ansible reconciliation."""
import argparse
import collections
import contextlib
import csv
import io
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import traceback

import spool
import indicators
import tolerance
from power_window import GOOD_SECONDS, power_ok

from inventory import POOL, ROOT, atomic, records
from observations import alerts, observe
from native import native_check
from verify_batch import pilot

HERE = Path(__file__).resolve().parent
POLICY = ("apply.yml", "ansible.cfg", "inventory.py", "greybeard-checkin.service",
          "checkin.py", "power_window.py", "batch_worker.py", "pilot_worker.py", "../cluster/rehearse.py")
PACKAGES = {
    "bluez": "5.82-1.1+rpt3",
    "libbluetooth3": "5.82-1.1+rpt3",
    "libtalloc2": "2:2.6.0+samba4.22.11+dfsg-0+deb13u3",
    "libwbclient0": "2:4.22.11+dfsg-0+deb13u3",
}


def policy():
    h = hashlib.sha256()
    for path in [HERE / p for p in POLICY] + [POOL / "known.json"]:
        h.update(hashlib.sha256(path.read_bytes()).digest())
    return h.hexdigest()


def read(path):
    try:
        return json.loads(path.read_bytes())
    except FileNotFoundError:
        return {}


LINKS = ("100", "1000")      # Mb/s, full duplex: the 100 Mb/s switches, and a board moved to a gigabit port.


def valid(rec, row, now):
    try:
        return (
            row["name"] == rec["name"] and row["mac"] == rec["mac"] and row["boot"]
            and row["model"].startswith("Raspberry Pi 4 Model B") and row["arch"] == "aarch64"
            and row["cpus"] == 4 and row["kib"] >= 800000 and row["available"] > 131072
            and row["swap"] == 0 and tolerance.admit(rec["name"], row)
            and 0 < int(row["temp"]) < 75000 and row["synced"] == "yes"
            and row["speed"] in LINKS and row["duplex"] == "full" and row["carrier"] == "1"
            and row["worker"] == "inactive" and row["checkin"] == "active"
            and row["linger"] == "yes" and row["ready"] == "verified" and row["gpio"]
            and row["free"] > 2**30 and row["root"] > 20 * 2**30
            and row["cloud"] in ("done", "degraded-netplan-module")
            and row["code"] == pilot.build() and -30 <= now - row["now"] < 1000
            and all(row["versions"][pkg] == "install ok installed|arm64|" + ver
                    for pkg, ver in PACKAGES.items()))
    except (ValueError, KeyError, TypeError):
        return False


def roster():
    return {row["name"]: row for row in records(POOL / "enrolled")}


def state():
    now = time.time()
    desired = policy()
    result = {}
    for name, rec in roster().items():
        file = name + ".json"
        seen = read(POOL / "seen" / file)
        facts = read(POOL / "snapshots" / file)
        applied = read(POOL / "managed" / file)
        if not seen or now - seen["checked_in"] > 450 or seen["boot"] != facts.get("boot"):
            status = "offline"
        elif (POOL / "power-hold" / name).exists() and not tolerance.tolerated(name):
            status = "held"
        elif (POOL / "drain" / name).exists():
            status = "drained"
        elif (not tolerance.admit(name, facts) or not facts.get("temp", "").isdigit()
              or not 0 < int(facts["temp"]) < 75000 or facts.get("swap") != 0
              or facts.get("available", 0) <= 131072):
            status = "held"
        elif ((POOL / "admin.json").exists() and
              indicators.confirmed(rec, facts).get("mode") not in
              (("off", "flash") if tolerance.tolerated(name) else ("off",))):
            status = "awaiting_admin"
        elif applied.get("boot") != facts["boot"] or applied.get("policy") != desired:
            status = "pending"
        elif not applied.get("smoke") or not valid(rec, facts, now):
            status = "held"
        else:
            status = "ready"
        result[name] = (status, facts)
    return result


def export_inventory():
    """Write an operator-only roster. Include no login credentials or public key material."""
    members, current = state(), roster()
    fields = ("worker", "address", "mac", "state", "last_checkin_utc", "origin", "model",
              "memory_kib", "arch", "cpus", "kernel", "python", "speed_mbps", "duplex",
              "clock_synced", "temp_c", "throttle", "boot_report", "workload_checks", "root_confirmed", "red_led")
    fp = io.StringIO(newline="")
    writer = csv.writer(fp)
    writer.writerow(fields)
    for name, (status_name, row) in members.items():
        record = current[name]
        check = read(POOL / "seen" / (name + ".json"))
        when = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(check["checked_in"])) if check else ""
        receipt = read(POOL / "managed" / (name + ".json"))
        checks = receipt.get("smoke", {}).get("conditions", 0) if (
            receipt and row.get("boot") and receipt.get("boot") == row["boot"]
            and receipt.get("policy") == policy()) else 0
        proof = indicators.confirmed(record, row) if status_name != "offline" else {}
        values = (name, record["address"], record["mac"], status_name, when,
                  record.get("source"), row.get("model"), row.get("kib"), row.get("arch"),
                  row.get("cpus"), row.get("kernel"), row.get("python"), row.get("speed"),
                  row.get("duplex"), row.get("synced"), int(row["temp"])/1000 if row.get("temp") else "",
                  row.get("flags"), row.get("cloud"), checks, bool(proof), proof.get("mode"))
        writer.writerow([safe_cell(value) for value in values])
    atomic(POOL / "workers.csv", fp.getvalue())
    return dict(workers=len(members), private_file="local/controller/workers.csv")


def safe_cell(value):
    # Treat returned data as plain text even if a spreadsheet opens the file.
    text = "" if value is None else str(value).replace("\n", " ").replace("\r", " ")
    return "'" + text if text.lstrip().startswith(("=", "+", "-", "@")) else text


def status():
    members = state()
    counts = collections.Counter(v[0] for v in members.values())
    cfg = read(POOL / "listener.json")
    db = roster()
    lamps = collections.Counter(indicators.confirmed(db[n], facts).get("mode")
                                for n, (status_name, facts) in members.items()
                                if status_name != "offline" and n in db)
    return dict(expected=80, enrolled=len(members), missing=80-len(members),
                root_confirmed=sum(lamps[m] for m in ("on", "off", "flash")),
                red_off=lamps["off"], red_flashing=lamps["flash"],
                red_on=lamps["on"], awaiting_admin=counts["awaiting_admin"],
                checked_in=len(members)-counts["offline"],
                workload_verified=sum(read(POOL / "managed" / (name + ".json")).get("smoke", {})
                                      .get("conditions") == 4 and s == "ready"
                                      for name, (s, _) in members.items()),
                **{k: counts[k] for k in ("ready", "pending", "held", "offline", "drained")},
                firmware_alerts=dict(collections.Counter(alert for _, row in members.values()
                                                         if row for alert in alerts(row.get("flags")))),
                known_boot_warnings=sum(v.get("cloud") == "degraded-netplan-module"
                                        for _, v in members.values()),
                enrollment_window_open=bool(cfg.get("invitation") and time.time() < cfg["expires"]),
                released_policy=(read(POOL / "release").get("policy") == policy()))


@contextlib.contextmanager
def exclusive(name):
    with (POOL / (name + ".lock")).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def new_dir(label):
    return Path(tempfile.mkdtemp(prefix=label + "-", dir=POOL))


def halted_run(cmd, env, log, timeout, halt):
    """subprocess.run for a play that may be cut short: when the halt event is set, the local ansible and
    its ssh children are ended. That stops nothing on a board (general_job.interruptible does that)."""
    child = subprocess.Popen(cmd, cwd=ROOT, env=env, stdout=log, stderr=log, start_new_session=True)
    deadline = time.monotonic() + timeout
    try:
        while child.poll() is None and not halt.wait(.2):
            if time.monotonic() >= deadline:
                raise subprocess.TimeoutExpired(cmd, timeout)
        if child.poll() is None:
            os.killpg(child.pid, signal.SIGTERM)
            try:
                child.wait(10)
            except subprocess.TimeoutExpired:
                pass
        return child
    finally:
        try:
            os.killpg(child.pid, signal.SIGKILL)    # Whatever is left of the group, ssh children included.
        except ProcessLookupError:
            pass
        child.wait()


KEEPALIVE = "-o ServerAliveInterval=15 -o ServerAliveCountMax=20"


# One ssh connection per board for the length of one general play: Ansible starts about 8 ssh processes for a
# task, and each made its own handshake. The first opens the connection with every pinned host-key option of
# inventory.py; the others go through it. A socket belongs to one play, account and board (%r@%k: the login
# and the HostKeyAlias), so no later wave can meet it. The options go before the inventory's ControlMaster=no
# (ssh keeps the first value it sees), so they start with the inventory's own ansible_ssh_args, which the
# extra variable replaces.
SSH_ARGS = "-F /dev/null -oConnectTimeout=6"
SOCKET_HOME = "/run/user/%d" % os.geteuid()     # Private, in RAM, and short.
SOCKET_NAME_MAX = 32 + 1 + 15                   # The longest login, "@", a worker name.
SOCKET_PATH_MAX = 107 - 17                      # sun_path less its NUL and the suffix ssh binds under first.
PERSIST = 60                                    # Seconds an unused connection stays, if nobody ends it.


def socket_folder():
    """A new private folder for one play's sockets, or None: the play then shares no connection."""
    try:
        info = os.lstat(SOCKET_HOME)
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077
                or len(os.fsencode(SOCKET_HOME)) + len("/gb-ssh-12345678/") + SOCKET_NAME_MAX > SOCKET_PATH_MAX):
            return None
        return tempfile.mkdtemp(prefix="gb-ssh-", dir=SOCKET_HOME)
    except OSError:
        return None


def end_sharing(folder):
    """End every process that names this play's folder, then remove it. An ssh that shares its connection
    leaves the play's process group, so killing the group does not reach it. Its title or its arguments
    hold the socket path. Looks again until none is left: one may have been forking."""
    marker, deadline = os.fsencode(folder), time.monotonic() + 10
    while time.monotonic() < deadline:
        found = False
        for entry in Path("/proc").iterdir():
            try:
                if entry.name.isdigit() and marker in (entry / "cmdline").read_bytes():
                    found = True
                    os.kill(int(entry.name), signal.SIGKILL)
            except OSError:     # Ended meanwhile, or not ours to read.
                pass
        if not found:
            break
        time.sleep(.02)
    shutil.rmtree(folder, ignore_errors=True)


def play(what, names, folder, extra=(), halt=None):
    if not names or not set(names) <= roster().keys() or len(names) != len(set(names)):
        raise ValueError("Require distinct enrolled workers")
    selected = folder / "selected"
    selected.write_text("\n".join(sorted(names)) + "\n")
    # A general wave waits up to an hour. By default Ansible asks every 1 ms whether a task has ended, which
    # cost Saga 3 of its 6 cores with 14 waves open. dispatch.cfg is ansible.cfg with a slower interval;
    # ansible.cfg itself is inside the policy digest.
    wave = what in ("general", "general_slots")     # general_slots.yml: the same wave, into board slots.
    config = "dispatch.cfg" if wave else "ansible.cfg"
    env = dict(os.environ, ANSIBLE_CONFIG=str(HERE / config),
               ANSIBLE_HOME=str(POOL / "ansible-home"),
               ANSIBLE_LOCAL_TEMP=str(POOL / "ansible-home/tmp"),
               ANSIBLE_NOCOLOR="1", ANSIBLE_FORCE_COLOR="0")
    env["PATH"] = str(POOL / "venv/bin") + os.pathsep + env["PATH"]
    cmd = [str(POOL / "venv/bin/ansible-playbook"), str(HERE / (what + ".yml")),
           "--limit", "@" + str(selected), "--forks", str(min(80 if wave or what in ("matrix", "general_stop") else 16, len(names))),
           "-e", "evidence_dir=" + str(folder), *extra]
    # A board that loses power ends its session after a minute, not at the play's timeout. Given here and
    # not in ansible.cfg or inventory.py, which are inside the policy digest.
    # About five minutes: a switch that reboots must not end every session.
    env["ANSIBLE_SSH_EXTRA_ARGS"] = env["ANSIBLE_SFTP_EXTRA_ARGS"] = KEEPALIVE
    sockets = None
    if wave:
        env["PYTHONUNBUFFERED"] = "1"   # Each line reaches the log at once: general_flow.Flow.land reads it.
        sockets = socket_folder()
    if sockets:
        cmd += ["-e", json.dumps(dict(ansible_ssh_args="%s -oControlMaster=auto -oControlPersist=%d -oControlPath=%s/%%r@%%k"
                                      % (SSH_ARGS, PERSIST, sockets)))]
    start = time.time()
    try:
        (folder / "start").write_text(str(start))
        with (folder / "log").open("wb") as log:
            timeout = (1500 if what == "matrix" else 4500 if wave else 120 if what == "general_stop" else
                       360 + 20 * len(names) + (1200 * ((len(names) + 15) // 16) if what == "kg7hf" else 0))
            if halt is None:
                child = subprocess.run(cmd, cwd=ROOT, env=env, stdout=log, stderr=log, timeout=timeout)
            else:
                child = halted_run(cmd, env, log, timeout, halt)
    finally:
        if sockets:
            end_sharing(sockets)
    (folder / "finish").write_text(str(time.time()))
    result = {}
    for line in (folder / "log").read_text(errors="replace").splitlines():
        m = re.match(r"^(gb-[a-f0-9]{12})\s+:\s+ok=", line)
        if m and m[1] in names:
            fields = {k: int(v) for k, v in re.findall(r"(\w+)=(\d+)", line)}
            if (fields.get("ok", 0) and fields.get("unreachable") == fields.get("failed") == 0
                    and not fields.get("ignored") and not fields.get("rescued")):
                result[m[1]] = fields["changed"]
    if child.returncode and len(result) == len(names) and not (halt and halt.is_set()):
        raise RuntimeError("Ansible returned inconsistent results")
    return result


def smoke_manifest():
    from batch import spec_for
    # A runtime change is a new experiment build requiring review.
    spec = spec_for("3.13.5")
    tasks = spec["tasks"][:4]
    return dict(digest=pilot.digest(pilot.canonical(spec)), tasks=tasks,
                errors=[pilot.simulate(task) for task in tasks])


def smoke_receipt(file, name, boot, spec, tolerate=False):
    from campaign import check_row
    rows = [json.loads(line) for line in file.read_bytes().splitlines()]
    if len(rows) != 4:
        raise ValueError("Incomplete synthetic admission test")
    for row, task, errors in zip(rows, spec["tasks"], spec["errors"]):
        check_row(row, task, spec["digest"], name, dict(boot=boot), tolerate)
        if row["errors"] != errors:
            raise ValueError("Synthetic admission result differs from controller replay")
    return dict(conditions=4, bits=400000, source=spec["digest"],
                peak_c=max(r["after"]["temp"] for r in rows)/1000)


def power_candidates(members):
    """Refresh held nodes when their boot-relative recovery can be due."""
    db = roster()
    now = time.time()
    candidates = []
    for name, (stage, row) in members.items():
        if stage != "held" or not indicators.release_markers(name, row):
            continue
        if indicators.confirmed(db[name], row).get("mode") != "flash":
            continue
        # This estimate only schedules a probe. Live probes before and after
        # load must both prove the interval with the Pi's own monotonic clock.
        detail = row.get("power") or {}
        last = detail.get("restored", 0)
        wait = max(0, GOOD_SECONDS - (detail.get("uptime", GOOD_SECONDS) - last))
        if not power_ok(row, returning=True) and row.get("now", 0) + wait > now:
            continue
        candidates.append(name)
    return sorted(candidates, key=lambda n: members[n][1].get("now", 0))[:16]


def returnable(name, db, members):
    stage, row = members[name]
    if (stage != "held" or not power_ok(row, returning=True)
            or indicators.confirmed(db[name], row).get("mode") != "flash"):
        return []
    return indicators.release_markers(name, row)


def apply(names, *, recovering=False, held=False):
    """held: the caller already holds the workload lock (the Pi lane's own chores while it dispatches)."""
    if not names:
        return dict(configured=0, changed=0, failed=0)
    with exclusive("configure"), contextlib.nullcontext() if held else exclusive("workload"):
        if recovering:
            db = roster()
            _, eligible = audit(names)
            initial = state()
            holds = {n: returnable(n, db, initial) for n in eligible}
            names = [n for n in eligible if holds[n]]
            if not names:
                return dict(configured=0, changed=0, failed=0, recovered=0)
        folder = new_dir("apply")
        before = {n: read(POOL / "seen" / (n + ".json")).get("boot") for n in names}
        version = policy()
        smoke = smoke_manifest()
        marked = sorted(tolerance.marked() & set(names))
        ok = play("apply", names, folder, ("-e", "smoke_digest=" + smoke["digest"],
                                           "-e", json.dumps(dict(tolerate_power=marked))))
        if version != policy():
            raise ValueError("Policy changed during deployment")
        managed = POOL / "managed"
        managed.mkdir(mode=0o700, exist_ok=True)
        confirmed = {}
        for name, changes in ok.items():
            seen = read(POOL / "seen" / (name + ".json"))
            if seen and (not before[name] or seen["boot"] == before[name]):
                try:
                    result = smoke_receipt(folder / (name + ".smoke"), name, seen["boot"], smoke,
                                           tolerance.tolerated(name))
                except (ValueError, TypeError, KeyError, OSError):
                    continue
                atomic(managed / (name + ".json"), json.dumps(
                    dict(boot=seen["boot"], policy=version, utc=time.time(), changed=changes,
                         smoke=result, evidence=str(folder))))
                confirmed[name] = changes
        # Admission is a write path: log the boards it admitted only by operator tolerance.
        tolerance.note({n: ("ready", read(POOL / "snapshots" / (n + ".json"))) for n in confirmed}, "admission")
        result = dict(configured=len(confirmed), changed=sum(confirmed.values()),
                      failed=len(names) - len(confirmed))
        if recovering and confirmed:
            _, eligible = audit(list(confirmed))
            final = state()
            current = roster()
            if policy() != version or read(POOL/"release").get("policy") != version:
                raise ValueError("Unreleased policy during power recovery")
            recovered = []
            for name in eligible:
                row = final[name][1]
                if (current.get(name) != db[name] or before[name] != row["boot"]
                        or initial[name][1]["boot"] != row["boot"]
                        or returnable(name, db, final) != holds[name]
                        or not valid(db[name], row, time.time())):
                    continue
                receipt = dict(utc=time.time(), boot=row["boot"], seconds=GOOD_SECONDS,
                               flags=row["flags"], power=row["power"], controls=4)
                atomic(folder/(name+".recovery"), json.dumps(receipt))
                # Remove the actual power hold last. A current, protected
                # PWR-off receipt is still required before scheduling.
                for marker in holds[name]:
                    marker.rename(folder/(name+"."+marker.parent.name))
                recovered.append(name)
            result["recovered"] = len(recovered)
            indicators.send()
        atomic(folder / "summary", json.dumps(result))
        atomic(POOL / "latest-apply", str(folder))
        return result


def current_preflight(member, probe, latest, now):
    """Allow a newer healthy observation of the very same boot to race the play."""
    return (valid(member, probe, now) and valid(member, latest, now)
            and latest["now"] >= probe["now"]
            and all(probe.get(k) and probe[k] == latest.get(k)
                    for k in ("boot", "serial", "machine", "card", "python", "kernel")))


def audit(names):
    folder = new_dir("health")
    ok = play("verify", names, folder)
    saved = read(folder / "all.json")
    for name, text in saved.items():        # Only the boards that answered.
        atomic(folder / (name + ".json"), text + "\n")
    current = roster()
    rows = {n: read(folder / (n + ".json")) for n in ok}
    for key in ("machine", "serial", "boot", "name", "card", "mac"):
        if len({row.get(key) for row in rows.values() if row.get(key)}) != len(rows):
            raise ValueError("Incomplete or repeated " + key)
    qualified = []
    for name, row in rows.items():
        if row.get("name") != name or row.get("mac") != current[name]["mac"]:
            raise ValueError("Unexpected worker identity")
        # Preserve a negative preflight immediately, even if the campaign cannot start.
        observe(POOL, name, row, "audit")
        latest = read(POOL / "snapshots" / (name + ".json"))
        if current_preflight(current[name], row, latest, time.time()):
            qualified.append(name)
    atomic(POOL / "latest-health", str(folder))
    return folder, sorted(qualified)


def distributed_pilot(count):
    # The pilot never carries power tolerance: a marked board joins only on its own evidence.
    names = sorted(k for k, (s, row) in state().items() if s == "ready" and power_ok(row)
                   and (count != 4 or row["flags"] == "throttled=0x0"))[:count]
    if len(names) != count or not 1 <= count <= 64:
        raise ValueError("Insufficient healthy workers or more than 64 workers requested")
    with exclusive("workload"):
        evidence, admitted = audit(names)
        if admitted != names:
            raise ValueError("Preflight health or membership differs")
        folder = new_dir("pilot")
        (folder / "health").write_text(str(evidence))
        ok = play("pilot", names, folder, ("-e", "code_sha=" + pilot.build()))
        if sorted(ok) != names:
            raise ValueError("Incomplete run, see the private pilot directory")
        result = native_check(folder)
        atomic(POOL / f"latest-pilot-{count}", str(folder))
        return result


def reconcile(busy=frozenset(), held=False):
    """busy: boards a running wave occupies, left alone here (held: see apply)."""
    indicators.send()
    if not policy_released():
        return {"policy_update_required": True}
    members = state()
    pending = [n for n, (s, _) in members.items() if s == "pending" and n not in busy]
    due = power_candidates(members) if (POOL / "power-hold").is_dir() else []
    due = [n for n in due if n not in busy]
    recovery = apply(due, recovering=True, held=held) if due else None
    # Give joining groups a turn even when an earlier board needs manual hardware repair.
    def priority(name):
        marker = POOL / "last-attempt" / name
        return marker.stat().st_mtime if marker.exists() else 0
    batch = sorted(pending, key=priority)[:16]
    if not batch:
        return recovery or apply([])
    (POOL / "last-attempt").mkdir(mode=0o700, exist_ok=True)
    for name in batch:
        (POOL / "last-attempt" / name).touch()
    result = apply(batch, held=held)
    if result["configured"]:
        _, qualified = audit(batch)
        result["qualified"] = len(qualified)
    return result


# One lane per hardware class, each with its own lock and its own thread. The arm64 lane holds the
# workload lock the Pi paths (apply, pilot, submit, recovery) have always taken; the x86 lane has its own,
# so a long x86 wave never holds a Pi writer off and a Pi writer never holds an x86 wave off.
LANE_LOCKS = {spool.ARM64: "workload", spool.X86: "workload-x86"}

# A command that needs the workload lock while the Pi lane dispatches asks for it with this marker: the
# running request starts no new task, what runs finishes, and the lock is free before its next pass.
LOCK_WANTED = "lock-wanted"
LOCK_WANTED_FRESH = 30      # Seconds a marker holds without being touched again.
LOCK_WAIT = 7200            # A task may run an hour, so a command waits for the lock up to two.


# The operator's hold on Pi dispatch (./fleet drain-pi and resume-pi), for a restart that loses no task. It
# stays until resume-pi, across restarts: the running request drains and no Pi request is started.
PI_HOLD = "pi-hold"


def pi_held():
    return (POOL / PI_HOLD).exists()


def drain_pi(sleep=time.sleep):
    """Hold Pi dispatch and return once no dispatch has the workload lock. Ctrl-C removes the hold."""
    atomic(POOL / PI_HOLD, json.dumps(dict(utc=time.time())))
    print("Pi dispatch is held. Waiting for the running tasks.", file=sys.stderr, flush=True)
    try:
        while True:
            try:
                with exclusive("workload"):
                    return dict(pi_dispatch="drained", resume="./fleet resume-pi")
            except BlockingIOError:
                sleep(2)
    except KeyboardInterrupt:
        resume_pi()
        print("Interrupted: the hold on Pi dispatch is removed.", file=sys.stderr, flush=True)
        raise SystemExit(130) from None


def pi_hold_age(now=None):
    """Seconds Pi dispatch has been held, or None."""
    try:
        return max(0, (time.time() if now is None else now) - (POOL / PI_HOLD).stat().st_mtime)
    except OSError:
        return None


HOLD_REPORTED = [None]      # when the hold was last logged


def report_hold(clock=time.monotonic):
    """A forgotten hold leaves the fleet idle: say so once an hour."""
    now = clock()
    if HOLD_REPORTED[0] is None or now - HOLD_REPORTED[0] >= REPEAT_EVERY:
        HOLD_REPORTED[0] = now
        print("Pi dispatch is held by the operator for %.1f h; ./fleet resume-pi ends the hold."
              % ((pi_hold_age() or 0) / 3600), flush=True)


def resume_pi():
    (POOL / PI_HOLD).unlink(missing_ok=True)
    return dict(pi_dispatch="resumed")


def lock_wanted():
    try:
        return time.time() - (POOL / LOCK_WANTED).stat().st_mtime < LOCK_WANTED_FRESH
    except OSError:
        return False


def when_free(act, sleep=time.sleep, clock=time.monotonic, wait=None):
    """act(), waiting for the Pi lane to hand the lock over when it is held."""
    deadline = None
    while True:
        try:
            result = act()
        except BlockingIOError:
            if deadline is None:
                deadline = clock() + (LOCK_WAIT if wait is None else wait)
                print("The controller is busy. Asking the Pi lane to drain; waiting.", file=sys.stderr, flush=True)
            if clock() >= deadline:
                (POOL / LOCK_WANTED).unlink(missing_ok=True)
                raise
            (POOL / LOCK_WANTED).touch()
            sleep(2)
            continue
        except BaseException:   # The command is over, refused or not: hand the lock back at once.
            (POOL / LOCK_WANTED).unlink(missing_ok=True)
            raise
        (POOL / LOCK_WANTED).unlink(missing_ok=True)
        return result


class PiFlow:
    """What continuous dispatch reads and does between tasks (spool.PiSession)."""

    def state(self):
        return state()

    def facts(self, name):
        return read(POOL / "snapshots" / (name + ".json"))

    def released(self, version):
        return policy_released() and policy() == version

    def lock_wanted(self):
        return lock_wanted()

    def held(self):
        return pi_held()

    def chores(self, busy, claim, unclaim):
        if policy_released():
            result = reconcile(busy=busy(), held=True)
            if result.get("configured") or result.get("failed"):
                print(json.dumps(result), flush=True)
        import swap_recovery
        swap_recovery.step(claim=claim, unclaim=unclaim, held=True)


def policy_released():
    """True when the running policy is the approved release: the test reconcile makes. A lane checks it
    itself before it consumes, so no lane runs under a release the operator has not approved, at startup
    or when it is the only lane running."""
    return read(POOL / "release").get("policy") == policy()


REPORTED = {}      # (lane, error, message) -> [last printed, repeats since]
REPEAT_EVERY = 3600


def report_fault(lane, exc, now=None):
    """The full traceback, once per distinct error per REPEAT_EVERY seconds; between times a repeat is counted."""
    now = time.time() if now is None else now
    key = (lane, type(exc).__name__, str(exc)[:200])
    last, repeats = REPORTED.get(key, (None, 0))
    if last is not None and now - last < REPEAT_EVERY:
        REPORTED[key] = (last, repeats + 1)
        return False
    REPORTED[key] = (now, 0)
    head = "Reconciliation deferred" if lane == spool.ARM64 else "Lane deferred"
    again = " (%d repeats since the last report)" % repeats if repeats else ""
    print(head, lane, type(exc).__name__ + again, flush=True)
    print("".join(traceback.format_exception(exc)), end="", flush=True)
    return True


def lane_pass(lane):
    """One pass of one lane: returns the seconds to wait before its next. The arm64 lane also
    reconciles the Pis (enrolment, health, power); the x86 lane never touches a Pi. Each lane checks the
    policy release itself. Anything that goes wrong in a lane is reported with its traceback and retried
    by that lane alone."""
    try:
        delay = 15
        if lane == spool.ARM64:
            result = reconcile()
            if result.get("configured") or result.get("failed"):
                print(json.dumps(result), flush=True)
            delay = 90 if result.get("failed") else 15
            if (POOL / "admin.json").is_file() and policy_released() and not pi_held():
                import swap_recovery    # Between two requests' dispatches: one step; the reboot is its own thread.
                swap_recovery.step()
        if lane == spool.ARM64 and pi_held():
            report_hold()
            return delay
        if lane == spool.ARM64 and lock_wanted():
            return 5    # A command is waiting for the lock: leave it free.
        if (spool.next_job(lane) or spool.soak_due(policy(), lane)) and policy_released():
            with exclusive(LANE_LOCKS[lane]):
                if lane == spool.ARM64:
                    from campaign import submit
                    spool.consume(policy(), state(), audit, submit, lane=lane, live=PiFlow())
                else:
                    spool.consume(policy(), {}, None, None, lane=lane)
                    import general_job
                    delay = general_job.x86_class(lane=True).pace(delay)    # Short tasks: come back when one is due.
        return delay
    except Exception as exc:  # noqa: BLE001  a lane never ends because it, or the other lane, had a bad pass
        report_fault(lane, exc)
        return 60


def watch(lanes=None, sleep=time.sleep, stop=None, poll=0.5):
    """Run the lanes, one thread each, until stopped. A lane that is in a long wave (a detached x86 task
    can take hours) holds only its own thread. Returns 0 when stopped, 1 when a lane thread died before
    that, so the service exits non-zero and systemd restarts it."""
    import threading
    stop = stop or threading.Event()

    def run(lane):
        while not stop.is_set():
            sleep(lane_pass(lane))

    threads = [threading.Thread(target=run, args=(lane,), name="lane-" + lane)
               for lane in ((lanes,) if isinstance(lanes, str) else lanes or spool.LANES)]
    for thread in threads:
        thread.start()
    failed = False
    try:
        while any(t.is_alive() for t in threads):
            if not stop.is_set() and not all(t.is_alive() for t in threads):
                failed = True
                print("A lane thread died: stopping the manager", flush=True)
                break
            stop.wait(poll)
    except KeyboardInterrupt:
        pass
    stop.set()
    for thread in threads:
        thread.join()
    return 1 if failed else 0


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("status", "inventory", "enqueue", "jobs", "result", "stop", "activate", "apply", "verify", "pilot",
                                           "watch", "reconcile", "submit", "recovery",
                                           "drain-pi", "resume-pi"))
    parser.add_argument("--lane", choices=spool.LANES, help="watch: run one hardware class's lane only (default both)")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--job", help="Queued campaign ID")
    parser.add_argument("--issue", type=int, choices=(5, 6), help="Reviewed workload for enqueue")
    parser.add_argument("--workload", help="Registered general-runner workload (project/job-name) for enqueue")
    args = parser.parse_args()
    if args.lane is not None and args.action != "watch":
        parser.error("--lane applies to watch only")
    if (args.issue is not None or args.workload is not None) and args.action != "enqueue":
        parser.error("--issue and --workload apply to enqueue only")
    if args.action == "watch":
        raise SystemExit(watch(args.lane))     # never on to the submit below, however watch ends
    if args.action == "status":
        result = status()
    elif args.action == "enqueue":
        result = spool.enqueue(policy(), args.issue, args.workload)
    elif args.action == "jobs":
        result = {"jobs": [spool.report(key) for key in spool.ids()[-10:]]}
    elif args.action == "result":
        if not args.job:
            parser.error("Use --job with a queued campaign ID")
        result = spool.report(args.job)
    elif args.action == "stop":
        if not args.job:
            parser.error("Use --job with a general-runner request ID")
        import stow  # Writes the stop marker only; the manager ends the request at its next wave boundary.
        result = stow.request_stop(args.job)
    elif args.action == "drain-pi":
        result = drain_pi()
    elif args.action == "resume-pi":
        result = resume_pi()
    elif args.action == "inventory":
        result = export_inventory()
    elif args.action == "activate":
        atomic(POOL / "release", json.dumps(dict(policy=policy(), utc=time.time())))
        result = when_free(reconcile)
    elif args.action == "reconcile":
        result = when_free(reconcile)
    elif args.action == "apply":
        result = when_free(lambda: apply([n for n, (s, _) in state().items() if s in ("pending", "ready")]))
    elif args.action == "verify":
        names = list(roster())
        _, qualified = audit(names)
        result = dict(qualified=len(qualified), failed=len(names)-len(qualified))
    elif args.action == "pilot":
        result = when_free(lambda: distributed_pilot(args.workers))
    else:
        from campaign import submit

        def campaign():
            with exclusive("workload"):
                return submit(state(), audit, recovery=args.action == "recovery")
        result = when_free(campaign)
    print(json.dumps(result, sort_keys=True))
    if result.get("failed") or result.get("policy_update_required"):
        raise SystemExit(1)


if __name__ == "__main__":
    main()

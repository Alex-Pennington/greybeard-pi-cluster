"""The x86 worker class: pinned probes, admission, its own role and the synthetic control.

Nothing here feeds the Pi role fingerprint, the issue 5 and 6 pins or the synthetic build pin.
x86 hosts never enter enrolled/, so manage.state(), the REPLAY and MATRIX adapters and the
Pi synthetic campaign cannot see them. Evidence stays under local/controller/x86/.
"""
import argparse
import collections
import concurrent.futures
import contextlib
import fcntl
import getpass
import hashlib
import json
import math
import os
from pathlib import Path
import queue
import re
import shlex
import signal
import subprocess
import sys
import tempfile
import time

import x86_hosts
from x86_hosts import HW_CLASS, SLOT_CPU_QUOTA, SLOT_MEMORY_MAX, records

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path += [str(ROOT / "cluster"), str(ROOT / "reference")]
import rehearse  # noqa: E402
import pilot  # noqa: E402

ARCH = "x86_64"
WORKLOAD = "synthetic-BPSK-AWGN-1024-v1/x86"
# Every file that shapes what an x86 host runs or how it is reached. `x86 activate` approves it.
ROLE = ("x86_role.yml", "x86_worker.py", "x86_probe.py", "x86_slot.py", "x86_hosts.py", "x86_inventory.py",
        "../cluster/rehearse.py", "../reference/pilot.py", "../reference/audit.py")
# Staged on the host by the role, hashed there by x86_probe.code() and, before every slot, by
# x86_slot.verified() against code_hash(). Same order on both sides.
CODE = ("x86_worker.py", "../cluster/rehearse.py", "../reference/pilot.py", "../reference/audit.py")
TEMP_LIMIT = 75000          # The Pi limit, applied only when the host exposes a sensor.
MIN_MBPS = 100
FRESH_SECONDS = 1000
HOST_RESERVE_KIB = 4 << 20  # 4 GiB kept for the host's own services.
SLOT_KIB = 512 << 10        # Matches SLOT_MEMORY_MAX.
NOT_APPLICABLE = ("power", "gpio", "led", "sd_card")
ROLE_CHECKS = ("boot", "role", "code", "smoke")
SLICE = 8
PLAY_SECONDS = 600
REFRESH_SECONDS = 200       # No new probe starts after this. Each probe is capped at 40 s.
REPLAYED = (0, 1, 2, 3, 1020, 1021, 1022, 1023)
SLOT_TASKS_MAX = 32
# Every slot, the role's smoke and the probe's check run as a transient user service under these
# properties, in the dedicated account's user manager, and then under x86_slot's Landlock ruleset.
# Only properties a confined process can be seen to obey are listed; x86_slot.check() observes
# each one. On a host that restricts unprivileged user namespaces a user manager starts the unit
# without PrivateNetwork, ProtectSystem or ProtectHome in force and ignores IPAddressDeny without
# root, so they are left out. Network isolation is by seccomp alone: @network-io is removed, so
# socket() and socketpair() fail with EPERM for every address family, which is what blocks UDP,
# pathname unix sockets and netlink; Landlock has no rule for them. io_uring, which has its own
# socket and connect operations the filter cannot see, is denied outright. Landlock adds a second
# layer for TCP only (every bind and connect denied), denies every write outside the slot's
# work directory, and scopes signals and abstract unix sockets to the slot's own domain. SysV IPC
# and POSIX message queues, which could reach another process of the account, are denied. The
# Landlock syscalls are allowed by name because @system-service lacks them. One syscall, group or
# variable per property, so the probe can validate each one. A drop-in, a manager environment
# variable or a preloaded library can still strip a property before the launcher runs, so the
# launcher verifies them itself and refuses with x86_slot.REFUSED (x86_slot.selfcheck).
# RuntimeMaxSec ends a slot the controller has lost (an SSH drop leaves a --wait unit running);
# dispatch also stops the unit when its call fails or times out.
SLOT_RUNTIME_MAX = 240
SLOT_TIMEOUT = 300           # The controller's SSH wait for one slot. Longer than RuntimeMaxSec.
CONFINEMENT = (
    "PrivateUsers=yes", "NoNewPrivileges=yes", "RestrictNamespaces=yes",
    "RestrictAddressFamilies=AF_UNIX", "SystemCallArchitectures=native",
    "SystemCallFilter=@system-service", "SystemCallFilter=landlock_create_ruleset",
    "SystemCallFilter=landlock_add_rule", "SystemCallFilter=landlock_restrict_self",
    "SystemCallFilter=~@network-io", "SystemCallFilter=~@keyring",
    "SystemCallFilter=~io_uring_setup", "SystemCallFilter=~io_uring_enter",
    "SystemCallFilter=~io_uring_register", "SystemCallFilter=~shmget",
    "SystemCallFilter=~msgget", "SystemCallFilter=~semget", "SystemCallFilter=~mq_open",
    "SystemCallErrorNumber=EPERM",
    "MemoryDenyWriteExecute=yes", "RestrictSUIDSGID=yes", "KeyringMode=private",
    "LockPersonality=yes", "UnsetEnvironment=LD_PRELOAD", "UnsetEnvironment=LD_LIBRARY_PATH",
    "UnsetEnvironment=LD_AUDIT", "UnsetEnvironment=GLIBC_TUNABLES",
    "CPUQuota=" + SLOT_CPU_QUOTA, "MemoryMax=" + SLOT_MEMORY_MAX, "MemorySwapMax=0",
    "TasksMax=" + str(SLOT_TASKS_MAX), "RuntimeMaxSec=" + str(SLOT_RUNTIME_MAX),
    "TimeoutStopSec=10")
# The launcher's exit status when the unit's confinement differs from CONFINEMENT. A slot that
# exits with it marks its host faulted: the host is held until `./fleet x86 clear NAME`.
REFUSED = 71
UNIT = ("/usr/bin/systemd-run", "--user", "--wait", "--pipe", "--quiet", "--collect", "--same-dir")
# Every remote command runs under this prefix: an empty environment, a fixed PATH, and the
# runtime directory systemctl --user and systemd-run need to find the user manager.
CLEAN_ENV = ('exec /usr/bin/env -i PATH=/usr/bin:/bin '
             'XDG_RUNTIME_DIR=/run/user/"$(/usr/bin/id -u)" ')
# The home layout the probe must observe. "root": owned by root and not group or world
# writable. "user": owned by the slot account. "absent": does not exist.
HOME_LAYOUT = {".": "root", ".ssh": "root", ".ssh/authorized_keys": "root", ".ssh/rc": "absent",
               ".config": "root", ".config/systemd": "root", ".config/systemd/user": "root",
               ".pam_environment": "root", ".local": "root",
               ".local/share": "root", ".local/lib": "root", ".local/state": "root",
               ".cache": "root", ".local/lib/greybeard-x86": "user", "scratch": "user"}
# The slot account's user manager environment, as `systemctl --user show-environment` reports it
# on Munin after host setup. The probe writes the account's own home, name and uid as {home},
# {user} and {uid}. Anything added (`systemctl --user set-environment`, an import from a desktop
# service) holds the host: the manager's environment reaches every slot.
MANAGER_ENV = {
    "HOME": "{home}", "LANG": "en_US.UTF-8", "LOGNAME": "{user}", "USER": "{user}",
    "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:/usr/games:"
            "/usr/local/games:/snap/bin:/snap/bin",
    "SHELL": "/bin/sh", "XDG_RUNTIME_DIR": "/run/user/{uid}",
    "GTK_MODULES": "gail:atk-bridge", "QT_ACCESSIBILITY": "1",
    "XDG_DATA_DIRS": "/usr/local/share/:/usr/share/:/var/lib/snapd/desktop",
    "DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/{uid}/bus",
    "GSM_SKIP_SSH_AGENT_WORKAROUND": "true",
    "SSH_AUTH_SOCK": "/run/user/{uid}/gnupg/S.gpg-agent.ssh"}
# The only service, socket, path or timer units the slot account's manager may have active,
# besides greybeard-x86-slot-* (counted as `running`). Host setup masks the desktop units.
USER_UNITS = ("dbus.service", "dbus.socket")


def require(ok, why):
    if not ok:
        raise ValueError(why)


def base():
    return x86_hosts.folder()


def read(path):
    try:
        return json.loads(Path(path).read_bytes())
    except (FileNotFoundError, ValueError):
        return {}


def atomic(path, payload):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as tmp:
        tmp.write(payload)
    os.replace(tmp.name, path)


def role_fingerprint():
    h = hashlib.sha256()
    for name in ROLE:
        h.update(hashlib.sha256((HERE / name).read_bytes()).digest())
    h.update(hashlib.sha256("\n".join(CONFINEMENT).encode()).digest())
    h.update(hashlib.sha256("\n".join(UNIT).encode()).digest())
    return h.hexdigest()


def expected_confinement():
    """What x86_slot.check() must observe inside a unit started under CONFINEMENT."""
    # selfcheck lists what x86_slot.selfcheck() and landlocked() found differing: a slot refuses
    # on any entry. landlock_tcp comes from a second unit whose filter allows socket(), so it is
    # Landlock's own TCP denial; in a slot seccomp denies socket() first (`socket`).
    return dict(landlock=True, selfcheck=[], scratch_write=True, code_readonly=True,
                outside_write=True, devnull=True, proc_self=True, signal=True, landlock_tcp=True,
                socket=True, network=True, io_uring=True, ipc=True, personality=True, x32=True,
                keyring=True, namespaces=True, no_new_privs=True, seccomp=True, wx=True,
                suid=True, users=True, cpu=f"{int(SLOT_CPU_QUOTA.rstrip('%')) * 1000} 100000",
                memory=str(SLOT_KIB << 10), swap="0", tasks=str(SLOT_TASKS_MAX))


def expected_hooks():
    """What the probe must find in the slot account's user manager: nothing an unconfined
    process of the account could have left to strip a slot's confinement before it starts."""
    return dict(dropins=[], runtime=[], control=[], transient=[], user_config=[],
                environment=dict(MANAGER_ENV), cron="denied", units=[], processes=[])


def fault_path(name):
    return base() / "faults" / (name + ".json")


def launcher():
    """The slot launcher source, streamed into every slot unit. Never installed on a host."""
    return (HERE / "x86_slot.py").read_text()


def code_hash():
    return hashlib.sha256(b"".join((HERE / name).read_bytes() for name in CODE)).hexdigest()


def spec_for(python):
    """The manifest an x86 slot builds from its installed copies (x86_worker.spec)."""
    spec = rehearse.manifest()
    spec["python"] = python
    spec["worker"] = hashlib.sha256((HERE / "x86_worker.py").read_bytes()).hexdigest()
    spec["hw_class"] = HW_CLASS
    return spec


@contextlib.contextmanager
def exclusive():
    base().mkdir(mode=0o700, parents=True, exist_ok=True)
    with (base() / "x86.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def remote(rec, argv, stdin=b"", timeout=60):
    """Run one argv on a host over its pinned SSH route. Output is data, never a command."""
    pins = base() / "pins"
    pins.mkdir(mode=0o700, parents=True, exist_ok=True)
    # One quoted string, so the remote shell passes each argument through unchanged, behind a
    # fixed prefix that empties the environment before any program the argv names runs.
    proc = subprocess.run(x86_hosts.command(rec, pins) + [CLEAN_ENV + shlex.join(argv)], input=stdin,
                          capture_output=True, timeout=timeout)
    return proc.returncode, proc.stdout


def probe(rec, keep_evidence=False):
    """Collect and store one host's facts. Store a failed probe too: negative evidence is kept.

    keep_evidence (the scheduled refresh) records a failure in the history only and leaves a
    good last snapshot in place, so status ages it to stale instead of overwriting it.
    """
    require(rec["enabled"], "A disabled x86 host is never probed")
    try:
        rc, out = remote(rec, ["/usr/bin/python3", "-I", "-B", "-", launcher(), *CONFINEMENT],
                         (HERE / "x86_probe.py").read_bytes(), timeout=40)
        row = json.loads(out) if rc == 0 else {}
        if not isinstance(row, dict):
            row = {}
    except (OSError, ValueError, subprocess.SubprocessError):
        row = {}
    failed = not row
    row = row or dict(now=time.time(), error="probe failed")
    if not (failed and keep_evidence and read(base() / "snapshots" / (rec["name"] + ".json")).get("boot")):
        atomic(base() / "snapshots" / (rec["name"] + ".json"), json.dumps(row))
    history = base() / "history"
    history.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (history / (rec["name"] + ".jsonl")).open("a") as fp:
        fp.write(json.dumps(dict(row, probed=time.time())) + "\n")
    return row


def refresh(now=time.monotonic, probe_fn=None):
    """Scheduled probe of enabled hosts only. Skips cleanly while another x86 job holds the lock.

    Never touches a disabled host, never prints an address, key or error text, and stops
    starting new probes once REFRESH_SECONDS have passed. A failed probe keeps the last evidence.
    """
    probe_fn = probe_fn or probe
    try:
        with exclusive():
            deadline = now() + REFRESH_SECONDS
            outcome = {}
            for rec in x86_hosts.enabled():
                if now() >= deadline:
                    outcome[rec["name"]] = "deferred"
                    continue
                try:
                    row = probe_fn(rec, keep_evidence=True)
                    outcome[rec["name"]] = "probed" if row.get("boot") else "failed"
                except Exception as error:  # One host never stops the rest. Name the class only.
                    outcome[rec["name"]] = "failed"
                    print("x86 refresh: " + rec["name"] + ": " + type(error).__name__, file=sys.stderr)
    except BlockingIOError:
        return dict(skipped="another x86 job holds the lock", probed={})
    return dict(probed=outcome, failed=sum(v != "probed" for v in outcome.values()))


def checks(rec, row, receipt, release, now):
    """Each admission check: True, False, or "n/a". Only temperature may be n/a and still admit."""
    def test(fn):
        try:
            return bool(fn())
        except (KeyError, TypeError, ValueError, AttributeError):
            return False
    role = role_fingerprint()
    result = dict(
        arch=test(lambda: row["arch"] == ARCH),
        fresh=test(lambda: -30 <= now - row["now"] < FRESH_SECONDS),
        boot=test(lambda: row["boot"] and receipt.get("boot") == row["boot"]),
        # The receipt also records the slot cap installed on the host and the account the role
        # ran as, so `set --slots` or `set --user` re-applies before the host is admitted.
        role=test(lambda: receipt.get("role") == role == release.get("role")
                  and receipt.get("slots") == rec["slots"] and receipt.get("user") == rec["user"]),
        code=test(lambda: row["code"] == code_hash()),
        smoke=test(lambda: receipt["smoke"]["conditions"] == 4),
        clock=test(lambda: row["synced"] == "yes"),
        link=test(lambda: row["carrier"] == "1" and row["operstate"] == "up"
                  and int(row["speed"]) >= MIN_MBPS),
        memory=test(lambda: row["available"] > HOST_RESERVE_KIB + rec["slots"] * SLOT_KIB),
        temperature=("n/a" if row.get("temp") == "" else
                     test(lambda: 0 < int(row["temp"]) < TEMP_LIMIT)),
        slots=test(lambda: row["running"] == 0 and 0 < rec["slots"] <= max(1, row["cpus"] // 2)),
        manager=test(lambda: row["manager"] in ("running", "degraded")),
        cgroup=test(lambda: {"cpu", "memory", "pids"} <= set(row["delegated"])),
        # Every confinement property observed in force. One missing property holds the host.
        confined=test(lambda: row["confinement"] == expected_confinement()),
        # The slot account's home is root-owned where a write could persist or reach a login.
        home=test(lambda: row["home"] == HOME_LAYOUT),
        # No drop-in, runtime unit, manager environment change, crontab or desktop service.
        hooks=test(lambda: row["hooks"] == expected_hooks()),
        # No slot on this host has refused its confinement since the operator last cleared it.
        fault=test(lambda: not fault_path(rec["name"]).exists()),
    )
    result.update({key: "n/a" for key in NOT_APPLICABLE})
    return result


def passing(result, skip=()):
    return all(value is True or (key == "temperature" and value == "n/a")
               for key, value in result.items() if key not in NOT_APPLICABLE and key not in skip)


def state(now=None):
    """{name: (status, record, snapshot, checks)}. A disabled host is "disabled" and never scheduled."""
    now = time.time() if now is None else now
    release = read(base() / "release")
    result = {}
    for rec in records():
        name = rec["name"]
        if not rec["enabled"]:
            result[name] = ("disabled", rec, {}, {})
            continue
        row = read(base() / "snapshots" / (name + ".json"))
        if not row.get("boot"):
            result[name] = ("offline", rec, row, {})
            continue
        found = checks(rec, row, read(base() / "managed" / (name + ".json")), release, now)
        if not found["fresh"]:
            status = "stale"
        elif passing(found):
            status = "ready"
        elif passing(found, skip=ROLE_CHECKS):
            status = "pending"
        else:
            status = "held"
        result[name] = (status, rec, row, found)
    return result


def status():
    """The separate `x86` key of ./fleet status. Reads stored evidence only."""
    members = state()
    counts = collections.Counter(s for s, *_ in members.values())
    release = read(base() / "release")
    return dict(
        hw_class=HW_CLASS, designated=len(members),
        enabled=sum(rec["enabled"] for _, rec, _, _ in members.values()),
        ready=counts["ready"],
        slots_ready=sum(rec["slots"] for s, rec, _, _ in members.values() if s == "ready"),
        **{key: counts[key] for key in ("pending", "held", "stale", "offline", "disabled")},
        released_role=bool(release) and release.get("role") == role_fingerprint(),
        hosts={name: dict(state=s, enabled=rec["enabled"], slots=rec["slots"],
                          arch=row.get("arch"), failed=sorted(k for k, v in found.items() if v is False),
                          not_applicable=sorted(k for k, v in found.items() if v == "n/a"))
               for name, (s, rec, row, found) in members.items()})


def activate():
    atomic(base() / "release", json.dumps(dict(role=role_fingerprint(), utc=time.time())))
    return dict(released_role=True)


def new_dir(label):
    parent = base() / "jobs"
    parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix=label + "-", dir=parent))


def play(names, folder, digest):
    """Run the x86 role on the named enabled hosts. Returns the hosts Ansible reports clean."""
    selected = folder / "selected"
    selected.write_text("\n".join(sorted(names)) + "\n")
    pool = x86_hosts.POOL
    env = dict(os.environ, ANSIBLE_CONFIG=str(HERE / "ansible.cfg"),
               ANSIBLE_HOME=str(pool / "ansible-home"),
               ANSIBLE_LOCAL_TEMP=str(pool / "ansible-home/tmp"),
               ANSIBLE_NOCOLOR="1", ANSIBLE_FORCE_COLOR="0",
               ANSIBLE_HOST_KEY_CHECKING="True")  # Overrides whatever the caller exported.
    env["PATH"] = str(pool / "venv/bin") + os.pathsep + env["PATH"]
    cmd = [str(pool / "venv/bin/ansible-playbook"), "-i", str(HERE / "x86_inventory.py"),
           str(HERE / "x86_role.yml"), "--limit", "@" + str(selected),
           "--forks", str(len(names)), "-e", "evidence_dir=" + str(folder),
           "-e", "smoke_digest=" + digest,
           "-e", json.dumps(dict(x86_unit=list(UNIT), x86_confinement=list(CONFINEMENT),
                                 x86_launcher=launcher(), x86_code=code_hash()))]
    with (folder / "log").open("wb") as log:
        proc = subprocess.Popen(cmd, cwd=ROOT, env=env, stdout=log, stderr=log,
                                start_new_session=True)
        try:
            proc.wait(timeout=PLAY_SECONDS)
        except subprocess.TimeoutExpired:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
            raise ValueError(f"The x86 role run exceeded {PLAY_SECONDS} s and was killed. "
                             f"See {folder / 'log'}; no receipt was written") from None
    clean = []
    for line in (folder / "log").read_text(errors="replace").splitlines():
        m = re.match(r"^(x86-[a-z0-9-]+)\s+:\s+ok=", line)
        if m and m[1] in names:
            fields = {k: int(v) for k, v in re.findall(r"(\w+)=(\d+)", line)}
            if fields.get("ok") and fields.get("unreachable") == fields.get("failed") == 0:
                clean.append(m[1])
    return clean


def check_row(row, task, mid, worker):
    require(row["manifest"] == mid and pilot.canonical(row["task"]) == pilot.canonical(task),
            "Result input differs from the approved manifest")
    require(row["host"] == worker["host"] and row["boot"] == worker["boot"], "Result host or boot mismatch")
    require(row["hw_class"] == HW_CLASS and row["arch"] == ARCH, "Result hardware class mismatch")
    require(type(row["errors"]) is int and 0 <= row["errors"] <= task["bits"]
            and (task["eb_n0_db"] is not None or row["errors"] == 0)
            and 0 < row["seconds"] < 100 and 0 < row["rss_KiB"] <= SLOT_KIB
            and type(row["cpu"]) is int and type(row["slot"]) is int
            and 0 <= row["slot"] < worker["slots"], "Invalid task measurements")
    for point in ("before", "after"):
        sample = row[point]
        require((sample["temp"] is None or 0 < sample["temp"] < TEMP_LIMIT)
                and sample["available"] > HOST_RESERVE_KIB and math.isfinite(sample["utc"]),
                "Host guard failed")


def slot_argv(mid, start, count, slots, unit):
    """One confined slot: the launcher verifies the staged runner against code_hash(), applies
    Landlock, then runs it. The launcher travels in the argv, so the host cannot change it."""
    return [*UNIT, "--unit=" + unit, *("-p" + p for p in CONFINEMENT),
            "--", "/usr/bin/python3", "-I", "-B", "-c", launcher(), "slot", code_hash(),
            mid, str(start), str(count), str(slots)]


def hold(rec, unit, root):
    """A slot found its confinement stripped: a host fault. Hold the host and say so."""
    path = fault_path(rec["name"])
    if not path.exists():
        atomic(path, json.dumps(dict(utc=time.time(), unit=unit, job=str(root), status=REFUSED,
                                     reason="slot refused: confinement differs")))
    print(f"x86: {rec['name']} refused a slot (confinement differs); host held until "
          f"./fleet x86 clear {rec['name']}", file=sys.stderr)


def clear(name):
    """Release a host held by a slot refusal, after the operator has found and removed the cause.
    The next probe must still pass every admission check."""
    require(name in {rec["name"] for rec in records()}, "No such x86 host")
    path = fault_path(name)
    held = path.exists()
    with contextlib.suppress(FileNotFoundError):
        path.unlink()
    return dict(cleared=held)


def stop(run, rec, unit):
    """Stop a slot unit the controller lost. Best effort: RuntimeMaxSec is the backstop."""
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        run(rec, ["/usr/bin/systemctl", "--user", "stop", unit], timeout=30)


def apply():
    """Install the approved x86 role on enabled hosts and store a per-boot receipt."""
    release = read(base() / "release")
    if release.get("role") != role_fingerprint():
        return {"policy_update_required": True}
    with exclusive():
        members = state()
        names = [n for n, (s, *_) in members.items() if s in ("pending", "ready")]
        if not names:
            return dict(configured=0, failed=0)
        groups = collections.defaultdict(list)
        for name in names:
            groups[members[name][2]["python"]].append(name)
        confirmed = []
        for python, group in groups.items():
            spec = spec_for(python)
            mid = pilot.digest(pilot.canonical(spec))
            folder = new_dir("apply")
            for name in play(group, folder, mid):
                rec, before = members[name][1], members[name][2]
                after = probe(rec)
                try:
                    require(after.get("boot") == before["boot"], "Host rebooted during apply")
                    worker = dict(host=before["name"], boot=before["boot"], slots=rec["slots"])
                    rows = [json.loads(line) for line in
                            (folder / (name + ".smoke")).read_bytes().splitlines() if line.strip()]
                    require(len(rows) == 4, "Incomplete synthetic admission test")
                    for row, task in zip(rows, spec["tasks"][:4]):
                        check_row(row, task, mid, worker)
                        require(row["errors"] == pilot.simulate(task),
                                "Synthetic admission result differs from controller replay")
                except (OSError, ValueError, KeyError, TypeError):
                    continue
                atomic(base() / "managed" / (name + ".json"), json.dumps(dict(
                    boot=before["boot"], role=release["role"], slots=rec["slots"], user=rec["user"],
                    utc=time.time(), evidence=str(folder),
                    smoke=dict(conditions=4, bits=400000, source=mid))))
                confirmed.append(name)
        return dict(configured=len(confirmed), failed=len(names) - len(confirmed))


def dispatch(root, mid, spec, roster, hosts, starts, attempt, run=None):
    """Run slices across every admitted slot. Never more concurrent slices per host than its cap.

    A malformed or invalid row ends that slice as failed. A conflicting replay fails the campaign.
    """
    run = run or remote
    tokens = queue.Queue()
    for rec in hosts:
        for _ in range(rec["slots"]):
            tokens.put(rec)
    tag = hashlib.sha256(root.name.encode()).hexdigest()[:12]
    accepted = root / "accepted"

    def one(start):
        rec = tokens.get()
        try:
            if fault_path(rec["name"]).exists():  # A host that refused once gets no more slices.
                return start, rec["name"], False, []
            unit = f"greybeard-x86-slot-{tag}-{attempt}-{start}"
            try:
                rc, out = run(rec, slot_argv(mid, start, SLICE, rec["slots"], unit), timeout=SLOT_TIMEOUT)
            except (OSError, subprocess.SubprocessError):
                stop(run, rec, unit)  # A timeout or a dropped link can leave the unit running.
                return start, rec["name"], False, []
            if rc == 255:             # ssh's own failure: the unit may still be running.
                stop(run, rec, unit)
            if rc == REFUSED:
                hold(rec, unit, root)
                return start, rec["name"], False, []
        finally:
            tokens.put(rec)
        rows = []
        for offset, line in enumerate(out.splitlines()[:SLICE]):
            try:
                row = json.loads(line)
                check_row(row, spec["tasks"][start + offset], mid, roster[rec["name"]])
            except (ValueError, KeyError, TypeError):
                break
            rows.append(row)
        outcomes = []
        for offset, row in enumerate(rows):
            path = accepted / f"{start + offset}.json"
            existed = path.exists()
            pilot.publish(path, row)  # Raises on a conflicting retry.
            outcomes.append("replayed" if existed else "accepted")
        return start, rec["name"], rc == 0 and len(outcomes) == SLICE, outcomes

    with concurrent.futures.ThreadPoolExecutor(max_workers=tokens.qsize()) as pool:
        return list(pool.map(one, starts))


def campaign(run=None, probe_fn=None):
    """The 1,024-task synthetic control on admitted x86 slots, verified like the Pi control."""
    probe_fn = probe_fn or probe
    with exclusive():
        members = state()
        hosts = [rec for s, rec, _, _ in members.values() if s == "ready"]
        require(hosts, "No admitted x86 host")
        release, now = read(base() / "release"), time.time()
        before = {}
        for rec in hosts:
            row = probe_fn(rec)
            receipt = read(base() / "managed" / (rec["name"] + ".json"))
            require(passing(checks(rec, row, receipt, release, now)), "Preflight failed for " + rec["name"])
            before[rec["name"]] = row
        pythons = {row["python"] for row in before.values()}
        require(len(pythons) == 1, "Python versions differ")
        spec = spec_for(pythons.pop())
        mid = pilot.digest(pilot.canonical(spec))
        root = new_dir("ber")
        roster = {rec["name"]: dict(host=before[rec["name"]]["name"], boot=before[rec["name"]]["boot"],
                                    slots=rec["slots"], digest=rec["digest"]) for rec in hosts}
        atomic(root / "roster", json.dumps(roster))
        accepted = root / "accepted"
        accepted.mkdir(mode=0o700)
        (accepted / "manifest").write_bytes(pilot.canonical(spec))
        begin = time.time()
        starts = list(range(0, 1024, SLICE))
        log = dispatch(root, mid, spec, roster, hosts, starts, 0, run)
        for attempt in (1, 2, 3):
            done = {start for start, _, ok, _ in log if ok}
            failed = [start for start in starts if start not in done]
            if not failed:
                break
            require(attempt < 3, "Two retries exhausted")
            log += dispatch(root, mid, spec, roster, hosts, failed, attempt, run)
        atomic(root / "decisions", json.dumps(log))
        result = rehearse.validate(accepted, spec)
        rows = {t["id"]: json.loads((accepted / f"{t['id']}.json").read_bytes()) for t in spec["tasks"]}
        for i in REPLAYED:
            require(rows[i]["errors"] == pilot.simulate(spec["tasks"][i]), "Controller replay differs")
        for rec in hosts:
            row = probe_fn(rec)
            require(row.get("boot") == before[rec["name"]]["boot"], "Host rebooted during campaign")
        used = collections.Counter(r["host"] for r in rows.values())
        by_name = {v["host"]: k for k, v in roster.items()}
        result.update(
            workload=WORKLOAD, hw_class=HW_CLASS, arch=ARCH, tasks=len(rows),
            hosts={by_name[h]: dict(hw_class=HW_CLASS, arch=ARCH, tasks=n,
                                    slots=roster[by_name[h]]["slots"]) for h, n in used.items()},
            slots_used=len({(r["host"], r["slot"]) for r in rows.values()}),
            batches=len(log), unsuccessful_batches=sum(not ok for _, _, ok, _ in log),
            peak_c=max((r[p]["temp"] or 0) for r in rows.values() for p in ("before", "after")) / 1000,
            peak_kib=max(r["rss_KiB"] for r in rows.values()),
            replayed=len(REPLAYED), elapsed_s=round(time.time() - begin, 3), verified=True)
        atomic(root / "summary", json.dumps(result, indent=2))
        atomic(base() / "latest-campaign", str(root))
        result.pop("manifest")
        return result


def main(argv=None):
    os.umask(0o077)
    parser = argparse.ArgumentParser(prog="fleet x86", description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    add = sub.add_parser("add", help="Write a new private host record with a pinned key")
    add.add_argument("name")
    add.add_argument("--host", required=True, help="Host name the controller resolves")
    add.add_argument("--user", default=getpass.getuser())
    add.add_argument("--identity", default="~/.ssh/id_ed25519")
    add.add_argument("--slots", type=int, required=True)
    flag = add.add_mutually_exclusive_group(required=True)
    flag.add_argument("--enabled", dest="enable", action="store_true")
    flag.add_argument("--disabled", dest="enable", action="store_false")
    source = add.add_mutually_exclusive_group(required=True)
    source.add_argument("--key", help="Operator-supplied 'ssh-ed25519 BASE64' host key")
    source.add_argument("--from-known-hosts", nargs="?", const="~/.ssh/known_hosts",
                        help="Pin the one ed25519 key a trusted known_hosts file already holds")
    change = sub.add_parser("set", help="Change a record's slot cap, enabled flag or account")
    change.add_argument("name")
    change.add_argument("--slots", type=int)
    change.add_argument("--user", help="Account the slots run under on that host")
    change.add_argument("--identity", help="Controller private key for that account. Must exist")
    toggle = change.add_mutually_exclusive_group()
    toggle.add_argument("--enable", dest="enable", action="store_true", default=None)
    toggle.add_argument("--disable", dest="enable", action="store_false")
    sub.add_parser("list", help="Show designated hosts without key material")
    sub.add_parser("probe", help="Refresh stored facts for enabled hosts over pinned SSH")
    sub.add_parser("refresh", help="Scheduled probe of enabled hosts. Skips while an x86 job runs")
    sub.add_parser("status", help="Admission state from stored evidence. No network operations")
    sub.add_parser("activate", help="Approve the current x86 role fingerprint")
    sub.add_parser("apply", help="Install the approved x86 role and store per-boot receipts")
    sub.add_parser("pilot", help="Run and verify the 1,024-task synthetic control on x86 slots")
    release = sub.add_parser("clear", help="Release a host held because a slot refused its confinement")
    release.add_argument("name")
    args = parser.parse_args(argv)
    if args.action == "add":
        known = Path(args.from_known_hosts).expanduser() if args.from_known_hosts else None
        result = x86_hosts.add(args.name, args.host, args.user, args.identity, args.slots,
                               args.enable, key=args.key, known_hosts=known)
    elif args.action == "set":
        result = x86_hosts.update(args.name, slots=args.slots, enable=args.enable,
                                  user=args.user, identity=args.identity)
    elif args.action == "list":
        result = {"hosts": [dict(rec, ssh="<pinned>") for rec in records()]}
    elif args.action == "probe":
        result = {}
        for rec in x86_hosts.enabled():
            row = probe(rec)
            result[rec["name"]] = "probed" if row.get("boot") else "failed"
        result = dict(probed=result, x86=status())
    elif args.action == "refresh":
        result = refresh()
    elif args.action == "status":
        result = status()
    elif args.action == "activate":
        result = activate()
    elif args.action == "apply":
        result = apply()
    elif args.action == "clear":
        result = clear(args.name)
    else:
        result = campaign()
    print(json.dumps(result, sort_keys=True))
    if result.get("failed") or result.get("policy_update_required"):
        raise SystemExit(1)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, BlockingIOError) as error:
        raise SystemExit(str(error)) from None

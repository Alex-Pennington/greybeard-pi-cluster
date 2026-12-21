"""Read-only facts from one designated x86 host. Streamed over pinned SSH, never installed.

It changes nothing on the host beyond one short-lived scratch directory, which it removes.
Missing evidence is reported as empty, never as a pass. Given the slot launcher source and the
slot confinement properties as arguments, it starts one transient unit under them, runs the
launcher's check under the same Landlock ruleset a slot gets, and reports what the confined
process observed, never what was requested.

What it trusts: root-owned code and configuration only. The controller starts it as
`/usr/bin/env -i PATH=/usr/bin:/bin /usr/bin/python3 -I -B -` from the account's /bin/sh, so
no environment variable, user site directory or working-directory module reaches it, and every
program it runs is named by absolute path under /usr/bin. What sshd and PAM load before that
(~/.ssh/rc, ~/.ssh/authorized_keys, ~/.pam_environment) is root-owned, and the probe reports
that layout (home) so admission holds a host where it has been undone. The staged runner is
the slot account's to write, so `code` is informational: every slot re-verifies it against the
controller's hash before it runs.

What an unconfined process of the account could leave behind to strip a slot's confinement
before the launcher runs is reported under `hooks`: drop-ins that apply to a slot-named unit,
runtime and control unit directories, generator output beyond the xdg autostart generator's own
units, anything in the transient directory but the plain unit file of a running slot service
(a `.d` directory, a timer, path or socket is a hook, whatever its name), entries in the
root-owned ~/.config/systemd/user that are not masks, the user manager's environment, the
account's crontab, active units of the user manager besides dbus and running slot services,
any slot-prefixed unit that is not a service, and processes of the account outside its user
manager and this probe's own session. No listing exempts the slot prefix. Admission requires
x86.expected_hooks(name). The check unit carries the slot prefix, so a slot-prefix drop-in reaches
it too. These are tripwires for an earlier escape or a tampered host, not a boundary.
"""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import platform
import pwd
import re
import secrets
import shutil
import socket
import stat
import subprocess
import sys
import time

HOME = Path(pwd.getpwuid(os.getuid()).pw_dir)
USER = pwd.getpwuid(os.getuid()).pw_name
RUNNER = HOME / ".local/lib/greybeard-x86"
CHECK_SCRATCH = HOME / "scratch/check"
RUNTIME = Path("/run/user/%d" % os.getuid())
CHECK_LOCK = RUNTIME / "greybeard-x86-check.lock"
SLOT_PREFIX = "greybeard-x86-slot-"
SLOT_SERVICE = re.compile(r"greybeard-x86-slot-[a-z0-9-]+\.service")
# A slot unit as x86_general.unit_name names it (tag of the wave folder, host, index, random, and "-r"
# for the one retry), and the file the detached relay keeps while the slot runs (x86_gate.relay_to_file).
LANE_UNIT = re.compile(r"greybeard-x86-slot-g[0-9a-f]{12}-[a-z0-9-]+-[0-9]+-[0-9a-f]{6}(?:-r)?")
RELAY_DIR = RUNNER / "long"
# What systemd-xdg-autostart-generator writes to generator.late, the only generator output the
# account's manager has on Munin (measured). Anything else there is a hook.
AUTOSTART = re.compile(r"app-[^/]+@autostart\.service")
AUTOSTART_WANTS = "xdg-desktop-autostart.target.wants"
# Active user manager units allowed besides slots. Equal to x86.USER_UNITS (a test keeps it so).
ALLOWED_UNITS = ("dbus.service", "dbus.socket")
# Unit directories the manager reads that the account itself can write, beside user and
# user.control (which must be absent or empty) and transient (slots only).
GENERATED = ("generator", "generator.early", "generator.late")
# Order matters: the controller hashes the same files in the same order.
CODE = ("x86_worker.py", "rehearse.py", "pilot.py", "audit.py", "x86_task.py")
# One systemd property per argument, and one syscall or syscall group per SystemCallFilter=.
PROPERTY = re.compile(r"[A-Z][A-Za-z]+=[~@A-Za-z0-9_%. -]+")   # A value may hold spaces: "AF_INET AF_INET6".
LAYOUT = (".", ".ssh", ".ssh/authorized_keys", ".ssh/rc", ".config", ".config/systemd",
          ".config/systemd/user", ".pam_environment",
          ".local", ".local/share", ".local/lib", ".local/state", ".cache",
          ".local/lib/greybeard-x86", "scratch")
ENV = dict(PATH="/usr/bin:/bin", XDG_RUNTIME_DIR="/run/user/%d" % os.getuid())


def read(file):
    try:
        return Path(file).read_text().strip("\0\n ")
    except OSError:
        return ""


def query(*args):
    try:
        proc = subprocess.run(args, capture_output=True, text=True, timeout=6, env=ENV)
        return proc.stdout.strip() if proc.returncode == 0 else ""
    except (subprocess.TimeoutExpired, OSError):
        return ""


def manager():
    """User manager state. is-system-running exits non-zero for "degraded", so keep its output."""
    try:
        proc = subprocess.run(["/usr/bin/systemctl", "--user", "is-system-running"],
                              capture_output=True, text=True, timeout=6, env=ENV)
    except (subprocess.TimeoutExpired, OSError):
        return "unknown"
    return proc.stdout.strip() or "unknown"


def default_route():
    """The interface carrying the IPv4 default route, from the kernel table."""
    best = None
    for line in read("/proc/net/route").splitlines()[1:]:
        fields = line.split()
        if len(fields) > 6 and fields[1] == "00000000" and int(fields[3], 16) & 1:
            metric = int(fields[6])
            if best is None or metric < best[1]:
                best = (fields[0], metric)
    return best[0] if best else ""


def temperature():
    """Hottest thermal zone in millidegrees, or empty when the host exposes no sensor."""
    values = []
    for zone in Path("/sys/class/thermal").glob("thermal_zone*/temp"):
        text = read(zone)
        if text.lstrip("-").isdigit() and int(text) > 0:
            values.append(int(text))
    return str(max(values)) if values else ""


FAILURES = {}               # unit -> (returncode, stderr tail, stdout tail) of each unit_run, for the failure report.
DIAG_BYTES = 600


STARTED = set()              # Units this probe started, all stopped before hooks() lists anything.


def unit_run(launcher, properties, unit, mode, python="/usr/bin/python3"):
    """The JSON line one confined launcher run prints, or {} when refused or unreadable. The
    check mode is told its own unit name, which its self-check compares with its cgroup."""
    STARTED.add(unit + ".service")
    argv = ["/usr/bin/systemd-run", "--user", "--wait", "--pipe", "--quiet", "--collect", "--same-dir",
            "--unit=" + unit, *("-p" + p for p in properties),
            "--", python, "-I", "-B", "-c", launcher, mode, *([unit] if mode == "check" else [])]
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=15, stdin=subprocess.DEVNULL,
                              env=ENV, cwd=HOME)
        FAILURES[unit] = (proc.returncode, proc.stderr.strip()[-DIAG_BYTES:], proc.stdout.strip()[-DIAG_BYTES:])
        row = json.loads(proc.stdout.strip().splitlines()[-1]) if proc.returncode == 0 else {}
    except subprocess.TimeoutExpired:
        FAILURES[unit] = ("timeout", "", "")
        return {}
    except (OSError, ValueError, IndexError) as error:
        FAILURES[unit] = (type(error).__name__, "", "")
        return {}
    return row if isinstance(row, dict) else {}


def remove_check_scratch():
    """Remove the check scratch directory unless a check still holds its lock."""
    try:
        with open(CHECK_LOCK, "a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            shutil.rmtree(CHECK_SCRATCH, ignore_errors=True)
    except OSError:
        pass


def confinement(launcher, properties):
    """What confined transient units observe. Empty when unasked, refused or unreadable.

    The check unit runs under the slot properties. A second unit runs the launcher's tcp mode
    with socket() allowed, so `landlock_tcp` measures Landlock's TCP rule on its own."""
    if not launcher or not properties or not all(PROPERTY.fullmatch(p) for p in properties):
        return {}
    name = SLOT_PREFIX + "check-" + secrets.token_hex(6)
    open_tcp = [p for p in properties if p != "SystemCallFilter=~@network-io"
                and not p.startswith("RestrictAddressFamilies=")] + ["RestrictAddressFamilies=AF_INET"]
    try:
        row = unit_run(launcher, properties, name, "check")
        if row:
            row.update(unit_run(launcher, open_tcp, name + "-tcp", "tcp") or dict(landlock_tcp=False))
    finally:
        remove_check_scratch()
    return row


LOOPBACK_ERROR = {}         # Why the loopback unit produced no row: its exit status and the tail of its output.


LOOPBACK_PYTHON = "/usr/local/libexec/greybeard-x86-python"   # x86.LOOPBACK_PYTHON; a test keeps them equal.
LOOPBACK_PROFILE_PATH = "/etc/apparmor.d/greybeard-x86-python"  # setup-x86-account.PROFILE_PATH; a test keeps them equal.
LOOPBACK_LABEL = "greybeard-x86-python (unconfined)"           # Its AppArmor profile, as /proc/self/attr/current shows.


def helper():
    """True when the loopback interpreter is what setup-x86-account --loopback installs: a regular
    file (never a link) owned by root, group the slot account, mode 0750, in a directory only root
    can write, and byte-identical to this host's own python3. A copy older than the distribution's
    interpreter is stale and holds the host until the script is run again."""
    try:
        info = os.lstat(LOOPBACK_PYTHON)
        parent = os.lstat(os.path.dirname(LOOPBACK_PYTHON))
        with open(LOOPBACK_PYTHON, "rb") as mine, open(os.path.realpath("/usr/bin/python3"), "rb") as theirs:
            same = hashlib.sha256(mine.read()).digest() == hashlib.sha256(theirs.read()).digest()
    except OSError:
        return False
    return (stat.S_ISREG(info.st_mode) and info.st_uid == 0 and info.st_gid == os.getgid()
            and stat.S_IMODE(info.st_mode) == 0o750 and info.st_nlink == 1 and same
            and parent.st_uid == 0 and not parent.st_mode & 0o022)


def present():
    """Whether anything setup-x86-account --loopback installs is on this host, flagged or not."""
    return dict(helper=os.path.lexists(LOOPBACK_PYTHON), profile=os.path.lexists(LOOPBACK_PROFILE_PATH))


def loopback(launcher, properties):
    """What a loopback-class unit observes (x86.expected_loopback), or {} when asked for nothing,
    refused or unreadable: the check mode run under the loopback interpreter and properties, so
    the namespace, the profile and the helper are all exercised, not read."""
    if not launcher or not properties or not all(PROPERTY.fullmatch(p) for p in properties):
        return {}
    name = SLOT_PREFIX + "check-" + secrets.token_hex(6) + "-lo"
    try:
        row = unit_run(launcher, properties, name, "check", LOOPBACK_PYTHON)
    finally:
        remove_check_scratch()
    if not row:
        code, err, out = FAILURES.get(name, ("not run", "", ""))
        LOOPBACK_ERROR.update(unit_exit=str(code), stderr=err, stdout=out)
        return {}
    row["profile"] = row.pop("label", "") == LOOPBACK_LABEL
    row["helper"] = helper()
    return row


def dropins():
    """Drop-ins a slot-named unit loads (DropInPaths of a loaded helper unit with the slot
    prefix: a not-found unit reports none), and slot-applicable entries in generator output."""
    unit = SLOT_PREFIX + "check-" + secrets.token_hex(6) + "-dropins"
    STARTED.add(unit + ".service")
    found = []
    try:
        started = subprocess.run(["/usr/bin/systemd-run", "--user", "--quiet", "--collect", "--unit=" + unit,
                                  "-pRemainAfterExit=yes", "--", "/usr/bin/true"], capture_output=True,
                                 timeout=6, env=ENV, stdin=subprocess.DEVNULL).returncode == 0
    except (subprocess.TimeoutExpired, OSError):
        started = False
    if started:
        found += query("/usr/bin/systemctl", "--user", "show", "-p", "DropInPaths", "--value", unit).split()
        query("/usr/bin/systemctl", "--user", "stop", unit)
    else:
        found.append("<no helper unit>")
    for name in GENERATED:
        found += [name + "/" + entry for entry in generated(RUNTIME / "systemd" / name)]
    return sorted(found)


def generated(directory):
    """Generator output other than the xdg autostart generator's plain app-*@autostart.service
    files and its target's wants links to them: a drop-in directory, a timer, any other unit."""
    found = []
    for entry in listing(directory):
        path = directory / entry
        if AUTOSTART.fullmatch(entry) and path.is_file() and not path.is_symlink():
            continue
        if entry == AUTOSTART_WANTS and path.is_dir() and not path.is_symlink():
            found += [entry + "/" + link for link in listing(path)
                      if not (AUTOSTART.fullmatch(link) and os.path.islink(path / link)
                              and os.readlink(path / link) == "../" + link)]
            continue
        found.append(entry)
    return found


def lane_units(running):
    """The running slot units the x86 lane vouches for: named as the lane names its units, with the
    detached relay's file beside them. The controller compares this set with the units it launched
    (x86_lane.vouched); a unit it does not know is foreign and holds the host. A running unit without
    both marks is counted in `running` as before."""
    found = set()
    for name in running:
        unit = name[:-len(".service")] if name.endswith(".service") else ""
        if LANE_UNIT.fullmatch(unit) and (RELAY_DIR / (unit + ".out.part")).is_file():
            found.add(unit)
    return found


def relay_of(pid, lane):
    """The lane unit a process serves, by its argv: the gate relay (`--detach UNIT`) or the
    systemd-run client it started (`--unit=UNIT`). None for any other process."""
    try:
        words = Path("/proc/%s/cmdline" % pid).read_bytes().split(b"\0")
    except OSError:
        return None
    for index, word in enumerate(words):
        text = word.decode(errors="replace")
        if text.startswith("--unit=") and text[7:] in lane:
            return text[7:]
        if text == "--detach" and index + 1 < len(words) and words[index + 1].decode(errors="replace") in lane:
            return words[index + 1].decode()
    return None


def running_slots():
    """Slot service units the manager reports running now."""
    text = query("/usr/bin/systemctl", "--user", "list-units", "--type=service", "--state=running",
                 "--plain", "--no-legend", SLOT_PREFIX + "*")
    return {line.split()[0] for line in text.splitlines() if line.strip()}


def transient(running):
    """Everything in the transient unit directory except the plain unit file of a running slot
    service (or of a unit this probe started and has stopped). No exemption by name alone."""
    directory = RUNTIME / "systemd/transient"
    found = []
    for entry in listing(directory):
        path = directory / entry
        plain = path.is_file() and not path.is_symlink()
        if plain and SLOT_SERVICE.fullmatch(entry) and (entry in running or entry in STARTED):
            continue
        found.append(entry)
    return found


def all_units():
    """(name, active state) of every loaded service, socket, path and timer unit."""
    text = query("/usr/bin/systemctl", "--user", "list-units", "--all",
                 "--type=service,socket,path,timer", "--plain", "--no-legend")
    return [(fields[0], fields[2]) for fields in (line.split() for line in text.splitlines()) if len(fields) > 2]


def listing(directory):
    try:
        return sorted(os.listdir(directory))
    except FileNotFoundError:
        return []
    except OSError:
        return ["<unreadable>"]


def environment():
    """The user manager's environment, with this account's uid, home and name as placeholders."""
    found = {}
    for line in query("/usr/bin/systemctl", "--user", "show-environment").splitlines():
        key, sep, value = line.partition("=")
        if not sep:
            continue
        value = value.replace("/run/user/%d" % os.getuid(), "/run/user/{uid}")
        found[key] = {str(HOME): "{home}", USER: "{user}"}.get(value, value)
    return found


def cron():
    """"denied" when cron.deny refuses the account, "empty" with no crontab, else "present"."""
    try:
        proc = subprocess.run(["/usr/bin/crontab", "-l"], capture_output=True, text=True, timeout=6,
                              env=ENV, stdin=subprocess.DEVNULL)
    except (subprocess.TimeoutExpired, OSError):
        return "unknown"
    if "not allowed" in proc.stderr:
        return "denied"
    if proc.returncode != 0 and "no crontab for" in proc.stderr:
        return "empty"
    return "present" if proc.returncode == 0 else "unknown"


def processes(lane=frozenset()):
    """cgroups of this account's processes outside its user manager core, dbus, slots and this
    probe's own session: an unconfined process left running by an earlier login. A group whose every
    process is the relay or the systemd-run client of a lane unit (lane_units) is the lane's own
    session scope, reported under the row's `lane` key instead; one foreign process in it keeps it here."""
    return sorted(scan(lane)[0])


def scan(lane):
    """(foreign cgroup names, lane cgroup names)."""
    uid = str(os.getuid())
    own = read("/proc/self/cgroup").split(":", 2)[-1]
    manager = "/user.slice/user-%s.slice/user@%s.service/" % (uid, uid)
    allowed = [manager + "init.scope", manager + "session.slice/dbus.service",
               manager + "app.slice/dbus.service"]
    groups = {}
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        status = read("/proc/%s/status" % pid)
        if not any(line.split()[1:2] == [uid] for line in status.splitlines() if line.startswith("Uid:")):
            continue
        group = read("/proc/%s/cgroup" % pid).split(":", 2)[-1]
        if not group or group == own or group in allowed or group.startswith(manager + "app.slice/" + SLOT_PREFIX):
            continue
        groups.setdefault(group.rsplit("/", 1)[-1], []).append(relay_of(pid, lane) if lane else None)
    foreign = {g for g, who in groups.items() if any(w is None for w in who)}
    return foreign, set(groups) - foreign


def hooks():
    """What an unconfined process of the account could have left to strip a slot's confinement.
    The transient directory and the unit list are read before the drop-in helper unit starts."""
    config = HOME / ".config/systemd/user"
    running = running_slots()
    found_transient = transient(running)
    lane = lane_units({name for name in running})
    units = sorted({name for name, active in all_units()
                    if (active == "active" and name not in ALLOWED_UNITS and name not in running)
                    or (name.startswith(SLOT_PREFIX) and not SLOT_SERVICE.fullmatch(name))})
    return dict(
        dropins=dropins(),
        runtime=listing(RUNTIME / "systemd/user"),
        control=listing(RUNTIME / "systemd/user.control"),
        transient=found_transient,
        user_config=[name for name in listing(config)
                     if not (os.path.islink(config / name) and os.readlink(config / name) == "/dev/null")],
        environment=environment(),
        cron=cron(),
        units=units,
        processes=processes(lane),
    )


def layout():
    """Who owns each home path that sshd, PAM, the user manager or Python would read."""
    uid, found = os.getuid(), {}
    for name in LAYOUT:
        try:
            info = (HOME / name).lstat()
        except FileNotFoundError:
            found[name] = "absent"
            continue
        except OSError:
            found[name] = ""
            continue
        if info.st_uid == 0 and not info.st_mode & 0o022 and not stat.S_ISLNK(info.st_mode):
            found[name] = "root"
        elif info.st_uid == uid and stat.S_ISDIR(info.st_mode):
            found[name] = "user"
        else:
            found[name] = "other"
    return found


def code():
    files = [RUNNER / name for name in CODE]
    if not all(p.is_file() for p in files):
        return ""
    return hashlib.sha256(b"".join(p.read_bytes() for p in files)).hexdigest()


JOURNAL_LINES = 3000        # The newest journal entries read for the scratch kills
KILL_TEXT = "exceeded scratch_mib"
UNIT_NAME = re.compile(r"greybeard-x86-slot-[a-z0-9-]+")


def scratch_kills(unit=None, keep=5):
    """The last `keep` lines the launcher logged when it killed a run for scratch (x86_slot.scratch_message),
    from this account's own user journal, with the unit that logged each: {readable, entries, error}.
    A unit name narrows the read to that unit. `readable` is False, with the reason, when journalctl cannot
    be run or read the journal (no persistent journal, no access), so "no entries" and "cannot look" differ."""
    args = ["/usr/bin/journalctl", "--user", "--no-pager", "-o", "json", "-n", str(JOURNAL_LINES),
            "--output-fields=MESSAGE,_SYSTEMD_USER_UNIT"]
    if unit:
        args.append("_SYSTEMD_USER_UNIT=%s.service" % unit)
    try:
        proc = subprocess.run(args, capture_output=True, text=True, timeout=15, env=ENV)
    except (subprocess.TimeoutExpired, OSError) as error:
        return dict(readable=False, entries=[], error=type(error).__name__)
    if proc.returncode != 0:
        return dict(readable=False, entries=[], error=(proc.stderr.strip() or "exit %d" % proc.returncode)[-200:])
    entries = []
    for line in proc.stdout.splitlines():
        try:
            row = json.loads(line)
            message, name = row.get("MESSAGE"), row.get("_SYSTEMD_USER_UNIT") or ""
            stamp = int(row["__REALTIME_TIMESTAMP"]) / 1e6
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
        if isinstance(message, str) and KILL_TEXT in message:
            entries.append(dict(unit=name[:-len(".service")] if name.endswith(".service") else name,
                                utc=stamp, message=message[-400:]))
    return dict(readable=True, entries=entries[-keep:])


def kills_mode(args):
    """The controller's settle of a scratch ending: just the journal, for the one slot unit named (any other
    word reads every unit's lines rather than becoming a journalctl match)."""
    return scratch_kills(args[0] if args and UNIT_NAME.fullmatch(args[0]) else None)


def scratch_space():
    """The probe's scratch_kib (available) and scratch_total_kib of the filesystem under the slot
    account's scratch directory: what the general runner's disk admission measures. Both 0 when
    it cannot be read."""
    try:
        stat = os.statvfs(os.path.expanduser("~"))
    except OSError:
        return dict(scratch_kib=0, scratch_total_kib=0)
    return dict(scratch_kib=stat.f_bavail * stat.f_frsize >> 10,
                scratch_total_kib=stat.f_blocks * stat.f_frsize >> 10)


def probe(launcher="", properties=(), loopback_properties=()):
    # Hooks first: a drop-in directory in the transient directory applies to the next slot-named
    # transient unit, and systemd deletes it when that unit is collected (measured on Munin), so
    # the check units below would consume it before a later listing could see it.
    found_hooks = hooks()
    uid = os.getuid()
    nic = default_route()
    net = Path("/sys/class/net") / nic if nic else None
    info = {line.split(":")[0]: int(line.split()[1])
            for line in read("/proc/meminfo").splitlines() if line.endswith("kB")}
    delegated = read(f"/sys/fs/cgroup/user.slice/user-{uid}.slice/user@{uid}.service/cgroup.controllers")
    units = query("/usr/bin/systemctl", "--user", "list-units", "--type=service,scope", "--state=running",
                   "--plain", "--no-legend", "greybeard-x86-slot-*")
    named = [line.split()[0] for line in units.splitlines() if line.strip()]
    lane = lane_units(set(named))
    scopes = scan(lane)[1]
    return dict(
        hw_class="x86", name=socket.gethostname(), arch=platform.machine(),
        boot=read("/proc/sys/kernel/random/boot_id"), machine=read("/etc/machine-id"),
        python=platform.python_version(), kernel=platform.release(),
        os=read("/etc/os-release").splitlines()[0] if read("/etc/os-release") else "",
        cpus=os.cpu_count(), kib=info.get("MemTotal", 0), available=info.get("MemAvailable", 0),
        **scratch_space(),
        scratch_kills=scratch_kills(),
        swap=info.get("SwapTotal", 0) - info.get("SwapFree", 0),
        synced=query("/usr/bin/timedatectl", "show", "-p", "NTPSynchronized", "--value"),
        now=time.time(), load=read("/proc/loadavg").split()[:3],
        nic=nic, speed=read(net / "speed") if net else "", duplex=read(net / "duplex") if net else "",
        carrier=read(net / "carrier") if net else "", operstate=read(net / "operstate") if net else "",
        temp=temperature(),
        manager=manager(),
        linger=query("/usr/bin/loginctl", "show-user", str(uid), "-p", "Linger", "--value"),
        delegated=delegated.split(),
        yama=read("/proc/sys/kernel/yama/ptrace_scope"),
        # Slot units and session scopes that are not the lane's own (lane_units). The lane's are
        # reported beside, so the controller can match them with what it launched (x86_lane.vouched).
        running=len([name for name in named if name[:-len(".service")] not in lane]),
        lane=dict(units=sorted(lane), scopes=sorted(scopes)),
        confinement=confinement(launcher, properties),
        **(dict(loopback=loopback(launcher, loopback_properties)) if loopback_properties else {}),
        **(dict(loopback_error=dict(LOOPBACK_ERROR)) if LOOPBACK_ERROR else {}),
        # On every host: is any of what setup-x86-account --loopback installs there? (x86.loopback_state)
        loopback_present=present(),
        home=layout(),
        hooks=found_hooks,
        code=code(),
        # Pi-only evidence. Recorded as not applicable, never as passing.
        power="n/a", gpio="n/a", led="n/a", sd_card="n/a",
    )


if __name__ == "__main__":
    if sys.argv[1:2] == ["--scratch-kills"]:
        print(json.dumps(kills_mode(sys.argv[2:])))
        raise SystemExit(0)
    args = sys.argv[2:]
    split = args.index("--loopback") if "--loopback" in args else len(args)
    print(json.dumps(probe(sys.argv[1] if len(sys.argv) > 1 else "", tuple(args[:split]), tuple(args[split + 1:]))))

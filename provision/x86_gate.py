"""The manager-side gate for one x86 slot. Streamed from the controller for every slot, never installed.

The controller runs `python3 -I -B -c SOURCE SYSTEMD_RUN_ARGV...` in its own SSH session, as the
slot account, unconfined. This is trusted code on the controller's side of the boundary: it
never runs inside a slot.

1. Start the slot unit (the systemd-run argv after SOURCE) with its stdin and stdout on pipes.
   The launcher's first act in slot mode is to read one gate line from stdin, so it waits there.
2. Wait until the user manager reports the unit running with its main process in python, then
   collect what the manager and the kernel say about that exact unit: the properties the
   controller compares (x86.gate_faults), the Exec* command lines as structured data, the
   unit's cgroup.procs, the main process's exe, seccomp state, threads, mappings and initial
   environment names (read from /proc outside the slot, so nothing in the slot can filter them),
   the manager's environment, and the host's own resolution of the syscall filter groups.
3. Print those facts as one JSON line and read one line back from the controller. The controller
   sends the gate token only when every fact matches; otherwise it sends nothing.
4. With the token, and no slot output seen yet, forward the token to the launcher and relay the
   slot's output and exit status. Without it, or if the slot wrote anything before release, stop
   the unit and exit GATED without relaying anything.

A substituted ExecStart cannot release its own gate: the token exists only on the controller
until the facts match, and those facts include the exact ExecStart argv.

Detached mode (`--detach NAME MAXBYTES` before the systemd-run argv), for a task too long to hold a
session. The gate forks first. The child does steps 1 to 3 exactly as above on the inherited
session. After it forwards the token it prints one JSON line naming NAME, points its stdio at
/dev/null, starts its own session and tells the parent, which exits 0, so the controller's session
ends. The child then relays the slot's output into ~/.local/lib/greybeard-x86/long/NAME.out
(at most MAXBYTES) and, once the slot exits, writes its exit status as NAME.rc (renamed into place,
so NAME.rc is the completion marker). Three more modes, `poll`, `fetch` and `discard` NAME [UNIT],
are the controller's later short sessions: poll prints {rc, size, active}, fetch writes NAME.out to
stdout, discard removes both files. The gate still stops the unit when the controller withholds the
token, and NAME.rc is never written for a unit the gate refused.
"""
import json
import os
import re
import select
import signal
import subprocess
import sys
import time

GATED = 72                   # x86.GATED: the gate refused or the slot wrote before release.
RELAY_FAILED = 74            # x86.RELAY_FAILED: the relay could not keep the receipt.
WAIT_SECONDS = 10
MAPS_SETTLE = 2.0            # Seconds the gate keeps re-reading a slot's mappings that still look foreign.
MAPS_SPECIAL = ("[heap]", "[stack]", "[vdso]", "[vvar]", "[vvar_vclock]", "[vsyscall]")
ENV = dict(PATH="/usr/bin:/bin", XDG_RUNTIME_DIR="/run/user/%d" % os.getuid(), SYSTEMD_COLORS="0")
FIELDS = ("LoadState", "ActiveState", "SubState", "Type", "MainPID", "ControlPID", "ControlGroup",
          "Transient", "FragmentPath", "DropInPaths", "SystemCallFilter", "SystemCallErrorNumber",
          "SystemCallArchitectures", "RestrictAddressFamilies", "RestrictNamespaces",
          "MemoryDenyWriteExecute", "RestrictSUIDSGID", "NoNewPrivileges", "LockPersonality",
          "PrivateUsers", "KeyringMode", "CPUQuotaPerSecUSec", "MemoryMax", "MemorySwapMax",
          "TasksMax", "UnsetEnvironment", "Environment", "PassEnvironment", "EnvironmentFiles",
          "RuntimeMaxUSec", "TimeoutStopUSec", "OOMScoreAdjust", "CPUWeight", "NotifyAccess")
EXEC = ("ExecCondition", "ExecStartPre", "ExecStart", "ExecStartPost", "ExecReload", "ExecStop",
        "ExecStopPost")
ANSI = re.compile(r"\x1b\[[0-9;]*m")
LONG = ".local/lib/greybeard-x86/long"   # Beneath the staging directory the role creates.
LONG_NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,120}")
LONG_KEEP = 3 * 86400                    # A leftover result older than this is pruned.
MAX_BYTES = 64 << 20


def run(*argv):
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=6, env=ENV,
                              stdin=subprocess.DEVNULL)
    except (subprocess.TimeoutExpired, OSError):
        return ""
    return proc.stdout if proc.returncode == 0 else ""


def read(path, mode="r"):
    try:
        with open(path, mode) as fp:
            return fp.read()
    except OSError:
        return None


def show(unit, fields):
    found = {}
    for line in run("/usr/bin/systemctl", "--user", "show", unit, "-p", ",".join(fields)).splitlines():
        key, _, value = line.partition("=")
        found[key] = value
    return found


def bus_path(unit):
    return "/org/freedesktop/systemd1/unit/" + "".join(
        c if c.isalnum() else "_%02x" % ord(c) for c in unit)


def exec_lines(unit):
    """Each Exec* property as [path, argv, ignore_errors] entries, or None when unreadable."""
    lines = run("/usr/bin/busctl", "--user", "--json=short", "get-property", "org.freedesktop.systemd1",
                bus_path(unit), "org.freedesktop.systemd1.Service", *EXEC).splitlines()
    found = {}
    for index, prop in enumerate(EXEC):     # One JSON line per property, in the order asked.
        try:
            found[prop] = [entry[:3] for entry in json.loads(lines[index])["data"]]
        except (ValueError, KeyError, TypeError, IndexError):
            found[prop] = None
    return found


def groups():
    """The host's syscall filter groups, {"@name": [member, ...]}, from root-owned systemd."""
    found, current = {}, None
    for line in run("/usr/bin/systemd-analyze", "syscall-filter", "--no-pager").splitlines():
        line = ANSI.sub("", line)
        text = line.strip()
        if not text or text.startswith("#"):
            continue
        if not line[:1].isspace() and text.startswith("@"):
            current = found.setdefault(text, [])
        elif line[:1].isspace() and current is not None:
            current.append(text)
    return found


def read_maps(pid, settle=MAPS_SETTLE, step=0.02):
    """The names in /proc/PID/maps, re-read until none is foreign or settle seconds have passed.
    The slot is still in its launcher, waiting for the token, but the gate can read it while the
    loader still has /etc/ld.so.cache mapped (measured: 0.4% of early reads) or before anything
    is mapped. Only the last read is reported: a mapping that persists, as an injected one does,
    is still there, and x86.foreign decides on it, not this filter, which only says when to look
    again."""
    deadline = time.monotonic() + settle
    while True:
        maps = set()
        for line in (read("/proc/%s/maps" % pid) or "").splitlines():
            parts = line.split(None, 5)
            if len(parts) > 5:
                maps.add(parts[5].strip())
        looks_foreign = not maps or any(name not in MAPS_SPECIAL and not (
            name.startswith("/usr/") and not name.endswith(" (deleted)")) for name in maps)
        if not looks_foreign or time.monotonic() >= deadline:
            return sorted(maps)
        time.sleep(step)


def main_process(pid):
    """The main process as the kernel reports it, read from outside the slot."""
    if not pid.isdigit() or pid == "0":
        return {}
    status = read("/proc/%s/status" % pid) or ""
    fields = dict(line.split(":\t", 1) for line in status.splitlines() if ":\t" in line)
    maps = read_maps(pid)
    environ = read("/proc/%s/environ" % pid, "rb") or b""
    try:
        exe = os.readlink("/proc/%s/exe" % pid)
    except OSError:
        exe = ""
    return dict(exe=exe, seccomp=fields.get("Seccomp", "").strip(),
                no_new_privs=fields.get("NoNewPrivs", "").strip(), threads=fields.get("Threads", "").strip(),
                maps=maps,
                environ=sorted({entry.split(b"=", 1)[0].decode(errors="replace")
                                for entry in environ.split(b"\0") if entry}))


def manager_environment():
    """The user manager's environment with this account's uid, home and name as placeholders."""
    import pwd
    account = pwd.getpwuid(os.getuid())
    found = {}
    for line in run("/usr/bin/systemctl", "--user", "show-environment").splitlines():
        key, sep, value = line.partition("=")
        if sep:
            value = value.replace("/run/user/%d" % os.getuid(), "/run/user/{uid}")
            found[key] = {account.pw_dir: "{home}", account.pw_name: "{user}"}.get(value, value)
    return found


def pending(stream):
    """True when the slot has written to its stdout (or closed it)."""
    return bool(select.select([stream], [], [], 0)[0])


def wait_running(unit, proc, python):
    """Poll until the unit runs with python as its main process. Stops at WAIT_SECONDS, at slot
    output or at a slot exit; the facts then show what the manager reported."""
    deadline = time.monotonic() + WAIT_SECONDS
    while time.monotonic() < deadline and proc.poll() is None and not pending(proc.stdout):
        state = show(unit, ("SubState", "MainPID"))
        pid = state.get("MainPID", "0")
        if state.get("SubState") == "running" and pid != "0":
            try:
                if os.path.realpath("/proc/%s/exe" % pid) == python:
                    return
            except OSError:
                pass
        time.sleep(0.02)


def facts(unit, proc, python):
    found = dict(unit=unit, uid=os.getuid(), python=python, show=show(unit, FIELDS),
                 exec=exec_lines(unit), groups=groups(), manager_env=manager_environment())
    group = found["show"].get("ControlGroup", "")
    procs = read("/sys/fs/cgroup" + group + "/cgroup.procs") if group.startswith("/") else None
    found["procs"] = procs.split() if procs is not None else None
    found["main"] = main_process(found["show"].get("MainPID", "0"))
    found["early_output"] = pending(proc.stdout)
    found["exited"] = proc.poll()
    return found


def stop(unit, proc):
    run("/usr/bin/systemctl", "--user", "stop", unit)
    try:
        proc.stdin.close()
    except OSError:
        pass
    try:
        proc.wait(timeout=20)
    except subprocess.TimeoutExpired:
        proc.kill()
    raise SystemExit(GATED)


def long_dir(create=False):
    path = os.path.join(os.path.expanduser("~"), LONG)
    if create:
        os.makedirs(path, mode=0o700, exist_ok=True)
    return path


def fork_detached():
    """Fork before anything starts. The parent waits for the child to release the session (one
    byte on a pipe), then exits 0; if the child exits first, the parent exits with its status.
    Returns, in the child only, the pipe's write end."""
    ready, release = os.pipe()
    pid = os.fork()
    if pid:
        os.close(release)
        sent = os.read(ready, 1)
        if sent:
            os._exit(0)
        _, status = os.waitpid(pid, 0)
        os._exit(os.waitstatus_to_exitcode(status) & 0xFF)
    os.close(ready)
    close_inherited({release})
    return release


def close_inherited(keep):
    """Close every descriptor above stderr but keep: nothing of the SSH session but 0, 1 and 2
    (which release_session replaces) may outlive the controller's session in the slot or relay."""
    for entry in os.listdir("/proc/self/fd"):
        try:
            fd = int(entry)
            if fd > 2 and fd not in keep:
                os.close(fd)
        except (ValueError, OSError):
            pass


def release_session(release):
    """Child, once the token is forwarded and the one line is out: stdio to /dev/null so the
    controller's session can end, a session of its own, hangups ignored, then tell the parent."""
    null = os.open(os.devnull, os.O_RDWR)
    for fd in (0, 1, 2):
        os.dup2(null, fd)
    os.close(null)
    signal.signal(signal.SIGHUP, signal.SIG_IGN)
    try:
        os.setsid()
    except OSError:
        pass
    os.write(release, b"1")
    os.close(release)


def relay_to_file(proc, name, limit):
    """Copy the slot's output into NAME.out, keep at most limit bytes (the rest is read and
    dropped, so the slot never blocks), then publish NAME.rc with the slot's exit status. The
    marker is always published: if the receipt could not be kept (a write, fsync or rename
    failed, however the relay ended) its status is RELAY_FAILED, after stdout was drained."""
    directory = long_dir(create=True)
    for entry in os.listdir(directory):
        try:
            if time.time() - os.stat(os.path.join(directory, entry)).st_mtime > LONG_KEEP:
                os.unlink(os.path.join(directory, entry))
        except OSError:
            pass
    part = os.path.join(directory, name + ".out.part")
    code, kept, out = RELAY_FAILED, 0, None
    try:
        try:
            out = open(part, "wb")
        except OSError:
            pass
        failed = out is None
        while True:
            chunk = proc.stdout.read1(65536)
            if not chunk:
                break
            if out is not None and not failed:
                try:
                    piece = chunk[:max(0, limit - kept)]
                    out.write(piece)
                    kept += len(piece)
                except OSError:
                    failed = True
        if out is not None:
            try:
                out.flush()
                os.fsync(out.fileno())
            except OSError:
                failed = True
        status = proc.wait()
        if not failed:
            try:
                os.rename(part, os.path.join(directory, name + ".out"))
                code = status
            except OSError:
                failed = True
    finally:
        if out is not None:
            try:
                out.close()
            except OSError:
                pass
        if code == RELAY_FAILED:
            try:
                os.unlink(part)
            except OSError:
                pass
        marker = os.path.join(directory, name + ".rc.part")
        try:
            with open(marker, "w") as fp:
                fp.write("%d\n" % code)
                fp.flush()
                try:
                    os.fsync(fp.fileno())      # Best effort: the marker's absence is the worse failure.
                except OSError:
                    pass
            os.rename(marker, os.path.join(directory, name + ".rc"))
        except OSError:
            pass


def unit_active(unit):
    try:
        proc = subprocess.run(["/usr/bin/systemctl", "--user", "is-active", unit], capture_output=True,
                              text=True, timeout=10, env=ENV, stdin=subprocess.DEVNULL)
    except (subprocess.TimeoutExpired, OSError):
        return True              # Unknown is not gone.
    return proc.stdout.strip() in ("active", "activating", "deactivating", "reloading")


def long_main(argv):
    """poll, fetch or discard NAME [UNIT]: the controller's short sessions about a detached slot."""
    mode, name = argv[0], argv[1] if len(argv) > 1 else ""
    unit = argv[2] if len(argv) > 2 else ""
    if len(argv) > 3 or not LONG_NAME.fullmatch(name) or (unit and not LONG_NAME.fullmatch(unit)):
        raise SystemExit("x86 gate: expected poll, fetch or discard NAME [UNIT]")
    directory = long_dir()
    out, marker = os.path.join(directory, name + ".out"), os.path.join(directory, name + ".rc")
    if mode == "poll":
        try:
            with open(marker) as fp:
                code = int(fp.read().strip())
        except (OSError, ValueError):
            code = None
        try:
            size = os.stat(out).st_size
        except OSError:
            size = None
        active = unit_active(unit + ".service") if unit and code is None else False
        sys.stdout.write(json.dumps(dict(rc=code, size=size, active=active)) + "\n")
    elif mode == "fetch":
        with open(out, "rb") as fp:
            while chunk := fp.read(65536):
                sys.stdout.buffer.write(chunk)
        sys.stdout.buffer.flush()
    else:
        for path in (out, marker, out + ".part", marker + ".part"):
            try:
                os.unlink(path)
            except OSError:
                pass


def main(argv):
    if argv[:1] in (["poll"], ["fetch"], ["discard"]):
        return long_main(argv)
    detach = None
    if argv[:1] == ["--detach"]:
        if (len(argv) < 4 or not LONG_NAME.fullmatch(argv[1]) or not argv[2].isdigit()
                or not 0 < int(argv[2]) <= MAX_BYTES):
            raise SystemExit("x86 gate: expected --detach NAME MAXBYTES")
        detach, argv = (argv[1], int(argv[2])), argv[3:]
    unit = next((a[len("--unit="):] for a in argv if a.startswith("--unit=")), "")
    if not unit or not argv or argv[0] != "/usr/bin/systemd-run":
        raise SystemExit("x86 gate: expected a systemd-run argv with --unit=")
    unit += ".service"
    # The interpreter the unit runs: the first word after "--" (the controller compares it with the
    # unit's class: /usr/bin/python3, or the loopback copy). Its resolved path is what /proc/PID/exe
    # must show.
    command = argv[argv.index("--") + 1:] if "--" in argv else []
    python = os.path.realpath(command[0] if command and command[0].startswith("/usr/") else "/usr/bin/python3")
    release = fork_detached() if detach else None
    # A detached slot must not inherit the SSH session's stderr (or anything else of it): sshd
    # keeps the session open until every holder of the channel has closed it.
    proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=ENV,
                            cwd=os.path.expanduser("~"), close_fds=True,
                            **(dict(stderr=subprocess.DEVNULL) if detach else {}))
    wait_running(unit, proc, python)
    sys.stdout.write(json.dumps(facts(unit, proc, python)) + "\n")
    sys.stdout.flush()
    token = sys.stdin.buffer.readline(256).strip()
    if not token or pending(proc.stdout) or proc.poll() is not None:
        stop(unit, proc)
    proc.stdin.write(token + b"\n")
    proc.stdin.close()
    if detach:
        sys.stdout.write(json.dumps(dict(detached=detach[0])) + "\n")
        sys.stdout.flush()
        release_session(release)
        relay_to_file(proc, detach[0], detach[1])
        raise SystemExit(0)
    out = sys.stdout.buffer
    while True:
        chunk = proc.stdout.read1(65536)
        if not chunk:
            break
        out.write(chunk)
        out.flush()
    raise SystemExit(proc.wait())


if __name__ == "__main__":
    main(sys.argv[1:])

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
"""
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
RUNNER = HOME / ".local/lib/greybeard-x86"
CHECK_SCRATCH = HOME / "scratch/check"
# Order matters: the controller hashes the same files in the same order.
CODE = ("x86_worker.py", "rehearse.py", "pilot.py", "audit.py")
# One systemd property per argument, and one syscall or syscall group per SystemCallFilter=.
PROPERTY = re.compile(r"[A-Z][A-Za-z]+=[~@A-Za-z0-9_%.-]+")
LAYOUT = (".", ".ssh", ".ssh/authorized_keys", ".ssh/rc", ".config", ".pam_environment",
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


def confinement(launcher, properties):
    """What one confined transient unit observes. Empty when unasked, refused or unreadable."""
    if not launcher or not properties or not all(PROPERTY.fullmatch(p) for p in properties):
        return {}
    argv = ["/usr/bin/systemd-run", "--user", "--wait", "--pipe", "--quiet", "--collect", "--same-dir",
            "--unit=greybeard-x86-confcheck-" + secrets.token_hex(6),
            *("-p" + p for p in properties), "--", "/usr/bin/python3", "-I", "-B", "-c", launcher, "check"]
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=15, stdin=subprocess.DEVNULL,
                              env=ENV, cwd=HOME)
        row = json.loads(proc.stdout.strip().splitlines()[-1]) if proc.returncode == 0 else {}
    except (subprocess.TimeoutExpired, OSError, ValueError, IndexError):
        return {}
    finally:
        shutil.rmtree(CHECK_SCRATCH, ignore_errors=True)
    return row if isinstance(row, dict) else {}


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


def probe(launcher="", properties=()):
    uid = os.getuid()
    nic = default_route()
    net = Path("/sys/class/net") / nic if nic else None
    info = {line.split(":")[0]: int(line.split()[1])
            for line in read("/proc/meminfo").splitlines() if line.endswith("kB")}
    delegated = read(f"/sys/fs/cgroup/user.slice/user-{uid}.slice/user@{uid}.service/cgroup.controllers")
    units = query("/usr/bin/systemctl", "--user", "list-units", "--type=service,scope", "--state=running",
                   "--plain", "--no-legend", "greybeard-x86-slot-*")
    return dict(
        hw_class="x86", name=socket.gethostname(), arch=platform.machine(),
        boot=read("/proc/sys/kernel/random/boot_id"), machine=read("/etc/machine-id"),
        python=platform.python_version(), kernel=platform.release(),
        os=read("/etc/os-release").splitlines()[0] if read("/etc/os-release") else "",
        cpus=os.cpu_count(), kib=info.get("MemTotal", 0), available=info.get("MemAvailable", 0),
        swap=info.get("SwapTotal", 0) - info.get("SwapFree", 0),
        synced=query("/usr/bin/timedatectl", "show", "-p", "NTPSynchronized", "--value"),
        now=time.time(), load=read("/proc/loadavg").split()[:3],
        nic=nic, speed=read(net / "speed") if net else "", duplex=read(net / "duplex") if net else "",
        carrier=read(net / "carrier") if net else "", operstate=read(net / "operstate") if net else "",
        temp=temperature(),
        manager=manager(),
        linger=query("/usr/bin/loginctl", "show-user", str(uid), "-p", "Linger", "--value"),
        delegated=delegated.split(),
        running=len([line for line in units.splitlines() if line.strip()]),
        confinement=confinement(launcher, properties),
        home=layout(),
        code=code(),
        # Pi-only evidence. Recorded as not applicable, never as passing.
        power="n/a", gpio="n/a", led="n/a", sd_card="n/a",
    )


if __name__ == "__main__":
    print(json.dumps(probe(sys.argv[1] if len(sys.argv) > 1 else "", tuple(sys.argv[2:]))))

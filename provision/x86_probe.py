"""Read-only facts from one designated x86 host. Streamed over pinned SSH, never installed.

It changes nothing on the host. Missing evidence is reported as empty, never as a pass.
Given the slot confinement properties as arguments, it starts one harmless transient unit under
them and reports what the confined process actually observed, never what was requested.
"""
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import secrets
import socket
import subprocess
import sys
import time

RUNNER = Path.home() / ".local/lib/greybeard-x86"
# Order matters: the controller hashes the same files in the same order.
CODE = ("x86_worker.py", "rehearse.py", "pilot.py", "audit.py")
PROPERTY = re.compile(r"[A-Z][A-Za-z]+=[~@A-Za-z0-9_%.-]+")
# Runs inside the confined unit. Each entry is an effect observed from inside, not a setting.
CHECK = r"""
import json, mmap, os, socket, tempfile
def denied(fn):
    try:
        fn()
    except OSError:
        return True
    return False
def sock(family, kind):
    return lambda: socket.socket(family, kind).close()
def suid():
    with tempfile.NamedTemporaryFile(dir=os.environ.get("XDG_RUNTIME_DIR") or None) as f:
        os.chmod(f.name, 0o4700)
status = dict(line.split(":\t", 1) for line in open("/proc/self/status").read().splitlines() if ":\t" in line)
cgroup = "/sys/fs/cgroup" + open("/proc/self/cgroup").read().strip().split(":", 2)[2]
def limit(name):
    try:
        return open(cgroup + "/" + name).read().strip()
    except OSError:
        return ""
uid = os.getuid()
print(json.dumps(dict(
    network=all(map(denied, (sock(socket.AF_INET, socket.SOCK_STREAM), sock(socket.AF_INET6, socket.SOCK_STREAM),
                             sock(socket.AF_NETLINK, socket.SOCK_RAW), sock(socket.AF_PACKET, socket.SOCK_DGRAM),
                             sock(socket.AF_UNIX, socket.SOCK_STREAM), socket.socketpair))),
    namespaces=denied(lambda: os.unshare(os.CLONE_NEWUSER)) and denied(lambda: os.unshare(os.CLONE_NEWNET)),
    no_new_privs=status.get("NoNewPrivs", "").strip() == "1",
    seccomp=status.get("Seccomp", "").strip() == "2",
    wx=denied(lambda: mmap.mmap(-1, 4096, prot=mmap.PROT_READ | mmap.PROT_WRITE | mmap.PROT_EXEC).close()),
    suid=denied(suid),
    users=open("/proc/self/uid_map").read().split() == [str(uid), str(uid), "1"],
    cpu=limit("cpu.max"), memory=limit("memory.max"), swap=limit("memory.swap.max"), tasks=limit("pids.max"))))
"""


def read(file):
    try:
        return Path(file).read_text().strip("\0\n ")
    except OSError:
        return ""


def query(*args):
    try:
        proc = subprocess.run(args, capture_output=True, text=True, timeout=6)
        return proc.stdout.strip() if proc.returncode == 0 else ""
    except (subprocess.TimeoutExpired, OSError):
        return ""


def manager():
    """User manager state. is-system-running exits non-zero for "degraded", so keep its output."""
    try:
        proc = subprocess.run(["systemctl", "--user", "is-system-running"],
                              capture_output=True, text=True, timeout=6)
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


def confinement(properties):
    """What one confined transient unit observes. Empty when unasked, refused or unreadable."""
    if not properties or not all(PROPERTY.fullmatch(p) for p in properties):
        return {}
    argv = ["systemd-run", "--user", "--wait", "--pipe", "--quiet", "--collect",
            "--unit=greybeard-x86-confcheck-" + secrets.token_hex(6),
            *("-p" + p for p in properties), "--", "/usr/bin/python3", "-I", "-B", "-c", CHECK]
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=15, stdin=subprocess.DEVNULL)
        row = json.loads(proc.stdout.strip().splitlines()[-1]) if proc.returncode == 0 else {}
    except (subprocess.TimeoutExpired, OSError, ValueError, IndexError):
        return {}
    return row if isinstance(row, dict) else {}


def code():
    files = [RUNNER / name for name in CODE]
    if not all(p.is_file() for p in files):
        return ""
    return hashlib.sha256(b"".join(p.read_bytes() for p in files)).hexdigest()


def probe(properties=()):
    uid = os.getuid()
    nic = default_route()
    net = Path("/sys/class/net") / nic if nic else None
    info = {line.split(":")[0]: int(line.split()[1])
            for line in read("/proc/meminfo").splitlines() if line.endswith("kB")}
    delegated = read(f"/sys/fs/cgroup/user.slice/user-{uid}.slice/user@{uid}.service/cgroup.controllers")
    units = query("systemctl", "--user", "list-units", "--type=service,scope", "--state=running",
                   "--plain", "--no-legend", "greybeard-x86-slot-*")
    return dict(
        hw_class="x86", name=socket.gethostname(), arch=platform.machine(),
        boot=read("/proc/sys/kernel/random/boot_id"), machine=read("/etc/machine-id"),
        python=platform.python_version(), kernel=platform.release(),
        os=read("/etc/os-release").splitlines()[0] if read("/etc/os-release") else "",
        cpus=os.cpu_count(), kib=info.get("MemTotal", 0), available=info.get("MemAvailable", 0),
        swap=info.get("SwapTotal", 0) - info.get("SwapFree", 0),
        synced=query("timedatectl", "show", "-p", "NTPSynchronized", "--value"),
        now=time.time(), load=read("/proc/loadavg").split()[:3],
        nic=nic, speed=read(net / "speed") if net else "", duplex=read(net / "duplex") if net else "",
        carrier=read(net / "carrier") if net else "", operstate=read(net / "operstate") if net else "",
        temp=temperature(),
        manager=manager(),
        linger=query("loginctl", "show-user", str(uid), "-p", "Linger", "--value"),
        delegated=delegated.split(),
        running=len([line for line in units.splitlines() if line.strip()]),
        confinement=confinement(properties),
        code=code(),
        # Pi-only evidence. Recorded as not applicable, never as passing.
        power="n/a", gpio="n/a", led="n/a", sd_card="n/a",
    )


if __name__ == "__main__":
    print(json.dumps(probe(tuple(sys.argv[1:]))))

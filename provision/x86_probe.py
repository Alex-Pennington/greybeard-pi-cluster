"""Read-only facts from one designated x86 host. Streamed over pinned SSH, never installed.

It changes nothing on the host. Missing evidence is reported as empty, never as a pass.
"""
import hashlib
import json
import os
from pathlib import Path
import platform
import socket
import subprocess
import time

RUNNER = Path.home() / ".local/lib/greybeard-x86"
# Order matters: the controller hashes the same files in the same order.
CODE = ("x86_worker.py", "rehearse.py", "pilot.py", "audit.py")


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


def code():
    files = [RUNNER / name for name in CODE]
    if not all(p.is_file() for p in files):
        return ""
    return hashlib.sha256(b"".join(p.read_bytes() for p in files)).hexdigest()


def probe():
    uid = os.getuid()
    nic = default_route()
    net = Path("/sys/class/net") / nic if nic else None
    info = {line.split(":")[0]: int(line.split()[1])
            for line in read("/proc/meminfo").splitlines() if line.endswith("kB")}
    delegated = read(f"/sys/fs/cgroup/user.slice/user-{uid}.slice/user@{uid}.service/cgroup.controllers")
    scopes = query("systemctl", "--user", "list-units", "--type=scope", "--state=running",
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
        running=len([line for line in scopes.splitlines() if line.strip()]),
        code=code(),
        # Pi-only evidence. Recorded as not applicable, never as passing.
        power="n/a", gpio="n/a", led="n/a", sd_card="n/a",
    )


if __name__ == "__main__":
    print(json.dumps(probe()))

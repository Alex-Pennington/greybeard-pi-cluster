"""Run with Ansible on one pinned worker. The controller keeps these fields private."""
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import socket
import subprocess
import time

# Streamed scripts receive the identical helper as a preamble.
if "power_sample" not in globals():
    from power_window import power_sample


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


def cloud():
    try:
        result = subprocess.run(["cloud-init", "status", "--format", "json"], capture_output=True,
                                timeout=6, check=False)
        data = json.loads(result.stdout)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return "unknown"
    if (data.get("status") != "done" or data.get("errors") or data.get("datasource") != "nocloud"):
        return "incomplete"
    warnings = data.get("recoverable_errors") or {}
    if not result.returncode and not warnings:
        return "done"
    expected = ("Could not find module named cc_netplan_nm_patch "
                "(searched ['cc_netplan_nm_patch', 'cloudinit.config.cc_netplan_nm_patch'])")
    if result.returncode == 2 and warnings == {"WARNING": [expected]}:
        return "degraded-netplan-module"
    return "unexpected-warning"


def probe():
    net = Path("/sys/class/net/eth0")
    tree = Path("/usr/local/lib/greybeard")
    pilot = Path.home() / "greybeard"
    sources = [pilot / name for name in ("pilot.py", "audit.py")]
    info = {line.split(":")[0]: int(line.split()[1])
            for line in read("/proc/meminfo").splitlines() if line.endswith("kB")}
    flags = query("vcgencmd", "get_throttled")
    packages = ("bluez", "libbluetooth3", "libtalloc2", "libwbclient0")
    return dict(
        name=socket.gethostname(), model=read("/proc/device-tree/model"),
        serial=read("/proc/device-tree/serial-number"), mac=read(net / "address"),
        machine=read("/etc/machine-id"), boot=read("/proc/sys/kernel/random/boot_id"),
        arch=platform.machine(), python=platform.python_version(), kernel=platform.release(),
        cpus=os.cpu_count(), os=read("/etc/os-release").splitlines()[0],
        kib=info["MemTotal"], available=info["MemAvailable"],
        swap=info["SwapTotal"] - info["SwapFree"],
        synced=query("timedatectl", "show", "-p", "NTPSynchronized", "--value"),
        now=time.time(), speed=read(net / "speed"), duplex=read(net / "duplex"),
        carrier=read(net / "carrier"), counters={
            key: read(net / "statistics" / key)
            for key in ("rx_errors", "tx_errors", "rx_dropped", "tx_dropped", "collisions")},
        temp=read("/sys/class/thermal/thermal_zone0/temp"), flags=flags, power=power_sample(flags),
        root=shutil.disk_usage("/").total, free=shutil.disk_usage("/").free,
        card=read("/sys/block/mmcblk0/device/cid"),
        controllers=read("/sys/fs/cgroup/cgroup.controllers"),
        gpio="dtoverlay=gpio-shutdown,gpio_pin=21" in read("/boot/firmware/config.txt").splitlines(),
        admin=read(tree / "ssh-policy"), ready=read(tree / "installed"), cloud=cloud(),
        versions={pkg: query("dpkg-query", "-W", "-f=" + "$" + "{Status}|" + "$" +
                             "{Architecture}|" + "$" + "{Version}", pkg) for pkg in packages},
        worker=query("systemctl", "--user", "show", "-p", "ActiveState",
                     "--value", "greybeard.service"),
        checkin=query("systemctl", "--user", "is-active", "greybeard-checkin.service"),
        linger=query("loginctl", "show-user", str(os.getuid()), "-p", "Linger", "--value"),
        code=(hashlib.sha256(b"".join(p.read_bytes() for p in sources)).hexdigest()
              if all(p.is_file() for p in sources) else ""),
    )


if __name__ == "__main__":
    print(json.dumps(probe()))

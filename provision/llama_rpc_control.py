"""Start, stop or report the llama.cpp RPC server on one Pi worker.

Fixed operations: status, start SHA256 COORDINATOR, stop, purge. No caller-supplied paths or commands.
maintenance.yml streams this file to root; llama_rpc_check.yml streams it to the unprivileged worker
account for status.

start runs the pinned ggml-rpc-server as the transient unit greybeard-llama-rpc under a memory cgroup of
512 MiB with no swap, bound to this board's wired address, reachable from the coordinator only. It refuses,
before any change, a board without the memory cgroup controller: the limit would not be enforced.
stop ends the unit and restores the network settings start changed. The tensor cache stays on the card;
purge is stop, then the cache files are removed.
"""
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import time

UNIT = "greybeard-llama-rpc"
BINARY = "usr/local/lib/greybeard/llama-rpc/ggml-rpc-server"
STATE = "var/lib/greybeard-llama-rpc"       # systemd StateDirectory. The cache is STATE/rpc.
SAVED = "run/greybeard-llama-rpc/sysctl.json"
PORT = 50052
MEMORY_MAX = 512 * 2**20
THREADS = 3                                 # One core stays free for SSH, check-in and the kernel.
RUNTIME_MAX = 12 * 3600                     # A forgotten window ends by itself.
RESERVE_KIB = 131072                        # The worker health floor, kept free beside the unit's limit.
FREE_DISK = 2 * 2**30                       # Health needs 1 GiB free; the cache may take most of another.
TEMP_MAX = 70000
SYSCTLS = {"net/ipv4/tcp_low_latency": "1", "net/core/rmem_max": "4194304", "net/core/wmem_max": "4194304"}
SYSTEMCTL, SYSTEMD_RUN, VCGENCMD = "/usr/bin/systemctl", "/usr/bin/systemd-run", "/usr/bin/vcgencmd"


class Refused(Exception):
    """Nothing was changed."""


def run(argv, check=True):
    try:
        done = subprocess.run(argv, check=check, timeout=120, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, text=True)
    except OSError:
        if check:
            raise
        return ""       # A reading that cannot be taken reads as empty, which every check refuses.
    return done.stdout


def text(root, name):
    try:
        return (root / name).read_text().strip()
    except OSError:
        return ""


def meminfo(root):
    return {line.split(":")[0]: int(line.split()[1])
            for line in text(root, "proc/meminfo").splitlines() if line.endswith("kB")}


def unit(run=run):
    """The unit as systemd reports it. A unit that does not exist reads as inactive."""
    out = run([SYSTEMCTL, "show", UNIT + ".service", "-p",
               "ActiveState,Result,MemoryMax,MemorySwapMax,OOMPolicy,ControlGroup"], check=False)
    return dict(line.split("=", 1) for line in out.splitlines() if "=" in line)


def cgroup(root, shown, name):
    """One figure of the unit's own cgroup, or None: what the kernel enforces, not what was asked for."""
    group = shown.get("ControlGroup", "")
    value = text(root, "sys/fs/cgroup" + group + "/" + name) if group.startswith("/") else ""
    return int(value) if value.isdigit() else None


def fields(root, shown, name):
    """A cgroup file of `key value` lines, such as memory.stat."""
    group = shown.get("ControlGroup", "")
    rows = text(root, "sys/fs/cgroup" + group + "/" + name).splitlines() if group.startswith("/") else ()
    return {row.split()[0]: int(row.split()[1]) for row in rows if len(row.split()) == 2 and row.split()[1].isdigit()}


def source_address(coordinator):
    """The address this board uses toward the coordinator. Nothing is sent."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.connect((coordinator, 9))
        return probe.getsockname()[0]


def listening(address, root=Path("/"), tries=40):
    """Read the kernel's socket table. A test connection would come from the board's own address, which the
    unit's packet filter refuses: only the coordinator may connect."""
    local = "%08X:%04X" % (int.from_bytes(socket.inet_aton(address), sys.byteorder), PORT)
    for _ in range(tries):
        rows = (line.split() for line in text(root, "proc/net/tcp").splitlines()[1:])
        if any(row[1] == local and row[3] == "0A" for row in rows):     # 0A: listening
            return True
        time.sleep(0.25)
    return False


def throttled(run=run):
    return run([VCGENCMD, "get_throttled"], check=False).strip()


def disk_free(root):
    usage = os.statvfs(root / "var/lib")
    return usage.f_bavail * usage.f_frsize


def status(root, run=run):
    shown, info = unit(run), meminfo(root)
    binary = root / BINARY
    # memory.current and memory.peak count the file cache of the tensors written to the card, which the kernel
    # drops when the limit nears. anon is what it cannot drop; an oom_kill means the limit was too small.
    stat, events = fields(root, shown, "memory.stat"), fields(root, shown, "memory.events")
    return dict(
        unit=shown.get("ActiveState", "inactive"), result=shown.get("Result", ""),
        memory_controller="memory" in text(root, "sys/fs/cgroup/cgroup.controllers").split(),
        memory_max=cgroup(root, shown, "memory.max"), memory_current=cgroup(root, shown, "memory.current"),
        memory_peak=cgroup(root, shown, "memory.peak"), swap_current=cgroup(root, shown, "memory.swap.current"),
        anon=stat.get("anon"), file=stat.get("file"), oom_kills=events.get("oom_kill"),
        link_mbps=text(root, "sys/class/net/eth0/speed") or None,
        swap_total_kib=info.get("SwapTotal"), available_kib=info.get("MemAvailable"),
        sysctl={name: text(root, "proc/sys/" + name) for name in SYSCTLS},
        sysctl_saved=(root / SAVED).is_file(),
        binary_sha256=hashlib.sha256(binary.read_bytes()).hexdigest() if binary.is_file() else None,
        temp=text(root, "sys/class/thermal/thermal_zone0/temp"), flags=throttled(run), port=PORT,
        disk_free=disk_free(root))


def precheck(root, sha256, run, free_disk):
    now = status(root, run)
    if not now["memory_controller"]:
        raise Refused("no memory cgroup controller on this board: MemoryMax would not be enforced")
    if now["swap_total_kib"] != 0:
        raise Refused("swap is configured")
    if now["flags"] != "throttled=0x0":
        raise Refused("power or throttle flags are set: " + now["flags"][:40])
    if not now["temp"].isdigit() or not 0 < int(now["temp"]) < TEMP_MAX:
        raise Refused("temperature")
    need = MEMORY_MAX // 1024 + RESERVE_KIB
    if (now["available_kib"] or 0) < need:
        raise Refused("not enough memory: %d KiB available, %d KiB needed" % (now["available_kib"] or 0, need))
    if now["binary_sha256"] != sha256:
        raise Refused("the installed server binary is not the pinned build")
    if free_disk(root) < FREE_DISK:
        raise Refused("less than 2 GiB free for the tensor cache")
    return now


def save_sysctls(root):
    """Record the values found, once: a second start must not record the values the first one wrote."""
    saved = root / SAVED
    if not saved.is_file():
        saved.parent.mkdir(parents=True, exist_ok=True)
        saved.parent.chmod(0o755)       # The unprivileged status must see whether the file is there.
        saved.write_text(json.dumps({name: text(root, "proc/sys/" + name) for name in SYSCTLS}))
    for name, value in SYSCTLS.items():
        (root / "proc/sys" / name).write_text(value + "\n")


def restore_sysctls(root):
    saved = root / SAVED
    if not saved.is_file():
        return False
    before = json.loads(saved.read_text())
    for name in SYSCTLS:
        if re.fullmatch(r"\d+", before.get(name, "")):
            (root / "proc/sys" / name).write_text(before[name] + "\n")
    wrong = [name for name in SYSCTLS if before.get(name) and text(root, "proc/sys/" + name) != before[name]]
    if wrong:
        raise RuntimeError("could not restore " + ", ".join(wrong))
    saved.unlink()
    saved.parent.rmdir()
    return True


def launch(address, coordinator):
    """The transient unit's command line. Every limit is a unit property, so systemd and the kernel hold it."""
    properties = (
        "Description=Greybeard llama.cpp RPC server (maintenance window)",
        "MemoryAccounting=yes", "MemoryMax=512M", "MemorySwapMax=0", "OOMPolicy=stop",
        "TasksMax=32", "Nice=5", "Restart=no", "RuntimeMaxSec=%d" % RUNTIME_MAX,
        "DynamicUser=yes", "StateDirectory=" + UNIT, "Environment=LLAMA_CACHE=/" + STATE,
        "NoNewPrivileges=yes", "ProtectSystem=strict", "ProtectHome=yes", "PrivateTmp=yes",
        "PrivateDevices=yes", "RestrictAddressFamilies=AF_INET AF_UNIX AF_NETLINK",
        # The RPC protocol has no authentication: only the coordinator may reach the port.
        "IPAddressDeny=any", "IPAddressAllow=" + coordinator,
    )
    argv = [SYSTEMD_RUN, "--unit=" + UNIT, "--quiet"]     # Returns once the unit has started or failed.
    for item in properties:
        argv += ["-p", item]
    return argv + ["/" + BINARY, "--host", address, "--port", str(PORT), "--threads", str(THREADS), "--cache"]


def start(root, sha256, coordinator, run=run, address=source_address, listening=listening, free_disk=disk_free):
    precheck(root, sha256, run, free_disk)
    if unit(run).get("ActiveState") in ("active", "activating"):
        return dict(status(root, run), changed=False)
    run([SYSTEMCTL, "reset-failed", UNIT + ".service"], check=False)     # A unit left failed keeps its name.
    bind = address(coordinator)
    save_sysctls(root)
    try:
        run(launch(bind, coordinator))
        shown = unit(run)
        if (shown.get("ActiveState") != "active" or cgroup(root, shown, "memory.max") != MEMORY_MAX
                or cgroup(root, shown, "memory.swap.max") not in (0, None)):
            raise RuntimeError("the unit is not running under the 512 MiB limit")
        if not listening(bind):
            raise RuntimeError("the server does not listen")
    except (RuntimeError, OSError, subprocess.SubprocessError):
        stop(root, run)
        raise
    return dict(status(root, run), changed=True)


def stop(root, run=run):
    was = unit(run).get("ActiveState") not in (None, "inactive")
    run([SYSTEMCTL, "stop", UNIT + ".service"], check=False)        # An absent unit makes stop fail.
    run([SYSTEMCTL, "reset-failed", UNIT + ".service"], check=False)
    restored = restore_sysctls(root)
    after = status(root, run)
    if after["unit"] not in ("inactive", "failed") or after["sysctl_saved"]:
        raise RuntimeError("the unit is still running or its settings are not restored")
    return dict(after, changed=bool(was or restored))


def purge(root, run=run):
    """stop, then remove the cached tensors: regular files in the one cache folder, nothing else."""
    result = stop(root, run)
    removed = 0
    cache = (root / STATE).resolve() / "rpc"
    if cache.is_symlink():      # The service account owns the parent: never follow what it may have left there.
        raise RuntimeError("the cache folder is a link")
    for file in cache.glob("*"):
        if file.is_file() and not file.is_symlink():
            file.unlink()
            removed += 1
    return dict(result, changed=bool(result["changed"] or removed), cache_files_removed=removed)


def main(argv, root=Path("/")):
    operation = argv[0] if argv else ""
    if operation == "status":
        return status(root)
    if operation not in ("start", "stop", "purge") or os.geteuid() != 0:
        raise SystemExit("LLAMA-FAILED: unknown operation or not root")
    try:
        if operation != "start":
            return stop(root) if operation == "stop" else purge(root)
        sha256, coordinator = argv[1:3]
        if not re.fullmatch(r"[0-9a-f]{64}", sha256) or not ipaddress.IPv4Address(coordinator).is_private:
            raise ValueError("start needs the pinned SHA-256 and a private coordinator address")
        return start(root, sha256, coordinator)
    except Refused as error:
        raise SystemExit("LLAMA-REFUSED: %s" % error)
    except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as error:
        raise SystemExit("LLAMA-FAILED: %s" % str(error)[:200])


if __name__ == "__main__":
    print(json.dumps(main(sys.argv[1:])))

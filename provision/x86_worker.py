"""One x86 slot of the versioned 1,024-task synthetic control.

In production the slot launcher (x86_slot.py) imports this module from a verified scratch copy
and calls run() inside a transient user unit of the host's dedicated slot account, under
x86.CONFINEMENT and Landlock. The launcher holds the slot lock, with the same rule as claim():
never more slots than min(installed cap, the record's cap). main() and claim() keep that rule
for a direct run.
"""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import platform
import resource
import sys
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import pilot  # noqa: E402
import rehearse  # noqa: E402

RUNTIME = Path("/run/user") / str(os.getuid())
# The cap the role installed on this host. claim() never exceeds it, whatever the caller passes.
CAP_FILE = HERE / "slots"
HW_CLASS = "x86"
ARCH = "x86_64"
ADDRESS_LIMIT = 512 << 20
CPU_SECONDS = (100, 110)


def spec():
    """The manifest both sides hash. The controller builds the same one from its own copies."""
    result = rehearse.manifest()
    result["worker"] = hashlib.sha256((HERE / "x86_worker.py").read_bytes()).hexdigest()
    result["hw_class"] = HW_CLASS
    return result


def temperature():
    values = []
    for zone in Path("/sys/class/thermal").glob("thermal_zone*/temp"):
        try:
            value = int(zone.read_text().strip())
        except (OSError, ValueError):
            continue
        if value > 0:
            values.append(value)
    return max(values) if values else None


def health():
    info = {}
    for line in Path("/proc/meminfo").read_text().splitlines():
        if line.endswith("kB"):
            info[line.split(":")[0]] = int(line.split()[1])
    return dict(utc=time.time(), temp=temperature(), available=info["MemAvailable"],
                load=float(Path("/proc/loadavg").read_text().split()[0]))


def installed_cap():
    """The slot cap the role wrote on this host. A missing or invalid file refuses every claim."""
    try:
        cap = int(CAP_FILE.read_text().strip())
    except (OSError, ValueError):
        raise SystemExit("No installed slot cap on this host; apply the x86 role") from None
    if not 1 <= cap <= 16:
        raise SystemExit("Invalid installed slot cap")
    return cap


def claim(slots):
    """Hold the first free slot lock, or refuse. The cap is min(installed cap, slots).

    The lock lives in the user's runtime directory. The kernel drops it when the process exits.
    """
    cap = min(installed_cap(), slots)
    for index in range(cap):
        handle = (RUNTIME / f"greybeard-x86-slot-{index}.lock").open("a")
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            handle.close()
            continue
        return index, handle
    raise SystemExit("All x86 slots on this host are busy")


def run(mid, start, count, slot):
    if (platform.machine() != ARCH or not 0 <= start < 1024
            or not 1 <= count <= 16 or start + count > 1024):
        raise ValueError("Invalid x86 batch")
    resource.setrlimit(resource.RLIMIT_AS, (ADDRESS_LIMIT, ADDRESS_LIMIT))
    resource.setrlimit(resource.RLIMIT_CPU, CPU_SECONDS)
    cores = sorted(os.sched_getaffinity(0))
    os.sched_setaffinity(0, {cores[slot % len(cores)]})
    manifest = spec()
    if pilot.digest(pilot.canonical(manifest)) != mid:
        raise ValueError("Build or Python version mismatch")
    boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    before = health()
    for i in range(start, start + count):
        task = manifest["tasks"][i]
        begin = time.monotonic()
        errors = pilot.simulate(task)
        elapsed = time.monotonic() - begin
        after = health()
        row = dict(manifest=mid, task=task, errors=errors, host=platform.node(), boot=boot,
                   seconds=elapsed, before=before, after=after, slot=slot,
                   rss_KiB=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                   cpu=next(iter(os.sched_getaffinity(0))), hw_class=HW_CLASS, arch=ARCH)
        print(json.dumps(row, separators=(",", ":"), allow_nan=False), flush=True)
        before = after


def main(argv):
    if len(argv) != 4:
        raise SystemExit("Expected DIGEST START COUNT SLOTS")
    slots = int(argv[3])
    if not 1 <= slots <= 16:
        raise SystemExit("Invalid slot cap")
    slot, _handle = claim(slots)
    run(argv[0], int(argv[1]), int(argv[2]), slot)


if __name__ == "__main__":
    os.umask(0o077)
    main(sys.argv[1:])

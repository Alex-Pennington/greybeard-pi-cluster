"""Single-core, memory-bounded ARM64 worker for the versioned 1,024-task control."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import platform
import resource
import signal
import sys
import time

HERE = Path(__file__).resolve().parent
PILOT = Path.home() / "greybeard"
sys.path[:0] = [str(PILOT), str(HERE)]
import pilot  # noqa: E402
import rehearse  # noqa: E402
from pilot_worker import health  # noqa: E402

HW_CLASS = "pi4"   # Every task record names its hardware class, as x86 records do.
ARCH = "aarch64"


def run(mid, start, count, interrupt=False, tolerate=False):
    if (platform.machine() != ARCH or not 0 <= start < 1024
            or not 1 <= count <= 16 or start + count > 1024):
        raise ValueError("Invalid ARM batch")
    resource.setrlimit(resource.RLIMIT_AS, (192 << 20, 192 << 20))
    resource.setrlimit(resource.RLIMIT_CPU, (50, 55))
    cores = sorted(os.sched_getaffinity(0))
    os.sched_setaffinity(0, {cores[start // count % len(cores)]})
    spec = rehearse.manifest()
    spec["batch"] = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    spec["guard"] = hashlib.sha256(
        (HERE / "pilot_worker.py").read_bytes() + (HERE / "power_window.py").read_bytes()).hexdigest()
    if pilot.digest(pilot.canonical(spec)) != mid:
        raise ValueError("Build or Python version mismatch")
    boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    before = health(tolerate)
    for i in range(start, start + count):
        task = spec["tasks"][i]
        begin = time.monotonic()
        errors = pilot.simulate(task)
        elapsed = time.monotonic() - begin
        after = health(tolerate)
        row = dict(manifest=mid, task=task, errors=errors, host=platform.node(),
                   boot=boot, hw_class=HW_CLASS, arch=ARCH, seconds=elapsed, before=before, after=after,
                   rss_KiB=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                   cpu=next(iter(os.sched_getaffinity(0))))
        print(json.dumps(row, separators=(",", ":"), allow_nan=False), flush=True)
        if interrupt:
            # Only this disposable process, after one result. No system service is signaled.
            signal.raise_signal(signal.SIGTERM)
        before = after


if __name__ == "__main__":
    os.umask(0o077)
    lock = Path("/run/user") / str(os.getuid()) / "greybeard-batch.lock"
    with lock.open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        flags = sys.argv[4:]
        if not set(flags) <= {"--interrupt-test", "--tolerate-power"}:
            raise ValueError("Unknown option")
        run(sys.argv[1], int(sys.argv[2]), int(sys.argv[3]), "--interrupt-test" in flags,
            "--tolerate-power" in flags)

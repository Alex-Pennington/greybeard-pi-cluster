"""Execute a slice of the fixed synthetic pilot on a qualified Pi, in RAM."""
import hashlib
import json
import os
from pathlib import Path
import platform
import resource
import subprocess
import sys
import tempfile
import time

# Streamed scripts receive the identical helper as a preamble.
if "power_sample" not in globals():
    from power_window import power_ok, power_sample, power_tolerable

HW_CLASS = "pi4"   # Every task record names its hardware class, as x86 records do.
ARCH = "aarch64"


def health(tolerate=False):
    mem = {line.split(":")[0]: int(line.split()[1])
           for line in Path("/proc/meminfo").read_text().splitlines() if line.endswith("kB")}
    temp = int(Path("/sys/class/thermal/thermal_zone0/temp").read_text())
    flags = subprocess.check_output(["vcgencmd", "get_throttled"], text=True, timeout=5).strip()
    point = dict(flags=flags, power=power_sample(flags))
    if not power_ok(point) and tolerate and power_tolerable(point):
        point["power_tolerated"] = True  # Recorded for the controller instead of stopping.
    if (not 0 < temp < 75000 or not (power_ok(point) or point.get("power_tolerated")) or mem["MemAvailable"] <= 131072
            or mem["SwapTotal"] != mem["SwapFree"]):
        raise ValueError("Worker outside operating limits")
    return dict(temp=temp, available=mem["MemAvailable"], utc=time.time(), **point)


def main():
    name, expected, rank, size = sys.argv[1:]
    selected = list(range(int(rank), 64, int(size)))
    if not selected or platform.node() != name or platform.machine() != ARCH:
        raise ValueError("Worker identity or assignment mismatch")
    root = Path.home() / "greybeard"
    payload = b"".join((root / p).read_bytes() for p in ("pilot.py", "audit.py"))
    if hashlib.sha256(payload).hexdigest() != expected:
        raise ValueError("Pilot checksum mismatch")
    resource.setrlimit(resource.RLIMIT_AS, (192 << 20, 192 << 20))
    resource.setrlimit(resource.RLIMIT_CPU, (120, 125))
    os.umask(0o077)
    sys.path.insert(0, str(root))
    import pilot
    samples = [health()]
    with tempfile.TemporaryDirectory(dir="/dev/shm") as temp:
        dest = Path(temp) / "batch"
        pilot.main(["init", dest])
        manifest = json.loads((dest / "manifest.json").read_bytes())
        rows = []
        for i in selected:
            pilot.main(["run", dest, str(i)])
            rows.append(dict(json.loads((dest / f"{i}.json").read_bytes()), hw_class=HW_CLASS, arch=ARCH))
            samples.append(health())
        print(json.dumps(dict(manifest=manifest, rows=rows, samples=samples)))


if __name__ == "__main__":
    main()

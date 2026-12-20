"""Ansible streams this worker with power_window.py. All attempt data lives in RAM."""
import hashlib
import json
import os
from pathlib import Path
import platform
import resource
import signal
import subprocess
import sys
import tempfile
import time
import zipfile

MIB = 1 << 20


def check(value, message):
    if not value:
        raise ValueError(message)


def reserve():
    for root in ("/dev/shm", f"/run/user/{os.getuid()}", "/tmp"):
        if not os.access(root, os.W_OK | os.X_OK):
            continue
        fs = os.statvfs(root)
        if fs.f_flag & os.ST_NOEXEC or fs.f_bavail * fs.f_frsize < 64 * MIB:
            continue
        kind = subprocess.check_output(["findmnt", "-no", "FSTYPE", "-T", root], text=True)
        if kind.strip() == "tmpfs":
            print(tempfile.mkdtemp(prefix="gb-replay-", dir=root))
            return
    raise RuntimeError("No writable executable tmpfs with 64 MiB free")


def health():
    mem = {line.split(":")[0]: int(line.split()[1])
           for line in Path("/proc/meminfo").read_text().splitlines() if line.endswith("kB")}
    flags = subprocess.check_output(["vcgencmd", "get_throttled"], text=True, timeout=5).strip()
    return dict(flags=flags, power=power_sample(flags), utc=time.time(),
                temp=int(Path("/sys/class/thermal/thermal_zone0/temp").read_text()),
                available=mem["MemAvailable"], swap=mem["SwapTotal"] - mem["SwapFree"])


def sample(row):
    point = health()
    row["samples"].append(point)
    check(power_ok(point) and 0 < point["temp"] < 75000 and point["swap"] == 0
          and point["available"] > 131072, "Operating limits")


def group_rss(pid):
    # packet.py is single-threaded, with at most one decoder child. Sum each
    # process once. Shared pages may be counted twice, a conservative estimate.
    root = Path("/proc") / str(pid)
    try:
        rss = int((root / "statm").read_text().split()[1]) * os.sysconf("SC_PAGE_SIZE") // 1024
        children = (root / "task" / str(pid) / "children").read_text().split()
    except (FileNotFoundError, ProcessLookupError):
        return 0
    return rss + sum(group_rss(int(child)) for child in children)


def size(folder):
    return sum(f.stat().st_size for f in Path(folder).rglob("*") if f.is_file())


def execute(row):
    for limit, value in ((resource.RLIMIT_AS, 512 * MIB), (resource.RLIMIT_CPU, 1200),
                         (resource.RLIMIT_FSIZE, 16 * MIB), (resource.RLIMIT_CORE, 0)):
        resource.setrlimit(limit, (value, value))
    core = min(os.sched_getaffinity(0))
    os.sched_setaffinity(0, {core})
    row["affinity"] = sorted(os.sched_getaffinity(0))
    sample(row)
    check(hashlib.sha256(Path("bundle.zip").read_bytes()).hexdigest() == row["sha"],
          "Unexpected bundle")
    with zipfile.ZipFile("bundle.zip") as z:
        # Only unpack the controller-built, SHA-256 checked bundle.
        check(sum(f.file_size for f in z.infolist()) < 32 * MIB, "Oversize bundle")
        z.extractall()
    for binary in ("m110_app_decode", "stream_vs_whole"):
        (Path("build/bin") / binary).chmod(0o700)
    row["staged_bytes"] = size(".")
    argv = ["/usr/bin/python3", "-I", "-B", "packet.py", "run", "inputs", "build",
            "out", "--case", row["case"]]
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    start = time.monotonic()
    peak, samples, probe_cpu = 0, 0, 0.0
    with open("runner.log", "xb") as log:
        proc = subprocess.Popen(argv, stdout=log, stderr=subprocess.STDOUT, start_new_session=True,
                                env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8",
                                     "HOME": os.getcwd(), "TMPDIR": os.getcwd()})
        try:
            while proc.poll() is None:
                peak = max(peak, group_rss(proc.pid))
                samples += 1
                check(peak < 512 * 1024, "Process group RAM")
                check(time.monotonic() - start < 1200, "Pair timeout")
                if samples % 100 == 0:
                    check(size("out") < 16 * MIB, "Output budget")
                    before = resource.getrusage(resource.RUSAGE_CHILDREN)
                    sample(row)
                    after = resource.getrusage(resource.RUSAGE_CHILDREN)
                    probe_cpu += (after.ru_utime + after.ru_stime) - (before.ru_utime + before.ru_stime)
                time.sleep(0.02)
        finally:
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()
    end = resource.getrusage(resource.RUSAGE_CHILDREN)
    row.update(exit=proc.returncode, seconds=time.monotonic() - start, rss_kib=peak,
               rss_samples=samples, child_hwm_kib=end.ru_maxrss,
               cpu_seconds=(end.ru_utime + end.ru_stime) - (usage.ru_utime + usage.ru_stime) - probe_cpu)
    sample(row)
    check(proc.returncode in (0, 1), "Invalid receiver evidence")
    check(size("out") < 16 * MIB, "Output budget")


def main():
    os.umask(0o077)
    check(os.getuid() != 0, "Unprivileged worker required")
    if sys.argv[1:] == ["reserve"]:
        reserve()
        return
    action, name, sha, boot, case = sys.argv[1:]
    row = dict(name=platform.node(), sha=sha, case=case, arch=platform.machine(), samples=[],
               boot=Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
               python=platform.python_version(), kernel=platform.release())
    try:
        check(action == "run" and row["name"] == name and row["boot"] == boot
              and row["arch"] == "aarch64", "Worker identity")
        execute(row)
    except Exception as error:
        row.update(error=type(error).__name__, reason=str(error)[:500])
    row["output_bytes"] = size("out")
    files = [f for f in Path("out").rglob("*") if f.is_file()]
    if Path("runner.log").is_file():
        files.append(Path("runner.log"))
    used = size(".")
    with zipfile.ZipFile("receipt.zip", "x", compression=zipfile.ZIP_STORED) as z:
        for f in files:
            if f.is_symlink() or z.fp.tell() + f.stat().st_size > 16 * MIB - 65536:
                row["error"] = "Oversize or unexpected evidence"
                break
            z.write(f)
        row["scratch_bytes"] = used + z.fp.tell()
        if row["scratch_bytes"] > 64 * MIB - 65536:
            row["error"] = "Scratch budget"
        z.writestr("metrics.json", json.dumps(row))
    if "error" in row:
        sys.exit(2)


if __name__ == "__main__":
    main()

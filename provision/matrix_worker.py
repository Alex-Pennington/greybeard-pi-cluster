"""Ansible transport for issue 6. The submitted matrix.py runs unmodified."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import resource
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import zipfile

if "power_sample" not in globals():
    from power_window import power_ok, power_sample

MIB = 1 << 20
COUNTERS = ("rx_errors", "tx_errors", "rx_dropped", "tx_dropped", "collisions")


def check(ok, why):
    if not ok:
        raise ValueError(why)


def health():
    mem = {line.split(":")[0]: int(line.split()[1])
           for line in Path("/proc/meminfo").read_text().splitlines() if line.endswith("kB")}
    flags = subprocess.check_output(["vcgencmd", "get_throttled"], text=True, timeout=5).strip()
    return dict(flags=flags, power=power_sample(flags), utc=time.time(),
                temp=int(Path("/sys/class/thermal/thermal_zone0/temp").read_text()),
                available=mem["MemAvailable"], swap=mem["SwapTotal"] - mem["SwapFree"],
                carrier=int(Path("/sys/class/net/eth0/carrier").read_text()))


def healthy(point):
    return (power_ok(point) and 0 < point["temp"] < 75000 and point["available"] > 131072
            and point["swap"] == 0 and point["carrier"] == 1)


def counters():
    root = Path("/sys/class/net/eth0/statistics")
    return {k: int((root / k).read_text()) for k in COUNTERS}


def slot(token, cleanup):
    check(re.fullmatch("[0-9a-f]{32}", token), "Invalid request")
    folders = [Path(p) / ("gb-matrix-" + token)
               for p in ("/dev/shm", "/tmp", f"/run/user/{os.getuid()}")]
    for path in folders:
        if not path.exists():
            continue
        info = path.lstat()
        check(stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid()
              and info.st_mode & 0o777 == 0o700, "Unexpected scratch")
        if cleanup:
            shutil.rmtree(path)
        return path
    if cleanup:
        return None
    for path in folders:
        home = path.parent
        if not os.access(home, os.W_OK | os.X_OK):
            continue
        fs = os.statvfs(home)
        if fs.f_flag & os.ST_NOEXEC or fs.f_bavail * fs.f_frsize < 240 * MIB:
            continue
        kind = subprocess.check_output(["findmnt", "-no", "FSTYPE", "-T", str(home)], text=True)
        if kind.strip() == "tmpfs":
            path.mkdir(mode=0o700)
            return path
    raise RuntimeError("No executable tmpfs with 240 MiB available")


def rss(pid):
    # Account for numpy's worker thread launching a receiver subprocess.
    root = Path("/proc") / str(pid)
    try:
        kb = int((root / "statm").read_text().split()[1]) * os.sysconf("SC_PAGE_SIZE") // 1024
        children = set()
        for task in (root / "task").iterdir():
            try:
                children.update((task / "children").read_text().split())
            except (FileNotFoundError, ProcessLookupError):
                pass
        return kb + sum(rss(int(child)) for child in children)
    except (FileNotFoundError, ProcessLookupError):
        return 0


def execute(work, info):
    def probe():
        point = health()
        info["samples"].append(point)
        check(healthy(point), "Health")
    probe()
    bundle = work.parent / "matrix.zip"
    check(hashlib.sha256(bundle.read_bytes()).hexdigest() == info["bundle"], "Transport digest")
    # Only the controller-created archive whose entire digest was checked above.
    with zipfile.ZipFile(bundle) as z:
        z.extractall(work)
    with zipfile.ZipFile(work / "numpy.whl") as z:
        z.extractall(work / "lib")
    (work / "numpy.whl").unlink()
    for binary in (work / "bin").iterdir():
        binary.chmod(0o700)
    env = dict(PATH="/usr/bin:/bin", LANG="C.UTF-8", HOME=str(work), TMPDIR=str(work),
               OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1", MKL_NUM_THREADS="1",
               MALLOC_ARENA_MAX="2")
    runner = ("import runpy,sys; sys.path.insert(0,'lib'); "
              "runpy.run_path('matrix.py',run_name='__main__')")
    argv = ["/usr/bin/python3", "-I", "-B", "-c", runner, "run", "--tools", "bin",
            "--out", "run", "--select", info["base"], "--jobs", "1"]
    os.sched_setaffinity(0, {min(os.sched_getaffinity(0))})
    info["affinity"] = sorted(os.sched_getaffinity(0))
    resource.setrlimit(resource.RLIMIT_AS, (640 * MIB, 640 * MIB))
    resource.setrlimit(resource.RLIMIT_CPU, (900, 920))
    resource.setrlimit(resource.RLIMIT_FSIZE, (96 * MIB, 96 * MIB))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    peak, polls, probe_cpu = 0, 0, 0.0
    before = os.times()
    start = time.monotonic()
    info["started"] = time.time()
    with (work / "runner.log").open("xb") as log:
        proc = subprocess.Popen(argv, cwd=work, env=env, stdout=log,
                                stderr=subprocess.STDOUT, start_new_session=True)
        try:
            while proc.poll() is None:
                peak = max(peak, rss(proc.pid))
                polls += 1
                check(peak < 512 * 1024, "Resident memory")
                check(time.monotonic() - start < 900, "Timeout")
                if polls % 30 == 0:
                    a = os.times()
                    probe()
                    b = os.times()
                    probe_cpu += b.children_user + b.children_system - a.children_user - a.children_system
                time.sleep(.15)
        finally:
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()
    after = os.times()
    info.update(wall=time.monotonic() - start, finished=time.time(), exit=proc.returncode,
                rss_kib=peak, polls=polls, cpu_seconds=after.children_user + after.children_system
                - before.children_user - before.children_system - probe_cpu)
    probe()
    check(proc.returncode == 0, "Matrix runner failed")


def pack(work, row):
    archive = work.parent / "receipt.zip"
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=1) as z:
        for item in [work / "runner.log", work / "run/records.jsonl",
                     *sorted((work / "run/cases").rglob("*")),
                     *sorted((work / "run/clean").rglob("*"))]:
            if item.is_file() and not item.is_symlink() and item.name not in ("clean.pcm", "clean24.wav"):
                z.write(item, str(item.relative_to(work)))
        row["output_bytes"] = sum(i.file_size for i in z.infolist())
        row["scratch_bytes"] = sum(f.stat().st_size for f in work.parent.rglob("*") if f.is_file())
        z.writestr("metrics.json", json.dumps(row, allow_nan=False))


def main():
    os.umask(0o077)
    action, token, name, boot, digest, base = sys.argv[1:]
    check(os.getuid() != 0 and platform.machine() == "aarch64" and platform.node() == name,
          "Worker identity")
    lock = Path("/run/user") / str(os.getuid()) / "greybeard-batch.lock"
    with lock.open("a") as guard:
        fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if action == "cleanup":
            slot(token, True)
            return
        check(Path("/proc/sys/kernel/random/boot_id").read_text().strip() == boot, "Boot changed")
        check(re.fullmatch("[A-Za-z0-9.+-]+", base) and re.fullmatch("[a-f0-9]{64}", digest),
              "Assignment")
        path = slot(token, False)
        if action == "reserve":
            check(healthy(health()), "Health before staging")
            print(path)
            return
        check(action == "run" and (path / "matrix.zip").is_file(), "Unstaged")
        row = dict(name=name, boot=boot, base=base, bundle=digest, arch=platform.machine(),
                   python=platform.python_version(), kernel=platform.release(), samples=[],
                   before=counters(), model=Path("/proc/device-tree/model").read_text().strip("\0\n"))
        with tempfile.TemporaryDirectory(dir=path) as tmp:
            work = Path(tmp)
            try:
                execute(work, row)
            except Exception as error:
                row.update(failure=type(error).__name__, reason=str(error)[:250])
            row["after"] = counters()
            pack(work, row)
        if "failure" in row:
            sys.exit(2)


if __name__ == "__main__":
    main()

"""Ansible transport for the general runner. The controller chose the argv; this checks and bounds it."""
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
    from power_window import power_ok, power_sample, power_tolerable

MIB = 1 << 20
RUN = Path("/run/user")
KEYS = ("peak_ram_mib", "scratch_mib", "timeout_seconds", "output_mib", "min_available_mib")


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


def healthy(point, tolerate=False):
    # Swap, temperature, memory and carrier always stop work. Tolerance covers power only.
    if not power_ok(point) and tolerate and power_tolerable(point):
        point["power_tolerated"] = True
    return (point["swap"] == 0 and 0 < point["temp"] < 75000 and point["available"] > 131072
            and point["carrier"] == 1 and (power_ok(point) or bool(point.get("power_tolerated"))))


def slot(token, cleanup):
    check(re.fullmatch("[0-9a-f]{32}", token), "Invalid request")
    folders = [Path(p) / ("gb-general-" + token) for p in ("/dev/shm", "/tmp", f"/run/user/{os.getuid()}")]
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
        if fs.f_flag & os.ST_NOEXEC or fs.f_bavail * fs.f_frsize < 256 * MIB:
            continue
        kind = subprocess.check_output(["findmnt", "-no", "FSTYPE", "-T", str(home)], text=True)
        if kind.strip() == "tmpfs":
            path.mkdir(mode=0o700)
            return path
    raise RuntimeError("No executable tmpfs with 256 MiB available")


def held(path):
    """Bytes of tmpfs this request's own slot holds, to credit back against MemAvailable.

    Counts only regular files owned by this user on the slot's own filesystem, once per inode,
    by allocated blocks. The slot passed the ownership and mode checks in slot(); anything else
    is not credited. A folder that is not on tmpfs holds no RAM.
    """
    top = path.lstat()
    kind = subprocess.check_output(["findmnt", "-no", "FSTYPE", "-T", str(path)], text=True)
    if kind.strip() != "tmpfs":
        return 0
    seen, total = set(), 0
    for root, dirs, files in os.walk(path):
        for name in files:
            info = os.lstat(os.path.join(root, name))
            if (stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and info.st_dev == top.st_dev
                    and (info.st_dev, info.st_ino) not in seen):
                seen.add((info.st_dev, info.st_ino))
                total += info.st_blocks * 512
    return total


def rss(pid):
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


def used(path):
    return sum(f.stat().st_size for f in path.rglob("*") if f.is_file() and not f.is_symlink())


def execute(work, spec, info):
    tolerate = bool(spec.get("tolerate_power"))
    limits = spec["limits"]

    def probe():
        point = health()
        info["samples"].append(point)
        check(healthy(point, tolerate), "Health")
    probe()
    bundle = work.parent / "bundle.zip"
    check(hashlib.sha256(bundle.read_bytes()).hexdigest() == info["bundle"], "Transport digest")
    code = work / "bundle"
    with zipfile.ZipFile(bundle) as z:
        z.extractall(code)
    argv = spec["argv"]
    check(type(argv) is list and argv and all(type(w) is str and "\x00" not in w for w in argv), "Command")
    if argv[0] == "/usr/bin/python3":
        check(argv[1] == "-I" and (code / argv[2]).resolve().is_relative_to(code.resolve()), "Script")
    else:
        exe = (code / argv[0]).resolve()
        check(exe.is_relative_to(code.resolve()) and exe.is_file(), "Binary")
        # Execute by absolute path inside the bundle. A bare name would be looked up on PATH.
        argv = [str(exe)] + argv[1:]
    for path in code.rglob("*"):
        if path.is_file():
            path.chmod(0o700)
    (work / "attempt").mkdir()
    (work / "scratch").mkdir()
    env = dict(PATH="/usr/bin:/bin", LANG="C.UTF-8", HOME=str(work / "scratch"), TMPDIR=str(work / "scratch"),
               OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1", MKL_NUM_THREADS="1", MALLOC_ARENA_MAX="2")
    os.sched_setaffinity(0, {min(os.sched_getaffinity(0))})
    info["affinity"] = sorted(os.sched_getaffinity(0))
    space = (limits["peak_ram_mib"] + 256) * MIB
    seconds = limits["timeout_seconds"]
    resource.setrlimit(resource.RLIMIT_AS, (space, space))
    resource.setrlimit(resource.RLIMIT_CPU, (seconds, seconds + 20))
    resource.setrlimit(resource.RLIMIT_FSIZE, (limits["scratch_mib"] * MIB, limits["scratch_mib"] * MIB))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    peak, polls, start, before = 0, 0, time.monotonic(), os.times()
    info["started"] = time.time()
    with (work / "runner.log").open("xb") as log:
        proc = subprocess.Popen(argv, cwd=code, env=env, stdout=log, stderr=subprocess.STDOUT,
                                start_new_session=True)
        try:
            while proc.poll() is None:
                peak = max(peak, rss(proc.pid))
                polls += 1
                check(peak <= limits["peak_ram_mib"] * 1024, "Resident memory")
                check(time.monotonic() - start < seconds, "Timeout")
                if polls % 30 == 0:
                    probe()
                    check(used(work / "scratch") + used(work / "attempt") <= limits["scratch_mib"] * MIB,
                          "Scratch")
                time.sleep(.15)
        finally:
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait()
    after = os.times()
    info.update(wall=time.monotonic() - start, finished=time.time(), exit=proc.returncode, rss_kib=peak,
                polls=polls, cpu_seconds=after.children_user + after.children_system
                - before.children_user - before.children_system)
    (work / "attempt" / "exit").write_text(str(proc.returncode) + "\n")
    probe()
    check(proc.returncode in spec["exit_codes"], "Exit status outside the declared codes")


def pack(work, row, limit):
    archive = work.parent / "receipt.zip"
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=1) as z:
        items = [work / "runner.log"] + sorted((work / "attempt").rglob("*"))
        for item in items:
            if item.is_file() and not item.is_symlink():
                name = "attempt/runner.log" if item.name == "runner.log" and item.parent == work \
                    else str(item.relative_to(work))
                if sum(i.file_size for i in z.infolist()) + item.stat().st_size > limit:
                    row.setdefault("failure", "Output limit")
                    break
                z.write(item, name)
        row["output_bytes"] = sum(i.file_size for i in z.infolist())
        z.writestr("metrics.json", json.dumps(row, allow_nan=False))


def main():
    os.umask(0o077)
    action, token, name, boot, digest, raw = sys.argv[1:]
    check(os.getuid() != 0 and platform.machine() == "aarch64" and platform.node() == name, "Worker identity")
    lock = RUN / str(os.getuid()) / "greybeard-batch.lock"
    with lock.open("a") as guard:
        fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if action == "cleanup":
            slot(token, True)
            return
        check(Path("/proc/sys/kernel/random/boot_id").read_text().strip() == boot, "Boot changed")
        check(re.fullmatch("[a-f0-9]{64}", digest), "Assignment")
        spec = json.loads(raw)
        check(spec["name"] == name and spec["boot"] == boot and set(KEYS) <= set(spec["limits"]), "Assignment")
        path = slot(token, False)
        if action == "reserve":
            point = health()
            # The request's own cache from earlier tasks is charged against MemAvailable. The floor
            # already budgets the bundle, so give back what this slot holds before comparing.
            credited = point["available"] + held(path) // 1024
            check(healthy(point, spec.get("tolerate_power")) and
                  credited >= spec["limits"]["min_available_mib"] * 1024, "Health before staging")
            print(path)
            return
        check(action == "run" and (path / "bundle.zip").is_file(), "Unstaged")
        row = dict(name=name, boot=boot, task=spec["task"], key=spec["key"], argv=spec["argv"], bundle=digest,
                   arch=platform.machine(), python=platform.python_version(), kernel=platform.release(),
                   samples=[], tolerate_power=bool(spec.get("tolerate_power")))
        with tempfile.TemporaryDirectory(dir=path) as tmp:
            work = Path(tmp)
            try:
                execute(work, spec, row)
            except Exception as error:
                row.update(failure=type(error).__name__, reason=str(error)[:250])
            pack(work, row, spec["limits"]["output_mib"] * MIB)
        if "failure" in row:
            sys.exit(2)


if __name__ == "__main__":
    main()

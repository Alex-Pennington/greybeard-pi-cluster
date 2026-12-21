"""One general-runner task in an x86 slot. Staged by the x86 role and verified with the runner.

The launcher (x86_slot.py, `bundle` mode) imports this module from the verified scratch copy only
after the child has applied Landlock, checked it, and closed every inherited descriptor beyond
stdin, stdout and stderr. run() executes the controller's assignment against the verified bundle
in scratch/SLOT/bundle and writes the receipt ZIP to stdout, the slot's only channel. The
controller's general_job.verify() then checks it exactly like a Pi receipt.

The task argv follows the general-runner rules: `/usr/bin/python3 -I SCRIPT ...` with a bundle
script, or a pinned bundle binary by relative path, never a shell. A Python task runs in a forked
child of this already isolated interpreter (`python3 -I -B`) through runpy, with fresh globals,
run name "__main__", sys.argv as the task argv and the bundle root as the working directory, so
the slot needs no EXECUTE right on /usr/bin/python3. A binary task is exec'd by its absolute path
inside the bundle. Landlock's EXECUTE right is held by the bundle and, unless the manifest sets
build.static_only, by the ELF interpreter file. EXECUTE on the interpreter means that any file the
slot can read can run, as `ld.so FILE`: Landlock checks execve, not mmap. That code still runs
inside the slot's Landlock domain, seccomp filter, NoNewPrivs and cgroup, and gains nothing that
ctypes does not already give a Python task.

Survivors. The runner is a child subreaper (PR_SET_CHILD_SUBREAPER) before it forks the task, so
every process the task leaves behind, even through fork and setsid, is reparented to the runner.
When the task's leader exits, or on a timeout, the runner kills every process in the unit's cgroup
but the launcher and itself, read through the cgroup.procs descriptor the launcher opened before
Landlock, loops (bounded) until only those two remain, and reaps them. A task that left survivors
fails its attempt, "Task left processes running"; it never holds the host. Nothing the task
started is alive when the receipt is packed or when the launcher removes the scratch directory.

Peak memory. After the sweep, the runner takes the larger of the leader's wait4 ru_maxrss and its
own RUSAGE_CHILDREN ru_maxrss, so a child that exited before the leader without being waited for
(reaped by the runner as subreaper) still counts toward the receipt's rss_kib and peak_ram_mib.

Signal scope. The task process calls landlock_restrict_self a second time, with a ruleset that
scopes signals (LANDLOCK_SCOPE_SIGNAL) and handles only REFER, granted on work/, before any bundle
code runs. Without that REFER rule a nested domain makes every rename or link between directories
fail with EXDEV (see scope_signals). The task and everything it starts
sit in a domain nested inside the runner's, so the task cannot signal (or stop) the runner, while
the runner can still kill the task. The outer domain already keeps the runner from signalling the
launcher. The receipt records the Landlock ABI and the scope.
"""
import ctypes
import errno
import io
import json
import os
from pathlib import Path
import platform
import resource
import runpy
import signal
import struct
import sys
import time
import traceback
import zipfile

MIB = 1 << 20
ARCH = "x86_64"
PYTHON = "/usr/bin/python3"
KEYS = ("peak_ram_mib", "scratch_mib", "timeout_seconds", "output_mib", "min_available_mib")
# The x86 class temperature limit, in millidegrees, for a package sensor (x86_pkg_temp). The one
# source: x86.TEMP_LIMIT (admission, probe, synthetic rows) imports it, and general_job, which may
# not import an x86 module, mirrors it as X86_TEMP_LIMIT for receipt samples under a test that
# keeps the two equal. Intel desktop parts throttle near 100 °C; the Pi class keeps 75 °C.
TEMP_LIMIT = 90000
HOST_RESERVE_KIB = 4 << 20   # x86.HOST_RESERVE_KIB: the host keeps 4 GiB for its own services.
POLL = .15
# Linux UAPI: prctl(2) and the Landlock calls (include/uapi/linux/landlock.h), x86_64 numbers.
SYS_PRCTL, PR_SET_CHILD_SUBREAPER = 157, 36
SYS_LANDLOCK_CREATE_RULESET, SYS_LANDLOCK_ADD_RULE, SYS_LANDLOCK_RESTRICT_SELF = 444, 445, 446
CREATE_RULESET_VERSION, SCOPE_SIGNAL = 1, 2
RULE_PATH_BENEATH, FS_REFER = 1, 1 << 13
SCOPE = "signal"             # Recorded in the receipt once the task's scope is in force.
SWEEP_ROUNDS, SWEEP_PAUSE = 200, .01   # At most about 2 s to empty the unit after the task.
LIBC = ctypes.CDLL(None, use_errno=True)
LIBC.syscall.restype = ctypes.c_long


def check(ok, why):
    if not ok:
        raise ValueError(why)


def syscall(number, *args):
    """(result, errno) of one raw syscall."""
    ctypes.set_errno(0)
    result = LIBC.syscall(ctypes.c_long(number), *args)
    return result, ctypes.get_errno()


def landlock_abi():
    """The kernel's Landlock ABI version, or 0 without Landlock."""
    result, _ = syscall(SYS_LANDLOCK_CREATE_RULESET, ctypes.c_void_p(None), ctypes.c_size_t(0),
                        ctypes.c_uint32(CREATE_RULESET_VERSION))
    return max(result, 0)


def subreaper():
    """Make this process the reaper of every orphan below it."""
    result, err = syscall(SYS_PRCTL, ctypes.c_int(PR_SET_CHILD_SUBREAPER), ctypes.c_ulong(1),
                          ctypes.c_ulong(0), ctypes.c_ulong(0), ctypes.c_ulong(0))
    check(result == 0, "Subreaper errno %d" % err)


def scope_signals(work):
    """In the task process, before any bundle code: a nested Landlock domain that scopes signals,
    so nothing in it can signal the runner, and that handles one filesystem right, REFER,
    granted beneath work and nowhere else.

    A domain that handles no filesystem rights is not neutral: the kernel counts a layer that
    does not handle REFER as one that forbids reparenting, so every rename or link between
    directories (work/scratch into work/attempt, a temporary directory into its parent) fails
    with EXDEV even though the launcher's own layer grants REFER on work. The rule here gives
    the second layer the same REFER the first layer gives. It adds no other right, and REFER
    cannot widen the first layer: a move still needs write rights at both ends, which only
    work has, so the bundle, the code and everything outside work stay unreachable."""
    version = landlock_abi()
    if version < 2:
        raise OSError(errno.ENOSYS, "landlock_create_ruleset (scope): ABI %d has no REFER" % version)
    attr = struct.pack("=QQQ", FS_REFER, 0, SCOPE_SIGNAL)
    buf = ctypes.create_string_buffer(attr, len(attr))
    ruleset, err = syscall(SYS_LANDLOCK_CREATE_RULESET, buf, ctypes.c_size_t(len(attr)), ctypes.c_uint32(0))
    if ruleset < 0:
        raise OSError(err, "landlock_create_ruleset (scope)")
    try:
        fd = os.open(work, os.O_PATH | os.O_CLOEXEC)
        try:
            rule = ctypes.create_string_buffer(struct.pack("=Qi", FS_REFER, fd), 12)
            result, err = syscall(SYS_LANDLOCK_ADD_RULE, ctypes.c_int(ruleset),
                                  ctypes.c_int(RULE_PATH_BENEATH), rule, ctypes.c_uint32(0))
            if result < 0:
                raise OSError(err, "landlock_add_rule (scope)")
        finally:
            os.close(fd)
        result, err = syscall(SYS_LANDLOCK_RESTRICT_SELF, ctypes.c_int(ruleset), ctypes.c_uint32(0))
        if result < 0:
            raise OSError(err, "landlock_restrict_self (scope)")
    finally:
        os.close(ruleset)


def members(procs):
    """The pids in the unit's cgroup, through the launcher's cgroup.procs descriptor."""
    return {int(pid) for pid in os.pread(procs, 65536, 0).split()}


def reap():
    """Collect every exited child without blocking."""
    while True:
        try:
            pid, _ = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            return
        if not pid:
            return


def sweep(procs, keep):
    """Kill and reap every process in the unit but keep (the launcher and this runner), until
    only those remain. Returns how many distinct processes were found. Raises when SWEEP_ROUNDS
    pass with processes still listed: the launcher then finds them and refuses."""
    found = set()
    for _ in range(SWEEP_ROUNDS):
        reap()
        left = members(procs) - keep
        if not left:
            return len(found)
        found |= left
        for pid in left:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        time.sleep(SWEEP_PAUSE)
    reap()
    if members(procs) - keep:
        raise RuntimeError("Task processes survived the sweep")
    return len(found)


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


def healthy(point):
    """The x86 operating limits: temperature below TEMP_LIMIT (90 °C) when a sensor exists, and the host's
    reserve left free. There is no swap, carrier or power policy for the x86 class."""
    return ((point["temp"] is None or 0 < point["temp"] < TEMP_LIMIT)
            and point["available"] > HOST_RESERVE_KIB)


def used(path):
    total = 0
    for root, dirs, files in os.walk(path):
        for name in files:
            info = os.lstat(os.path.join(root, name))
            if not os.path.islink(os.path.join(root, name)):
                total += info.st_size
    return total


def command(argv, bundle):
    """(kind, target): ("python", script) or ("binary", absolute path inside the bundle)."""
    check(type(argv) is list and argv and all(type(w) is str and "\x00" not in w for w in argv), "Command")
    root = os.path.realpath(bundle)
    if argv[0] == PYTHON:
        check(len(argv) >= 3 and argv[1] == "-I", "Script")
        script = os.path.realpath(os.path.join(root, argv[2]))
        check(script.startswith(root + os.sep) and os.path.isfile(script), "Script")
        return "python", argv[2]
    exe = os.path.realpath(os.path.join(root, argv[0]))
    check(not os.path.isabs(argv[0]) and exe.startswith(root + os.sep) and os.path.isfile(exe)
          and os.access(exe, os.X_OK), "Binary")
    return "binary", exe


def environment(work):
    scratch = os.path.join(work, "scratch")
    return dict(PATH="/usr/bin:/bin", LANG="C.UTF-8", HOME=scratch, TMPDIR=scratch,
                OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1", MKL_NUM_THREADS="1", MALLOC_ARENA_MAX="2")


def child(kind, target, argv, bundle, work, limits, log_fd, procs, ready):
    """In the task process. Never returns. Scopes its signals before any bundle code and tells
    the runner through ready; without the scope it exits before running anything."""
    code = 1
    try:
        os.setsid()
        os.close(procs)          # The task never reads the unit's process list.
        os.dup2(log_fd, 1)
        os.dup2(log_fd, 2)
        os.close(log_fd)
        scope_signals(work)
        os.write(ready, b"1")
        os.close(ready)
        space = (limits["peak_ram_mib"] + 256) * MIB
        seconds = limits["timeout_seconds"]
        resource.setrlimit(resource.RLIMIT_AS, (space, space))
        resource.setrlimit(resource.RLIMIT_CPU, (seconds, seconds + 20))
        resource.setrlimit(resource.RLIMIT_FSIZE, (limits["scratch_mib"] * MIB, limits["scratch_mib"] * MIB))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        null = os.open("/dev/null", os.O_RDONLY)
        os.dup2(null, 0)
        os.close(null)
        os.chdir(bundle)
        env = environment(work)
        if kind == "binary":
            os.execve(target, [target] + argv[1:], env)
        os.environ.clear()
        os.environ.update(env)
        sys.argv = [target] + argv[3:]
        sys.path[:] = [p for p in sys.path if p.startswith("/usr/")]
        sys.stdout = io.TextIOWrapper(io.FileIO(1, "w", closefd=False), line_buffering=True)
        sys.stderr = io.TextIOWrapper(io.FileIO(2, "w", closefd=False), line_buffering=True)
        try:
            runpy.run_path(target, run_name="__main__")
            code = 0
        except SystemExit as stop:
            code = stop.code if isinstance(stop.code, int) else (0 if stop.code is None else 1)
            if stop.code is not None and not isinstance(stop.code, int):
                print(stop.code, file=sys.stderr)
        except BaseException:
            traceback.print_exc()
            code = 1
    except BaseException:
        traceback.print_exc()
    finally:
        try:
            sys.stdout.flush()
            sys.stderr.flush()
        finally:
            os._exit(code & 0xFF)


def execute(work, bundle, spec, info, procs):
    limits = spec["limits"]

    def probe():
        point = health()
        info["samples"].append(point)
        check(healthy(point), "Health")
    probe()
    kind, target = command(spec["argv"], bundle)
    attempt, scratch = os.path.join(work, "attempt"), os.path.join(work, "scratch")
    os.mkdir(attempt)
    os.mkdir(scratch)
    info["affinity"] = sorted(os.sched_getaffinity(0))
    log_fd = os.open(os.path.join(work, "runner.log"), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    seconds = limits["timeout_seconds"]
    polls, start, before = 0, time.monotonic(), os.times()
    info["started"] = time.time()
    sys.stdout.flush()
    sys.stderr.flush()
    subreaper()
    keep = {os.getppid(), os.getpid()}
    wait_r, ready = os.pipe()
    pid = os.fork()
    if pid == 0:
        os.close(wait_r)
        child(kind, target, spec["argv"], bundle, work, limits, log_fd, procs, ready)
    os.close(log_fd)
    os.close(ready)
    status, usage, survivors, reaped = None, None, 0, False
    try:
        scoped = os.read(wait_r, 1) == b"1"
        os.close(wait_r)
        check(scoped, "Signal scope")
        info["scope"] = SCOPE
        while True:
            done, status, usage = os.wait4(pid, os.WNOHANG)
            polls += 1           # Every check counts, so a task faster than the first check has one.
            if done:
                reaped = True
                break
            check(time.monotonic() - start < seconds, "Timeout")
            if polls % 30 == 0:
                probe()
                check(used(scratch) + used(attempt) <= limits["scratch_mib"] * MIB, "Scratch")
            time.sleep(POLL)
    finally:
        if not reaped:           # wait4(WNOHANG) fills usage even while the leader runs.
            for kill in (os.killpg, os.kill):
                try:
                    kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            _, status, usage = os.wait4(pid, 0)
        survivors = sweep(procs, keep)   # On every path, before the receipt is packed.
    after = os.times()
    # After the sweep has reaped them: the leader's wait4 usage covers only the children it
    # waited for itself, so a child it left (reparented to this subreaper) counts only here.
    children = resource.getrusage(resource.RUSAGE_CHILDREN)
    exit_code = os.waitstatus_to_exitcode(status)
    info.update(wall=time.monotonic() - start, finished=time.time(), exit=exit_code,
                rss_kib=max(usage.ru_maxrss, children.ru_maxrss), polls=polls,
                cpu_seconds=after.children_user + after.children_system
                - before.children_user - before.children_system)
    with open(os.path.join(attempt, "exit"), "w") as fp:
        fp.write(str(exit_code) + "\n")
    probe()
    check(not survivors, "Task left processes running")
    check(info["rss_kib"] <= limits["peak_ram_mib"] * 1024, "Resident memory")
    check(exit_code in spec["exit_codes"], "Exit status outside the declared codes")


def pack(work, row, limit):
    """The receipt as ZIP bytes, in the Pi receipt's layout."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=1) as z:
        # The runner's capture of the task's output is work/runner.log. It is receipted as
        # attempt/runner.log unless the task wrote a file of that name itself: the task's file wins
        # that name and the runner's capture goes to the top-level runner-capture.log, which no
        # task file can take (every task file is under attempt/). A receipt never holds a name twice.
        taken = (Path(work) / "attempt" / "runner.log").exists()
        items = [Path(work) / "runner.log"] + sorted((Path(work) / "attempt").rglob("*"))
        for item in items:
            if item.is_file() and not item.is_symlink():
                if item.name == "runner.log" and item.parent == Path(work):
                    name = "runner-capture.log" if taken else "attempt/runner.log"
                else:
                    name = str(item.relative_to(work))
                if sum(i.file_size for i in z.infolist()) + item.stat().st_size > limit:
                    row.setdefault("failure", "Output limit")
                    break
                z.write(item, name)
        row["output_bytes"] = sum(i.file_size for i in z.infolist())
        z.writestr("metrics.json", json.dumps(row, allow_nan=False))
    return buffer.getvalue()


def emit(blob):
    view = memoryview(blob)
    while view:
        view = view[os.write(1, view):]


def run(spec, bundle, work, slot, procs):
    """Execute one assignment and write its receipt ZIP to stdout. Exit 2 on a failed attempt,
    as the Pi worker does; the receipt still records why. procs is a descriptor on the unit's
    cgroup.procs, opened by the launcher before Landlock."""
    check(platform.machine() == ARCH, "Worker architecture")
    check(isinstance(spec, dict) and set(KEYS) <= set(spec.get("limits", {})), "Assignment")
    boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    row = dict(name=spec["name"], boot=boot, task=spec["task"], key=spec["key"], argv=spec["argv"],
               bundle=spec["bundle"], arch=platform.machine(), python=platform.python_version(),
               kernel=platform.release(), samples=[], tolerate_power=False, slot=slot,
               landlock_abi=landlock_abi())
    if spec.get("network") == "loopback":
        # The launcher observed the namespace from inside this task's own domain (x86_slot.run_bundle).
        row.update(network="loopback", netns=spec.get("netns"))
    cores = sorted(os.sched_getaffinity(0))
    os.sched_setaffinity(0, {cores[slot % len(cores)]})
    try:
        check(boot == spec["boot"], "Boot changed")
        execute(work, bundle, spec, row, procs)
    except Exception as error:
        row.update(failure=type(error).__name__, reason=str(error)[:250])
    emit(pack(work, row, spec["limits"]["output_mib"] * MIB))
    if "failure" in row:
        raise SystemExit(2)

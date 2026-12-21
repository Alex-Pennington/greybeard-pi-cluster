"""The x86 slot launcher. Streamed from the controller inside every slot unit, never installed.

The controller passes this source as `python3 -I -B -c SOURCE MODE ...` inside a transient
user unit started under x86.CONFINEMENT, so a slot never runs a launcher the host could change.

slot UNIT GATE CODE MID START COUNT SLOTS
    First wait on the gate: read one line from stdin and refuse unless its SHA-256 is GATE. The
    controller's gate (x86_gate.py) sends that token only after the user manager has shown that
    UNIT is exactly the unit the controller asked for, so nothing below runs in a unit that a
    drop-in or a substituted ExecStart changed. Then verify, inside this process, that the
    unit's confinement is in force (selfcheck()), and refuse with exit status REFUSED on any
    mismatch: a tripwire for what the gate cannot see, such as a preloaded library or a filter
    stripped by a drop-in removed again before the gate looked. Then read the
    staged runner (written by the role into the slot account's staging directory) and refuse
    unless its SHA-256 equals CODE, the hash the controller computes from its own approved copies.
    Claim a slot lock and rebuild that slot's scratch directory from the verified bytes. A child
    process drops its copy of the lock, applies Landlock, verifies that Landlock is in force and
    runs x86_worker.run(); this process keeps the lock until the child exits, so the worker can
    neither release nor reach it. The staged files are never read again after the hash check.

bundle UNIT GATE CODE BUNDLE SLOTS ASSIGNMENT
    A general-runner task (x86_general.py). The gate, the self-check, the runner hash and the
    slot lock are as for `slot`. Then read the canonical bundle manifest staged by the role as
    STAGE/bundles/BUNDLE.json and refuse unless its SHA-256 is BUNDLE (the controller computes it
    from the registry-pinned ZIP), list STAGE/bundles/BUNDLE/ without following a link, and refuse
    on a symlink, a special file, an extra or a missing file, a traversal or an oversize file.
    Each file is read once, through descriptors opened component by component with O_NOFOLLOW,
    and refused unless it hashes to its manifest entry; the verified bytes go to
    scratch/SLOT/bundle with the manifest's mode (0500 or 0400) and the directories become 0500.
    A child drops the lock, applies Landlock with BUNDLE_ACCESS on scratch/SLOT/bundle and
    EXECUTE on the ELF interpreter file (left out when ASSIGNMENT sets static_only), verifies
    it, closes every inherited descriptor beyond stdin, stdout, stderr and its cgroup.procs
    descriptor, and only then imports x86_task from the verified code and runs ASSIGNMENT (JSON
    the controller wrote; the gate compared it as part of the argv). The task's receipt ZIP is
    the slot's stdout. The runner kills and reaps whatever the task left in the unit before it
    packs the receipt (x86_task.sweep).

    The parent stays outside the Landlock domain. It polls the child once a second and measures
    work/ (allocated blocks, plus deleted files still held open by the unit's processes); past
    scratch_mib + output_mib it first re-reads the unit's limits and cgroup.procs (anything there
    but itself and its descendants is a refusal), then kills every process in the unit and exits
    SCRATCH_EXCEEDED, an attempt failure. Every kill goes through a pidfd whose pid is re-checked
    against cgroup.procs after the open. On SIGTERM (RuntimeMaxSec, a stop) it kills the unit the same way. On every
    path it empties the unit before it removes the scratch directory, so nothing still running
    can write there during the removal.

check UNIT
    Apply the same self-check and Landlock ruleset to a probe scratch directory and print what the
    confined process observes. Each entry is an observed effect, never a requested setting.

tcp
    Apply the Landlock ruleset only and report whether a TCP connect to a local port is denied.
    The probe runs it in a unit whose seccomp filter allows socket(), so it measures Landlock's
    TCP rule on its own. In a slot, seccomp denies socket() before Landlock is reached.

Landlock (raw syscalls, no library): per slot, scratch/SLOT/code holds the verified runner and
is read-only, and scratch/SLOT/work is the only writable directory and the working directory.
Reads are allowed beneath /usr, the thermal zones and the three /proc files the runner reads;
/dev/null is readable and writable. No execve anywhere, every TCP bind and connect denied, and
abstract unix sockets and signals scoped to the slot's own domain. A kernel without Landlock or
below MIN_ABI refuses to run the slot. The handled filesystem rights follow the kernel's ABI.

What this does not stop: Landlock's EXECUTE right governs execve only. A slot can still map a
file it wrote in work/ with PROT_EXEC, or load it with ctypes or dlopen, so "no execve" does not
mean "no native code". MemoryDenyWriteExecute stops W+X anonymous memory, not file mappings.
In a bundle run, EXECUTE on the ELF interpreter lets the slot run any file it can read as
`ld.so FILE`, work/ included: Landlock checks the execve of ld.so, not ld.so's mmap of FILE.
That code still runs inside the slot's Landlock domain, seccomp filter, NoNewPrivs and cgroup,
and can do no more than ctypes already allows. A manifest with build.static_only drops the rule.
"""
import ctypes
import errno
import fcntl
import hashlib
import hmac
import json
import os
import pwd
import re
import shutil
import signal
import struct
import sys
import time
import traceback

MIN_ABI = 6
REFUSED = 71                 # The unit's confinement is not what the controller asked for.
SCRATCH_EXCEEDED = 73        # A bundle run's work/ outgrew scratch_mib + output_mib; it was killed.
POLL_SECONDS = 1             # The parent's poll of a bundle run.
KILL_ROUNDS, KILL_PAUSE = 200, .01   # At most about 2 s to empty the unit.
ANCESTRY_MAX = 64            # Parent links followed by descends() before it gives up.
SCRATCH_ENTRIES_MAX = 100000  # More entries in work/ than this counts as over the limit.
MIB = 1 << 20
CODE = ("x86_worker.py", "rehearse.py", "pilot.py", "audit.py", "x86_task.py")
HOME = pwd.getpwuid(os.getuid()).pw_dir
STAGE = os.path.join(HOME, ".local/lib/greybeard-x86")
SCRATCH = os.path.join(HOME, "scratch")
RUNTIME = "/run/user/%d" % os.getuid()
MAX_SLOTS = 16
CHECK = "check"              # The probe's scratch directory and lock name beneath SCRATCH.
# What a slot may read besides its code directory. Measured by tracing the runner: after the
# launcher's own imports it opens only these, the stdlib under /usr and its own code files.
# Missing ones are skipped. /proc/self is not listed: the runner reads none of it after
# Landlock, and the self-check reads what it needs before Landlock is applied.
READ_DIRS = ("/usr", "/sys/class/thermal", "/sys/devices/virtual/thermal")
READ_FILES = ("/proc/meminfo", "/proc/loadavg", "/proc/sys/kernel/random/boot_id")
DEVICES = ("/dev/null",)     # Read and write.
# Shared directories the account could write without Landlock. check() proves it cannot.
SHARED_TMP = ("/tmp", "/var/tmp", "/dev/shm")
# The unit's cgroup limits, as x86.expected_confinement() states them (a test keeps them equal).
LIMITS = {"cpu.max": "100000 100000", "memory.max": "536870912", "memory.swap.max": "0",
          "pids.max": "32"}
# A bundle task sizes its own unit: memory.max is its peak_ram_mib plus this margin, which holds the
# launcher and the runner that share the cgroup (x86.MARGIN_MIB, a test keeps them equal).
MARGIN_MIB = 64
UNIT_NAME = re.compile(r"greybeard-x86-slot-[a-z0-9-]+")   # As passed in argv, without .service.
DIGEST = re.compile(r"[0-9a-f]{64}")
# The only mappings a confined Python may hold: files beneath /usr and the kernel's own areas.
MAP_PREFIX = "/usr/"
MAP_SPECIAL = ("[heap]", "[stack]", "[vdso]", "[vvar]", "[vvar_vclock]", "[vsyscall]")
FORBIDDEN_ENV = re.compile(r"LD_.*|GLIBC_TUNABLES")

# The PR #19 bundle interface (`bundle` mode). A registered third-party bundle reaches a slot
# like the runner does: the role stages its files under BUNDLES/SHA/ and the canonical manifest
# as BUNDLES/SHA.json, both untrusted storage. The launcher verifies every byte against the
# manifest whose SHA-256 the argv carries and writes the verified copy to scratch/SLOT/bundle.
# Landlock grants BUNDLE_ACCESS on that directory only: read and EXECUTE, never a write right,
# so the task cannot change or add an executable. work/ keeps no EXECUTE. The one other EXECUTE
# rule is the ELF interpreter file (INTERPRETER, resolved), which the kernel opens as an exec
# for a dynamically linked bundle binary: it lets the slot run any readable file as `ld.so FILE`,
# still inside every layer of the slot. A manifest's build.static_only leaves it out. A bundle run
# may also read BUNDLE_READ_FILES.
BUNDLE = "bundle"
FS_EXECUTE, FS_WRITE_FILE, FS_READ_FILE, FS_READ_DIR = 1, 2, 4, 8
BUNDLE_ACCESS = FS_EXECUTE | FS_READ_FILE | FS_READ_DIR
INTERPRETER = "/lib64/ld-linux-x86-64.so.2"
BUNDLE_READ_FILES = ("/proc/cpuinfo",)
BUNDLES = os.path.join(STAGE, "bundles")
BUNDLE_MODES = (0o500, 0o400)   # Pinned binaries 0500, every other file 0400.
BUNDLE_FILE_MAX = 128 << 20     # Bytes per file; one file is held in memory at a time.
BUNDLE_TOTAL_MAX = 512 << 20    # Bytes per bundle, as general_job.stage() allows.
BUNDLE_FILES_MAX = 20000
MANIFEST_MAX = 4 << 20
PART = re.compile(r"[A-Za-z0-9_+-][A-Za-z0-9._+-]{0,159}")

# x86_64 syscall numbers and Landlock UAPI constants (include/uapi/linux/landlock.h).
SYS_LANDLOCK_CREATE_RULESET, SYS_LANDLOCK_ADD_RULE, SYS_LANDLOCK_RESTRICT_SELF = 444, 445, 446
CREATE_RULESET_VERSION = 1
RULE_PATH_BENEATH = 1
FS_REFER, FS_TRUNCATE, FS_IOCTL_DEV = 1 << 13, 1 << 14, 1 << 15
FS_FILE = FS_EXECUTE | FS_WRITE_FILE | FS_READ_FILE | FS_TRUNCATE | FS_IOCTL_DEV
NET_BIND_TCP, NET_CONNECT_TCP = 1, 2
SCOPE_ABSTRACT_UNIX_SOCKET, SCOPE_SIGNAL = 1, 2
SYS_PRCTL, PR_SET_NO_NEW_PRIVS, PR_SET_DUMPABLE = 157, 38, 4
SYS_SOCKET, SYS_SOCKETPAIR, SYS_KEYCTL, SYS_IO_URING_SETUP = 41, 53, 250, 425
SYS_SHMGET, SYS_SEMGET, SYS_MSGGET, SYS_MQ_OPEN, SYS_PERSONALITY = 29, 64, 68, 240, 135
SYS_UNSHARE, SYS_PTRACE, SYS_MOUNT, SYS_BPF, SYS_USERFAULTFD = 272, 101, 165, 321, 323
SYS_ADD_KEY, SYS_REQUEST_KEY, X32_GETPID = 248, 249, 0x40000000 | 39
SYS_PROCESS_VM_READV, SYS_PROCESS_VM_WRITEV = 310, 311
CLONE_NEWNS, CLONE_NEWUSER, CLONE_NEWNET, CLONE_PTRACE = 0x20000, 0x10000000, 0x40000000, 0x2000
PTRACE_ATTACH, NO_PID = 16, 0x3fffffff
UFFD_USER_MODE_ONLY, UFFD_INVALID = 1, 2
PROT_RW, PROT_RWX, MAP_PRIVATE_ANON = 3, 7, 0x22
AF_UNIX, AF_INET, AF_INET6, AF_NETLINK = 1, 2, 10, 16
SOCK_STREAM, SOCK_DGRAM, SOCK_RAW = 1, 2, 3
IPC_KEY = 0x67627836         # Looked up, never created: an allowed call returns ENOENT.
PER_LINUX32 = 0x0008

LIBC = ctypes.CDLL(None, use_errno=True)
LIBC.syscall.restype = ctypes.c_long
LIBC.mmap.restype = ctypes.c_void_p
LIBC.mmap.argtypes = (ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_long)
LIBC.mprotect.argtypes = (ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int)
LIBC.munmap.argtypes = (ctypes.c_void_p, ctypes.c_size_t)
MAP_FAILED = ctypes.c_void_p(-1).value


def syscall(number, *args):
    """(result, errno) of one raw syscall."""
    ctypes.set_errno(0)
    result = LIBC.syscall(ctypes.c_long(number), *args)
    return result, ctypes.get_errno()


def abi():
    """The kernel's Landlock ABI version, or 0 when Landlock is missing or disabled."""
    result, _ = syscall(SYS_LANDLOCK_CREATE_RULESET, ctypes.c_void_p(None), ctypes.c_size_t(0),
                        ctypes.c_uint32(CREATE_RULESET_VERSION))
    return max(result, 0)


def fs_rights(version):
    """Every filesystem right the kernel's Landlock ABI knows. ABI 1 has bits 0-12, ABI 2 adds
    REFER, ABI 3 TRUNCATE and ABI 5 IOCTL_DEV. ABI 4 and 6 add network and scope rights, and
    ABI 7 and 8 only landlock_restrict_self flags (measured on ABI 8: bits 16 and up EINVAL)."""
    rights = (1 << 13) - 1
    if version >= 2:
        rights |= FS_REFER
    if version >= 3:
        rights |= FS_TRUNCATE
    if version >= 5:
        rights |= FS_IOCTL_DEV
    return rights


def fail(why, code=70):
    print("x86 slot refused: " + why, file=sys.stderr)
    raise SystemExit(code)


def rules_for(work, code=None, bundle=None, interpreter=True):
    """The Landlock rules as (path, access) before masking by the kernel's handled rights.
    work: every right but EXECUTE. code: read. bundle (a bundle run only): BUNDLE_ACCESS, a read
    of BUNDLE_READ_FILES and, unless interpreter is False (static_only), EXECUTE on the ELF
    interpreter file. Nothing else is executable: no other rule carries FS_EXECUTE."""
    rules = [(work, ~FS_EXECUTE)]
    rules += [(code, FS_READ_FILE | FS_READ_DIR)] if code else []
    if bundle:
        rules += [(bundle, BUNDLE_ACCESS)] + ([(INTERPRETER, FS_EXECUTE)] if interpreter else [])
        rules += [(path, FS_READ_FILE) for path in BUNDLE_READ_FILES]
    rules += [(path, FS_READ_FILE | FS_READ_DIR) for path in READ_DIRS]
    rules += [(path, FS_READ_FILE) for path in READ_FILES]
    rules += [(path, FS_READ_FILE | FS_WRITE_FILE | FS_TRUNCATE) for path in DEVICES]
    return rules


def landlock(work, code=None, bundle=None, interpreter=True):
    """Restrict this process, irrevocably: write only beneath work, read code, and for a bundle
    run read and execute the verified bundle. Refuse rather than run unconfined. Returns the ABI
    version the ruleset was built for."""
    version = abi()
    if version < MIN_ABI:
        fail("Landlock ABI %d is below the required %d" % (version, MIN_ABI))
    handled = fs_rights(version)
    attr = struct.pack("=QQQ", handled, NET_BIND_TCP | NET_CONNECT_TCP,
                       SCOPE_ABSTRACT_UNIX_SOCKET | SCOPE_SIGNAL)
    buf = ctypes.create_string_buffer(attr, len(attr))
    ruleset, err = syscall(SYS_LANDLOCK_CREATE_RULESET, buf, ctypes.c_size_t(len(attr)), ctypes.c_uint32(0))
    if ruleset < 0:
        fail("landlock_create_ruleset errno %d" % err)
    required = [p for p in (work, code, bundle) if p]
    rules = rules_for(work, code, bundle, interpreter)
    try:
        for path, access in rules:
            try:
                fd = os.open(path, os.O_PATH | os.O_CLOEXEC)
            except FileNotFoundError:
                if path in required:
                    raise
                continue
            try:
                access &= handled
                if not os.path.isdir(path):
                    access &= FS_FILE
                rule = ctypes.create_string_buffer(struct.pack("=Qi", access, fd), 12)
                result, err = syscall(SYS_LANDLOCK_ADD_RULE, ctypes.c_int(ruleset),
                                      ctypes.c_int(RULE_PATH_BENEATH), rule, ctypes.c_uint32(0))
                if result < 0:
                    fail("landlock_add_rule errno %d" % err)
            finally:
                os.close(fd)
        result, err = syscall(SYS_PRCTL, ctypes.c_int(PR_SET_NO_NEW_PRIVS), ctypes.c_ulong(1),
                              ctypes.c_ulong(0), ctypes.c_ulong(0), ctypes.c_ulong(0))
        if result < 0:
            fail("prctl(PR_SET_NO_NEW_PRIVS) errno %d" % err)
        result, err = syscall(SYS_LANDLOCK_RESTRICT_SELF, ctypes.c_int(ruleset), ctypes.c_uint32(0))
        if result < 0:
            fail("landlock_restrict_self errno %d" % err)
    finally:
        os.close(ruleset)
    return version


def denied_errno(number, *args, close=False):
    """The errno of a call that must fail. 0 when it succeeded (any fd it made is closed)."""
    result, err = syscall(number, *args)
    if result >= 0:
        if close:
            os.close(result)
        return 0
    return err


def status():
    with open("/proc/self/status") as fp:
        return dict(line.split(":\t", 1) for line in fp.read().splitlines() if ":\t" in line)


def foreign_maps():
    """Mappings outside /usr and the kernel's own areas: a preloaded or injected library."""
    found = set()
    with open("/proc/self/maps") as fp:
        for line in fp:
            fields = line.split(None, 5)
            name = fields[5].strip() if len(fields) > 5 else ""
            if not name or name in MAP_SPECIAL:
                continue
            if name.startswith(MAP_PREFIX) and not name.endswith(" (deleted)"):
                continue
            found.add(name)
    return sorted(found)


def own_cgroup():
    with open("/proc/self/cgroup") as fp:
        return "/sys/fs/cgroup" + fp.read().strip().split(":", 2)[2]


def open_watch(cgroup):
    """Descriptors on the unit's limit files and cgroup.procs, opened before Landlock so they can
    be re-read after it (Landlock checks at open). Re-read with watch_faults()."""
    return {name: os.open(os.path.join(cgroup, name), os.O_RDONLY | os.O_CLOEXEC)
            for name in (*LIMITS, "cgroup.procs")}


def unit_limits(peak_ram_mib):
    """LIMITS for a bundle task's unit: memory.max is its peak_ram_mib plus MARGIN_MIB."""
    return dict(LIMITS, **{"memory.max": str((peak_ram_mib + MARGIN_MIB) * MIB)})


def watch_faults(fds, pids, limits=LIMITS):
    """Limits differing from limits (LIMITS, or unit_limits() for a bundle task; raised by
    `systemctl --user set-property` since the gate),
    or cgroup.procs listing anything but pids. With pids None, for a run still going, cgroup.procs
    may list this process and its descendants only: anything else was put in the unit from outside.
    One read of cgroup.procs, so a process forked during the check is never taken for an escape."""
    faults = [name for name, want in limits.items() if os.pread(fds[name], 64, 0).decode().strip() != want]
    listed = os.pread(fds["cgroup.procs"], 4096, 0).split()
    if pids is None:
        me = os.getpid()
        if not all(descends(int(pid), me) for pid in listed):
            faults.append("cgroup.procs")
    elif sorted(listed) != sorted(str(pid).encode() for pid in pids):
        faults.append("cgroup.procs")
    return faults


def descends(pid, ancestor):
    """True when pid is ancestor or below it, following the parent field of /proc/PID/stat (which
    this process, outside the Landlock domain, may read for any process of the account). A process
    that exits during the walk counts as a descendant: nothing is left of it to report. A parent
    chain that reaches pid 1, or that cannot be read for any other reason, does not."""
    for _ in range(ANCESTRY_MAX):
        if pid == ancestor:
            return True
        if pid <= 1:
            return False
        try:
            with open("/proc/%d/stat" % pid, "rb") as fp:
                pid = int(fp.read().rsplit(b")", 1)[1].split()[1])
        except (FileNotFoundError, ProcessLookupError):
            return True
        except (OSError, IndexError, ValueError):
            return False
    return False


def close_watch(fds):
    for fd in fds.values():
        os.close(fd)


def in_child(test):
    """Run test() in a forked child and return its exit status, or -signal when it was killed.
    For calls that would change this process if the filter let them through."""
    sys.stdout.flush()
    sys.stderr.flush()
    pid = os.fork()
    if pid == 0:
        try:
            os._exit(test())
        finally:
            os._exit(99)
    _, wait = os.waitpid(pid, 0)
    return os.waitstatus_to_exitcode(wait)


def wx_refused():
    """A W+X anonymous mapping and an RW-to-RWX mprotect both fail (MemoryDenyWriteExecute)."""
    ok = True
    ctypes.set_errno(0)
    address = LIBC.mmap(None, 4096, PROT_RWX, MAP_PRIVATE_ANON, -1, 0)
    if address not in (None, MAP_FAILED):
        LIBC.munmap(address, 4096)
        ok = False
    address = LIBC.mmap(None, 4096, PROT_RW, MAP_PRIVATE_ANON, -1, 0)
    if address in (None, MAP_FAILED):
        return False
    if LIBC.mprotect(address, 4096, PROT_RWX) == 0:
        ok = False
    LIBC.munmap(address, 4096)
    return ok


def suid_refused():
    """A setuid chmod of an unnamed scratch file in the runtime directory fails (RestrictSUIDSGID)."""
    try:
        fd = os.open(RUNTIME, os.O_TMPFILE | os.O_WRONLY | os.O_CLOEXEC, 0o600)
    except OSError:
        return False
    try:
        os.fchmod(fd, 0o4700)
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    finally:
        os.close(fd)


class IOVec(ctypes.Structure):
    _fields_ = (("base", ctypes.c_void_p), ("len", ctypes.c_size_t))


def vm_denied():
    """process_vm_readv and process_vm_writev that the filter did not deny with EPERM. Each call
    names NO_PID with one valid local and one remote byte, so an allowed call fails with ESRCH
    (no such process) and touches nothing; EPERM can only come from the filter. Yama, which
    would also answer EPERM, is never reached without a target process."""
    local = ctypes.create_string_buffer(1)
    iov = IOVec(ctypes.cast(local, ctypes.c_void_p), 1)
    remote = IOVec(ctypes.c_void_p(4096), 1)
    return [name for name, number in (("process_vm_readv", SYS_PROCESS_VM_READV),
                                      ("process_vm_writev", SYS_PROCESS_VM_WRITEV))
            if denied_errno(number, ctypes.c_long(NO_PID), ctypes.byref(iov), ctypes.c_ulong(1),
                            ctypes.byref(remote), ctypes.c_ulong(1), ctypes.c_ulong(0)) != errno.EPERM]


def x32_refused():
    """getpid through the x32 ABI, in a child: SystemCallArchitectures=native kills it (SIGSYS)
    or the filter returns EPERM. Anything else, and a getpid that works, is a fault. The child
    makes itself non-dumpable first, so the kill writes no core: on Ubuntu a SIGSYS core goes to
    apport, which took 1.1 s and left a crash report in /var/crash (measured on Munin)."""
    def call():
        syscall(SYS_PRCTL, ctypes.c_int(PR_SET_DUMPABLE), ctypes.c_ulong(0), ctypes.c_ulong(0),
                ctypes.c_ulong(0), ctypes.c_ulong(0))
        return 1 if denied_errno(X32_GETPID) == errno.EPERM else 0
    return in_child(call) in (1, -31)


def selfcheck(unit, limits=LIMITS):
    """Every way this unit's confinement can be seen to differ from x86.CONFINEMENT. Empty when
    all hold. Run before the launcher sets no_new_privs itself, and before Landlock, so each
    entry reflects the unit, not the launcher. A tripwire behind the controller's gate, never a
    boundary: it samples, and a filter changed to deny exactly these calls would pass it.

    Every denied call is shaped so the kernel itself would fail it differently (EINVAL, EFAULT,
    ESRCH or ENOENT) if the filter let it through, so EPERM can only come from the filter, and no
    call changes this process when it is allowed."""
    faults = []
    info = status()
    for key, want in (("Seccomp", "2"), ("NoNewPrivs", "1"), ("Threads", "1")):
        if info.get(key, "").strip() != want:
            faults.append(key)
    with open("/proc/self/environ", "rb") as fp:
        initial = [entry.split(b"=", 1)[0].decode(errors="replace") for entry in fp.read().split(b"\0") if entry]
    if any(FORBIDDEN_ENV.fullmatch(name) for name in list(os.environ) + initial):
        faults.append("environment")
    if foreign_maps():
        faults.append("maps")
    try:
        cgroup = own_cgroup()
        if not UNIT_NAME.fullmatch(unit) or os.path.basename(cgroup) != unit + ".service":
            faults.append("unit")
        fds = open_watch(cgroup)
        try:
            faults += watch_faults(fds, [os.getpid()], limits)
        finally:
            close_watch(fds)
    except (OSError, IndexError):
        faults.append("cgroup")
    for family, kind in ((AF_UNIX, SOCK_STREAM), (AF_INET, SOCK_STREAM), (AF_INET, SOCK_DGRAM),
                         (AF_INET6, SOCK_STREAM), (AF_NETLINK, SOCK_RAW)):
        if denied_errno(SYS_SOCKET, ctypes.c_int(family), ctypes.c_int(kind), ctypes.c_int(0),
                        close=True) != errno.EPERM:
            faults.append("socket:%d:%d" % (family, kind))
    pair = (ctypes.c_int * 2)()
    result, err = syscall(SYS_SOCKETPAIR, ctypes.c_int(AF_UNIX), ctypes.c_int(SOCK_STREAM), ctypes.c_int(0), pair)
    if result >= 0:
        os.close(pair[0])
        os.close(pair[1])
    if result >= 0 or err != errno.EPERM:
        faults.append("socketpair")
    bad = ctypes.c_void_p(1)          # An unmapped address: the kernel would answer EFAULT.
    for name, number, args in (
            ("io_uring", SYS_IO_URING_SETUP, (ctypes.c_uint32(0), ctypes.create_string_buffer(120))),
            ("keyctl", SYS_KEYCTL, (ctypes.c_int(0), ctypes.c_int(-3), ctypes.c_int(0))),
            ("shmget", SYS_SHMGET, (ctypes.c_int(IPC_KEY), ctypes.c_size_t(0), ctypes.c_int(0))),
            ("msgget", SYS_MSGGET, (ctypes.c_int(IPC_KEY), ctypes.c_int(0))),
            ("semget", SYS_SEMGET, (ctypes.c_int(IPC_KEY), ctypes.c_int(0), ctypes.c_int(0))),
            ("mq_open", SYS_MQ_OPEN, (ctypes.c_char_p(b"greybeard-x86-check"), ctypes.c_int(os.O_RDONLY),
                                      ctypes.c_int(0), ctypes.c_void_p(None))),
            # RestrictNamespaces: CLONE_PTRACE is not an unshare flag, so the kernel says EINVAL.
            ("unshare:user", SYS_UNSHARE, (ctypes.c_ulong(CLONE_NEWUSER | CLONE_PTRACE),)),
            ("unshare:mount", SYS_UNSHARE, (ctypes.c_ulong(CLONE_NEWNS | CLONE_PTRACE),)),
            ("unshare:net", SYS_UNSHARE, (ctypes.c_ulong(CLONE_NEWNET | CLONE_PTRACE),)),
            ("ptrace", SYS_PTRACE, (ctypes.c_long(PTRACE_ATTACH), ctypes.c_long(NO_PID),
                                    ctypes.c_long(0), ctypes.c_long(0))),
            ("mount", SYS_MOUNT, (ctypes.c_void_p(None), bad, ctypes.c_void_p(None), ctypes.c_ulong(0),
                                  ctypes.c_void_p(None))),
            ("bpf", SYS_BPF, (ctypes.c_int(0), bad, ctypes.c_uint(8))),
            ("userfaultfd", SYS_USERFAULTFD, (ctypes.c_int(UFFD_USER_MODE_ONLY | UFFD_INVALID),)),
            ("add_key", SYS_ADD_KEY, (bad, ctypes.c_void_p(None), ctypes.c_void_p(None), ctypes.c_size_t(0),
                                      ctypes.c_int(-2))),
            ("request_key", SYS_REQUEST_KEY, (bad, ctypes.c_void_p(None), ctypes.c_void_p(None), ctypes.c_int(0)))):
        if denied_errno(number, *args, close=name in ("io_uring", "mq_open", "userfaultfd")) != errno.EPERM:
            faults.append(name)
    for name in vm_denied():
        faults.append(name)
    current, _ = syscall(SYS_PERSONALITY, ctypes.c_ulong(0xFFFFFFFF))
    result, err = syscall(SYS_PERSONALITY, ctypes.c_ulong(PER_LINUX32))
    if result >= 0:
        syscall(SYS_PERSONALITY, ctypes.c_ulong(current))
    if current == PER_LINUX32 or result >= 0 or err != errno.EPERM:
        faults.append("personality")
    if not x32_refused():
        faults.append("x32")
    if not wx_refused():
        faults.append("wx")
    if not suid_refused():
        faults.append("suid")
    return faults


def landlocked(bundle=None):
    """Observed Landlock effects after restrict_self: a write to the staging directory and a
    read of /etc/passwd, both allowed to the account without Landlock, must fail with EACCES.
    In a bundle run a write into the verified bundle must fail with EACCES too."""
    faults = []
    probes = [("landlock-write", STAGE)] + ([("landlock-bundle", bundle)] if bundle else [])
    for name, directory in probes:
        probe = os.path.join(directory, ".greybeard-x86-landlock-%d" % os.getpid())
        try:
            os.close(os.open(probe, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
            os.unlink(probe)
            faults.append(name)
        except OSError as error:
            if error.errno != errno.EACCES:
                faults.append(name)
    try:
        os.close(os.open("/etc/passwd", os.O_RDONLY))
        faults.append("landlock-read")
    except OSError as error:
        if error.errno != errno.EACCES:
            faults.append("landlock-read")
    return faults


def fresh(name, lock):
    """An empty owner-only directory SCRATCH/name. Never follows a planted link, and only for a
    caller that holds the matching lock, so it never deletes a running slot's scratch."""
    if not (name == CHECK or name.isdigit()) or lock is None:
        fail("scratch %r without its lock" % name)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)  # Already ours: a no-op. Otherwise held.
    except BlockingIOError:
        fail("scratch %r is in use" % name)
    path = os.path.join(SCRATCH, name)
    if os.path.lexists(path):
        if os.path.islink(path) or not os.path.isdir(path):
            os.unlink(path)
        else:
            remove_scratch(path)   # A killed bundle slot leaves read-only directories behind.
    os.mkdir(path, 0o700)
    os.mkdir(os.path.join(path, "code"), 0o700)
    os.mkdir(os.path.join(path, "work"), 0o700)
    return path


def verified(expected):
    """The staged runner bytes, read once. Refuse unless they hash to the controller's CODE."""
    blobs = []
    for name in CODE:
        try:
            with open(os.path.join(STAGE, name), "rb") as fp:
                blobs.append(fp.read())
        except OSError:
            fail("staged runner incomplete")
    if hashlib.sha256(b"".join(blobs)).hexdigest() != expected:
        fail("staged runner differs from the approved code")
    return dict(zip(CODE, blobs))


def installed_cap():
    try:
        with open(os.path.join(STAGE, "slots")) as fp:
            cap = int(fp.read().strip())
    except (OSError, ValueError):
        fail("no installed slot cap; apply the x86 role")
    if not 1 <= cap <= MAX_SLOTS:
        fail("invalid installed slot cap")
    return cap


def lock(name):
    """An exclusive lock in the runtime directory, or None when another process holds it."""
    handle = open(os.path.join(RUNTIME, "greybeard-x86-%s.lock" % name), "a")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        return None
    return handle


def claim(slots):
    """Hold the first free slot lock below min(installed cap, slots). Released when we exit."""
    for index in range(min(installed_cap(), slots)):
        handle = lock("slot-%d" % index)
        if handle is not None:
            return index, handle
    fail("all x86 slots on this host are busy")


def refuse_unless_confined(unit, limits=LIMITS):
    faults = selfcheck(unit, limits)
    if faults:
        fail("confinement differs: " + ", ".join(faults), REFUSED)


def gate(digest):
    """Wait for the controller's gate token on stdin; refuse unless it hashes to digest. Then
    stdin becomes /dev/null, so nothing later reads the controller's pipe. A missing or wrong
    token is an ordinary refusal: the controller withheld it because the gate failed, and has
    already recorded the fault."""
    token = sys.stdin.buffer.readline(256).strip()
    null = os.open("/dev/null", os.O_RDONLY)
    os.dup2(null, 0)
    os.close(null)
    if not DIGEST.fullmatch(digest) or not token or not hmac.compare_digest(
            hashlib.sha256(token).hexdigest(), digest):
        fail("gate not released")


class OverLimit(Exception):
    """supervise()'s over() reported the run past its limit; the child is still running."""


def supervise(child, handle, over=None):
    """Run child() in a forked process that holds no descriptor of the slot lock, so nothing it
    runs can release the lock. This process keeps the lock until the child exits. With over, it
    polls the child every POLL_SECONDS instead of blocking and raises OverLimit, leaving the
    child to the caller, as soon as over() is true."""
    sys.stdout.flush()
    sys.stderr.flush()
    pid = os.fork()
    if pid == 0:
        code = 1
        try:
            signal.signal(signal.SIGTERM, signal.SIG_DFL)   # The launcher's cleanup handler is not the child's.
            handle.close()
            child()
            code = 0
        except SystemExit as stop:
            code = stop.code if isinstance(stop.code, int) else 1
            if not isinstance(stop.code, int) and stop.code is not None:
                print(stop.code, file=sys.stderr)
        except BaseException:
            traceback.print_exc()
        finally:
            sys.stdout.flush()
            sys.stderr.flush()
            os._exit(code)
    while over is not None:
        done, wait = os.waitpid(pid, os.WNOHANG)
        if done:
            return os.waitstatus_to_exitcode(wait)
        if over():
            raise OverLimit()
        time.sleep(POLL_SECONDS)
    _, wait = os.waitpid(pid, 0)
    return os.waitstatus_to_exitcode(wait)


def unit_pids(fds):
    """The pids in the unit's cgroup, through the cgroup.procs descriptor in fds."""
    return [int(pid) for pid in os.pread(fds["cgroup.procs"], 4096, 0).split()]


def kill_unit(fds):
    """From the launcher parent, outside the Landlock domain: SIGKILL every other process in the
    unit and reap this process's own children, until this process is the only one listed.
    Bounded; False when processes remain (the caller's watch_faults then refuses). Signals go
    through pidfds only (kill_members), so a reused pid outside the unit is never hit."""
    me = os.getpid()
    for _ in range(KILL_ROUNDS):
        reap_children()
        others = [pid for pid in unit_pids(fds) if pid != me]
        if not others:
            return True
        kill_members(fds, others)
        time.sleep(KILL_PAUSE)
    reap_children()
    return not [pid for pid in unit_pids(fds) if pid != me]


def kill_members(fds, pids):
    """SIGKILL each of pids through a pidfd, and only when cgroup.procs, re-read after every pidfd
    is open, still lists it. A pidfd names one process for that process's life. So if the pid is
    listed after the open, either the pidfd's process holds it and is in the unit, or that process
    has exited and pidfd_send_signal fails with ESRCH; a pid that exited and was reused by a
    process outside the unit is never signalled. A pid that cannot be opened or signalled is left
    listed, so kill_unit returns False and watch_faults reports it."""
    opened = {}
    try:
        for pid in pids:
            try:
                opened[pid] = os.pidfd_open(pid)
            except OSError:
                pass
        listed = set(unit_pids(fds))
        for pid, fd in opened.items():
            if pid in listed:
                try:
                    signal.pidfd_send_signal(fd, signal.SIGKILL)
                except OSError:
                    pass
    finally:
        for fd in opened.values():
            os.close(fd)


def reap_children():
    while True:
        try:
            pid, _ = os.waitpid(-1, os.WNOHANG)
        except ChildProcessError:
            return
        if not pid:
            return


def scratch_used(work, pids):
    """Disk a bundle run holds: allocated blocks of everything beneath work, plus regular files
    the unit's processes hold open after unlinking them (seen through /proc/PID/fd, which this
    process, outside the Landlock domain, may read). Each inode counts once. Unbounded (inf):
    more than SCRATCH_ENTRIES_MAX entries; a process whose /proc/PID/fd or maps this process may
    not read (made non-dumpable, which hides both); a mapping of a deleted file other than memfd
    or shared anonymous memory, whose blocks cannot be measured (map_files needs CAP_SYS_ADMIN)."""
    total, seen, entries = 0, set(), 0
    for root, dirs, files in os.walk(work):
        for name in dirs + files:
            entries += 1
            if entries > SCRATCH_ENTRIES_MAX:
                return float("inf")
            try:
                info = os.lstat(os.path.join(root, name))
            except OSError:
                continue
            if (info.st_dev, info.st_ino) not in seen:
                seen.add((info.st_dev, info.st_ino))
                total += info.st_blocks * 512
    for pid in pids:
        base = "/proc/%d/fd" % pid
        try:
            fds = os.listdir(base)
            with open("/proc/%d/maps" % pid) as fp:
                maps = fp.read()
        except PermissionError:
            return float("inf")
        except OSError:
            continue             # Exited since the listing.
        if any(hidden_mapping(line) for line in maps.splitlines()):
            return float("inf")
        for fd in fds:
            try:
                info = os.stat(os.path.join(base, fd))
            except OSError:
                continue
            if stat_isreg(info.st_mode) and info.st_nlink == 0 and (info.st_dev, info.st_ino) not in seen:
                seen.add((info.st_dev, info.st_ino))
                total += info.st_blocks * 512
    return total


def run_worker(scratch, mid, start, count, index):
    """In the child: Landlock, then the worker from the read-only verified copy. The unit's limits
    and cgroup.procs are re-read last, immediately before the import, through descriptors opened
    before Landlock: a limit raised since the gate, or a process joined to the slot's cgroup,
    refuses the slot."""
    code, work = os.path.join(scratch, "code"), os.path.join(scratch, "work")
    os.chdir(work)
    watch = open_watch(own_cgroup())
    landlock(work, code)
    faults = landlocked() + watch_faults(watch, [os.getppid(), os.getpid()])
    close_watch(watch)
    if faults:
        fail("confinement differs: " + ", ".join(faults), REFUSED)
    for name in CODE:    # Load each runner module from the verified copy, never a cached one.
        sys.modules.pop(name[:-3], None)
    sys.path.insert(0, code)  # Read-only to the slot; the writable work directory is not on the path.
    import x86_worker
    os.umask(0o077)
    x86_worker.run(mid, start, count, index)


def slot(argv):
    """argv is UNIT CODE MID START COUNT SLOTS; the gate has already been released."""
    if len(argv) != 6 or not UNIT_NAME.fullmatch(argv[0]) or not all(a.isdigit() for a in argv[3:]):
        fail("expected UNIT GATE CODE MID START COUNT SLOTS")
    unit, expected, mid, start, count, slots = argv[0], argv[1], argv[2], int(argv[3]), int(argv[4]), int(argv[5])
    if not 1 <= slots <= MAX_SLOTS:
        fail("invalid slot cap")
    version = abi()      # Before any work, so an unconfinable host never holds a slot lock.
    if version < MIN_ABI:
        fail("Landlock ABI %d is below the required %d" % (version, MIN_ABI))
    refuse_unless_confined(unit)
    code = verified(expected)
    index, handle = claim(slots)
    scratch = fresh(str(index), handle)
    for name, blob in code.items():
        path = os.path.join(scratch, "code", name)
        with open(path, "xb") as fp:
            fp.write(blob)
        os.chmod(path, 0o400)
    watch = open_watch(own_cgroup())
    status_code = supervise(lambda: run_worker(scratch, mid, start, count, index), handle)
    handle.close()
    faults = watch_faults(watch, [os.getpid()])   # After the run: a limit raised during it.
    close_watch(watch)
    if faults:
        fail("confinement differs after the run: " + ", ".join(faults), REFUSED)
    if status_code:
        raise SystemExit(status_code if status_code > 0 else 128 - status_code)


def canonical(data):
    """The one byte form of a bundle manifest. x86_general.canonical() writes the same."""
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()


def bundle_path_ok(path):
    """A relative path of plain components: no empty, ".", ".." or hidden part, no leading or
    trailing slash, nothing outside PART's characters."""
    return (type(path) is str and 0 < len(path) <= 160
            and all(PART.fullmatch(part) for part in path.split("/")))


def read_bounded(fd, limit, why):
    """Read fd to its end, refusing past limit bytes."""
    chunks, size = [], 0
    while True:
        chunk = os.read(fd, 1 << 20)
        if not chunk:
            return b"".join(chunks)
        size += len(chunk)
        if size > limit:
            fail(why)
        chunks.append(chunk)


def open_beneath(root_fd, path, directory=False):
    """A descriptor on root/path, opened one component at a time, never through a link."""
    parts = path.split("/")
    fd = os.dup(root_fd)
    try:
        for part in parts[:-1]:
            nxt = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fd)
            os.close(fd)
            fd = nxt
        # O_NONBLOCK: a FIFO swapped in after the listing must not hang the launcher; fstat refuses it.
        flags = (os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK
                 | (os.O_DIRECTORY if directory else 0))
        return os.open(parts[-1], flags, dir_fd=fd)
    finally:
        os.close(fd)


def bundle_manifest(digest):
    """The staged canonical manifest, refused unless it hashes to digest and is well formed:
    [{path, mode, sha256}] sorted by path, unique, no file inside another file's path."""
    if not DIGEST.fullmatch(digest):
        fail("invalid bundle digest")
    try:
        root = os.open(BUNDLES, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            fd = os.open(digest + ".json", os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=root)
        finally:
            os.close(root)
    except OSError:
        fail("bundle manifest not staged")
    try:
        raw = read_bounded(fd, MANIFEST_MAX, "bundle manifest oversize")
    finally:
        os.close(fd)
    if not hmac.compare_digest(hashlib.sha256(raw).hexdigest(), digest):
        fail("bundle manifest differs from the approved digest")
    try:
        data = json.loads(raw)
        files = data["files"]
        ok = (set(data) == {"files"} and type(files) is list and 0 < len(files) <= BUNDLE_FILES_MAX
              and canonical(data) == raw)
    except (ValueError, KeyError, TypeError):
        ok = False
    if not ok:
        fail("bundle manifest malformed")
    paths = []
    for entry in files:
        if not (isinstance(entry, dict) and set(entry) == {"path", "mode", "sha256"}
                and bundle_path_ok(entry["path"]) and type(entry["mode"]) is int
                and type(entry["sha256"]) is str and DIGEST.fullmatch(entry["sha256"])):
            fail("bundle manifest entry malformed")
        if entry["mode"] not in BUNDLE_MODES:
            fail("bundle mode not allowed: " + entry["path"])
        paths.append(entry["path"])
    if paths != sorted(set(paths)):
        fail("bundle manifest not sorted or not unique")
    names = set(paths)
    for path in paths:
        parts = path.split("/")
        if any("/".join(parts[:i]) in names for i in range(1, len(parts))):
            fail("bundle file inside another file: " + path)
    return files


def bundle_listing(digest):
    """{relative path: size} of every regular file under BUNDLES/digest, read without following
    a link. A symlink or a special file anywhere refuses the slot."""
    try:
        root = os.open(BUNDLES, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            top = os.open(digest, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=root)
        finally:
            os.close(root)
    except OSError:
        fail("bundle not staged")
    found = {}
    try:
        for where, dirs, names, dfd in os.fwalk(".", follow_symlinks=False, dir_fd=top):
            for name in dirs + names:
                info = os.stat(name, dir_fd=dfd, follow_symlinks=False)
                rel = os.path.normpath(os.path.join(where, name))
                if stat_islink(info.st_mode):
                    fail("bundle symlink: " + rel)
                if name in dirs:
                    continue
                if not stat_isreg(info.st_mode):
                    fail("bundle special file: " + rel)
                if len(found) >= BUNDLE_FILES_MAX:
                    fail("bundle has too many files")
                found[rel] = info.st_size
    finally:
        os.close(top)
    return found


def stat_islink(mode):
    return (mode & 0o170000) == 0o120000


def stat_isreg(mode):
    return (mode & 0o170000) == 0o100000


def staged_bundle(digest):
    """Check the staged bundle's shape before a slot is claimed: the manifest, then the listing
    against it. Returns the manifest's entries. Contents are checked by copy_bundle()."""
    files = bundle_manifest(digest)
    listing = bundle_listing(digest)
    wanted = {entry["path"] for entry in files}
    extra, missing = sorted(set(listing) - wanted), sorted(wanted - set(listing))
    if extra:
        fail("bundle has a file the manifest does not list: " + extra[0])
    if missing:
        fail("bundle file missing: " + missing[0])
    if any(size > BUNDLE_FILE_MAX for size in listing.values()):
        fail("bundle file oversize")
    if sum(listing.values()) > BUNDLE_TOTAL_MAX:
        fail("bundle oversize")
    return files


def copy_bundle(digest, files, dest):
    """Read each staged file once, refuse unless it hashes to its entry, and write the verified
    bytes beneath dest with the entry's mode. Directories end read-only (0500). A refusal leaves
    the partial copy in scratch, where nothing runs it and fresh() removes it."""
    root = os.open(os.path.join(BUNDLES, digest), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    total, made = 0, [dest]
    os.mkdir(dest, 0o700)
    try:
        for entry in files:
            try:
                fd = open_beneath(root, entry["path"])
            except OSError:
                fail("bundle file unreadable or linked: " + entry["path"])
            try:
                if not stat_isreg(os.fstat(fd).st_mode):
                    fail("bundle special file: " + entry["path"])
                blob = read_bounded(fd, BUNDLE_FILE_MAX, "bundle file oversize: " + entry["path"])
            finally:
                os.close(fd)
            total += len(blob)
            if total > BUNDLE_TOTAL_MAX:
                fail("bundle oversize")
            if not hmac.compare_digest(hashlib.sha256(blob).hexdigest(), entry["sha256"]):
                fail("bundle file differs from the manifest: " + entry["path"])
            parent = dest
            for part in entry["path"].split("/")[:-1]:
                parent = os.path.join(parent, part)
                if not os.path.isdir(parent):
                    os.mkdir(parent, 0o700)
                    made.append(parent)
            target = os.path.join(dest, entry["path"])
            out = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
            try:
                view = memoryview(blob)
                while view:
                    view = view[os.write(out, view):]
                os.fchmod(out, entry["mode"])
            finally:
                os.close(out)
    finally:
        os.close(root)
    for directory in reversed(made):
        os.chmod(directory, 0o500)


def remove_scratch(scratch):
    """Remove a finished bundle slot's scratch: make its read-only directories writable first.
    Called by the parent, which holds the slot lock, after the child has exited."""
    for where, dirs, names in os.walk(scratch):
        for name in dirs:
            path = os.path.join(where, name)
            if not os.path.islink(path):
                os.chmod(path, 0o700)
    shutil.rmtree(scratch, ignore_errors=True)


def hidden_mapping(line):
    """A /proc/PID/maps line mapping a deleted file whose blocks cannot be measured."""
    fields = line.split(None, 5)
    name = fields[5].strip() if len(fields) > 5 else ""
    return (name.endswith(" (deleted)") and not name.startswith(("/memfd:", "/dev/zero", "/SYSV"))
            and fields[4] != "0")


def close_inherited(keep):
    """Close every descriptor but stdin, stdout, stderr and keep (the unit's cgroup.procs, which
    the runner needs to empty the unit), before any bundle byte runs."""
    os.closerange(3, keep)
    os.closerange(keep + 1, os.sysconf("SC_OPEN_MAX"))


def run_bundle(scratch, assignment, index, task_module=None):
    """In the child: Landlock with the bundle rules, its observed effects and the unit's limits,
    then close every inherited descriptor but cgroup.procs, and only then load x86_task from the
    verified code and hand it the assignment and that descriptor. The bundle is not touched
    before this point. static_only (true only) leaves EXECUTE on the ELF interpreter out."""
    code, work, bundle = (os.path.join(scratch, name) for name in ("code", "work", BUNDLE))
    os.chdir(work)
    watch = open_watch(own_cgroup())
    landlock(work, code, bundle, interpreter=assignment.get("static_only") is not True)
    faults = landlocked(bundle) + watch_faults(watch, [os.getppid(), os.getpid()],
                                               unit_limits(int(assignment["limits"]["peak_ram_mib"])))
    procs = watch.pop("cgroup.procs")
    close_watch(watch)
    if faults:
        fail("confinement differs: " + ", ".join(faults), REFUSED)
    close_inherited(procs)
    if task_module is None:
        for name in CODE:
            sys.modules.pop(name[:-3], None)
        sys.path.insert(0, code)
        try:
            import x86_task as task_module
        finally:
            sys.path.remove(code)
            sys.modules.pop("x86_task", None)   # The bundle gets no handle on the runner module.
    os.umask(0o077)
    return task_module.run(assignment, bundle, work, index, procs)


def bundle_slot(argv):
    """argv is UNIT CODE BUNDLE SLOTS ASSIGNMENT; the gate has already been released."""
    if (len(argv) != 5 or not UNIT_NAME.fullmatch(argv[0]) or not DIGEST.fullmatch(argv[1])
            or not DIGEST.fullmatch(argv[2]) or not argv[3].isdigit()):
        fail("expected UNIT GATE CODE BUNDLE SLOTS ASSIGNMENT")
    unit, expected, digest, slots = argv[0], argv[1], argv[2], int(argv[3])
    try:
        assignment = json.loads(argv[4])
    except ValueError:
        assignment = None
    if not isinstance(assignment, dict):
        fail("invalid assignment")
    if not 1 <= slots <= MAX_SLOTS:
        fail("invalid slot cap")
    try:
        limits = assignment["limits"]
        limit = (int(limits["scratch_mib"]) + int(limits["output_mib"])) * MIB
        want = unit_limits(int(limits["peak_ram_mib"]))
    except (KeyError, TypeError, ValueError):
        fail("invalid assignment")
    version = abi()
    if version < MIN_ABI:
        fail("Landlock ABI %d is below the required %d" % (version, MIN_ABI))
    refuse_unless_confined(unit, want)
    code = verified(expected)
    files = staged_bundle(digest)
    index, handle = claim(slots)
    signal.signal(signal.SIGTERM, terminated)   # A stop still empties the unit and removes scratch.
    scratch, watch, over, faults = fresh(str(index), handle), None, False, []
    try:
        for name, blob in code.items():
            path = os.path.join(scratch, "code", name)
            with open(path, "xb") as fp:
                fp.write(blob)
            os.chmod(path, 0o400)
        copy_bundle(digest, files, os.path.join(scratch, BUNDLE))
        watch = open_watch(own_cgroup())
        work, me = os.path.join(scratch, "work"), os.getpid()
        try:
            status_code = supervise(
                lambda: run_bundle(scratch, assignment, index), handle,
                over=lambda: scratch_used(work, [p for p in unit_pids(watch) if p != me]) > limit)
        except OverLimit:
            # Before the kill, which would remove a process put in the unit from outside: the run's
            # own processes are this process's descendants and pass. Reads only, so the kill
            # follows within the same poll and the overshoot bound is unchanged.
            faults = watch_faults(watch, None, want)
            kill_unit(watch)
            over = True
        # Survivors here are not the runner's to reap.
        faults += [f for f in watch_faults(watch, [os.getpid()], want) if f not in faults]
    finally:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)   # Cleanup runs once; systemd's SIGKILL bounds it.
        if watch is not None:
            kill_unit(watch)       # Nothing still running writes while the scratch is removed.
            close_watch(watch)
        remove_scratch(scratch)
        handle.close()
    if faults:
        fail("confinement differs after the run: " + ", ".join(faults), REFUSED)
    if over:
        fail("work/ exceeded scratch_mib + output_mib; the run was killed", SCRATCH_EXCEEDED)
    if status_code:
        raise SystemExit(status_code if status_code > 0 else 128 - status_code)


def terminated(number, frame):
    """SIGTERM in the launcher parent: unwind through bundle_slot's cleanup."""
    raise SystemExit(128 + signal.SIGTERM)


CHECK_NAME = "greybeard-x86-landlock-check"


def tcp():
    """Landlock alone against a TCP connect. Run where seccomp allows socket() (the probe's tcp
    unit), so the denial measured is Landlock's. Connects to a local port and sends nothing."""
    import socket
    handle = lock(CHECK)
    if handle is None:
        fail("another check is running")
    scratch = fresh(CHECK, handle)
    os.chdir(os.path.join(scratch, "work"))
    landlock(os.path.join(scratch, "work"))
    try:
        with socket.create_connection(("127.0.0.1", 22), timeout=2):
            pass
        result = False
    except PermissionError:
        result = True
    except OSError:
        result = False
    print(json.dumps(dict(landlock_tcp=result)))


def check(unit):
    """Observed effects inside a confined unit. Never a requested setting."""
    import mmap
    import secrets
    import socket

    def denied(fn):
        try:
            fn()
        except OSError:
            return True
        return False

    def errno_of(number, *args):
        return denied_errno(number, *args, close=number in (SYS_IO_URING_SETUP, SYS_MQ_OPEN))

    def sock(family, kind):
        return lambda: socket.socket(family, kind).close()

    def suid():
        path = os.path.join(work, "suid")
        with open(path, "w"):
            pass
        os.chmod(path, 0o4700)

    def write(directory):
        path = os.path.join(directory, "%s-%s" % (CHECK_NAME, secrets.token_hex(6)))
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.close(fd)
        os.unlink(path)

    def devnull():
        with open("/dev/null", "r+b") as fp:
            fp.write(b"x")
            fp.read(1)

    def readable(path):
        return lambda: open(path, "rb").close()

    # The unit's own state, read before Landlock narrows what may be read.
    faults = selfcheck(unit)
    info = status()
    cgroup = own_cgroup()

    def limit(name):
        try:
            with open(cgroup + "/" + name) as fp:
                return fp.read().strip()
        except OSError:
            return ""
    uid = os.getuid()
    users = open("/proc/self/uid_map").read().split() == [str(uid), str(uid), "1"]
    limits = dict(cpu=limit("cpu.max"), memory=limit("memory.max"), swap=limit("memory.swap.max"),
                  tasks=limit("pids.max"))
    handle = lock(CHECK)
    if handle is None:
        fail("another check is running")
    scratch = fresh(CHECK, handle)
    code, work = os.path.join(scratch, "code"), os.path.join(scratch, "work")
    os.chdir(work)
    version = landlock(work, code)
    faults += landlocked()
    print(json.dumps(dict(
        landlock=version >= MIN_ABI,
        selfcheck=faults,
        scratch_write=not denied(lambda: write(work)),
        code_readonly=denied(lambda: write(code)),
        outside_write=all(denied(lambda d=d: write(d)) for d in (HOME, STAGE, RUNTIME, scratch, *SHARED_TMP)),
        devnull=not denied(devnull),
        proc_self=denied(readable("/proc/self/net/tcp")) and denied(readable("/proc/self/status")),
        signal=denied(lambda: os.kill(os.getppid(), 0)),
        socket=errno_of(SYS_SOCKET, ctypes.c_int(socket.AF_INET), ctypes.c_int(socket.SOCK_STREAM), ctypes.c_int(0)) == errno.EPERM,
        network=all(map(denied, (sock(socket.AF_INET, socket.SOCK_DGRAM), sock(socket.AF_INET6, socket.SOCK_STREAM),
                                 sock(socket.AF_NETLINK, socket.SOCK_RAW), sock(socket.AF_PACKET, socket.SOCK_DGRAM),
                                 sock(socket.AF_UNIX, socket.SOCK_STREAM), sock(socket.AF_UNIX, socket.SOCK_DGRAM),
                                 socket.socketpair))),
        io_uring=errno_of(SYS_IO_URING_SETUP, ctypes.c_uint32(1), ctypes.create_string_buffer(120)) == errno.EPERM,
        ipc=all(errno_of(number, *args) == errno.EPERM for number, args in (
            (SYS_SHMGET, (ctypes.c_int(IPC_KEY), ctypes.c_size_t(0), ctypes.c_int(0))),
            (SYS_MSGGET, (ctypes.c_int(IPC_KEY), ctypes.c_int(0))),
            (SYS_SEMGET, (ctypes.c_int(IPC_KEY), ctypes.c_int(0), ctypes.c_int(0))),
            (SYS_MQ_OPEN, (ctypes.c_char_p(b"greybeard-x86-check"), ctypes.c_int(os.O_RDONLY),
                           ctypes.c_int(0), ctypes.c_void_p(None))))),
        personality="personality" not in faults,
        x32=x32_refused(),
        keyring=errno_of(SYS_KEYCTL, ctypes.c_int(0), ctypes.c_int(-3), ctypes.c_int(0)) == errno.EPERM,
        process_vm=not vm_denied(),
        namespaces=denied(lambda: os.unshare(os.CLONE_NEWUSER)) and denied(lambda: os.unshare(os.CLONE_NEWNET)),
        no_new_privs=info.get("NoNewPrivs", "").strip() == "1",
        seccomp=info.get("Seccomp", "").strip() == "2",
        wx=denied(lambda: mmap.mmap(-1, 4096, prot=mmap.PROT_READ | mmap.PROT_WRITE | mmap.PROT_EXEC).close()),
        suid=denied(suid),
        users=users, **limits)))


if __name__ == "__main__":
    mode, args = (sys.argv[1], sys.argv[2:]) if len(sys.argv) > 1 else ("", [])
    if mode in ("slot", "bundle"):
        gate(args[1] if len(args) > 1 else "")   # Before anything else.
        args = args[:1] + args[2:]
    os.umask(0o077)
    if mode == "slot":
        slot(args)
    elif mode == "bundle":
        bundle_slot(args)
    elif mode == "check" and len(args) == 1 and UNIT_NAME.fullmatch(args[0]):
        check(args[0])
    elif mode == "tcp" and not args:
        tcp()
    else:
        fail("expected slot, check or tcp")

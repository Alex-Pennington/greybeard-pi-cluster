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
import struct
import sys
import traceback

MIN_ABI = 6
REFUSED = 71                 # The unit's confinement is not what the controller asked for.
CODE = ("x86_worker.py", "rehearse.py", "pilot.py", "audit.py")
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
UNIT_NAME = re.compile(r"greybeard-x86-slot-[a-z0-9-]+")   # As passed in argv, without .service.
DIGEST = re.compile(r"[0-9a-f]{64}")
# The only mappings a confined Python may hold: files beneath /usr and the kernel's own areas.
MAP_PREFIX = "/usr/"
MAP_SPECIAL = ("[heap]", "[stack]", "[vdso]", "[vvar]", "[vvar_vclock]", "[vsyscall]")
FORBIDDEN_ENV = re.compile(r"LD_.*|GLIBC_TUNABLES")

# PR #19 interface, NOT ENABLED. A third-party bundle will reach a slot like the runner does:
# the role stages its files under STAGE/bundles/, the slot argv carries the SHA-256 of a
# canonical manifest (relative path, mode, SHA-256 per file), and the launcher reads each file
# once, refuses on any mismatch and writes the verified bytes to scratch/SLOT/bundle, mode 0500.
# Landlock would then grant BUNDLE_ACCESS on that directory only: read and EXECUTE, never write,
# so the worker cannot change or add an executable. work/ stays without EXECUTE. Nothing below
# reads these two names until the cluster lead's change adds the rule and the argv field.
BUNDLE = "bundle"
BUNDLE_ACCESS = None         # Not enabled. Would be FS_EXECUTE | FS_READ_FILE | FS_READ_DIR.

# x86_64 syscall numbers and Landlock UAPI constants (include/uapi/linux/landlock.h).
SYS_LANDLOCK_CREATE_RULESET, SYS_LANDLOCK_ADD_RULE, SYS_LANDLOCK_RESTRICT_SELF = 444, 445, 446
CREATE_RULESET_VERSION = 1
RULE_PATH_BENEATH = 1
FS_EXECUTE, FS_WRITE_FILE, FS_READ_FILE, FS_READ_DIR = 1, 2, 4, 8
FS_REFER, FS_TRUNCATE, FS_IOCTL_DEV = 1 << 13, 1 << 14, 1 << 15
FS_FILE = FS_EXECUTE | FS_WRITE_FILE | FS_READ_FILE | FS_TRUNCATE | FS_IOCTL_DEV
NET_BIND_TCP, NET_CONNECT_TCP = 1, 2
SCOPE_ABSTRACT_UNIX_SOCKET, SCOPE_SIGNAL = 1, 2
SYS_PRCTL, PR_SET_NO_NEW_PRIVS, PR_SET_DUMPABLE = 157, 38, 4
SYS_SOCKET, SYS_SOCKETPAIR, SYS_KEYCTL, SYS_IO_URING_SETUP = 41, 53, 250, 425
SYS_SHMGET, SYS_SEMGET, SYS_MSGGET, SYS_MQ_OPEN, SYS_PERSONALITY = 29, 64, 68, 240, 135
SYS_UNSHARE, SYS_PTRACE, SYS_MOUNT, SYS_BPF, SYS_USERFAULTFD = 272, 101, 165, 321, 323
SYS_ADD_KEY, SYS_REQUEST_KEY, X32_GETPID = 248, 249, 0x40000000 | 39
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


def landlock(work, code=None):
    """Restrict this process, irrevocably: write only beneath work, read code. Refuse rather
    than run unconfined. Returns the ABI version the ruleset was built for."""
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
    required = [work] + ([code] if code else [])
    rules = [(work, handled & ~FS_EXECUTE)]
    rules += [(code, FS_READ_FILE | FS_READ_DIR)] if code else []
    rules += [(path, FS_READ_FILE | FS_READ_DIR) for path in READ_DIRS]
    rules += [(path, FS_READ_FILE) for path in READ_FILES]
    rules += [(path, FS_READ_FILE | FS_WRITE_FILE | FS_TRUNCATE) for path in DEVICES]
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


def watch_faults(fds, pids):
    """Limits differing from LIMITS (raised by `systemctl --user set-property` since the gate),
    or cgroup.procs listing anything but pids."""
    faults = [name for name, want in LIMITS.items() if os.pread(fds[name], 64, 0).decode().strip() != want]
    if sorted(os.pread(fds["cgroup.procs"], 4096, 0).split()) != sorted(str(pid).encode() for pid in pids):
        faults.append("cgroup.procs")
    return faults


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


def selfcheck(unit):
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
            faults += watch_faults(fds, [os.getpid()])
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


def landlocked():
    """Observed Landlock effects after restrict_self: a write to the staging directory and a
    read of /etc/passwd, both allowed to the account without Landlock, must fail with EACCES."""
    faults = []
    probe = os.path.join(STAGE, ".greybeard-x86-landlock-%d" % os.getpid())
    try:
        os.close(os.open(probe, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
        os.unlink(probe)
        faults.append("landlock-write")
    except OSError as error:
        if error.errno != errno.EACCES:
            faults.append("landlock-write")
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
            shutil.rmtree(path)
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


def refuse_unless_confined(unit):
    faults = selfcheck(unit)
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


def supervise(child, handle):
    """Run child() in a forked process that holds no descriptor of the slot lock, so nothing it
    runs can release the lock. This process keeps the lock until the child exits."""
    sys.stdout.flush()
    sys.stderr.flush()
    pid = os.fork()
    if pid == 0:
        code = 1
        try:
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
    _, wait = os.waitpid(pid, 0)
    return os.waitstatus_to_exitcode(wait)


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
        namespaces=denied(lambda: os.unshare(os.CLONE_NEWUSER)) and denied(lambda: os.unshare(os.CLONE_NEWNET)),
        no_new_privs=info.get("NoNewPrivs", "").strip() == "1",
        seccomp=info.get("Seccomp", "").strip() == "2",
        wx=denied(lambda: mmap.mmap(-1, 4096, prot=mmap.PROT_READ | mmap.PROT_WRITE | mmap.PROT_EXEC).close()),
        suid=denied(suid),
        users=users, **limits)))


if __name__ == "__main__":
    mode, args = (sys.argv[1], sys.argv[2:]) if len(sys.argv) > 1 else ("", [])
    if mode == "slot":
        gate(args[1] if len(args) > 1 else "")   # Before anything else.
        args = args[:1] + args[2:]
    os.umask(0o077)
    if mode == "slot":
        slot(args)
    elif mode == "check" and len(args) == 1 and UNIT_NAME.fullmatch(args[0]):
        check(args[0])
    elif mode == "tcp" and not args:
        tcp()
    else:
        fail("expected slot, check or tcp")

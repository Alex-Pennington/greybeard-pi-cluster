"""The x86 slot launcher. Streamed from the controller inside every slot unit, never installed.

The controller passes this source as `python3 -I -B -c SOURCE MODE ...` inside a transient
user unit started under x86.CONFINEMENT, so a slot never runs a launcher the host could change.

slot CODE MID START COUNT SLOTS
    Read the staged runner (written by the role into the slot account's staging directory),
    refuse unless its SHA-256 equals CODE, the hash the controller computes from its own approved
    copies. Claim a slot lock, rebuild that slot's scratch directory from the verified bytes,
    apply Landlock, then run x86_worker.run() in this process. The staged files are never read
    again after the hash check, so a change to them between the check and the run has no effect.

check
    Apply the same Landlock ruleset to a probe scratch directory and print what the confined
    process observes: specific syscall denials, Landlock write, network and signal denials, and
    the unit's own limits. Each entry is an observed effect, never a requested setting.

Landlock (raw syscalls, no library): writes only beneath the fresh scratch directory, reads only
beneath /usr, the scratch directory and the few /proc and /sys files the runner reads, no
execve anywhere, every TCP bind and connect denied, and abstract unix sockets and signals scoped
to the slot's own domain. A kernel without Landlock or below MIN_ABI refuses to run the slot.
"""
import ctypes
import fcntl
import hashlib
import json
import os
import pwd
import shutil
import struct
import sys

MIN_ABI = 6
CODE = ("x86_worker.py", "rehearse.py", "pilot.py", "audit.py")
HOME = pwd.getpwuid(os.getuid()).pw_dir
STAGE = os.path.join(HOME, ".local/lib/greybeard-x86")
SCRATCH = os.path.join(HOME, "scratch")
RUNTIME = "/run/user/%d" % os.getuid()
MAX_SLOTS = 16
# Files and directories a slot may read besides its scratch directory. Missing ones are skipped.
READ_DIRS = ("/usr", "/sys/class/thermal", "/sys/devices/virtual/thermal", "/proc/self")
READ_FILES = ("/proc/meminfo", "/proc/loadavg", "/proc/sys/kernel/random/boot_id")
# Shared directories the account could write without Landlock. check() proves it cannot.
SHARED_TMP = ("/tmp", "/var/tmp", "/dev/shm")

# x86_64 syscall numbers and Landlock UAPI constants (include/uapi/linux/landlock.h).
SYS_LANDLOCK_CREATE_RULESET, SYS_LANDLOCK_ADD_RULE, SYS_LANDLOCK_RESTRICT_SELF = 444, 445, 446
CREATE_RULESET_VERSION = 1
RULE_PATH_BENEATH = 1
FS_EXECUTE, FS_WRITE_FILE, FS_READ_FILE, FS_READ_DIR = 1, 2, 4, 8
FS_ALL = (1 << 16) - 1          # Every filesystem right up to ABI 5 (IOCTL_DEV); none since.
FS_FILE = FS_EXECUTE | FS_WRITE_FILE | FS_READ_FILE | (1 << 14) | (1 << 15)
NET_BIND_TCP, NET_CONNECT_TCP = 1, 2
SCOPE_ABSTRACT_UNIX_SOCKET, SCOPE_SIGNAL = 1, 2
SYS_PRCTL, PR_SET_NO_NEW_PRIVS = 157, 38

LIBC = ctypes.CDLL(None, use_errno=True)
LIBC.syscall.restype = ctypes.c_long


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


def fail(why):
    print("x86 slot refused: " + why, file=sys.stderr)
    raise SystemExit(70)


def landlock(scratch):
    """Restrict this process, irrevocably. Refuse rather than run unconfined."""
    version = abi()
    if version < MIN_ABI:
        fail("Landlock ABI %d is below the required %d" % (version, MIN_ABI))
    attr = struct.pack("=QQQ", FS_ALL, NET_BIND_TCP | NET_CONNECT_TCP,
                       SCOPE_ABSTRACT_UNIX_SOCKET | SCOPE_SIGNAL)
    buf = ctypes.create_string_buffer(attr, len(attr))
    ruleset, err = syscall(SYS_LANDLOCK_CREATE_RULESET, buf, ctypes.c_size_t(len(attr)), ctypes.c_uint32(0))
    if ruleset < 0:
        fail("landlock_create_ruleset errno %d" % err)
    rules = [(scratch, FS_ALL & ~FS_EXECUTE)]
    rules += [(path, FS_READ_FILE | FS_READ_DIR) for path in READ_DIRS]
    rules += [(path, FS_READ_FILE) for path in READ_FILES]
    try:
        for path, access in rules:
            try:
                fd = os.open(path, os.O_PATH | os.O_CLOEXEC)
            except FileNotFoundError:
                if path == scratch:
                    raise
                continue
            try:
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


def fresh(path):
    """An empty owner-only directory beneath SCRATCH. Never follows a planted link."""
    if os.path.lexists(path):
        if os.path.islink(path) or not os.path.isdir(path):
            os.unlink(path)
        else:
            shutil.rmtree(path)
    os.mkdir(path, 0o700)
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


def claim(slots):
    """Hold the first free slot lock below min(installed cap, slots). Released when we exit."""
    for index in range(min(installed_cap(), slots)):
        handle = open(os.path.join(RUNTIME, "greybeard-x86-slot-%d.lock" % index), "a")
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            handle.close()
            continue
        return index, handle
    fail("all x86 slots on this host are busy")


def slot(argv):
    if len(argv) != 5 or not all(a.isdigit() for a in argv[2:]):
        fail("expected CODE MID START COUNT SLOTS")
    expected, mid, start, count, slots = argv[0], argv[1], int(argv[2]), int(argv[3]), int(argv[4])
    if not 1 <= slots <= MAX_SLOTS:
        fail("invalid slot cap")
    if abi() < MIN_ABI:  # Before any work, so an unconfinable host never holds a slot lock.
        fail("Landlock ABI %d is below the required %d" % (abi(), MIN_ABI))
    code = verified(expected)
    index, handle = claim(slots)
    scratch = fresh(os.path.join(SCRATCH, str(index)))
    for name, blob in code.items():
        with open(os.path.join(scratch, name), "xb") as fp:
            fp.write(blob)
    # Everything below runs confined. The worker modules load from the verified copies.
    os.chdir(scratch)
    landlock(scratch)
    for name in CODE:    # Load each runner module from the verified copy, never a cached one.
        sys.modules.pop(name[:-3], None)
    sys.path.insert(0, scratch)
    import x86_worker
    os.umask(0o077)
    x86_worker.run(mid, start, count, index)
    handle.close()


CHECK_NAME = "greybeard-x86-landlock-check"


def check():
    """Observed effects inside a confined unit. Never a requested setting."""
    import errno
    import mmap
    import secrets
    import signal
    import socket

    def denied(fn):
        try:
            fn()
        except OSError:
            return True
        return False

    def errno_of(number, *args):
        result, err = syscall(number, *args)
        if result >= 0:
            if number == 425:     # A ring was created: close it.
                os.close(result)
            return 0
        return err

    def sock(family, kind):
        return lambda: socket.socket(family, kind).close()

    def suid():
        path = os.path.join(scratch, "suid")
        with open(path, "w"):
            pass
        os.chmod(path, 0o4700)

    def write(directory):
        path = os.path.join(directory, "%s-%s" % (CHECK_NAME, secrets.token_hex(6)))
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.close(fd)
        os.unlink(path)

    def connect():
        with socket.create_connection(("127.0.0.1", 22), timeout=2):
            pass

    # The unit's own state, read before Landlock narrows what may be read.
    status = dict(line.split(":\t", 1) for line in open("/proc/self/status").read().splitlines()
                  if ":\t" in line)
    cgroup = "/sys/fs/cgroup" + open("/proc/self/cgroup").read().strip().split(":", 2)[2]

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
    scratch = fresh(os.path.join(SCRATCH, "check"))
    os.chdir(scratch)
    version = landlock(scratch)
    def x32():
        """getpid through the x32 ABI, in a child: the filter kills a non-native call (SIGSYS)."""
        pid = os.fork()
        if pid == 0:
            os._exit(1 if errno_of(0x40000000 | 39) == errno.EPERM else 0)
        _, status = os.waitpid(pid, 0)
        return (os.WIFSIGNALED(status) and os.WTERMSIG(status) == signal.SIGSYS
                or os.WIFEXITED(status) and os.WEXITSTATUS(status) == 1)
    print(json.dumps(dict(
        landlock=version >= MIN_ABI,
        scratch_write=not denied(lambda: write(scratch)),
        outside_write=all(denied(lambda d=d: write(d)) for d in (HOME, STAGE, RUNTIME, *SHARED_TMP)),
        signal=denied(lambda: os.kill(os.getppid(), 0)),
        tcp=denied(connect),
        socket=errno_of(41, ctypes.c_int(socket.AF_INET), ctypes.c_int(socket.SOCK_STREAM), ctypes.c_int(0)) == errno.EPERM,
        network=all(map(denied, (sock(socket.AF_INET6, socket.SOCK_STREAM), sock(socket.AF_NETLINK, socket.SOCK_RAW),
                                 sock(socket.AF_PACKET, socket.SOCK_DGRAM), sock(socket.AF_UNIX, socket.SOCK_STREAM),
                                 socket.socketpair))),
        io_uring=errno_of(425, ctypes.c_uint32(1), ctypes.create_string_buffer(120)) == errno.EPERM,
        x32=x32(),
        keyring=errno_of(250, ctypes.c_int(0), ctypes.c_int(-3), ctypes.c_int(0)) == errno.EPERM,
        namespaces=denied(lambda: os.unshare(os.CLONE_NEWUSER)) and denied(lambda: os.unshare(os.CLONE_NEWNET)),
        no_new_privs=status.get("NoNewPrivs", "").strip() == "1",
        seccomp=status.get("Seccomp", "").strip() == "2",
        wx=denied(lambda: mmap.mmap(-1, 4096, prot=mmap.PROT_READ | mmap.PROT_WRITE | mmap.PROT_EXEC).close()),
        suid=denied(suid),
        users=users, **limits)))


if __name__ == "__main__":
    os.umask(0o077)
    mode, args = (sys.argv[1], sys.argv[2:]) if len(sys.argv) > 1 else ("", [])
    if mode == "slot":
        slot(args)
    elif mode == "check" and not args:
        check()
    else:
        fail("expected slot or check")

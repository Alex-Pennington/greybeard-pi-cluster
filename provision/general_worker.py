"""Ansible transport for the general runner. The controller chose the argv; this checks and bounds it.

A task whose assignment says network "loopback" runs in the Pi loopback class (enter_loopback): its
own process, between fork and exec, unshares a user and a network namespace, maps this uid and gid
onto themselves, raises lo, drops every capability, sets no_new_privs and installs socket_filter(),
then observes its network and exits REFUSED before exec unless the observation is exactly NETNS.
Unprivileged: no root, no helper and no image change. The "probe" action measures the class on a
board, in a child that enters it the same way. A task without network runs exactly as before.
"""
import errno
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
import struct
import subprocess
import sys
import tempfile
import threading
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


# The loopback class. NETNS is what a task's process must observe, as general_job.PI_NETNS (and the
# x86 class's x86.NETNS) states it; a test keeps them equal.
REFUSED = 71
NETNS = dict(interfaces=["lo"], lo_up=True, outbound_refused=True, loopback_tcp=True, loopback_udp=True,
             unix=dict(socket_refused=True, pair=True, pair_connect_refused=True))
OUTSIDE = ("192.0.2.1", 9)   # TEST-NET-1: never routed, and a loopback-only namespace has no route at all.
CLONE_NEWUSER, CLONE_NEWNET = 0x10000000, 0x40000000
# CLONE_NEWNS, _NEWCGROUP, _NEWUTS, _NEWIPC, _NEWUSER, _NEWPID and _NEWNET.
CLONE_NS_FLAGS = 0x00020000 | 0x02000000 | 0x04000000 | 0x08000000 | 0x10000000 | 0x20000000 | 0x40000000
AF_UNIX, AF_INET = 1, 2
SOCK_STREAM, SOCK_DGRAM = 1, 2
SOCK_FLAGS = 0x00080000 | 0x00000800     # SOCK_CLOEXEC | SOCK_NONBLOCK, masked off the type.
IPPROTO_TCP, IPPROTO_UDP = 6, 17
SIOCGIFNAME, SIOCGIFFLAGS, SIOCSIFFLAGS, IFF_UP = 0x8910, 0x8913, 0x8914, 1
INTERFACE_SCAN = 4096        # Interface indexes tried; a fresh namespace holds lo at index 1 and nothing else.
PR_SET_NO_NEW_PRIVS, PR_CAPBSET_DROP, PR_CAP_AMBIENT, PR_CAP_AMBIENT_CLEAR_ALL = 38, 24, 47, 4
PR_SET_SECCOMP, SECCOMP_MODE_FILTER = 22, 2
# Per machine: the seccomp audit value and the syscall numbers the filter names. aarch64 is the Pi
# (asm-generic numbers); AArch32 compat calls carry another audit value and are killed. x86_64 is
# here only so the same filter runs in a real process on the controller (test_pi_loopback); main()
# refuses any machine but aarch64.
ARCHES = {
    "aarch64": dict(audit=0xC00000B7, x32=False, unshare=97, setns=268, clone=220, clone3=435,
                    socket=198, socketpair=199, prctl=167, capset=91),
    "x86_64": dict(audit=0xC000003E, x32=True, unshare=272, setns=308, clone=56, clone3=435,
                   socket=41, socketpair=53, prctl=157, capset=126),
}
# Read for the probe's report only: what the board's kernel says about unprivileged namespaces.
SYSCTLS = ("user/max_user_namespaces", "user/max_net_namespaces", "kernel/unprivileged_userns_clone",
           "kernel/apparmor_restrict_unprivileged_userns")


def same(a, b):
    """Equality of two JSON values by exact type (general_job.same and x86_slot.same; a test keeps them equal)."""
    if type(a) is not type(b):
        return False
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(same(a[k], b[k]) for k in a)
    if isinstance(a, list):
        return len(a) == len(b) and all(same(x, y) for x, y in zip(a, b))
    return a == b


def syscall(number, *args):
    """(result, errno) of one raw syscall. ctypes is loaded only by the loopback class."""
    import ctypes
    libc = ctypes.CDLL(None, use_errno=True)
    libc.syscall.restype = ctypes.c_long
    ctypes.set_errno(0)
    result = libc.syscall(ctypes.c_long(number), *args)
    return result, ctypes.get_errno()


def socket_filter(machine):
    """The loopback class's seccomp filter, as (sock_filter bytes, instruction count):
      - any other architecture (AArch32 compat on a Pi), and on x86_64 any x32 number, is killed;
      - unshare and setns answer EPERM, clone with any namespace flag answers EPERM, and clone3 (whose
        flags sit behind a pointer) answers ENOSYS so the C library falls back to clone;
      - socket() is allowed only for AF_INET with SOCK_STREAM and protocol 0 or TCP, or SOCK_DGRAM and
        protocol 0 or UDP (SOCK_CLOEXEC and SOCK_NONBLOCK masked): no AF_UNIX (a pathname bind or
        connect needs socket()), no AF_INET6, netlink, packet, SCTP, MPTCP, UDPLite or raw socket, and
        anything else answers EPERM. socketpair() is a different call and stays allowed;
      - everything else is allowed. The same program as x86_slot.namespace_filter, per machine."""
    n = ARCHES[machine]
    eperm, enosys = 0x00050000 | errno.EPERM, 0x00050000 | errno.ENOSYS
    ld, alu_and, jeq, jge, jset, ret = 0x20, 0x54, 0x15, 0x35, 0x45, 0x06
    prog = [(ld, None, None, 4), (jeq, "nr", "kill", n["audit"]), ("nr", ), (ld, None, None, 0)]
    if n["x32"]:
        prog.append((jge, "kill", None, 0x40000000))
    prog += [
        (jeq, "E", None, n["unshare"]),
        (jeq, "E", None, n["setns"]),
        (jeq, "N", None, n["clone3"]),
        (jeq, "S", None, n["socket"]),
        (jeq, "clone", "A", n["clone"]),
        ("clone", ),
        (ld, None, None, 16),
        (jset, "E", "A", CLONE_NS_FLAGS),
        ("S", ),
        (ld, None, None, 16),
        (jeq, "S2", "E", AF_INET),
        ("S2", ),
        (ld, None, None, 24),
        (alu_and, None, None, ~SOCK_FLAGS & 0xFFFFFFFF),
        (jeq, "T", "S3", SOCK_STREAM),
        ("S3", ),
        (jeq, "U", "E", SOCK_DGRAM),
        ("T", ),
        (ld, None, None, 32),
        (jeq, "A", "T2", 0),
        ("T2", ),
        (jeq, "A", "E", IPPROTO_TCP),
        ("U", ),
        (ld, None, None, 32),
        (jeq, "A", "U2", 0),
        ("U2", ),
        (jeq, "A", "E", IPPROTO_UDP),
        ("A", ),
        (ret, None, None, 0x7FFF0000),
        ("E", ),
        (ret, None, None, eperm),
        ("N", ),
        (ret, None, None, enosys),
        ("kill", ),
        (ret, None, None, 0x80000000),
    ]
    labels, insns = {}, []
    for item in prog:
        if len(item) == 1:
            labels[item[0]] = len(insns)
        else:
            insns.append(item)
    out = b""
    for at, (code, jt, jf, k) in enumerate(insns):
        jump = lambda label: 0 if label is None else labels[label] - at - 1
        out += struct.pack("=HBBI", code, jump(jt), jump(jf), k)
    return out, len(insns)


def install_filter(machine):
    """no_new_privs, then socket_filter(machine) in force for this process and everything it execs."""
    import ctypes
    n = ARCHES[machine]
    blob, count = socket_filter(machine)
    insns = ctypes.create_string_buffer(blob, len(blob))
    prog = ctypes.create_string_buffer(struct.pack("=HxxxxxxQ", count, ctypes.addressof(insns)), 16)
    result, err = syscall(n["prctl"], ctypes.c_int(PR_SET_NO_NEW_PRIVS), ctypes.c_ulong(1),
                          ctypes.c_ulong(0), ctypes.c_ulong(0), ctypes.c_ulong(0))
    check(result == 0, "prctl(PR_SET_NO_NEW_PRIVS) errno %d" % err)
    result, err = syscall(n["prctl"], ctypes.c_int(PR_SET_SECCOMP), ctypes.c_ulong(SECCOMP_MODE_FILTER),
                          prog, ctypes.c_ulong(0), ctypes.c_ulong(0))
    check(result == 0, "seccomp filter errno %d" % err)


def status():
    return dict(line.split(":", 1) for line in Path("/proc/self/status").read_text().splitlines() if ":" in line)


def drop_capabilities(machine):
    """The bounding set, then the effective, permitted, inheritable and ambient sets. The capabilities
    the new user namespace granted are needed only to raise lo."""
    import ctypes
    n = ARCHES[machine]
    last = int(Path("/proc/sys/kernel/cap_last_cap").read_text())
    for cap in range(last + 1):
        result, err = syscall(n["prctl"], ctypes.c_int(PR_CAPBSET_DROP), ctypes.c_ulong(cap),
                              ctypes.c_ulong(0), ctypes.c_ulong(0), ctypes.c_ulong(0))
        check(result == 0, "prctl(PR_CAPBSET_DROP) errno %d" % err)
    syscall(n["prctl"], ctypes.c_int(PR_CAP_AMBIENT), ctypes.c_ulong(PR_CAP_AMBIENT_CLEAR_ALL),
            ctypes.c_ulong(0), ctypes.c_ulong(0), ctypes.c_ulong(0))
    header = ctypes.create_string_buffer(struct.pack("=Ii", 0x20080522, 0), 8)
    result, err = syscall(n["capset"], header, ctypes.create_string_buffer(24))
    check(result == 0, "capset errno %d" % err)


def confined():
    """Every capability set empty, no_new_privs on and a seccomp filter in force, read from inside."""
    info = status()
    return (all(int(info.get(k, "1").strip() or "1", 16) == 0 for k in ("CapInh", "CapPrm", "CapEff", "CapBnd", "CapAmb"))
            and info.get("NoNewPrivs", "").strip() == "1" and info.get("Seccomp", "").strip() == "2")


def interface_names():
    """This namespace's interface names, sorted, asked by index over an AF_INET socket (SIOCGIFNAME):
    socket.if_nameindex() would open a netlink socket the filter refuses."""
    import socket
    names = []
    with socket.socket(AF_INET, SOCK_DGRAM) as probe:
        for index in range(1, INTERFACE_SCAN + 1):
            try:
                reply = fcntl.ioctl(probe.fileno(), SIOCGIFNAME, struct.pack("16si16x", b"", index))
            except OSError:
                continue
            names.append(reply[:16].split(b"\0")[0].decode("ascii", "replace"))
    return sorted(names)


def unix_state():
    """socket(AF_UNIX) refused (EPERM, the filter), socketpair() working for SOCK_DGRAM and SOCK_STREAM
    with CLOEXEC or NONBLOCK, and connect() on a connected stream pair refused."""
    import socket
    state = dict(socket_refused=False, pair=False, pair_connect_refused=False)
    try:
        socket.socket(socket.AF_UNIX, socket.SOCK_STREAM).close()
    except PermissionError:
        state["socket_refused"] = True
    except OSError:
        pass
    try:
        for kind in (socket.SOCK_DGRAM, socket.SOCK_STREAM):
            for flag in (socket.SOCK_CLOEXEC, socket.SOCK_NONBLOCK):
                a, b = socket.socketpair(socket.AF_UNIX, kind | flag)
                a.close()
                b.close()
        state["pair"] = True
        a, b = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        with a, b:
            try:
                a.connect("/dev/null")        # Connected already: a stream pair connects nowhere.
            except OSError:
                state["pair_connect_refused"] = True
    except OSError:
        pass
    return state


def observe_network():
    """The network this process sees, in NETNS's shape: interface names, lo up, a connect off the
    host refused, a byte over TCP and over UDP on 127.0.0.1, and the AF_UNIX state."""
    import socket
    result = dict(interfaces=interface_names(), lo_up=False, outbound_refused=False,
                  loopback_tcp=False, loopback_udp=False)
    try:
        with socket.socket(AF_INET, SOCK_DGRAM) as probe:
            flags = struct.unpack("16sH", fcntl.ioctl(probe.fileno(), SIOCGIFFLAGS, struct.pack("16sH", b"lo", 0)))[1]
        result["lo_up"] = bool(flags & IFF_UP)
    except OSError:
        pass
    try:
        with socket.socket(AF_INET, SOCK_STREAM) as out:
            out.settimeout(2)
            out.connect(OUTSIDE)
    except OSError:
        result["outbound_refused"] = True
    try:
        with socket.socket(AF_INET, SOCK_STREAM) as server, socket.socket(AF_INET, SOCK_STREAM) as client:
            server.bind(("127.0.0.1", 0))
            server.listen(1)
            server.settimeout(2)
            client.settimeout(2)
            client.connect(server.getsockname())
            peer, _ = server.accept()
            with peer:
                peer.settimeout(2)
                client.sendall(b"x")
                result["loopback_tcp"] = peer.recv(1) == b"x"
    except OSError:
        pass
    try:
        with socket.socket(AF_INET, SOCK_DGRAM) as one, socket.socket(AF_INET, SOCK_DGRAM) as two:
            one.bind(("127.0.0.1", 0))
            one.settimeout(2)
            two.sendto(b"y", one.getsockname())
            result["loopback_udp"] = one.recv(1) == b"y"
    except OSError:
        pass
    result["unix"] = unix_state()
    return result


def enter_loopback(machine=None):
    """Put this process in the loopback class and return what it then observes. Raises on any step
    that fails; the caller never runs a task after a raise. Read the uid and gid before unshare:
    inside a namespace with no map yet they read as the overflow id."""
    import ctypes
    import socket
    machine = machine or platform.machine()
    uid, gid = os.getuid(), os.getgid()
    result, err = syscall(ARCHES[machine]["unshare"], ctypes.c_ulong(CLONE_NEWUSER | CLONE_NEWNET))
    check(result == 0, "unshare errno %d" % err)
    for name, text in (("setgroups", "deny"), ("gid_map", "%d %d 1" % (gid, gid)), ("uid_map", "%d %d 1" % (uid, uid))):
        with open("/proc/self/" + name, "w") as fp:
            fp.write(text)
    with socket.socket(AF_INET, SOCK_DGRAM) as probe:
        flags = struct.unpack("16sH", fcntl.ioctl(probe.fileno(), SIOCGIFFLAGS, struct.pack("16sH", b"lo", 0)))[1]
        fcntl.ioctl(probe.fileno(), SIOCSIFFLAGS, struct.pack("16sH", b"lo", flags | IFF_UP))
    drop_capabilities(machine)
    install_filter(machine)
    check(confined(), "capabilities remain or the filter is not in force")
    return observe_network()


def loopback_child(fd):
    """A preexec_fn: enter the class in the task's own process, write the observation to fd, and exit
    REFUSED before exec unless it is NETNS. The task never runs in the host's network."""
    def enter():
        try:
            observed = enter_loopback()
            os.write(fd, json.dumps(observed).encode())
            passed = same(observed, NETNS)
        except BaseException as error:
            try:
                os.write(fd, json.dumps(dict(error=("%s: %s" % (type(error).__name__, error))[:200])).encode())
            finally:
                os._exit(REFUSED)
        if not passed:
            os._exit(REFUSED)
    return enter


def loopback_probe():
    """The class on this board, measured in a child that enters it as a task does, then starts a
    process and a thread under the filter (clone3 answers ENOSYS: the C library must fall back)."""
    reader, writer = os.pipe()
    pid = os.fork()
    if pid == 0:
        try:
            os.close(reader)
            observed = enter_loopback()
            spawn = subprocess.run(["/usr/bin/true"], timeout=10).returncode == 0
            ran = []
            thread = threading.Thread(target=ran.append, args=(True,))
            thread.start()
            thread.join(10)
            os.write(writer, json.dumps(dict(netns=observed, spawn=spawn, thread=ran == [True])).encode())
            os._exit(0)
        except BaseException as error:
            try:
                os.write(writer, json.dumps(dict(error=("%s: %s" % (type(error).__name__, error))[:200])).encode())
            finally:
                os._exit(REFUSED)
    os.close(writer)
    with os.fdopen(reader, "rb") as pipe:
        raw = pipe.read(65536)
    _, code = os.waitpid(pid, 0)
    row = dict(kernel=platform.release(), exit=os.waitstatus_to_exitcode(code),
               sysctls={k: (Path("/proc/sys", k).read_text().strip() if Path("/proc/sys", k).exists() else None)
                        for k in SYSCTLS},
               lsm=Path("/sys/kernel/security/lsm").read_text().strip() if Path("/sys/kernel/security/lsm").exists() else None)
    try:
        found = json.loads(raw)
        row.update(found if isinstance(found, dict) else dict(error="no observation"))
    except ValueError:
        row["error"] = "no observation"
    return row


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


def input_file(path, spec):
    """Where this task's private input lies in the request's slot, or None. Named by the task, not by the hash:
    a play that is still ending on this board can then never remove the next task's input."""
    given = spec.get("input")
    if given is None:
        return None
    check(type(given) is dict and set(given) == {"sha256", "bytes"} and type(given["bytes"]) is int
          and given["bytes"] > 0 and re.fullmatch("[0-9a-f]{64}", str(given["sha256"]))
          and re.fullmatch("[0-9a-f]{32}", str(spec["key"])), "Input assignment")
    return path / ("input-" + spec["key"])


def sweep(path):
    """Remove what a cut-off task of this request left in its slot: its input, its working folder (which may hold
    copies of the input) and an upload whose connection was lost. The caller holds the worker lock, so no task is
    running; the bundle and a receipt stay."""
    for left in path.glob("input-*"):
        left.unlink()
    for pattern in ("tmp*", "ansible-tmp-*"):
        for left in path.glob(pattern):
            shutil.rmtree(left)


def make_room(path, spec):
    fs = os.statvfs(path)
    check(fs.f_bavail * fs.f_frsize >= spec["input"]["bytes"], "No room for the input")


def check_input(file, given):
    try:
        info = file.lstat()
    except FileNotFoundError:
        raise ValueError("Input missing") from None
    check(stat.S_ISREG(info.st_mode) and info.st_size == given["bytes"], "Input size")
    h = hashlib.sha256()
    with file.open("rb") as fp:
        while block := fp.read(MIB):
            h.update(block)
    check(h.hexdigest() == given["sha256"], "Input digest")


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
    if "input" in spec:
        check_input(input_file(work.parent, spec), spec["input"])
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
    loopback = spec.get("network") == "loopback"
    if loopback:
        reader, writer = os.pipe()
    with (work / "runner.log").open("xb") as log:
        proc = subprocess.Popen(argv, cwd=code, env=env, stdout=log, stderr=subprocess.STDOUT,
                                start_new_session=True, **(dict(preexec_fn=loopback_child(writer)) if loopback else {}))
        try:
            if loopback:
                # The child closed its end at exec, or exited REFUSED: either way this read ends.
                os.close(writer)
                with os.fdopen(reader, "rb") as pipe:
                    seen = pipe.read(65536)
                try:
                    observed = json.loads(seen)
                except ValueError:
                    observed = None
                info["network"] = "loopback"
                if not same(observed, NETNS):
                    info["netns_error"] = observed
                    raise ValueError("Network namespace")
                info["netns"] = observed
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
        if action == "probe":
            check(same(spec, dict(name=name, boot=boot)), "Assignment")
            print(json.dumps(loopback_probe()))
            return
        check(spec["name"] == name and spec["boot"] == boot and set(KEYS) <= set(spec["limits"]), "Assignment")
        path = slot(token, False)
        given = input_file(path, spec)
        if action == "reserve":
            sweep(path)     # For every task: the one before may have had an input when this one has none.
            if given:
                make_room(path, spec)
            point = health()
            # The request's own cache from earlier tasks is charged against MemAvailable. The floor
            # already budgets the bundle, so give back what this slot holds before comparing.
            credited = point["available"] + held(path) // 1024
            floor = spec["limits"]["min_available_mib"] * 1024
            if given:   # The task, its input and what healthy() keeps free. The job file's floor covers it too.
                floor = max(floor, spec["limits"]["peak_ram_mib"] * 1024 + 131072 + -(-spec["input"]["bytes"] // 1024))
            check(healthy(point, spec.get("tolerate_power")) and credited >= floor, "Health before staging")
            print(path)
            return
        check(action == "run" and (path / "bundle.zip").is_file(), "Unstaged")
        row = dict(name=name, boot=boot, task=spec["task"], key=spec["key"], argv=spec["argv"], bundle=digest,
                   arch=platform.machine(), python=platform.python_version(), kernel=platform.release(),
                   samples=[], tolerate_power=bool(spec.get("tolerate_power")))
        if given:
            row["input"] = spec["input"]["sha256"]
        try:
            with tempfile.TemporaryDirectory(dir=path) as tmp:
                work = Path(tmp)
                try:
                    execute(work, spec, row)
                except Exception as error:
                    row.update(failure=type(error).__name__, reason=str(error)[:250])
                if given:   # Gone before the receipt exists.
                    given.unlink(missing_ok=True)
                pack(work, row, spec["limits"]["output_mib"] * MIB)
        finally:            # Also when general_stop.py interrupts the task.
            if given:
                given.unlink(missing_ok=True)
        if "failure" in row:
            sys.exit(2)


if __name__ == "__main__":
    main()

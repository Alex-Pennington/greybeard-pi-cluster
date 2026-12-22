"""The Pi loopback class: the loader, the worker's namespace entry and socket filter, the board probe
and the controller's hold of only loopback tasks on a board without a passing probe.

Nothing here runs on a Pi. The aarch64 filter is checked with a small seccomp BPF interpreter; the
same generator's x86_64 instance is installed in a real process on this host, and the interpreter is
checked against that kernel. Where this host refuses an unprivileged namespace (Ubuntu's
kernel.apparmor_restrict_unprivileged_userns=1, as on Saga), the worker must refuse a loopback task
and never run it in the host's network; that path is exercised for real.
"""
import copy
import errno
import hashlib
import json
import os
from pathlib import Path
import platform
import socket
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import yaml

import general_job as job
import general_worker as worker
import spool
import x86_slot

from test_general_job import BINARY, NAME, Staged, dump, issue1_shaped

HERE = Path(__file__).resolve().parent
ARM_JOB = HERE.parent / "workloads" / "mars-suite" / "m110a-study-arm64" / "job.yaml"
ALLOW, KILL = 0x7FFF0000, 0x80000000
EPERM, ENOSYS = 0x00050000 | errno.EPERM, 0x00050000 | errno.ENOSYS
AARCH64, AARCH32, X86_64 = 0xC00000B7, 0x40000028, 0xC000003E


def run_filter(blob, nr, arch, *args):
    """The seccomp verdict of a classic BPF program (only the opcodes socket_filter emits) for one call."""
    insns = [struct.unpack("=HBBI", blob[i:i + 8]) for i in range(0, len(blob), 8)]
    args = list(args) + [0] * (6 - len(args))
    data = struct.pack("=iIQ6Q", nr, arch, 0, *[a & 0xFFFFFFFFFFFFFFFF for a in args])
    acc, pc = 0, 0
    while True:
        code, jt, jf, k = insns[pc]
        pc += 1
        if code == 0x20:
            acc = struct.unpack_from("=I", data, k)[0]
        elif code == 0x54:
            acc &= k
        elif code in (0x15, 0x35, 0x45):
            hit = acc == k if code == 0x15 else acc >= k if code == 0x35 else bool(acc & k)
            pc += jt if hit else jf
        elif code == 0x06:
            return k
        else:
            raise AssertionError("opcode %#x" % code)


def arm_spec(top=True, per_task=None):
    spec = issue1_shaped()
    spec["tasks"] = spec["tasks"][:8]
    spec["commands"] = {g: spec["commands"][g] for g in ("smoke", "zero")}
    if top:
        spec["network"] = "loopback"
    for index in per_task or ():
        spec["tasks"][index]["network"] = "loopback"
    return spec


class Loader(unittest.TestCase):
    def test_arm64_accepts_loopback_at_the_top_and_per_task(self):
        spec = job.load(dump(arm_spec()))
        self.assertTrue(all(job.network(spec, t) == "loopback" for t in spec["tasks"]))
        mixed = job.load(dump(arm_spec(top=False, per_task=[0, 3])))
        self.assertEqual([job.network(mixed, t) for t in mixed["tasks"]].count("loopback"), 2)

    def test_only_the_value_loopback(self):
        for value in ("none", "host", True, None, ["loopback"], "Loopback", 1):
            bad = arm_spec(top=False)
            bad["network"] = value
            with self.assertRaises(ValueError, msg=repr(value)):
                job.load(dump(bad))
            bad = arm_spec(top=False)
            bad["tasks"][1]["network"] = value
            with self.assertRaises(ValueError, msg=repr(value)):
                job.load(dump(bad))

    def test_per_task_resources_stay_x86_only(self):
        bad = arm_spec()
        bad["tasks"][1]["resources"] = dict(peak_ram_mib=64, timeout_seconds=60, scratch_mib=10)
        with self.assertRaisesRegex(ValueError, "Per-task resources are for x86_64 manifests"):
            job.load(dump(bad))

    def test_the_submitted_arm64_study_loads_with_loopback(self):
        raw = yaml.safe_load(ARM_JOB.read_bytes())
        self.assertNotIn("network", raw)          # The submitter's file, as registered on main, does not ask yet.
        raw["network"] = "loopback"
        spec = job.load(yaml.safe_dump(raw).encode())
        self.assertEqual(job.arch(spec), job.ARM64)
        self.assertTrue(all(job.network(spec, t) == "loopback" for t in spec["tasks"]))

    def test_assignment_carries_network_only_for_a_loopback_task(self):
        plain, mixed = job.load(dump(arm_spec(top=False))), job.load(dump(arm_spec(top=False, per_task=[2])))
        facts = dict(boot="b")
        before = job.assignment("n", plain["tasks"][2], plain, facts)
        self.assertEqual(set(before), {"name", "boot", "task", "key", "argv", "exit_codes", "limits", "tolerate_power"})
        self.assertEqual(job.assignment("n", mixed["tasks"][2], mixed, facts), dict(before, network="loopback"))
        self.assertEqual(job.assignment("n", mixed["tasks"][3], mixed, facts),
                         job.assignment("n", plain["tasks"][3], plain, facts))


class Constants(unittest.TestCase):
    def test_one_observation_for_both_classes(self):
        self.assertEqual(worker.NETNS, job.PI_NETNS)
        self.assertEqual(job.PI_NETNS, x86_slot.NETNS)
        self.assertEqual(worker.OUTSIDE, x86_slot.OUTSIDE)
        self.assertTrue(worker.same(worker.NETNS, job.PI_NETNS))
        self.assertFalse(worker.same(dict(a=1), dict(a=True)))
        self.assertFalse(worker.same([1], [1.0]))

    def test_the_x86_64_instance_is_the_x86_class_filter(self):
        self.assertEqual(worker.socket_filter("x86_64"), x86_slot.namespace_filter())

    def test_aarch64_numbers(self):
        # asm-generic/unistd.h, the table every arm64 kernel uses.
        self.assertEqual({k: v for k, v in worker.ARCHES["aarch64"].items() if k not in ("audit", "x32")},
                         dict(unshare=97, setns=268, clone=220, clone3=435, socket=198, socketpair=199,
                              prctl=167, capset=91))
        self.assertEqual(worker.ARCHES["aarch64"]["audit"], AARCH64)
        self.assertFalse(worker.ARCHES["aarch64"]["x32"])


class AArch64Filter(unittest.TestCase):
    blob = worker.socket_filter("aarch64")[0]

    def verdict(self, name, *args, arch=AARCH64):
        number = name if type(name) is int else worker.ARCHES["aarch64"][name]
        return run_filter(self.blob, number, arch, *args)

    def test_sockets(self):
        for args, want in (((2, 1, 0), ALLOW), ((2, 1, 6), ALLOW), ((2, 2, 0), ALLOW), ((2, 2, 17), ALLOW),
                           ((2, 1 | 0x80000, 0), ALLOW), ((2, 2 | 0x800, 17), ALLOW),
                           ((2, 1, 17), EPERM), ((2, 2, 6), EPERM), ((2, 2, 136), EPERM), ((2, 1, 262), EPERM),
                           ((2, 3, 1), EPERM), ((2, 5, 0), EPERM), ((1, 1, 0), EPERM), ((1, 2, 0), EPERM),
                           ((10, 1, 0), EPERM), ((16, 3, 0), EPERM), ((17, 3, 0), EPERM)):
            with self.subTest(args):
                self.assertEqual(self.verdict("socket", *args), want)

    def test_socketpair_and_ordinary_calls_pass(self):
        self.assertEqual(self.verdict("socketpair", 1, 2, 0, 0), ALLOW)
        self.assertEqual(self.verdict("socketpair", 1, 1, 0, 0), ALLOW)
        for nr in (63, 64, 56, 203, 200, 222, 260):    # read, write, openat, connect, bind, mmap, wait4
            self.assertEqual(self.verdict(nr), ALLOW, nr)

    def test_namespaces(self):
        self.assertEqual(self.verdict("unshare", worker.CLONE_NEWNET), EPERM)
        self.assertEqual(self.verdict("unshare", 0), EPERM)
        self.assertEqual(self.verdict("setns", 3, 0), EPERM)
        self.assertEqual(self.verdict("clone3", 0, 88), ENOSYS)
        self.assertEqual(self.verdict("clone", 0x11 | 0x1200000), ALLOW)          # fork's flags
        self.assertEqual(self.verdict("clone", 0x4000 | 0x100 | 0x11), ALLOW)     # vfork's flags
        for flag in (0x20000, 0x2000000, 0x4000000, 0x8000000, 0x10000000, 0x20000000, 0x40000000):
            self.assertEqual(self.verdict("clone", 0x11 | flag), EPERM, hex(flag))

    def test_another_architecture_is_killed(self):
        for arch in (AARCH32, X86_64, 0):
            self.assertEqual(self.verdict(63, arch=arch), KILL)
            self.assertEqual(self.verdict("socket", 2, 1, 0, arch=arch), KILL)


@unittest.skipUnless(platform.machine() == "x86_64", "the real-process filter check runs the x86_64 instance")
class FilterInARealProcess(unittest.TestCase):
    """Install socket_filter("x86_64") in a child on this host and compare every call with the
    interpreter's verdict on the same program, so the interpreter that checks aarch64 is itself checked."""

    PROGRAM = r"""
import errno, json, os, socket, subprocess, sys, threading
sys.path.insert(0, sys.argv[1])
import general_worker as g
g.install_filter("x86_64")
out = {}
def attempt(name, fn):
    try:
        fn()
        out[name] = 0
    except OSError as e:
        out[name] = e.errno
attempt("unix", lambda: socket.socket(socket.AF_UNIX).close())
attempt("unix_dgram", lambda: socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM).close())
attempt("inet6", lambda: socket.socket(socket.AF_INET6).close())
attempt("netlink", lambda: socket.socket(socket.AF_NETLINK, socket.SOCK_RAW, 0).close())
attempt("tcp", lambda: socket.socket().close())
attempt("udp", lambda: socket.socket(type=socket.SOCK_DGRAM).close())
attempt("tcp_flags", lambda: socket.socket(type=socket.SOCK_STREAM | socket.SOCK_CLOEXEC | socket.SOCK_NONBLOCK).close())
attempt("raw", lambda: socket.socket(socket.AF_INET, socket.SOCK_RAW, 1).close())
attempt("udplite", lambda: socket.socket(socket.AF_INET, socket.SOCK_DGRAM, 136).close())
attempt("pair", lambda: [s.close() for s in socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM)])
attempt("unshare", lambda: os.unshare(os.CLONE_NEWNET))
t = threading.Thread(target=lambda: None); t.start(); t.join()
out["thread"] = 0
out["spawn"] = subprocess.run(["/usr/bin/true"]).returncode
out["confined"] = g.status()["Seccomp"].strip() == "2" and g.status()["NoNewPrivs"].strip() == "1"
print(json.dumps(out))
"""

    def test_the_kernel_agrees(self):
        proc = subprocess.run([sys.executable, "-I", "-B", "-c", self.PROGRAM, str(HERE)],
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        seen = json.loads(proc.stdout)
        self.assertEqual(seen, dict(unix=errno.EPERM, unix_dgram=errno.EPERM, inet6=errno.EPERM,
                                    netlink=errno.EPERM, tcp=0, udp=0, tcp_flags=0, raw=errno.EPERM,
                                    udplite=errno.EPERM, pair=0, unshare=errno.EPERM, thread=0, spawn=0,
                                    confined=True))
        blob = worker.socket_filter("x86_64")[0]
        n = worker.ARCHES["x86_64"]
        verdict = lambda *a: run_filter(blob, n["socket"], X86_64, *a)
        self.assertEqual((verdict(1, 1, 0), verdict(10, 1, 0), verdict(2, 1, 0), verdict(2, 2, 136)),
                         (EPERM, EPERM, ALLOW, EPERM))
        self.assertEqual(run_filter(blob, n["unshare"], X86_64, worker.CLONE_NEWNET), EPERM)
        self.assertEqual(run_filter(blob, 0x40000000 | 39, X86_64), KILL)    # x32 getpid


class EnterOrder(unittest.TestCase):
    """enter_loopback, mocked: the steps in order, the maps from the ids read before unshare, and a
    raise at any step (nothing after it runs)."""

    def setUp(self):
        self.calls = []
        self.writes = {}
        test = self

        class Proc:
            def __init__(self, path, mode):
                self.path = path

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def write(self, text):
                test.calls.append("write " + self.path.rsplit("/", 1)[1])
                test.writes[self.path] = text

        def syscall(number, *args):
            self.calls.append(("syscall", number, args[0].value))
            return self.result

        self.result = (0, 0)
        self.patches = [patch.object(worker, "syscall", syscall), patch("builtins.open", Proc),
                        patch.object(worker.fcntl, "ioctl", lambda fd, req, arg: self.calls.append(hex(req)) or arg),
                        patch.object(worker, "drop_capabilities", lambda m: self.calls.append("drop " + m)),
                        patch.object(worker, "install_filter", lambda m: self.calls.append("filter " + m)),
                        patch.object(worker, "confined", lambda: self.calls.append("confined") or True),
                        patch.object(worker, "observe_network", lambda: self.calls.append("observe") or "seen"),
                        patch.object(worker.os, "getuid", return_value=1001),
                        patch.object(worker.os, "getgid", return_value=1002)]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)

    def test_steps_in_order(self):
        self.assertEqual(worker.enter_loopback("aarch64"), "seen")
        self.assertEqual(self.calls, [("syscall", 97, worker.CLONE_NEWUSER | worker.CLONE_NEWNET),
                                      "write setgroups", "write gid_map", "write uid_map",
                                      hex(worker.SIOCGIFFLAGS), hex(worker.SIOCSIFFLAGS),
                                      "drop aarch64", "filter aarch64", "confined", "observe"])
        self.assertEqual(self.writes, {"/proc/self/setgroups": "deny", "/proc/self/gid_map": "1002 1002 1",
                                       "/proc/self/uid_map": "1001 1001 1"})

    def test_a_failed_unshare_stops_before_anything_else(self):
        self.result = (-1, errno.EPERM)
        with self.assertRaisesRegex(ValueError, "unshare errno 1"):
            worker.enter_loopback("aarch64")
        self.assertEqual(len(self.calls), 1)

    def test_a_filter_not_in_force_stops_before_the_observation(self):
        with patch.object(worker, "confined", return_value=False), self.assertRaises(ValueError):
            worker.enter_loopback("aarch64")
        self.assertNotIn("observe", self.calls)


class ChildRefuses(unittest.TestCase):
    """loopback_child itself, in a forked child: it exits REFUSED before returning (so before exec)
    when the observation differs or the entry raises. The parent's own check is a second line only:
    by the time it reads the pipe the task would already be running."""

    def child(self, entry):
        reader, writer = os.pipe()
        pid = os.fork()
        if pid == 0:
            try:
                os.close(reader)
                worker.enter_loopback = entry
                worker.loopback_child(writer)()
                os._exit(0)                     # Returned: the task would exec now.
            except BaseException:
                os._exit(99)
        os.close(writer)
        with os.fdopen(reader, "rb") as pipe:
            seen = pipe.read()
        _, status = os.waitpid(pid, 0)
        return os.waitstatus_to_exitcode(status), json.loads(seen)

    def test_pass_returns(self):
        self.assertEqual(self.child(lambda: copy.deepcopy(worker.NETNS)), (0, worker.NETNS))

    def test_a_differing_observation_exits_before_exec(self):
        code, seen = self.child(lambda: dict(worker.NETNS, lo_up=False))
        self.assertEqual((code, seen["lo_up"]), (worker.REFUSED, False))

    def test_a_raise_exits_before_exec(self):
        def boom():
            raise OSError(1, "no")
        code, seen = self.child(boom)
        self.assertEqual(code, worker.REFUSED)
        self.assertIn("[Errno 1] no", seen["error"])


DRIVER = """import sys, json
from pathlib import Path
sys.path.insert(0, {here!r})
import general_worker as g
g.RUN = Path({run!r})
g.platform.machine = lambda: 'aarch64'
g.health = lambda: dict(flags='throttled=0x0', power=dict(uptime=1000.0), utc=0.0,
                        temp=40000, available=600000, swap=0, carrier=1)
g.slot = lambda token, cleanup: Path({slot!r})
mode = {mode!r}
if mode == "pass":
    g.enter_loopback = lambda: json.loads(json.dumps(g.NETNS))
elif mode == "differs":
    g.enter_loopback = lambda: dict(g.NETNS, interfaces=["eth0", "lo"])
elif mode == "raises":
    def boom():
        raise OSError(1, "Operation not permitted")
    g.enter_loopback = boom
elif mode == "probe":
    g.loopback_probe = lambda: dict(exit=0, netns=g.NETNS, spawn=True, thread=True)
elif mode == "real-host":
    real = g.enter_loopback
    g.enter_loopback = lambda: real({machine!r})   # This host's syscall numbers, never aarch64's.
g.main()
"""

TASK = ("import os, pathlib, sys\n"
        "fds = sorted(int(f) for f in os.listdir('/proc/self/fd'))\n"
        "pathlib.Path(sys.argv[1], 'out.txt').write_text(repr(fds))\n")


class WorkerLoopback(unittest.TestCase):
    """general_worker.main on a tiny real bundle in a child process, with the namespace entry replaced
    (or, for "real", the real one, which this host may refuse)."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def run_worker(self, mode, network="loopback", action="run", spec=None):
        slot, run = self.tmp / "slot", self.tmp / "run"
        slot.mkdir(exist_ok=True)
        (run / str(os.getuid())).mkdir(parents=True, exist_ok=True)
        bundle = slot / "bundle.zip"
        with zipfile.ZipFile(bundle, "w") as z:
            z.writestr("run.py", TASK)
        boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        name = platform.node()
        if spec is None:
            spec = dict(name=name, boot=boot, task="t1", key=job.key("t1"),
                        argv=["/usr/bin/python3", "-I", "run.py", "../attempt"], exit_codes=[0],
                        limits=dict(peak_ram_mib=512, scratch_mib=16, timeout_seconds=60, output_mib=1,
                                    min_available_mib=128), tolerate_power=False)
            if network:
                spec["network"] = network
        driver = self.tmp / "driver.py"
        driver.write_text(DRIVER.format(here=str(HERE), run=str(run), slot=str(slot), mode=mode, machine=platform.machine()))
        done = subprocess.run([sys.executable, "-B", str(driver), action, "0" * 32, name, boot,
                               job.digest(bundle), json.dumps(spec)],
                              capture_output=True, text=True, timeout=120, env=dict(PATH="/usr/bin:/bin"))
        if action != "run":
            return done, None, None
        with zipfile.ZipFile(slot / "receipt.zip") as z:
            return done, json.loads(z.read("metrics.json")), {n: z.read(n) for n in z.namelist()}

    def test_a_passing_entry_runs_the_task_and_records_the_observation(self):
        done, row, z = self.run_worker("pass")
        self.assertEqual(done.returncode, 0, (done.stderr, row.get("reason")))
        self.assertEqual((row["network"], row["netns"]), ("loopback", worker.NETNS))
        self.assertNotIn("netns_error", row)
        # The observation pipe was closed before exec: the task holds only its three standard streams
        # (and the descriptor listdir opened).
        self.assertEqual(len(eval(z["attempt/out.txt"])), 4, z["attempt/out.txt"])

    def test_a_differing_observation_refuses_before_the_task_runs(self):
        done, row, z = self.run_worker("differs")
        self.assertEqual(done.returncode, 2)
        self.assertEqual((row["failure"], row["reason"]), ("ValueError", "Network namespace"))
        self.assertNotIn("attempt/out.txt", z)
        self.assertNotIn("netns", row)
        self.assertEqual(row["netns_error"]["interfaces"], ["eth0", "lo"])

    def test_a_failed_entry_refuses_before_the_task_runs(self):
        done, row, z = self.run_worker("raises")
        self.assertEqual(done.returncode, 2)
        self.assertEqual(row["reason"], "Network namespace")
        self.assertNotIn("attempt/out.txt", z)
        self.assertIn("Operation not permitted", row["netns_error"]["error"])

    def test_without_network_the_task_runs_exactly_as_before(self):
        done, row, z = self.run_worker("raises", network=None)     # The entry is never called.
        self.assertEqual(done.returncode, 0, (done.stderr, row.get("reason")))
        self.assertFalse({"network", "netns", "netns_error"} & set(row))
        self.assertEqual(len(eval(z["attempt/out.txt"])), 4)

    def test_the_real_entry_never_runs_a_task_in_the_host_network(self):
        """On this host for real (the x86_64 numbers): where an unprivileged process cannot own a
        network namespace with lo up (Saga), the task is refused and never runs; where it can, the
        task runs and the receipt carries exactly NETNS."""
        if platform.machine() not in worker.ARCHES:
            self.skipTest("no syscall table for this machine")
        done, row, z = self.run_worker("real-host")
        if row.get("failure"):
            self.assertEqual(row["reason"], "Network namespace")
            self.assertNotIn("attempt/out.txt", z)
            self.assertNotIn("netns", row)
        else:
            self.assertEqual(row["netns"], worker.NETNS)
            self.assertIn("attempt/out.txt", z)

    def test_probe_action(self):
        done, _, _ = self.run_worker("probe", action="probe",
                                     spec=dict(name=platform.node(),
                                               boot=Path("/proc/sys/kernel/random/boot_id").read_text().strip()))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(done.stdout), dict(exit=0, netns=worker.NETNS, spawn=True, thread=True))

    def test_probe_refuses_any_other_assignment(self):
        boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        for spec in (dict(name=platform.node(), boot=boot, task="t"), dict(name=platform.node(), boot="x"),
                     dict(name="other", boot=boot)):
            done, _, _ = self.run_worker("probe", action="probe", spec=spec)
            self.assertNotEqual(done.returncode, 0, spec)
            self.assertEqual(done.stdout, "")


class RealProbe(unittest.TestCase):
    def test_the_probe_reports_and_fails_closed(self):
        """loopback_probe for real with this host's numbers. On Saga the namespace cannot be made, so
        the row must fail loopback_passing; elsewhere it must pass. Either way it carries the sysctls."""
        with patch.object(worker.platform, "machine", return_value=platform.machine()):
            if platform.machine() not in worker.ARCHES:
                self.skipTest("no syscall table for this machine")
            row = worker.loopback_probe()
        self.assertIn("user/max_user_namespaces", row["sysctls"])
        restricted = Path("/proc/sys/kernel/apparmor_restrict_unprivileged_userns")
        if restricted.exists() and restricted.read_text().strip() == "1":
            self.assertEqual(row["exit"], worker.REFUSED)
            self.assertFalse(job.loopback_passing(row))
            self.assertIn("error", row)
        elif row["exit"] == 0:
            self.assertTrue(job.loopback_passing(row), row)


class Receipts(unittest.TestCase):
    """metrics() and verify()'s network rule on arm64 receipts."""

    def row(self, **extra):
        spec = job.load(dump(arm_spec()))
        spec_row = job.assignment("a", spec["tasks"][1], spec, dict(boot="b"))
        row = dict(name="a", boot="b", task=spec_row["task"], key=spec_row["key"], argv=spec_row["argv"],
                   bundle=spec["bundle"]["sha256"], arch="aarch64", exit=0, affinity=[0], rss_kib=1000,
                   wall=2.0, polls=3, output_bytes=10, samples=[dict(flags="throttled=0x0", temp=50000,
                                                                     available=600000, swap=0, carrier=1)] * 2)
        row.update(extra)
        return row, spec_row, spec

    def test_a_loopback_receipt_needs_exactly_the_observation(self):
        row, spec_row, spec = self.row(network="loopback", netns=copy.deepcopy(job.PI_NETNS))
        job.metrics(row, spec_row, spec)
        for bad in (dict(netns=None), dict(network=None), dict(netns=dict(job.PI_NETNS, lo_up=1)),
                    dict(netns=dict(job.PI_NETNS, interfaces=["eth0", "lo"]))):
            broken = dict(row, **bad)
            with self.assertRaisesRegex(ValueError, "Network namespace", msg=repr(bad)):
                job.metrics(broken, spec_row, spec)

    def test_a_plain_receipt_records_neither(self):
        plain = job.load(dump(arm_spec(top=False)))
        spec_row = job.assignment("a", plain["tasks"][1], plain, dict(boot="b"))
        row, _, _ = self.row()
        job.metrics(row, spec_row, plain)
        with self.assertRaisesRegex(ValueError, "Network namespace"):
            job.metrics(dict(row, network="loopback", netns=job.PI_NETNS), spec_row, plain)


class Verdicts(Staged):
    def setUp(self):
        super().setUp()
        self.facts = {n: dict(boot="boot-" + n) for n in "abcd"}
        self.plays = []

    def record(self, name, **rec):
        store = self.root / "loopback"
        store.mkdir(exist_ok=True)
        (store / (name + ".json")).write_text(json.dumps(rec))

    def good(self):
        return dict(exit=0, netns=copy.deepcopy(job.PI_NETNS), spawn=True, thread=True, kernel="k", sysctls={})

    def test_passing(self):
        self.assertTrue(job.loopback_passing(self.good()))
        for bad in (dict(exit=71), dict(exit=False), dict(spawn=1), dict(thread=False), dict(netns=None),
                    dict(netns=dict(job.PI_NETNS, outbound_refused=False))):
            self.assertFalse(job.loopback_passing(dict(self.good(), **bad)), bad)
        self.assertFalse(job.loopback_passing(None))

    def test_verdicts(self):
        digest = job.worker_digest(job.ARM64)
        self.assertEqual(job.loopback_verdict("a", self.facts["a"]), "due")
        self.record("a", boot="boot-a", worker=digest, utc=0, row=self.good())
        self.assertEqual(job.loopback_verdict("a", self.facts["a"]), "pass")
        self.assertEqual(job.loopback_verdict("a", dict(boot="rebooted")), "due")
        self.record("a", boot="boot-a", worker="0" * 64, utc=0, row=self.good())
        self.assertEqual(job.loopback_verdict("a", self.facts["a"]), "due")      # Worker code changed.
        self.record("a", boot="boot-a", worker=digest, utc=0, row=dict(self.good(), exit=71))
        self.assertEqual(job.loopback_verdict("a", self.facts["a"]), "fail")
        self.record("a", boot="boot-a", worker=digest, utc=1000.0, missing=True)
        self.assertEqual(job.loopback_verdict("a", self.facts["a"], now=1000.0 + job.PROBE_RETRY_SECONDS - 1), "wait")
        self.assertEqual(job.loopback_verdict("a", self.facts["a"], now=1000.0 + job.PROBE_RETRY_SECONDS), "due")
        (self.root / "loopback" / "a.json").write_text("{")
        self.assertEqual(job.loopback_verdict("a", self.facts["a"]), "due")

    def probe_play(self, passing, missing="d"):
        def play(what, names, folder, extra, halt=None):
            self.assertEqual(what, "general")
            plan = json.loads((folder / "plan").read_bytes())
            self.assertEqual((plan["action"], set(plan["assignments"])), ("probe", set(names)))
            self.assertEqual(plan["artifact"], job.worker_digest(job.ARM64))
            for n in names:
                self.assertEqual(plan["assignments"][n], dict(name=n, boot="boot-" + n))
                if n in passing:
                    (folder / (n + ".loopback")).write_text(json.dumps(self.good()))
                elif n != missing:      # Returns nothing (busy or unreachable).
                    (folder / (n + ".loopback")).write_text(json.dumps(dict(self.good(), exit=71)))
            self.plays.append(sorted(names))
            return {n: 0 for n in names}
        return play

    def test_hold_of_only_the_loopback_class(self):
        loop = {"t1", "t2"}
        admit = job.loopback_admission(self.facts, self.probe_play({"a", "b"}), loop, ["t1", "t2", "t3"])
        self.assertEqual(self.plays, [["a"]])                      # The canary: one board first.
        self.assertEqual([admit(n, "t1", {}) for n in "abcd"], [True, False, False, False])
        admit = job.loopback_admission(self.facts, self.probe_play({"a", "b"}), loop, ["t1", "t2", "t3"])
        self.assertEqual(self.plays, [["a"], ["b", "c", "d"]])
        self.assertEqual({n: job.loopback_verdict(n, self.facts[n]) for n in "abcd"},
                         dict(a="pass", b="pass", c="fail", d="wait"))
        for n in "abcd":
            self.assertEqual(admit(n, "t1", {}), n in "ab", n)
            self.assertTrue(admit(n, "t3", {}), n)      # A board without the class still takes the rest.
        # Probed once per boot: nothing is probed again while every verdict stands.
        job.loopback_admission(self.facts, self.probe_play(set()), loop, ["t1"])
        self.assertEqual(self.plays, [["a"], ["b", "c", "d"]])

    def test_a_failed_canary_lets_the_rest_be_probed_at_once(self):
        job.loopback_admission(self.facts, self.probe_play(set()), {"t1"}, ["t1", "t3"])
        job.loopback_admission(self.facts, self.probe_play({"b"}), {"t1"}, ["t1", "t3"])
        self.assertEqual(self.plays, [["a"], ["b", "c", "d"]])

    def test_a_canary_that_returned_nothing_hands_the_canary_to_the_next_board(self):
        facts = {n: self.facts[n] for n in "abc"}
        job.loopback_admission(facts, self.probe_play(set(), missing="a"), {"t1"}, ["t1", "t3"])
        self.assertEqual(job.loopback_verdict("a", facts["a"]), "wait")
        job.loopback_admission(facts, self.probe_play({"b"}), {"t1"}, ["t1", "t3"])
        self.assertEqual(self.plays, [["a"], ["b"]])       # No verdict yet: still one board.
        job.loopback_admission(facts, self.probe_play({"c"}), {"t1"}, ["t1", "t3"])
        self.assertEqual(self.plays, [["a"], ["b"], ["c"]])

    def test_every_board_failing_stops_the_request_only_when_only_loopback_is_left(self):
        facts = {n: self.facts[n] for n in "abc"}
        job.loopback_admission(facts, self.probe_play(set()), {"t1"}, ["t1", "t3"])   # canary a
        job.loopback_admission(facts, self.probe_play(set()), {"t1"}, ["t1", "t3"])   # b and c
        with self.assertRaises(job.NoLoopbackBoard):
            job.loopback_admission(facts, self.probe_play(set()), {"t1"}, ["t1"])
        self.assertEqual(spool.stop_status(dict(runner="general"), job.NoLoopbackBoard.__name__), "interrupted")


class LoopbackWaves(Staged):
    """End to end with a fake play: a loopback manifest probes the ready boards once, runs its smoke and
    every task on boards that passed, and never hands a loopback task to the board that failed."""

    def setUp(self):
        super().setUp()
        self.plays, self.probes = [], []

    def install(self, spec):
        spec["bundle"]["sha256"] = job.digest(self.bundle)
        raw = dump(spec)
        (self.root / "workloads" / NAME / "job.yaml").write_bytes(raw)
        job.REGISTRY[NAME] = hashlib.sha256(raw).hexdigest()
        job.stage(NAME, self.bundle)
        job.staged_bundle.cache_clear()

    def fake_play(self, what, names, folder, extra, halt=None):
        plan = json.loads((folder / "plan").read_bytes())
        if plan["action"] == "cleanup":
            return names
        if plan["action"] == "probe":
            self.probes.append(sorted(names))
            for n in names:
                good = n != "c"
                (folder / (n + ".loopback")).write_text(json.dumps(dict(
                    exit=0 if good else 71, netns=job.PI_NETNS if good else None, spawn=good, thread=good)))
            return names
        self.plays.append({n: (r["task"], r.get("network")) for n, r in plan["assignments"].items()})
        for name, row in plan["assignments"].items():
            metrics = dict(name=name, boot=row["boot"], task=row["task"], key=row["key"], argv=row["argv"],
                           bundle=plan["artifact"], arch="aarch64", exit=0, affinity=[0], rss_kib=1000,
                           wall=2.0, polls=3, output_bytes=10, tolerate_power=row["tolerate_power"],
                           samples=[dict(flags="throttled=0x0", temp=50000, available=600000, swap=0,
                                         carrier=1)] * 2)
            if row.get("network") == "loopback":
                metrics.update(network="loopback", netns=job.PI_NETNS)
            with zipfile.ZipFile(folder / (name + ".zip"), "w") as z:
                z.writestr("attempt/exit", "0\n")
                z.writestr("metrics.json", json.dumps(metrics))
        return names

    def run_request(self, spec):
        self.install(spec)
        stage = self.root / "stage"
        stage.mkdir(exist_ok=True)
        state = {n: ("ready", dict(boot="boot-" + n, available=800000)) for n in "abcd"}
        audit = lambda names: (self.root, sorted(names))
        import manage
        key = spool.enqueue("policy", workload=NAME)["id"]
        with patch.object(manage, "play", self.fake_play), patch.object(job, "STAGE", stage), \
                patch.object(job, "sandbox", return_value=0), patch.object(job, "preflight"), \
                patch("subprocess.check_output", return_value="rev"):
            for _ in range(20):
                spool.consume("policy", state, audit, None)
                if spool.report(key)["status"] != "running" and spool.report(key)["status"] != "queued":
                    break
        return spool.report(key)

    def test_a_loopback_request_runs_only_on_boards_that_passed(self):
        report = self.run_request(arm_spec())
        self.assertEqual(report["status"], "completed", report)
        self.assertEqual(self.probes, [["a"], ["b", "c", "d"]])   # The canary, then the rest.
        ran = [n for wave in self.plays for n in wave]
        self.assertNotIn("c", ran)
        self.assertTrue(all(net == "loopback" for wave in self.plays for _, net in wave.values()))
        self.assertEqual(sum(len(w) for w in self.plays), 8)

    def test_a_mixed_request_sends_the_board_without_the_class_its_other_tasks(self):
        report = self.run_request(arm_spec(top=False, per_task=[0, 1, 2]))
        self.assertEqual(report["status"], "completed", report)
        for wave in self.plays:
            for n, (task, net) in wave.items():
                if n == "c":
                    self.assertIsNone(net, task)

    def test_a_request_without_network_never_probes(self):
        report = self.run_request(arm_spec(top=False))
        self.assertEqual(report["status"], "completed", report)
        self.assertEqual(self.probes, [])
        self.assertIn("c", [n for wave in self.plays for n in wave])
        self.assertTrue(all(net is None for wave in self.plays for _, net in wave.values()))


class Play(unittest.TestCase):
    def test_the_play_returns_the_probe_and_runs_nothing_else_for_it(self):
        play = yaml.safe_load((HERE / "general.yml").read_text())[0]
        tasks = play["tasks"]
        self.assertEqual(tasks[0]["ansible.builtin.command"]["argv"],
                         "{{ ['/usr/bin/python3','-I','-B','-',action] + worker_args }}")
        probe = tasks[1]
        self.assertEqual(probe["when"], "action == 'probe'")
        self.assertEqual(probe["delegate_to"], "localhost")
        self.assertEqual(probe["ansible.builtin.copy"]["dest"], "{{ evidence_dir }}/{{ inventory_hostname }}.loopback")
        self.assertEqual([t.get("when") for t in tasks[2:]], ["action == 'reserve'"])

    def test_the_worker_digest_files_are_unchanged(self):
        self.assertEqual(job.WORKER, ("general.yml", "general_worker.py", "power_window.py", "worker_health.py"))


if __name__ == "__main__":
    unittest.main()

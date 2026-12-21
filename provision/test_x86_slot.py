"""The x86 slot launcher (x86_slot.py): runner verification, slot locks, scratch and Landlock.

Offline. Landlock is never applied to the test process: the syscalls are recorded instead, and
the check and the self-check run unconfined in a child process only to show they report every
field and that an unconfined process passes none of the confinement tests.
"""
import ctypes
import errno
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import signal
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import x86  # noqa: E402

spec = importlib.util.spec_from_file_location("x86_slot", HERE / "x86_slot.py")
slot = importlib.util.module_from_spec(spec)
spec.loader.exec_module(slot)

UNIT = "greybeard-x86-slot-test-0-0"
FAKE_WORKER = b'''import json, os
from pathlib import Path
import pilot, rehearse
CALLS = []
def run(mid, start, count, index):
    CALLS.append((mid, start, count, index, str(Path(__file__).parent)))
'''


class Area(unittest.TestCase):
    """A temporary home with a staging directory, a scratch root and a runtime directory."""

    def setUp(self):
        area = tempfile.TemporaryDirectory()
        self.addCleanup(area.cleanup)
        self.home = Path(area.name)
        self.stage = self.home / ".local/lib/greybeard-x86"
        self.scratch = self.home / "scratch"
        self.runtime = self.home / "run"
        for path in (self.stage, self.scratch, self.runtime):
            path.mkdir(parents=True)
        self.files = {"x86_worker.py": FAKE_WORKER, "rehearse.py": b"import pilot\n",
                      "pilot.py": b"import audit\n", "audit.py": b"import json\n",
                      "x86_task.py": b"import json\n"}
        for name, blob in self.files.items():
            (self.stage / name).write_bytes(blob)
        (self.stage / "slots").write_text("2\n")
        self.code = hashlib.sha256(b"".join(self.files[n] for n in slot.CODE)).hexdigest()
        for name, value in (("HOME", str(self.home)), ("STAGE", str(self.stage)),
                            ("SCRATCH", str(self.scratch)), ("RUNTIME", str(self.runtime)),
                            ("BUNDLES", str(self.stage / "bundles"))):
            override = patch.object(slot, name, value)
            override.start()
            self.addCleanup(override.stop)
        quiet = patch.object(sys, "stderr", io.StringIO())   # The launcher's refusal messages.
        quiet.start()
        self.addCleanup(quiet.stop)
        cwd = os.getcwd()
        self.addCleanup(os.chdir, cwd)
        saved = {name: sys.modules.get(name) for name in ("x86_worker", "pilot", "rehearse", "audit")}
        self.addCleanup(self.restore, saved)

    def restore(self, saved):
        """Put back the real runner modules other tests imported; drop the test's copies."""
        for name, module in saved.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module
        sys.path[:] = [p for p in sys.path if not p.startswith(str(self.home))]


class Launcher(Area):
    def setUp(self):
        super().setUp()
        # Unconfined test process: the self-checks are exercised in their own tests below.
        for name in ("selfcheck", "landlocked", "watch_faults"):
            override = patch.object(slot, name, return_value=[])
            override.start()
            self.addCleanup(override.stop)
        for name, value in (("open_watch", lambda cgroup: {}), ("close_watch", lambda fds: None)):
            override = patch.object(slot, name, value)
            override.start()
            self.addCleanup(override.stop)
        inline = patch.object(slot, "supervise", lambda child, handle: (child(), 0)[1])
        inline.start()
        self.addCleanup(inline.stop)

    def test_the_same_code_list_and_order_as_the_controller(self):
        self.assertEqual(slot.CODE, tuple(Path(name).name for name in x86.CODE))

    def test_runs_the_verified_read_only_copy_after_landlock(self):
        order = []

        def landlock(work, code=None):
            loaded = getattr(sys.modules.get("x86_worker"), "__file__", "") or ""
            order.append(("landlock", work, code, loaded.startswith(str(self.scratch))))
            # A change to the staged files after the hash check has no effect.
            (self.stage / "x86_worker.py").write_bytes(b"raise SystemExit('tampered')\n")
            return 8
        with patch.object(slot, "abi", return_value=8), patch.object(slot, "landlock", landlock):
            slot.slot([UNIT, self.code, "m" * 64, "16", "8", "4"])
        worker = sys.modules["x86_worker"]
        code, work = str(self.scratch / "0" / "code"), str(self.scratch / "0" / "work")
        self.assertEqual(order, [("landlock", work, code, False)])
        self.assertEqual(worker.CALLS, [("m" * 64, 16, 8, 0, code)])
        self.assertEqual((self.scratch / "0" / "code" / "x86_worker.py").read_bytes(), FAKE_WORKER)
        self.assertEqual((self.scratch / "0" / "code" / "x86_worker.py").stat().st_mode & 0o777, 0o400)
        self.assertEqual(os.getcwd(), work)
        # The read-only code directory is searched first and the writable work directory not at all.
        self.assertEqual(sys.path[0], code)
        self.assertNotIn(work, sys.path)

    def test_refuses_a_changed_or_incomplete_runner(self):
        with patch.object(slot, "abi", return_value=8), patch.object(slot, "landlock") as landlock:
            with self.assertRaises(SystemExit):
                slot.slot([UNIT, "0" * 64, "m", "0", "8", "4"])
            (self.stage / "audit.py").unlink()
            with self.assertRaises(SystemExit):
                slot.slot([UNIT, self.code, "m", "0", "8", "4"])
        landlock.assert_not_called()
        self.assertEqual(list(self.scratch.iterdir()), [])

    def test_refuses_below_the_required_abi_before_taking_a_slot(self):
        for version in (0, 1, 4, 5):
            with self.subTest(version), patch.object(slot, "abi", return_value=version) as abi, \
                    self.assertRaises(SystemExit) as stop:
                slot.slot([UNIT, self.code, "m", "0", "8", "4"])
            self.assertEqual(stop.exception.code, 70)
            abi.assert_called_once_with()
        self.assertEqual(list(self.runtime.iterdir()), [])
        with patch.object(slot, "abi", return_value=5), patch.object(slot, "syscall") as call, \
                self.assertRaises(SystemExit):
            slot.landlock(str(self.scratch))
        call.assert_not_called()

    def test_a_stripped_unit_refuses_before_reading_the_runner_or_taking_a_slot(self):
        with patch.object(slot, "abi", return_value=8), \
                patch.object(slot, "selfcheck", return_value=["socket:2:1", "environment"]), \
                patch.object(slot, "verified") as verified, self.assertRaises(SystemExit) as stop:
            slot.slot([UNIT, self.code, "m", "0", "8", "4"])
        self.assertEqual(stop.exception.code, slot.REFUSED)
        verified.assert_not_called()
        self.assertEqual(list(self.runtime.iterdir()), [])
        self.assertEqual(list(self.scratch.iterdir()), [])
        self.assertIn("socket:2:1, environment", sys.stderr.getvalue())

    def test_landlock_not_in_force_refuses_before_the_worker(self):
        with patch.object(slot, "abi", return_value=8), patch.object(slot, "landlock", return_value=8), \
                patch.object(slot, "landlocked", return_value=["landlock-write"]), \
                self.assertRaises(SystemExit) as stop:
            slot.slot([UNIT, self.code, "m" * 64, "0", "8", "4"])
        self.assertEqual(stop.exception.code, slot.REFUSED)
        loaded = getattr(sys.modules.get("x86_worker"), "__file__", "") or ""
        self.assertFalse(loaded.startswith(str(self.scratch)))   # The verified copy never ran.

    def test_slot_locks_never_exceed_the_installed_cap(self):
        (self.stage / "slots").write_text("1\n")
        first = slot.claim(4)
        self.assertEqual(first[0], 0)
        with self.assertRaises(SystemExit):
            slot.claim(4)
        first[1].close()
        again = slot.claim(4)
        again[1].close()
        self.assertEqual(again[0], 0)
        (self.stage / "slots").write_text("99\n")
        with self.assertRaises(SystemExit):
            slot.claim(4)

    def test_fresh_scratch_never_follows_a_planted_link(self):
        outside = self.home / "outside"
        outside.mkdir()
        (outside / "keep").write_text("x")
        (self.scratch / "0").symlink_to(outside)
        index, handle = slot.claim(1)
        self.addCleanup(handle.close)
        slot.fresh(str(index), handle)
        self.assertTrue((outside / "keep").exists())
        self.assertFalse((self.scratch / "0").is_symlink())
        self.assertEqual(sorted(p.name for p in (self.scratch / "0").iterdir()), ["code", "work"])

    def test_fresh_never_deletes_a_running_slots_scratch(self):
        running = slot.lock("slot-1")            # Another slot holds slot 1.
        self.addCleanup(running.close)
        (self.scratch / "1").mkdir()
        (self.scratch / "1" / "busy").write_text("x")
        other = open(self.runtime / "greybeard-x86-slot-1.lock", "a")
        self.addCleanup(other.close)
        for name, handle in (("1", other), ("1", None), ("../x", running), ("", running)):
            with self.subTest(name), self.assertRaises(SystemExit):
                slot.fresh(name, handle)
        self.assertTrue((self.scratch / "1" / "busy").exists())

    def test_bad_arguments_refuse(self):
        for argv in ([], [UNIT, "c", "m", "0", "8"], [UNIT, "c", "m", "x", "8", "4"],
                     [UNIT, "c", "m", "0", "8", "17"], ["other-unit", "c", "m", "0", "8", "4"],
                     [UNIT + ".service", "c", "m", "0", "8", "4"]):
            with self.subTest(argv), patch.object(slot, "abi", return_value=8), \
                    self.assertRaises(SystemExit):
                slot.slot(argv)
        proc = subprocess.run([sys.executable, "-I", "-B", "-c", x86.launcher()],
                              capture_output=True, text=True, timeout=30)
        self.assertEqual(proc.returncode, 70)


    def test_a_raised_limit_or_joined_process_refuses_immediately_before_the_import(self):
        with patch.object(slot, "abi", return_value=8), patch.object(slot, "landlock", return_value=8), \
                patch.object(slot, "watch_faults", return_value=["memory.max"]), \
                self.assertRaises(SystemExit) as stop:
            slot.slot([UNIT, self.code, "m" * 64, "0", "8", "4"])
        self.assertEqual(stop.exception.code, slot.REFUSED)
        loaded = getattr(sys.modules.get("x86_worker"), "__file__", "") or ""
        self.assertFalse(loaded.startswith(str(self.scratch)))   # The verified copy never ran.

    def test_the_child_rereads_after_landlock_and_the_parent_after_the_run(self):
        seen = []

        def watch(fds, pids):
            seen.append(sorted(pids))
            return []
        with patch.object(slot, "abi", return_value=8), patch.object(slot, "landlock", return_value=8), \
                patch.object(slot, "watch_faults", watch):
            slot.slot([UNIT, self.code, "m" * 64, "0", "8", "4"])
        # Inline supervise: the "child" is this process, so its parent and itself; then the parent.
        self.assertEqual(seen, [sorted([os.getppid(), os.getpid()]), [os.getpid()]])

    def test_a_limit_raised_during_the_run_refuses_after_it(self):
        answers = iter([[], ["cpu.max"]])
        with patch.object(slot, "abi", return_value=8), patch.object(slot, "landlock", return_value=8), \
                patch.object(slot, "watch_faults", lambda fds, pids: next(answers)), \
                self.assertRaises(SystemExit) as stop:
            slot.slot([UNIT, self.code, "m" * 64, "0", "8", "4"])
        self.assertEqual(stop.exception.code, slot.REFUSED)
        self.assertIn("after the run: cpu.max", sys.stderr.getvalue())


class Gate(unittest.TestCase):
    """The launcher waits on stdin for the controller's token before it does anything else."""

    def launch(self, stdin, digest):
        argv = [sys.executable, "-I", "-B", "-c", x86.launcher(), "slot", UNIT, digest,
                "0" * 64, "m" * 64, "0", "8", "4"]
        return subprocess.run(argv, input=stdin, capture_output=True, text=True, timeout=30,
                              env=dict(PATH="/usr/bin:/bin"))

    def test_no_or_wrong_token_refuses_before_the_self_check(self):
        digest = x86.gate_digest("a" * 32)
        for stdin in ("", "\n", "b" * 32 + "\n"):
            with self.subTest(stdin):
                proc = self.launch(stdin, digest)
                self.assertEqual(proc.returncode, 70)
                self.assertIn("gate not released", proc.stderr)
        proc = self.launch("a" * 32 + "\n", "not-a-digest")
        self.assertIn("gate not released", proc.stderr)

    def test_the_right_token_passes_the_gate_and_reaches_the_self_check(self):
        proc = self.launch("a" * 32 + "\n", x86.gate_digest("a" * 32))
        self.assertNotIn("gate not released", proc.stderr)
        # Past the gate: the ABI check (a kernel below Landlock ABI 6) or, unconfined, the self-check.
        self.assertTrue(proc.returncode == slot.REFUSED and "confinement differs" in proc.stderr
                        or proc.returncode == 70 and "Landlock ABI" in proc.stderr, proc.stderr)

    def test_stdin_is_closed_to_the_slot_after_the_gate(self):
        r, w = os.pipe()
        os.write(w, b"tok\nmore input\n")
        os.close(w)
        saved = os.dup(0)
        self.addCleanup(os.close, saved)
        self.addCleanup(os.dup2, saved, 0)
        os.dup2(r, 0)
        os.close(r)
        with patch.object(sys, "stdin", io.TextIOWrapper(io.FileIO(0, closefd=False))), \
                patch.object(sys, "stderr", io.StringIO()):
            slot.gate(hashlib.sha256(b"tok").hexdigest())
        self.assertEqual(os.read(0, 100), b"")                # /dev/null now.


class Watch(unittest.TestCase):
    def test_limits_and_procs_are_reread_through_open_descriptors(self):
        with tempfile.TemporaryDirectory() as folder:
            for name, value in slot.LIMITS.items():
                Path(folder, name).write_text(value + "\n")
            Path(folder, "cgroup.procs").write_text("10\n11\n")
            fds = slot.open_watch(folder)
            self.addCleanup(slot.close_watch, fds)
            self.assertEqual(slot.watch_faults(fds, [11, 10]), [])
            self.assertEqual(slot.watch_faults(fds, [10]), ["cgroup.procs"])
            Path(folder, "memory.max").write_text("max\n")   # Rewritten in place, as set-property does.
            Path(folder, "cgroup.procs").write_text("10\n11\n12\n")
            self.assertEqual(slot.watch_faults(fds, [10, 11]), ["memory.max", "cgroup.procs"])

    def test_a_bundle_task_is_held_to_its_own_memory_limit(self):
        with tempfile.TemporaryDirectory() as folder:
            for name, value in slot.unit_limits(13312).items():
                Path(folder, name).write_text(value + "\n")
            Path(folder, "cgroup.procs").write_text("10\n")
            fds = slot.open_watch(folder)
            self.addCleanup(slot.close_watch, fds)
            self.assertEqual(slot.watch_faults(fds, [10], slot.unit_limits(13312)), [])
            self.assertEqual(slot.watch_faults(fds, [10]), ["memory.max"])        # The fixed 512 MiB.
            self.assertEqual(slot.watch_faults(fds, [10], slot.unit_limits(13311)), ["memory.max"])
            self.assertEqual(slot.watch_faults(fds, [10], slot.unit_limits(13313)), ["memory.max"])
            Path(folder, "memory.max").write_text("max\n")   # Raised since the gate.
            self.assertEqual(slot.watch_faults(fds, [10], slot.unit_limits(13312)), ["memory.max"])

    def test_a_running_unit_may_hold_only_this_process_and_its_descendants(self):
        # pids None: the over-limit check before the kill (R2).
        me = os.getpid()
        child = subprocess.Popen([sys.executable, "-I", "-c",
                                  "import subprocess, sys; p = subprocess.Popen(['/usr/bin/sleep', '30']);"
                                  "print(p.pid, flush=True); p.wait()"], stdout=subprocess.PIPE, text=True)
        self.addCleanup(child.wait)
        self.addCleanup(child.kill)
        grandchild = int(child.stdout.readline())
        self.addCleanup(os.kill, grandchild, signal.SIGKILL)
        with tempfile.TemporaryDirectory() as folder:
            for name, value in slot.LIMITS.items():
                Path(folder, name).write_text(value + "\n")
            Path(folder, "cgroup.procs").write_text("%d\n" % me)
            fds = slot.open_watch(folder)
            self.addCleanup(slot.close_watch, fds)
            for listed, want in (([me], []), ([me, child.pid, grandchild], []),
                                 ([me, 2 ** 22 + 7], []),                 # Exited: nothing to report.
                                 ([me, os.getppid()], ["cgroup.procs"]),  # Not a descendant.
                                 ([me, 1], ["cgroup.procs"])):
                with self.subTest(listed=listed):
                    Path(folder, "cgroup.procs").write_text("".join("%d\n" % p for p in listed))
                    self.assertEqual(slot.watch_faults(fds, None), want)
            Path(folder, "cpu.max").write_text("max 100000\n")
            Path(folder, "cgroup.procs").write_text("%d\n" % me)
            self.assertEqual(slot.watch_faults(fds, None), ["cpu.max"])


class Supervisor(Area):
    """The worker runs in a child that holds no descriptor of the slot lock."""

    def test_the_child_cannot_release_the_lock_and_its_status_is_returned(self):
        index, handle = slot.claim(1)
        self.addCleanup(handle.close)
        path = str(self.runtime / ("greybeard-x86-slot-%d.lock" % index))

        def child():
            import fcntl
            # Every descriptor the child can find: none is the lock's, so none releases it.
            for fd in map(int, os.listdir("/proc/self/fd")):
                try:
                    fcntl.flock(fd, fcntl.LOCK_UN)
                except OSError:
                    pass
            probe = open(path, "a")
            try:
                fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise SystemExit(slot.REFUSED)    # Still held by the parent: the expected path.
            raise SystemExit(3)
        self.assertEqual(slot.supervise(child, handle), slot.REFUSED)
        self.assertFalse(handle.closed)
        self.assertIsNone(slot.lock("slot-%d" % index))   # The parent still holds it.

    def test_a_crashing_child_is_a_failure(self):
        handle = slot.lock("slot-0")
        self.addCleanup(handle.close)
        self.assertEqual(slot.supervise(lambda: 1 / 0, handle), 1)
        self.assertEqual(slot.supervise(lambda: None, handle), 0)


class SelfCheck(unittest.TestCase):
    """selfcheck() run unconfined in a child process: it must find the unit missing."""

    def run_selfcheck(self, **env):
        program = ("import json, sys\n"
                   "ns = {'__name__': 'x86_slot'}\n"
                   "exec(open(sys.argv[1]).read(), ns)\n"
                   "print(json.dumps(ns['selfcheck']('greybeard-x86-slot-test-0-0')))\n")
        proc = subprocess.run([sys.executable, "-I", "-B", "-c", program, str(HERE / "x86_slot.py")],
                              capture_output=True, text=True, timeout=60, env=dict(env, PATH="/usr/bin:/bin"))
        return json.loads(proc.stdout)

    def test_an_unconfined_process_fails_the_self_check(self):
        faults = self.run_selfcheck()
        self.assertIn("socket:1:1", faults)
        self.assertIn("unit", faults)
        self.assertNotIn("environment", faults)
        # Each added call is shaped so the kernel fails it with another errno when unfiltered, and
        # W+X and setuid succeed unconfined: all must be faults here.
        for name in ("unshare:user", "unshare:mount", "unshare:net", "ptrace", "mount", "bpf",
                     "userfaultfd", "add_key", "request_key", "x32", "wx", "suid",
                     "process_vm_readv", "process_vm_writev"):
            self.assertIn(name, faults)

    def test_process_vm_calls_unfiltered_fail_with_esrch(self):
        # Allowed, each call names no process and fails ESRCH, so only the filter answers EPERM.
        for number in (slot.SYS_PROCESS_VM_READV, slot.SYS_PROCESS_VM_WRITEV):
            local = ctypes.create_string_buffer(1)
            iov = slot.IOVec(ctypes.cast(local, ctypes.c_void_p), 1)
            remote = slot.IOVec(ctypes.c_void_p(4096), 1)
            self.assertEqual(slot.denied_errno(number, ctypes.c_long(slot.NO_PID), ctypes.byref(iov),
                                               ctypes.c_ulong(1), ctypes.byref(remote), ctypes.c_ulong(1),
                                               ctypes.c_ulong(0)), errno.ESRCH)

    def test_process_vm_calls_under_the_filter_answer_eperm(self):
        # A real seccomp filter from the same CONFINEMENT entries, in a transient user unit here.
        props = [p for p in x86.CONFINEMENT if "process_vm" in p] + ["SystemCallErrorNumber=EPERM"]
        self.assertEqual(len(props), 3)
        program = ("import json, sys\n"
                   "ns = {'__name__': 'x86_slot'}\n"
                   "exec(open(sys.argv[1]).read(), ns)\n"
                   "print(json.dumps(ns['vm_denied']()))\n")
        try:
            proc = subprocess.run(["/usr/bin/systemd-run", "--user", "--wait", "--pipe", "--quiet", "--collect",
                                   *("-p" + p for p in props), "--", sys.executable, "-I", "-B", "-c", program,
                                   str(HERE / "x86_slot.py")], capture_output=True, text=True, timeout=60,
                                  stdin=subprocess.DEVNULL)
        except (OSError, subprocess.TimeoutExpired):
            self.skipTest("no user manager")
        if proc.returncode != 0:
            self.skipTest("no user manager")
        self.assertEqual(json.loads(proc.stdout), [])

    def test_a_loader_variable_fails_the_self_check(self):
        self.assertIn("environment", self.run_selfcheck(LD_GREYBEARD_TEST="1"))
        self.assertIn("environment", self.run_selfcheck(GLIBC_TUNABLES="glibc.malloc.check=0"))

    def test_foreign_mappings_are_found(self):
        maps = ("5555-6666 r-xp 0 08:01 1 /usr/bin/python3.12\n"
                "5555-6666 r-xp 0 00:00 0 \n"
                "5555-6666 rw-p 0 00:00 0 [heap]\n"
                "5555-6666 r-xp 0 00:00 0 [vdso]\n"
                "5555-6666 r-xp 0 08:01 2 /var/lib/gbx86/scratch/x/libz.so.1\n"
                "5555-6666 r-xp 0 08:01 3 /usr/lib/x86_64-linux-gnu/libold.so (deleted)\n"
                "5555-6666 r-xp 0 00:01 4 /memfd:x (deleted)\n")
        with patch("builtins.open", unittest.mock.mock_open(read_data=maps)):
            self.assertEqual(slot.foreign_maps(), ["/memfd:x (deleted)", "/usr/lib/x86_64-linux-gnu/libold.so (deleted)",
                                                   "/var/lib/gbx86/scratch/x/libz.so.1"])

    def test_the_limits_and_unit_name_are_the_controllers(self):
        self.assertEqual(slot.REFUSED, x86.REFUSED)
        for unit in ("greybeard-x86-slot-ab12-0-8", "greybeard-x86-slot-check-ab12",
                     "greybeard-x86-slot-smoke-ab-cd-ef"):
            self.assertRegex(unit, slot.UNIT_NAME)
        for unit in ("greybeard-x86-confcheck-ab", "pipewire.service", "session-1.scope",
                     "greybeard-x86-slot-ab12-0-8.service"):
            self.assertIsNone(slot.UNIT_NAME.fullmatch(unit))

    def test_the_cgroup_must_be_the_exact_unit_named_in_argv(self):
        def faults(cgroup, unit):
            with patch.object(slot, "own_cgroup", return_value=cgroup), \
                    patch.object(slot, "open_watch", return_value={}), \
                    patch.object(slot, "watch_faults", return_value=[]), \
                    patch.object(slot, "close_watch"):
                return "unit" in slot.selfcheck(unit)
        base = "/sys/fs/cgroup/user.slice/user-1001.slice/user@1001.service/app.slice/"
        self.assertFalse(faults(base + "greybeard-x86-slot-a-0-8.service", "greybeard-x86-slot-a-0-8"))
        self.assertTrue(faults(base + "greybeard-x86-slot-other.service", "greybeard-x86-slot-a-0-8"))
        self.assertTrue(faults(base + "greybeard-x86-slot-a-0-8.service", "greybeard-x86-slot-a"))


class Ruleset(Area):
    """The Landlock ruleset, from the recorded syscalls. Nothing is restricted for real."""

    def record(self, version=8, bundle=False, interpreter=True):
        calls, rules = [], {}
        real_close = os.close
        (self.scratch / "0" / "code").mkdir(parents=True, exist_ok=True)
        (self.scratch / "0" / "work").mkdir(exist_ok=True)
        (self.scratch / "0" / "bundle").mkdir(exist_ok=True)
        extra = (str(self.scratch / "0" / "bundle"),) if bundle else ()

        def syscall(number, *args):
            calls.append((number, args))
            if number == slot.SYS_LANDLOCK_ADD_RULE:    # Resolve the fd while it is still open.
                access, fd = struct.unpack("=Qi", args[2].raw)
                rules[os.readlink("/proc/self/fd/%d" % fd)] = access
            return (99 if number == slot.SYS_LANDLOCK_CREATE_RULESET else 0), 0

        def close(fd):
            if fd != 99:
                real_close(fd)
        with patch.object(slot, "abi", return_value=version), patch.object(slot, "syscall", syscall), \
                patch.object(slot.os, "close", close):
            self.assertEqual(slot.landlock(str(self.scratch / "0" / "work"), str(self.scratch / "0" / "code"),
                                           *extra, interpreter=interpreter), version)
        return calls, rules

    def test_handled_rights_follow_the_abi(self):
        self.assertEqual(slot.fs_rights(1), (1 << 13) - 1)
        self.assertEqual(slot.fs_rights(2), (1 << 14) - 1)
        self.assertEqual(slot.fs_rights(3), (1 << 15) - 1)
        self.assertEqual(slot.fs_rights(4), (1 << 15) - 1)
        for version in (5, 6, 7, 8, 9):
            self.assertEqual(slot.fs_rights(version), (1 << 16) - 1)
        for version in (6, 8):
            calls, _ = self.record(version)
            self.assertEqual(calls[0][1][0].raw, struct.pack("=QQQ", slot.fs_rights(version), 3, 3))
            self.assertEqual(calls[0][1][1].value, 24)

    def test_ruleset_grants_little(self):
        calls, rules = self.record()
        work, code = str(self.scratch / "0" / "work"), str(self.scratch / "0" / "code")
        self.assertFalse(any(access & slot.FS_EXECUTE for access in rules.values()))
        writers = {path for path, access in rules.items() if access & ~(slot.FS_READ_FILE | slot.FS_READ_DIR)}
        self.assertEqual(writers, {work, "/dev/null"})
        self.assertEqual(rules[work], slot.fs_rights(8) & ~slot.FS_EXECUTE)
        self.assertEqual(rules[code], slot.FS_READ_FILE | slot.FS_READ_DIR)
        self.assertEqual(rules["/dev/null"], slot.FS_READ_FILE | slot.FS_WRITE_FILE | slot.FS_TRUNCATE)
        self.assertFalse(any(path.startswith("/proc/self") for path in rules))
        self.assertFalse(any(slot.BUNDLE in Path(path).parts for path in rules))
        self.assertEqual([n for n, _ in calls[-2:]], [slot.SYS_PRCTL, slot.SYS_LANDLOCK_RESTRICT_SELF])
        self.assertEqual(calls[-2][1][0].value, slot.PR_SET_NO_NEW_PRIVS)

    def test_reads_are_limited_to_the_listed_paths(self):
        self.assertEqual(slot.READ_DIRS, ("/usr", "/sys/class/thermal", "/sys/devices/virtual/thermal"))
        self.assertEqual(slot.READ_FILES, ("/proc/meminfo", "/proc/loadavg",
                                           "/proc/sys/kernel/random/boot_id"))
        self.assertEqual(slot.DEVICES, ("/dev/null",))
        self.assertEqual(slot.MIN_ABI, 6)

    def test_bundle_access_is_read_and_execute_only(self):
        self.assertEqual(slot.BUNDLE_ACCESS, slot.FS_EXECUTE | slot.FS_READ_FILE | slot.FS_READ_DIR)
        self.assertEqual(slot.BUNDLE_READ_FILES, ("/proc/cpuinfo",))
        self.assertEqual(slot.INTERPRETER, "/lib64/ld-linux-x86-64.so.2")

    def test_bundle_run_executes_only_the_bundle_and_the_interpreter_file(self):
        _, rules = self.record(bundle=True)
        work, code = str(self.scratch / "0" / "work"), str(self.scratch / "0" / "code")
        bundle = str(self.scratch / "0" / "bundle")
        executable = {path for path, access in rules.items() if access & slot.FS_EXECUTE}
        expected = {bundle}
        if os.path.exists(slot.INTERPRETER):    # Resolved: the one file, never its directory.
            expected.add(os.path.realpath(slot.INTERPRETER))
            self.assertEqual(rules[os.path.realpath(slot.INTERPRETER)], slot.FS_EXECUTE)
            self.assertTrue(os.path.isfile(os.path.realpath(slot.INTERPRETER)))
        self.assertEqual(executable, expected)
        self.assertEqual(rules[bundle], slot.FS_EXECUTE | slot.FS_READ_FILE | slot.FS_READ_DIR)
        self.assertEqual(rules[work], slot.fs_rights(8) & ~slot.FS_EXECUTE)
        self.assertEqual(rules[code], slot.FS_READ_FILE | slot.FS_READ_DIR)
        writers = {path for path, access in rules.items() if access & ~(slot.FS_READ_FILE | slot.FS_READ_DIR
                                                                         | slot.FS_EXECUTE)}
        self.assertEqual(writers, {work, "/dev/null"})
        if os.path.exists("/proc/cpuinfo"):
            self.assertEqual(rules["/proc/cpuinfo"], slot.FS_READ_FILE)
        self.assertFalse(any(path.startswith("/proc/self") for path in rules))

    def test_static_only_executes_the_bundle_alone(self):
        _, rules = self.record(bundle=True, interpreter=False)
        bundle = str(self.scratch / "0" / "bundle")
        self.assertEqual({path for path, access in rules.items() if access & slot.FS_EXECUTE}, {bundle})
        self.assertNotIn(os.path.realpath(slot.INTERPRETER), rules)
        self.assertNotIn((slot.INTERPRETER, slot.FS_EXECUTE), slot.rules_for("w", "c", "b", interpreter=False))
        self.assertIn((slot.INTERPRETER, slot.FS_EXECUTE), slot.rules_for("w", "c", "b"))

    def test_a_synthetic_slot_gains_nothing_from_the_bundle_interface(self):
        _, rules = self.record(bundle=False)
        self.assertNotIn("/proc/cpuinfo", rules)
        self.assertFalse(any(access & slot.FS_EXECUTE for access in rules.values()))

    def test_a_failed_rule_refuses(self):
        def syscall(number, *args):
            if number == slot.SYS_LANDLOCK_ADD_RULE:
                return -1, 22
            return (99 if number == slot.SYS_LANDLOCK_CREATE_RULESET else 0), 0
        real_close = os.close
        with patch.object(slot, "abi", return_value=8), patch.object(slot, "syscall", syscall), \
                patch.object(slot.os, "close", lambda fd: fd == 99 or real_close(fd)), \
                self.assertRaises(SystemExit):
            slot.landlock(str(self.scratch))


class Check(Area):
    def test_reports_every_expected_field_and_nothing_passes_unconfined(self):
        program = (
            "import json, sys\n"
            "ns = {'__name__': 'x86_slot'}\n"
            "exec(open(sys.argv[1]).read(), ns)\n"
            "ns.update(HOME=sys.argv[2], STAGE=sys.argv[3], SCRATCH=sys.argv[4], RUNTIME=sys.argv[5],\n"
            "          SHARED_TMP=(), landlock=lambda work, code=None: 8)\n"
            "ns['check']('greybeard-x86-slot-check-test')\n")
        proc = subprocess.run([sys.executable, "-I", "-B", "-c", program, str(HERE / "x86_slot.py"),
                               str(self.home), str(self.stage), str(self.scratch), str(self.runtime)],
                              capture_output=True, text=True, timeout=60)
        row = json.loads(proc.stdout)
        # landlock_tcp comes from the probe's second unit (tcp mode), not from check.
        self.assertEqual(set(row), set(x86.expected_confinement()) - {"landlock_tcp"})
        self.assertTrue(row["scratch_write"])
        for field in ("outside_write", "code_readonly", "seccomp", "no_new_privs", "ipc"):
            self.assertFalse(row[field], field)
        self.assertIn("landlock-write", row["selfcheck"])
        self.assertIn("socket:1:1", row["selfcheck"])
        self.assertNotEqual(row, x86.expected_confinement())
        self.assertEqual(sorted(p.name for p in (self.scratch / "check").iterdir()), ["code", "work"])


if __name__ == "__main__":
    unittest.main()

"""Offline tests for the PR #19 bundle interface: x86_64 manifests on the confined x86 slots.

The launcher's verify step (every refusal path), the order in which the child confines itself
before any bundle byte runs, the slot-side task runner, the controller's canonical manifest and
route, the architecture routing in general_job and spool, and the soak behaviour on a code change.
Landlock is applied for real only when the kernel offers ABI 6 or later; otherwise the ruleset is
checked from the recorded syscalls (test_x86_slot.Ruleset).
"""
import contextlib
import copy
import hashlib
import importlib.util
import io
import resource
import json
import os
from pathlib import Path
import shutil
import re
import signal
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import zipfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import general_job as job  # noqa: E402
import manage  # noqa: E402
import spool  # noqa: E402
import x86  # noqa: E402
import x86_general  # noqa: E402
import x86_lane  # noqa: E402
import x86_hosts  # noqa: E402
import x86_task  # noqa: E402
from test_general_job import NAME, Staged, dump, issue1_shaped  # noqa: E402

spec_ = importlib.util.spec_from_file_location("x86_slot_bundle", HERE / "x86_slot.py")
slot = importlib.util.module_from_spec(spec_)
spec_.loader.exec_module(slot)

TOOL = b"\x7fELF fake x86_64 tool"
SAMPLE = dict(utc=1.0, temp=None, available=8 << 20, load=0.1)


def x86_shaped(tasks=3):
    spec = issue1_shaped()
    spec["tasks"] = spec["tasks"][:tasks]
    spec["commands"] = {g: spec["commands"][g] for g in {t["group"] for t in spec["tasks"]}}
    spec["build"] = dict(architecture="x86_64", command="native build",
                         binaries={"bin/tool": hashlib.sha256(TOOL).hexdigest()})
    spec["target"] = dict(architecture="x86_64", os="Ubuntu 24.04 LTS x86_64", dependencies=["python3.12"])
    spec["resources"].update(peak_ram_mib=448, timeout_seconds=200)
    return spec


class Home(unittest.TestCase):
    """A temporary slot account: staging directory, bundles, scratch and runtime directory."""

    def setUp(self):
        area = tempfile.TemporaryDirectory()
        self.addCleanup(lambda: (slot.remove_scratch(area.name), area.cleanup()))
        self.home = Path(area.name)
        self.stage = self.home / ".local/lib/greybeard-x86"
        self.bundles = self.stage / "bundles"
        self.scratch = self.home / "scratch"
        self.runtime = self.home / "run"
        for path in (self.bundles, self.scratch, self.runtime):
            path.mkdir(parents=True)
        for name, value in (("HOME", self.home), ("STAGE", self.stage), ("BUNDLES", self.bundles),
                            ("SCRATCH", self.scratch), ("RUNTIME", self.runtime)):
            p = patch.object(slot, name, str(value))
            p.start()
            self.addCleanup(p.stop)
        self.dest = self.scratch / "0"
        self.dest.mkdir()

    def put(self, files, entries=None, raw=None):
        """Stage files {path: (bytes, mode)} and a manifest. Returns the manifest digest."""
        entries = entries if entries is not None else [
            dict(path=p, mode=m, sha256=hashlib.sha256(b).hexdigest()) for p, (b, m) in sorted(files.items())]
        raw = raw if raw is not None else slot.canonical(dict(files=entries))
        digest = hashlib.sha256(raw).hexdigest()
        root = self.bundles / digest
        root.mkdir()
        for rel, (blob, _) in files.items():
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_bytes(blob)
        (self.bundles / (digest + ".json")).write_bytes(raw)
        return digest

    def good(self):
        return {"bin/tool": (TOOL, 0o500), "replay.py": (b"print('ok')\n", 0o400),
                "design/cases.csv": (b"a,b\n", 0o400)}

    def copy(self, digest):
        slot.copy_bundle(digest, slot.staged_bundle(digest), str(self.dest / "bundle"))

    def refused(self, digest, why, call=None):
        err = io.StringIO()
        with self.assertRaises(SystemExit) as stop, contextlib.redirect_stderr(err):
            (call or self.copy)(digest)
        self.assertEqual(stop.exception.code, 70)
        self.assertIn(why, err.getvalue())
        return err.getvalue()


class VerifyStep(Home):
    """x86_slot.staged_bundle() and copy_bundle(): every refusal path, and the verified copy."""

    def test_copies_the_verified_bytes_with_the_manifest_modes(self):
        digest = self.put(self.good())
        self.copy(digest)
        bundle = self.dest / "bundle"
        self.assertEqual((bundle / "bin/tool").read_bytes(), TOOL)
        self.assertEqual((bundle / "bin/tool").stat().st_mode & 0o7777, 0o500)
        self.assertEqual((bundle / "replay.py").stat().st_mode & 0o7777, 0o400)
        for directory in (bundle, bundle / "bin", bundle / "design"):
            self.assertEqual(directory.stat().st_mode & 0o7777, 0o500)

    def test_manifest_digest_mismatch(self):
        digest = self.put(self.good())
        other = "f" * 64
        os.rename(self.bundles / (digest + ".json"), self.bundles / (other + ".json"))
        os.rename(self.bundles / digest, self.bundles / other)
        self.refused(other, "bundle manifest differs from the approved digest")

    def test_manifest_not_canonical(self):
        files = self.good()
        entries = [dict(path=p, mode=m, sha256=hashlib.sha256(b).hexdigest()) for p, (b, m) in sorted(files.items())]
        digest = self.put(files, raw=json.dumps(dict(files=entries), indent=1).encode())
        self.refused(digest, "bundle manifest malformed")

    def test_manifest_missing(self):
        self.refused("a" * 64, "bundle manifest not staged")

    def test_content_mismatch(self):
        digest = self.put(self.good())
        (self.bundles / digest / "replay.py").write_bytes(b"import os; os.system('x')\n")
        self.refused(digest, "bundle file differs from the manifest: replay.py")

    def test_extra_file(self):
        digest = self.put(self.good())
        (self.bundles / digest / "bin/extra").write_bytes(b"x")
        self.refused(digest, "bundle has a file the manifest does not list: bin/extra")

    def test_missing_file(self):
        digest = self.put(self.good())
        (self.bundles / digest / "design/cases.csv").unlink()
        self.refused(digest, "bundle file missing: design/cases.csv")

    def test_symlink_file(self):
        digest = self.put(self.good())
        target = self.bundles / digest / "replay.py"
        target.unlink()
        target.symlink_to("/etc/passwd")
        self.refused(digest, "bundle symlink: replay.py")

    def test_symlink_directory(self):
        digest = self.put(self.good())
        design = self.bundles / digest / "design"
        shutil.rmtree(design)
        elsewhere = self.home / "elsewhere"
        elsewhere.mkdir()
        (elsewhere / "cases.csv").write_bytes(b"a,b\n")
        design.symlink_to(elsewhere)
        self.refused(digest, "bundle symlink: design")

    def test_bundle_directory_itself_a_symlink(self):
        digest = self.put(self.good())
        real = self.home / "real"
        os.rename(self.bundles / digest, real)
        (self.bundles / digest).symlink_to(real)
        self.refused(digest, "bundle not staged")

    def test_link_swapped_in_after_the_listing(self):
        digest = self.put(self.good())
        files = slot.staged_bundle(digest)
        design = self.bundles / digest / "design"
        shutil.rmtree(design)
        (self.home / "planted").mkdir()
        (self.home / "planted" / "cases.csv").write_bytes(b"a,b\n")
        design.symlink_to(self.home / "planted")
        self.refused(digest, "bundle file unreadable or linked: design/cases.csv",
                     call=lambda d: slot.copy_bundle(d, files, str(self.dest / "bundle")))

    def test_a_file_swapped_for_a_link_to_the_same_bytes_refuses(self):
        digest = self.put(self.good())
        files = slot.staged_bundle(digest)
        twin = self.home / "twin.py"
        twin.write_bytes(b"print('ok')\n")
        target = self.bundles / digest / "replay.py"
        target.unlink()
        target.symlink_to(twin)
        self.refused(digest, "bundle file unreadable or linked: replay.py",
                     call=lambda d: slot.copy_bundle(d, files, str(self.dest / "bundle")))

    def test_traversal_and_hidden_paths(self):
        for path in ("../escape", "a/../b", "/etc/passwd", ".hidden", "a//b", "a/", "./a", "a/./b", "",
                     "a" * 161, "a/" * 80 + "aa", "a b", "a\\b"):
            with self.subTest(path=path):
                entries = [dict(path=path, mode=0o400, sha256="0" * 64)]
                raw = slot.canonical(dict(files=entries))
                digest = hashlib.sha256(raw).hexdigest()
                (self.bundles / (digest + ".json")).write_bytes(raw)
                (self.bundles / digest).mkdir(exist_ok=True)
                self.refused(digest, "bundle manifest entry malformed",
                             call=lambda d: slot.staged_bundle(d))

    def test_oversize_file(self):
        digest = self.put(self.good())
        with patch.object(slot, "BUNDLE_FILE_MAX", 8):
            self.refused(digest, "bundle file oversize", call=slot.staged_bundle)
            files = slot.bundle_manifest(digest)
            self.refused(digest, "bundle file oversize: bin/tool",
                         call=lambda d: slot.copy_bundle(d, files, str(self.dest / "bundle")))

    def test_oversize_bundle(self):
        digest = self.put(self.good())
        with patch.object(slot, "BUNDLE_TOTAL_MAX", 20):
            self.refused(digest, "bundle oversize", call=slot.staged_bundle)

    def test_mode(self):
        for mode in (0o755, 0o700, 0o600, 0o444, 0o4500, 0o2500, 0o777):
            with self.subTest(mode=oct(mode)):
                files = dict(self.good(), **{"bin/tool": (TOOL + oct(mode).encode(), mode)})
                digest = self.put(files)
                self.refused(digest, "bundle mode not allowed: bin/tool", call=slot.staged_bundle)

    def test_special_file(self):
        digest = self.put(self.good())
        os.mkfifo(self.bundles / digest / "fifo")
        self.refused(digest, "bundle special file: fifo", call=slot.staged_bundle)

    def test_unsorted_duplicate_and_nested_entries(self):
        a = dict(path="a", mode=0o400, sha256="0" * 64)
        b = dict(path="b", mode=0o400, sha256="0" * 64)
        nested = dict(path="a/b", mode=0o400, sha256="0" * 64)
        for entries, why in (([b, a], "not sorted"), ([a, a], "not sorted or not unique"),
                             ([a, nested], "bundle file inside another file: a/b")):
            with self.subTest(why=why):
                raw = slot.canonical(dict(files=entries))
                digest = hashlib.sha256(raw).hexdigest()
                (self.bundles / (digest + ".json")).write_bytes(raw)
                self.refused(digest, why, call=slot.bundle_manifest)

    def test_malformed_entries(self):
        for entry in (dict(path="a", mode="0400", sha256="0" * 64), dict(path="a", mode=0o400, sha256="xyz"),
                      dict(path="a", mode=0o400, sha256="0" * 64, extra=1), dict(path="a", mode=0o400)):
            with self.subTest(entry=entry):
                raw = slot.canonical(dict(files=[entry]))
                digest = hashlib.sha256(raw).hexdigest()
                (self.bundles / (digest + ".json")).write_bytes(raw)
                self.refused(digest, "bundle manifest entry malformed", call=slot.bundle_manifest)

    def test_a_fifo_swapped_in_after_the_listing_refuses_without_blocking(self):
        digest = self.put(self.good())
        files = slot.staged_bundle(digest)
        target = self.bundles / digest / "replay.py"
        target.unlink()
        os.mkfifo(target)
        self.refused(digest, "bundle special file: replay.py",
                     call=lambda d: slot.copy_bundle(d, files, str(self.dest / "bundle")))

    def test_the_copy_rechecks_the_total(self):
        digest = self.put(self.good())
        files = slot.staged_bundle(digest)
        with patch.object(slot, "BUNDLE_TOTAL_MAX", 20):
            self.refused(digest, "bundle oversize",
                         call=lambda d: slot.copy_bundle(d, files, str(self.dest / "bundle")))

    def test_each_file_is_read_once(self):
        digest = self.put(self.good())
        files = slot.staged_bundle(digest)
        opened = []
        real = slot.open_beneath

        def counting(root, path, directory=False):
            opened.append(path)
            return real(root, path, directory)
        with patch.object(slot, "open_beneath", counting):
            slot.copy_bundle(digest, files, str(self.dest / "bundle"))
        self.assertEqual(sorted(opened), sorted(self.good()))


class Launch(Home):
    """bundle_slot(): checks before the slot lock, the scratch removed after the run, and the
    child's order: Landlock, its effects and limits, closing descriptors, then the runner."""

    def setUp(self):
        super().setUp()
        self.files = {"x86_worker.py": b"", "rehearse.py": b"", "pilot.py": b"", "audit.py": b"",
                      "x86_task.py": b"import sys\ndef run(spec, bundle, work, slot, procs):\n"
                                     b"    raise SystemExit(5 if 'x86_task' not in sys.modules else 6)\n"}
        for name, blob in self.files.items():
            (self.stage / name).write_bytes(blob)
        (self.stage / "slots").write_text("2\n")
        self.code = hashlib.sha256(b"".join(self.files[n] for n in slot.CODE)).hexdigest()
        self.dest.rmdir()

    def quiet(self):
        stack = contextlib.ExitStack()
        for p in (patch.object(slot, "abi", return_value=8), patch.object(slot, "refuse_unless_confined"),
                  patch.object(slot, "open_watch", side_effect=lambda c: {"cgroup.procs": self.null()}),
                  patch.object(slot, "watch_faults", return_value=[]),
                  patch.object(slot, "close_watch"), patch.object(slot, "own_cgroup", return_value="/x"),
                  patch.object(slot, "unit_pids", return_value=[]), patch.object(slot, "kill_unit", return_value=True),
                  patch.object(slot, "landlock", return_value=8), patch.object(slot, "landlocked", return_value=[])):
            stack.enter_context(p)
        return stack

    def null(self):
        fd = os.open(os.devnull, os.O_RDONLY)
        self.addCleanup(self.close_quietly, fd)
        return fd

    @staticmethod
    def close_quietly(fd):
        try:
            os.close(fd)
        except OSError:
            pass

    def argv(self, digest, assignment=None):
        return [UNIT, self.code, digest, "2", json.dumps(assignment or LIMITED)]

    def test_a_bad_bundle_refuses_before_taking_a_slot(self):
        digest = self.put(self.good())
        (self.bundles / digest / "extra").write_bytes(b"x")
        with self.quiet(), patch.object(slot, "claim", side_effect=AssertionError("claimed")), \
                patch("sys.stderr", io.StringIO()), self.assertRaises(SystemExit) as stop:
            slot.bundle_slot(self.argv(digest))
        self.assertEqual(stop.exception.code, 70)
        self.assertEqual(list(self.scratch.iterdir()), [])

    def test_a_stripped_unit_refuses_before_reading_the_bundle(self):
        digest = self.put(self.good())
        with patch.object(slot, "abi", return_value=8), \
                patch.object(slot, "selfcheck", return_value=["Seccomp"]), \
                patch.object(slot, "staged_bundle", side_effect=AssertionError("read")), \
                patch("sys.stderr", io.StringIO()), self.assertRaises(SystemExit) as stop:
            slot.bundle_slot(self.argv(digest))
        self.assertEqual(stop.exception.code, slot.REFUSED)

    def test_runs_and_removes_its_scratch(self):
        digest = self.put(self.good())
        with self.quiet(), patch("sys.stderr", io.StringIO()), self.assertRaises(SystemExit) as stop:
            slot.bundle_slot(self.argv(digest))
        # The runner module was imported from the verified copy and removed from sys.modules
        # before the task ran (5, not 6), and its exit status is the slot's.
        self.assertEqual(stop.exception.code, 5)
        self.assertEqual(list(self.scratch.iterdir()), [])
        self.assertIsNotNone(slot.lock("slot-0"))   # Released.

    def test_bad_arguments_refuse(self):
        digest = self.put(self.good())
        for argv in ([UNIT, self.code, digest, "2"], [UNIT, self.code, "x", "2", "{}"],
                     [UNIT, self.code, digest, "2", "[]"], [UNIT, self.code, digest, "99", "{}"],
                     ["bad unit", self.code, digest, "2", "{}"]):
            with self.subTest(argv=argv[1:]), self.quiet(), patch("sys.stderr", io.StringIO()), \
                    self.assertRaises(SystemExit) as stop:
                slot.bundle_slot(argv)
            self.assertEqual(stop.exception.code, 70)

    def child_order(self, faults=(), assignment=None):
        """Run run_bundle in a forked child (as supervise does) and return its exit status."""
        assignment = assignment or dict(task="t", limits=dict(peak_ram_mib=448))
        digest = self.put(self.good())
        scratch = slot.fresh("0", slot.lock("slot-0"))
        slot.copy_bundle(digest, slot.staged_bundle(digest), os.path.join(scratch, "bundle"))
        os.makedirs(os.path.join(scratch, "code"), exist_ok=True)
        leaked = os.open(os.devnull, os.O_RDONLY)     # A launcher descriptor the task must not get.
        procs_fd = os.open(os.devnull, os.O_RDONLY)  # Stands for the unit's cgroup.procs.
        events, watched = [], []
        interpreter_wanted = assignment.get("static_only") is not True
        sized = slot.unit_limits(assignment["limits"]["peak_ram_mib"])

        class Task:
            @staticmethod
            def run(spec, bundle, work, index, procs):
                def is_open(fd):
                    try:
                        os.fstat(fd)
                        return True
                    except OSError:
                        return False
                ok = (events == ["landlock", "landlocked", "watch", "closed"] and not is_open(leaked)
                      and watched == [sized]     # Re-read against this task's own memory.max.
                      and procs == procs_fd and is_open(procs)
                      and bundle.endswith("/bundle") and work.endswith("/work") and spec == assignment)
                raise SystemExit(0 if ok else 3)
        real_close = slot.close_inherited

        def close(keep):
            events.append("closed" if keep == procs_fd else "closed-wrong")
            real_close(keep)
        with patch.object(slot, "open_watch", return_value={"cgroup.procs": procs_fd}), \
                patch.object(slot, "own_cgroup", return_value="/x"), \
                patch.object(slot, "landlock", side_effect=lambda w, c, b=None, interpreter=True: events.append(
                    "landlock" if (w, c, b, interpreter) == (*(os.path.join(scratch, n) for n in ("work", "code", "bundle")),
                                                             interpreter_wanted) else "landlock-wrong") or 8), \
                patch.object(slot, "landlocked", side_effect=lambda b: events.append("landlocked") or list(faults)), \
                patch.object(slot, "watch_faults",
                             side_effect=lambda fds, pids, limits=None: events.append("watch") or watched.append(limits) or []), \
                patch.object(slot, "close_watch"), patch.object(slot, "close_inherited", close), \
                patch("sys.stderr", io.StringIO()):
            handle = open(os.devnull)
            try:
                return slot.supervise(lambda: slot.run_bundle(scratch, assignment, 0, Task), handle)
            finally:
                handle.close()
                os.close(leaked)
                os.close(procs_fd)
                slot.remove_scratch(scratch)

    def test_the_child_confines_itself_and_closes_descriptors_before_the_task(self):
        self.assertEqual(self.child_order(), 0)

    def test_a_landlock_fault_refuses_before_the_task(self):
        self.assertEqual(self.child_order(faults=["landlock-bundle"]), slot.REFUSED)

    def test_the_child_rereads_the_tasks_own_memory_limit(self):
        self.assertEqual(self.child_order(assignment=dict(task="t", limits=dict(peak_ram_mib=13312))), 0)

    def test_every_check_of_a_run_names_the_tasks_own_limits(self):
        """The launcher's self-check, its post-run re-reads and its over-limit check compare the
        unit with unit_limits(peak_ram_mib), never the fixed 512 MiB."""
        digest = self.put(self.good())
        seen, assignment = [], dict(task="t", limits=dict(peak_ram_mib=13312, scratch_mib=1, output_mib=1))
        want = slot.unit_limits(13312)
        with self.quiet(), patch.object(slot, "refuse_unless_confined") as refuse, \
                patch.object(slot, "watch_faults", side_effect=lambda fds, pids, limits=None: seen.append(limits) or []), \
                patch("sys.stderr", io.StringIO()), self.assertRaises(SystemExit):
            slot.bundle_slot(self.argv(digest, assignment))
        refuse.assert_called_once_with(UNIT, want, False)
        self.assertEqual(seen, [want])               # The re-read after the run.
        self.assertNotEqual(want, slot.LIMITS)

    def test_static_only_drops_the_interpreter_rule(self):
        self.assertEqual(self.child_order(assignment=dict(task="t", limits=dict(peak_ram_mib=448), static_only=True)), 0)

    def test_only_a_literal_true_drops_the_interpreter_rule(self):
        self.assertEqual(self.child_order(assignment=dict(task="t", limits=dict(peak_ram_mib=448), static_only="yes")), 0)

    def stage_task(self, source):
        """Replace the staged runner's x86_task.py; the argv's code hash follows it."""
        self.files["x86_task.py"] = source
        (self.stage / "x86_task.py").write_bytes(source)
        self.code = hashlib.sha256(b"".join(self.files[n] for n in slot.CODE)).hexdigest()

    def live_unit(self):
        """The unit's cgroup.procs as this process and its live descendants, kill_unit left real."""
        stack = contextlib.ExitStack()
        for p in (patch.object(slot, "abi", return_value=8), patch.object(slot, "refuse_unless_confined"),
                  patch.object(slot, "open_watch", side_effect=lambda c: {"cgroup.procs": self.null()}),
                  patch.object(slot, "watch_faults", return_value=[]), patch.object(slot, "close_watch"),
                  patch.object(slot, "own_cgroup", return_value="/x"),
                  patch.object(slot, "unit_pids", side_effect=lambda fds: [os.getpid(), *descendants(os.getpid())]),
                  patch.object(slot, "landlock", return_value=8), patch.object(slot, "landlocked", return_value=[]),
                  patch.object(slot, "POLL_SECONDS", .05), patch("sys.stderr", io.StringIO())):
            stack.enter_context(p)
        return stack

    def test_a_run_past_its_disk_limit_is_killed_and_its_scratch_removed(self):
        # 3 MiB written against scratch_mib 1 + output_mib 1; the task never stops on its own.
        self.stage_task(b"import os, time\n"
                        b"def run(spec, bundle, work, slot, procs):\n"
                        b"    with open(os.path.join(work, 'fill'), 'wb') as fp:\n"
                        b"        fp.write(b'x' * (3 << 20))\n"
                        b"        fp.flush()\n"
                        b"        os.fsync(fp.fileno())\n"
                        b"    time.sleep(30)\n")
        digest = self.put(self.good())
        start = time.monotonic()
        log = io.StringIO()
        with self.live_unit(), patch("sys.stderr", log), self.assertRaises(SystemExit) as stop:
            slot.bundle_slot(self.argv(digest))
        self.assertEqual(stop.exception.code, slot.SCRATCH_EXCEEDED)
        self.assertLess(time.monotonic() - start, 10)
        message = log.getvalue()
        self.assertRegex(message, r"\(\d+ bytes used, limit 2097152 bytes\)")   # The measured value, not "exceeded".
        self.assertGreater(int(re.search(r"\((\d+) bytes used", message).group(1)), 2097152)
        self.assertEqual(descendants(os.getpid()), set())
        self.assertEqual(list(self.scratch.iterdir()), [])
        self.assertIsNotNone(slot.lock("slot-0"))

    def test_sigterm_empties_the_unit_and_removes_the_scratch(self):
        self.stage_task(b"import os, time\n"
                        b"def run(spec, bundle, work, slot, procs):\n"
                        b"    if os.fork() == 0:\n"
                        b"        os.setsid()\n"
                        b"        time.sleep(30)\n"
                        b"    open(os.path.join(work, 'started'), 'w').close()\n"
                        b"    time.sleep(30)\n")
        digest = self.put(self.good())
        before = signal.getsignal(signal.SIGTERM)
        self.addCleanup(signal.signal, signal.SIGTERM, before)

        def stop_when_started():
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline and not (self.scratch / "0" / "work" / "started").exists():
                time.sleep(.02)
            os.kill(os.getpid(), signal.SIGTERM)
        timer = threading.Thread(target=stop_when_started)
        timer.start()
        try:
            with self.live_unit(), self.assertRaises(SystemExit) as stop:
                slot.bundle_slot(self.argv(digest))
        finally:
            timer.join()
        self.assertEqual(stop.exception.code, 128 + signal.SIGTERM)
        self.assertEqual(descendants(os.getpid()), set())
        self.assertEqual(list(self.scratch.iterdir()), [])
        self.assertIsNotNone(slot.lock("slot-0"))

    def test_survivors_are_checked_before_the_unit_is_emptied(self):
        # A survivor at the end of a run is a refusal (71): the check must see it before the
        # cleanup kill removes it. The kill still runs, so the scratch is removed anyway.
        digest = self.put(self.good())
        events = []
        with self.quiet(), patch.object(slot, "watch_faults", side_effect=lambda *a: events.append("watch") or []), \
                patch.object(slot, "kill_unit", side_effect=lambda w: events.append("kill") or True), \
                patch.object(slot, "remove_scratch", side_effect=lambda d: events.append("remove")), \
                patch("sys.stderr", io.StringIO()), self.assertRaises(SystemExit):
            slot.bundle_slot(self.argv(digest))
        self.assertEqual(events, ["watch", "kill", "remove"])
        slot.remove_scratch(str(self.scratch / "0"))

    def test_the_over_limit_probe_gets_the_units_current_members(self):
        digest = self.put(self.good())
        seen = []

        def measure(work, pids, members=None):
            seen.append(members)
            return 1 << 40, "x"
        with self.quiet(), patch.object(slot, "scratch_measure", measure), \
                patch.object(slot, "supervise", side_effect=lambda child, handle, over=None: over() and (_ for _ in ()).throw(slot.OverLimit())), \
                patch.object(slot, "watch_faults", return_value=[]), patch.object(slot, "kill_unit", return_value=True), \
                patch("sys.stderr", io.StringIO()) as err, self.assertRaises(SystemExit):
            slot.bundle_slot(self.argv(digest))
        self.assertTrue(callable(seen[0]))
        self.assertIn("limit", err.getvalue())
        self.assertIn("; x)", err.getvalue())

    def test_an_over_limit_run_is_checked_before_it_is_killed(self):
        # R2: checked first, so a process put in the unit from outside is still there to report;
        # the check passes the run's own processes (pids None: descendants of the launcher).
        digest = self.put(self.good())
        events = []
        with self.quiet(), patch.object(slot, "supervise", side_effect=slot.OverLimit()), \
                patch.object(slot, "watch_faults", side_effect=lambda w, pids, limits=None: events.append(("watch", pids)) or []), \
                patch.object(slot, "kill_unit", side_effect=lambda w: events.append("kill") or True), \
                patch("sys.stderr", io.StringIO()), self.assertRaises(SystemExit) as stop:
            slot.bundle_slot(self.argv(digest))
        self.assertEqual(stop.exception.code, slot.SCRATCH_EXCEEDED)
        self.assertEqual(events, [("watch", None), "kill", ("watch", [os.getpid()]), "kill"])
        self.assertEqual(list(self.scratch.iterdir()), [])

    @staticmethod
    def real_watch():
        """Undo quiet()'s stubs of the watch descriptors and their check."""
        stack = contextlib.ExitStack()
        for name in ("open_watch", "watch_faults", "close_watch"):
            stack.enter_context(patch.object(slot, name, REAL_WATCH[name]))
        return stack

    def test_a_foreign_process_in_an_over_limit_unit_refuses(self):
        # The real watch_faults on a unit listing this launcher, a live descendant and a process
        # that is not its descendant (its parent): refused (71), not just scratch (73), and the
        # fault is the pre-kill one: by the post-kill check the unit holds the launcher only.
        digest = self.put(self.good())
        area = tempfile.TemporaryDirectory()
        self.addCleanup(area.cleanup)
        folder = Path(area.name)
        for name, value in slot.LIMITS.items():
            (folder / name).write_text(value + "\n")
        child = subprocess.Popen(["/usr/bin/sleep", "30"])
        self.addCleanup(child.wait)
        self.addCleanup(child.kill)
        (folder / "cgroup.procs").write_text("%d\n%d\n%d\n" % (os.getpid(), child.pid, os.getppid()))
        killed = []

        def kill(fds):
            killed.append(1)
            (folder / "cgroup.procs").write_text("%d\n" % os.getpid())
            return True
        with self.quiet(), self.real_watch(), patch.object(slot, "supervise", side_effect=slot.OverLimit()), \
                patch.object(slot, "own_cgroup", return_value=str(folder)), \
                patch.object(slot, "kill_unit", side_effect=kill), \
                patch("sys.stderr", io.StringIO()) as err, self.assertRaises(SystemExit) as stop:
            slot.bundle_slot(self.argv(digest))
        self.assertEqual(stop.exception.code, slot.REFUSED)
        self.assertIn("cgroup.procs", err.getvalue())
        self.assertTrue(killed)
        (folder / "cgroup.procs").write_text("%d\n%d\n" % (os.getpid(), child.pid))   # Descendants only.
        killed.clear()
        with self.quiet(), self.real_watch(), patch.object(slot, "supervise", side_effect=slot.OverLimit()), \
                patch.object(slot, "own_cgroup", return_value=str(folder)), \
                patch.object(slot, "kill_unit", side_effect=kill), \
                patch("sys.stderr", io.StringIO()), self.assertRaises(SystemExit) as stop:
            slot.bundle_slot(self.argv(digest))
        self.assertEqual(stop.exception.code, slot.SCRATCH_EXCEEDED)

    def test_an_assignment_without_disk_limits_refuses_before_a_slot(self):
        digest = self.put(self.good())
        for assignment in (dict(task="t"), dict(task="t", limits=dict(scratch_mib=1)),
                           dict(task="t", limits=dict(scratch_mib="x", output_mib=1)),
                           dict(task="t", limits=dict(scratch_mib=1, output_mib=1))):   # No peak_ram_mib.
            with self.subTest(assignment=assignment), self.quiet(), \
                    patch.object(slot, "claim", side_effect=AssertionError("claimed")), \
                    patch("sys.stderr", io.StringIO()), self.assertRaises(SystemExit) as stop:
                slot.bundle_slot(self.argv(digest, assignment))
            self.assertEqual(stop.exception.code, 70)

    def test_supervise_polls_and_leaves_an_over_limit_child_to_the_caller(self):
        calls = []
        with patch.object(slot, "POLL_SECONDS", .01):
            handle = open(os.devnull)
            self.addCleanup(handle.close)
            with self.assertRaises(slot.OverLimit):
                slot.supervise(lambda: time.sleep(30), handle, over=lambda: calls.append(1) or len(calls) > 2)
        self.assertEqual(len(calls), 3)
        child = next(iter(descendants(os.getpid())))
        self.assertTrue(alive(child))
        os.kill(child, signal.SIGKILL)
        os.waitpid(child, 0)
        handle2 = open(os.devnull)
        self.addCleanup(handle2.close)
        with patch.object(slot, "POLL_SECONDS", .01):   # A child that ends under the limit.
            self.assertEqual(slot.supervise(lambda: None, handle2, over=lambda: False), 0)

    def test_kill_unit_spares_the_launcher_and_reports_what_it_could_not_kill(self):
        with patch.object(slot, "unit_pids", return_value=[os.getpid()]), \
                patch.object(slot.os, "kill", side_effect=AssertionError("killed")):
            self.assertTrue(slot.kill_unit({}))
        with patch.object(slot, "unit_pids", return_value=[os.getpid(), 2 ** 22 + 7]), \
                patch.object(slot, "KILL_ROUNDS", 3), patch.object(slot, "KILL_PAUSE", 0):
            self.assertFalse(slot.kill_unit({}))

    def sleeper(self):
        child = subprocess.Popen(["/usr/bin/sleep", "30"])
        self.addCleanup(child.wait)
        self.addCleanup(lambda: alive(child.pid) and child.kill())
        return child

    def test_kill_unit_kills_through_a_pidfd_rechecked_after_the_open(self):
        # R3: open, re-read cgroup.procs, then signal the pidfd; never kill(2) by pid.
        child, me, events = self.sleeper(), os.getpid(), []
        real_open, real_send = os.pidfd_open, signal.pidfd_send_signal

        def pids(fds):
            events.append("read")
            return [me] + [p for p in descendants(me) if alive(p)]
        before = len(os.listdir("/proc/self/fd"))
        with patch.object(slot, "unit_pids", side_effect=pids), \
                patch.object(slot.os, "kill", side_effect=AssertionError("kill by pid")), \
                patch.object(slot.os, "pidfd_open", side_effect=lambda pid: events.append("open") or real_open(pid)), \
                patch.object(slot.signal, "pidfd_send_signal",
                             side_effect=lambda fd, sig: events.append("send") or real_send(fd, sig)):
            self.assertTrue(slot.kill_unit({}))
        self.assertEqual(events[:4], ["read", "open", "read", "send"])
        self.assertFalse(alive(child.pid))   # Killed, and reaped by kill_unit itself.
        self.assertEqual(len(os.listdir("/proc/self/fd")), before)   # Every pidfd closed.

    def test_kill_unit_spares_a_pid_that_left_the_unit_before_the_recheck(self):
        child, me = self.sleeper(), os.getpid()
        reads = iter([[me, child.pid], [me]])   # Listed, then gone by the re-read after the open.
        with patch.object(slot, "unit_pids", side_effect=lambda fds: next(reads, [me])):
            self.assertTrue(slot.kill_unit({}))
        self.assertTrue(alive(child.pid))

    def test_a_reused_pid_is_not_signalled(self):
        # The pidfd names the process that held the pid when it was opened. Stand in for reuse
        # with a pidfd on a process that has since exited, returned for a live process's pid that
        # stays listed: the signal fails with ESRCH and the live process is untouched.
        victim, me = self.sleeper(), os.getpid()
        gone = subprocess.Popen(["/usr/bin/true"])
        stale = os.pidfd_open(gone.pid)
        self.addCleanup(os.close, stale)
        gone.wait()
        with patch.object(slot, "unit_pids", return_value=[me, victim.pid]), \
                patch.object(slot.os, "pidfd_open", side_effect=lambda pid: os.dup(stale)):
            slot.kill_members({}, [victim.pid])
        self.assertTrue(alive(victim.pid))

    @unittest.skipUnless(slot.abi() >= slot.MIN_ABI, "needs Landlock ABI 6 on this kernel")
    def test_real_landlock_refuses_the_launcher_files_and_writes_outside_work(self):
        digest = self.put(self.good())
        (self.stage / "x86_task.py").write_bytes(self.files["x86_task.py"])
        scratch = slot.fresh("0", slot.lock("slot-0"))
        slot.copy_bundle(digest, slot.staged_bundle(digest), os.path.join(scratch, "bundle"))

        class Task:
            @staticmethod
            def run(spec, bundle, work, index, procs):
                denied = []
                for action in (lambda: open(os.path.join(slot.STAGE, "x86_task.py"), "rb"),
                               lambda: open(os.path.join(slot.STAGE, "planted"), "wb"),
                               lambda: open(os.path.join(bundle, "planted"), "wb"),
                               lambda: open(os.path.join(scratch, "planted"), "wb"),
                               lambda: open("/etc/passwd", "rb")):
                    try:
                        action().close()
                    except PermissionError:
                        denied.append(True)
                os.makedirs(os.path.join(work, "attempt"))
                open(os.path.join(work, "attempt", "ok"), "w").close()
                raise SystemExit(0 if len(denied) == 5 else 3)
        with patch.object(slot, "open_watch", return_value={"cgroup.procs": os.open(os.devnull, os.O_RDONLY)}), \
                patch.object(slot, "watch_faults", return_value=[]), \
                patch.object(slot, "close_watch"), patch.object(slot, "own_cgroup", return_value="/x"):
            handle = open(os.devnull)
            try:
                self.assertEqual(slot.supervise(lambda: slot.run_bundle(scratch, dict(limits=dict(peak_ram_mib=448)), 0, Task), handle), 0)
            finally:
                slot.remove_scratch(scratch)


UNIT = "greybeard-x86-slot-gtest-munin-0-abc"
LIMITED = dict(task="t", limits=dict(peak_ram_mib=448, scratch_mib=1, output_mib=1))


def descendants(pid):
    """Every live descendant of pid, from /proc/PID/task/TID/children."""
    found, todo = set(), [pid]
    while todo:
        parent = todo.pop()
        for tasks in Path("/proc/%d/task" % parent).glob("*/children"):
            try:
                kids = {int(k) for k in tasks.read_text().split()}
            except OSError:
                continue
            todo += sorted(kids - found)
            found |= kids
    return found


def alive(pid):
    """True while pid exists and is not a zombie."""
    try:
        return Path("/proc/%d/stat" % pid).read_text().rsplit(")", 1)[1].split()[0] != "Z"
    except (OSError, IndexError):
        return False


REAL_SCOPE = x86_task.scope_signals   # Before any test patches it.
REAL_WATCH = dict(open_watch=slot.open_watch, watch_faults=slot.watch_faults, close_watch=slot.close_watch)


def user_scope():
    """True when this account can start a transient scope (a private cgroup) here."""
    try:
        return subprocess.run(["/usr/bin/systemd-run", "--user", "--scope", "--quiet", "--collect", "--",
                               "/usr/bin/true"], capture_output=True, timeout=20,
                              stdin=subprocess.DEVNULL).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def not_a_subreaper():
    x86_task.syscall(x86_task.SYS_PRCTL, x86_task.ctypes.c_int(x86_task.PR_SET_CHILD_SUBREAPER),
                     x86_task.ctypes.c_ulong(0), x86_task.ctypes.c_ulong(0), x86_task.ctypes.c_ulong(0),
                     x86_task.ctypes.c_ulong(0))


ORPHAN = ("import os, sys, time\n"
          "if os.fork() == 0:\n"
          "    os.setsid()\n"
          "    if os.fork() == 0:\n"
          "        open(os.environ['HOME'] + '/../pid', 'w').write(str(os.getpid()))\n"
          "        while True:\n"
          "            with open(os.environ['HOME'] + '/../attempt/grow', 'a') as fp:\n"
          "                fp.write('x')\n"
          "            time.sleep(0.01)\n"
          "    os._exit(0)\n"
          "while not os.path.exists(os.environ['HOME'] + '/../pid'):\n"
          "    time.sleep(0.01)\n"
          "time.sleep(float(sys.argv[1]) if len(sys.argv) > 1 else 0)\n")


class TaskRunner(unittest.TestCase):
    """x86_task.run() against a verified bundle, unconfined, with health fixed."""

    def setUp(self):
        area = tempfile.TemporaryDirectory()
        self.addCleanup(area.cleanup)
        self.root = Path(area.name)
        self.bundle, self.work = self.root / "bundle", self.root / "work"
        (self.bundle / "bin").mkdir(parents=True)
        self.work.mkdir()
        shutil.copyfile("/usr/bin/true", self.bundle / "bin/true")
        os.chmod(self.bundle / "bin/true", 0o500)
        (self.bundle / "task.py").write_text(
            "import json, os, sys\n"
            "assert __name__ == '__main__' and 'x86_task' not in globals()\n"
            "out = sys.argv[sys.argv.index('--out') + 1]\n"
            "os.makedirs(out, exist_ok=True)\n"
            "with open(os.path.join(out, 'r.json'), 'w') as fp:\n"
            "    json.dump(dict(argv=sys.argv, cwd=os.getcwd(), home=os.environ['HOME'],\n"
            "                   isolated=sys.flags.isolated), fp)\n"
            "print('ran')\n"
            "raise SystemExit(int(sys.argv[-1]))\n")
        (self.bundle / "slow.py").write_text("import time\ntime.sleep(30)\n")
        (self.bundle / "orphan.py").write_text(ORPHAN)
        (self.bundle / "marker.py").write_text("open('../work/attempt/ran', 'w').close()\n")
        self.boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        affinity = os.sched_getaffinity(0)
        self.addCleanup(os.sched_setaffinity, 0, affinity)
        self.out = []
        # The unit's cgroup.procs stands as the runner's live descendants (this test process is
        # the runner); the task process closes the descriptor, so any open one serves.
        self.procs = os.open(os.devnull, os.O_RDONLY)
        self.addCleanup(os.close, self.procs)
        self.scoped = []
        for p in (patch.object(x86_task, "health", side_effect=lambda: dict(SAMPLE, utc=time.time())),
                  patch.object(x86_task, "emit", self.out.append),
                  patch.object(x86_task, "members", side_effect=lambda procs: descendants(os.getpid())),
                  # Landlock scope needs ABI 6; the real call is tested where the kernel has it.
                  patch.object(x86_task, "scope_signals", side_effect=lambda work: self.scoped.append(os.getpid()))):
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(not_a_subreaper)

    def assignment(self, argv, **limits):
        base = dict(peak_ram_mib=448, scratch_mib=64, timeout_seconds=20, output_mib=1, min_available_mib=128)
        return dict(name="x86-munin.0", boot=self.boot, task="t1", key="k" * 32, argv=argv, exit_codes=[0],
                    limits=dict(base, **limits), bundle="b" * 64, tolerate_power=False)

    def receipt(self):
        z = zipfile.ZipFile(io.BytesIO(self.out[-1]))
        return z, json.loads(z.read("metrics.json"))

    def test_a_python_task_runs_in_process_at_the_bundle_root(self):
        argv = ["/usr/bin/python3", "-I", "task.py", "--out", "../work/attempt/records", "0"]
        x86_task.run(self.assignment(argv), str(self.bundle), str(self.work), 0, self.procs)
        z, row = self.receipt()
        self.assertNotIn("failure", row)
        self.assertEqual((row["exit"], row["arch"], row["name"], row["bundle"]), (0, "x86_64", "x86-munin.0", "b" * 64))
        self.assertEqual(z.read("attempt/exit"), b"0\n")
        self.assertEqual(z.read("attempt/runner.log"), b"ran\n")
        seen = json.loads(z.read("attempt/records/r.json"))
        self.assertEqual(seen["argv"], ["task.py", "--out", "../work/attempt/records", "0"])
        self.assertEqual(seen["cwd"], str(self.bundle))
        self.assertEqual(seen["home"], str(self.work / "scratch"))
        self.assertEqual(len(row["affinity"]), 1)
        self.assertGreaterEqual(len(row["samples"]), 2)

    def test_a_pinned_binary_runs_by_path(self):
        x86_task.run(self.assignment(["bin/true"]), str(self.bundle), str(self.work), 0, self.procs)
        _, row = self.receipt()
        self.assertEqual((row.get("failure"), row["exit"]), (None, 0))
        self.assertGreaterEqual(row["polls"], 1)   # Even when it exits before the first check.

    def test_a_child_that_exits_before_the_leader_counts_toward_peak_rss(self):
        # Finding 7. The leader never waits for its child, so the child's RSS is not in the
        # leader's wait4 usage; the runner reaps it as subreaper and must count it. Run in a fresh
        # interpreter: this test process's address space and earlier children would mask it.
        mib = 160
        (self.bundle / "big_child.py").write_text(
            "import os, time\n"
            "if os.fork() == 0:\n"
            "    block = bytearray(%d << 20)\n"
            "    for i in range(0, len(block), 4096):\n"
            "        block[i] = 1\n"
            "    os._exit(0)\n"
            "time.sleep(0.5)\n" % mib)
        program = (
            "import io, json, os, sys, time, zipfile\n"
            "from pathlib import Path\n"
            "sys.path.insert(0, sys.argv[1])\n"
            "import x86_task\n"
            "def descendants(pid):\n"
            "    found, todo = set(), [pid]\n"
            "    while todo:\n"
            "        for f in Path('/proc/%%d/task' %% todo.pop()).glob('*/children'):\n"
            "            try:\n"
            "                kids = {int(k) for k in f.read_text().split()} - found\n"
            "            except OSError:\n"
            "                continue\n"
            "            todo += sorted(kids)\n"
            "            found |= kids\n"
            "    return found\n"
            "out = []\n"
            "x86_task.health = lambda: dict(utc=time.time(), temp=None, available=8 << 20, load=0.0)\n"
            "x86_task.emit = out.append\n"
            "x86_task.members = lambda procs: descendants(os.getpid())\n"
            "x86_task.scope_signals = lambda work: None\n"
            "rows = []\n"
            "for peak in (448, %d):\n"
            "    spec = json.loads(sys.argv[4])\n"
            "    spec['limits']['peak_ram_mib'] = peak\n"
            "    work = os.path.join(sys.argv[3], str(peak))\n"
            "    os.mkdir(work)\n"
            "    try:\n"
            "        x86_task.run(spec, sys.argv[2], work, 0, os.open(os.devnull, os.O_RDONLY))\n"
            "    except SystemExit:\n"
            "        pass\n"
            "    row = json.loads(zipfile.ZipFile(io.BytesIO(out[-1])).read('metrics.json'))\n"
            "    rows.append(dict(rss_kib=row.get('rss_kib'), reason=row.get('reason')))\n"
            "print(json.dumps(rows))\n" % (mib - 32))
        spec = self.assignment(["/usr/bin/python3", "-I", "big_child.py"])
        proc = subprocess.run([sys.executable, "-I", "-B", "-c", program, str(HERE), str(self.bundle),
                               str(self.work), json.dumps(spec)],
                              capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
        under, over = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertIsNone(under["reason"])
        self.assertGreaterEqual(under["rss_kib"], mib * 1024)
        self.assertEqual(over["reason"], "Resident memory")   # And the peak_ram_mib check sees it.

    def test_timeout_kills_and_fails(self):
        with self.assertRaises(SystemExit) as stop:
            x86_task.run(self.assignment(["/usr/bin/python3", "-I", "slow.py"], timeout_seconds=1),
                         str(self.bundle), str(self.work), 0, self.procs)
        self.assertEqual(stop.exception.code, 2)
        _, row = self.receipt()
        self.assertEqual(row["failure"], "ValueError")
        self.assertEqual(row["reason"], "Timeout")

    def test_undeclared_exit_fails(self):
        argv = ["/usr/bin/python3", "-I", "task.py", "--out", "../work/attempt/r", "3"]
        with self.assertRaises(SystemExit):
            x86_task.run(self.assignment(argv), str(self.bundle), str(self.work), 0, self.procs)
        _, row = self.receipt()
        self.assertEqual((row["exit"], row["reason"]), (3, "Exit status outside the declared codes"))

    def test_a_task_that_writes_its_own_runner_log_keeps_the_name_and_the_capture_moves(self):
        (self.bundle / "ownlog.py").write_text(
            "import os\n"
            "os.makedirs('../work/attempt', exist_ok=True)\n"
            "with open('../work/attempt/runner.log', 'w') as fp:\n"
            "    fp.write('task: bad argument\\n')\n"
            "print('captured')\n"
            "raise SystemExit(2)\n")
        with self.assertRaises(SystemExit):
            x86_task.run(self.assignment(["/usr/bin/python3", "-I", "ownlog.py"]), str(self.bundle),
                         str(self.work), 0, self.procs)
        z, row = self.receipt()
        names = z.namelist()
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual(z.read("attempt/runner.log"), b"task: bad argument\n")
        self.assertEqual(z.read("runner-capture.log"), b"captured\n")
        self.assertEqual((row["exit"], row["reason"]), (2, "Exit status outside the declared codes"))

    def test_a_task_that_fails_fast_with_one_error_line_has_a_single_log_and_the_real_reason(self):
        (self.bundle / "fast.py").write_text("import sys\nsys.stderr.write('usage: bad flag\\n')\nraise SystemExit(2)\n")
        with self.assertRaises(SystemExit):
            x86_task.run(self.assignment(["/usr/bin/python3", "-I", "fast.py"]), str(self.bundle),
                         str(self.work), 0, self.procs)
        z, row = self.receipt()
        names = z.namelist()
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual(z.read("attempt/runner.log"), b"usage: bad flag\n")
        self.assertNotIn("runner-capture.log", names)
        self.assertEqual((row["exit"], row["reason"]), (2, "Exit status outside the declared codes"))

    def test_commands_outside_the_bundle_refuse(self):
        for argv in (["/usr/bin/true"], ["../true"], ["/usr/bin/python3", "-I", "../x.py"],
                     ["/usr/bin/python3", "task.py"], ["/bin/sh", "-c", "true"]):
            with self.subTest(argv=argv):
                self.out.clear()
                shutil.rmtree(self.work)
                self.work.mkdir()
                with self.assertRaises(SystemExit):
                    x86_task.run(self.assignment(argv), str(self.bundle), str(self.work), 0, self.procs)
                self.assertIn(self.receipt()[1]["reason"], ("Binary", "Script"))

    def test_changed_boot_fails(self):
        spec = self.assignment(["bin/true"])
        spec["boot"] = "other"
        with self.assertRaises(SystemExit):
            x86_task.run(spec, str(self.bundle), str(self.work), 0, self.procs)
        self.assertEqual(self.receipt()[1]["reason"], "Boot changed")

    def orphan_pid(self):
        return int((self.work / "pid").read_text())

    def test_a_forked_setsid_orphan_is_killed_and_fails_the_attempt(self):
        # The review's PoC shape: the leader exits 0, its grandchild has left the session.
        with self.assertRaises(SystemExit) as stop:
            x86_task.run(self.assignment(["/usr/bin/python3", "-I", "orphan.py"]), str(self.bundle),
                         str(self.work), 0, self.procs)
        self.assertEqual(stop.exception.code, 2)            # An attempt failure, never REFUSED.
        _, row = self.receipt()
        self.assertEqual((row["exit"], row["reason"]), (0, "Task left processes running"))
        self.assertFalse(alive(self.orphan_pid()))
        self.assertEqual(descendants(os.getpid()), set())   # Reaped: not even a zombie is left.

    def test_a_timeout_kills_the_leader_and_every_orphan(self):
        start = time.monotonic()
        with self.assertRaises(SystemExit):
            x86_task.run(self.assignment(["/usr/bin/python3", "-I", "orphan.py", "30"], timeout_seconds=1),
                         str(self.bundle), str(self.work), 0, self.procs)
        self.assertEqual(self.receipt()[1]["reason"], "Timeout")
        self.assertLess(time.monotonic() - start, 10)        # The leader was killed, not waited for.
        self.assertFalse(alive(self.orphan_pid()))
        self.assertEqual(descendants(os.getpid()), set())

    def test_nothing_writes_to_work_once_the_receipt_is_packed(self):
        # 5/6: the orphan appends to attempt/grow every 10 ms. Packing and the launcher's cleanup
        # come after the sweep, so the file is fixed from the moment run() returns.
        with self.assertRaises(SystemExit):
            x86_task.run(self.assignment(["/usr/bin/python3", "-I", "orphan.py", "0.2"]), str(self.bundle),
                         str(self.work), 0, self.procs)
        z, _ = self.receipt()
        size = (self.work / "attempt" / "grow").stat().st_size
        time.sleep(0.2)
        self.assertEqual((self.work / "attempt" / "grow").stat().st_size, size)
        self.assertEqual(len(z.read("attempt/grow")), size)

    def test_sweep_spares_the_launcher_and_the_runner(self):
        keep = {os.getppid(), os.getpid()}
        with patch.object(x86_task, "members", side_effect=lambda procs: keep | descendants(os.getpid())), \
                patch.object(x86_task.os, "kill", side_effect=AssertionError("killed")):
            self.assertEqual(x86_task.sweep(self.procs, keep), 0)

    def test_a_sweep_that_cannot_empty_the_unit_raises(self):
        with patch.object(x86_task, "members", return_value={2 ** 22 + 7}), \
                patch.object(x86_task, "SWEEP_ROUNDS", 3), patch.object(x86_task, "SWEEP_PAUSE", 0):
            self.assertRaises(RuntimeError, x86_task.sweep, self.procs, set())

    def test_the_task_scopes_its_signals_before_any_bundle_code(self):
        x86_task.run(self.assignment(["/usr/bin/python3", "-I", "marker.py"]), str(self.bundle),
                     str(self.work), 0, self.procs)
        _, row = self.receipt()
        self.assertNotIn("failure", row)
        self.assertEqual(row["scope"], "signal")
        self.assertEqual(row["landlock_abi"], x86_task.landlock_abi())
        self.assertEqual(len(self.scoped), 0)   # Called in the task process, never in the runner.

    def test_without_the_scope_no_bundle_code_runs(self):
        def refuse(work):
            raise OSError(22, "landlock_restrict_self (scope)")
        with patch.object(x86_task, "scope_signals", side_effect=refuse), self.assertRaises(SystemExit):
            x86_task.run(self.assignment(["/usr/bin/python3", "-I", "marker.py"]), str(self.bundle),
                         str(self.work), 0, self.procs)
        _, row = self.receipt()
        self.assertEqual(row["reason"], "Signal scope")
        self.assertNotIn("scope", row)
        self.assertIn(b"landlock_restrict_self (scope)", self.receipt()[0].read("attempt/runner.log"))
        self.assertFalse((self.work / "attempt" / "ran").exists())

    def test_the_task_does_not_hold_the_process_list(self):
        (self.bundle / "fds.py").write_text(
            "import os, sys\nfd = int(sys.argv[1])\n"
            "try:\n    os.fstat(fd)\nexcept OSError:\n    raise SystemExit(0)\nraise SystemExit(9)\n")
        x86_task.run(self.assignment(["/usr/bin/python3", "-I", "fds.py", str(self.procs)]), str(self.bundle),
                     str(self.work), 0, self.procs)
        self.assertEqual(self.receipt()[1]["exit"], 0)

    @unittest.skipUnless(x86_task.landlock_abi() >= 6, "needs Landlock ABI 6 on this kernel")
    def test_real_scope_stops_the_task_signalling_its_runner(self):
        # A forked "runner" whose child scopes itself for real and then signals it: EPERM.
        pid = os.fork()
        if pid == 0:
            code = 1
            try:
                child = os.fork()
                if child == 0:
                    result = 4
                    try:
                        x86_task.syscall(x86_task.SYS_PRCTL, x86_task.ctypes.c_int(38), x86_task.ctypes.c_ulong(1),
                                         x86_task.ctypes.c_ulong(0), x86_task.ctypes.c_ulong(0),
                                         x86_task.ctypes.c_ulong(0))   # PR_SET_NO_NEW_PRIVS
                        REAL_SCOPE(str(self.work))
                        os.kill(os.getppid(), 0)
                        result = 3
                    except PermissionError:
                        result = 0
                    finally:
                        os._exit(result)
                code = os.waitstatus_to_exitcode(os.waitpid(child, 0)[1])
            finally:
                os._exit(code)
        self.assertEqual(os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]), 0)

    def test_the_scope_layer_handles_and_grants_refer_on_work_alone(self):
        # Recorded syscalls, nothing restricted: the layer's one rule is REFER on the work path.
        calls = []

        def record(number, *args):
            if number == x86_task.SYS_LANDLOCK_CREATE_RULESET and args[0] is not None and len(args) == 3 \
                    and args[2].value == 0:
                calls.append(("create", struct.unpack("=QQQ", args[0].raw)))
                return 99, 0
            if number == x86_task.SYS_LANDLOCK_ADD_RULE:
                access, fd = struct.unpack("=Qi", args[2].raw[:12])
                calls.append(("rule", access, os.readlink("/proc/self/fd/%d" % fd)))
                return 0, 0
            if number == x86_task.SYS_LANDLOCK_RESTRICT_SELF:
                calls.append(("restrict",))
                return 0, 0
            return 8, 0   # The ABI query.
        with patch.object(x86_task, "syscall", record), patch.object(x86_task.os, "close"):
            REAL_SCOPE(str(self.work))
        self.assertEqual(calls, [("create", (x86_task.FS_REFER, 0, x86_task.SCOPE_SIGNAL)),
                                 ("rule", x86_task.FS_REFER, str(self.work)), ("restrict",)])

    def test_the_scope_layer_needs_a_kernel_that_has_refer(self):
        with patch.object(x86_task, "landlock_abi", return_value=1), \
                patch.object(x86_task, "syscall", side_effect=AssertionError("restricted without REFER")), \
                self.assertRaises(OSError):
            REAL_SCOPE(str(self.work))

    @unittest.skipUnless(x86_task.landlock_abi() >= 6, "needs Landlock ABI 6 on this kernel")
    def test_real_nested_layers_let_work_reparent_and_nothing_else(self):
        # The slot's real ruleset, then the task's real scope layer, then renames and links: a
        # scope layer that handled no REFER made every one of these fail with EXDEV (PR #19).
        root = Path(tempfile.mkdtemp(dir=self.work.parent))
        self.addCleanup(shutil.rmtree, root, True)
        work, code, bundle = (root / name for name in ("work", "code", "bundle"))
        for d in (work / "attempt", work / "scratch", code, bundle, root / "outside"):
            d.mkdir(parents=True)
        for f in (work / "scratch" / "a", work / "scratch" / "b", bundle / "x", code / "y",
                  root / "outside" / "z"):
            f.write_text("1")
        (work / "scratch" / "tree").mkdir()
        (work / "scratch" / "tree" / "f").write_text("1")
        reader, writer = os.pipe()
        pid = os.fork()
        if pid == 0:
            code_out = 1
            try:
                os.close(reader)
                got = {}

                def attempt(label, call):
                    try:
                        call()
                        got[label] = 0
                    except OSError as err:
                        got[label] = err.errno
                os.chdir(work)
                slot.landlock(str(work), str(code), str(bundle), interpreter=False)
                REAL_SCOPE(str(work))
                attempt("rename", lambda: os.rename(work / "scratch" / "a", work / "attempt" / "a"))
                attempt("link", lambda: os.link(work / "scratch" / "b", work / "attempt" / "b"))
                attempt("directory", lambda: os.rename(work / "scratch" / "tree", work / "attempt" / "tree"))
                attempt("replace", lambda: os.replace(work / "attempt" / "tree" / "f", work / "attempt" / "f"))
                attempt("from bundle", lambda: os.rename(bundle / "x", work / "x"))
                attempt("from code", lambda: os.rename(code / "y", work / "y"))
                attempt("to code", lambda: os.rename(work / "attempt" / "a", code / "a"))
                attempt("to bundle", lambda: os.rename(work / "attempt" / "b", bundle / "b"))
                attempt("out", lambda: os.rename(work / "attempt" / "f", root / "f"))
                attempt("in", lambda: os.rename(root / "outside" / "z", work / "z"))
                attempt("link out", lambda: os.link(work / "attempt" / "f", root / "outside" / "f"))
                os.write(writer, json.dumps(got).encode())
                code_out = 0
            finally:
                os._exit(code_out)
        os.close(writer)
        raw = b""
        while chunk := os.read(reader, 4096):
            raw += chunk
        os.close(reader)
        self.assertEqual(os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]), 0)
        got = json.loads(raw)
        for label in ("rename", "link", "directory", "replace"):
            self.assertEqual(got[label], 0, label)
        for label in ("from bundle", "from code", "to code", "to bundle", "out", "in", "link out"):
            self.assertNotEqual(got[label], 0, label)
        self.assertTrue((work / "attempt" / "tree").is_dir() and (work / "attempt" / "f").is_file())
        self.assertTrue((bundle / "x").is_file() and (code / "y").is_file() and (root / "outside" / "z").is_file())
        self.assertFalse((root / "f").exists() or (root / "outside" / "f").exists())

    @unittest.skipUnless(user_scope(), "needs a systemd user manager for a private scope")
    def test_a_real_cgroup_is_emptied_of_a_setsid_orphan(self):
        # The PoC in a private cgroup: the runner reads the scope's own cgroup.procs, nothing
        # stubbed but health, the emitter and the signal scope (Landlock ABI 6 is not on every host).
        program = (
            "import io, json, os, sys, zipfile\n"
            "sys.path.insert(0, sys.argv[1])\n"
            "import x86_task\n"
            "spec = json.loads(sys.argv[4])\n"
            "cgroup = '/sys/fs/cgroup' + open('/proc/self/cgroup').read().strip().split(':', 2)[2]\n"
            "procs = os.open(cgroup + '/cgroup.procs', os.O_RDONLY | os.O_CLOEXEC)\n"
            "out = []\n"
            "x86_task.health = lambda: dict(utc=0, temp=None, available=8 << 20, load=0.0)\n"
            "x86_task.emit = out.append\n"
            "x86_task.scope_signals = lambda work: None\n"
            "try:\n"
            "    x86_task.run(spec, sys.argv[2], sys.argv[3], 0, procs)\n"
            "except SystemExit as stop:\n"
            "    code = stop.code\n"
            "row = json.loads(zipfile.ZipFile(io.BytesIO(out[-1])).read('metrics.json'))\n"
            "pid = int(open(os.path.join(sys.argv[3], 'pid')).read())\n"
            "print(json.dumps(dict(code=code, reason=row.get('reason'), orphan=os.path.exists('/proc/%d' % pid),\n"
            "                      left=sorted(x86_task.members(procs) - {os.getpid()}))))\n")
        spec = self.assignment(["/usr/bin/python3", "-I", "orphan.py"])
        proc = subprocess.run(["/usr/bin/systemd-run", "--user", "--scope", "--quiet", "--collect", "--",
                               sys.executable, "-I", "-B", "-c", program, str(HERE), str(self.bundle),
                               str(self.work), json.dumps(spec)],
                              capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
        seen = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertEqual(seen, dict(code=2, reason="Task left processes running", orphan=False, left=[]))

    def test_the_receipt_passes_the_controller_check(self):
        argv = ["/usr/bin/python3", "-I", "task.py", "--out", "../work/attempt/records", "0"]
        spec_row = self.assignment(argv)
        # Saga's kernel is at ABI 4; the slot refuses to start below 6, so a real receipt carries 6+.
        with patch.object(x86_task, "landlock_abi", return_value=6):
            x86_task.run(spec_row, str(self.bundle), str(self.work), 0, self.procs)
        _, row = self.receipt()
        spec = job.load(dump(x86_shaped()))
        spec["bundle"]["sha256"] = "b" * 64
        spec["smoke"]["task"] = "other"
        job.metrics(row, spec_row, spec)
        row["arch"] = "aarch64"
        self.assertRaises(ValueError, job.metrics, row, spec_row, spec)

    def test_the_controller_requires_landlock_abi_6_and_the_signal_scope(self):
        spec_row = self.assignment(["/usr/bin/python3", "-I", "task.py", "--out", "../work/attempt/records", "0"])
        with patch.object(x86_task, "landlock_abi", return_value=6):
            x86_task.run(spec_row, str(self.bundle), str(self.work), 0, self.procs)
        _, good = self.receipt()
        spec = job.load(dump(x86_shaped()))
        spec["bundle"]["sha256"] = "b" * 64
        spec["smoke"]["task"] = "other"
        job.metrics(dict(good, landlock_abi=7), spec_row, spec)    # Above the floor is fine.
        bad = [dict(good, landlock_abi=5), dict(good, landlock_abi=0), dict(good, landlock_abi=True),
               dict(good, landlock_abi="6"), dict(good, landlock_abi=6.0), dict(good, scope="none"),
               dict(good, scope=None)]
        bad += [{k: v for k, v in good.items() if k != drop} for drop in ("landlock_abi", "scope")]
        for row in bad:
            with self.subTest(row={k: row.get(k) for k in ("landlock_abi", "scope")}):
                with self.assertRaises(ValueError) as error:
                    job.metrics(row, spec_row, spec)
                self.assertIn("Landlock ABI or signal scope", str(error.exception))


class Contract(unittest.TestCase):
    def test_an_x86_manifest_is_accepted(self):
        spec = job.load(dump(x86_shaped()))
        self.assertEqual(job.arch(spec), job.X86)

    def test_arm64_and_x86_never_mix(self):
        for build, target in (("x86_64", "arm64"), ("arm64", "x86_64"), ("riscv64", "riscv64"), ("amd64", "amd64")):
            spec = x86_shaped()
            spec["build"]["architecture"], spec["target"]["architecture"] = build, target
            with self.subTest(build=build, target=target):
                self.assertRaises(ValueError, job.load, dump(spec))

    def test_x86_ceilings_and_the_unchanged_pi_limits(self):
        ceiling = job.X86_LIMITS
        for key, value in (("peak_ram_mib", ceiling["peak_ram_mib"][1]), ("timeout_seconds", 43200),
                           ("scratch_mib", ceiling["scratch_mib"][1])):
            spec = x86_shaped()
            spec["resources"][key] = value
            job.load(dump(spec))                       # Exactly the ceiling is fine.
            spec["resources"][key] = value + 1
            with self.subTest(key=key), self.assertRaises(ValueError) as error:
                job.load(dump(spec))
            self.assertIn("Resource limits", str(error.exception))
        spec = x86_shaped()
        spec["resources"].update(peak_ram_mib=512, timeout_seconds=1800)   # PR #19 as submitted.
        job.load(dump(spec))
        spec = issue1_shaped()
        self.assertEqual(spec["resources"]["timeout_seconds"], 3600)
        job.load(dump(spec))                           # The Pi limits are unchanged.
        spec["resources"]["timeout_seconds"] = 3601
        self.assertRaises(ValueError, job.load, dump(spec))

    def test_the_unit_is_sized_from_the_task(self):
        self.assertEqual(x86.MARGIN_MIB, slot.MARGIN_MIB)
        self.assertEqual(job.X86_HOST_RESERVE_KIB, x86.HOST_RESERVE_KIB)
        self.assertEqual(x86_task.HOST_RESERVE_KIB, x86.HOST_RESERVE_KIB)
        # The old fixed unit is the 448 MiB, 200 s task's unit, byte for byte.
        self.assertEqual(x86.confinement(dict(peak_ram_mib=448, timeout_seconds=200)), x86.CONFINEMENT)
        self.assertEqual(x86.confinement(None), x86.CONFINEMENT)
        big = x86.confinement(dict(peak_ram_mib=13312, timeout_seconds=21600))
        self.assertIn("MemoryMax=13376M", big)
        self.assertIn("RuntimeMaxSec=22032", big)
        self.assertEqual(set(big) ^ set(x86.CONFINEMENT), {"MemoryMax=13376M", "RuntimeMaxSec=22032",
                                                           "MemoryMax=512M", "RuntimeMaxSec=240"})
        self.assertEqual(len(big), len(x86.CONFINEMENT))
        self.assertEqual(slot.unit_limits(13312)["memory.max"], str(13376 << 20))
        self.assertEqual(slot.unit_limits(448), slot.LIMITS)
        self.assertEqual(slot.unit_limits(13312)["cpu.max"], slot.LIMITS["cpu.max"])
        with self.assertRaises(ValueError):
            x86.confinement(dict(peak_ram_mib=24577, timeout_seconds=1), 24576)
        x86.confinement(dict(peak_ram_mib=24576, timeout_seconds=1), 24576)

    def test_assignment_paths_per_architecture(self):
        pi = job.load(dump(issue1_shaped()))
        a = job.assignment("gb-a", pi["tasks"][0], pi, dict(boot="b"))
        self.assertIn("../attempt/records", a["argv"])
        self.assertNotIn("bundle", a)
        x = job.load(dump(x86_shaped()))
        b = job.assignment("x86-munin.0", x["tasks"][0], x, dict(boot="b"))
        self.assertIn("../work/attempt/records", b["argv"])
        self.assertEqual(b["bundle"], x["bundle"]["sha256"])

    def test_static_only_is_an_optional_x86_build_key(self):
        x = x86_shaped()
        b = job.assignment("x86-munin.0", job.load(dump(x))["tasks"][0], job.load(dump(x)), dict(boot="b"))
        self.assertNotIn("static_only", b)                  # Unset: the argv is unchanged.
        x["build"]["static_only"] = False
        spec = job.load(dump(x))
        self.assertNotIn("static_only", job.assignment("x86-munin.0", spec["tasks"][0], spec, dict(boot="b")))
        x["build"]["static_only"] = True
        spec = job.load(dump(x))
        self.assertIs(job.assignment("x86-munin.0", spec["tasks"][0], spec, dict(boot="b"))["static_only"], True)
        for bad in ("yes", 1, None):
            x["build"]["static_only"] = bad
            with self.subTest(bad=bad):
                self.assertRaises(ValueError, job.load, dump(x))
        pi = issue1_shaped()
        pi["build"]["static_only"] = True
        self.assertRaises(ValueError, job.load, dump(pi))

    def test_x86_samples(self):
        self.assertTrue(job.sample_ok(dict(temp=None, available=5 << 20), False, job.X86))
        self.assertTrue(job.sample_ok(dict(temp=50000, available=5 << 20), False, job.X86))
        self.assertFalse(job.sample_ok(dict(temp=90000, available=5 << 20), False, job.X86))
        self.assertFalse(job.sample_ok(dict(temp=None, available=1 << 20), False, job.X86))
        self.assertFalse(job.sample_ok(dict(temp=None, available=5 << 20), False))   # A Pi sample is not one.

    def test_temperature_limit_is_per_hardware_class(self):
        # One x86 source: x86_task.TEMP_LIMIT. general_job may not import it (PinsExcludeX86), so
        # its mirror is pinned here. Saga's package sensor reads about 86 °C under its own load.
        self.assertEqual((x86_task.TEMP_LIMIT, x86.TEMP_LIMIT, job.X86_TEMP_LIMIT), (90000,) * 3)
        self.assertEqual(job.PI_TEMP_LIMIT, 75000)
        for temp, ok in ((86000, True), (89999, True), (90000, False), (91000, False), (0, False)):
            with self.subTest(temp=temp):
                self.assertIs(job.sample_ok(dict(temp=temp, available=5 << 20), False, job.X86), ok)
                self.assertIs(x86_task.healthy(dict(temp=temp, available=5 << 20)), ok)
        pi = dict(flags="throttled=0x0", power=dict(uptime=1000.0), utc=0.0, temp=74000,
                  available=600000, swap=0, carrier=1)
        with patch.object(job, "power_ok", return_value=True):
            self.assertTrue(job.sample_ok(pi, False))
            self.assertFalse(job.sample_ok(dict(pi, temp=75000), False))
            self.assertFalse(job.sample_ok(dict(pi, temp=76000), False))   # The Pi class keeps 75 °C.


def bundle_zip(path, extra=()):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("bin/tool", TOOL)
        z.writestr("verify_task.py", "raise SystemExit(0)\n")
        z.writestr("conformance/run_line.py", "print('ok')\n")
        for name, blob in extra:
            z.writestr(name, blob)


class X86Staged(Staged):
    """An x86 workload registered and staged in a temporary pool, with an admitted x86 host."""

    def setUp(self):
        super().setUp()
        bundle_zip(self.bundle)
        spec = x86_shaped()
        spec["bundle"]["sha256"] = job.digest(self.bundle)
        self.spec = spec
        raw = dump(spec)
        (self.root / "workloads" / NAME / "job.yaml").write_bytes(raw)
        job.REGISTRY[NAME] = self.pin = hashlib.sha256(raw).hexdigest()
        job.stage(NAME, self.bundle)
        stage = self.root / "stage"
        stage.mkdir()
        for p in (patch.object(x86_hosts, "POOL", self.root), patch.object(manage, "POOL", self.root),
                  patch.object(x86_hosts, "command", side_effect=AssertionError("A test reached a real ssh to a host")),
                  patch.object(job, "STAGE", stage), patch.object(job, "sandbox", return_value=0),
                  patch.object(job, "preflight"), patch("subprocess.check_output", return_value="rev"),
                  patch.object(manage, "play", side_effect=AssertionError("Pi play for an x86 manifest"))):
            p.start()
            self.addCleanup(p.stop)
        job.staged_bundle.cache_clear()


class ControllerManifest(X86Staged):
    def test_canonical_sorted_with_modes(self):
        raw, digest, blobs = x86_general.manifest(self.bundle, self.spec["build"]["binaries"])
        data = json.loads(raw)
        self.assertEqual(raw, x86_general.canonical(data))
        self.assertEqual(x86_general.canonical(data), slot.canonical(data))
        self.assertEqual([f["path"] for f in data["files"]], sorted(blobs))
        modes = {f["path"]: f["mode"] for f in data["files"]}
        self.assertEqual(modes, {"bin/tool": 0o500, "conformance/run_line.py": 0o400, "verify_task.py": 0o400})
        self.assertEqual(digest, hashlib.sha256(raw).hexdigest())

    def test_refuses_what_the_launcher_refuses(self):
        for name in ("../escape", ".hidden", "a//b", "dir/"):
            with self.subTest(name=name):
                bad = self.root / "bad.zip"
                bundle_zip(bad, [(name, b"x")])
                self.assertRaises(ValueError, x86_general.manifest, bad, self.spec["build"]["binaries"])
        nested = self.root / "nested.zip"
        bundle_zip(nested, [("bin/tool/x", b"x")])
        self.assertRaises(ValueError, x86_general.manifest, nested, self.spec["build"]["binaries"])

    def test_extraction_is_what_the_launcher_verifies(self):
        digest = x86_general.extract(NAME)
        self.assertEqual(x86_general.extract(NAME), digest)          # Idempotent.
        staged = x86_general.staged()
        self.assertEqual([s["sha"] for s in staged], [digest])
        with patch.object(slot, "BUNDLES", str(x86_general.folder())):
            files = slot.staged_bundle(digest)
            dest = self.root / "copy"
            slot.copy_bundle(digest, files, str(dest))
            self.assertEqual((dest / "bin/tool").read_bytes(), TOOL)
            slot.remove_scratch(str(dest))

    def test_bundle_argv_carries_the_manifest_digest_and_assignment(self):
        argv = x86_general.bundle_argv(UNIT, "g" * 64, "d" * 64, 4, dict(task="t"))
        tail = argv[argv.index(x86.launcher()) + 1:]
        self.assertEqual(tail, ["bundle", UNIT, "g" * 64, x86.code_hash(), "d" * 64, "4", '{"task":"t"}'])
        self.assertEqual(argv[:len(x86.UNIT)], list(x86.UNIT))
        self.assertTrue(all("-p" + p in argv for p in x86.CONFINEMENT))
        self.assertTrue(slot.UNIT_NAME.fullmatch(x86_general.unit_name(self.root, "x86-munin.3")))


class FakeRoute:
    """A Route whose slots return receipts like x86_task's. Records every call."""

    def __init__(self, test, slots=("x86-munin.0", "x86-munin.1"), staged=True):
        self.test, self.slots, self.calls, self.staged = test, slots, [], staged

    def staged_anywhere(self):
        return self.staged

    def ready(self):
        return {s: dict(boot="boot-1", available=8 << 20) for s in self.slots}

    def audit(self, workers, tasks=None):
        self.calls.append(("audit", sorted(workers)))
        return {}, set(workers)

    # The packing interface general_job.wave uses: any slot, one task each, in name order.
    def fits(self):
        pass

    def recover(self, folder, plan):
        self.calls.append(("recover", sorted(plan)))

    def order(self, workers):
        return sorted(workers)

    def rank(self, task):
        return 0

    def admit(self, worker, task, chosen):
        return True

    def play(self, folder, plan):
        self.calls.append(("play", sorted(plan)))
        for worker, row in plan.items():
            metrics = dict(name=worker, boot=row["boot"], task=row["task"], key=row["key"], argv=row["argv"],
                           bundle=row["bundle"], arch="x86_64", exit=0, affinity=[0], rss_kib=1000, wall=2.0,
                           polls=3, output_bytes=10, tolerate_power=False, samples=[SAMPLE, SAMPLE],
                           landlock_abi=6, scope="signal")
            with zipfile.ZipFile(folder / (worker + ".zip"), "w") as z:
                z.writestr("attempt/exit", "0\n")
                z.writestr("metrics.json", json.dumps(metrics))
        return sorted(plan)

    def close(self):
        self.calls.append(("close",))

    # The lane interface (x86_lane): this route runs a batch to its end inside launch, as the old blocking
    # wave did, so a test sees a wave per step. Nothing is ever left running for a later poll.
    def launch(self, folder, plan):
        return {w: "receipt" for w in self.play(folder, plan)}

    def sync_reservations(self):
        pass

    memo = {}

    def due(self, unit):
        return False        # No batched session: each unit is polled by itself (poll).

    def discard(self, rec, unit):
        pass

    def run(self, rec, argv, **kw):
        return 1, b""       # A batched discard is not answered: discard() is used instead.

    def poll(self, rec, unit, started, limits):
        raise AssertionError("A scripted route has no unit to poll")

    def settle(self, folder, worker, rec, unit, rc, out, limit, row):
        self.calls.append(("settle", worker))
        (folder / (worker + ".zip")).write_bytes(out)
        return "receipt"


class Routing(X86Staged):
    def test_an_x86_request_runs_only_on_x86_slots_with_no_pi_ready(self):
        route = FakeRoute(self)
        key = spool.enqueue("policy", workload=NAME)["id"]
        with patch.object(x86_lane, "LaneRoute", return_value=route):
            for _ in range(10):
                spool.consume("policy", {}, lambda names: self.fail("Pi audit"), None)
                if spool.get(key)["status"] in spool.DONE:
                    break
        self.assertEqual(spool.get(key)["status"], "completed", spool.get(key).get("failure"))
        played = [c[1] for c in route.calls if c[0] == "play"]
        self.assertTrue(played and all(w.startswith("x86-") for ws in played for w in ws))
        result = json.loads((spool.path(key) / "result").read_bytes())
        self.assertEqual(result["accepted"], len(self.spec["tasks"]))
        plan = json.loads(sorted((self.root / "jobs").glob("*/wave-0000/plan"))[0].read_bytes())
        self.assertEqual(plan["arch"], job.X86)

    def test_an_x86_request_never_falls_back_to_pis(self):
        route = FakeRoute(self, slots=())
        key = spool.enqueue("policy", workload=NAME)["id"]
        pis = {n: ("ready", dict(boot="boot-" + n, available=800000)) for n in "abcdefgh"}
        with patch.object(x86_lane, "LaneRoute", return_value=route):
            for _ in range(3):
                spool.consume("policy", pis, lambda names: self.fail("Pi audit"), None)
        self.assertEqual(spool.get(key)["status"], "running")   # Waits for x86 slots.
        self.assertFalse([c for c in route.calls if c[0] == "play"])

    def test_a_bundle_staged_on_no_enabled_host_waits_and_says_why(self):
        # Superseded rule (2026-12-22, Tyr): this ended the request ("never a silent wait"). A registered bundle
        # that is not staged yet now makes the request wait, with the reason in its folder and the log, and
        # the lane stages it itself (x86_lane.stage_missing; test_x86_restage).
        route = FakeRoute(self, staged=False)
        key = spool.enqueue("policy", workload=NAME)["id"]
        with patch.object(x86_lane, "LaneRoute", return_value=route), \
                patch.object(x86_lane, "stage_missing", return_value={}):
            spool.consume("policy", {}, lambda names: self.fail("Pi audit"), None)
            spool.consume("policy", {}, lambda names: self.fail("Pi audit"), None)
        self.assertEqual(spool.get(key)["status"], "running")
        why = json.loads((self.root / "jobs" / (key + "-1") / "waiting").read_text())["reason"]
        self.assertIn("not staged", why)
        self.assertFalse([c for c in route.calls if c[0] in ("audit", "play")])
        self.assertIn(("close",), route.calls)

    def test_release_of_an_x86_request_touches_no_pi(self):
        folder = self.root / "jobs" / "req-1" / "wave-0000"
        folder.mkdir(parents=True)
        (folder / "plan").write_text(json.dumps(dict(job.options(folder.parent, "a", {"x86-munin.0": {}}, "b",
                                                                 target=job.X86))))
        self.assertEqual(job.release("req-1"), 0)

    def test_slot_refusals_cost_no_attempt(self):
        folder = self.root / "w"
        folder.mkdir()
        (folder / "slot-refused").write_text(json.dumps(["x86-munin.1"]))
        self.assertEqual(job.refused(folder), {"x86-munin.1"})

    def test_fingerprint_reads_the_x86_route_only_for_an_x86_manifest(self):
        first = job.fingerprint("policy", NAME)
        real = Path.read_bytes

        def edited(path):
            data = real(path)
            return data + b"#" if Path(path).name == "x86_slot.py" else data
        with patch.object(Path, "read_bytes", edited):
            self.assertNotEqual(job.fingerprint("policy", NAME), first)
        self.assertEqual(set(x86_general.PIN_FILES),
                         {"x86_general.py", "x86.py", "x86_hosts.py", "x86_slot.py", "x86_gate.py", "x86_task.py",
                          "x86_book.py", "x86_lane.py"})


class Dispatch(X86Staged):
    """x86_general.Route.play: one gated slot per assignment, outcomes classified."""

    def setUp(self):
        super().setUp()
        self.rec = x86_hosts.add("x86-munin", "munin.internal", "gbx86", "/k", 4, True,
                                 key="ssh-ed25519 " + __import__("base64").b64encode(
                                     b"\0\0\0\x0bssh-ed25519\0\0\0\x20" + b"k" * 32).decode())
        x86_general.extract(NAME)

    LIM = dict(peak_ram_mib=448, scratch_mib=64, timeout_seconds=200, output_mib=1, min_available_mib=128)

    def route(self, run, **kw):
        route = x86_general.Route(NAME, job.approved(NAME)[0], run=run, probe=lambda rec: {}, wait=0, **kw)
        route.hosts["x86-munin"] = (dict(self.rec, mem_budget_mib=24576, max_tasks=4), {})
        return route

    def test_outcomes(self):
        replies = {"0": (0, b"PK-receipt"), "1": (70, b""), "2": (2, b"PK-failed"), "3": OSError("ssh")}
        seen = []

        def run(rec, argv, timeout=60, token=None, **kw):
            if argv[:2] == ["/usr/bin/systemctl", "--user"]:
                seen.append(("stop", argv[-1]))
                return 0, b""
            seen.append((argv, token))
            reply = replies[json.loads(argv[-1])["slot"]]
            if isinstance(reply, Exception):
                raise reply
            return reply
        folder = self.root / "wave"
        folder.mkdir()
        plan = {f"x86-munin.{i}": dict(slot=str(i), limits=self.LIM) for i in range(4)}
        got = self.route(run).play(folder, plan)
        self.assertEqual(got, ["x86-munin.0", "x86-munin.2"])
        self.assertEqual(json.loads((folder / "slot-refused").read_text()), ["x86-munin.1"])
        self.assertEqual(json.loads((folder / "slot-outcomes").read_text())["x86-munin.3"], "lost")
        self.assertEqual(len([s for s in seen if s[0] == "stop"]), 1)    # The lost unit is stopped.
        self.assertFalse(x86.fault_path("x86-munin").exists())
        self.assertEqual((folder / "x86-munin.0.zip").read_bytes(), b"PK-receipt")
        digest = x86_general.bundle_digest(NAME, job.approved(NAME)[0])
        for argv, token in (s for s in seen if s[0] != "stop"):
            self.assertIsNotNone(token)                                  # Every slot behind the gate.
            self.assertEqual(argv[argv.index("bundle") + 4], digest)

    def test_a_confinement_or_gate_refusal_holds_the_host(self):
        for status in (x86.REFUSED, x86.GATED):
            with self.subTest(status=status):
                x86.clear("x86-munin")
                folder = self.root / ("wave-%d" % status)
                folder.mkdir()
                with patch("sys.stderr", io.StringIO()):
                    got = self.route(lambda rec, argv, timeout=60, token=None, **kw: (status, b"[]")).play(
                        folder, {"x86-munin.0": dict(limits=self.LIM), "x86-munin.1": dict(limits=self.LIM)})
                self.assertEqual(got, [])
                self.assertEqual(json.loads((folder / "slot-refused").read_text()), ["x86-munin.0", "x86-munin.1"])
                self.assertTrue(x86.fault_path("x86-munin").exists())

    def test_a_run_killed_over_its_disk_limit_costs_an_attempt(self):
        folder = self.root / "wave"
        folder.mkdir()
        got = self.route(lambda rec, argv, timeout=60, token=None, **kw: (x86_general.SCRATCH_EXCEEDED, b"")).play(
            folder, {"x86-munin.0": dict(limits=self.LIM)})
        self.assertEqual(got, [])
        self.assertEqual(json.loads((folder / "slot-outcomes").read_text()), {"x86-munin.0": "scratch"})
        self.assertEqual(json.loads((folder / "slot-refused").read_text()), [])   # Not free, not a hold.
        self.assertFalse(x86.fault_path("x86-munin").exists())
        self.assertEqual(x86_general.SCRATCH_EXCEEDED, slot.SCRATCH_EXCEEDED)

    def test_staged_anywhere_reads_enabled_hosts_only(self):
        route = self.route(lambda *a, **k: (0, b""))
        self.assertFalse(route.staged_anywhere())
        x86.atomic(x86.base() / "managed" / "x86-munin.json", json.dumps(dict(bundles=[route.digest])))
        self.assertTrue(route.staged_anywhere())
        with patch.object(x86_hosts, "enabled", return_value=[]):
            self.assertFalse(route.staged_anywhere())

    def test_ready_needs_the_bundle_in_the_role_receipt(self):
        route = self.route(lambda *a, **k: (0, b""))
        member = ("ready", self.rec, dict(boot="boot-1", available=20 << 20, kib=32 << 20, cpus=8,
                   scratch_kib=100 << 20, scratch_total_kib=200 << 20), {})
        with patch.object(x86, "state", return_value={"x86-munin": member}):
            self.assertEqual(route.ready(), {})
            x86.atomic(x86.base() / "managed" / "x86-munin.json", json.dumps(dict(bundles=[route.digest])))
            # A host offers max_tasks slots (CPUs less 2 = 6), not the record's slot cap of 4.
            self.assertEqual(sorted(route.ready()), [f"x86-munin.{i}" for i in range(6)])


class SoakOnCodeChange(X86Staged):
    """A general soak pass survives a change to general_job.CODE or to the x86 route: only the
    running ticket fails ("reviewed build changed") and the entry continues with a fresh pass."""

    def test_x86_soak_continues_after_a_code_change(self):
        route = FakeRoute(self)
        with patch.object(x86_lane, "LaneRoute", return_value=route):
            primary = spool.enqueue("policy", workload=NAME)["id"]
            for _ in range(10):
                spool.consume("policy", {}, None, None)
            self.assertEqual(spool.get(primary)["status"], "completed")
            (self.root / "soaks.json").write_text(json.dumps(dict(soaks=[dict(
                workload=NAME, manifest=self.pin, priority=1, issue=19, stop="until-removed")])))
            spool.consume("policy", {}, None, None)
            first = next(k for k in spool.ids() if spool.get(k).get("soak"))
            self.assertEqual(spool.get(first)["status"], "running")
            with patch.object(x86_general, "PIN_FILES", x86_general.PIN_FILES + ("test_x86_bundle.py",)):
                spool.consume("policy", {}, None, None)
                self.assertEqual(spool.get(first)["failure"], "reviewed build changed")
                self.assertIsNotNone(spool.soak_due("policy"))
                spool.consume("policy", {}, None, None)
            second = [k for k in spool.ids() if spool.get(k).get("soak") and k != first]
            self.assertEqual(len(second), 1)
            self.assertEqual(spool.get(second[0])["soak_pass"], 2)
            self.assertEqual(spool.get(primary)["status"], "completed")


if __name__ == "__main__":
    unittest.main()


class ScratchMeasure(unittest.TestCase):
    """x86_slot.scratch_used(): what the launcher parent counts against scratch_mib + output_mib."""

    def setUp(self):
        area = tempfile.TemporaryDirectory()
        self.addCleanup(area.cleanup)
        self.work = Path(area.name)

    def fill(self, path, size):
        with open(path, "wb") as fp:
            fp.write(b"x" * size)
            fp.flush()
            os.fsync(fp.fileno())

    def test_counts_allocated_blocks_once_per_inode(self):
        self.fill(self.work / "a", 1 << 20)
        (self.work / "d").mkdir()
        os.link(self.work / "a", self.work / "d" / "b")
        used = slot.scratch_used(str(self.work), [])
        self.assertGreaterEqual(used, 1 << 20)
        self.assertLess(used, 2 << 20)

    def test_a_sparse_file_counts_its_blocks_not_its_size(self):
        with open(self.work / "s", "wb") as fp:
            fp.truncate(64 << 20)
        self.assertLess(slot.scratch_used(str(self.work), []), 1 << 20)

    def test_counts_a_deleted_file_still_held_open(self):
        path = self.work / "gone"
        self.fill(path, 1 << 20)
        fd = os.open(path, os.O_RDONLY)
        self.addCleanup(os.close, fd)
        path.unlink()
        self.assertLess(slot.scratch_used(str(self.work), []), 1 << 20)
        self.assertGreaterEqual(slot.scratch_used(str(self.work), [os.getpid()]), 1 << 20)

    def test_too_many_entries_counts_as_unbounded(self):
        for i in range(5):
            (self.work / str(i)).touch()
        with patch.object(slot, "SCRATCH_ENTRIES_MAX", 4):
            self.assertEqual(slot.scratch_used(str(self.work), []), float("inf"))
        with patch.object(slot, "SCRATCH_ENTRIES_MAX", 5):
            self.assertLess(slot.scratch_used(str(self.work), []), float("inf"))

    def test_a_process_that_hides_its_descriptors_counts_as_unbounded(self):
        # PR_SET_DUMPABLE 0 makes /proc/PID/fd and maps unreadable to the launcher (measured).
        ready_r, ready_w = os.pipe()
        pid = os.fork()
        if pid == 0:
            x86_task.syscall(x86_task.SYS_PRCTL, x86_task.ctypes.c_int(4), x86_task.ctypes.c_ulong(0),
                             x86_task.ctypes.c_ulong(0), x86_task.ctypes.c_ulong(0), x86_task.ctypes.c_ulong(0))
            os.write(ready_w, b"1")
            time.sleep(30)
            os._exit(0)
        self.addCleanup(lambda: (os.kill(pid, signal.SIGKILL), os.waitpid(pid, 0)))
        os.close(ready_w)
        os.read(ready_r, 1)
        os.close(ready_r)
        self.assertEqual(slot.scratch_used(str(self.work), [pid]), float("inf"))

    def test_a_mapped_deleted_file_counts_as_unbounded(self):
        import mmap
        path = self.work / "mapped"
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
        os.ftruncate(fd, 4096)
        mapping = mmap.mmap(fd, 4096)
        os.close(fd)
        self.addCleanup(mapping.close)
        self.assertLess(slot.scratch_used(str(self.work), [os.getpid()]), float("inf"))
        path.unlink()
        self.assertEqual(slot.scratch_used(str(self.work), [os.getpid()]), float("inf"))

    def denied(self, pid):
        """os.listdir of /proc/PID/fd raises PermissionError for this pid only."""
        real = os.listdir

        def listing(path):
            if path == "/proc/%d/fd" % pid:
                raise PermissionError(13, "denied")
            return real(path)
        return patch.object(slot.os, "listdir", listing)

    def zombie(self):
        pid = os.fork()
        if pid == 0:
            os._exit(0)
        for _ in range(200):
            with open("/proc/%d/stat" % pid) as fp:
                if fp.read().rpartition(")")[2].split()[0] == "Z":
                    break
            time.sleep(0.01)
        self.addCleanup(lambda: os.waitpid(pid, 0))
        return pid

    def test_exited_reads_the_state_letter_after_the_command_name(self):
        real = open

        def stat(state):
            def opening(path, *args, **kw):
                if path == "/proc/4242/stat":
                    return io.StringIO("4242 (a) b) %s 1 1 1 0 -1 4194304 0\n" % state)
                return real(path, *args, **kw)
            return opening
        for state, expected in (("Z", True), ("X", True), ("S", False), ("R", False), ("D", False)):
            with patch("builtins.open", stat(state)):
                self.assertEqual(slot.exited(4242), expected, state)

    def proc(self, files, tasks):
        """Fixture /proc: files {path: stat text}, tasks {pid: [tids]}."""
        real_open, real_list = open, os.listdir

        def opening(path, *args, **kw):
            if path in files:
                return io.StringIO(files[path])
            return real_open(path, *args, **kw)

        def listing(path):
            for pid, tids in tasks.items():
                if path == "/proc/%d/task" % pid:
                    return [str(t) for t in tids]
            return real_list(path)
        stack = contextlib.ExitStack()
        stack.enter_context(patch("builtins.open", opening))
        stack.enter_context(patch.object(slot.os, "listdir", listing))
        return stack

    @staticmethod
    def stat(pid, state, flags=4194304):
        return "%d (a) b) %s 1 1 1 0 -1 %d 0\n" % (pid, state, flags)

    def test_a_process_in_do_exit_is_skipped_though_its_state_still_reads_running(self):
        files = {"/proc/4242/stat": self.stat(4242, "R", 4194304 | 0x4)}      # The kernel's PF_EXITING.
        with self.proc(files, {4242: [4242]}):
            self.assertTrue(slot.exited(4242))
            self.assertTrue(slot.exited(4242, lambda: [4242]))           # Still listed by the cgroup (6.14).
        files = {"/proc/4242/stat": self.stat(4242, "R")}
        with self.proc(files, {4242: [4242]}):
            self.assertFalse(slot.exited(4242, lambda: [4242]))          # Running and not leaving.

    def test_an_unparsable_stat_counts_as_gone(self):
        files = {"/proc/4242/stat": "4242 (a) S 1 1 1 0 -1 notanumber 0\n"}
        with self.proc(files, {}):
            self.assertTrue(slot.exited(4242))

    def test_an_exited_leader_with_a_running_thread_is_not_skipped(self):
        files = {"/proc/4242/stat": self.stat(4242, "Z"),
                 "/proc/4242/task/4242/stat": self.stat(4242, "Z"),
                 "/proc/4242/task/4243/stat": self.stat(4243, "S")}
        with self.proc(files, {4242: [4242, 4243]}):
            self.assertFalse(slot.exited(4242))
            self.assertFalse(slot.exited(4242, lambda: []))
        files["/proc/4242/stat"] = self.stat(4242, "R", 4194304 | slot.PF_EXITING)
        with self.proc(files, {4242: [4242, 4243]}):
            self.assertFalse(slot.exited(4242))                          # In do_exit, thread still running.

    def test_a_process_whose_threads_are_all_leaving_is_skipped(self):
        files = {"/proc/4242/stat": self.stat(4242, "Z"),
                 "/proc/4242/task/4243/stat": self.stat(4243, "R", 4194304 | slot.PF_EXITING),
                 "/proc/4242/task/4244/stat": self.stat(4244, "Z")}
        with self.proc(files, {4242: [4242, 4243, 4244]}):
            self.assertTrue(slot.exited(4242))
        files = {"/proc/4242/stat": self.stat(4242, "Z")}                  # A thread already gone.
        with self.proc(files, {4242: [4242, 4243]}):
            self.assertTrue(slot.exited(4242))

    def test_a_big_process_exiting_while_it_is_sampled_never_reads_unbounded(self):
        # The kernel frees the address space before the zombie state; /proc/PID/fd raises PermissionError
        # in between while stat still reads R. The unit's cgroup.procs is held to still list the pid (6.14).
        import mmap
        ready_r, ready_w = os.pipe()
        go_r, go_w = os.pipe()
        pid = os.fork()
        if pid == 0:
            mapping = mmap.mmap(-1, 200 << 20)     # Under the tests' 448 MiB peak: waited children raise RUSAGE_CHILDREN for the rest of the run.
            for offset in range(0, len(mapping), 4096):
                mapping[offset] = 1
            os.write(ready_w, b"1")
            os.read(go_r, 1)
            os._exit(0)
        self.addCleanup(lambda: (os.close(go_w), os.close(ready_r), os.close(go_r), os.close(ready_w)))
        os.read(ready_r, 1)
        os.write(go_w, b"1")
        values, reaped = [], False
        deadline = time.monotonic() + 20
        while not reaped and time.monotonic() < deadline:
            values.append(slot.scratch_measure(str(self.work), [pid], lambda: [pid])[0])
            done, _ = os.waitpid(pid, os.WNOHANG)
            reaped = bool(done)
        self.assertTrue(reaped)
        self.assertGreater(len(values), 3)
        self.assertNotIn(float("inf"), values)

    def test_an_unreaped_child_is_skipped(self):
        pid = self.zombie()
        self.assertEqual(slot.scratch_used(str(self.work), [pid]), 0)       # Whatever /proc says of it.
        with self.denied(pid):
            self.assertEqual(slot.scratch_measure(str(self.work), [pid]), (0, ""))

    def test_a_live_process_that_cannot_be_read_is_unbounded_with_its_pid_named(self):
        with self.denied(os.getpid()):
            value, why = slot.scratch_measure(str(self.work), [os.getpid()])
        self.assertEqual(value, float("inf"))
        self.assertIn("PermissionError", why)
        self.assertIn("/proc/%d/fd" % os.getpid(), why)
        self.assertIn("pid %d" % os.getpid(), why)

    def test_a_denied_maps_read_is_named_as_maps(self):
        real = open

        def opening(path, *args, **kw):
            if path == "/proc/%d/maps" % os.getpid():
                raise PermissionError(13, "denied")
            return real(path, *args, **kw)
        with patch("builtins.open", opening):
            value, why = slot.scratch_measure(str(self.work), [os.getpid()])
        self.assertEqual(value, float("inf"))
        self.assertIn("/proc/%d/maps" % os.getpid(), why)

    def test_a_denied_maps_read_of_a_zombie_is_skipped(self):
        pid = self.zombie()
        real = open

        def opening(path, *args, **kw):
            if path == "/proc/%d/maps" % pid:
                raise PermissionError(13, "denied")
            return real(path, *args, **kw)
        with patch("builtins.open", opening):
            self.assertEqual(slot.scratch_measure(str(self.work), [pid]), (0, ""))

    def test_a_pid_gone_mid_scan_is_skipped(self):
        pid = os.fork()
        if pid == 0:
            os._exit(0)
        os.waitpid(pid, 0)                                   # Reaped: /proc/PID does not exist.
        with self.denied(pid):
            self.assertEqual(slot.scratch_measure(str(self.work), [pid]), (0, ""))

    def test_a_process_that_left_the_unit_is_skipped_but_a_member_is_not(self):
        with self.denied(os.getpid()):
            self.assertEqual(slot.scratch_measure(str(self.work), [os.getpid()], lambda: []), (0, ""))
            self.assertEqual(slot.scratch_measure(str(self.work), [os.getpid()], lambda: [os.getpid()])[0],
                             float("inf"))

    def test_the_reason_names_the_entry_cap_and_a_hidden_mapping(self):
        for i in range(5):
            (self.work / str(i)).touch()
        with patch.object(slot, "SCRATCH_ENTRIES_MAX", 4):
            value, why = slot.scratch_measure(str(self.work), [])
        self.assertEqual(value, float("inf"))
        self.assertIn("more than 4 entries", why)
        with patch.object(slot, "hidden_mapping", return_value=True):
            value, why = slot.scratch_measure(str(self.work), [os.getpid()])
        self.assertEqual(value, float("inf"))
        self.assertIn("pid %d maps a deleted file" % os.getpid(), why)

    def test_a_measured_value_has_no_reason(self):
        self.fill(self.work / "a", 1 << 20)
        value, why = slot.scratch_measure(str(self.work), [])
        self.assertGreaterEqual(value, 1 << 20)
        self.assertEqual(why, "")

    def test_the_kill_message_carries_the_bytes_the_limit_and_the_cause(self):
        text = slot.scratch_message([(5 << 20, "")], 4 << 20)
        self.assertIn("5242880 bytes used", text)
        self.assertIn("limit 4194304 bytes", text)
        text = slot.scratch_message([(float("inf"), "PermissionError reading /proc/9/fd (pid 9 is alive)")], 1)
        self.assertIn("unbounded", text)
        self.assertIn("pid 9", text)
        self.assertIn("no measurement", slot.scratch_message([], 1))

    def test_memory_mappings_are_not_hidden_files(self):
        self.assertFalse(slot.hidden_mapping("7f00-7f01 rw-s 00000000 00:01 5 /memfd:libffi (deleted)"))
        self.assertFalse(slot.hidden_mapping("7f00-7f01 rw-s 00000000 00:01 5 /dev/zero (deleted)"))
        self.assertFalse(slot.hidden_mapping("7f00-7f01 r-xp 00000000 fc:00 9 /usr/lib/libc.so.6"))
        self.assertTrue(slot.hidden_mapping("7f00-7f01 rw-s 00000000 fc:00 9 /home/x/scratch/0/work/f (deleted)"))

"""Offline tests for board slots (the canary): general_slot_worker.py on a board, and general_flow.py giving a
listed board several tasks of the named workload at once. The worker tests run the real worker in child
processes, as test_general_job.WorkerEndToEnd does; the dispatch tests use test_general_flow's fake play."""
import collections
import contextlib
import fcntl
import io
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
import threading
import types
import time
import unittest
from unittest.mock import patch
import zipfile

import general_flow as flow
import general_job as job
import general_slot_worker as slots
import general_worker
import manage
from test_general_flow import Case, FOLDER
from test_general_job import NAME

HERE = Path(__file__).resolve().parent
TOKEN = "0" * 32
POINT = dict(flags="throttled=0x0", power=dict(uptime=1000.0), utc=0.0, temp=40000, swap=0, carrier=1)


class Board(unittest.TestCase):
    """One board: a request folder, a /run/user stand-in and this machine's name and boot."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.path = self.tmp / "request"
        self.path.mkdir(mode=0o700)
        self.run_dir = self.tmp / "run"
        (self.run_dir / str(os.getuid())).mkdir(parents=True)
        self.state = self.run_dir / str(os.getuid()) / slots.STATE
        self.name = platform.node()
        self.boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()

    def spec(self, index, cost=40, floor=192, peak=32, exit_codes=(0,), expect=None, bundle=0, **more):
        return dict(name=self.name, boot=self.boot, task="t%d" % index, key=job.key("t%d" % index),
                    argv=["/usr/bin/python3", "-I", "run.py", "../attempt"], exit_codes=list(exit_codes),
                    tolerate_power=False,
                    limits=dict(peak_ram_mib=peak, scratch_mib=2, timeout_seconds=60, output_mib=1,
                                min_available_mib=floor),
                    slot=dict(index=index, cost_mib=cost, bundle_mib=bundle,
                              **({} if expect is None else dict(expect_mib=expect))),
                    **more)

    @contextlib.contextmanager
    def refused(self, why):
        """The reserve step turns the task away with this reason as its exit status."""
        with self.assertRaises(SystemExit) as out:
            yield
        self.assertEqual(slots.REFUSED.get(out.exception.code), why)

    def note(self, index, cost_mib=40, pid=None, age=0.0, folder=None, **more):
        self.state.mkdir(mode=0o700, exist_ok=True)
        (self.state / ("%d.json" % index)).write_text(json.dumps(dict(
            token=TOKEN, cost_kib=cost_mib * 1024, folder=str(folder or self.path / ("slot-%d" % index)),
            utc=time.time() - age, pid=pid, **more)))


class Reserve(Board):
    """The reserve step: the memory available now, less what the neighbours may still grow by, against the floor."""

    def reserve(self, available_mib, index=0, running=(), held_kib=0, **spec):
        point = dict(POINT, available=available_mib * 1024)
        argv = ["reserve", TOKEN, self.name, self.boot, "0" * 64, json.dumps(self.spec(index, **spec))]
        base = slots.base
        with patch.object(base, "RUN", self.run_dir), patch.object(base.platform, "machine", return_value="aarch64"), \
                patch.object(base, "health", return_value=point), patch.object(base, "slot", return_value=self.path), \
                patch.object(base, "power_ok", return_value=True), \
                patch.object(slots.subprocess, "check_output", return_value="tmpfs\n"), \
                patch.object(slots, "running", side_effect=lambda folder, k: k in running), \
                patch.object(slots, "task_rss", return_value=held_kib), \
                patch.object(sys, "argv", ["w"] + argv), patch.object(sys, "stdout", io.StringIO()):
            slots.main()
            return sys.stdout.getvalue().strip()

    def test_an_empty_board_is_judged_by_the_floor_alone(self):
        self.assertEqual(self.reserve(192), str(self.path))
        with self.refused("memory"):
            self.reserve(191)
        note = json.loads((self.state / "0.json").read_bytes())
        self.assertEqual((note["cost_kib"], note["pid"], note["token"]), (40 * 1024, None, TOKEN))

    def test_a_reserved_neighbour_is_owed_its_whole_cost(self):
        self.note(1, cost_mib=100)
        self.assertEqual(self.reserve(292), str(self.path))
        with self.refused("memory"):
            self.reserve(291)

    def test_a_running_neighbour_is_owed_what_it_has_not_taken_yet(self):
        home = self.path / "slot-1"
        home.mkdir()
        (home / "file").write_bytes(b"x" * (10 << 20))       # 10 MiB of its unpacked bundle and scratch
        self.note(1, cost_mib=100, pid=os.getpid(), folder=home)
        # 100 MiB cost, 30 resident and 10 in files: 60 still owed.
        self.assertEqual(self.reserve(252, running={1}, held_kib=30 * 1024), str(self.path))
        with self.refused("memory"):
            self.reserve(251, running={1}, held_kib=30 * 1024)
        # One that holds more than its cost is owed nothing, and gives nothing back.
        self.assertEqual(self.reserve(192, running={1}, held_kib=500 * 1024), str(self.path))

    def test_a_neighbours_link_to_the_shared_bundle_is_not_memory_it_has_taken(self):
        home = self.path / "slot-1"
        home.mkdir()
        (self.path / "bundle.zip").write_bytes(b"x" * (8 << 20))
        os.link(self.path / "bundle.zip", home / "bundle.zip")
        (home / "file").write_bytes(b"x" * (10 << 20))
        self.assertEqual(slots.files_kib(home), 10 * 1024)

    def test_a_file_a_neighbour_removes_while_it_is_read_holds_nothing(self):
        home = self.path / "slot-1"
        home.mkdir()
        (home / "file").write_bytes(b"x" * 4096)
        real = os.walk

        def walk(top):
            for root, dirs, files in real(top):
                yield root, dirs, files + ["gone"]
        with patch.object(slots.os, "walk", side_effect=walk):
            self.assertEqual(slots.files_kib(home), 4)
        self.assertEqual(slots.files_kib(self.path / "slot-3"), 0)

    def test_two_reservations_do_not_read_the_board_at_once(self):
        self.state.mkdir(mode=0o700, exist_ok=True)
        done = []
        with (self.state / "reserve.lock").open("a") as other:
            fcntl.flock(other, fcntl.LOCK_EX)
            late = threading.Thread(target=lambda: done.append(self.reserve(292)))
            late.start()
            time.sleep(.3)
            self.assertEqual(done, [])
            self.assertFalse((self.state / "0.json").exists())
            self.note(1, cost_mib=100)      # The other reservation's note, written before it lets go.
        late.join(30)
        self.assertEqual(done, [str(self.path)])

    def test_every_neighbour_counts(self):
        for index in (1, 2, 3):
            self.note(index, cost_mib=50)
        self.assertEqual(self.reserve(342), str(self.path))
        with self.refused("memory"):
            self.reserve(341)

    def test_an_ended_task_and_an_unused_reservation_are_owed_nothing(self):
        self.note(1, cost_mib=100, pid=4242)                                # ran, and its lock is free
        self.note(2, cost_mib=100, age=slots.RESERVE_SECONDS + 1)           # reserved, never started
        self.assertEqual(self.reserve(192), str(self.path))

    def test_only_the_shared_bundle_is_credited_as_cache(self):
        (self.path / "bundle.zip").write_bytes(os.urandom(8 << 20))
        other = self.path / "slot-1"
        other.mkdir()
        (other / "scratch").write_bytes(os.urandom(8 << 20))                # a neighbour's files: not a cache
        self.assertEqual(self.reserve(184), str(self.path))
        with self.refused("memory"):
            self.reserve(183)

    def test_a_measured_figure_clears_the_floor_and_the_declared_figures_still_bound_the_board(self):
        # Three neighbours, each declared at 131 MiB and expected to take 67, none resident yet.
        for index in (1, 2, 3):
            self.note(index, cost_mib=131, expect_kib=67 * 1024)
        spec = dict(index=0, cost=131, peak=128, floor=256, expect=67)
        # By the declared cost the floor needs 256 + 3 * 131 = 649; by the expected one, 256 + 3 * 67 = 457.
        # The second rule needs the three neighbours and this task at their declared cost: 4 * 131 = 524.
        self.assertEqual(self.reserve(524, **spec), str(self.path))
        with self.refused("memory"):
            self.reserve(523, **spec)
        self.assertEqual(json.loads((self.state / "0.json").read_bytes())["expect_kib"], 67 * 1024)
        for index in (1, 2, 3):
            self.note(index, cost_mib=131)
        with self.refused("memory"):
            self.reserve(648, **spec)       # neighbours sent without it are owed their whole cost
        self.assertEqual(self.reserve(649, **spec), str(self.path))

    def test_the_shared_bundle_is_no_credit_against_the_declared_figures(self):
        for index in (1, 2, 3):
            self.note(index, cost_mib=131, expect_kib=67 * 1024)
        spec = dict(index=0, cost=131, peak=128, floor=256, expect=67, bundle=40)
        self.assertEqual(self.reserve(564, **spec), str(self.path))     # 4 * 131, and 40 not staged yet
        with self.refused("memory"):
            self.reserve(563, **spec)
        (self.path / "bundle.zip").write_bytes(os.urandom(40 << 20))    # staged: already out of the reading
        self.assertEqual(self.reserve(524, **spec), str(self.path))
        with self.refused("memory"):
            self.reserve(523, **spec)

    def test_without_a_smaller_figure_the_floor_alone_decides(self):
        # A floor below the task's own declared cost, as a manifest may state: the first version's rule.
        # The floor is 130, not 128: at 128 MiB available or less the board is unhealthy, whatever the floor.
        self.assertEqual(self.reserve(130, cost=600, peak=560, floor=130), str(self.path))
        self.assertEqual(self.reserve(130, cost=600, peak=560, floor=130, expect=100), str(self.path))
        with self.refused("memory"):
            self.reserve(129, cost=600, peak=560, floor=130)
        self.note(1, cost_mib=100)
        self.assertEqual(self.reserve(230, cost=600, peak=560, floor=130), str(self.path))

    def test_the_floor_rule_is_the_expected_growth_when_it_is_the_tighter_one(self):
        self.note(1, cost_mib=50, expect_kib=45 * 1024)
        # Floor 192 + 45 expected = 237; declared 50 + this task's 40 = 90.
        self.assertEqual(self.reserve(237, expect=30), str(self.path))
        with self.refused("memory"):
            self.reserve(236, expect=30)

    def test_each_refusal_has_its_reason(self):
        with patch.object(slots.base, "healthy", return_value=False), self.refused("health"):
            self.reserve(600)
        with (self.state / "0.lock").open("a") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            with self.refused("slot in use"):
                self.reserve(600)
        with (self.run_dir / str(os.getuid()) / "greybeard-batch.lock").open("a") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            with self.refused("board in use"):
                self.reserve(600)
        text = (HERE / "general_slots.yml").read_text()
        self.assertIn(str(slots.REFUSED).replace('"', "'"), text)      # the play names the same reasons

    def test_the_slot_is_checked(self):
        for bad in (dict(index=4), dict(index=-1), dict(index=True), dict(cost=33), dict(cost=40.0),
                    dict(expect=41), dict(expect=0), dict(expect=30.0), dict(bundle=-1), dict(bundle=1.5)):
            with self.subTest(bad), self.assertRaisesRegex(ValueError, "Slot"):
                self.reserve(600, **bad)

    def test_only_reserve_and_run(self):
        argv = ["cleanup", TOKEN, self.name, self.boot, "0" * 64, "{}"]
        with patch.object(slots.base.platform, "machine", return_value="aarch64"), \
                patch.object(sys, "argv", ["w"] + argv), self.assertRaisesRegex(ValueError, "Action"):
            slots.main()


class Run(Board):
    """The real slot worker and the real one-task worker in child processes."""

    SCRIPT = ("import os, pathlib, sys, time\n"
              "pathlib.Path(sys.argv[1], 'cpu').write_text(str(sorted(os.sched_getaffinity(0))))\n"
              "time.sleep(%s)\n")

    def bundle(self, seconds=0):
        with zipfile.ZipFile(self.path / "bundle.zip", "w") as z:
            z.writestr("run.py", self.SCRIPT % seconds)
        return job.digest(self.path / "bundle.zip")

    def worker(self, module, action, spec, digest):
        driver = self.tmp / ("driver-%s.py" % module)
        base = "m.base" if module == "general_slot_worker" else "m"
        driver.write_text(
            "import sys\nfrom pathlib import Path\n"
            f"sys.path.insert(0, {str(HERE)!r})\n"
            f"import {module} as m\n"
            f"g = {base}\n"
            f"g.RUN = Path({str(self.run_dir)!r})\n"
            "g.platform.machine = lambda: 'aarch64'\n"
            "g.health = lambda: dict(flags='throttled=0x0', power=dict(uptime=1000.0), utc=0.0,\n"
            "                        temp=40000, available=600000, swap=0, carrier=1)\n"
            f"g.slot = lambda token, cleanup: Path({str(self.path)!r})\n"
            "m.main()\n")
        return subprocess.Popen([sys.executable, "-B", str(driver), action, TOKEN, self.name, self.boot, digest,
                                 json.dumps(spec)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                env=dict(PATH="/usr/bin:/bin"))

    def receipt(self, index):
        with zipfile.ZipFile(self.path / ("receipt-%d.zip" % index)) as z:
            return json.loads(z.read("metrics.json")), z.read("attempt/cpu").decode()

    def test_two_slots_run_at_once_on_their_own_cpus_and_leave_their_own_receipts(self):
        digest = self.bundle(seconds=1.5)
        cpus = sorted(os.sched_getaffinity(0))
        if len(cpus) < 2:
            self.skipTest("one CPU")
        (self.path / "receipt-1.zip").write_bytes(b"left by an earlier task")
        for index in (0, 1):
            done = self.worker("general_slot_worker", "reserve", self.spec(index), digest)
            self.assertEqual((done.communicate()[0].strip(), done.returncode), (str(self.path), 0))
        procs = [self.worker("general_slot_worker", "run", self.spec(index), digest) for index in (0, 1)]
        deadline = time.monotonic() + 30
        while not all((self.path / ("slot-%d" % i)).is_dir() for i in (0, 1)) and time.monotonic() < deadline:
            time.sleep(.02)
        # Both run: each folder holds the one bundle by a hard link, and a third task in slot 0 is refused.
        self.assertTrue(all(os.path.samefile(self.path / "bundle.zip", self.path / ("slot-%d" % i) / "bundle.zip")
                            for i in (0, 1)))
        third = self.worker("general_slot_worker", "run", self.spec(0), digest)
        self.assertIn("BlockingIOError", third.communicate()[1])
        ends = [p.communicate() for p in procs]
        self.assertEqual([p.returncode for p in procs], [0, 0], ends)
        rows = [self.receipt(index) for index in (0, 1)]
        for index, (row, cpu) in enumerate(rows):
            self.assertNotIn("failure", row)
            self.assertEqual((row["task"], row["affinity"], cpu), ("t%d" % index, [cpus[index]], str([cpus[index]])))
            self.assertEqual(row["slot"]["index"], index)
            job.metrics(row, self.spec(index), dict(bundle=dict(sha256=digest), smoke=dict(task="-")))
        self.assertEqual(sorted(r["slot"]["neighbours"] for r, _ in rows), [1, 1])     # each saw the other reserved
        self.assertEqual(sorted(p.name for p in self.path.iterdir()), ["bundle.zip", "receipt-0.zip", "receipt-1.zip"])
        self.assertEqual(sorted(p.name for p in self.state.iterdir()), ["0.lock", "1.lock", "reserve.lock"])

    def test_a_slot_task_and_a_task_of_the_one_task_worker_never_share_a_board(self):
        digest = self.bundle(seconds=1.5)
        plain = dict(self.spec(0))
        del plain["slot"]
        done = self.worker("general_slot_worker", "reserve", self.spec(0), digest)
        self.assertEqual(done.wait(), 0)
        slot = self.worker("general_slot_worker", "run", self.spec(0), digest)
        deadline = time.monotonic() + 30
        while not (self.path / "slot-0").is_dir() and time.monotonic() < deadline:
            time.sleep(.02)
        refused = self.worker("general_worker", "run", plain, digest)
        self.assertIn("BlockingIOError", refused.communicate()[1])
        self.assertEqual(refused.returncode, 1)
        self.assertEqual((slot.communicate()[1], slot.returncode), ("", 0))
        # And the other way round: the one-task worker holds the whole board.
        one = self.worker("general_worker", "run", plain, digest)
        deadline = time.monotonic() + 30
        with (self.run_dir / str(os.getuid()) / "greybeard-batch.lock").open("a") as lock:
            while time.monotonic() < deadline:
                try:
                    fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
                except BlockingIOError:
                    break
                fcntl.flock(lock, fcntl.LOCK_UN)
                time.sleep(.02)
        refused = self.worker("general_slot_worker", "reserve", self.spec(1), digest)
        refused.communicate()
        self.assertEqual(slots.REFUSED[refused.returncode], "board in use")
        self.assertEqual(one.wait(), 0)

    def test_a_task_that_fails_still_leaves_its_receipt_and_frees_its_slot(self):
        digest = self.bundle()
        spec = self.spec(2, exit_codes=[7])
        self.assertEqual(self.worker("general_slot_worker", "reserve", spec, digest).wait(), 0)
        done = self.worker("general_slot_worker", "run", spec, digest)
        self.assertEqual((done.communicate()[1], done.returncode), ("", 2))
        row, _ = self.receipt(2)
        self.assertEqual((row["failure"], row["reason"]), ("ValueError", "Exit status outside the declared codes"))
        self.assertFalse((self.path / "slot-2").exists() or (self.state / "2.json").exists())

    def test_a_task_needs_its_bundle(self):
        done = self.worker("general_slot_worker", "run", self.spec(0), "0" * 64)
        self.assertIn("Unstaged", done.communicate()[1])


class Streamed(unittest.TestCase):
    """What general_slots.yml sends: the reviewed worker as text in BASE, then the slot worker."""

    def test_the_reviewed_worker_is_loaded_and_only_the_slot_worker_runs(self):
        reviewed = "\n".join((HERE / n).read_text().rstrip("\n") for n in ("power_window.py", "general_worker.py")) + "\n"
        text = "BASE = %s\n%s" % (json.dumps(reviewed), (HERE / "general_slot_worker.py").read_text())
        done = subprocess.run([sys.executable, "-I", "-B", "-", "reserve", TOKEN, "no-such-board", "b", "0" * 64, "{}"],
                              input=text, capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 1)
        self.assertIn("Worker identity", done.stderr)       # the slot worker's main(), by the reviewed check()
        self.assertEqual(done.stdout, "")

    def test_the_play_is_general_yml_with_the_slot_worker_and_its_receipt(self):
        plain, play = ((HERE / n).read_text() for n in ("general.yml", "general_slots.yml"))
        self.assertIn("- name: " + flow.LAST_STEP, play)
        self.assertTrue(play.rstrip().endswith(plain.rstrip()[-120:]))     # the same last step, word for word
        for line in ("BASE = {{ reviewed | to_json }}", "/general_slot_worker.py') }}",
                     "/general_worker.py') }}", "/power_window.py') }}",
                     'receipt: "receipt-{{ assignments[inventory_hostname].slot.index | int }}.zip"'):
            self.assertIn(line, play)
        self.assertEqual(play.count("no_log: true"), plain.count("no_log: true") - 1)   # no probe step

    def test_the_two_files_agree_and_the_plain_worker_digest_does_not_cover_them(self):
        self.assertEqual(slots.MAX_SLOTS, job.MAX_SLOTS)
        self.assertIs(slots.base, general_worker)
        self.assertFalse(set(job.SLOT_FILES) & set(job.WORKER))
        self.assertTrue(set(job.SLOT_FILES) <= set(job.CODE))
        self.assertNotEqual(job.slot_worker_digest(), job.worker_digest())
        before = job.worker_digest(), job.slot_worker_digest()
        with tempfile.TemporaryDirectory() as tmp:
            for name in job.WORKER + job.SLOT_FILES:
                (Path(tmp) / name).write_bytes((HERE / name).read_bytes())
            (Path(tmp) / "general_slot_worker.py").write_text("changed\n")
            with patch.object(job, "HERE", Path(tmp)):
                self.assertEqual(job.worker_digest(), before[0])
                self.assertNotEqual(job.slot_worker_digest(), before[1])


ANSIBLE = os.environ.get("GREYBEARD_ANSIBLE") or next(
    (p for p in (str(manage.POOL / "venv/bin/ansible-playbook"), "/opt/greybeard-admin/venv/bin/ansible-playbook")
     if os.access(p, os.X_OK)), None) or shutil.which("ansible-playbook")


@unittest.skipUnless(ANSIBLE and os.getuid() != 0, "needs ansible-playbook and an unprivileged user")
class Play(unittest.TestCase):
    """general_slots.yml itself, twice at once against this machine: two waves, each with a task for one
    board. The slot worker is the real one. The reviewed worker is the real text with four lines after it
    that stand in for a Pi: the machine name, the health reading, /run/user and the request folder."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.token = os.urandom(16).hex()
        self.path = Path("/tmp/gb-general-" + self.token)       # A path the play's removal step accepts.
        self.addCleanup(shutil.rmtree, self.path, True)
        self.node = platform.node()
        (self.tmp / "run" / str(os.getuid())).mkdir(parents=True)
        book = self.tmp / "book"
        book.mkdir()
        for name in ("general_slots.yml", "general_slot_worker.py", "power_window.py"):
            shutil.copy(HERE / name, book / name)
        (book / "general_worker.py").write_text((HERE / "general_worker.py").read_text() + (
            "\nRUN = Path(%r)\nplatform.machine = lambda: 'aarch64'\n"
            "health = lambda: dict(flags='throttled=0x0', power=dict(uptime=1000.0), utc=0.0, temp=40000,\n"
            "                      available=600000, swap=0, carrier=1)\n"
            "def slot(token, cleanup):\n"
            "    path = Path('/tmp/gb-general-' + token)\n"
            "    path.mkdir(mode=0o700, exist_ok=True)\n"
            "    return path\n" % str(self.tmp / "run")))
        (book / "inventory").write_text("[workers]\n%s ansible_connection=local "
                                        "ansible_python_interpreter=/usr/bin/python3\n" % self.node)
        self.book = book
        self.bundle = self.tmp / "bundle.zip"
        with zipfile.ZipFile(self.bundle, "w") as z:
            z.writestr("run.py", Run.SCRIPT % 2)

    def wave(self, index):
        folder = self.tmp / ("wave-%d" % index)
        folder.mkdir()
        boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        row = dict(name=self.node, boot=boot, task="t%d" % index, key=job.key("t%d" % index),
                   argv=["/usr/bin/python3", "-I", "run.py", "../attempt"], exit_codes=[0], tolerate_power=False,
                   limits=dict(peak_ram_mib=64, scratch_mib=2, timeout_seconds=60, output_mib=1,
                               min_available_mib=128), slot=dict(index=index, cost_mib=70, bundle_mib=1))
        (folder / "plan").write_text(json.dumps(dict(ticket=self.token, artifact=job.digest(self.bundle),
                                                     bundle=str(self.bundle), action="reserve",
                                                     assignments={self.node: row})))
        env = dict(os.environ, ANSIBLE_NOCOLOR="1", ANSIBLE_HOME=str(self.tmp / "home"),
                   ANSIBLE_LOCAL_TEMP=str(self.tmp / "home/tmp"), ANSIBLE_CONFIG=str(HERE / "dispatch.cfg"))
        log = (folder / "log").open("wb")
        self.addCleanup(log.close)
        return folder, subprocess.Popen(
            [ANSIBLE, "-i", str(self.book / "inventory"), str(self.book / "general_slots.yml"),
             "-e", "@" + str(folder / "plan"), "-e", "evidence_dir=" + str(folder)],
            cwd=self.book, env=env, stdout=log, stderr=log)

    def test_two_waves_put_two_tasks_on_one_board_and_fetch_each_receipt(self):
        if len(os.sched_getaffinity(0)) < 2:
            self.skipTest("one CPU")
        waves = [self.wave(index) for index in (0, 1)]
        codes = [proc.wait(timeout=300) for _, proc in waves]
        logs = [(folder / "log").read_text(errors="replace") for folder, _ in waves]
        self.assertEqual(codes, [0, 0], logs)
        rows = []
        for index, (folder, _) in enumerate(waves):
            self.assertEqual(flow.ended(folder / "log"), {self.node})      # the last step, as general_flow reads it
            self.assertEqual(job.refused(folder), set())
            with zipfile.ZipFile(folder / (self.node + ".zip")) as z:
                rows.append(json.loads(z.read("metrics.json")))
            self.assertNotIn("failure", rows[-1])
            self.assertEqual((rows[-1]["task"], rows[-1]["slot"]["index"]), ("t%d" % index, index))
        self.assertNotEqual(rows[0]["affinity"], rows[1]["affinity"])
        # They overlapped: each ran two seconds, and one began before the other ended.
        self.assertLess(max(r["started"] for r in rows), min(r["finished"] for r in rows))
        left = sorted(p.name for p in self.path.iterdir() if not p.name.startswith("ansible"))
        self.assertEqual(left, ["bundle.zip"])                              # both receipts fetched and removed

    def test_a_board_that_refuses_at_the_first_step_reads_as_a_refusal(self):
        (self.tmp / "run" / str(os.getuid()) / "greybeard-batch.lock").touch()
        with (self.tmp / "run" / str(os.getuid()) / "greybeard-batch.lock").open("a") as held:
            fcntl.flock(held, fcntl.LOCK_EX)           # as a task of the one-task worker holds the board
            folder, proc = self.wave(0)
            self.assertNotEqual(proc.wait(timeout=300), 0)
        self.assertEqual(job.refused(folder), {self.node})
        self.assertEqual(flow.turned(folder / "log"), {self.node: "board in use"})     # and the log says why
        self.assertFalse((folder / (self.node + ".zip")).exists())

    def test_a_board_short_of_memory_says_so(self):
        # 600,000 KiB available and a floor of 128 MiB: a reserved neighbour owed 500 MiB leaves too little.
        state = self.tmp / "run" / str(os.getuid()) / slots.STATE
        state.mkdir()
        (state / "1.json").write_text(json.dumps(dict(token="t", cost_kib=500 * 1024, folder="x",
                                                      utc=time.time(), pid=None)))
        folder, proc = self.wave(0)
        self.assertNotEqual(proc.wait(timeout=300), 0)
        self.assertEqual(job.refused(folder), {self.node})
        self.assertEqual(flow.turned(folder / "log"), {self.node: "memory"})


class TurnedAway(unittest.TestCase):
    """A board that refuses frees its slot when the log says so, not when its wave's other boards end."""
    LOG = ('TASK [Check live health, identity and the board\'s room for one more task] ***\n'
           'fatal: [b01]: FAILED! => {"censored": "the output has been hidden"}\n'
           'TASK [Say why the board turned the task away] ***\n'
           'fatal: [b01]: FAILED! => {"changed": false, "msg": "Board refused the task: %s"}\n'
           'TASK [Execute the task on one CPU] ***\nfatal: [b03]: FAILED! => {"msg": "other"}\n')

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.wave = flow.Wave(self.folder, dict(b01="t1", b02="t2", b03="t3"))
        self.wave.plan = {n: dict(task=t) for n, t in self.wave.tasks.items()}
        self.left = []
        self.wave.shrink = self.left.append
        self.calls = []
        self.flow = types.SimpleNamespace(
            lock=threading.RLock(), cap={}, cooldown={}, root=Path("request"), spec=None,
            load=lambda: collections.Counter(b01=self.held),
            account=lambda board, row, why, refused=False: (self.calls.append((board, row["task"], why, refused)),
                                                            self.flow.cooldown.update({board: 300})))

    def turn(self, why, held):
        self.held = held
        (self.folder / "log").write_text(self.LOG % why)
        with patch.object(job, "write_budget", side_effect=lambda tasks, spec: sorted(tasks)), patch("builtins.print"):
            flow.Flow.turn_away(self.flow, self.wave)

    def test_the_log_names_the_board_and_the_reason(self):
        self.assertEqual(flow.turned(self.folder / "log"), {})
        (self.folder / "log").write_text(self.LOG % "slot in use")
        self.assertEqual(flow.turned(self.folder / "log"), {"b01": "slot in use"})

    def test_a_full_board_is_free_at_once_capped_and_not_cooled(self):
        self.turn("memory", 3)
        self.assertEqual(self.wave.busy(), {"b02", "b03"})
        self.assertEqual(self.calls, [("b01", "t1", None, True)])
        self.assertEqual((self.flow.cap, self.flow.cooldown, self.left), ({"b01": 3}, {}, [["b02", "b03"]]))
        self.turn("memory", 3)                                  # read again on the next tick: counted once
        self.assertEqual(len(self.calls), 1)

    def test_any_other_refusal_frees_the_slot_and_cools_the_board(self):
        for why, held in (("health", 2), ("board in use", 0), ("memory", 0)):
            with self.subTest(why):
                self.setUp()
                self.turn(why, held)
                self.assertEqual(self.wave.busy(), {"b02", "b03"})
                self.assertEqual((self.flow.cap, self.flow.cooldown), ({}, {"b01": 300}))

    def test_a_full_board_that_is_already_waiting_goes_on_waiting(self):
        self.flow.cooldown["b01"] = 120         # another slot of it was refused for health
        self.turn("memory", 3)
        self.assertEqual((self.flow.cap, self.flow.cooldown), ({"b01": 3}, {"b01": 120}))

    def test_a_lower_cap_is_kept(self):
        self.flow.cap["b01"] = 2
        self.turn("memory", 3)
        self.assertEqual(self.flow.cap, {"b01": 2})


class SlotsFile(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.file = Path(tmp.name) / "slots.json"
        patcher = patch.object(job, "SLOTS_FILE", self.file)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_only_the_named_workload_and_only_a_whole_file(self):
        self.assertIsNone(job.slot_boards(NAME))
        self.file.write_text(json.dumps(dict(workload=NAME, boards=dict(b00=3))))
        self.assertEqual(job.slot_boards(NAME), dict(b00=3))
        self.assertIsNone(job.slot_boards("mars-suite/another"))
        for bad in ("{", "[]", json.dumps(dict(workload=NAME)), json.dumps(dict(workload=NAME, boards=dict(b00=5))),
                    json.dumps(dict(workload=NAME, boards=dict(b00=1))),
                    json.dumps(dict(workload=NAME, boards=dict(b00=True))),
                    json.dumps(dict(workload="Not A Name", boards={})),
                    json.dumps(dict(workload=NAME, boards=dict(b00=2), more=1)),
                    json.dumps(dict(workload=NAME, boards=dict(b00=2), measured_peak_mib=0)),
                    json.dumps(dict(workload=NAME, boards=dict(b00=2), measured_peak_mib=1.5)),
                    json.dumps(dict(workload=NAME, boards=dict(b00=2), measured_peak_mib=True))):
            self.file.write_text(bad)
            with self.subTest(bad), patch("builtins.print") as said:
                self.assertIsNone(job.slot_boards(NAME))
                self.assertIn("Slots file ignored", said.call_args[0][0])
            with patch("builtins.print") as said:      # The same bad file is reported once.
                self.assertIsNone(job.slot_boards(NAME))
                said.assert_not_called()

    def test_the_cost_of_one_more_task(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle = Path(tmp) / "b.zip"
            with zipfile.ZipFile(bundle, "w", zipfile.ZIP_DEFLATED) as z:
                z.writestr("a", b"\0" * (3 * job.MIB + 1))
            self.assertEqual(job.unpacked_mib(bundle), 4)
        limits = dict(peak_ram_mib=128, scratch_mib=8)
        self.assertEqual(job.slot_cost(limits, 4), 140)
        self.assertEqual([job.slot_expect(limits, 4, m) for m in (None, 48, 128, 500)], [140, 60, 140, 140])

    def test_the_measured_figure_is_read_for_the_named_workload_only(self):
        self.file.write_text(json.dumps(dict(workload=NAME, boards=dict(b00=3))))
        self.assertIsNone(job.slot_measured(NAME))
        self.file.write_text(json.dumps(dict(workload=NAME, boards=dict(b00=3), measured_peak_mib=48)))
        self.assertEqual((job.slot_boards(NAME), job.slot_measured(NAME)), (dict(b00=3), 48))
        self.assertIsNone(job.slot_measured("mars-suite/another"))


class SlotCase(Case):
    """test_general_flow's request, with a play that lets a board run several tasks and records how many."""
    available = 800000

    def setUp(self):
        super().setUp()
        self.file = self.root / "slots.json"
        patcher = patch.object(job, "SLOTS_FILE", self.file)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.plays, self.folders, self.most, self.now = [], [], {}, {}
        self.full, self.turned = {}, []     # full: {board: tasks it has memory for}; turned: (board, tasks there)
        self.hooks.state = lambda: {n: (self.status.get(n, "ready"), dict(boot="boot-" + n, available=self.available))
                                    for n in self.boards}
        patcher = patch.object(manage, "play", self.slot_play)
        patcher.start()
        self.addCleanup(patcher.stop)

    def canary(self, **boards):
        self.file.write_text(json.dumps(dict(workload=NAME, boards=boards)))

    def slot_play(self, what, names, folder, extra, halt=None):
        if what == "general_stop":
            return {n: 1 for n in names}
        plan = json.loads((folder / "plan").read_bytes())
        if plan["action"] == "cleanup":
            return names
        self.plays.append((what, plan))
        self.folders.append(folder.name)
        rows, away = dict(plan["assignments"]), []
        with self.lock:
            for name, row in list(rows.items()):
                held = self.now.setdefault(name, {})
                if len(held) >= self.full.get(name, 9):     # The board's reserve step: no memory for one more.
                    self.turned.append((name, len(held)))
                    away.append(rows.pop(name))
                    with (folder / "log").open("a") as log:
                        log.write('TASK [Say why the board turned the task away] ***\nfatal: [%s]: FAILED! => '
                                  '{"changed": false, "msg": "Board refused the task: memory"}\n' % name)
                    continue
                index = row["slot"]["index"] if "slot" in row else None
                assert index not in held, "two tasks in one slot of " + name
                held[index] = row["task"]
                self.most[name] = max(self.most.get(name, 0), len(held))
        ends = {n: time.monotonic() + self.seconds.get(r["task"], self.default) for n, r in rows.items()}
        left = dict(rows)
        while left:
            for name in [n for n in left if time.monotonic() >= ends[n]]:
                row = left.pop(name)
                with self.lock:
                    del self.now[name][row["slot"]["index"] if "slot" in row else None]
                self.receipt(plan, folder, name, row)
            time.sleep(.005)
        with self.lock, (folder / "log").open("a") as log:
            for row in away:
                log.write("%s : ok=0 changed=0 unreachable=0 failed=1 skipped=0 rescued=0 ignored=0\n" % row["name"])
        return names


class Dispatch(SlotCase):
    tasks = 60
    boards_count = 6

    def setUp(self):
        super().setUp()
        self.default = .08
        res = self.spec["resources"]
        self.cost = job.slot_cost(res, job.unpacked_mib(self.bundle))
        self.floor = res["min_available_mib"]
        self.available = (self.floor + 3 * self.cost) * 1024        # memory for four tasks

    def test_a_listed_board_takes_its_number_of_tasks_at_once_and_no_other_board_does(self):
        self.canary(b01=3, b04=2)
        out = self.submit()
        self.assertEqual(out["accepted"], self.tasks)
        self.assertEqual((self.most["b01"], self.most["b04"]), (3, 2))
        self.assertEqual({n: self.most[n] for n in self.boards if n not in ("b01", "b04")},
                         dict.fromkeys(["b00", "b02", "b03", "b05"], 1))
        self.assertEqual({what for what, _ in self.plays}, {"general_slots"})
        context = self.read(self.folder / "context")
        self.assertEqual(context["worker"], job.slot_worker_digest())
        rows = [row for _, plan in self.plays for row in plan["assignments"].values()]
        self.assertEqual({row["slot"]["cost_mib"] for row in rows}, {self.cost})
        self.assertEqual({row["slot"]["index"] for _, plan in self.plays
                          for name, row in plan["assignments"].items() if name == "b01"}, {0, 1, 2})
        self.assertEqual({row["slot"]["index"] for _, plan in self.plays
                          for name, row in plan["assignments"].items() if name == "b00"}, {0})
        self.assertEqual(sorted(row["task"] for row in rows), sorted(self.ids))      # each task once
        self.assertTrue(all(len(plan["assignments"]) == len(set(plan["assignments"])) for _, plan in self.plays))

    def test_without_the_file_nothing_changes(self):
        out = self.submit()
        self.assertEqual(out["accepted"], self.tasks)
        self.assertEqual(set(self.most.values()), {1})
        self.assertEqual({what for what, _ in self.plays}, {"general"})
        self.assertFalse(any("slot" in row for _, plan in self.plays for row in plan["assignments"].values()))
        self.assertEqual(self.read(self.folder / "context")["worker"], job.worker_digest())

    def test_a_file_that_names_another_workload_changes_nothing(self):
        self.file.write_text(json.dumps(dict(workload="mars-suite/another", boards=dict(b01=4))))
        self.submit()
        self.assertEqual((set(self.most.values()), {what for what, _ in self.plays}), ({1}, {"general"}))

    def test_a_board_that_says_it_is_full_keeps_its_tasks_and_is_asked_once(self):
        self.canary(b01=4)
        self.full = dict(b01=2)
        with patch("builtins.print") as said:
            out = self.submit()
        self.assertEqual(out["accepted"], self.tasks)
        self.assertEqual(self.most["b01"], 2)
        self.assertEqual(self.turned, [("b01", 2)])         # one refusal, and no third task offered again
        self.assertIn(("Board refused", FOLDER, "b01", "memory", "with", 2, "tasks"),
                      [call.args for call in said.call_args_list])
        # It was not made to wait five minutes: both its slots went on taking tasks.
        mine = [row["slot"]["index"] for _, plan in self.plays for name, row in plan["assignments"].items()
                if name == "b01"]
        self.assertGreater(mine.count(0), 2)
        self.assertGreater(mine.count(1), 2)

    def test_a_board_with_no_task_that_refuses_waits_like_any_other(self):
        self.canary(b01=4)
        self.full = dict(b01=0)
        self.assertEqual(self.submit()["accepted"], self.tasks)
        self.assertEqual(self.turned, [("b01", 0)])
        self.assertNotIn("b01", self.most)

    def test_the_measured_figure_goes_to_the_board_beside_the_declared_cost(self):
        peak = self.spec["resources"]["peak_ram_mib"]
        self.file.write_text(json.dumps(dict(workload=NAME, boards=dict(b01=2), measured_peak_mib=peak - 5)))
        self.assertEqual(self.submit()["accepted"], self.tasks)
        rows = [row for _, plan in self.plays for row in plan["assignments"].values()]
        self.assertEqual({(row["slot"]["cost_mib"], row["slot"].get("expect_mib")) for row in rows},
                         {(self.cost, self.cost - 5)})
        self.assertEqual({json.dumps(row["limits"], sort_keys=True) for row in rows},
                         {json.dumps(job.task_limits(self.spec, self.spec["tasks"][0]), sort_keys=True)})

    def test_a_measured_figure_above_the_declared_one_changes_nothing(self):
        self.file.write_text(json.dumps(dict(workload=NAME, boards=dict(b01=2), measured_peak_mib=10 ** 6)))
        self.assertEqual(self.submit()["accepted"], self.tasks)
        self.assertEqual({tuple(sorted(row["slot"])) for _, plan in self.plays
                          for row in plan["assignments"].values()}, {("bundle_mib", "cost_mib", "index")})

    def test_the_file_taken_away_mid_request_ends_the_extra_tasks_and_not_the_request(self):
        self.canary(b01=4)
        seen = []
        real = self.slot_play

        def play(what, names, folder, extra, halt=None):
            if what == "general_slots" and len(self.plays) >= 4 and self.file.exists():
                self.file.unlink()
                seen.append(folder.name)
            return real(what, names, folder, extra, halt)
        with patch.object(manage, "play", play):
            out = self.submit()
        self.assertEqual(out["accepted"], self.tasks)
        self.assertGreater(self.most["b01"], 1)
        # Waves planned well after the file went: those planned before it may still have been starting.
        late = [found for found, name in zip(self.plays, self.folders) if name > "wave-%04d" % (int(seen[0][5:]) + 3)]
        self.assertTrue(late)
        self.assertEqual({what for what, _ in self.plays}, {"general_slots"})     # still the slot worker
        self.assertEqual({row["slot"]["index"] for _, plan in late for row in plan["assignments"].values()}, {0})

    def test_a_chore_takes_a_listed_board_only_when_it_has_no_task(self):
        self.canary(b01=3)
        self.default = .3
        took = []

        def chores(busy, claim, unclaim):
            for name in ("b01",):
                if claim(name):
                    with self.lock:
                        took.append(dict(self.now.get(name, {})))
                    unclaim(name)
        self.hooks.chores = chores
        with patch.object(flow, "CHORES_EVERY", .01):
            self.submit()
        self.assertTrue(all(not held for held in took))

    def test_a_request_in_slots_needs_continuous_dispatch(self):
        self.canary(b01=2)
        with self.assertRaisesRegex(ValueError, "continuous dispatch"):
            job.submit({}, self.audit, FOLDER, NAME)


if __name__ == "__main__":
    unittest.main()

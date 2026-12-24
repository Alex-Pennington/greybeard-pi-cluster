"""A task's private input on the Pi lane: the contract, the controller's store, the worker and the play.

Marker data only: every "recording" here is random text made by the test. The worker, general.yml and
general_stop.py are the real ones, run as processes on this host with a real slot in tmpfs. What stands in for a
board: its name, machine, lock folder and health readings (SHIM), and a local connection instead of SSH.
Not shown here: a board that loses power (its RAM goes with it), a kernel that dies, and a connection lost for good.
"""
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import secrets
import shutil
import signal
import subprocess
import sys
import time
import unittest
from unittest.mock import patch
import zipfile

import yaml

import general_job as job
import spool

from test_general_job import BINARY, NAME, Staged, dump, issue1_shaped

HERE = Path(__file__).resolve().parent
ANSIBLE = os.environ.get("GREYBEARD_ANSIBLE") or shutil.which("ansible-playbook")
BOARDS = ("gb-000000000001", "gb-000000000002")
SMOKE = "smoke/110B-C-3200VL-awgn/d1c1"
HOMES = ("/dev/shm", "/tmp", "/run/user/%d" % os.getuid())

# The task: says what it read, then ends as asked. It never writes what it read.
TASK = """import hashlib, os, pathlib, sys, time
kind, attempt, work = sys.argv[1:4]
raw = pathlib.Path(sys.argv[4]).read_bytes() if len(sys.argv) > 4 else b""
pathlib.Path(attempt, "out.txt").write_text("%d %s" % (len(raw), hashlib.sha256(raw).hexdigest()))
print("read", len(raw))
if raw:     # As open_segment.py does: a second name for the input in the task's own folder.
    os.link(sys.argv[4], pathlib.Path(work, "seg.wav"))
pathlib.Path(work, "up").touch()
if kind == "hang":
    time.sleep(60)
sys.exit(3 if kind == "fail" else 0)
"""

SHIM = """
NAME = sys.argv[3]
platform.machine = lambda: "aarch64"
platform.node = lambda: NAME
RUN = Path(%r) / NAME
health = lambda: dict(flags="throttled=0x0", power=dict(uptime=1000.0), utc=time.time(), temp=40000,
                      available=%d, swap=0, carrier=1)
one_slot = slot     # Two boards on one host: a slot each.
slot = lambda token, cleanup: one_slot(hashlib.md5((token + NAME).encode()).hexdigest(), cleanup)

"""


def small(kinds, inputs=()):
    """A manifest of one group a kind, each with one task; inputs: {kind: raw bytes}. The first is the smoke task."""
    spec = issue1_shaped()
    spec["tasks"], spec["commands"] = [], {}
    for kind in kinds:
        task = dict(id=SMOKE if not spec["tasks"] else kind + "/1", group=kind, seed=1)
        argv = ["/usr/bin/python3", "-I", "run.py", kind, "{attempt_dir}", "{work_dir}"]
        if kind in inputs:
            task["input"] = dict(sha256=job.sha(inputs[kind]), bytes=len(inputs[kind]))
            argv.append("{input}")
        spec["tasks"].append(task)
        spec["commands"][kind] = dict(argv=argv, exit_codes=[0])
    spec["verifier"]["argv"] = ["/usr/bin/python3", "-I", "verify_task.py"]
    spec["resources"].update(peak_ram_mib=128, scratch_mib=16, timeout_seconds=60, min_available_mib=300)
    return spec


class Case(Staged):
    def setUp(self):
        super().setUp()
        self.marker = "MARKER-" + secrets.token_hex(12)
        self.raw_input = (self.marker + "\n").encode() * 5000
        self.source = self.root / "private" / ("on-air-%s.wav" % secrets.token_hex(8))
        self.source.parent.mkdir()
        self.source.write_bytes(self.raw_input)
        self.store = self.root / "inputs"

    def install(self, spec):
        """Register a manifest whose bundle holds the task, and stage the bundle."""
        with zipfile.ZipFile(self.bundle, "w") as z:
            z.writestr("build/m110_tx", BINARY)
            z.writestr("verify_task.py", "raise SystemExit(0)\n")
            z.writestr("run.py", TASK)
        spec["bundle"]["sha256"] = job.digest(self.bundle)
        raw = dump(spec)
        (self.root / "workloads" / NAME / "job.yaml").write_bytes(raw)
        job.REGISTRY[NAME] = job.sha(raw)
        job.stage(NAME, self.bundle)
        return job.approved(NAME)[0]


class Contract(unittest.TestCase):
    def refused(self, why, change, kinds=("ok",), arch=None):
        spec = small(kinds, {"ok": b"x"})
        change(spec)
        with self.assertRaisesRegex(ValueError, why):
            job.load(dump(spec))

    def test_a_declared_input_loads(self):
        spec = job.load(dump(small(("ok", "fail"), {"ok": b"x"})))
        self.assertEqual(job.declared_inputs(spec), {job.sha(b"x"): 1})

    def test_its_form_and_size(self):
        good = job.sha(b"x")
        for bad in (None, good, {}, dict(sha256=good), dict(sha256=good, bytes=1, name="a.wav"),
                    dict(sha256=good.upper(), bytes=1), dict(sha256="../x", bytes=1), dict(sha256=good, bytes=0),
                    dict(sha256=good, bytes=True), dict(sha256=good, bytes="1"),
                    dict(sha256=good, bytes=job.INPUT_BYTES[1] + 1)):
            with self.subTest(bad):
                self.refused("A task input is", lambda s: s["tasks"][0].update(input=bad))

    def test_one_hash_has_one_size(self):
        self.refused("A task input is", lambda s: s["tasks"].append(
            dict(s["tasks"][0], id="again", input=dict(s["tasks"][0]["input"], bytes=2))))

    def test_the_placeholder_and_the_input_go_together(self):
        self.refused("Unknown placeholder input", lambda s: s["tasks"][0].pop("input"))
        self.refused("uses {input}", lambda s: s["commands"]["ok"]["argv"].pop())
        self.refused("Unknown placeholder input",
                     lambda s: s["tasks"].append(dict(id="without", group="ok", seed=1)))
        self.refused("Unknown placeholder input", lambda s: s["verifier"]["argv"].append("{input}"))

    def test_the_floor_covers_task_input_and_reserve(self):
        def sized(mib):
            def change(spec):
                spec["tasks"][0]["input"]["bytes"] = mib << 20
            return change
        spec = small(("ok",), {"ok": b"x"})
        sized(44)(spec)                     # 128 + 128 + 44 = 300
        job.load(dump(spec))
        self.refused("min_available_mib must cover", sized(45))

    def test_an_x86_job_with_an_input_is_refused_by_name(self):
        def x86(spec):
            spec["build"]["architecture"] = spec["target"]["architecture"] = "x86_64"
        self.refused("the x86 lane cannot deliver or delete a private input", x86)

    def test_a_job_without_an_input_is_unchanged(self):
        spec = job.load(dump(issue1_shaped()))
        row = job.assignment("n", spec["tasks"][0], spec, dict(boot="b"))
        self.assertEqual(set(row), {"name", "boot", "task", "key", "argv", "exit_codes", "limits", "tolerate_power"})
        plan = job.options(Path("/r"), "a" * 64, {"n": row}, "/b.zip")
        self.assertEqual(set(plan), {"ticket", "assignments", "artifact", "bundle", "action", "run"})


class Store(Case):
    def setUp(self):
        super().setUp()
        self.spec = self.install(small(("ok", "fail"), {"ok": self.raw_input}))
        self.sha = job.sha(self.raw_input)

    def cli(self, *sources):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = job.stage_inputs(NAME, list(sources))
        self.assertNotIn(self.source.name, out.getvalue() + err.getvalue())
        self.assertNotIn(str(self.source.parent), out.getvalue() + err.getvalue())
        self.assertNotIn(self.marker, out.getvalue() + err.getvalue())
        return code, out.getvalue(), err.getvalue()

    def test_a_good_input_is_stored_under_its_hash_for_the_owner_only(self):
        os.umask(os.umask(0o022))
        self.assertEqual(self.cli(str(self.source)), (0, self.sha + "\n", ""))
        self.assertEqual([p.name for p in self.store.iterdir()], [self.sha])
        self.assertEqual(self.store.stat().st_mode & 0o777, 0o700)
        self.assertEqual((self.store / self.sha).stat().st_mode & 0o777, 0o600)
        self.assertEqual((self.store / self.sha).read_bytes(), self.raw_input)
        self.assertEqual(self.cli(str(self.source))[0], 0)      # Again: the same.

    def test_a_wrong_a_missing_and_a_too_large_file_store_nothing_and_name_nothing(self):
        gone = self.source.with_name("gone-" + self.source.name)
        for source, why in ((self.root / "bundle.zip", "not one the job file declares"), (gone, "cannot be read"),
                            (self.source.parent, "cannot be read")):
            code, out, err = self.cli(str(source))
            self.assertEqual((code, out), (1, ""))
            self.assertIn("input 1 refused: The input " + ("is " if "not one" in why else "") + why, err)
        with patch.object(job, "INPUT_BYTES", (1, 1000)):
            self.assertIn("larger than", self.cli(str(self.source))[2])
        self.assertEqual(list(self.store.iterdir()), [])

    def test_a_store_open_to_others_is_refused(self):
        self.store.mkdir(mode=0o755)
        self.store.chmod(0o755)
        self.assertIn("not a private folder", self.cli(str(self.source))[2])

    def test_a_job_without_inputs_stages_none(self):
        self.install(small(("ok",)))
        self.assertIn("declares no task input", self.cli(str(self.source))[2])

    def test_enqueue_refuses_until_every_input_is_there(self):
        with self.assertRaisesRegex(ValueError, "1 declared inputs are not staged"):
            spool.enqueue("policy", workload=NAME)
        self.assertFalse((self.root / "requests").exists())
        job.stage_input(NAME, self.source)
        pin = job.fingerprint("policy", NAME)
        self.assertEqual(spool.enqueue("policy", workload=NAME)["status"], "queued")
        (self.store / self.sha).write_bytes(b"short")
        self.assertRaises(ValueError, job.fingerprint, "policy", NAME)
        job.stage_input(NAME, self.source)
        self.assertEqual(job.fingerprint("policy", NAME), pin)

    def test_delete_by_job_by_hash_and_all(self):
        for which in ([NAME], [self.sha], ["--all"]):
            job.stage_input(NAME, self.source)
            self.assertEqual(job.delete_inputs(which), 1, which)
            self.assertEqual(list(self.store.iterdir()), [])
            self.assertRaises(ValueError, job.fingerprint, "policy", NAME)
        self.assertEqual(job.delete_inputs([self.sha]), 0)
        for bad in ([], ["../../x"], [self.sha, "x"]):
            self.assertRaises(ValueError, job.delete_inputs, bad)


class Stage(Case):
    def test_a_removed_verifier_copy_is_made_again(self):
        """On 2026-12-24 a clean-up removed it, the controller remembered it, and every receipt was rejected."""
        spec = self.install(small(("ok",)))
        stage = self.root / "stage"
        stage.mkdir()
        with patch.object(job, "STAGE", stage):
            call = lambda: job.staged_bundle(str(job.bundle_path(NAME, spec)), spec["bundle"]["sha256"])
            first = call()
            self.assertEqual(call(), first)
            for folder in (first, *(p for p in first.rglob("*") if p.is_dir())):
                folder.chmod(0o755)
            shutil.rmtree(first)
            self.assertTrue((call() / "run.py").is_file())


class Board(Case):
    """The real worker, started with general.yml's argv, on a real tmpfs slot."""
    available = 600000

    def setUp(self):
        super().setUp()
        self.code = self.root / "provision"
        self.code.mkdir()
        for name in ("general.yml", "power_window.py", "general_stop.yml", "general_stop.py"):
            shutil.copy(HERE / name, self.code)
        self.shim(self.available)
        for name in BOARDS:
            (self.root / "run" / name / str(os.getuid())).mkdir(parents=True)
        self.job_root = self.root / "jobs" / "r"
        self.job_root.mkdir()
        self.token = job.sha(str(self.job_root).encode())[:32]
        self.boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        self.addCleanup(self.sweep)

    def shim(self, available):
        head, tail = (HERE / "general_worker.py").read_text().split('if __name__ == "__main__":')
        (self.code / "general_worker.py").write_text(
            head + SHIM % (str(self.root / "run"), available) + 'if __name__ == "__main__":' + tail)

    def slots(self):
        """This test's slots, by board."""
        return {n: path for n in BOARDS for home in HOMES
                if (path := Path(home, "gb-general-" + hashlib.md5((self.token + n).encode()).hexdigest())).exists()}

    def sweep(self):
        self.stop()
        for path in self.slots().values():
            shutil.rmtree(path, ignore_errors=True)

    def stop(self):
        return subprocess.run([sys.executable, "-I", "-B", "-", self.token], capture_output=True, text=True,
                              input=(HERE / "general_stop.py").read_text(), timeout=40).returncode

    def rows(self, spec, *kinds):
        by_group = {t["group"]: t for t in spec["tasks"]}
        return {n: job.assignment(n, by_group[k], spec, dict(boot=self.boot)) for n, k in zip(BOARDS, kinds)}

    def start(self, action, row, name=BOARDS[0]):
        proc = subprocess.Popen(["/usr/bin/python3", "-I", "-B", "-", action, self.token, name, self.boot,
                                 job.digest(self.bundle), json.dumps(row)], stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        proc.stdin.write((self.code / "power_window.py").read_text() + "\n" + (self.code / "general_worker.py").read_text())
        proc.stdin.close()
        proc.stdin = None
        return proc

    def call(self, action, row):
        proc = self.start(action, row)
        out, err = proc.communicate(timeout=90)
        self.assertNotIn(self.marker, out + err)
        return proc.returncode, out.strip(), err

    def stage(self, row, raw=None):
        """What the play does between reserve and run."""
        code, out, err = self.call("reserve", row)
        self.assertEqual(code, 0, err)
        shutil.copy(self.bundle, out + "/bundle.zip")
        if raw is not None:
            Path(out, "input-" + row["key"]).write_bytes(raw)
        return Path(out)

    def found(self, *folders):
        """Files under these folders, archive members included, that hold the marker or the source's name."""
        hits = []
        needles = (self.marker.encode(), self.source.name.encode(), self.source.stem.encode())
        for folder in folders:
            for path in Path(folder).rglob("*"):
                if path.is_symlink() or not path.is_file():
                    continue
                blobs = {str(path): path.read_bytes()}
                if zipfile.is_zipfile(path):
                    with zipfile.ZipFile(path) as z:
                        blobs.update({"%s:%s" % (path, n): z.read(n) for n in z.namelist()})
                hits += [n for n, raw in blobs.items() if any(x in raw or x in n.encode() for x in needles)]
        return hits

    def receipt(self, slot):
        with zipfile.ZipFile(slot / "receipt.zip") as z:
            return json.loads(z.read("metrics.json")), {n: z.read(n) for n in z.namelist()}

    def wait_up(self):
        deadline = time.monotonic() + 60
        while not any(list(s.glob("*/scratch/up")) for s in self.slots().values()):
            self.assertLess(time.monotonic(), deadline, "the task never started")
            time.sleep(.05)


class Worker(Board):
    def one(self, kind, raw=None, **resources):
        spec = small((kind,), {kind: self.raw_input})
        spec["resources"].update(resources)
        row = self.rows(self.install(spec), kind)[BOARDS[0]]
        slot = self.stage(row, self.raw_input if raw is None else raw)
        code, out, err = self.call("run", row)
        self.assertEqual(list(slot.glob("input-*")), [])
        self.assertEqual(self.found(slot), [])
        return (code, *self.receipt(slot))

    def test_a_good_input_is_read_and_gone_before_the_receipt_leaves(self):
        code, row, z = self.one("ok")
        self.assertEqual((code, row.get("failure")), (0, None), row.get("reason"))
        self.assertEqual(row["input"], job.sha(self.raw_input))
        self.assertEqual(z["attempt/out.txt"].decode(), "%d %s" % (len(self.raw_input), row["input"]))

    def test_a_failed_task(self):
        code, row, _ = self.one("fail")
        self.assertEqual((code, row["reason"]), (2, "Exit status outside the declared codes"))

    def test_a_timeout(self):
        code, row, _ = self.one("hang", timeout_seconds=2)
        self.assertEqual((code, row["reason"]), (2, "Timeout"))

    def test_a_wrong_hash_and_a_wrong_size_never_start_the_task(self):
        for raw, why in ((self.raw_input[:-1] + b"X", "Input digest"), (self.raw_input + b"X", "Input size")):
            code, row, z = self.one("ok", raw)
            self.assertEqual((code, row["reason"]), (2, why))
            self.assertNotIn("attempt/out.txt", z)

    def test_a_missing_input_never_starts_the_task(self):
        row = self.rows(self.install(small(("ok",), {"ok": self.raw_input})), "ok")[BOARDS[0]]
        slot = self.stage(row)
        self.assertEqual(self.call("run", row)[0], 2)
        receipt, z = self.receipt(slot)
        self.assertEqual(receipt["reason"], "Input missing")
        self.assertNotIn("attempt/out.txt", z)

    def test_a_stopped_task_leaves_no_input_and_no_receipt(self):
        row = self.rows(self.install(small(("hang",), {"hang": self.raw_input})), "hang")[BOARDS[0]]
        slot = self.stage(row, self.raw_input)
        proc = self.start("run", row)
        self.wait_up()
        self.assertTrue(list(slot.glob("input-*")))
        self.assertEqual(self.stop(), 0)
        proc.communicate(timeout=30)
        self.assertEqual(proc.returncode, -signal.SIGINT)
        self.assertEqual((list(slot.glob("input-*")), self.found(slot)), ([], []))
        self.assertFalse((slot / "receipt.zip").exists())

    def test_the_next_reserve_and_the_requests_cleanup_remove_what_a_cut_off_task_left(self):
        row = self.rows(self.install(small(("ok",), {"ok": self.raw_input})), "ok")[BOARDS[0]]
        slot = self.stage(row, self.raw_input)
        upload = slot / "ansible-tmp-1"
        upload.mkdir()
        (upload / "source").write_bytes(self.raw_input)
        work = slot / "tmpabc" / "scratch"      # A killed worker's folder, with the task's own copy.
        work.mkdir(parents=True)
        (work / "copy").write_bytes(self.raw_input)
        plain = {k: v for k, v in row.items() if k != "input"}      # Also when the next task has no input.
        self.assertEqual(self.call("reserve", plain)[0], 0)
        self.assertEqual(self.found(slot), [])
        self.assertTrue((slot / "bundle.zip").is_file())
        self.stage(row, self.raw_input)
        self.assertEqual(self.call("cleanup", dict(boot="-"))[0], 0)
        self.assertEqual(self.slots(), {})

    def test_the_memory_check_counts_the_input(self):
        spec = self.install(small(("ok",), {"ok": b"x"}))
        row = self.rows(spec, "ok")[BOARDS[0]]
        self.shim((128 + 128 + 100) * 1024)
        for mib, code in ((100, 0), (101, 1)):
            row["input"]["bytes"] = mib << 20
            self.assertEqual(self.call("reserve", row)[0], code, mib)

    def test_an_assignment_that_names_another_file_is_refused(self):
        row = self.rows(self.install(small(("ok",), {"ok": self.raw_input})), "ok")[BOARDS[0]]
        for change in (dict(key="../x"), dict(input=dict(row["input"], name="x")), dict(input="x")):
            self.assertNotEqual(self.call("reserve", dict(row, **change))[0], 0)

    def test_a_task_without_an_input_has_the_same_receipt_as_before(self):
        row = self.rows(self.install(small(("ok",))), "ok")[BOARDS[0]]
        slot = self.stage(row)
        self.assertEqual(self.call("run", row)[0], 0)
        self.assertEqual(set(self.receipt(slot)[0]), {
            "name", "boot", "task", "key", "argv", "bundle", "arch", "python", "kernel", "samples", "tolerate_power",
            "affinity", "started", "wall", "finished", "exit", "rss_kib", "polls", "cpu_seconds", "output_bytes"})


class Playbook(unittest.TestCase):
    def test_every_task_hides_its_data_and_the_input_steps_need_an_input(self):
        def walk(tasks):
            for task in tasks:
                if "block" in task:
                    yield from walk(task["block"] + task.get("always", []))
                else:
                    yield task
        tasks = list(walk(yaml.safe_load((HERE / "general.yml").read_text())[0]["tasks"]))
        self.assertTrue(all(t["no_log"] is True for t in tasks))
        mine = [t for t in tasks if "private input" in t["name"]]
        self.assertEqual(len(mine), 2)
        self.assertTrue(all("['input'] is defined" in t["when"] for t in mine))


@unittest.skipUnless(ANSIBLE, "Ansible is not installed on this host")
class Play(Board):
    """The real general.yml under the real Ansible, over a local connection."""

    def setUp(self):
        super().setUp()
        self.home = self.root / "ansible-home"
        self.home.mkdir()
        self.count = 0

    def begin(self, spec, *kinds):
        """Stage the inputs and start the play. (folder, plan, process)."""
        for _ in job.declared_inputs(spec):
            job.stage_input(NAME, self.source)
        return self.launch(spec, NAME, self.rows(spec, *kinds))

    def launch(self, spec, name, plan):
        """Write the plan as a wave does and start the play."""
        folder = self.job_root / ("wave-%04d" % self.count)
        self.count += 1
        folder.mkdir()
        (folder / "plan").write_text(json.dumps(job.options(
            self.job_root, spec["bundle"]["sha256"], plan, job.bundle_path(name, spec))))
        hosts = self.root / "hosts"
        hosts.write_text("[workers]\n" + "".join("%s ansible_connection=local\n" % n for n in BOARDS))
        env = dict(os.environ, ANSIBLE_CONFIG=str(HERE / "dispatch.cfg"), ANSIBLE_HOME=str(self.home),
                   ANSIBLE_LOCAL_TEMP=str(self.home / "tmp"), ANSIBLE_NOCOLOR="1", PYTHONUNBUFFERED="1")
        log = (folder / "log").open("wb")
        self.addCleanup(log.close)
        return folder, plan, subprocess.Popen(
            [ANSIBLE, "-vvv", "-i", str(hosts), str(self.code / "general.yml"), "--limit", ",".join(plan),
             "-e", "evidence_dir=" + str(folder), "-e", "@" + str(folder / "plan")],
            cwd=self.root, env=env, stdout=log, stderr=log)

    def clean(self, folder):
        """No input in any slot, and neither the marker nor the source's name anywhere but the source and store."""
        for slot in self.slots().values():
            self.assertEqual(list(slot.glob("input-*")), [])
        self.assertEqual(self.found(folder, self.home, *self.slots().values()), [])

    def log(self, folder):
        return (folder / "log").read_text(errors="replace")

    def verified(self, folder, name, plan, spec):
        stage = self.root / "stage"
        stage.mkdir(exist_ok=True)
        with patch.object(job, "STAGE", stage), patch.object(job, "sandbox", return_value=0):
            return job.verify(folder / (name + ".zip"), plan[name], spec, job.bundle_path(NAME, spec))

    def test_each_board_gets_its_own_input_only_and_the_receipt_verifies(self):
        spec = self.install(small(("ok", "plain"), {"ok": self.raw_input}))
        folder, plan, play = self.begin(spec, "ok", "plain")
        self.assertEqual(play.wait(180), 0, self.log(folder)[-3000:])
        self.clean(folder)
        row = self.verified(folder, BOARDS[0], plan, spec)
        self.assertEqual(row["input"], job.sha(self.raw_input))
        self.assertNotIn("input", self.verified(folder, BOARDS[1], plan, spec))
        with zipfile.ZipFile(folder / (BOARDS[1] + ".zip")) as z:
            self.assertTrue(z.read("attempt/out.txt").startswith(b"0 "))
        other = dict(plan[BOARDS[0]], input=dict(sha256="0" * 64, bytes=1))
        with self.assertRaisesRegex(ValueError, "Input differs from the manifest"):
            self.verified(folder, BOARDS[0], {BOARDS[0]: other}, spec)
        self.assertRaisesRegex(ValueError, "Input hash", job.metrics, dict(row, input="0" * 64), plan[BOARDS[0]], spec)
        del row["input"]
        self.assertRaisesRegex(ValueError, "Input hash", job.metrics, row, plan[BOARDS[0]], spec)

    def test_a_job_without_an_input_passes_over_both_input_steps(self):
        spec = self.install(small(("plain",)))
        folder, plan, play = self.begin(spec, "plain")
        self.assertEqual(play.wait(180), 0, self.log(folder)[-3000:])
        self.assertNotIn("inputs", json.loads((folder / "plan").read_text()))
        self.assertNotIn("input", self.verified(folder, BOARDS[0], plan, spec))
        self.assertEqual(self.log(folder).count("skipping: [%s]" % BOARDS[0]), 3)    # The probe's copy, and ours.

    def test_a_failed_task_and_a_timeout(self):
        for kind, seconds in (("fail", 60), ("hang", 2)):
            with self.subTest(kind):
                spec = small((kind,), {kind: self.raw_input})
                spec["resources"]["timeout_seconds"] = seconds
                folder, _, play = self.begin(self.install(spec), kind)
                self.assertNotEqual(play.wait(180), 0)
                self.assertTrue((folder / (BOARDS[0] + ".zip")).is_file())
                self.clean(folder)

    def test_a_stored_file_that_changed_fails_on_the_board(self):
        spec = self.install(small(("ok",), {"ok": self.raw_input}))
        real = job.stage_input

        def spoiled(name, source):
            path = job.input_path(real(name, source))
            path.write_bytes(self.raw_input[:-1] + b"X")
        with patch.object(job, "stage_input", spoiled):
            folder, _, play = self.begin(spec, "ok")
        self.assertNotEqual(play.wait(180), 0)
        with zipfile.ZipFile(folder / (BOARDS[0] + ".zip")) as z:
            self.assertEqual(json.loads(z.read("metrics.json"))["reason"], "Input digest")
        self.clean(folder)

    def test_a_file_gone_from_the_store_names_nothing_and_leaves_nothing(self):
        spec = self.install(small(("ok",), {"ok": self.raw_input}))
        with patch.object(job, "stage_input"):
            folder, _, play = self.begin(spec, "ok")
        self.assertNotEqual(play.wait(180), 0)
        self.assertFalse((folder / (BOARDS[0] + ".zip")).exists())
        self.clean(folder)

    def test_a_stopped_request(self):
        spec = self.install(small(("hang",), {"hang": self.raw_input}))
        folder, _, play = self.begin(spec, "hang")
        self.wait_up()
        self.assertEqual(self.stop(), 0)
        self.assertNotEqual(play.wait(180), 0)
        self.assertFalse((folder / (BOARDS[0] + ".zip")).exists())
        self.clean(folder)

    def test_a_killed_workers_input_goes_with_the_play_and_its_folder_with_the_next_reserve(self):
        spec = self.install(small(("hang",), {"hang": self.raw_input}))
        folder, plan, play = self.begin(spec, "hang")
        self.wait_up()
        needle = b"\0run\0" + self.token.encode() + b"\0"
        killed = 0
        for entry in Path("/proc").iterdir():
            try:
                if entry.name.isdigit() and b"-\0run\0" + self.token.encode() in (raw := (entry / "cmdline").read_bytes()) \
                        and needle in raw and raw.startswith(b"/usr/bin/python3\0-I\0-B\0-\0"):
                    os.kill(int(entry.name), signal.SIGKILL)
                    killed += 1
            except OSError:
                pass
        self.assertEqual(killed, 1)
        self.assertNotEqual(play.wait(180), 0)
        for slot in self.slots().values():
            self.assertEqual(list(slot.glob("input-*")), [])
        self.stop()                             # The task outlived its worker.
        self.assertEqual(self.call("reserve", plan[BOARDS[0]])[0], 0)
        self.clean(folder)


if __name__ == "__main__":
    unittest.main()

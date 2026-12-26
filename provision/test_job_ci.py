"""Offline tests of the build-and-measure step. Docker, systemd and the verifier sandbox are replaced; the task
itself and the example's verifier really run."""
import contextlib
import http.server
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
import zipfile

import yaml

import general_job
import job_ci
import submission
import submit

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
NAME = "cluster/foo"
WORKFLOW = yaml.safe_load((ROOT / submit.WORKFLOW).read_bytes())


def bare(places, limits, arm, loopback):
    """The task without its sandbox."""
    return [sys.executable, "-I", str(HERE / "job_ci.py"), "task", str(places["out"] / "spec.json")]


class Measure(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "repo"
        self.out, self.stage = Path(tmp.name) / "out", Path(tmp.name) / "stage"
        self.stage.mkdir()
        (self.root / "workloads").mkdir(parents=True)
        os.symlink(ROOT / "workloads/_template", self.root / "workloads/_template")
        with contextlib.redirect_stdout(io.StringIO()):
            submit.new(NAME, self.root)
        self.job = self.root / "workloads" / NAME
        for args in ((job_ci, "sandbox_argv", bare), (job_ci, "image", lambda: None), (general_job, "STAGE", self.stage),
                     (general_job, "preflight", lambda: None), (general_job, "sandbox", self.sandbox)):
            fake = patch.object(*args)
            fake.start()
            self.addCleanup(fake.stop)
        # On a Pi the attempt lies beside the bundle; `task` gets the same paths without a container.
        real = job_ci.attempt

        def attempt(spec, row, limits, work):
            with patch.object(general_job, "arch", return_value=general_job.X86):
                return real(spec, row, limits, work)
        fake = patch.object(job_ci, "attempt", attempt)
        fake.start()
        self.addCleanup(fake.stop)

    def sandbox(self, places, spec):
        argv = json.loads((places["attempt"] / "argv.json").read_text())
        argv = [w.replace("/verify/attempt", str(places["attempt"] / "attempt")) for w in argv]
        return subprocess.run(argv, cwd=places["bundle"], stdout=subprocess.DEVNULL).returncode

    def bundle(self):
        subprocess.run(["bash", str(self.job / "build.sh")], check=True, env=dict(os.environ, OUT=str(self.out.parent)))
        return self.out.parent / "foo.zip"

    def measure(self):
        with contextlib.redirect_stdout(io.StringIO()):
            return job_ci.measure(NAME, self.bundle(), self.out, "a" * 40, self.root)

    def edit(self, old, new, file="job.yaml"):
        text = (self.job / file).read_text()
        self.assertIn(old, text)
        (self.job / file).write_text(text.replace(old, new))

    def body(self, code):
        """Another task that does what `code` says."""
        (self.job / "task.py").write_text("import sys, os, time\nA = sys.argv[sys.argv.index('--attempt-dir') + 1]\n"
                                          "W = sys.argv[sys.argv.index('--work-dir') + 1]\n" + code + "\n")

    def test_the_example_passes_and_its_notes_come_back(self):
        self.assertEqual(self.measure(), [])
        with contextlib.redirect_stdout(io.StringIO()) as said:
            job_ci.say("result", NAME, self.out)
            job_ci.say("smoke", NAME, self.out)
        rows = [dict(title=line.split("title=")[1].split("::")[0], message=line.split("::", 2)[2].replace("%25", "%"),
                     job="measure " + NAME)
                for line in said.getvalue().splitlines()]
        found = submission.notes(rows)[NAME]
        self.assertEqual(found["result"]["cases"], {"good": "accept", "wrong-sum": "reject", "other-task": "reject", "no-result": "reject"})
        self.assertEqual(found["result"]["bundle"], general_job.digest(self.bundle()))
        self.assertEqual(found["smoke"]["result.json"], (self.job / "qualify/good/result.json").read_bytes())
        self.assertEqual(submission.measured(NAME, general_job.load((self.job / "job.yaml").read_bytes()), found["result"]), [])

    def test_the_build_is_reproducible(self):
        first = self.bundle().read_bytes()
        os.utime(self.job / "task.py", (1, 1))
        self.assertEqual(self.bundle().read_bytes(), first)

    def test_what_a_task_does_wrong(self):
        for code, words in (("sys.exit(3)", "ended with status 3"), ("print('no such thing'); sys.exit(1)", "no such thing"),
                            ("b = bytearray(100 << 20)\ntime.sleep(.5)", "Raise it to about"),
                            ("open(A + '/x', 'wb').write(bytes(2 << 20))", "output_mib"),
                            ("os.symlink('/etc/passwd', A + '/result.json')", "missing or is not JSON"),
                            ("open(A + '/a b', 'w')", "name the runner does not take"),
                            ("if not os.fork():\n    os.setsid()\n    time.sleep(30)", "left 1 process")):
            with self.subTest(words):
                self.body(code)
                self.assertIn(words, " ".join(self.measure()))

    def test_a_task_over_the_most_a_job_may_have(self):
        # A small ceiling: the largest child a process ever waited for stays in its RUSAGE_CHILDREN, and other
        # modules of this suite read that figure against 448 MiB.
        self.body("b = bytearray(200 << 20)\ntime.sleep(.5)")
        with patch.dict(general_job.LIMITS, peak_ram_mib=(16, 160)), patch.dict(general_job.X86_LIMITS, peak_ram_mib=(16, 160)):
            self.assertIn("needs more than 160 MiB", " ".join(self.measure()))

    def test_a_task_that_a_slot_would_stop(self):
        self.edit("architecture: arm64", "architecture: x86_64")
        for code, words in (("import subprocess\nsubprocess.run(['/usr/bin/python3', '-c', ''])", "On x86_64 it can start only programs of the bundle"),
                            ("import multiprocessing\nmultiprocessing.Lock()", "Permission"),
                            ("open('/proc/stat')", "Permission"), ("open('/dev/shm/x', 'w')", "Permission")):
            with self.subTest(code):
                self.body(code)
                self.assertIn(words, " ".join(self.measure()))
        self.body("if not os.fork():\n    os._exit(0)\nos.wait()\nopen('/proc/meminfo').read()\nprint('end of it'); sys.exit(3)")
        self.assertIn("end of it", " ".join(self.measure()))

    def test_a_bundle_that_a_board_has_no_room_for(self):
        self.edit("min_available_mib: 256", "min_available_mib: 128")
        self.edit("peak_ram_mib: 64", "peak_ram_mib: 112")
        self.assertIn("the bundle 1, as the ZIP", " ".join(self.measure()))

    def test_a_timeout(self):
        self.edit("timeout_seconds: 60    # the task", "timeout_seconds: 1    # the task")
        self.body("time.sleep(30)")
        self.assertIn("longer than its timeout_seconds of 1", " ".join(self.measure()))

    def test_a_verifier_that_takes_anything_fails_its_cases(self):
        (self.job / "verify.py").write_text("print('fine')\n")
        faults = self.measure()
        self.assertEqual(len(faults), 3)
        self.assertIn("gave accept for case wrong-sum; cases.json expects reject. It printed: fine", faults[0])

    def test_a_bundle_without_a_file(self):
        self.edit("task.py verify.py <<", "task.py <<", "build.sh")
        self.assertIn("does not hold verify.py", " ".join(self.measure()))

    def test_a_bundle_that_a_review_could_not_read(self):
        self.edit("task.py verify.py <<P".replace("<<P", "<<"), "task.py verify.py made.py <<", "build.sh")
        (self.job / "made.py").write_bytes(b"x = 1 # \rimport os\n")
        self.assertIn("made.py: The file holds a lone carriage return", " ".join(self.measure()))

    def test_the_tasks_that_are_measured(self):
        spec = dict(smoke=dict(task="s"), tasks=[dict(id="a1", group="a"), dict(id="a2", group="a"), dict(id="s", group="s")]
                    + [dict(id="g%d" % n, group="g%d" % n) for n in range(6)])
        tasks, left = job_ci.chosen(spec)
        self.assertEqual([t["id"] for t in tasks], ["s", "a1", "g0", "g1", "g2", "g3"])
        self.assertEqual(left, ["g4", "g5"])


class Plan(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        (self.root / "workloads").mkdir()
        os.symlink(ROOT / "workloads/_template", self.root / "workloads/_template")
        self.new(NAME)

    def new(self, name):
        with contextlib.redirect_stdout(io.StringIO()):
            submit.new(name, self.root)
        self.add(name)

    def add(self, name):
        subprocess.run(["git", "-C", str(self.root), "add", "-f", "workloads/" + name], check=True)

    def plan(self, *names, **more):
        return job_ci.plan(["workloads/%s/job.yaml" % n for n in names], root=self.root, **more)

    def test_only_unpinned_jobs_are_built(self):
        matrix, faults = self.plan(NAME, "cluster/gone")
        self.assertEqual((matrix, faults), ([dict(name=NAME, job="foo", architecture="arm64",
                                                  command="bash workloads/cluster/foo/build.sh")], []))
        path = self.root / "workloads" / NAME / "job.yaml"
        path.write_text(submit.set_values(path.read_text(), {("source", "git_commit"): "a" * 40, ("bundle", "sha256"): "b" * 64}))
        self.assertEqual(self.plan(NAME), ([], []))
        self.assertEqual(len(self.plan(job=NAME)[0]), 1)        # a caller names its job

    def test_faults_stop_a_build(self):
        (self.root / "workloads" / NAME / "README.md").unlink()
        matrix, faults = self.plan(NAME)
        self.assertEqual((matrix, faults[0][0]), ([], NAME))

    def test_two_jobs_of_one_name(self):
        self.new("other/foo")
        self.assertIn("same last name", str(self.plan(NAME, "other/foo")[1]))


class Words(unittest.TestCase):
    def test_the_reason_of_a_failed_build(self):
        stamp = "2026-12-26T00:00:00.0000000Z "
        log = "\n".join(stamp + line for line in ("##[group]Run", "set -e", "##[endgroup]", "\x1b[31mtask.c:3: error\x1b[0m",
                                                  "##[error]Process completed with exit code 2.", "##[group]Post", "x"))
        self.assertEqual(job_ci.reason(log), "task.c:3: error\nProcess completed with exit code 2.")
        self.assertEqual(job_ci.reason(""), "(nothing)")

    def test_a_log_is_fetched_without_the_token(self):
        seen = []

        class Server(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append((self.path, self.headers.get("Authorization")))
                self.send_response(302 if self.path == "/log" else 200)
                self.send_header("Location", "http://%s/stored" % self.headers["Host"])
                self.end_headers()
                self.wfile.write(b"" if self.path == "/log" else b"\x1b[31mred")

            def log_message(self, *_):
                pass
        with http.server.HTTPServer(("127.0.0.1", 0), Server) as server:
            thread = threading.Thread(target=lambda: [server.handle_request() for _ in range(2)], daemon=True)
            thread.start()
            with patch.dict(os.environ, GH_TOKEN="t"), patch.object(job_ci, "API", "http://127.0.0.1:%d/" % server.server_port):
                self.assertEqual(job_ci.api("log"), "\x1b[31mred")
            thread.join(10)
        self.assertEqual(seen, [("/log", "Bearer t"), ("/stored", None)])

    def test_a_command_cannot_start_another(self):
        with contextlib.redirect_stdout(io.StringIO()) as said:
            job_ci.command("error", "a\n::set-output::b 5%", "t:1,2")
        self.assertEqual(said.getvalue(), "::error title=t%3A1%2C2::a%0A::set-output::b 5%25\n")

    def test_the_sandbox_has_no_network_and_two_writable_folders(self):
        places, limits = job_ci.layout(Path("/x"), True), dict(peak_ram_mib=64, timeout_seconds=60)
        argv = job_ci.sandbox_argv(places, limits, True, False)
        self.assertEqual(argv[argv.index("--network") + 1], "none")
        self.assertIn("--read-only", argv)
        self.assertIn("/x/bundle:/w/bundle:ro", argv)
        self.assertIn("%s:/ci:ro" % HERE, argv)      # with general_worker.py, for the loopback class
        argv = job_ci.sandbox_argv(job_ci.layout(Path("/x"), False), limits, False, False)
        for prop in ("PrivateNetwork=yes", "ProtectSystem=strict", "MemoryMax=128M",
                     "ReadWritePaths=/x/work/attempt /x/work/scratch /x/out"):
            self.assertIn(prop, argv)


class Workflow(unittest.TestCase):
    def test_shape(self):
        on = WORKFLOW[True]                     # YAML 1.1 reads the key `on` as true
        self.assertEqual(on["push"], {"branches-ignore": ["main"]})
        self.assertIn("workflow_dispatch", on)
        self.assertEqual(WORKFLOW["jobs"]["bundle"]["uses"], "./.github/workflows/build-bundle.yml")
        self.assertEqual(WORKFLOW["jobs"]["bundle"]["with"]["retention-days"], 90)
        text = (ROOT / submit.WORKFLOW).read_text()
        self.assertNotIn("secrets.", text)
        for line in text.splitlines():
            if "uses:" in line and "./" not in line:
                self.assertRegex(line, r"@[0-9a-f]{40} # v")
        for job in WORKFLOW["jobs"].values():   # nothing from the job reaches a shell except through env
            for step in job.get("steps", []):
                self.assertNotIn("${{", step.get("run", ""))


if __name__ == "__main__":
    unittest.main()

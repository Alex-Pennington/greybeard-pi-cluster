"""Offline tests for the general runner contract, pins, sandbox and receipts."""
import copy
import hashlib
import io
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import yaml

import general_job as job
import spool
import verify_sandbox

HERE = Path(__file__).resolve().parent
REAL_PREFLIGHT = job.preflight
NAME = "mars-suite/modem-110-short"
BINARY = b"\x7fELF fake aarch64 tool"


def issue1_shaped():
    """The #1 packet's shape in the runner contract: 274 tasks in four groups."""
    rows = [f"110A-2400L-row{i:02d}" for i in range(91)]
    tasks = [dict(id="smoke/110B-C-3200VL-awgn/d1c1", group="smoke", seed=[1, 1],
                  params=dict(row="110B-C-3200VL-awgn", seconds=30))]
    for group, extra in (("zero", "zero"), ("knownbad", "known-bad"), ("short", None)):
        for row in rows:
            params = dict(row=row, seconds=60)
            if extra:
                params["precheck"] = extra
            tasks.append(dict(id=f"{group}/{row}/d1c1", group=group, seed=[1, 1], params=params))
    run = ["/usr/bin/python3", "-I", "conformance/run_line.py", "{param.row}", "--build", "build",
           "--out", "{attempt_dir}/records", "--work", "{work_dir}", "--max-rss-mb", "512",
           "--seconds", "{param.seconds}", "--data-seed", "1", "--chan-seed", "1"]
    commands = {g: dict(argv=run + (["--precheck", "{param.precheck}"] if g in ("zero", "knownbad") else []),
                        exit_codes=[0, 1] if g == "short" else [0]) for g in ("smoke", "zero", "knownbad", "short")}
    return dict(
        schema_version=2, project="mars-suite", job_name="modem-110-short",
        source=dict(repository="https://github.com/example/modem", git_commit="3" * 40, working_directory="."),
        bundle=dict(sha256="0" * 64),
        build=dict(architecture="arm64", command="JOBS=1 sh build.sh build (cross-compiled, see README)",
                   binaries={"build/m110_tx": hashlib.sha256(BINARY).hexdigest()}),
        target=dict(architecture="arm64", os="Raspberry Pi OS Lite 64-bit Trixie", dependencies=["python3"]),
        tasks=tasks, commands=commands,
        smoke=dict(task=tasks[0]["id"], boards=1, expect_exit=0),
        verifier=dict(argv=["/usr/bin/python3", "-I", "verify_task.py", "--group", "{group}", "--row",
                            "{param.row}", "--data-seed", "1", "--chan-seed", "1", "--attempt-dir", "{attempt_dir}"],
                      accept_exit=[0], timeout_seconds=60, memory_mib=256),
        resources=dict(cpus=1, peak_ram_mib=512, scratch_mib=250, timeout_seconds=3600, output_mib=1,
                       min_available_mib=675, expected_seconds=900),
        outputs=["records/<row>__<class>__d1c1.json"],
        constraints=dict(offline=True, physical_rf=False, privileged_access=False))


def dump(spec):
    return yaml.safe_dump(spec, sort_keys=False).encode()


class Contract(unittest.TestCase):
    def test_issue1_shaped_file_is_accepted(self):
        spec = job.load(dump(issue1_shaped()))
        self.assertEqual(len(spec["tasks"]), 274)
        self.assertEqual({t["group"] for t in spec["tasks"]}, {"smoke", "zero", "knownbad", "short"})

    def test_template_is_rejected_until_filled(self):
        self.assertRaises(ValueError, job.load, (HERE.parent / "workloads/_template/job.yaml").read_bytes())

    def test_contract_violations(self):
        def mutate(change):
            spec = issue1_shaped()
            change(spec)
            return dump(spec)
        cases = {
            "shell string": lambda s: s["commands"]["smoke"].update(argv="python3 run.py; rm -rf ~"),
            "placeholder": lambda s: s["commands"]["zero"]["argv"].append("{controller_key}"),
            "unpinned binary": lambda s: s["commands"]["short"].update(argv=["build/other"], exit_codes=[0]),
            "absolute script": lambda s: s["commands"]["smoke"]["argv"].__setitem__(2, "/etc/x.py"),
            "parent path": lambda s: s["commands"]["smoke"]["argv"].__setitem__(2, "../x.py"),
            "duplicate id": lambda s: s["tasks"].append(dict(s["tasks"][1])),
            "smoke missing": lambda s: s["smoke"].update(task="nope"),
            "rf": lambda s: s["constraints"].update(physical_rf=True),
            "two cpus": lambda s: s["resources"].update(cpus=2),
            "memory": lambda s: s["resources"].update(peak_ram_mib=2048),
            "commit": lambda s: s["source"].update(git_commit="main"),
            "arch": lambda s: s["build"].update(architecture="x86_64"),
            "verifier binary": lambda s: s["verifier"].update(argv=["build/m110_tx"]),
            "extra section": lambda s: s.update(install="apt install x"),
            "schema 1": lambda s: s.update(schema_version=1),
            "seed from clock": lambda s: s["tasks"][0].update(seed="time"),
        }
        for label, change in cases.items():
            with self.subTest(label):
                self.assertRaises(ValueError, job.load, mutate(change))


class Staged(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.bundle = self.root / "bundle.zip"
        with zipfile.ZipFile(self.bundle, "w") as z:
            z.writestr("build/m110_tx", BINARY)
            z.writestr("verify_task.py", "raise SystemExit(0)\n")
            z.writestr("conformance/run_line.py", "print('ok')\n")
        spec = issue1_shaped()
        spec["bundle"]["sha256"] = job.digest(self.bundle)
        self.raw = dump(spec)
        folder = self.root / "workloads" / NAME
        folder.mkdir(parents=True)
        (folder / "job.yaml").write_bytes(self.raw)
        (self.root / "jobs").mkdir()
        for target, value in ((job, "WORKLOADS"), (job, "STORE"), (job, "REGISTRY"), (job, "POOL"), (spool, "POOL")):
            replacement = {"WORKLOADS": self.root / "workloads", "STORE": self.root / "store",
                           "REGISTRY": {NAME: hashlib.sha256(self.raw).hexdigest()}, "POOL": self.root}[value]
            p = patch.object(target, value, replacement)
            p.start()
            self.addCleanup(p.stop)



class Pins(Staged):
    def test_registry_and_manifest_pin(self):
        job.stage(NAME, self.bundle)
        first = job.fingerprint("policy", NAME)
        self.assertRaises(ValueError, job.approved, "other/workload")
        (self.root / "workloads" / NAME / "job.yaml").write_bytes(self.raw + b"# edited\n")
        self.assertRaises(ValueError, job.fingerprint, "policy", NAME)
        (self.root / "workloads" / NAME / "job.yaml").write_bytes(self.raw)
        self.assertEqual(job.fingerprint("policy", NAME), first)
        self.assertNotEqual(job.fingerprint("changed", NAME), first)

    def test_bundle_and_binary_pins(self):
        bad = self.root / "bad.zip"
        with zipfile.ZipFile(bad, "w") as z:
            z.writestr("build/m110_tx", b"tampered")
        self.assertRaises(ValueError, job.stage, NAME, bad)
        job.stage(NAME, self.bundle)
        stored = job.bundle_path(NAME, job.approved(NAME)[0])
        stored.write_bytes(b"swapped")
        self.assertRaises(ValueError, job.fingerprint, "policy", NAME)

    def test_fingerprint_rechecked_at_consume(self):
        job.stage(NAME, self.bundle)
        key = spool.enqueue("policy", workload=NAME)["id"]
        self.assertEqual(spool.get(key)["runner"], "general")
        with patch.object(job, "CODE", job.CODE + ("test_general_job.py",)):
            spool.consume("policy", {"a": ("ready", {}), "b": ("ready", {})}, None, None)
        self.assertEqual(spool.report(key)["status"], "failed")
        self.assertEqual(spool.report(key)["failure"], "reviewed build changed")
        self.assertRaises(ValueError, spool.enqueue, "policy", workload="other/workload")

    def test_receipt_first_wins(self):
        (self.root / "jobs/t/accepted").mkdir(parents=True)
        first, second = self.root / "one.zip", self.root / "two.zip"
        first.write_bytes(b"first")
        second.write_bytes(b"second")
        self.assertTrue(job.accept(self.root / "jobs/t", first, "k"))
        self.assertFalse(job.accept(self.root / "jobs/t", second, "k"))
        self.assertEqual((self.root / "jobs/t/accepted/k.zip").read_bytes(), b"first")


class Sandbox(unittest.TestCase):
    def test_systemd_properties(self):
        cmd = verify_sandbox.systemd_argv(Path("/s/bX"), Path("/s/aY"),
                                          ["/usr/bin/python3", "-I", "verify_task.py"], 60, 256)
        self.assertEqual(cmd[:2], ["/usr/bin/systemd-run", "--system"])
        props = [cmd[i + 1] for i, word in enumerate(cmd) if word == "-p"]
        for prop in ("DynamicUser=yes", "PrivateNetwork=yes", "IPAddressDeny=any", "ProtectSystem=strict",
                     "ProtectHome=yes", "NoNewPrivileges=yes", "MemoryMax=256M", "MemorySwapMax=0",
                     "RuntimeMaxSec=60", "BindReadOnlyPaths=/s/bX:/verify/bundle /s/aY/attempt:/verify/attempt"):
            self.assertIn(prop, props)
        self.assertFalse(any(p.startswith(("User=", "BindPaths=")) for p in props))
        self.assertEqual(cmd[cmd.index("--") + 1:], ["/usr/bin/python3", "-I", "verify_task.py"])

    def test_wrapper_rejects_other_commands(self):
        for argv in (["/bin/sh", "-c", "x"], ["/usr/bin/python3", "x.py"], ["/usr/bin/python3", "-I", "/etc/x"],
                     ["/usr/bin/python3", "-I", "../x.py"], ["/usr/bin/python3", "-I", "v.py", "a;b"]):
            with self.subTest(argv), patch("sys.stderr", io.StringIO()):
                self.assertRaises(SystemExit, verify_sandbox.check_argv, argv)

    def test_controller_calls_the_wrapper_through_sudo(self):
        with tempfile.TemporaryDirectory() as tmp:
            wrapper = Path(tmp) / "greybeard-verify"
            wrapper.write_bytes((HERE / "verify_sandbox.py").read_bytes())
            spec = job.load(dump(issue1_shaped()))
            dirs = dict(bundle=Path("/stage/b123456789"), attempt=Path("/stage/a987654321"))
            with patch.object(job, "WRAPPER", wrapper), patch("subprocess.run") as run:
                run.return_value.returncode = 0
                self.assertEqual(job.sandbox(dirs, spec), 0)
            self.assertEqual(run.call_args[0][0], ["/usr/bin/sudo", "-n", str(wrapper), "b123456789",
                                                   "a987654321", "60", "256"])
            wrapper.write_text("#!/bin/sh\nexec \"$@\"\n")
            with patch.object(job, "WRAPPER", wrapper):
                self.assertRaises(job.VerifierUnreachable, job.sandbox, dirs, spec)


class Waves(Staged):
    """End to end with a fake play: smoke first, ramp, yield, first receipt wins, publish."""

    def fake_play(self, what, names, folder, extra):
        self.plays.append(sorted(names))
        plan = json.loads((folder / "plan").read_bytes())
        if plan["action"] == "cleanup":
            return names
        for name, row in plan["assignments"].items():
            metrics = dict(name=name, boot=row["boot"], task=row["task"], key=row["key"], argv=row["argv"],
                           bundle=plan["artifact"], arch="aarch64", exit=0, affinity=[0], rss_kib=1000,
                           wall=2.0, polls=3, output_bytes=10, tolerate_power=row["tolerate_power"],
                           samples=[dict(flags="throttled=0x0", temp=50000, available=600000, swap=0,
                                         carrier=1)] * 2)
            with zipfile.ZipFile(folder / (name + ".zip"), "w") as z:
                z.writestr("attempt/exit", "0\n")
                z.writestr("attempt/records/r.json", "{}")
                z.writestr("metrics.json", json.dumps(metrics))
        return names

    def test_waves_until_complete(self):
        self.plays = []
        stage = self.root / "stage"
        stage.mkdir()
        spec = issue1_shaped()
        spec["tasks"] = spec["tasks"][:8]
        spec["commands"] = {g: spec["commands"][g] for g in ("smoke", "zero")}
        spec["bundle"]["sha256"] = job.digest(self.bundle)
        raw = dump(spec)
        (self.root / "workloads" / NAME / "job.yaml").write_bytes(raw)
        job.REGISTRY[NAME] = hashlib.sha256(raw).hexdigest()
        job.stage(NAME, self.bundle)
        job.staged_bundle.cache_clear()
        state = {n: ("ready", dict(boot="boot-" + n, available=800000)) for n in "abcdefgh"}
        audit = lambda names: (self.root, sorted(names))
        import manage
        key = spool.enqueue("policy", workload=NAME)["id"]
        with patch.object(manage, "play", self.fake_play), patch.object(job, "STAGE", stage), \
                patch.object(job, "sandbox", return_value=0), patch.object(job, "preflight"), \
                patch("subprocess.check_output", return_value="rev"):
            for _ in range(12):
                spool.consume("policy", state, audit, None)
                if spool.report(key)["status"] == "completed":
                    break
        report = spool.report(key)
        self.assertEqual(report["status"], "completed", report)
        self.assertEqual(report["attempts"], 1)
        self.assertEqual(self.plays[0], ["a"])           # smoke alone on one board
        self.assertEqual(len(self.plays[1]), 1)          # ramp: 1, then 4, ...
        self.assertEqual(len(self.plays[2]), 4)
        self.assertEqual(report["result"]["accepted"], 8)
        self.assertEqual(list(stage.iterdir()), [stage / ("b" + spec["bundle"]["sha256"][:31])])


class Killed(BaseException):
    """A manager stop mid-play: not an Exception, so spool.consume() does not record a verdict."""


class WrapperExecutes(unittest.TestCase):
    """Run the real wrapper file, through its own interpreter line, as the controller user."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def test_interpreter_line_reaches_main(self):
        wrapper = self.tmp / "greybeard-verify"
        wrapper.write_bytes((HERE / "verify_sandbox.py").read_bytes())
        wrapper.chmod(0o755)
        # Linux passes everything after the interpreter as one argument: allow at most one word.
        self.assertLessEqual(len(wrapper.read_text().splitlines()[0][2:].split()), 2)
        done = subprocess.run([str(wrapper), "b1234567", "a1234567", "60", "256"], capture_output=True,
                              text=True, timeout=30, env=dict(PATH="/usr/bin:/bin"))
        # Not root: main() refuses with its own usage status. A broken interpreter line exits 2.
        self.assertEqual((done.returncode, done.stderr.strip()[:22]), (64, "usage: greybeard-verif"))

    def run_main(self, argv_json=None, link=False, size=None):
        stage = self.tmp / "stage"
        for token in ("b1234567", "a7654321"):
            (stage / token / "attempt").mkdir(parents=True, exist_ok=True)
        target = stage / "a7654321" / "argv.json"
        if link:
            (self.tmp / "elsewhere.json").write_text(json.dumps(argv_json))
            target.symlink_to(self.tmp / "elsewhere.json")
        elif size:
            target.write_text(json.dumps(["/usr/bin/python3", "-I", "v.py", "x" * size]))
        else:
            target.write_text(json.dumps(argv_json))
        record = self.tmp / "execv.json"
        driver = self.tmp / "driver.py"
        driver.write_text(
            "import json, os, runpy, sys\n"
            "from pathlib import Path\n"
            f"sys.path.insert(0, {str(HERE)!r})\n"
            "import verify_sandbox as w\n"
            f"w.STAGE = Path({str(stage)!r})\n"
            "w.os.geteuid = lambda: 0\n"
            f"w.os.execv = lambda path, argv: Path({str(record)!r}).write_text(json.dumps([path, argv]))\n"
            "w.main(sys.argv[1:])\n")
        env = dict(PATH="/usr/bin:/bin", SUDO_UID=str(os.getuid()))
        done = subprocess.run([sys.executable, "-B", str(driver), "b1234567", "a7654321", "60", "256"],
                              capture_output=True, text=True, timeout=30, env=env)
        return done, (json.loads(record.read_text()) if record.is_file() else None)

    def test_main_execs_systemd_run_with_the_checked_argv(self):
        done, (path, argv) = self.run_main(["/usr/bin/python3", "-I", "verify_task.py", "--row", "r1"])
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(path, "/usr/bin/systemd-run")
        props = [argv[i + 1] for i, word in enumerate(argv) if word == "-p"]
        for prop in ("NoNewPrivileges=yes", "RestrictNamespaces=yes", "SystemCallFilter=@system-service",
                     "ProtectProc=invisible", "DynamicUser=yes", "PrivateNetwork=yes"):
            self.assertIn(prop, props)
        self.assertEqual(argv[argv.index("--") + 1:], ["/usr/bin/python3", "-I", "verify_task.py", "--row", "r1"])

    def test_argv_file_must_not_be_a_link_or_oversize(self):
        for kwargs in (dict(argv_json=["/usr/bin/python3", "-I", "v.py"], link=True),
                       dict(size=70000)):
            with self.subTest(list(kwargs)):
                done, record = self.run_main(**kwargs)
                self.assertEqual((done.returncode, record), (64, None))
                self.assertIn("argv", done.stderr)
                for leftover in (self.tmp / "stage", self.tmp / "elsewhere.json", self.tmp / "execv.json"):
                    if leftover.is_dir():
                        import shutil
                        shutil.rmtree(leftover)
                    else:
                        leftover.unlink(missing_ok=True)


def completed(code):
    return subprocess.CompletedProcess([], code)


class VerifierReachability(unittest.TestCase):
    """sudo or wrapper failure is an infrastructure fault, never a verifier rejection."""

    def wrapper(self, tmp):
        wrapper = Path(tmp) / "greybeard-verify"
        wrapper.write_bytes((HERE / "verify_sandbox.py").read_bytes())
        return wrapper

    def test_preflight_passes_on_usage_status_and_refuses_otherwise(self):
        real = REAL_PREFLIGHT
        with tempfile.TemporaryDirectory() as tmp:
            wrapper = self.wrapper(tmp)
            with patch.object(job, "WRAPPER", wrapper), patch("subprocess.run") as run:
                run.return_value = completed(64)
                real()
                self.assertEqual(run.call_args[0][0], ["/usr/bin/sudo", "-n", str(wrapper)])
                for bad in (0, 1, 2, 126, 127):
                    run.return_value = completed(bad)
                    with self.subTest(bad):
                        self.assertRaises(job.VerifierUnreachable, real)
                run.side_effect = subprocess.TimeoutExpired("sudo", 30)
                self.assertRaises(job.VerifierUnreachable, real)
                run.side_effect = FileNotFoundError()
                self.assertRaises(job.VerifierUnreachable, real)

    def test_sandbox_sudo_failure_is_unreachable_not_a_rejection(self):
        spec = job.load(dump(issue1_shaped()))
        dirs = dict(bundle=Path("/stage/b123456789"), attempt=Path("/stage/a987654321"))
        with tempfile.TemporaryDirectory() as tmp:
            wrapper = self.wrapper(tmp)
            with patch.object(job, "WRAPPER", wrapper), patch.object(job, "preflight", REAL_PREFLIGHT), \
                    patch("subprocess.run") as run:
                # sudo fails before the wrapper runs: verify call exits 1, preflight exits 1.
                run.return_value = completed(1)
                self.assertRaises(job.VerifierUnreachable, job.sandbox, dirs, spec)
                # The wrapper refuses the request itself.
                run.return_value = completed(64)
                self.assertRaises(job.VerifierUnreachable, job.sandbox, dirs, spec)
                # Reachable wrapper, verifier says no: a genuine rejection, status returned.
                run.side_effect = [completed(1), completed(64)]
                self.assertEqual(job.sandbox(dirs, spec), 1)

class ManageUnit(unittest.TestCase):
    def test_service_template_can_elevate_through_sudo(self):
        text = (HERE / "greybeard-manage.service.in").read_text()
        directives = [l.split("=")[0].strip() for l in text.splitlines()
                      if l.strip() and not l.lstrip().startswith(("#", "["))]
        self.assertNotIn("NoNewPrivileges", directives)
        self.assertIn("ExecStart", directives)


class VerifierOutput(unittest.TestCase):
    def test_verifier_output_is_never_buffered(self):
        with tempfile.TemporaryDirectory() as tmp:
            wrapper = Path(tmp) / "greybeard-verify"
            wrapper.write_bytes((HERE / "verify_sandbox.py").read_bytes())
            dirs = dict(bundle=Path("/stage/b123456789"), attempt=Path("/stage/a987654321"))
            with patch.object(job, "WRAPPER", wrapper), patch("subprocess.run") as run:
                run.return_value.returncode = 0
                job.sandbox(dirs, job.load(dump(issue1_shaped())))
            self.assertEqual((run.call_args.kwargs["stdout"], run.call_args.kwargs["stderr"]),
                             (subprocess.DEVNULL, subprocess.DEVNULL))


class Lifecycle(Staged):
    """Every terminal path of a general ticket clears the worker RAM cache; restarts cost nothing."""

    fake_play = Waves.fake_play

    def setUp(self):
        super().setUp()
        self.plays, self.cleaned, self.receipts = [], [], True
        self.stage_dir = self.root / "stage"
        self.stage_dir.mkdir()
        spec = issue1_shaped()
        spec["tasks"] = spec["tasks"][:8]
        spec["commands"] = {g: spec["commands"][g] for g in ("smoke", "zero")}
        spec["bundle"]["sha256"] = job.digest(self.bundle)
        self.spec = spec
        self.raw = dump(spec)
        (self.root / "workloads" / NAME / "job.yaml").write_bytes(self.raw)
        job.REGISTRY[NAME] = hashlib.sha256(self.raw).hexdigest()
        job.stage(NAME, self.bundle)
        job.staged_bundle.cache_clear()
        self.state = {n: ("ready", dict(boot="boot-" + n, available=800000)) for n in "abcdefgh"}
        self.audit = lambda names: (self.root, sorted(names))
        import manage
        for p in (patch.object(manage, "play", self.play), patch.object(job, "STAGE", self.stage_dir),
                  patch.object(job, "sandbox", return_value=0), patch.object(job, "preflight"),
                  patch("subprocess.check_output", return_value="rev")):
            p.start()
            self.addCleanup(p.stop)
        self.key = spool.enqueue("policy", workload=NAME)["id"]

    def play(self, what, names, folder, extra):
        plan = json.loads((folder / "plan").read_bytes())
        if plan["action"] == "cleanup":
            self.cleaned.append(sorted(names))
            return names
        if not self.receipts:
            self.plays.append(sorted(names))
            return {}
        return self.fake_play(what, names, folder, extra)

    def consume(self, audit=None):
        spool.consume("policy", self.state, audit or self.audit, None)
        return spool.get(self.key)

    def smoke_done(self):
        self.assertEqual(self.consume()["status"], "running")
        self.assertEqual(self.cleaned, [])

    def test_build_changed_releases_the_cache(self):
        self.smoke_done()
        (self.root / "workloads" / NAME / "job.yaml").write_bytes(self.raw + b"# edited\n")
        self.assertEqual(self.consume()["failure"], "reviewed build changed")
        self.assertEqual(self.cleaned, [["a"]])

    def test_play_exception_releases_the_cache(self):
        self.smoke_done()

        def broken(*args):
            plan = json.loads((args[2] / "plan").read_bytes())
            if plan["action"] == "cleanup":
                return self.play(*args)
            raise RuntimeError("ansible died")
        import manage
        with patch.object(manage, "play", broken):
            self.assertRaises(RuntimeError, self.consume)
        self.assertEqual(spool.get(self.key)["status"], "failed")
        self.assertEqual(self.cleaned, [["a"]])  # every board this request used

    def test_audit_exception_releases_the_cache(self):
        self.smoke_done()

        def audit(names):
            raise OSError("health snapshot unreadable")
        self.assertRaises(OSError, self.consume, audit)
        self.assertEqual(self.cleaned, [["a"]])

    def test_low_controller_disk_releases_the_cache(self):
        self.smoke_done()
        import collections
        usage = collections.namedtuple("usage", "total used free")(1, 1, 2**20)
        with patch.object(job.shutil, "disk_usage", return_value=usage):
            self.assertRaises(ValueError, self.consume)
        self.assertEqual(self.cleaned, [["a"]])

    def test_whole_wave_failure_releases_the_cache(self):
        self.smoke_done()
        self.consume()                 # wave of 1 accepted
        self.receipts = False          # the 4-board wave returns nothing
        self.assertRaises(ValueError, self.consume)
        self.assertEqual(spool.get(self.key)["failure"], "ValueError")
        self.assertEqual(len(self.cleaned), 1)
        self.assertEqual(self.cleaned[0], ["a", "b", "c", "d"])

    def test_pause_releases_even_when_the_pin_changed(self):
        self.smoke_done()
        (self.root / "workloads" / NAME / "job.yaml").write_bytes(self.raw + b"# edited\n")
        self.assertEqual(job.pause(self.key + "-1", NAME), 0)
        self.assertEqual(self.cleaned, [["a"]])
        self.assertTrue((self.root / "jobs" / (self.key + "-1") / "paused").is_file())
        self.assertEqual(job.pause(self.key + "-1", NAME), 0)  # once per pause
        self.assertEqual(self.cleaned, [["a"]])

    def test_manager_restarts_mid_wave_cost_no_attempt(self):
        import manage

        def killed(what, names, folder, extra):
            plan = json.loads((folder / "plan").read_bytes())
            if plan["action"] == "cleanup":
                return self.play(what, names, folder, extra)
            raise Killed()
        for run in range(job.ATTEMPTS + 1):
            with patch.object(job, "RUN_ID", "run-%d" % run), patch.object(manage, "play", killed):
                self.assertRaises(Killed, self.consume)
        with patch.object(job, "RUN_ID", "run-final"):
            self.assertEqual(self.consume()["status"], "running")
        root = self.root / "jobs" / (self.key + "-1")
        checked = [json.loads((f / "checked").read_bytes()) for f in sorted(root.glob("wave-*"))]
        self.assertEqual([c["lost"] for c in checked[:-1]], [["a"]] * (job.ATTEMPTS + 1))
        self.assertEqual([c["failed"] for c in checked], [{}] * len(checked))
        self.assertEqual(checked[-1]["verified"], [job.key(self.spec["smoke"]["task"])])

    def test_worker_failure_in_this_run_still_counts(self):
        self.receipts = False
        for _ in range(job.ATTEMPTS - 1):
            self.consume()             # one board, no receipt: a failure, not a loss
        root = self.root / "jobs" / (self.key + "-1")
        checked = [json.loads((f / "checked").read_bytes()) for f in sorted(root.glob("wave-*"))]
        self.assertTrue(all(c["failed"] and not c["lost"] for c in checked))
        self.consume()
        self.assertRaises(ValueError, self.consume)  # three failed smoke attempts
        self.assertEqual(spool.get(self.key)["status"], "failed")

    def test_unreachable_verifier_consumes_no_attempt_and_marks_nothing_invalid(self):
        self.smoke_done()                       # smoke accepted while the verifier works
        job_dir = self.root / "jobs" / (self.key + "-1")
        waves_before = sorted(p.name for p in job_dir.glob("wave-*"))
        plays_before = list(self.plays)
        with patch.object(job, "preflight", side_effect=job.VerifierUnreachable("down")):
            self.assertRaises(job.VerifierUnreachable, self.consume)
        # Stopped before dispatch: no wave planned, no board played, request failed with a clear name.
        self.assertEqual(sorted(p.name for p in job_dir.glob("wave-*")), waves_before)
        self.assertEqual(self.plays, plays_before)
        self.assertEqual(spool.get(self.key)["failure"], "VerifierUnreachable")

    def test_fault_during_verification_leaves_the_wave_unchecked(self):
        with patch.object(job, "sandbox", side_effect=job.VerifierUnreachable("down")):
            self.assertRaises(job.VerifierUnreachable, self.consume)
        job_dir = self.root / "jobs" / (self.key + "-1")
        wave = next(job_dir.glob("wave-*"))
        self.assertFalse((wave / "checked").exists())        # no failed[] entry, no attempt
        self.assertEqual(list((job_dir / "accepted").iterdir()), [])
        self.assertEqual(spool.get(self.key)["failure"], "VerifierUnreachable")

    def test_smoke_exit_must_match_expect_exit(self):
        spec = copy.deepcopy(self.spec)
        spec["commands"]["smoke"]["exit_codes"] = [0, 1]   # a declared code, but not the known answer
        raw = dump(spec)
        (self.root / "workloads" / NAME / "job.yaml").write_bytes(raw)
        job.REGISTRY[NAME] = hashlib.sha256(raw).hexdigest()
        spec = job.load(raw)
        folder = self.root / "jobs" / "t" / "wave-0000"
        (folder.parent / "accepted").mkdir(parents=True)
        folder.mkdir()
        task = next(t for t in spec["tasks"] if t["id"] == spec["smoke"]["task"])
        plan = {"a": job.assignment("a", task, spec, dict(boot="boot-a"))}
        (folder / "plan").write_text(json.dumps(job.options(folder.parent, spec["bundle"]["sha256"], plan,
                                                            self.bundle)))
        self.fake_play("general", ["a"], folder, ())
        with zipfile.ZipFile(folder / "a.zip") as z:
            items = {n: z.read(n) for n in z.namelist()}
        metrics = json.loads(items["metrics.json"])
        metrics["exit"] = 1
        with zipfile.ZipFile(folder / "a.zip", "w") as z:
            z.writestr("attempt/exit", "1\n")
            z.writestr("attempt/records/r.json", "{}")
            z.writestr("metrics.json", json.dumps(metrics))
        result = job.reconcile_wave(folder.parent, folder, spec, self.bundle)
        self.assertEqual(result["verified"], [])
        self.assertIn("expect_exit", result["failed"]["a"][1])


class WorkerEndToEnd(unittest.TestCase):
    """general_worker.main on a tiny real bundle, in a child process (it sets rlimits and affinity)."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def run_worker(self, argv):
        slot, run = self.tmp / "slot", self.tmp / "run"
        slot.mkdir()
        (run / str(os.getuid())).mkdir(parents=True)
        bundle = slot / "bundle.zip"
        with zipfile.ZipFile(bundle, "w") as z:
            tool = zipfile.ZipInfo("tool")
            tool.external_attr = 0o100755 << 16
            z.writestr(tool, "#!/usr/bin/python3 -I\nimport pathlib, sys\n"
                             "pathlib.Path(sys.argv[1], 'out.txt').write_text('pinned binary ran')\n")
            z.writestr("run.py", "import pathlib, sys\npathlib.Path(sys.argv[1], 'out.txt').write_text('script ran')\n")
        boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        name = platform.node()
        spec = dict(name=name, boot=boot, task="t1", key=job.key("t1"), argv=argv, exit_codes=[0],
                    limits=dict(peak_ram_mib=512, scratch_mib=16, timeout_seconds=60, output_mib=1,
                                min_available_mib=128), tolerate_power=False)
        driver = self.tmp / "driver.py"
        driver.write_text(
            "import sys\nfrom pathlib import Path\n"
            f"sys.path.insert(0, {str(HERE)!r})\n"
            "import general_worker as g\n"
            f"g.RUN = Path({str(run)!r})\n"
            "g.platform.machine = lambda: 'aarch64'\n"
            "g.health = lambda: dict(flags='throttled=0x0', power=dict(uptime=1000.0), utc=0.0,\n"
            "                        temp=40000, available=600000, swap=0, carrier=1)\n"
            f"g.slot = lambda token, cleanup: Path({str(slot)!r})\n"
            "g.main()\n")
        done = subprocess.run([sys.executable, "-B", str(driver), "run", "0" * 32, name, boot,
                               job.digest(bundle), json.dumps(spec)],
                              capture_output=True, text=True, timeout=120, env=dict(PATH="/usr/bin:/bin"))
        with zipfile.ZipFile(slot / "receipt.zip") as z:
            return done, json.loads(z.read("metrics.json")), {n: z.read(n) for n in z.namelist()}

    def test_pinned_binary_without_slash_runs_from_the_bundle(self):
        done, row, z = self.run_worker(["tool", "../attempt"])
        self.assertEqual(done.returncode, 0, (done.stderr, row.get("reason")))
        self.assertNotIn("failure", row)
        self.assertEqual((row["exit"], row["argv"]), (0, ["tool", "../attempt"]))
        self.assertEqual(z["attempt/out.txt"], b"pinned binary ran")

    def test_isolated_script_runs(self):
        done, row, z = self.run_worker(["/usr/bin/python3", "-I", "run.py", "../attempt"])
        self.assertEqual(done.returncode, 0, (done.stderr, row.get("reason")))
        self.assertEqual(z["attempt/out.txt"], b"script ran")

    def test_bare_name_never_resolves_on_path(self):
        # "true" exists on PATH but not in the bundle: refused, never run from /usr/bin.
        done, row, _ = self.run_worker(["true"])
        self.assertEqual(done.returncode, 2)
        self.assertEqual(row["reason"], "Binary")


if __name__ == "__main__":
    unittest.main()

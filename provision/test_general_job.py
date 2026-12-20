"""Offline tests for the general runner contract, pins, sandbox and receipts."""
import copy
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import yaml

import general_job as job
import spool
import verify_sandbox

HERE = Path(__file__).resolve().parent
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
                self.assertRaises(ValueError, job.sandbox, dirs, spec)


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
                patch.object(job, "sandbox", return_value=0), patch("subprocess.check_output", return_value="rev"):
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


if __name__ == "__main__":
    unittest.main()

#!/usr/bin/env python3
"""pack.py and verify_segment.py with made-up segments and a stand-in decoder bundle.  python3 -B test_pack.py

Needs PyYAML, as the controller does: every job file goes through the controller's own loader, and COMMANDS.txt runs
from its first to its last line in a copy of the checkout, with stand-ins for ./fleet and ansible.
"""
import contextlib, io, json, os, shutil, struct, subprocess, sys, tempfile, unittest, wave, zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]
sys.path[:0] = [str(HERE), str(ROOT / "provision")]
import limits, open_segment, pack

import general_job, x86_general


def elf(machine, salt):
    head = bytearray(b"\x7fELF\x02\x01" + bytes(58))
    struct.pack_into("<H", head, 18, machine)
    return bytes(head) + salt.encode()


class Pack(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        (self.dir / "cut/segments").mkdir(parents=True)

    def segment(self, n, minutes, receiver="serial", mode="600L", node="arm64", fill=b"\0\0"):
        name = f"seg-{n:06d}"
        with wave.open(str(self.dir / "cut/segments" / (name + ".wav")), "wb") as w:
            w.setparams((1, 2, limits.RATE, 0, "NONE", ""))
            w.writeframes(fill * round(minutes * 60 * limits.RATE))
        (self.dir / "cut/segments" / (name + ".json")).write_text(json.dumps(
            {"schema": "recording-segment/1", "receiver": receiver, "mode": mode, "known": None, "signal_s": 1.0}))
        with open(self.dir / f"cut/{node}.txt", "a") as f:
            f.write(name + "\n")

    def decoder(self, node, mib=0, **extra):
        files = {n: b"# stand-in\n" for n in pack.NEEDED} | {"pylib/big.so": os.urandom(1 << 20) * mib}
        for n in files:
            if n.startswith("build/"):
                files[n] = elf(dict(arm64=183, x86=62)[node], n)
        files.update(extra)
        path = self.dir / f"decoder-{node}.zip"
        with zipfile.ZipFile(path, "w") as z:
            for n, data in files.items():
                z.writestr(n, data)
        return path

    def pack(self, node, decoder, *args):
        with contextlib.redirect_stderr(io.StringIO()) as err, contextlib.redirect_stdout(io.StringIO()):
            code = pack.main([node, str(self.dir / "cut"), str(decoder), str(self.dir / "out"),
                              "--decoder-sha256", general_job.digest(decoder), "--commit", "0" * 40, *args])
        return code, sorted((self.dir / "out").glob("*")), err.getvalue()

    def check_jobs(self, node, jobs):
        """Every job as the controller sees it. Returns the segments packed."""
        seen = []
        for job in jobs:
            raw = (job / "job.yaml").read_bytes()
            spec = general_job.load(raw)
            self.assertEqual(general_job.warnings(job / "job.yaml", spec), [])
            self.assertEqual(spec["job_name"], job.name)
            self.assertEqual(general_job.digest(job / "bundle.zip"), spec["bundle"]["sha256"])
            self.assertTrue(json.loads(b"\n".join(raw.split(b"\n")[3:])))
            with zipfile.ZipFile(job / "bundle.zip") as z:
                general_job.check_zip(z, 512 << 20)
                names = z.namelist()
            tasks = [t for t in spec["tasks"] if t["group"] == "segment"]
            for t in spec["tasks"]:
                facts = dict(boot="b")
                row = general_job.assignment(job.name, t, spec, facts)
                self.assertLessEqual(row["limits"]["timeout_seconds"], 3600)
                if t in tasks and node == "arm64":              # its own input, and nothing in the bundle
                    data = (job / "inputs" / t["input"]["sha256"]).read_bytes()
                    self.assertEqual((general_job.sha(data), len(data)), (t["input"]["sha256"], t["input"]["bytes"]))
                    self.assertEqual(t["params"]["input"], t["input"]["sha256"])
                    with wave.open(io.BytesIO(data)) as w, \
                            wave.open(str(self.dir / "cut/segments" / (t["params"]["segment"] + ".wav"))) as cut:
                        self.assertEqual(w.readframes(1 << 30), cut.readframes(1 << 30))
                    self.assertIn("../../input-" + row["key"], row["argv"])
                elif t in tasks:
                    self.assertIn(row["argv"][row["argv"].index("--segment") + 1], names)
                general_job.expand(spec["verifier"]["argv"], general_job.values(t, attempt_dir="/verify/attempt", exit=0))
            here = sorted(n[9:-4] for n in names if n.startswith("segments/") and n.endswith(".wav"))
            if node == "arm64":
                self.assertEqual((here, len(list((job / "inputs").iterdir()))), ([], len(tasks)))
                here = [t["params"]["segment"] for t in tasks]
            self.assertEqual(here, sorted("seg-" + t["id"][4:] for t in tasks))
            self.assertEqual({t.get("network") for t in tasks if t["id"] == "seg/000001"} - {"loopback"}, set())
            if node == "x86":
                digest = x86_general.manifest(job / "bundle.zip", spec["build"]["binaries"])[1]
                self.assertIn(f"bundles/{digest}.json", (job / "COMMANDS.txt").read_text())
            for word in ("start_utc", "PRIVATE", "rec-"):
                self.assertNotIn(word, raw.decode())
            seen += here
        return sorted(seen)

    def test_one_job_per_node_type(self):
        for node in ("arm64", "x86"):
            with self.subTest(node=node):
                shutil.rmtree(self.dir / "out", ignore_errors=True)
                self.segment(1, 0.5, node=node)
                self.segment(2, 0.2, "appd", "D3S", node=node)
                code, jobs, err = self.pack(node, self.decoder(node, 1), "--first-job", "7")
                self.assertEqual((code, err, [j.name for j in jobs]), (0, "", [f"recording-segments-{node}-7"]))
                self.assertEqual(self.check_jobs(node, jobs), ["seg-000001", "seg-000002"])

    def test_same_input_same_bundle(self):
        self.segment(1, 0.5)
        d = self.decoder("arm64")
        one = general_job.digest(self.pack("arm64", d)[1][0] / "bundle.zip")
        shutil.rmtree(self.dir / "out")
        job = self.pack("arm64", d)[1][0]
        self.assertEqual(one, general_job.digest(job / "bundle.zip"))
        hashes = {p.name for p in (job / "inputs").iterdir()}       # The salt: the same recording, another hash.
        shutil.rmtree(self.dir / "out")
        self.assertFalse(hashes & {p.name for p in (self.pack("arm64", d)[1][0] / "inputs").iterdir()})

    def test_boards_get_one_job_however_many_segments(self):
        noise = os.urandom(96000)
        for n in range(1, 7):
            self.segment(n, 5 / 48000, fill=noise)              # 5 minutes each, incompressible
        code, jobs, _ = self.pack("arm64", self.decoder("arm64", 30))
        self.assertEqual((code, len(jobs)), (0, 1))
        self.assertEqual(self.check_jobs("arm64", jobs), [f"seg-{n:06d}" for n in range(1, 7)])
        with zipfile.ZipFile(jobs[0] / "bundle.zip") as z:      # the board's memory, counted again from the files
            unpacked = sum(i.file_size for i in z.infolist())
        held = (jobs[0] / "bundle.zip").stat().st_size + unpacked + max(p.stat().st_size for p in (jobs[0] / "inputs").iterdir())
        self.assertLessEqual(held / limits.MIB + limits.task_mib("arm64", "300 to 2400 bps, long", 300), 675 - 128)

    def test_the_longest_input_loads(self):
        self.segment(2, limits.longest_s("arm64", "App D") / 60, "appd", "D3S")
        code, jobs, err = self.pack("arm64", self.decoder("arm64"))
        self.assertEqual((code, err), (0, ""))
        self.check_jobs("arm64", jobs)

    def test_open_segment(self):
        """The decoder gets the names it expects, the sealed file's own hash and the description as cut."""
        self.segment(1, 0.1)
        cut = self.dir / "cut/segments/seg-000001"
        meta = json.loads(cut.with_suffix(".json").read_text())
        root = self.dir / "root"
        root.mkdir()
        shutil.copy(HERE / "open_segment.py", root)
        (root / "decode_task.py").write_text(
            "import json, sys\nfrom pathlib import Path\ndef main(argv):\n"
            "    a = dict(zip(argv[::2], argv[1::2])); w = Path(a['--segment']).resolve()\n"
            "    Path(a['--out']).write_text(json.dumps([w.name, w.stat().st_nlink, json.loads(w.with_suffix('.json').read_text())]))\n"
            "    return 0\n")
        given, out = self.dir / "input-x", self.dir / "decode.txt"
        call = [sys.executable, "-I", "open_segment.py", "--input", str(given), "--segment", "seg-000001", "--task-id", "seg/000001",
                "--out", str(out), "--work-dir"]
        sealed = open_segment.seal(cut.with_suffix(".wav").read_bytes(), meta, "0" * 64)
        given.write_bytes(sealed)
        self.assertEqual(subprocess.run(call + [str(self.dir / "w1")], cwd=root).returncode, 0)
        self.assertEqual(json.loads(out.read_text()), ["seg-000001.wav", 2, meta])
        for bad in (b"", b"text", cut.with_suffix(".wav").read_bytes(), sealed[:-1], sealed + b"x"):
            given.write_bytes(bad)
            shutil.rmtree(self.dir / "w2", ignore_errors=True)
            run = subprocess.run(call + [str(self.dir / "w2")], cwd=root, capture_output=True, text=True)
            self.assertEqual((run.returncode, run.stdout), (2, ""))

    def test_the_longest_segment_of_every_class(self):
        """A task at its limit fits a board beside a decoder bundle of the real size, and an x86 job file's bounds."""
        for cls in limits.TABLE:
            for node in ("arm64", "x86"):
                seconds = limits.longest_s(node, cls)
                peak, timeout = pack.needs(node, seconds, cls)
                self.assertLessEqual(limits.projected_s(node, cls, seconds), 3700, cls)
                self.assertLessEqual(peak, general_job.X86_LIMITS["peak_ram_mib"][1])
                size = 44 + round(seconds * limits.RATE) * 2
                self.assertGreaterEqual(pack.room(node, [dict(size=size, cls=cls, seconds=seconds)], 20 << 20, 60 << 20), 0, cls)

    def test_every_mode_of_the_decoder_has_a_class(self):
        sys.path.insert(0, str(HERE.parent))
        import modes
        for mode in modes.MODES:
            limits.class_of(modes.receiver(mode), modes.tool_name(mode))
        for receiver, mode in (("appd", "D0U"), ("appd", "D3US"), ("appc", "3200U"), ("serial", "600U")):
            self.assertRaises(ValueError, limits.class_of, receiver, mode)

    def test_x86_total(self):
        for n in range(1, 6):
            self.segment(n, 20, node="x86")
        code, jobs, _ = self.pack("x86", self.decoder("x86", 60))
        self.assertEqual((code, len(jobs)), (0, 2))
        self.assertEqual(len(self.check_jobs("x86", jobs)), 5)

    def test_refusals(self):
        self.segment(1, 3, mode="75S")
        self.assertIn("the limit of 75 bps on arm64 is 2.0 min", self.pack("arm64", self.decoder("arm64"))[2])
        shutil.rmtree(self.dir / "cut/segments")
        (self.dir / "cut/segments").mkdir()
        (self.dir / "cut/arm64.txt").unlink()
        self.segment(1, 16)
        code, jobs, err = self.pack("arm64", self.decoder("arm64", 150))
        self.assertEqual((code, jobs), (1, []))
        self.assertIn("does not fit arm64 even alone", err)
        self.assertIn("is not for arm64", self.pack("arm64", self.decoder("x86"))[2])
        self.assertIn("already holds segments", self.pack("arm64", self.decoder("arm64", **{"segments/seg-000009.wav": b""}))[2])
        d = self.decoder("arm64")
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(pack.main(["arm64", str(self.dir / "cut"), str(d), str(self.dir / "out"), "--decoder-sha256", "0" * 64]), 1)
        self.assertIn("does not have the hash given", err.getvalue())
        meta = self.dir / "cut/segments/seg-000001.json"
        meta.write_text(json.dumps(json.loads(meta.read_text()) | {"utc": 1}))
        self.assertIn("not a recording-segment/1", self.pack("arm64", d)[2])

    def test_a_note_in_the_wav_is_refused(self):
        self.segment(1, 0.1)
        with open(self.dir / "cut/segments/seg-000001.wav", "ab") as f:
            f.write(b"LIST\x04\0\0\0INFO")
        self.assertIn("more than a header", self.pack("arm64", self.decoder("arm64"))[2])

    def test_the_commands_run_and_leave_nothing(self):
        for node in ("arm64", "x86"):
            with self.subTest(node=node):
                shutil.rmtree(self.dir / "out", ignore_errors=True)
                self.segment(1 if node == "arm64" else 2, 0.2, node=node)
                (job,) = self.pack(node, self.decoder(node))[1]
                live = self.dir / ("live-" + node)
                shutil.copytree(ROOT / "provision", live / "provision", ignore=shutil.ignore_patterns("test_*", "__pycache__"))
                (live / "workloads/mars-suite").mkdir(parents=True)
                before = (live / "provision/registry.json").read_bytes()
                done = live / "local/controller/jobs/REQUEST_ID-1/accepted"
                done.mkdir(parents=True)
                (done.parent / "summary").write_text('{"unconfirmed_cleanup": 0}')
                (live / "local/controller/requests").mkdir()
                (live / "local/controller/requests/REQUEST_ID.json").write_text("{}")
                with zipfile.ZipFile(done / "x.zip", "w") as z:
                    z.writestr("attempt/decode.txt", "format f\ntask_id seg/000001\nsegment seg-000001\n")
                with zipfile.ZipFile(done / "smoke.zip", "w") as z:
                    z.writestr("attempt/clean.txt", "")
                stub = '#!/bin/sh\necho "$0 $*" >> "%s/calls"\n' % live
                # When the request is queued the workload must be registered and staged, as the controller checks it.
                queued = ('[ "$1" != enqueue ] || python3 -B -c \'import sys; sys.path.insert(0, "provision"); import general_job as g; '
                          's, _ = g.approved(sys.argv[1]); assert g.digest(g.bundle_path(sys.argv[1], s)) == s["bundle"]["sha256"]; g.require_inputs(s)\' "$3"\n')
                for path, text in ((live / "fleet", stub + queued), (live / "local/controller/venv/bin/ansible", stub)):
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text(text)
                    path.chmod(0o755)
                digest = pack.manifest_digest([], {})
                script = (job / "COMMANDS.txt").read_text()
                if node == "x86":                              # what the controller unpacks for the x86 role
                    digest = script.split("x86/bundles/")[1].split()[0]
                    (live / "local/controller/x86/bundles" / digest).mkdir(parents=True)
                    (live / "local/controller/x86/bundles" / (digest + ".json")).write_text("")
                run = subprocess.run(["bash", "-euc", script.replace("ls -d ", "! ls -d ")], cwd=live, capture_output=True, text=True)
                self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
                self.assertEqual((live / "provision/registry.json").read_bytes(), before)
                self.assertEqual([p.name for p in (job / "results").iterdir()], ["seg-000001.txt"])
                left = [p for p in live.rglob("*") if "recording-segments" in p.name or digest in p.name]
                self.assertEqual(left, [])
                store = live / "local/controller/workloads/inputs"
                self.assertEqual(list(store.iterdir()) if node == "arm64" else store.exists(), [] if node == "arm64" else False)
                calls = (live / "calls").read_text()
                self.assertEqual(calls.count("greybeard-x86/bundles/"), 5 if node == "x86" else 0)
                self.assertIn("autoqueue resume", calls)


@unittest.skipUnless((HERE.parent / "record.py").is_file(), "the decoder's record.py is not in this checkout yet")
class Verify(unittest.TestCase):
    """verify_segment.py with the decoder's own record.py and modes.py."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root, self.attempt = Path(tmp.name) / "bundle", Path(tmp.name) / "attempt"
        sys.path.insert(0, str(HERE.parent))
        import modes, record
        self.record, self.modes = record, modes
        (self.root / "segments").mkdir(parents=True)
        self.attempt.mkdir()
        for name in ("record.py", "modes.py"):
            shutil.copy(HERE.parent / name, self.root)
        shutil.copy(HERE / "verify_segment.py", self.root)
        for path in record.RECEIVERS.values():
            (self.root / path).parent.mkdir(parents=True, exist_ok=True)
            (self.root / path).write_text(path)
        (self.root / "modem_commit.txt").write_text("c0\n")
        (self.root / "segments/seg-000001.wav").write_bytes(b"audio")
        self.known = [dict(generator="conformance", seed=5, bytes=40)]
        (self.root / "segments/seg-000001.json").write_text(json.dumps(
            {"schema": "recording-segment/1", "receiver": "serial", "mode": "600S", "known": self.known, "signal_s": 9}))
        self.facts_private = self.facts("seg-000001", "seg/000001", self.known, [])
        for name in ("exit", "runner.log"):
            (self.attempt / name).write_text("0\n")

    def facts(self, segment, task, known, data):
        digest = lambda p: general_job.digest(self.root / p)
        return dict(task_id=task, segment=segment, receiver="m110_lan", receiver_sha256=digest(self.record.RECEIVERS["serial"]),
                    input_sha256=digest("segments/seg-000001.wav"), modem_commit="c0", machine="x", expected_mode="600S", signal_s=9,
                    length_s=11, known=known, unread=[], cpu_s=1, peak_mib=2, peak_source="maxrss",
                    bursts=[dict(start_s="1", end_s="2", mode="600S", eom="yes", rx=[], data=d) for d in data])

    def verdict(self, group="segment", task="seg/000001", seed=1, mode="none", code=0, given=()):
        return subprocess.run([sys.executable, "-I", "verify_segment.py", "--group", group, "--task-id", task, "--seed", str(seed), "--mode", mode,
                               "--attempt-dir", str(self.attempt), "--exit", str(code), *given], cwd=self.root, capture_output=True).returncode

    def write(self, name, **change):
        (self.attempt / name).write_text(self.record.write(self.facts("seg-000001", "seg/000001", self.known, []) | change))

    def test_segment(self):
        self.write("decode.txt")
        self.assertEqual(self.verdict(), 0)                    # nothing decoded is a result
        self.assertEqual(self.verdict(code=2), 1)
        for change in (dict(input_sha256="0" * 64), dict(segment="seg-000002"), dict(task_id="seg/000002"), dict(known=None),
                       dict(receiver_sha256="0"), dict(modem_commit="c1"), dict(expected_mode="none")):
            self.write("decode.txt", **change)
            self.assertEqual(self.verdict(), 1, change)
        self.write("decode.txt")
        (self.attempt / "copy.wav").write_bytes(b"audio")       # audio must not come back
        self.assertEqual(self.verdict(), 1)

    def test_a_private_input_is_known_by_its_hash_only(self):
        shutil.rmtree(self.root / "segments")
        given = ("--input", "a" * 64)
        private = self.facts_private
        write = lambda **change: (self.attempt / "decode.txt").write_text(self.record.write(
            private | change))
        write(input_sha256="a" * 64)
        self.assertEqual(self.verdict(given=given), 0)
        self.assertEqual(self.verdict(), 1)
        self.assertEqual(self.verdict(given=("--input", "b" * 64)), 1)
        for change in (dict(segment="seg-000002"), dict(task_id="seg/000002"), dict(receiver="appc_rx"), dict(modem_commit="c1")):
            write(**(dict(input_sha256="a" * 64) | change))
            self.assertEqual(self.verdict(given=given), 1, change)

    def test_smoke(self):
        known = self.modes.plan("600S", 1)["clean"]["known"]
        data = [self.record.known_bytes(k["seed"], k["bytes"]) for k in known]
        for name in ("noisy.txt", "demo.json"):
            (self.attempt / name).write_text("")
        for sent, want in ((data, 0), (data[:1], 1), ([data[0], data[1][:-1] + b"!"], 1)):
            (self.attempt / "clean.txt").write_text(self.record.write(self.facts("clean", "smoke/600S", known, sent)))
            self.assertEqual(self.verdict("smoke", "smoke/600S", 1, "600S"), want)
            self.assertEqual(self.verdict("smoke", "smoke/600S", 1, "600S", given=("--input", "none")), want)


if __name__ == "__main__":
    unittest.main()

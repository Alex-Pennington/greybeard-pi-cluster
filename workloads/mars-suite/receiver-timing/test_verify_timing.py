#!/usr/bin/env python3
"""The verifier against a real CI attempt (../receiver-timing-*/qualify/good) and one change per rule.

    python3 -I -B test_verify_timing.py

The receiver binary is not in Git, so the test puts a stand-in file with the right ELF machine number in a scratch
bundle and writes that file's hash into the copied attempt.
"""
import contextlib, copy, hashlib, io, json, shutil, sys, tempfile, unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import verify_timing as V

SMOKE = "timing/110D-C-3200VL-poor/clean/120s/s1"
ARCHES = {"x86": 62, "arm64": 183}


class Verify(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.saved, V.HERE = V.HERE, Path(self.tmp.name)
        shutil.copy(HERE / "modem_commit.txt", V.HERE)

    def tearDown(self):
        V.HERE = self.saved
        self.tmp.cleanup()

    def run_case(self, arch, edit=None, record=None, args=(), drop_record=False):
        binary = b"\x7fELF" + bytes(14) + ARCHES[arch].to_bytes(2, "little") + b"stand-in"
        path = V.HERE / V.RECEIVERS["appc_rx"]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(binary)
        good = HERE.parent / f"receiver-timing-{arch}" / "qualify" / "good"
        attempt = Path(tempfile.mkdtemp(dir=self.tmp.name)) / "attempt"
        shutil.copytree(good, attempt)
        t = json.loads((attempt / "timing.json").read_text())
        t["receiver_sha256"] = hashlib.sha256(binary).hexdigest()
        if edit:
            edit(t)
        (attempt / "timing.json").write_text(json.dumps(t))
        (rec,) = (attempt / "records").iterdir()
        r = json.loads(rec.read_text())
        if record:
            record(r)
        rec.write_text(json.dumps(r))
        if drop_record:
            rec.unlink()
        base = {"--task-id": SMOKE, "--row": "110D-C-3200VL-poor", "--channel": "clean", "--seconds": "120", "--seed": "1",
                "--guard-mib": str(json.loads((good / "timing.json").read_text())["guard_mib"]), "--exit": "0", "--smoke": SMOKE}
        base.update(dict(args))
        with contextlib.redirect_stderr(io.StringIO()) as err, contextlib.redirect_stdout(io.StringIO()):
            code = V.main([w for kv in base.items() for w in kv] + ["--attempt-dir", str(attempt)])
        return code, err.getvalue()

    def test_good(self):
        for arch in ARCHES:
            self.assertEqual(self.run_case(arch), (0, ""))

    def rejects(self, why, **kw):
        for arch in ARCHES:
            code, err = self.run_case(arch, **kw)
            self.assertEqual(code, 1, why)
            self.assertIn(why, err)

    def test_another_task(self):
        self.rejects("task_id", args={"--task-id": "timing/other"}.items())
        self.rejects("seed", args={"--seed": "2"}.items())
        self.rejects("channel", args={"--channel": "poor"}.items())
        self.rejects("seconds", args={"--seconds": "296"}.items())
        self.rejects("row", args={"--row": "110D-C-6400VL-poor"}.items())
        self.rejects("exit 2", args={"--exit": "2"}.items())

    def test_another_build(self):
        self.rejects("modem_commit", edit=lambda t: t.update(modem_commit="0" * 40))
        self.rejects("bundled receiver", edit=lambda t: t.update(receiver_sha256="0" * 64))
        self.rejects("host is not", edit=lambda t: t["host"].update(machine="riscv64"))
        self.rejects("another modem commit", record=lambda r: r["modem"].update(commit="0" * 40))

    def test_figures(self):
        self.rejects("without time", edit=lambda t: t["receiver_runs"][0].update(cpu_s=0))
        self.rejects("totals", edit=lambda t: t.update(cpu_s=t["cpu_s"] + 1))
        self.rejects("one CPU", edit=lambda t: t["receiver_runs"][0].update(cpu_s=9999.0))
        self.rejects("bit_errors differs", edit=lambda t: t.update(bit_errors=5))
        self.rejects("bit_exact differs", edit=lambda t: t.update(bit_exact=False))
        self.rejects("no receiver run", edit=lambda t: t.update(receiver_runs=[]))
        self.rejects("malformed", edit=lambda t: t.pop("signal_s"))

    def test_smoke_needs_its_known_answer(self):
        def wrong_t(t):
            t.update(bit_errors=3, bit_exact=False)
        self.rejects("smoke", edit=wrong_t, record=lambda r: r.update(bit_errors=3))
        other = "timing/other"
        for arch in ARCHES:                      # the same result on any other task is a valid measurement
            code, err = self.run_case(arch, edit=lambda t: (wrong_t(t), t.update(task_id=other)),
                                      record=lambda r: r.update(bit_errors=3), args={"--task-id": other}.items())
            self.assertEqual((code, err), (0, ""))

    def test_a_receiver_that_ran_out_of_memory_is_a_measurement(self):
        def failed(t):
            t.update(outcome="receiver-failed", bit_exact=False, task_id="timing/other")
            t["receiver_runs"][0]["exit"] = -6
        for arch in ARCHES:
            code, err = self.run_case(arch, edit=failed, args={"--task-id": "timing/other"}.items(), drop_record=True)
            self.assertEqual((code, err), (0, ""))
        self.rejects("ended well", edit=lambda t: t.update(outcome="receiver-failed", bit_exact=False), drop_record=True)
        self.rejects("exactly one runner record", drop_record=True)


if __name__ == "__main__":
    unittest.main()

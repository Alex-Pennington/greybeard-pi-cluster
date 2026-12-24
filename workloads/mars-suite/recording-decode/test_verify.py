#!/usr/bin/env python3
"""The verifier: the committed cases (../recording-decode-*/qualify), and one change per rule to the good one.

    python3 -B test_verify.py

The receivers and the modem's tables are not in Git. The test makes a scratch bundle with a stand-in receiver of the
right ELF machine and a one-line table, and writes the stand-in's hash where the attempt names the real receiver's.
"""
import contextlib, hashlib, io, json, shutil, sys, tempfile, unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE)]
import record
import verify_decode as V

ARCHES = {"x86": 62, "arm64": 183}
SMOKE = "decode/C3200S/s1"
ROW = {"id": "110D-C-3200VL-awgn", "rate_bps": 3200, "kind": "ber", "snr_db": 9, "channel": {"path_delays_ms": [0]}}


def folder(arch):
    return HERE.parent / ("recording-decode-" + arch) / "qualify"


class Verify(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.saved, V.HERE = V.HERE, Path(self.tmp.name)
        shutil.copy(HERE.parent / "receiver-timing" / "modem_commit.txt", V.HERE)
        (V.HERE / "conformance/tables").mkdir(parents=True)
        (V.HERE / "conformance/tables/110D.json").write_text(json.dumps(dict(rows=[ROW])))

    def tearDown(self):
        V.HERE = self.saved
        self.tmp.cleanup()

    def judge(self, arch, case="good", edits=(), task=SMOKE, mode="C3200S", exit=0, seed=1):
        """edits: (file, old, new), each replacing the first match."""
        binary = b"\x7fELF" + bytes(14) + ARCHES[arch].to_bytes(2, "little") + b"stand-in"
        path = V.HERE / record.RECEIVERS["appc"]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(binary)
        attempt = Path(tempfile.mkdtemp(dir=self.tmp.name)) / "attempt"
        shutil.copytree(folder(arch) / case, attempt)
        real = record.read((folder(arch) / "good/clean.txt").read_text())["receiver_sha256"]
        for f in attempt.glob("*.txt"):
            f.write_text(f.read_text().replace(real, hashlib.sha256(binary).hexdigest()))
        for name, old, new in edits:
            text = (attempt / name).read_text()
            self.assertIn(old, text)
            (attempt / name).write_text(text.replace(old, new, 1))
        with contextlib.redirect_stderr(io.StringIO()) as err, contextlib.redirect_stdout(io.StringIO()):
            code = V.main(["--task-id", task, "--mode", mode, "--seed", str(seed), "--exit", str(exit), "--smoke", SMOKE,
                           "--attempt-dir", str(attempt)])
        return code, err.getvalue()

    def rejects(self, why, **kw):
        for arch in ARCHES:
            code, err = self.judge(arch, **kw)
            self.assertEqual(code, 1, why)
            self.assertIn(why, err)

    def test_committed_cases(self):
        for arch in ARCHES:
            for case in json.loads((folder(arch) / "cases.json").read_text()):
                mode = case["task"].split("/")[1]
                code, err = self.judge(arch, case["name"], task=case["task"], mode=mode, exit=case["exit"])
                self.assertEqual(code, 0 if case["expect"] == "accept" else 1, (arch, case["name"], err))

    def test_another_task(self):
        self.rejects("task_id", task="decode/C3200S/s2")
        self.rejects("seed", seed=2)
        self.rejects("mode", task=SMOKE, mode="C3200M")
        self.rejects("exit 2", exit=2)

    def test_another_build(self):
        self.rejects("modem_commit", edits=[("clean.txt", "modem_commit 6", "modem_commit 7")])
        self.rejects("receiver_sha256", edits=[("noisy.txt", "receiver_sha256 ", "receiver_sha256 0")])
        self.rejects("machine", edits=[("clean.txt", "machine ", "machine x")])

    def test_conditions(self):
        self.rejects("snr_db", edits=[("demo.json", '"snr_db": 19', '"snr_db": 40')])
        self.rejects("clock_ppm", edits=[("demo.json", '"clock_ppm": 50', '"clock_ppm": 0')])
        self.rejects("another recording", edits=[("noisy.txt", "input_sha256 ", "input_sha256 0")])

    def test_counts_and_bits(self):
        self.rejects("its own bits give", edits=[("clean.txt", "\nwrong 0", "\nwrong 1")])
        self.rejects("its own bits give", edits=[("noisy.txt", "\nbursts_found 2", "\nbursts_found 3")])
        text = (folder("x86") / "good/clean.txt").read_text()
        bits = next(l for l in text.split("\n") if l.startswith("bits "))
        flipped = bits[:-1] + "0123456789abcdef"[int(bits[-1], 16) ^ 1]
        self.rejects("its own bits give", edits=[("clean.txt", bits, flipped)])
        for arch in ARCHES:                                  # a record without a contradiction, but of other known data
            text = (folder(arch) / "good/clean.txt").read_text()
            facts = record.read(text)
            for k, b in zip(facts["known"], facts["bursts"]):
                k["seed"] += 7
                b["data"] = record.known_bytes(k["seed"], k["bytes"])
            head = text.index("\nknown 1 ")
            forged = record.write(facts)
            code, err = self.judge(arch, edits=[("clean.txt", text[head:], forged[forged.index("\nknown 1 "):])])
            self.assertEqual(code, 1)
            self.assertIn("known is not", err)
        self.rejects("processor time", edits=[("clean.txt", "\ncpu_s ", "\ncpu_s -")])

    def test_a_poor_decode_is_a_result_but_not_for_the_smoke_task(self):
        for arch in ARCHES:
            for name in ("clean", "noisy"):
                facts = record.read((folder(arch) / "good" / (name + ".txt")).read_text())
                del facts["bursts"][0]                                   # the first burst was lost
                self.assertEqual(record.counts(facts)["missing"], facts["known"][0]["bytes"] * 8)
                old = (folder(arch) / "good" / (name + ".txt")).read_text()
                real = facts["receiver_sha256"]
                hashed = hashlib.sha256(b"\x7fELF" + bytes(14) + ARCHES[arch].to_bytes(2, "little") + b"stand-in").hexdigest()
                edit = [(name + ".txt", old.replace(real, hashed), record.write(facts).replace(real, hashed))]
                code, err = self.judge(arch, edits=edit)
                self.assertEqual(code, 1)
                self.assertIn("smoke", err)
                saved, V.record.exact = V.record.exact, lambda f: True   # any other task: the same evidence is accepted
                try:
                    self.assertEqual(self.judge(arch, edits=edit), (0, ""))
                finally:
                    V.record.exact = saved


if __name__ == "__main__":
    unittest.main()

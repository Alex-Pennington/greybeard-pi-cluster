#!/usr/bin/env python3
"""Both job files against the controller's own loader and against gen_job.py, their cases, and the summary.

    python3 -B test_job.py          (needs PyYAML, as the controller does)
"""
import contextlib, io, json, sys, tempfile, unittest, zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parents[2] / "provision")]
import gen_job as G
import modes, record
import summarize as S


class Job(unittest.TestCase):
    def test_job_files(self):
        import autoqueue, general_job
        for arch in ("x86", "arm64"):
            path = HERE.parent / f"recording-decode-{arch}" / "job.yaml"
            spec = general_job.load(path.read_bytes())
            self.assertEqual(general_job.warnings(path, spec), [])
            pins = dict(bundle=spec["bundle"], binaries=spec["build"]["binaries"])
            self.assertEqual(spec, G.spec(arch, pins, spec["source"]["git_commit"]))
            self.assertEqual([t["params"]["mode"] for t in spec["tasks"]], modes.MODES)
            for t in spec["tasks"]:
                self.assertEqual(general_job.network(spec, t) == "loopback", t["params"]["mode"] in modes.SERIAL)
                peak, timeout, projected = G.limits(arch, t["params"]["mode"], G.evidence())
                own = general_job.task_limits(spec, t)
                self.assertTrue(peak <= own["peak_ram_mib"] and timeout <= own["timeout_seconds"] and projected <= 600)
            files = {p.relative_to(path.parent / "qualify").as_posix(): p.read_bytes()
                     for p in (path.parent / "qualify").rglob("*") if p.is_file()}
            self.assertEqual(len(autoqueue.cases(files, spec)), 5)

    def test_the_binaries_are_those_of_receiver_timing(self):
        import yaml
        for arch in ("x86", "arm64"):
            a, b = (yaml.safe_load((HERE.parent / f"{n}-{arch}" / "job.yaml").read_text())["build"]["binaries"]
                    for n in ("recording-decode", "receiver-timing"))
            self.assertEqual(a, b)


class Summary(unittest.TestCase):
    def test_tables(self):
        text = (HERE.parent / "recording-decode-arm64/qualify/good/clean.txt").read_text()
        facts = record.read(text)
        lost = record.write(dict(facts, bursts=facts["bursts"][1:]))
        blind = record.write(dict(facts, known=None, segment="s0001"))
        with tempfile.TemporaryDirectory() as tmp:
            for n, t in enumerate((text, lost, blind, text.replace("machine aarch64", "machine x86_64"))):
                with zipfile.ZipFile(Path(tmp) / f"{n}.zip", "w") as z:
                    z.writestr("attempt/clean.txt", t)
                    z.writestr("attempt/runner.log", "x")
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(S.main([tmp]), 0)
        out, n = out.getvalue(), facts["known"][0]["bytes"] * 8
        self.assertIn(f"| C3200S | clean | 3 / 4 | 3 | {4 * n} | 0 | {n} | 0 | ", out)
        self.assertIn("| C3200S | recorded | 2 | 2 | no error count | ", out)
        self.assertIn("## Pi 4 boards (arm64), 3 records", out)
        self.assertIn("## x86 hosts, 1 records", out)


if __name__ == "__main__":
    unittest.main()

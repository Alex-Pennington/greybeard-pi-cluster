#!/usr/bin/env python3
"""Both job files against the controller's own loader and against gen_job.py, and the summary on made-up receipts.

    python3 -B test_job.py          (needs PyYAML, as the controller does)
"""
import contextlib, io, json, sys, tempfile, unittest, zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parents[2] / "provision")]
import gen_job as G
import summarize as S


class Job(unittest.TestCase):
    def test_job_files(self):
        import general_job
        for arch in ("x86", "arm64"):
            path = HERE.parent / f"receiver-timing-{arch}" / "job.yaml"
            spec = general_job.load(path.read_bytes())
            self.assertEqual(general_job.warnings(path, spec), [])
            pins = dict(bundle=spec["bundle"], binaries=spec["build"]["binaries"])
            self.assertEqual(spec, G.spec(arch, pins, spec["source"]["git_commit"]))
            self.assertEqual(len(spec["tasks"]), len(G.SEEDS[arch]) * dict(x86=44, arm64=42)[arch])
            for t in spec["tasks"]:
                own = general_job.task_limits(spec, t)
                self.assertEqual(own["peak_ram_mib"] - G.GUARD_BELOW, t["params"]["guard"])
                self.assertEqual(general_job.network(spec, t) == "loopback", t["params"]["row"] in G.SERIAL)
            projected = [G.limits(arch, t, G.evidence())[2] for t in G.plan(arch)]
            self.assertLessEqual(max(projected), 1800)


def attempt(signal, peak, wall, exact=True, row="110D-C-3200VL-poor"):
    run = dict(tool="appc_rx", exit=0, cpu_s=wall, wall_s=wall, peak_mib=peak, peak_source="maxrss", floor_mib=60, vmpeak_mib=None)
    return dict(row=row, channel="poor", outcome="decoded", signal_s=signal, cpu_s=wall, wall_s=wall, peak_mib=peak, bit_exact=exact,
                receiver_runs=[run], load_before=1.0, host=dict(machine="aarch64", model="Raspberry Pi 4"))


class Summary(unittest.TestCase):
    def test_figures(self):
        s = S.summary([attempt(100, 50, 50), attempt(300, 150, 120, exact=False)], 1.5)
        self.assertEqual((s["runs"], s["exact"], s["cpu"], s["peak"]), (2, 1, 0.5, 150))
        self.assertAlmostEqual(s["slope"], 0.5)
        self.assertAlmostEqual(s["hour"], 3600 / 0.75)
        self.assertAlmostEqual(s["pi_memory"], S.PI_MIB / (0.5 + 2 * S.WAV_MIB_PER_S))
        self.assertEqual(S.summary([attempt(100, 600, 50), attempt(300, 1000, 120)], 1.5)["pi_memory"], 0)

    def test_receipts_become_one_table_per_host(self):
        with tempfile.TemporaryDirectory() as tmp:
            for n, (name, machine) in enumerate((("x86-one.0", "x86_64"), ("x86-one.1", "x86_64"), ("gb-a", "aarch64"), ("gb-b", "aarch64"))):
                t = attempt(100 + n, 50, 50)
                t["host"]["machine"] = machine
                with zipfile.ZipFile(Path(tmp) / f"{n}.zip", "w") as z:
                    z.writestr("attempt/timing.json", json.dumps(t))
                    z.writestr("metrics.json", json.dumps(dict(name=name, samples=[dict(load=2.5)])))
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(S.main([tmp]), 0)
        text = out.getvalue()
        self.assertEqual(text.count("## "), 2)
        self.assertIn("## x86-one (x86_64, 2 tasks, load 2.5 to 2.5)", text)
        self.assertIn("## Pi boards (aarch64, 2 tasks", text)
        self.assertNotIn("gb-a", text)


if __name__ == "__main__":
    unittest.main()

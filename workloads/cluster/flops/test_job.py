#!/usr/bin/env python3
"""Both job files against the controller's own loader and intake checks and against gen_job.py, and the analysis
on made-up receipts.

    python3 -B test_job.py          (needs PyYAML, as the controller does)
"""
import contextlib, io, json, sys, tempfile, unittest, zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path[:0] = [str(HERE), str(ROOT / "provision")]
import analyze as A
import gen_job as G


class Job(unittest.TestCase):
    def test_job_files(self):
        import general_job
        for arch in ("x86", "arm64"):
            path = HERE.parent / f"flops-{arch}" / "job.yaml"
            spec = general_job.load(path.read_bytes())
            self.assertEqual(general_job.warnings(path, spec), [])
            pins = dict(bundle=spec["bundle"], binaries=spec["build"]["binaries"])
            self.assertEqual(spec, G.spec(arch, pins, spec["source"]["git_commit"]))
            self.assertEqual(len(spec["tasks"]), 2 * G.REPEATS[arch])
            self.assertEqual(spec["build"].get("static_only", False), arch == "x86")
            for t in spec["tasks"]:
                self.assertEqual(general_job.network(spec, t), "none")
                self.assertEqual(general_job.task_limits(spec, t)["peak_ram_mib"], 160)
            argv = general_job.expand(spec["commands"]["flops"]["argv"],
                                      general_job.values(spec["tasks"][1], **general_job.PATHS[general_job.arch(spec)]))
            self.assertEqual(argv[:5], ["build/flops", "--task-id", "flops/tuned/r001", "--variant", "tuned"])

    def test_verifier_cases_pass_intake(self):
        import autoqueue, general_job
        for arch in ("x86", "arm64"):
            name = f"cluster/flops-{arch}"
            spec = general_job.load((ROOT / "workloads" / name / "job.yaml").read_bytes())
            rows = autoqueue.cases(autoqueue.on_disk(name, ROOT), spec)
            self.assertEqual(sorted(r["name"] for r, _, _ in rows),
                             ["good", "good-tuned", "other-build", "other-task", "wrong-checksum", "wrong-value"])
            for _, _, files in rows:
                self.assertEqual(list(files), ["flops.json"])


def attempt(machine, model, variant, rate, board=None):
    kernels = [dict(name=name, unit="bytes" if name == "triad_d" else "calls" if name.startswith("trans") else "flops",
                    rate_best=rate * (10 if name == "triad_d" else 1), cv=0.01) for name, _ in A.KERNELS]
    return dict(outcome="measured", variant=variant, kernels=kernels, build=dict(compiler="gcc 13.3.0", flags="-O2"),
                host=dict(machine=machine, cpu_model=model, board_model=board, temp_mc_before=40000, temp_mc_after=50000,
                          load1_before=None))


class Analysis(unittest.TestCase):
    def report(self, receipts, *options):
        with tempfile.TemporaryDirectory() as tmp:
            for n, (name, t) in enumerate(receipts):
                with zipfile.ZipFile(Path(tmp) / f"{n}.zip", "w") as z:
                    z.writestr("attempt/flops.json", json.dumps(t))
                    z.writestr("metrics.json", json.dumps(dict(name=name)))
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(A.main([*options, tmp]), 0)
        return out.getvalue()

    def receipts(self):
        pi, big, small = ("aarch64", "Cortex-A72", "Raspberry Pi 4 Model B Rev 1.5"), ("x86_64", "Big CPU"), ("x86_64", "Celeron N2930")
        out = [("gb-%d" % n, attempt(pi[0], pi[1], v, r, pi[2])) for n, r in enumerate((0.9e9, 1e9, 1.1e9)) for v in A.VARIANTS]
        out += [("x86-one.%d" % n, attempt(*big, v, 4e9 if v == "portable" else 6e9)) for n in range(2) for v in A.VARIANTS]
        out += [("x86-two.0", attempt(*small, "portable", 0.5e9))]
        unsupported = attempt(*small, "tuned", 1)
        unsupported.update(outcome="unsupported-cpu", kernels=[])
        return out + [("x86-two.0", unsupported)]

    def test_tables(self):
        text = self.report(self.receipts())
        self.assertIn("1 tasks measured nothing", text)
        self.assertIn("## Raspberry Pi 4 Model B Rev 1.5, Cortex-A72 (aarch64), portable", text)
        self.assertIn("3 tasks on 3 workers", text)
        self.assertIn("| LU solve, double, n 1000 | GFLOPS | 1.000 | 0.900 | 1.100 | 1.0 % |", text)
        self.assertIn("| LU solve, double, n 1000 | 4.00 | 0.50 |", text)                     # x86 over ARM, portable
        self.assertIn("| geometric mean of the FLOPS kernels | 4.00 | 0.50 |", text)
        self.assertIn("| LU solve, double, n 1000 | 1.00 | 1.50 |", text)                     # tuned over portable
        # 80 boards x 1 GFLOPS, 2 slots x 4 and 1 slot x 0.5, as the receipts show them
        self.assertIn("| LU solve, double, n 1000 | GFLOPS | 80.0 | 8.0 | 0.5 | 80.0 | 8.5 | 88.5 |", text)
        self.assertIn("| STREAM triad, 96 MiB | MB/s | 800000.0 |", text)
        for private in ("gb-0", "x86-one", "x86-two"):
            self.assertNotIn(private, text)

    def test_slots_are_parameters(self):
        text = self.report(self.receipts(), "--pi-boards", "40", "--pi-tasks", "4", "--x86-slots", "big=6", "--x86-slots", "N2930=2", "--names")
        self.assertIn("Raspberry Pi 4 Model B Rev 1.5, Cortex-A72 160 (40 boards x 4)", text)
        self.assertIn("| LU solve, double, n 1000 | GFLOPS | 160.0 | 24.0 | 1.0 | 160.0 | 25.0 | 185.0 |", text)
        self.assertIn("Big CPU (x86_64), x86-one", text)
        self.assertNotIn("gb-0", text)

    def test_two_board_models_share_the_boards(self):
        rows = [("gb-%d" % n, attempt("aarch64", "Cortex-A72", "portable", 1e9, "Pi 4 Rev 1.%d" % (4 if n < 3 else 5))) for n in range(4)]
        text = self.report(rows)
        self.assertIn("Pi 4 Rev 1.4, Cortex-A72 60 (60 boards x 1); Pi 4 Rev 1.5, Cortex-A72 20 (20 boards x 1)", text)
        self.assertIn("| LU solve, double, n 1000 | GFLOPS | 60.0 | 20.0 | 80.0 | 0.0 | 80.0 |", text)

    def test_unpacked_attempts(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "a").mkdir()
            (Path(tmp) / "a" / "flops.json").write_text(json.dumps(attempt("x86_64", "Some CPU", "portable", 2e9)))
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(A.main([tmp]), 0)
        self.assertIn("1 tasks on an unnamed worker", out.getvalue())


if __name__ == "__main__":
    unittest.main()

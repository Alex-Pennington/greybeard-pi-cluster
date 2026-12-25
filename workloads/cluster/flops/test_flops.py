#!/usr/bin/env python3
"""The verifier, the operation counts and the agreement of the files that state the same thing twice.

    python3 -I -B test_flops.py          (standard library only)
"""
import contextlib, io, json, re, sys, tempfile, unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import make_bundle as B
import verify as V

MACHINE = {"x86": (62, "x86_64"), "arm64": (183, "aarch64")}


def lu_count(n):
    """The operations of kernels.c lu_d, loop by loop."""
    ops = 0
    for k in range(n - 1):
        ops += 1 + (n - 1 - k)                          # the reciprocal, the scaling of the column
        ops += (n - 1 - k) * 2 * (n - 1 - k)            # the update of each later column
    ops += sum(2 * (n - 1 - k) for k in range(n - 1))   # L y = b
    ops += sum(1 + 2 * k for k in range(n))             # U x = y
    return ops


def chol_count(n):
    """The operations of kernels.c chol_cd, loop by loop."""
    ops = 0
    for j in range(n):
        ops += 4 * j + 2                                # the pivot sum, sqrt and reciprocal
        ops += (n - 1 - j) * (8 * j + 2)                # the column below it
    ops += 2 * sum(8 * i + 2 for i in range(n))         # the two triangular solves
    return ops


class Counts(unittest.TestCase):
    def test_closed_forms(self):
        for n in (1, 2, 7, 33, 100, 1000):
            self.assertEqual(V.lu_ops(n), lu_count(n))
            self.assertEqual(V.chol_ops(n), chol_count(n))
        self.assertEqual(V.lu_ops(1000), 668166499)
        self.assertEqual(V.chol_ops(33), 55462)
        self.assertEqual(V.fft_ops(1024), 2 * 5 * 1024 * 10)
        # The Linpack convention, 2/3 n^3 + 2 n^2, is within 0.1 % at n = 1000 and 1 % at n = 100.
        for n, tolerance in ((1000, 0.001), (100, 0.01)):
            self.assertLess(abs(V.lu_ops(n) / (2 * n ** 3 / 3 + 2 * n ** 2) - 1), tolerance)


class Agreement(unittest.TestCase):
    def test_flags_are_those_of_build_sh(self):
        text = (HERE / "build.sh").read_text()
        for flags in V.FLAGS.values():
            self.assertIn('"%s"' % flags, text)

    def test_kernel_table_is_that_of_flops_c(self):
        text = (HERE / "flops.c").read_text()
        calls = re.findall(r'^\s+\w+\(&results\[count\+\+\], "(\w+)", (.+), (\d+)\);$', text, re.M)
        self.assertEqual([c[0] for c in calls], list(V.KERNELS))
        for name, _, iters in calls:
            self.assertEqual(int(iters), V.KERNELS[name][2])
        self.assertIn("#define TRIAD_N ((size_t)1 << 22)", text)
        self.assertIn("reps = 7", text)

    def test_sources(self):
        self.assertEqual(B.SOURCES, V.SOURCES)
        self.assertLessEqual(set(B.SOURCES) | {"verify.py"}, set(B.ROOT_FILES))


class Verify(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(setattr, V, "HERE", V.HERE)

    def bundle(self, arch):
        """A stand-in for the unpacked bundle: the sources, and the first bytes of an ELF of that machine."""
        root = Path(self.tmp.name) / arch
        (root / "build").mkdir(parents=True, exist_ok=True)
        for name in V.SOURCES:
            (root / name).write_bytes((HERE / name).read_bytes())
        (root / "build" / "flops").write_bytes(b"\x7fELF\x02\x01" + bytes(12) + MACHINE[arch][0].to_bytes(2, "little"))
        V.HERE = root

    def run_case(self, task, variant, seed, text, exit_code=0, smoke="flops/portable/r001"):
        attempt = Path(tempfile.mkdtemp(dir=self.tmp.name))
        (attempt / "flops.json").write_text(text)
        with contextlib.redirect_stderr(io.StringIO()) as err, contextlib.redirect_stdout(io.StringIO()):
            code = V.main(["--task-id", task, "--variant", variant, "--seed", str(seed), "--attempt-dir", str(attempt),
                           "--exit", str(exit_code), "--smoke", smoke])
        return code, err.getvalue()

    def good(self, arch, name="good"):
        return (HERE.parent / f"flops-{arch}" / "qualify" / name / "flops.json").read_text()

    def test_committed_cases(self):
        for arch in MACHINE:
            self.bundle(arch)
            folder = HERE.parent / f"flops-{arch}" / "qualify"
            rows = json.loads((folder / "cases.json").read_text())
            self.assertEqual({r["expect"] for r in rows}, {"accept", "reject"})
            for row in rows:
                variant, repeat = re.fullmatch(r"flops/(\w+)/r(\d+)", row["task"]).groups()
                code, why = self.run_case(row["task"], variant, int(repeat), (folder / row["name"] / "flops.json").read_text())
                self.assertEqual(code, 0 if row["expect"] == "accept" else 1, (arch, row["name"], why))

    def test_fixtures_are_of_these_sources(self):
        for arch in MACHINE:
            self.bundle(arch)
            self.assertEqual(json.loads(self.good(arch))["build"]["source_sha256"], V.bundle()[1])

    def test_time_is_never_judged(self):
        self.bundle("x86")
        t = json.loads(self.good("x86"))
        for k in t["kernels"]:                          # a host a million times slower
            for key in ("reps_s", "min_s", "median_s", "max_s"):
                k[key] = [v * 1e6 for v in k[key]] if key == "reps_s" else k[key] * 1e6
            k["rate_best"], k["rate_median"] = k["rate_best"] / 1e6, k["rate_median"] / 1e6
        self.assertEqual(self.run_case("flops/portable/r001", "portable", 1, json.dumps(t))[0], 0)
        t["kernels"][0]["rate_best"] *= 2               # but a rate must be that of its times
        code, why = self.run_case("flops/portable/r001", "portable", 1, json.dumps(t))
        self.assertEqual(code, 1)
        self.assertIn("rate_best", why)

    def test_rejections(self):
        self.bundle("x86")

        def changed(edit, variant="portable"):
            t = json.loads(self.good("x86", "good" if variant == "portable" else "good-tuned"))
            edit(t)
            return self.run_case(f"flops/{variant}/r001", variant, 1, json.dumps(t))

        self.assertEqual(changed(lambda t: None)[0], 0)
        self.assertEqual(changed(lambda t: None, "tuned")[0], 0)
        for edit, word in ((lambda t: t["kernels"].pop(), "kernels"),
                           (lambda t: t["kernels"].reverse(), "out of order"),
                           (lambda t: t["kernels"][3].update(residual=1e9), "residual"),
                           (lambda t: t["kernels"][3].update(ok=False), "own check"),
                           (lambda t: t["kernels"][0].update(ops=1), "ops"),
                           (lambda t: t["kernels"][1].update(iters=3), "iters"),
                           (lambda t: t["kernels"][2]["reps_s"].pop(), "reps_s"),
                           (lambda t: t["kernels"][8].update(value=t["kernels"][8]["value"] * 1.0001), "value"),
                           (lambda t: t["kernels"][10].update(value=t["kernels"][10]["value"] + 1), "value"),
                           (lambda t: t.update(reps=5), "reps"),
                           (lambda t: t.update(iters_percent=5), "iters_percent"),
                           (lambda t: t["build"].update(source_sha256="0" * 64), "source_sha256"),
                           (lambda t: t["build"].update(flags="-O0"), "flags"),
                           (lambda t: t["host"].update(machine="aarch64"), "x86_64"),
                           (lambda t: t.update(outcome="unsupported-cpu"), "unsupported")):
            code, why = changed(edit)
            self.assertEqual(code, 1, why)
            self.assertIn(word, why)
        self.assertEqual(self.run_case("flops/portable/r001", "portable", 1, self.good("x86"), exit_code=2)[0], 1)
        self.assertEqual(self.run_case("flops/portable/r001", "portable", 2, self.good("x86"))[0], 1)
        self.assertEqual(self.run_case("flops/portable/r001", "portable", 1, '{"schema": NaN}')[0], 1)
        self.assertEqual(self.run_case("flops/portable/r001", "portable", 1, "[]")[0], 1)

    def test_checksum_is_exact_for_portable_only(self):
        self.bundle("x86")
        for variant, name, want in (("portable", "good", 1), ("tuned", "good-tuned", 0)):
            t = json.loads(self.good("x86", name))
            t["kernels"][0]["hash"] = "0" * 16          # the value still agrees; only the bits differ
            self.assertEqual(self.run_case(f"flops/{variant}/r001", variant, 1, json.dumps(t))[0], want)
        t = json.loads(self.good("x86"))
        t["kernels"][9]["hash"] = "0" * 16              # libm decides this one: never compared
        self.assertEqual(self.run_case("flops/portable/r001", "portable", 1, json.dumps(t))[0], 0)

    def test_unsupported_cpu(self):
        self.bundle("x86")
        t = json.loads(self.good("x86", "good-tuned"))
        t.update(outcome="unsupported-cpu", kernels=[])
        self.assertEqual(self.run_case("flops/tuned/r001", "tuned", 1, json.dumps(t))[0], 0)
        self.assertEqual(self.run_case("flops/tuned/r001", "tuned", 1, json.dumps(t), smoke="flops/tuned/r001")[0], 1)
        t["variant"] = "portable"
        self.assertEqual(self.run_case("flops/portable/r001", "portable", 1, json.dumps(t))[0], 1)


if __name__ == "__main__":
    unittest.main()

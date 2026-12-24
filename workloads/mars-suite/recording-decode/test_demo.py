#!/usr/bin/env python3
"""demo_task.py's forked steps, and that no script of this bundle starts a program outside it. No modem needed.

    python3 -B test_demo.py
"""
import ast, contextlib, io, os, resource, signal, sys, tempfile, unittest
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import demo_task, make_bundle


def fail(error):
    raise error


class Steps(unittest.TestCase):
    def quiet(self, call):
        """step(call) with the child's stderr in a file: (code, stderr)"""
        with tempfile.TemporaryFile("w+") as f, contextlib.redirect_stderr(f):
            code = demo_task.step(call)
            f.seek(0)
            return code, f.read()

    def test_exit_codes(self):
        for call, want in ((lambda: 0, 0), (lambda: 2, 2), (lambda: sys.exit(), 0), (lambda: sys.exit(3), 3),
                           (lambda: None, 1), (lambda: 256, 1), (lambda: -1, 1), (lambda: sys.exit("why"), 1),
                           (lambda: fail(MemoryError("full")), 1), (lambda: fail(KeyboardInterrupt()), 1)):
            self.assertEqual(self.quiet(call)[0], want)
        self.assertIn("MemoryError: full", self.quiet(lambda: fail(MemoryError("full")))[1])
        self.assertIn("'why'", self.quiet(lambda: sys.exit("why"))[1])

    def test_a_signal_is_not_a_success(self):
        for s in (signal.SIGKILL, signal.SIGSEGV):
            self.assertEqual(self.quiet(lambda: os.kill(os.getpid(), s))[0], -s)

    def test_output_that_cannot_be_written_is_not_a_success(self):
        with open("/dev/full", "w") as full, contextlib.redirect_stdout(full):
            code = self.quiet(lambda: print("x") or 0)[0]
        self.assertEqual(code, 1)

    def test_a_child_changes_nothing_in_the_parent(self):
        def call():
            os.waitpid = None
            os.chdir("/")
            return 0
        before = os.getcwd(), os.waitpid
        self.assertEqual(self.quiet(call)[0], 0)
        self.assertEqual((os.getcwd(), os.waitpid), before)

    def test_memory_of_one_step_is_not_counted_in_the_next(self):
        def peak():
            return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss >> 10
        with tempfile.TemporaryDirectory() as tmp:
            def big():
                return len(b"x" * (200 << 20)) and Path(tmp, "big").write_text(str(peak())) and 0
            self.assertEqual(demo_task.step(big), 0)
            self.assertEqual(demo_task.step(lambda: Path(tmp, "next").write_text(str(peak())) and 0), 0)
            a, b = (int(Path(tmp, n).read_text()) for n in ("big", "next"))
        self.assertGreater(a, 200)
        self.assertLess(b, a - 150)

    def task(self, *codes):
        """main() with steps that end as given: (exit, output, steps run)"""
        ran, codes = [], list(codes)

        def end(args):
            code = codes[len(ran)]
            ran.append(args)
            return code
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()) as out, \
                patch.object(demo_task, "step", end):
            code = demo_task.main(["--task-id", "t", "--mode", "D3S", "--seed", "1", "--attempt-dir", tmp + "/a", "--work-dir", tmp + "/w"])
        return code, out.getvalue(), len(ran)

    def test_exit_rules_of_the_task(self):
        self.assertEqual(self.task(0, 0, 0)[::2], (0, 3))
        self.assertEqual(self.task(1)[::2], (2, 1))
        self.assertEqual(self.task(0, 2)[::2], (2, 2))
        code, out, ran = self.task(0, 0, -11)
        self.assertEqual((code, ran), (2, 3))
        self.assertIn("noisy: killed by signal 11 (Segmentation fault)", out)


class Programs(unittest.TestCase):
    def test_no_script_names_an_interpreter_or_a_shell(self):
        for name in make_bundle.SCRIPTS:
            tree = ast.parse((HERE / name).read_text())
            docs = {id(n.body[0].value) for n in ast.walk(tree) if isinstance(n, (ast.Module, ast.FunctionDef, ast.ClassDef))
                    and n.body and isinstance(n.body[0], ast.Expr)}
            for n in ast.walk(tree):
                if isinstance(n, ast.Attribute):
                    self.assertNotIn(n.attr, ("executable", "system", "popen", "execv", "execve", "execvp", "posix_spawn"), name)
                if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs:
                    self.assertNotRegex(n.value, r"^/(usr/)?bin/|^(python3?|bash|sh)$", name)


if __name__ == "__main__":
    unittest.main()

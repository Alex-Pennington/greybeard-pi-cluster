#!/usr/bin/env python3
"""The rules of plan.py, verify_compare.py and compare.py on synthetic attempts, one mutation per rule, and job.yaml
against the tables. Usage: python3 -I -B test_compare.py   (needs PyYAML; MODEM_SRC=TREE also checks tasks.tsv
against runs.py at the NEW commit)"""
import contextlib, io, json, os, sys, tempfile, unittest, zipfile
from pathlib import Path
from unittest import mock

import yaml

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parents[2] / "provision")]
import compare as C
import compare_task as T
import gen_job as J
import gen_tasks as G
import plan as P
import verify_compare as V

PLAN = P.tasks()
A = "test/9600VL/s321/old"
S = "short/9600S-poor/s5000/new"


def meta(t):
    names = P.TEST if t["set"] == "test" else P.SHORT
    return dict(schema=P.SCHEMA, **{k: t[k] for k in ("set", "task", "build", "seed", *names)}, commit=P.builds()[t["build"]],
                machine="x86_64", binaries=dict(P.binaries()[t["build"]]), children_cpu_s=100.0, wall_s=101.0)


def attempt(task, errs=None, rounds=None, exact=10, cpu=50.0):
    """The files of a finished attempt whose lost blocks are `errs` {block: bit errors}."""
    t = PLAN[task]
    if t["set"] == "short":
        n, seed = int(t["trials"]), int(t["seed"])
        lines = [dict(rec=1, mode=t["mode"], channel=t["channel"], snr=int(t["snr_db"]), seed=seed + i, exact=int(i < exact),
                      clean=int(i < exact)) for i in range(n)]
        r = dict(mode=t["mode"], channel=t["channel"], snr_db=int(t["snr_db"]), trials=n, detected=n, mode_ok=n, exact=exact, clean=exact,
                 clean_exact=exact, wrong_pass=0, payload_ber=0.0 if exact == n else 1.5e-3, seeds=f"{seed}-{seed + n - 1}")
        return {"record.json": json.dumps(r) + "\n", "trials.jsonl": "".join(json.dumps(l) + "\n" for l in lines),
                "task.json": json.dumps(meta(t)), "exit": "0\n"}
    rate = t["class"][:4]
    bits = int(rate) * int(t["seconds"]) // 8 * 8
    size = 72 * 256 * P.BITS_PER_SYMBOL[rate] * 3 // 4 // 8
    blocks = bits // 8 // size
    e = [(errs or {}).get(b, 0) for b in range(blocks)]
    k = [(rounds or {}).get(b, 3) for b in range(blocks)]
    r = dict(row=t["row"], seed=int(t["seed"]), snr_offset_db=float(t["offset_db"]), seconds=float(t["seconds"]), path=t["path"],
             label=t["build"], rc=0, blocks=blocks, lost=sum(x > 0 for x in e), hard=sum(x > 0 or n > 8 for x, n in zip(e, k)),
             bits_sent=bits, bits_got=bits, bit_errors=sum(e), errors_full_blocks=sum(e), retries=0, rounds=k, errs=e, rx_cpu_s=cpu)
    return {"record.json": json.dumps(r) + "\n", "task.json": json.dumps(meta(t)), "exit": "0\n"}


def edit(files, name, **changes):
    r = json.loads(files[name])
    r.update(changes)
    return dict(files, **{name: json.dumps(r)})


class Rules(unittest.TestCase):
    def refused(self, task, files, words):
        with self.assertRaises(P.Reject) as e:
            P.check(PLAN[task], files)
        self.assertIn(words, str(e.exception))

    def test_every_score_is_accepted(self):
        self.assertEqual(sum(P.check(PLAN[A], attempt(A))["lost"]), 0)
        got = P.check(PLAN[A], attempt(A, errs={0: 5, 3: 900}, rounds={7: 9, 8: 8}))
        self.assertEqual((sum(got["lost"]), sum(got["hard"])), (2, 3))
        for exact in (0, 4, 10):
            self.assertEqual(P.check(PLAN[S], attempt(S, exact=exact))["exact"], exact)

    def test_a_burst_that_was_never_found_is_a_result(self):
        t, r = PLAN[A], json.loads(attempt(A)["record.json"])
        size = 72 * 256 * 6 * 3 // 4
        errs = [size // 2 + 1] * r["blocks"]                                # one.py adds 1 to a block with missing bytes
        f = edit(attempt(A), "record.json", bits_got=0, errs=errs, lost=len(errs), hard=len(errs), errors_full_blocks=sum(errs),
                 bit_errors=size // 2 * len(errs) + 10, rounds=[0] * len(errs))
        self.assertTrue(all(P.check(t, f)["lost"]))

    def test_another_tasks_record_is_refused(self):
        for k, v in dict(row="110D-C-8000VL-poor", seed=322, snr_offset_db=4.0, seconds=299.0, label="new", path="stream", rc=1).items():
            self.refused(A, edit(attempt(A), "record.json", **{k: v}), f"record {k}")
        for k, v in dict(task="test/9600VL/s322/old", build="new", seed="322", row="110D-C-8000VL-poor", offset_db="4", seconds="299",
                         path="stream").items():
            self.refused(A, edit(attempt(A), "task.json", **{k: v}), f"{k} ")
        for k, v in dict(mode="6400S", channel="awgn", snr_db=27, trials=9, seeds="5000-5008").items():
            self.refused(S, edit(attempt(S), "record.json", **{k: v}), f"record {k}")

    def test_commit_and_binary_hashes(self):
        self.refused(A, edit(attempt(A), "task.json", commit=P.builds()["new"]), "commit")
        self.refused(A, edit(attempt(A), "task.json", binaries=P.binaries()["new"]), "binary hashes")
        for name in P.BINARIES:
            self.refused(A, edit(attempt(A), "task.json", binaries=dict(P.binaries()["old"], **{name: "0" * 64})), "binary hashes")
        self.refused(A, edit(attempt(A), "task.json", machine="aarch64"), "machine")

    def test_counts_are_computed_again(self):
        f = attempt(A, errs={2: 40})
        n = json.loads(f["record.json"])["blocks"]
        for changes, words in ((dict(lost=0), "lost"), (dict(hard=0), "hard"), (dict(blocks=n - 1), "blocks"), (dict(errs=[0] * (n - 1)), "errs"),
                               (dict(rounds=[1] * (n + 1)), "rounds"), (dict(bit_errors=39), "bit_errors"), (dict(bit_errors=10**7), "bit_errors"),
                               (dict(errors_full_blocks=41), "errors_full_blocks"), (dict(bits_sent=8), "bits_sent"),
                               (dict(bits_got=8), "not all received"), (dict(rx_cpu_s=0), "rx_cpu_s"), (dict(lost=True), "lost")):
            self.refused(A, edit(f, "record.json", **changes), words)
        f = attempt(S, exact=7)
        for changes, words in ((dict(exact=8), "exact"), (dict(detected=9), "detected"), (dict(clean=6), "clean"), (dict(wrong_pass=1), "wrong_pass"),
                               (dict(payload_ber=2), "payload_ber"), (dict(exact=11), "exact"), (dict(mode_ok=-1), "mode_ok")):
            self.refused(S, edit(f, "record.json", **changes), words)
        self.refused(S, dict(f, **{"trials.jsonl": f["trials.jsonl"] + f["trials.jsonl"].splitlines()[0]}), "seeds")
        self.refused(S, dict(f, **{"trials.jsonl": f["trials.jsonl"].replace("9600S", "6400S")}), "not this task's")
        self.refused(S, edit(attempt(S), "record.json", payload_ber=float("nan")), "payload_ber")

    def test_an_incomplete_run_is_refused(self):
        for name in ("record.json", "task.json", "exit"):
            f = attempt(A)
            del f[name]
            self.refused(A, f, name)
        f = attempt(S)
        del f["trials.jsonl"]
        self.refused(S, f, "trials.jsonl")
        self.refused(A, dict(attempt(A), exit="2\n"), "did not complete")
        self.refused(A, dict(attempt(A), **{"record.json": "{"}), "not JSON")


class Verifier(unittest.TestCase):
    def run_it(self, task, files, exit="0", seed=None):
        with tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR")) as d, contextlib.redirect_stderr(io.StringIO()) as err, \
                contextlib.redirect_stdout(io.StringIO()), mock.patch.object(V, "bundle_binaries", lambda b: P.binaries()[b]):
            for n, text in files.items():
                (Path(d) / n).write_text(text)
            code = V.main(["--task-id", task, "--seed", seed or PLAN[task]["seed"], "--attempt-dir", d, "--exit", exit])
        return code, err.getvalue()

    def test_accepts_and_rejects(self):
        self.assertEqual(self.run_it(A, attempt(A, errs={1: 1}))[0], 0)
        self.assertEqual(self.run_it(S, attempt(S))[0], 0)
        self.assertEqual(self.run_it(A, attempt(A), exit="2")[0], 1)
        self.assertEqual(self.run_it(A, attempt(A), seed="9")[0], 1)
        self.assertEqual(self.run_it("test/9600VL/s322/old", attempt(A))[0], 1)
        self.assertEqual(self.run_it(A, dict(attempt(A), **{"record.json": "[]"}))[0], 1)

    def test_the_smoke_task_needs_its_known_answer(self):
        self.assertIn(V.SMOKE_TASK, PLAN)
        self.assertTrue(V.SMOKE_ANSWER)
        errs, answer = V.SMOKE_ANSWER.get("errs"), attempt(V.SMOKE_TASK)
        self.assertIsNone(errs)
        self.assertEqual(self.run_it(V.SMOKE_TASK, edit(answer, "record.json", **V.SMOKE_ANSWER))[0], 0)
        code, err = self.run_it(V.SMOKE_TASK, attempt(V.SMOKE_TASK, errs={0: 1}))
        self.assertEqual(code, 1)
        self.assertIn("known answer", err)

    def test_foreign_binaries_in_the_bundle(self):
        with mock.patch.object(V, "bundle_binaries", lambda b: {}), self.assertRaises(P.Reject):
            V.verify(A, 321, ".", 0)


class Compare(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR"))
        self.addCleanup(self.tmp.cleanup)

    def put(self, task, files, name=None):
        with zipfile.ZipFile(Path(self.tmp.name) / ((name or task.replace("/", "_")) + ".zip"), "w") as z:
            for n, text in files.items():
                z.writestr("attempt/" + n, text)

    def fill(self, special=(), skip=()):
        special = dict(special)
        for t in PLAN:
            if t not in skip:
                self.put(t, special.get(t) or attempt(t))

    def run_it(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = C.main([self.tmp.name])
        return code, out.getvalue()

    def line(self, text, start):
        return next(l for l in text.splitlines() if l.startswith(start)).split()

    def test_all_tasks_give_the_sums_and_a_verdict(self):
        old, new, short = "test/9600VL/s322/old", "test/9600VL/s322/new", "short/6400S-poor/s5000/old"
        self.fill({old: attempt(old, errs={0: 9, 1: 9, 2: 9}, rounds={5: 20}), new: attempt(new, errs={2: 9, 4: 9}, cpu=20.0),
                   short: attempt(short, exact=6)})
        code, text = self.run_it()
        self.assertEqual(code, 0, text)
        n = json.loads(attempt(old)["record.json"])["blocks"]
        self.assertEqual(self.line(text, "9600VL "), ["9600VL", "20/20", str(20 * n), "3", "2", "4", "2", "2", "1", "1000", "970"])
        self.assertEqual(self.line(text, "8000VL ")[1:2] + self.line(text, "8000VL ")[3:9], ["10/10"] + ["0"] * 6)
        self.assertEqual(self.line(text, "total ")[1], "60/60")
        self.assertEqual(self.line(text, "6400S-poor"), ["6400S-poor", "6/10", "10/10", "1.50e-03", "0.00e+00", "100", "100"])
        self.assertIn("VERDICT, all 142 tasks", text)
        self.assertIn("9600VL: new is better: lost blocks 3 old, 2 new", text)
        self.assertIn("8000VL: both builds lost blocks 0", text)
        self.assertIn("short total: new is better: exact messages 106 old, 110 new of 110", text)

    def test_the_old_build_can_win(self):
        new = "test/3200VL/s321/new"
        self.fill({new: attempt(new, errs={0: 9})})
        self.assertIn("3200VL: old is better: lost blocks 0 old, 1 new", self.run_it()[1])

    def test_missing_tasks_are_named_and_there_is_no_verdict(self):
        gone = {"test/9600VL/s325/new", "short/9600VL-static2/s5000/old"}
        self.fill(skip=gone)
        code, text = self.run_it()
        self.assertEqual(code, 1)
        self.assertEqual({l.split()[1] for l in text.splitlines() if l.startswith("MISSING")}, gone)
        self.assertIn("NO VERDICT: 2 of 142 tasks missing", text)
        self.assertNotIn("VERDICT, all", text)
        self.assertNotIn("better", text)
        self.assertEqual(self.line(text, "9600VL ")[1], "19/20")                      # a lone build is not summed
        self.assertIn("missing", self.line(text, "9600VL-static2"))

    def test_an_empty_folder_names_all_tasks(self):
        code, text = self.run_it()
        self.assertEqual((code, text.count("MISSING ")), (1, 142))

    def test_refused_receipts_block_the_verdict(self):
        self.fill()
        self.put(A, attempt(A, errs={0: 1}), "again")                                  # other counts
        (Path(self.tmp.name) / "bad.zip").write_bytes(b"no zip")
        self.put(A, {"exit": "0"}, "foreign")
        code, text = self.run_it()
        self.assertEqual((code, text.count("REFUSED ")), (1, 3))
        self.assertIn("NO VERDICT: 0 of 142 tasks missing, 3 receipts refused", text)

    def test_an_equal_second_receipt_counts_once(self):
        self.fill()
        self.put(A, attempt(A, cpu=70.0), "zagain")
        code, text = self.run_it()
        self.assertEqual((code, self.line(text, "9600VL ")[1]), (0, "20/20"))


def command(task_id, /, **changes):
    """compare_task.py's argv for a task, with changed parameters."""
    t = dict(PLAN[task_id], **changes)
    return ["compare_task.py", t["set"], t["task"], t["build"], t["seed"], *(t[k] for k in (P.TEST if t["set"] == "test" else P.SHORT)), "A", "W"]


class Task(unittest.TestCase):
    def test_parameters_must_be_the_tasks(self):
        for task, changes in ((A, dict(build="new")), (A, dict(seed="1")), (A, dict(offset_db="6")), (A, dict(seconds="30")),
                              (A, dict(row="x")), (A, dict(path="stream")), (S, dict(bytes="1")), (S, dict(snr_db="0")), (A, dict(task="x"))):
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(T.main(command(task, **changes)), 64, changes)

    def test_only_an_unfinished_run_fails(self):
        for lost, code, crash in ((3, 0, None), (0, 2, RuntimeError("killed")), (0, 2, SystemExit(0))):
            with tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR")) as d, contextlib.redirect_stderr(io.StringIO()), \
                    mock.patch.object(T, "ROOT", Path(d)), mock.patch.object(T, "run_test", side_effect=crash, return_value={"record.json": "{}"}):
                for n in P.BINARIES:
                    f = Path(d) / "build/old" / n
                    f.parent.mkdir(parents=True, exist_ok=True)
                    f.write_bytes(b"x")
                self.assertEqual(T.main(command(A)[:-2] + [d + "/a", d + "/w"]), code)
                self.assertEqual((Path(d) / "a/exit").read_text(), f"{code}\n")
                self.assertEqual((Path(d) / "a/record.json").exists(), code == 0)


class Job(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw = (HERE / "job.yaml").read_bytes()
        cls.spec = yaml.safe_load(cls.raw)

    def test_the_plan(self):
        rates = {r: sum(t["class"] == r and t["set"] == "test" for t in PLAN.values()) for r in ("9600VL", "8000VL", "6400VL", "4800VL", "3200VL")}
        self.assertEqual(rates, {"9600VL": 40, "8000VL": 20, "6400VL": 20, "4800VL": 20, "3200VL": 20})
        self.assertEqual(sum(t["set"] == "short" for t in PLAN.values()), 22)
        for t in PLAN:
            self.assertIn(t[:-3] + {"old": "new", "new": "old"}[t[-3:]], PLAN)

    @unittest.skipUnless(os.environ.get("MODEM_SRC"), "MODEM_SRC is not set")
    def test_tasks_are_the_lines_of_runs_py(self):
        self.assertEqual((HERE / "tasks.tsv").read_text(), G.render(os.environ["MODEM_SRC"]))

    def test_a_line_of_another_form_is_refused(self):
        for bad in ("python3 .scratch-62/sweep/one.py 9600 1 5 300 $OLD new $OUT", "python3 x.py 9600 1 5 300 $OLD old $OUT",
                    "python3 .scratch-62/sweep/one.py 9600 1 5 300 $OLD old $OUT stream"):
            self.assertRaises(AssertionError, G.test_line, bad)

    def test_tasks_and_parameters(self):
        self.assertEqual([t["id"] for t in self.spec["tasks"]], list(PLAN))
        for t in self.spec["tasks"]:
            p = PLAN[t["id"]]
            names = P.TEST if p["set"] == "test" else P.SHORT
            self.assertEqual((t["group"], t["seed"], t["params"]), (p["set"], int(p["seed"]), {k: p[k] for k in ("build", *names)}))

    def test_command_lines_are_what_the_task_script_takes(self):
        import general_job as R
        for t in self.spec["tasks"]:
            argv = R.expand(self.spec["commands"][t["group"]]["argv"], R.values(t, attempt_dir="A", work_dir="W"))
            self.assertEqual(argv, ["/usr/bin/python3", "-I", *command(t["id"])])

    def test_commits_and_binaries(self):
        b = P.builds()
        self.assertEqual(self.spec["source"]["git_commit"], b["new"])
        self.assertIn(b["old"], self.spec["build"]["command"])
        self.assertIn(b["old"], (HERE / "README.md").read_text())
        self.assertEqual(self.spec["build"]["binaries"], {f"build/{k}/{n}": h for k, v in P.binaries().items() for n, h in v.items()})
        self.assertNotEqual(P.binaries()["old"]["dsp/appc_rx"], P.binaries()["new"]["dsp/appc_rx"])
        self.assertEqual(P.binaries()["old"]["conformance/m110d_chan"], P.binaries()["new"]["conformance/m110d_chan"])

    def test_limits_follow_the_measurements(self):
        ev = J.evidence()
        self.assertEqual(set(ev), {t["class"] for t in PLAN.values()})
        for t in self.spec["tasks"]:
            e, r = ev[PLAN[t["id"]]["class"]], t["resources"]
            self.assertEqual(e["builds"], {"old", "new"})
            self.assertEqual(r, J.limits(e))
            self.assertGreaterEqual(r["peak_ram_mib"], 1.2 * e["rss_mib"])
            self.assertGreaterEqual(r["peak_ram_mib"] + 256, 1.2 * e["vmpeak_mib"])
            self.assertLessEqual(J.HOST_FACTOR * e["time_s"], 3600)                    # the slowest host: within the hour
            self.assertGreaterEqual(r["timeout_seconds"], J.TIME_MARGIN * e["time_s"])
            self.assertLessEqual(r["timeout_seconds"], 3600)

    def test_smoke_and_contract(self):
        import general_job as R
        self.assertEqual(self.spec["smoke"], dict(task=V.SMOKE_TASK, boards=1, expect_exit=0))
        self.assertEqual(R.warnings(HERE / "job.yaml", R.load(self.raw)), [])


if __name__ == "__main__":
    unittest.main(verbosity=1)

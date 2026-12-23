#!/usr/bin/env python3
"""combine.py against synthetic segment records. Usage: python3 -I test_combine.py
(standard library only; writes under a fresh temporary directory)"""
import json, os, subprocess, sys, tempfile, unittest, zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import combine as C
import verify_full as V
from test_verify_full import record

ROW = "110A-2400L-1fixed"                  # 9 segments of 400 s; max_ber 1e-5
WHOLE = "110D-D-static-3k-wid10L"
LONG = "110D-D-wid0L-awgn"                  # three segments of 1200 s and one unbroken 3600 s run
TOTAL = 9 * 2400 * 400
MAXE = V.pass_line_errors(1e-5, TOTAL)     # 86
SEG_MAXE = V.pass_line_errors(1e-5, 2400 * 400)


def segments(errors=(), **kw):
    """The nine records of ROW; errors[i] is segment i+1's error count."""
    return [record(ROW, k=k, errors=errors[k - 1] if k <= len(errors) else 0, **kw) for k in range(1, 10)]


NEW = HERE.parent / "modem-110-full-x86-2"   # the replacement job: a higher limit for the serial file tasks
OLD_MIB, NEW_MIB = 1088.0, 1408.0            # ROW's file path in the first job and in the replacement


def with_limit(records, mib):
    for r in records:
        r["run_time"]["memory"]["limit_mb"] = mib
    return records


class OwnPin(unittest.TestCase):
    """A job with its own modem_commit.txt is scored against that commit, and the finished jobs against theirs."""

    def test_each_job_accepts_only_its_own_commit(self):
        d = Path(tempfile.mkdtemp(dir=os.environ.get("TMPDIR")))
        job, commits = d / "job", {}
        job.mkdir()
        for name in ("rows.txt", "row_table.tsv", "limits.tsv"):
            (job / name).write_bytes((HERE / name).read_bytes())
        (job / "modem_commit.txt").write_text("a" * 40 + "\n")
        for name, commit in (("old", C.L.commit()), ("new", "a" * 40)):
            (d / name).mkdir()
            for i, r in enumerate(segments()):
                r["modem"]["commit"] = commit
                (d / name / f"{i}.json").write_text(json.dumps(r))
        for where, folder, verdict in ((job, "new", "pass"), (HERE, "old", "pass"), (job, "old", "invalid"), (HERE, "new", "invalid")):
            results, _ = C.combine([d / folder], where)
            self.assertEqual(next(r for r in results if (r["row"], r["path"]) == (ROW, "file"))["verdict"], verdict, (where, folder))


class Replacement(unittest.TestCase):
    def run_on(self, records, listed=()):
        """combine() over `records` with the replacement's plan and a verified.tsv listing (seed, sha) of ROW."""
        d = Path(tempfile.mkdtemp(dir=os.environ.get("TMPDIR")))
        job, inputs = d / "job", d / "in"
        job.mkdir()
        inputs.mkdir()
        (job / "limits.tsv").write_text((NEW / "limits.tsv").read_text())
        (job / "verified.tsv").write_text("\t".join(C.L.VERIFIED) + "\n" + "".join(
            f"conformance/{ROW}/d{s}c{s}\t{sha}\t{int(OLD_MIB)}\n" for s, sha in listed))
        for i, r in enumerate(records):
            (inputs / f"{i:02}.json").write_text(json.dumps(r))
        results, refused = C.combine([inputs], job)
        self.assertEqual(refused, [])
        return next(r for r in results if (r["row"], r["path"]) == (ROW, "file"))

    def test_new_limit_records_are_accepted(self):
        self.assertEqual(self.run_on(with_limit(segments(), NEW_MIB))["verdict"], "pass")

    def test_old_limit_is_refused_for_a_task_not_in_verified_tsv(self):
        recs = with_limit(segments(), NEW_MIB)
        with_limit(recs[:1], OLD_MIB)
        r = self.run_on(recs, listed=[(102, "b" * 64)])
        self.assertEqual((r["verdict"], r["present"]), ("invalid", 8))
        self.assertIn("is not the declared 1408", r["problems"][0])

    def test_old_limit_is_accepted_for_a_listed_task_with_its_sha(self):
        recs = with_limit(segments(), NEW_MIB)
        with_limit(recs[:1], OLD_MIB)
        self.assertEqual(self.run_on(recs, listed=[(101, "b" * 64)])["verdict"], "pass")
        r = self.run_on(recs, listed=[(101, "c" * 64)])                     # another result: not the listed receipt
        self.assertEqual(r["verdict"], "invalid")
        self.assertIn("is not the declared 1408", r["problems"][0])

    def test_one_task_in_both_jobs_counts_once_and_a_missing_one_never_passes(self):
        recs = with_limit(segments(), NEW_MIB) + with_limit([record(ROW, k=1)], OLD_MIB)
        r = self.run_on(recs, listed=[(101, "b" * 64)])
        self.assertEqual((r["verdict"], r["present"], r["parts"][0]["records"]), ("pass", 9, 2))
        r = self.run_on(recs[1:], listed=[(101, "b" * 64)])                 # 101 from the first job only
        self.assertEqual(r["verdict"], "pass")
        r = self.run_on(recs[1:-1], listed=[(101, "b" * 64)])
        self.assertEqual((r["verdict"], r["missing"]), ("incomplete", [101]))


class Combine(unittest.TestCase):
    def run_on(self, records, zips=False):
        d = Path(tempfile.mkdtemp(dir=os.environ.get("TMPDIR")))
        for i, r in enumerate(records):
            if zips:
                with zipfile.ZipFile(d / f"{i:02}.zip", "w") as z:
                    z.writestr("attempt/records/r.json", json.dumps(r))
                    z.writestr("metrics.json", "{}")
            else:
                (d / f"{i:02}.json").write_text(json.dumps(r))
        results, refused = C.combine([d])
        return d, {(r["row"], r["path"]): r for r in results if not r["unbroken"]}, refused

    def one(self, records, row=ROW, path="file", **kw):
        _, results, refused = self.run_on(records, **kw)
        self.assertEqual(refused, [])
        return results[row, path]

    def test_complete_row_sums_bits_and_errors(self):
        for zips in (False, True):
            r = self.one(segments((1, 2, 3)), zips=zips)
            self.assertEqual((r["verdict"], r["bits"], r["errors"], r["max_errors"], r["present"], r["required"], r["flagged"]),
                             ("pass", TOTAL, 6, MAXE, 9, 9, []))

    def test_pass_fail_boundary_is_on_the_total_not_on_a_segment(self):
        self.assertEqual((MAXE, SEG_MAXE), (86, 9))
        # every segment alone is over its own line, the total is exactly at the row's: pass
        r = self.one(segments([MAXE - 8 * 10] + [10] * 8))
        self.assertEqual((r["verdict"], r["errors"]), ("pass", MAXE))
        r = self.one(segments([MAXE - 8 * 10 + 1] + [10] * 8))
        self.assertEqual((r["verdict"], r["errors"]), ("fail", MAXE + 1))
        self.assertEqual(self.one(segments([MAXE + 1]))["verdict"], "fail")

    def test_missing_segment_is_incomplete_never_passed(self):
        r = self.one(segments()[:-1])
        self.assertEqual((r["verdict"], r["missing"], r["bits"]), ("incomplete", [109], None))
        _, results, _ = self.run_on([])
        self.assertEqual(len(results), 182)
        self.assertEqual({r["verdict"] for r in results.values()}, {"incomplete"})

    def test_an_identical_duplicate_counts_once(self):
        r = self.one(segments((0, 0, 0, 3)) + [record(ROW, k=4, errors=3)])
        self.assertEqual((r["verdict"], r["errors"], r["bits"], r["present"]), ("pass", 3, TOTAL, 9))
        self.assertEqual([p["records"] for p in r["parts"]], [1, 1, 1, 2, 1, 1, 1, 1, 1])

    def test_a_differing_duplicate_is_invalid(self):
        for field, change in (("bit_errors", lambda r: r.update(bit_errors=1)),
                              ("received_sha256", lambda r: r.update(received_sha256="c" * 64)),
                              ("eom", lambda r: r["receiver"].update(eom=False))):
            other = record(ROW, k=4)
            change(other)
            r = self.one(segments() + [other])
            self.assertEqual(r["verdict"], "invalid", field)
            self.assertIn(f"duplicate record of seed 104 differs in {field}", r["problems"][0])

    def test_mixed_commit_is_invalid(self):
        recs = segments()
        recs[2]["modem"]["commit"] = "0" * 40
        r = self.one(recs)
        self.assertEqual(r["verdict"], "invalid")
        self.assertIn("modem.commit", r["problems"][0])

    def test_a_record_of_another_length_or_seed_is_invalid(self):
        full = record(ROW)                                   # a seed-1 full-length record of a segmented row
        full.update(record_class="conformance", conformance=True, seeds={"data": 1, "channel": 1})
        r = self.one(segments() + [full])
        self.assertEqual(r["verdict"], "invalid")
        self.assertIn("seed 1 is not a task of this row", r["problems"][0])
        recs = segments()
        recs[0]["duration"]["override"] = "--seconds 800.0"
        self.assertEqual(self.one(recs)["verdict"], "invalid")

    def test_segment_that_did_not_acquire_or_lost_eom_is_flagged(self):
        recs = segments()
        recs[1]["receiver"]["eom"] = False                   # errors alone decide the row: it passes, flagged
        r = self.one(recs)
        self.assertEqual((r["verdict"], r["flagged"]), ("pass", [102]))
        recs = segments()
        bits = recs[4]["bits_sent"]
        recs[4] = record(ROW, k=5, errors=bits, result="fail")
        recs[4]["receiver"] = {"acquired": False, "eom": False}
        recs[4]["alignment"] = {"delivered_bits": 0, "missing_bits": bits, "extra_bits": 0}
        r = self.one(recs)
        self.assertEqual((r["verdict"], r["flagged"], r["errors"]), ("fail", [105], bits))
        d, _, _ = self.run_on(recs)
        text = C.report(*C.combine([d]))
        self.assertIn("FLAG: seeds 105", text)
        self.assertIn("acquired=NO", text)

    def test_paths_are_separate_and_a_whole_row_keeps_its_record_verdict(self):
        _, results, refused = self.run_on(segments() + segments((MAXE + 1,), stream=True) + [record(WHOLE, errors=10 ** 5)])
        self.assertEqual(refused, [])
        self.assertEqual((results[ROW, "file"]["verdict"], results[ROW, "stream"]["verdict"]), ("pass", "fail"))
        self.assertEqual(results[WHOLE, "file"]["verdict"], "fail")

    def test_the_unbroken_run_is_its_own_verdict_and_is_never_summed_or_hidden(self):
        parts = [record(LONG, k=k) for k in (1, 2, 3)]
        bad = record(LONG, k=0, errors=432)
        d, _, refused = self.run_on(parts + [bad])
        self.assertEqual(refused, [])
        results, _ = C.combine([d])
        by = {(r["row"], r["path"], r["unbroken"]): r for r in results}
        row, whole = by[LONG, "file", False], by[LONG, "file", True]
        self.assertEqual((row["verdict"], row["errors"], row["present"], row["required"]), ("pass", 0, 3, 3))
        self.assertEqual((whole["verdict"], whole["errors"], whole["bits"]), ("fail", 432, 270000))
        text = C.report(results, [])
        self.assertIn(f"FAIL       {LONG} file UNBROKEN full-length run", text)
        self.assertIn("unbroken_pass=0 unbroken_fail=1 unbroken_incomplete=1 unbroken_invalid=0 unbroken_runs=2", text)

    def test_a_missing_unbroken_run_is_incomplete(self):
        d, _, _ = self.run_on([record(LONG, k=k) for k in (1, 2, 3)])
        results, _ = C.combine([d])
        by = {(r["row"], r["path"], r["unbroken"]): r["verdict"] for r in results}
        self.assertEqual((by[LONG, "file", False], by[LONG, "file", True]), ("pass", "incomplete"))
        every = [record(l["row"], k=int(l["segment"]), stream=l["rx_path"] == "stream")
                 for l in V.load_limits().values() if not V.is_unbroken(l)]
        d, _, _ = self.run_on(every)
        p = subprocess.run([sys.executable, "-I", str(HERE / "combine.py"), str(d)], capture_output=True, text=True)
        self.assertEqual(p.returncode, 1, p.stdout[-600:])
        self.assertIn("unbroken_incomplete=2", p.stdout)
        self.assertIn(f"INCOMPLETE {LONG} file UNBROKEN", p.stdout)

    def test_report_says_it_is_segmented_and_exit_status(self):
        d, _, _ = self.run_on(segments())
        p = subprocess.run([sys.executable, "-I", str(HERE / "combine.py"), str(d)], capture_output=True, text=True)
        self.assertEqual(p.returncode, 1, p.stderr)          # the other row-paths are incomplete
        self.assertIn("SEGMENTED MEASUREMENT", p.stdout)
        self.assertIn(f"PASS       {ROW} file segments=9 present=9/9", p.stdout)
        every = [record(l["row"], k=int(l["segment"]), stream=l["rx_path"] == "stream") for l in V.load_limits().values()]
        d, results, refused = self.run_on(every)
        p = subprocess.run([sys.executable, "-I", str(HERE / "combine.py"), str(d)], capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stdout[-600:])
        self.assertIn("pass=182 fail=0 incomplete=0 invalid=0", p.stdout)
        self.assertIn("unbroken_pass=2 unbroken_fail=0", p.stdout)
        (d / "junk.zip").write_bytes(b"not a zip")
        p = subprocess.run([sys.executable, "-I", str(HERE / "combine.py"), str(d)], capture_output=True, text=True)
        self.assertEqual(p.returncode, 1)
        self.assertIn("refused_inputs=1", p.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)

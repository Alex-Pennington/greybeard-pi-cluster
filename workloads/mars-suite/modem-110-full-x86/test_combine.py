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

    def test_duplicate_segment_is_invalid(self):
        r = self.one(segments() + [record(ROW, k=4)])
        self.assertEqual(r["verdict"], "invalid")
        self.assertIn("duplicate record of seed 104", r["problems"][0])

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
        self.assertIn("unbroken_pass=0 unbroken_fail=1 unbroken_incomplete=0 unbroken_invalid=0 unbroken_runs=1", text)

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
        self.assertIn("unbroken_incomplete=1", p.stdout)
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
        self.assertIn("unbroken_pass=1 unbroken_fail=0", p.stdout)
        (d / "junk.zip").write_bytes(b"not a zip")
        p = subprocess.run([sys.executable, "-I", str(HERE / "combine.py"), str(d)], capture_output=True, text=True)
        self.assertEqual(p.returncode, 1)
        self.assertIn("refused_inputs=1", p.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)

#!/usr/bin/env python3
"""Negative controls and positive cases for verify_task.py.
Usage: [MODEM_SRC=DIR] python3 -I test_verify_task.py
Set TMPDIR to the node's scratch disk. With MODEM_SRC (README "Check the row list") the 182 real
pinned reference records are also checked."""
import copy, json, os, subprocess, sys, tempfile, unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import verify_task as V

SRC = os.environ.get("MODEM_SRC")
SMOKE = V.SMOKE_ROW
SHA_A, SHA_B = "a" * 64, "b" * 64
D, C = 1, 1


def good(group, row=None):
    """A valid synthetic record for the group, shaped like the runner's output at the pinned commit."""
    row = row or (SMOKE if group == "smoke" else "110A-2400L-1fixed" if group != "short" else "110B-C-3200VL-awgn")
    rate, tkind, tmax, tsnr = V.load_table()[row]
    secs = V.expected_seconds(group, row)
    bits = (int(rate * secs) // 8) * 8
    zero = group in ("smoke", "zero")
    bad = group == "knownbad"
    r = {
        "schema": V.SCHEMA, "record_class": V.RECORD_CLASS[group], "conformance": False,
        "row_id": row, "kind": tkind, "rate_bps": rate,
        "channel": {"model": "none"} if zero else {"model": "watterson"},
        "simulator": None if zero else {"name": "m110d_chan"},
        "modem": {"repository": V.REPO, "commit": V.PINNED_COMMIT, "tree_dirty": False},
        "seeds": {"data": D, "channel": None if zero else C},
        "data": {"pattern": "jitc-2047", "sha256": SHA_A, "bits": bits},
        "duration": {"signal_s": secs + 5.0, "full_bits": bits * 100, "override": f"--seconds {secs}.0", "full_length": False},
        "bits_sent": bits, "bit_errors": 0,
        "alignment": {"method": "x", "delivered_bits": bits, "missing_bits": 0, "extra_bits": 0, "slip_hint": None},
        "receiver": {"acquired": True, "eom": True},
        "received_sha256": SHA_B,
        "pass_line": {"max_ber": 0 if zero else tmax, "max_errors": 0 if zero else V.pass_line_errors(tmax, bits), "basis": "x"},
        "result": "fail" if bad else "pass", "run_status": "complete",
        "run_time": {"memory": {"peak_mb": 101.5, "limit_mb": V.MAX_RSS_MB}},
    }
    if bad:
        r["bit_errors"] = bits // 3
        r["precheck"] = {"kind": "known-bad", "expected": "fail", "satisfied": True, "snr_row_db": tsnr,
                         "snr_used_db": tsnr - 10, "offset_db": 10,
                         "steps": [{"offset_db": 10, "snr_db": tsnr - 10, "bit_errors": r["bit_errors"], "result": "fail"}]}
    elif zero:
        r["precheck"] = {"kind": "zero", "expected": "pass", "satisfied": True, "snr_row_db": 9, "snr_used_db": 9}
    return r


class Attempt:
    """One attempt directory: records/<name>, exit."""
    def __init__(self, tmp, group, rec, code=0, row=None, name=None, extra=(), write_exit=True, write_records=True):
        row = row or rec.get("row_id") or SMOKE
        self.dir = Path(tempfile.mkdtemp(dir=tmp))
        (self.dir / "records").mkdir()
        if write_exit:
            (self.dir / "exit").write_text(f"{code}\n")
        if write_records:
            nm = name or f"{row}__{V.RECORD_CLASS[group]}__d{D}c{C}.json"
            text = rec if isinstance(rec, str) else json.dumps(rec)
            (self.dir / "records" / nm).write_text(text)
        for e in extra:
            (self.dir / "records" / e).write_text("{}")
        self.row, self.group = row, group


class Cases(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._td = tempfile.TemporaryDirectory()
        cls.tmp = cls._td.name

    @classmethod
    def tearDownClass(cls):
        cls._td.cleanup()

    def run_v(self, a, **kw):
        return V.verify(a.group, kw.pop("row", a.row), D, C, a.dir, **kw)

    def reject(self, a, frag=None, **kw):
        with self.assertRaises(V.Reject) as cm:
            self.run_v(a, **kw)
        if frag:
            self.assertIn(frag, str(cm.exception))
        print(f"  rejected: {self._testMethodName}: {cm.exception}")

    # ---- positive
    def test_good_all_groups(self):
        for g, code in (("smoke", 0), ("zero", 0), ("knownbad", 0), ("short", 0)):
            self.assertTrue(self.run_v(Attempt(self.tmp, g, good(g), code)).startswith("accept"))
        f = good("short"); f["result"] = "fail"; f["bit_errors"] = 500
        self.assertTrue(self.run_v(Attempt(self.tmp, "short", f, 1)).startswith("accept"))

    # ---- the five fixtures of the intake review
    def test_review_smoke_without_identity(self):
        r = {"bits_sent": 96000, "bit_errors": 0, "result": "pass"}
        self.reject(Attempt(self.tmp, "smoke", r), "schema")

    def test_review_zero_zero_bits_failed_verdict_exit0(self):
        r = good("zero"); r["bits_sent"] = 0; r["result"] = "fail"
        self.reject(Attempt(self.tmp, "zero", r, 0), "bits_sent")

    def test_review_knownbad_unrelated_short_run_failed(self):
        r = good("short"); r["result"] = "fail"; r["bit_errors"] = 500
        a = Attempt(self.tmp, "knownbad", r, 0, name=f"110B-C-3200VL-awgn__precheck-known-bad__d{D}c{C}.json")
        self.reject(a, "record_class")

    def test_review_short_negative_errors_failed_exit0(self):
        r = good("short"); r["result"] = "fail"; r["bit_errors"] = -1
        self.reject(Attempt(self.tmp, "short", r, 0), "bit_errors")

    def test_review_short_missing_receive_digest(self):
        r = good("short"); del r["received_sha256"]
        self.reject(Attempt(self.tmp, "short", r, 0), "received_sha256")

    # ---- second review: the five mutations (rate, kind and limit come from row_table.tsv, never the record)
    def test_second_review_short_not_acquired_but_pass(self):
        r = good("short"); r["receiver"]["acquired"] = False
        self.reject(Attempt(self.tmp, "short", r, 0), "disagrees")

    def test_second_review_knownbad_zero_errors_failed_verdict(self):
        r = good("knownbad"); r["bit_errors"] = 0; r["precheck"]["steps"][0]["bit_errors"] = 0
        self.assertEqual(r["result"], "fail")
        self.reject(Attempt(self.tmp, "knownbad", r, 0), "disagrees")

    def test_second_review_zero_2400_row_with_1200_rate_and_36000_bits(self):
        r = good("zero"); self.assertEqual(r["row_id"], "110A-2400L-1fixed")
        r["rate_bps"] = 1200
        r["bits_sent"] = r["data"]["bits"] = r["alignment"]["delivered_bits"] = 36000
        self.reject(Attempt(self.tmp, "zero", r, 0), "table's 2400")

    def test_second_review_zero_delivered_0_of_72000_sent_0_missing(self):
        r = good("zero"); self.assertEqual(r["bits_sent"], 72000)
        r["alignment"]["delivered_bits"] = 0
        self.reject(Attempt(self.tmp, "zero", r, 0), "alignment disagrees")

    def test_second_review_zero_channel_seed_member_omitted(self):
        r = good("zero"); del r["seeds"]["channel"]
        self.reject(Attempt(self.tmp, "zero", r, 0), "seeds.channel is absent")

    # ---- table binding and derived verdict, both directions
    def test_kind_not_the_tables(self):
        r = good("zero"); r["kind"] = "sync"
        self.reject(Attempt(self.tmp, "zero", r), "kind")

    def test_pass_line_not_the_tables(self):
        r = good("short"); r["pass_line"]["max_ber"] = 0.5
        self.reject(Attempt(self.tmp, "short", r), "pass_line")

    def test_ber_fail_recorded_but_within_limit(self):
        r = good("short"); r["result"] = "fail"
        self.reject(Attempt(self.tmp, "short", r, 1), "disagrees")

    def test_ber_pass_recorded_but_over_limit(self):
        r = good("short"); r["bit_errors"] = r["pass_line"]["max_errors"] + 1
        self.reject(Attempt(self.tmp, "short", r, 0), "max_errors")

    def test_sync_row_accepted_and_both_verdict_mismatches_rejected(self):
        row = "110B-C-9600VL-doppler-shift-p75"
        r = good("short", row); self.assertEqual(r["kind"], "sync")
        self.assertTrue(self.run_v(Attempt(self.tmp, "short", r, 0)).startswith("accept"))
        r = good("short", row); r["receiver"]["eom"] = False       # pass recorded without EOM
        self.reject(Attempt(self.tmp, "short", r, 0), "disagrees")
        r = good("short", row); r["result"] = "fail"               # fail recorded though acquired, EOM, nothing missing
        self.reject(Attempt(self.tmp, "short", r, 1), "disagrees")

    def test_alignment_extra_bits_must_match(self):
        r = good("short"); r["alignment"]["delivered_bits"] += 16
        self.reject(Attempt(self.tmp, "short", r, 0), "alignment disagrees")

    def test_bit_errors_below_missing_plus_extra(self):
        r = good("short"); r["alignment"]["delivered_bits"] -= 8; r["alignment"]["missing_bits"] = 8
        self.reject(Attempt(self.tmp, "short", r, 0), "below missing")

    def test_retry_bit_errors_must_match(self):
        a = Attempt(self.tmp, "short", good("short"))
        self.assertTrue(self.run_v(a, expect_bit_errors=0).startswith("accept"))
        self.reject(a, "earlier attempt", expect_bit_errors=3)

    # ---- identity
    def test_bundle_run_needs_exactly_the_pinned_commit(self):
        # a bundle run names the pin with --modem-commit and skips git: the record carries exactly that commit
        r = good("short")
        self.assertTrue(self.run_v(Attempt(self.tmp, "short", r)).startswith("accept"))
        for bad in ("", "0" * 40, V.PINNED_COMMIT.upper(), V.PINNED_COMMIT[:12]):
            r["modem"]["commit"] = bad
            self.reject(Attempt(self.tmp, "short", r), "modem.commit")       # empty and another commit are rejected

    def test_no_git_metadata_flag_is_gone(self):
        with self.assertRaises(SystemExit):
            V.main(["--group", "short", "--row", "110A-2400L-1fixed", "--data-seed", "1", "--chan-seed", "1",
                    "--attempt-dir", str(self.tmp), "--no-git-metadata"])

    def test_wrong_commit(self):
        r = good("zero"); r["modem"]["commit"] = "0" * 40
        self.reject(Attempt(self.tmp, "zero", r), "pinned")

    def test_dirty_tree(self):
        r = good("zero"); r["modem"]["tree_dirty"] = True
        self.reject(Attempt(self.tmp, "zero", r), "tree_dirty")

    def test_wrong_row_inside_record(self):
        r = good("zero"); r["row_id"] = "110A-4800Z-1fixed"
        self.reject(Attempt(self.tmp, "zero", r, row="110A-2400L-1fixed"), "row_id")

    def test_row_not_in_rows_txt(self):
        r = good("zero"); r["row_id"] = "110A-9999X-bogus"
        self.reject(Attempt(self.tmp, "zero", r, row="110A-9999X-bogus"), "rows.txt")

    def test_smoke_wrong_row(self):
        r = good("zero")
        self.reject(Attempt(self.tmp, "smoke", r, row="110A-2400L-1fixed"), "smoke runs")

    def test_wrong_record_class(self):
        r = good("zero"); r["record_class"] = "short-run"
        self.reject(Attempt(self.tmp, "zero", r), "record_class")

    def test_conformance_true(self):
        r = good("short"); r["conformance"] = True
        self.reject(Attempt(self.tmp, "short", r), "conformance")

    def test_wrong_data_seed(self):
        r = good("short"); r["seeds"]["data"] = 2
        self.reject(Attempt(self.tmp, "short", r), "seeds.data")

    def test_wrong_channel_seed(self):
        r = good("short"); r["seeds"]["channel"] = 2
        self.reject(Attempt(self.tmp, "short", r), "seeds.channel")

    def test_zero_with_channel_seed_not_null(self):
        r = good("zero"); r["seeds"]["channel"] = 1
        self.reject(Attempt(self.tmp, "zero", r), "seeds.channel")

    def test_known_bad_with_null_channel_seed(self):
        r = good("knownbad"); r["seeds"]["channel"] = None
        self.reject(Attempt(self.tmp, "knownbad", r), "seeds.channel")

    def test_run_status_incomplete(self):
        r = good("short"); r["run_status"] = "partial"
        self.reject(Attempt(self.tmp, "short", r), "run_status")

    # ---- duration, counts, finite
    def test_wrong_duration_short_for_long_row(self):
        r = good("short"); r["bits_sent"] = r["data"]["bits"] = (3200 * 60 // 8) * 8
        self.reject(Attempt(self.tmp, "short", r), "bits_sent")

    def test_wrong_override(self):
        r = good("zero"); r["duration"]["override"] = "--seconds 60.0"
        self.reject(Attempt(self.tmp, "zero", r), "duration.override")

    def test_full_length(self):
        r = good("short"); r["duration"]["full_length"] = True
        self.reject(Attempt(self.tmp, "short", r), "full_length")

    def test_zero_bits(self):
        r = good("short"); r["bits_sent"] = r["data"]["bits"] = 0
        self.reject(Attempt(self.tmp, "short", r), "bits_sent")

    def test_error_count_above_bits(self):
        r = good("short"); r["bit_errors"] = r["bits_sent"] + 8
        self.reject(Attempt(self.tmp, "short", r), "bit_errors")

    def test_failing_short_row_with_inserted_bits_is_accepted(self):
        # runner_lib.py counts wrong + missing + extra bits, so a failed row can have more errors than bits_sent
        r = good("short"); b = r["bits_sent"]
        r["result"] = "fail"; r["bit_errors"] = b + 500
        r["alignment"].update(delivered_bits=b + 900, missing_bits=0, extra_bits=900)
        self.assertTrue(self.run_v(Attempt(self.tmp, "short", r, 1)).startswith("accept"))
        r["bit_errors"] = b + 901                      # above bits_sent plus the extra bits
        self.reject(Attempt(self.tmp, "short", r, 1), "above bits_sent")

    def test_selfcheck_group(self):
        d = Path(self.tmp) / "selfcheck-ok"; d.mkdir(exist_ok=True)
        (d / "exit").write_text("0\n"); (d / "runner.log").write_text("PASS pcg64\nselfcheck OK numpy 2.1.3 aarch64\n")
        self.assertTrue(V.verify("selfcheck", "selfcheck", 1, 1, d).startswith("accept"))
        for exit_, log, frag in (("1\n", "FAIL pcg64\nselfcheck FAILED x\n", "exit status 1"),
                                 ("0\n", "PASS a\nFAIL b\nselfcheck OK x\n", "FAIL line"),
                                 ("0\n", "PASS a\n", "selfcheck OK"),
                                 ("x\n", "selfcheck OK x\n", "not an exit status")):
            (d / "exit").write_text(exit_); (d / "runner.log").write_text(log)
            with self.assertRaises(V.Reject) as cm:
                V.verify("selfcheck", "selfcheck", 1, 1, d)
            self.assertIn(frag, str(cm.exception))
        (d / "exit").write_text("0\n"); (d / "runner.log").write_text("selfcheck OK x\n")
        with self.assertRaises(V.Reject):
            V.verify("selfcheck", "110A-2400L-1fixed", 1, 1, d)
        (d / "records").mkdir(); (d / "records" / "x.json").write_text("{}")
        with self.assertRaises(V.Reject):
            V.verify("selfcheck", "selfcheck", 1, 1, d)

    def test_error_count_float_or_bool(self):
        for v in (1.5, True, "0"):
            r = good("short"); r["bit_errors"] = v
            self.reject(Attempt(self.tmp, "short", r), "bit_errors")

    def test_nan_literal(self):
        r = json.dumps(good("short")).replace('"signal_s": 305.0', '"signal_s": NaN')
        self.reject(Attempt(self.tmp, "short", r, row=SMOKE), "NaN")

    def test_infinite_number(self):
        r = json.dumps(good("short")).replace('"peak_mb": 101.5', '"peak_mb": 1e999')
        self.reject(Attempt(self.tmp, "short", r, row=SMOKE), "finite")

    def test_negative_alignment(self):
        r = good("short"); r["alignment"]["missing_bits"] = -4
        self.reject(Attempt(self.tmp, "short", r), "alignment")

    def test_bad_digest_format(self):
        r = good("short"); r["received_sha256"] = "xyz"
        self.reject(Attempt(self.tmp, "short", r), "received_sha256")

    def test_digest_differs_from_earlier_attempt(self):
        a = Attempt(self.tmp, "short", good("short"))
        self.reject(a, "earlier attempt", expect_received_sha256=SHA_A)
        self.assertTrue(self.run_v(a, expect_received_sha256=SHA_B).startswith("accept"))

    # ---- exit-to-verdict
    def test_exit_2_and_3(self):
        for code in (2, 3):
            self.reject(Attempt(self.tmp, "short", good("short"), code), "no valid result")

    def test_short_pass_with_exit_1(self):
        self.reject(Attempt(self.tmp, "short", good("short"), 1), "does not match result")

    def test_short_fail_with_exit_0(self):
        r = good("short"); r["result"] = "fail"; r["bit_errors"] = 500
        self.reject(Attempt(self.tmp, "short", r, 0), "does not match result")

    def test_short_pass_above_max_errors(self):
        r = good("short"); r["bit_errors"] = 11
        self.reject(Attempt(self.tmp, "short", r, 0), "max_errors")

    def test_zero_failed_exit_1(self):
        r = good("zero"); r["result"] = "fail"; r["precheck"]["satisfied"] = False; r["bit_errors"] = 4
        self.reject(Attempt(self.tmp, "zero", r, 1), "not satisfied")

    def test_zero_pass_with_exit_1(self):
        self.reject(Attempt(self.tmp, "zero", good("zero"), 1), "exit 0 required")

    def test_zero_with_errors(self):
        r = good("zero"); r["bit_errors"] = 1
        self.reject(Attempt(self.tmp, "zero", r), "bit errors")

    def test_zero_not_acquired(self):
        r = good("zero"); r["receiver"]["acquired"] = False
        self.reject(Attempt(self.tmp, "zero", r), "acquire")

    def test_knownbad_pass_means_modem_did_not_fail(self):
        r = self.kb("110A-2400L-1fixed", [10, 20, 30], [0, 0, 0])
        self.assertEqual((r["result"], r["precheck"]["satisfied"]), ("pass", False))
        self.reject(Attempt(self.tmp, "knownbad", r, 1), "not satisfied")

    def test_knownbad_result_pass_claims_satisfied(self):
        r = good("knownbad"); r["result"] = "pass"; r["bit_errors"] = 0
        self.reject(Attempt(self.tmp, "knownbad", r, 0), "disagrees")

    def test_knownbad_fail_with_exit_1(self):
        self.reject(Attempt(self.tmp, "knownbad", good("knownbad"), 1), "exit 0 required")

    def test_knownbad_wrong_snr(self):
        r = good("knownbad"); r["precheck"]["snr_used_db"] = 17
        self.reject(Attempt(self.tmp, "knownbad", r), "snr_used_db")

    # ---- stepped known-bad pre-check (mARScom-modem PR #27: 10, 20, 30 dB under the row, first failing step)
    def kb(self, row, offsets, errs_per_step, **kw):
        """A known-bad record stepping through offsets; the last step's errors are the record's."""
        r = good("knownbad", row)
        rate, tkind, tmax, tsnr = V.load_table()[row]
        bits = r["bits_sent"]
        maxe = V.pass_line_errors(tmax, bits) if tmax is not None else None
        steps = []
        for o, e in zip(offsets, errs_per_step):
            sync = e in ("P", "F")           # a sync verdict is not a function of the bit errors
            res = ("fail" if e == "F" else "pass") if sync else ("fail" if e > maxe else "pass")
            steps.append({"offset_db": o, "snr_db": tsnr - o, "bit_errors": 0 if sync else e, "result": res})
        last = steps[-1]
        r["bit_errors"] = last["bit_errors"]
        r["result"] = last["result"]
        r["precheck"].update(snr_used_db=last["snr_db"], offset_db=last["offset_db"], steps=steps,
                             satisfied=last["result"] == "fail")
        return r

    def test_stepped_first_failure_at_each_offset(self):
        row = "110A-2400L-2f-2ms-5hz"           # table SNR 30
        bits = good("knownbad", row)["bits_sent"]
        bad = bits // 3
        for offs, errs in (([10], [bad]), ([10, 20], [0, bad]), ([10, 20, 30], [0, 0, bad])):
            r = self.kb(row, offs, errs)
            self.assertTrue(self.run_v(Attempt(self.tmp, "knownbad", r, 0)).startswith("accept"))

    def test_stepped_floor_row_and_sync_row(self):
        row = "110D-D-static-3k-wid2L"          # 50 dB: steps from the -10 dB floor, offsets 60, 70, 80
        bad = good("knownbad", row)["bits_sent"] // 3
        r = self.kb(row, [60, 70], [0, bad])
        self.assertEqual([s["snr_db"] for s in r["precheck"]["steps"]], [-10, -20])
        self.assertTrue(self.run_v(Attempt(self.tmp, "knownbad", r, 0)).startswith("accept"))
        row = "110B-C-9600VL-doppler-shift-p75"   # sync, 30 dB: floor ladder, offsets 40, 50, 60
        r = self.kb(row, [40, 50], ["P", "F"])
        r["receiver"]["eom"] = False; r["precheck"]["steps"][1]["bit_errors"] = r["bit_errors"] = 123
        self.assertTrue(self.run_v(Attempt(self.tmp, "knownbad", r, 0)).startswith("accept"))
        r["precheck"]["steps"][1]["snr_db"] = -10   # a sync row's second step is -20 dB
        self.reject(Attempt(self.tmp, "knownbad", r, 0), "ladder")

    def test_stepped_wrong_snr_in_a_step(self):
        row = "110A-2400L-2f-2ms-5hz"
        r = self.kb(row, [10, 20], [0, good("knownbad", row)["bits_sent"] // 3])
        r["precheck"]["steps"][0]["snr_db"] += 1
        self.reject(Attempt(self.tmp, "knownbad", r), "SNR")

    def test_stepped_wrong_offset_order(self):
        row = "110A-2400L-2f-2ms-5hz"
        bad = good("knownbad", row)["bits_sent"] // 3
        r = self.kb(row, [20, 10], [0, bad])
        self.reject(Attempt(self.tmp, "knownbad", r), "ladder")

    def test_stepped_step_after_first_failure(self):
        row = "110A-2400L-2f-2ms-5hz"
        bad = good("knownbad", row)["bits_sent"] // 3
        r = self.kb(row, [10, 20], [bad, bad])
        self.reject(Attempt(self.tmp, "knownbad", r), "first failing step")

    def test_stepped_stopped_before_failing(self):
        row = "110A-2400L-2f-2ms-5hz"
        r = self.kb(row, [10, 20], [0, 0])      # ladder has a third step the record never ran
        r["precheck"]["satisfied"] = False; r["result"] = "pass"
        self.reject(Attempt(self.tmp, "knownbad", r, 1), "passed, with steps left")

    def test_stepped_offset_db_mismatch(self):
        row = "110A-2400L-2f-2ms-5hz"
        r = self.kb(row, [10, 20], [0, good("knownbad", row)["bits_sent"] // 3])
        r["precheck"]["offset_db"] = 10
        self.reject(Attempt(self.tmp, "knownbad", r), "offset_db")

    def test_stepped_snr_used_mismatch(self):
        row = "110A-2400L-2f-2ms-5hz"
        r = self.kb(row, [10, 20], [0, good("knownbad", row)["bits_sent"] // 3])
        r["precheck"]["snr_used_db"] = 20
        self.reject(Attempt(self.tmp, "knownbad", r), "snr_used_db")

    def test_stepped_satisfied_mismatch(self):
        r = self.kb("110A-2400L-1fixed", [10], [good("knownbad")["bits_sent"] // 3])
        r["precheck"]["satisfied"] = False
        self.reject(Attempt(self.tmp, "knownbad", r), "satisfied")
        row = "110A-2400L-2f-2ms-5hz"           # three passing steps recorded as satisfied
        r = self.kb(row, [10, 20, 30], [0, 0, 0]); r["precheck"]["satisfied"] = True
        self.reject(Attempt(self.tmp, "knownbad", r), "satisfied")

    def test_stepped_verdict_contradicts_errors(self):
        row = "110A-2400L-2f-2ms-5hz"
        bad = good("knownbad", row)["bits_sent"] // 3
        r = self.kb(row, [10, 20], [0, bad]); r["precheck"]["steps"][0]["result"] = "fail"
        self.reject(Attempt(self.tmp, "knownbad", r), "disagrees with its")
        r = self.kb(row, [10, 20], [0, bad]); r["precheck"]["steps"][0]["bit_errors"] = bad
        self.reject(Attempt(self.tmp, "knownbad", r), "disagrees with its")

    def test_stepped_last_step_differs_from_record(self):
        row = "110A-2400L-2f-2ms-5hz"
        bad = good("knownbad", row)["bits_sent"] // 3
        r = self.kb(row, [10, 20], [0, bad]); r["bit_errors"] = bad + 8
        self.reject(Attempt(self.tmp, "knownbad", r), "last step bit_errors")

    def test_stepped_steps_missing(self):
        r = good("knownbad"); del r["precheck"]["steps"]
        self.reject(Attempt(self.tmp, "knownbad", r), "steps")
        r = good("knownbad"); r["precheck"]["steps"] = []
        self.reject(Attempt(self.tmp, "knownbad", r), "steps")

    def test_stepped_row_snr_not_the_tables(self):
        r = good("knownbad"); r["precheck"]["snr_row_db"] += 5
        self.reject(Attempt(self.tmp, "knownbad", r), "snr_row_db")

    def test_stepped_unsatisfied_record_is_rejected(self):
        row = "110A-2400L-2f-2ms-5hz"
        r = self.kb(row, [10, 20, 30], [0, 0, 0])
        r["precheck"]["note"] = "no step failed the row: the control is unsatisfied"
        self.assertFalse(r["precheck"]["satisfied"])
        self.reject(Attempt(self.tmp, "knownbad", r, 1), "not satisfied")

    def test_precheck_kind_swapped(self):
        r = good("knownbad"); r["precheck"]["kind"] = "zero"
        self.reject(Attempt(self.tmp, "knownbad", r), "precheck.kind")

    def test_precheck_block_missing(self):
        r = good("zero"); del r["precheck"]
        self.reject(Attempt(self.tmp, "zero", r), "precheck")

    def test_precheck_satisfied_missing(self):
        r = good("zero"); del r["precheck"]["satisfied"]
        self.reject(Attempt(self.tmp, "zero", r), "satisfied")

    def test_short_with_precheck_block(self):
        r = good("short"); r["precheck"] = {"kind": "zero"}
        self.reject(Attempt(self.tmp, "short", r), "precheck block")

    def test_smoke_wrong_answer(self):
        r = good("smoke"); r["bit_errors"] = 8
        self.reject(Attempt(self.tmp, "smoke", r), "bit errors")

    # ---- memory
    def test_memory_over_limit(self):
        r = good("short"); r["run_time"]["memory"]["peak_mb"] = 600.0
        self.reject(Attempt(self.tmp, "short", r), "peak memory")

    def test_memory_missing(self):
        r = good("short"); del r["run_time"]["memory"]
        self.reject(Attempt(self.tmp, "short", r), "memory")

    def test_memory_guard_not_set_to_the_figure(self):
        r = good("short"); r["run_time"]["memory"]["limit_mb"] = 600
        self.reject(Attempt(self.tmp, "short", r), "limit_mb")

    # ---- attempt directory
    def test_missing_record(self):
        self.reject(Attempt(self.tmp, "short", good("short"), write_records=False), "absent")

    def test_extra_record(self):
        a = Attempt(self.tmp, "short", good("short"), extra=("stray.json",))
        self.reject(a, "extra files")

    def test_extra_record_of_other_seed(self):
        a = Attempt(self.tmp, "short", good("short"), extra=("110B-C-3200VL-awgn__short-run__d2c1.json",))
        self.reject(a, "extra files")

    def test_wrong_filename_only(self):
        a = Attempt(self.tmp, "short", good("short"), name="other.json")
        self.reject(a, "absent")

    def test_missing_exit_file(self):
        self.reject(Attempt(self.tmp, "short", good("short"), write_exit=False), "no exit file")

    def test_garbage_exit_file(self):
        a = Attempt(self.tmp, "short", good("short"))
        (a.dir / "exit").write_text("ok\n")
        self.reject(a, "not an exit status")

    def test_smoke_and_zero_attempts_do_not_collide(self):
        s = Attempt(self.tmp, "smoke", good("smoke"), 0)
        z = Attempt(self.tmp, "zero", good("zero", SMOKE), 0)
        self.assertNotEqual(s.dir, z.dir)
        self.assertTrue(self.run_v(s).startswith("accept"))
        self.assertTrue(self.run_v(z).startswith("accept"))

    def test_cli_exit_codes(self):
        ok = Attempt(self.tmp, "short", good("short"), 0)
        bad = Attempt(self.tmp, "short", good("short"), 2)
        base = [sys.executable, "-I", str(HERE / "verify_task.py"), "--group", "short", "--row", ok.row,
                "--data-seed", "1", "--chan-seed", "1", "--attempt-dir"]
        self.assertEqual(subprocess.run(base + [str(ok.dir)], capture_output=True).returncode, 0)
        p = subprocess.run(base + [str(bad.dir)], capture_output=True, text=True)
        self.assertEqual(p.returncode, 1)
        self.assertIn("reject", p.stderr)


@unittest.skipUnless(SRC, "set MODEM_SRC to check the real pinned reference records")
class Reference(unittest.TestCase):
    """The 91 + 91 real records committed at the pin, run through the same attempt-directory path."""
    LEGACY_COMMIT = None

    def test_real_records_accepted(self):
        rows = (HERE / "rows.txt").read_text().split()
        base = Path(SRC) / "conformance" / "records"
        n = 0
        with tempfile.TemporaryDirectory() as tmp:
            for group, sub, cls in (("zero", "precheck-zero", "precheck-zero"),
                                    ("knownbad", "precheck-known-bad", "precheck-known-bad")):
                for row in rows:
                    f = base / sub / f"{row}__{cls}__d1c1.json"
                    rec = json.loads(f.read_text())
                    a = Attempt(tmp, group, f.read_text(), 0, row=row)
                    msg = V.verify(group, row, 1, 1, a.dir, commit=rec["modem"]["commit"], legacy_reference=True)
                    self.assertTrue(msg.startswith("accept"))
                    n += 1
            f = base / "precheck-zero" / f"{SMOKE}__precheck-zero__d1c1.json"
            a = Attempt(tmp, "smoke", f.read_text(), 0, row=SMOKE)
            V.verify("smoke", SMOKE, 1, 1, a.dir, commit=json.loads(f.read_text())["modem"]["commit"], legacy_reference=True)
            n += 1
            # the strict path (pinned commit, memory required) must refuse the older reference records
            with self.assertRaises(V.Reject):
                V.verify("smoke", SMOKE, 1, 1, a.dir)
        print(f"  accepted {n} real reference records")
        self.assertEqual(n, 183)


if __name__ == "__main__":
    unittest.main(verbosity=2)

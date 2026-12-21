#!/usr/bin/env python3
"""verify_full.py against synthetic records: one accepted record per row kind, then one mutation per rule.
Usage: python3 -I test_verify_full.py   (standard library only; writes under a fresh temporary directory)"""
import copy, json, os, sys, tempfile, unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import verify_full as V

BER_ROW = "110A-2400L-1fixed"
SYNC_ROW = "110D-D-wid10L-doppler-shift-p75"


def record(row, seed=1, errors=None, result=None, stream=False):
    t, lim = V.load_table()[row], V.load_limits()[row + ("__stream" if stream else "")]
    tool, flag = V.RX_TOOL[(t["family"], "stream" if stream else "file")], V.STREAM_FLAG[t["family"]]
    bits = (t["rate"] * t["duration"]) // 8 * 8
    maxe = V.pass_line_errors(t["max_ber"], bits)
    errs = (0 if errors is None else errors)
    ok = errs <= maxe if maxe is not None else True
    rec = {"schema": V.SCHEMA, "record_class": "conformance", "conformance": True, "row_id": row, "kind": t["kind"],
            "rate_bps": t["rate"], "modem": {"repository": V.REPO, "commit": (HERE / "modem_commit.txt").read_text().strip(),
                                            "tree_dirty": False,
                                            "rx_command": ["<repo>/build/bM/bin/" + tool] + ([flag] if stream else [])},
            "mode_run": {"family": t["family"], "rx_tool": tool},
            "seeds": {"data": seed, "channel": seed}, "bits_sent": bits, "bit_errors": errs,
            "duration": {"signal_s": t["duration"] + 10.6, "full_bits": t["rate"] * t["duration"], "override": None,
                         "full_length": True},
            "data": {"bits": bits, "sha256": "a" * 64}, "received_sha256": "b" * 64,
            "alignment": {"delivered_bits": bits, "missing_bits": 0, "extra_bits": 0},
            "receiver": {"acquired": True, "eom": True},
            "pass_line": {"max_ber": t["max_ber"], "max_errors": maxe},
            "result": result or ("pass" if ok else "fail"), "run_status": "complete",
            "run_time": {"host_type": {"machine": "x86_64"}, "memory": {"peak_mb": 100.0, "limit_mb": float(lim["peak_ram_mib"])}},
            "simulator": {"name": "m110d_chan"}, "channel": {"model": "watterson"}, "precheck": None}
    if stream:
        rec["rx_path"] = "stream"
        rec["rx_stream"] = {"input": "s16le mono 48 kHz, 10 ms pieces", "pace": "unpaced", "tail_s": 2.0}
    return rec


class Verify(unittest.TestCase):
    def attempt(self, rec, row, code=None, seed=1, extra=None, exit_text=None, stream=False):
        d = Path(tempfile.mkdtemp(dir=os.environ.get("TMPDIR")))
        (d / "records").mkdir()
        (d / "records" / f"{row}__conformance__d{seed}c{seed}{'__stream' if stream else ''}.json").write_text(json.dumps(rec))
        code = (0 if rec["result"] == "pass" else 1) if code is None else code
        if exit_text is not False:
            (d / "exit").write_text(f"{code if exit_text is None else exit_text}\n")
        for name in extra or ():
            (d / "records" / name).write_text("{}")
        return d, code

    def check(self, row, rec, **kw):
        seed = kw.get("seed", 1)
        d, code = self.attempt(rec, row, **kw)
        stream = kw.get("stream", False)
        return V.verify(f"conformance/{row}{'__stream' if stream else ''}/d{seed}c{seed}", seed, d, code)

    def reject(self, row, rec, text, **kw):
        with self.assertRaisesRegex(V.Reject, text):
            self.check(row, rec, **kw)

    def test_accepts_a_ber_pass_a_ber_fail_and_a_sync_pass(self):
        self.assertIn("result=pass", self.check(BER_ROW, record(BER_ROW)))
        self.assertIn("result=pass", self.check(BER_ROW, record(BER_ROW, errors=86)))
        self.assertIn("result=fail", self.check(BER_ROW, record(BER_ROW, errors=87)))
        smoke = record(SYNC_ROW, errors=20)
        smoke["received_sha256"] = V.SMOKE_ANSWER["received_sha256"]
        self.assertIn("result=pass", self.check(SYNC_ROW, smoke))

    def test_rejects_each_broken_rule(self):
        cases = {
            "commit": (lambda r: r["modem"].update(commit="0" * 40), "modem.commit"),
            "dirty": (lambda r: r["modem"].update(tree_dirty=True), "tree_dirty"),
            "not conformance": (lambda r: r.update(conformance=False), "not a conformance record"),
            "class": (lambda r: r.update(record_class="short-run"), "not a conformance record"),
            "override": (lambda r: r["duration"].update(override="--seconds 60", full_length=False), "full length"),
            "bits": (lambda r: r.update(bits_sent=r["bits_sent"] - 8), "bits_sent"),
            "wrong verdict": (lambda r: r.update(bit_errors=500, result="pass"), "disagrees|exit 0 does not match|derived"),
            "memory over": (lambda r: r["run_time"]["memory"].update(peak_mb=99999.0), "peak memory"),
            "limit differs": (lambda r: r["run_time"]["memory"].update(limit_mb=448.0), "limit_mb"),
            "seed": (lambda r: r["seeds"].update(channel=2), "seeds"),
            "row": (lambda r: r.update(row_id="110A-75L-2f-5ms-5hz"), "row_id"),
            "rate": (lambda r: r.update(rate_bps=4800), "rate_bps"),
            "no sha": (lambda r: r.update(received_sha256="xyz"), "received_sha256"),
            "precheck": (lambda r: r.update(precheck={"kind": "zero"}), "precheck"),
            "no simulator": (lambda r: r.update(simulator=None), "simulator"),
            "pass line": (lambda r: r["pass_line"].update(max_errors=10 ** 6), "pass_line"),
            "alignment": (lambda r: r["alignment"].update(missing_bits=8), "alignment"),
            "aarch64": (lambda r: r["run_time"]["host_type"].update(machine="aarch64"), "x86_64"),
            "no host": (lambda r: r["run_time"].pop("host_type"), "x86_64"),
            "nan": (lambda r: r["duration"].update(signal_s=float("nan")), "not finite|non-JSON"),
        }
        for name, (mutate, why) in cases.items():
            r = copy.deepcopy(record(BER_ROW))
            mutate(r)
            with self.subTest(name):
                with self.assertRaisesRegex(V.Reject, why):
                    self.check(BER_ROW, r)

    def test_attempt_layout(self):
        r = record(BER_ROW)
        self.reject(BER_ROW, r, "no exit file", exit_text=False)
        self.reject(BER_ROW, r, "not an exit status", exit_text="x")
        self.reject(BER_ROW, r, "run error or gap", code=2)
        self.reject(BER_ROW, r, "run error or gap", code=3)
        self.reject(BER_ROW, r, "does not match result", code=1)
        self.reject(BER_ROW, r, "expected exactly the record", extra=["stray.json"])
        d, _ = self.attempt(r, BER_ROW)
        with self.assertRaisesRegex(V.Reject, "differs from the worker's exit"):
            V.verify(f"conformance/{BER_ROW}/d1c1", 1, d, 1)
        with self.assertRaisesRegex(V.Reject, "does not carry seed"):
            V.verify(f"conformance/{BER_ROW}/d1c1", 2, d, 0)
        with self.assertRaisesRegex(V.Reject, "not conformance/ROW"):
            V.verify(f"short/{BER_ROW}/d1c1", 1, d, 0)
        with self.assertRaisesRegex(V.Reject, "not in rows.txt"):
            V.verify("conformance/110B-C-12800VL-awgn/d1c1", 1, d, 0)

    def test_smoke_answer(self):
        self.assertEqual(V.SMOKE_ANSWER, {"bit_errors": 20, "received_sha256":
                         "e6d7476d62e35fd64e14e7babf139c5c1a56a6459d4339908cc32d9cc3bc5e04"})
        row = SYNC_ROW
        r = record(row, errors=20)
        self.reject(row, r, "smoke received_sha256")                 # the record helper's hash is not the answer
        r["received_sha256"] = V.SMOKE_ANSWER["received_sha256"]
        self.check(row, r)
        r["bit_errors"] = 21
        self.reject(row, r, "smoke bit_errors")
        r2 = record(row, errors=20, stream=False)
        r2["received_sha256"] = V.SMOKE_ANSWER["received_sha256"]
        r2["result"], r2["receiver"]["eom"] = "fail", False
        self.reject(row, r2, "disagrees|does not match|must pass")

    def test_sync_row_needs_eom_and_no_extra_bits(self):
        row = "110B-C-9600VL-doppler-shift-p75"
        r = record(row, errors=20)
        r["receiver"]["eom"] = False
        r["result"] = "fail"
        self.assertIn("result=fail", self.check(row, r))
        r["result"] = "pass"
        self.reject(row, r, "disagrees|does not match")

    def test_stream_task_accepts_the_stream_record_for_each_family(self):
        for row in (BER_ROW, "110B-C-9600VL-awgn", "110D-D-wid10L-awgn", SYNC_ROW, "110B-C-9600VL-doppler-shift-p75"):
            for stream in (False, True):
                rec = record(row, stream=stream, errors=20 if row == SYNC_ROW else None)
                if row == SYNC_ROW and not stream:                      # the smoke task carries its known answer
                    rec["received_sha256"] = V.SMOKE_ANSWER["received_sha256"]
                out = self.check(row, rec, stream=stream)
                self.assertIn("path=stream" if stream else "path=file", out)
                self.assertIn(f"conformance/{row}{'__stream' if stream else ''}/d1c1", out)

    def test_each_path_rejects_the_other_paths_record(self):
        for row in (BER_ROW, "110B-C-9600VL-awgn", "110D-D-wid10L-awgn"):
            self.reject(row, record(row, stream=True), "rx_path|rx_stream", stream=False)
            self.reject(row, record(row), "rx_path", stream=True)
            # a stream record saved under the file record's name, and the reverse, is not the record the task expects
            d, code = self.attempt(record(row, stream=True), row, stream=True)
            (d / "records" / f"{row}__conformance__d1c1__stream.json").rename(d / "records" / f"{row}__conformance__d1c1.json")
            with self.assertRaisesRegex(V.Reject, "expected exactly the record"):
                V.verify(f"conformance/{row}__stream/d1c1", 1, d, code)

    def test_rejects_each_broken_stream_rule(self):
        cases = {
            "rx_path file": (lambda r: r.update(rx_path="file"), "rx_path"),
            "no rx_path": (lambda r: r.pop("rx_path"), "rx_path"),
            "no rx_stream": (lambda r: r.pop("rx_stream"), "rx_stream"),
            "file decoder": (lambda r: r["mode_run"].update(rx_tool="m110a_rx"), "rx_tool"),
            "command not the live receiver": (lambda r: r["modem"].update(rx_command=["<repo>/build/bM/bin/m110_lan"]), "lacks"),
            "command names another tool": (lambda r: r["modem"].update(rx_command=["<repo>/build/bM/bin/m110a_rx", "--rx-fast"]), "does not run"),
            "commit": (lambda r: r["modem"].update(commit="0" * 40), "modem.commit"),
            "memory over": (lambda r: r["run_time"]["memory"].update(peak_mb=99999.0), "peak memory"),
            "limit is the file task's": (lambda r: r["run_time"]["memory"].update(limit_mb=8000.0), "limit_mb"),
        }
        for name, (mutate, why) in cases.items():
            r = record(BER_ROW, stream=True)
            mutate(r)
            with self.subTest(name):
                with self.assertRaisesRegex(V.Reject, why):
                    self.check(BER_ROW, r, stream=True)

    def test_stream_limit_is_the_stream_tasks_not_the_rows(self):
        lim = V.load_limits()
        self.assertNotEqual(lim[BER_ROW]["peak_ram_mib"], lim[BER_ROW + "__stream"]["peak_ram_mib"])
        r = record(BER_ROW, stream=True)
        self.assertEqual(r["run_time"]["memory"]["limit_mb"], float(lim[BER_ROW + "__stream"]["peak_ram_mib"]))
        self.check(BER_ROW, r, stream=True)

    def test_one_modem_commit_for_all_182_tasks(self):
        commit = (HERE / "modem_commit.txt").read_text().strip()
        tasks = [r for r in V.load_limits()]
        self.assertEqual(len(tasks), 182)
        for task in tasks:
            row, stream = (task[:-8], True) if task.endswith("__stream") else (task, False)
            self.assertEqual(record(row, stream=stream)["modem"]["commit"], commit)
        r = record(BER_ROW, stream=True)
        r["modem"]["commit"] = "a5ab69c09e0bbfb1970279f4b7ce5d6e198acbf3"           # the previous pin: a mixed set is refused
        self.reject(BER_ROW, r, "modem.commit", stream=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)

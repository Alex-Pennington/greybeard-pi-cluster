#!/usr/bin/env python3
"""verify_full.py against synthetic records: one accepted record per row kind, then one mutation per rule.
Usage: python3 -I test_verify_full.py   (standard library only; writes under a fresh temporary directory)"""
import copy, json, os, sys, tempfile, unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import verify_full as V

BER_ROW = "110A-2400L-1fixed"                       # 3600 s: segments of 400 s, seeds 101..109
SYNC_ROW = "110D-D-wid10L-doppler-shift-p75"        # 300 s: whole (the smoke task)
WHOLE_BER_ROW = "110D-D-static-3k-wid10L"           # 600 s: whole
UNBROKEN_ROW = "110D-D-wid0L-awgn"                  # 3600 s: three segments and one unbroken run


def lim_of(row, k=1, stream=False):
    seed = 100 + k if k else 1
    return V.load_limits()[f"{row}{'__stream' if stream else ''}/d{seed}c{seed}"]


def first(row):
    """The first segment's number, or 0 for a whole row."""
    return 1 if f"{row}/d101c101" in V.load_limits() else 0


def record(row, k=None, errors=None, result=None, stream=False):
    k = first(row) if k is None else k
    t, lim = V.load_table()[row], lim_of(row, k, stream)
    seed, seg = int(lim["seed"]), int(lim["segment"])
    seconds = int(lim["segment_s"])
    tool, flag = V.RX_TOOL[(t["family"], "stream" if stream else "file")], V.STREAM_FLAG[t["family"]]
    bits = (t["rate"] * seconds) // 8 * 8
    maxe = V.pass_line_errors(t["max_ber"], bits)
    errs = (0 if errors is None else errors)
    ok = errs <= maxe if maxe is not None else True
    rec = {"schema": V.SCHEMA, "record_class": "short-run" if seg else "conformance", "conformance": not seg,
            "row_id": row, "kind": t["kind"],
            "rate_bps": t["rate"], "modem": {"repository": V.REPO, "commit": (HERE / "modem_commit.txt").read_text().strip(),
                                            "tree_dirty": False,
                                            "rx_command": ["<repo>/build/bM/bin/" + tool] + ([flag] if stream else [])},
            "mode_run": {"family": t["family"], "rx_tool": tool},
            "seeds": {"data": seed, "channel": seed}, "bits_sent": bits, "bit_errors": errs,
            "duration": {"signal_s": seconds + 10.6, "full_bits": t["rate"] * t["duration"],
                         "override": f"--seconds {float(seconds)}" if seg else None, "full_length": not seg},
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


def task_id(row, k=None, stream=False):
    lim = lim_of(row, first(row) if k is None else k, stream)
    return "conformance/" + lim["task"], int(lim["seed"])


class Verify(unittest.TestCase):
    def attempt(self, rec, row, code=None, k=None, extra=None, exit_text=None, stream=False):
        d = Path(tempfile.mkdtemp(dir=os.environ.get("TMPDIR")))
        (d / "records").mkdir()
        k = first(row) if k is None else k
        seed = 100 + k if k else 1
        (d / "records" / V.record_name(row, "stream" if stream else "file", seed, k)).write_text(json.dumps(rec))
        code = (0 if rec["result"] == "pass" else 1) if code is None else code
        if exit_text is not False:
            (d / "exit").write_text(f"{code if exit_text is None else exit_text}\n")
        for name in extra or ():
            (d / "records" / name).write_text("{}")
        return d, code

    def check(self, row, rec, **kw):
        d, code = self.attempt(rec, row, **kw)
        tid, seed = task_id(row, kw.get("k"), kw.get("stream", False))
        return V.verify(tid, seed, d, code)

    def reject(self, row, rec, text, **kw):
        with self.assertRaisesRegex(V.Reject, text):
            self.check(row, rec, **kw)

    def test_accepts_a_segment_pass_a_segment_fail_and_a_sync_pass(self):
        self.assertIn("segment=1/9", self.check(BER_ROW, record(BER_ROW)))
        maxe = record(BER_ROW)["pass_line"]["max_errors"]
        self.assertIn("result=pass", self.check(BER_ROW, record(BER_ROW, errors=maxe)))
        self.assertIn("result=fail", self.check(BER_ROW, record(BER_ROW, errors=maxe + 1)))
        self.assertIn("segment=9/9", self.check(BER_ROW, record(BER_ROW, k=9), k=9))
        smoke = record(SYNC_ROW, errors=20)
        smoke["received_sha256"] = V.SMOKE_ANSWER["received_sha256"]
        self.assertIn("whole-row", self.check(SYNC_ROW, smoke))
        self.assertIn("result=pass", self.check(WHOLE_BER_ROW, record(WHOLE_BER_ROW)))

    def test_rejects_each_broken_segment_rule(self):
        def longer(r):                       # a consistent record of a longer run than the segment
            r.update(bits_sent=r["bits_sent"] * 2)
            r["duration"].update(override="--seconds 800.0", signal_s=810.6)
        cases = {
            "class conformance": (lambda r: r.update(record_class="conformance"), "not a segment record"),
            "conformance true": (lambda r: r.update(conformance=True), "not a segment record"),
            "whole row": (lambda r: (r.update(record_class="conformance", conformance=True),
                                     r["duration"].update(override=None, full_length=True)), "not a segment record"),
            "another length": (longer, "bits_sent"),
            "override text": (lambda r: r["duration"].update(override="--seconds 401.0"), "duration.override"),
            "bits override": (lambda r: r["duration"].update(override="--bits 960000"), "duration.override"),
            "no override": (lambda r: r["duration"].update(override=None), "duration.override"),
            "full length": (lambda r: r["duration"].update(full_length=True), "duration.override"),
            "signal short": (lambda r: r["duration"].update(signal_s=399.0), "duration.signal_s"),
            "signal long": (lambda r: r["duration"].update(signal_s=810.0), "duration.signal_s"),
            "full bits": (lambda r: r["duration"].update(full_bits=r["bits_sent"]), "full_bits"),
            "bits": (lambda r: r.update(bits_sent=r["bits_sent"] - 8), "bits_sent"),
            "seed of another segment": (lambda r: r.update(seeds={"data": 102, "channel": 102}), "seeds"),
            "channel seed": (lambda r: r["seeds"].update(channel=1), "seeds"),
            "data seed": (lambda r: r["seeds"].update(data=1), "seeds"),
            "commit": (lambda r: r["modem"].update(commit="0" * 40), "modem.commit"),
            "dirty": (lambda r: r["modem"].update(tree_dirty=True), "tree_dirty"),
            "path": (lambda r: r.update(rx_path="stream"), "rx_path"),
            "wrong verdict": (lambda r: r.update(bit_errors=500, result="pass"), "derived"),
            "memory over": (lambda r: r["run_time"]["memory"].update(peak_mb=99999.0), "peak memory"),
            "limit differs": (lambda r: r["run_time"]["memory"].update(limit_mb=448.0), "limit_mb"),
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

    def test_whole_row_keeps_the_conformance_record_rules(self):
        cases = {
            "class": (lambda r: r.update(record_class="short-run"), "not a conformance record"),
            "not conformance": (lambda r: r.update(conformance=False), "not a conformance record"),
            "override": (lambda r: r["duration"].update(override="--seconds 600.0", full_length=False), "full length"),
            "bits": (lambda r: r.update(bits_sent=r["bits_sent"] - 8), "bits_sent"),
        }
        for name, (mutate, why) in cases.items():
            r = record(WHOLE_BER_ROW)
            mutate(r)
            with self.subTest(name):
                self.reject(WHOLE_BER_ROW, r, why)

    def test_an_unbroken_task_is_a_full_length_record(self):
        out = self.check(UNBROKEN_ROW, record(UNBROKEN_ROW, k=0), k=0)
        self.assertIn("unbroken bits=270000", out)
        self.assertIn("result=fail", self.check(UNBROKEN_ROW, record(UNBROKEN_ROW, k=0, errors=432), k=0))
        cases = {
            "segment class": (lambda r: r.update(record_class="short-run", conformance=False), "not a conformance record"),
            "override": (lambda r: r["duration"].update(override="--seconds 1200.0", full_length=False), "full length"),
            "one segment's bits": (lambda r: r.update(bits_sent=r["bits_sent"] // 3), "bits_sent"),
            "a segment seed": (lambda r: r.update(seeds={"data": 101, "channel": 101}), "seeds"),
        }
        for name, (mutate, why) in cases.items():
            r = record(UNBROKEN_ROW, k=0)
            mutate(r)
            with self.subTest(name):
                self.reject(UNBROKEN_ROW, r, why, k=0)
        with self.assertRaisesRegex(V.Reject, "not in limits.tsv"):
            d, code = self.attempt(record(BER_ROW), BER_ROW)
            V.verify(f"conformance/{UNBROKEN_ROW}__stream/d1c1", 1, d, code)

    def test_task_ids_outside_the_plan_are_refused(self):
        d, code = self.attempt(record(BER_ROW), BER_ROW)
        for tid, seed in ((f"conformance/{BER_ROW}/d1c1", 1), (f"conformance/{BER_ROW}/d110c110", 110),
                          (f"conformance/{WHOLE_BER_ROW}/d101c101", 101)):
            with self.assertRaisesRegex(V.Reject, "not in limits.tsv"):
                V.verify(tid, seed, d, code)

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
            V.verify(f"conformance/{BER_ROW}/d101c101", 101, d, 1)
        with self.assertRaisesRegex(V.Reject, "does not carry seed"):
            V.verify(f"conformance/{BER_ROW}/d101c101", 102, d, 0)
        with self.assertRaisesRegex(V.Reject, "not conformance/ROW"):
            V.verify(f"short/{BER_ROW}/d101c101", 101, d, 0)
        with self.assertRaisesRegex(V.Reject, "not in rows.txt"):
            V.verify("conformance/110B-C-12800VL-awgn/d101c101", 101, d, 0)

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
        r2 = record(row, errors=20)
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
                self.assertIn(task_id(row, stream=stream)[0], out)

    def test_each_path_rejects_the_other_paths_record(self):
        for row in (BER_ROW, "110B-C-9600VL-awgn", WHOLE_BER_ROW):
            self.reject(row, record(row, stream=True), "rx_path|rx_stream|limit_mb", stream=False)
            self.reject(row, record(row), "rx_path", stream=True)
            # a stream record saved under the file record's name, and the reverse, is not the record the task expects
            d, code = self.attempt(record(row, stream=True), row, stream=True)
            path = next((d / "records").iterdir())
            path.rename(path.with_name(path.name.replace("__stream", "")))
            tid, seed = task_id(row, stream=True)
            with self.assertRaisesRegex(V.Reject, "expected exactly the record"):
                V.verify(tid, seed, d, code)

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

    def test_one_modem_commit_for_every_task(self):
        commit = (HERE / "modem_commit.txt").read_text().strip()
        lim = V.load_limits()
        self.assertEqual(len(lim), 1435)
        for l in lim.values():
            r = record(l["row"], k=int(l["segment"]), stream=l["rx_path"] == "stream")
            self.assertEqual(r["modem"]["commit"], commit)
            V.check_record(r, l["row"], l["rx_path"], int(l["seed"]), l)
        r = record(BER_ROW, stream=True)
        r["modem"]["commit"] = "a5ab69c09e0bbfb1970279f4b7ce5d6e198acbf3"           # the previous pin: a mixed set is refused
        self.reject(BER_ROW, r, "modem.commit", stream=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)

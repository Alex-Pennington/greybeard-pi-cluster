#!/usr/bin/env python3
"""record.py, modes.py and the log reader of decode_task.py. No modem needed; NumPy, if present, checks the known data.

    python3 -B test_record.py
"""
import sys, unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import decode_task, modes, record

A, B, C = (record.known_bytes(s, 60) for s in (1, 2, 3))


def facts(known, *data, unread=()):
    burst = dict(start_s="1.0", end_s="2.0", mode="600S", eom="yes", rx=["line one", "x=1"])
    known = known and [dict(generator="conformance", seed=s, bytes=60) for s in known]
    return dict({k: "x" for k in record.HEAD}, known=known, bursts=[dict(burst, data=d) for d in data], unread=list(unread),
                cpu_s="1.0", peak_mib="20.0", peak_source="maxrss")


def numbers(f):
    c = record.counts(f)
    return tuple(c[k] for k in ("found", "lost", "compared", "wrong", "missing", "extra"))


class Record(unittest.TestCase):
    def test_known_data(self):
        try:
            import numpy as np
        except ImportError:
            self.skipTest("no NumPy")
        for seed in (0, 1, 7, 100063, 2**40 + 5, 2**63 - 1):
            for n in (1, 8, 300, 4001):
                self.assertEqual(record.known_bytes(seed, n), np.random.Generator(np.random.PCG64(seed)).bytes(n))

    def test_a_lost_burst_is_missing_bits(self):
        self.assertEqual(numbers(facts([1, 2], A, B)), (2, 0, 960, 0, 0, 0))
        self.assertEqual(numbers(facts([1, 2], B)), (1, 1, 480, 0, 480, 0))
        self.assertEqual(numbers(facts([1, 2], A)), (1, 1, 480, 0, 480, 0))
        self.assertEqual(numbers(facts([1, 2, 3], A, C)), (2, 1, 960, 0, 480, 0))
        self.assertEqual(numbers(facts([1, 2])), (0, 2, 0, 0, 960, 0))
        self.assertEqual(numbers(facts([1, 2], b"", B)), (2, 0, 480, 0, 480, 0))         # found, nothing delivered

    def test_wrong_short_long_and_extra(self):
        bad = bytes([A[0] ^ 5]) + A[1:]
        self.assertEqual(numbers(facts([1], bad)), (1, 0, 480, 2, 0, 0))
        self.assertEqual(numbers(facts([1], A[:50])), (1, 0, 400, 0, 80, 0))
        self.assertEqual(numbers(facts([1], A + b"ab")), (1, 0, 480, 0, 0, 16))
        self.assertEqual(numbers(facts([1, 2], A, C[:9], B)), (3, 0, 960, 0, 0, 72))

    def test_round_trip(self):
        for f in (facts([1, 2], A, B), facts([1, 2], unread=[["seen"]]), facts(None, A, b"")):
            text = record.write(f)
            self.assertEqual(record.write(record.read(text)), text)
        self.assertEqual(text.count("no error count"), 3)
        self.assertNotIn("wrong", text)
        self.assertIsNone(record.counts(f)["wrong"])

    def test_tampering(self):
        text = record.write(facts([1, 2], bytes([A[0] ^ 5]) + A[1:]))
        for old, new in (("wrong 2", "wrong 0"), ("bursts_lost 1", "bursts_lost 0"), ("missing 480", "missing 0"),
                         ("\nlost 2\n", "\nlost 1\n"), ("seed 2 ", "seed 3 "), ("end\n", "end"), ("total\n", "total\nnote 1\n")):
            self.assertIn(old, text)
            with self.assertRaises(record.BadRecord, msg=old):
                facts_ = record.read(text.replace(old, new, 1))
                if facts_["known"][1]["seed"] != 2:       # consistent in itself; the verifier compares the plan
                    raise record.BadRecord("another plan")

    def test_segment_description(self):
        good = dict(schema="recording-segment/1", receiver="serial", mode=None, known=None, signal_s=4.5)
        burst = dict(generator="conformance", seed=1, bytes=9)
        record.check_segment(good)
        record.check_segment(dict(good, mode="D3S", known=[burst, burst]))
        for bad in (dict(good, place="x"), dict(good, receiver="am"), dict(good, known=[]), dict(good, known=burst),
                    dict(good, known=[dict(burst, bytes=0)]), dict(good, mode="6 S"), dict(good, signal_s="4"),
                    {k: v for k, v in good.items() if k != "known"}):
            with self.assertRaises(record.BadRecord):
                record.check_segment(bad)


class Modes(unittest.TestCase):
    def test_names(self):
        self.assertEqual([modes.receiver(m) for m in ("4800S", "C4800S", "D7S")], ["serial", "appc", "appd"])
        for m in modes.MODES:
            self.assertEqual(modes.station_name(modes.receiver(m), modes.tool_name(m)), m)

    def test_plan(self):
        self.assertEqual((len(modes.MODES), len(set(modes.MODES)), len(modes.SERIAL), len(modes.APPC), len(modes.APPD)),
                         (99, 99, 13, 31, 55))
        seeds = [k["seed"] for m in modes.MODES for s in modes.plan(m, 1).values() for k in s["known"]]
        self.assertEqual(len(seeds), len(set(seeds)))
        self.assertEqual([modes.split(m) for m in ("C9600VS", "C12800US", "D13U", "D0L", "4800S")],
                         [(9600, "VS"), (12800, "US"), (13, "U"), (0, "L"), (4800, "S")])


LOG = """rx: carrier detected, 600S 600 bps
rx: preamble sync at 1.50 s of input: 600S; burst 1; level 22 dB
rx: burst 1 preamble read D1 6
[RX PREAMBLE] first
rx: burst 1 ends at 8.66 s of input (next preamble), 7.41 s long
rx: preamble sync at 8.91 s of input: 600S; burst 2; level 21 dB
rx: burst 1 block 0: block quality 19.6 dB
rx: burst 1 (1.25-9.04 s of input) decoded in 0.21 s: 600S, 300 bytes, quality 21.3 dB
[RX PREAMBLE] second""".split("\n")


class SerialLog(unittest.TestCase):
    def test_mixed_lines(self):
        end = ["rx: carrier detected, 600S 600 bps", "rx: burst 2 (8.66-16.43 s of input) decoded in 0.2 s: 600S, 300 bytes"]
        read, unread = decode_task.read_log(LOG + end)
        self.assertEqual([r[:2] for r in read], [("1.50", "8.66"), ("8.91", "16.43")])
        self.assertIn("[RX PREAMBLE] first", read[0][2])
        self.assertIn("[RX PREAMBLE] second", read[1][2])
        self.assertEqual((unread, decode_task.MODE.search(end[1])[1]), ([], "600S"))

    def test_a_burst_that_is_not_decoded(self):
        failed = "rx: burst of 7.4 s not decoded (no preamble), decode 0.2 s"
        read, unread = decode_task.read_log(LOG + [failed])
        self.assertEqual((len(read), len(unread)), (1, 1))
        self.assertEqual(unread[0][-2:], [failed, "[RX PREAMBLE] second"])
        read, unread = decode_task.read_log(LOG + ["rx: carrier detected, 600S 600 bps", failed])
        self.assertEqual((len(read), len(unread)), (2, 0))
        self.assertEqual(read[1][:2], ("8.91", "unknown"))


if __name__ == "__main__":
    unittest.main()

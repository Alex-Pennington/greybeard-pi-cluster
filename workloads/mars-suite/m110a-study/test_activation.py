"""Offline regression tests for #31. No modem binaries, signal files or network required."""

import sys
from copy import deepcopy
from pathlib import Path
import unittest

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from plan import KAT, VARIANTS, observations
from parts import parts, public_task
from score import activation, evaluate


def live(markers, fallbacks=0, forced=0):
    return dict(
        cost=dict(child_cpu_s=1, child_peak_kib=1024, wall_s=3),
        markers=markers,
        forced=forced,
        fallbacks=fallbacks,
        acquired=1,
        messages=[],
        preambles=1,
        fits=[],
        ends=[],
        blocks=[],
        read_samples=144000,
        clock=dict(
            blocks=300,
            supplied=144000,
            wall_us=3000000,
            stalls=0,
            starved=0,
            wake_us=0,
            worst_us=0,
            drops=0,
            settled=True,
            fallback=bool(fallbacks or forced),
        ),
    )


class Fallback(unittest.TestCase):
    def score(self, d, v="repeat", key="h0434"):
        return evaluate("ML", v, d, b"a", dict(id=key, mode="150S", stimulus="positive"), 48000)

    def test_whole_record_on_live_path(self):
        for key in ("h0434", "h0437"):
            d = live({"file 150 36": 1}, 1)
            before = deepcopy(d)
            result = self.score(d, key=key)
            self.assertEqual(before, d)
            self.assertFalse(result["candidate_active"])
            self.assertTrue(result["acquired"])
            self.assertIs(result["payload_exact"], False)
            self.assertIs(result["timely_exact"], False)
            self.assertEqual(result["missing"], 1)

    def test_delivered_bytes_do_not_override_fallback(self):
        d = live({"file 150 36": 1}, 1)
        d["messages"].append(
            dict(
                data="61",
                chunks=[[1000000, 48000, 1, 2]],
                packets=["1" * 24],
                close_us=1000000,
                mode="150S",
                complete=True,
                accepted=None,
                quality=None,
                eom=None,
            )
        )
        result = self.score(d)
        self.assertTrue(result["payload_exact"])
        self.assertFalse(result["candidate_active"])
        self.assertFalse(result["timely_exact"])
        d["markers"]["block 150 36"] = 1
        result = self.score(d)
        self.assertTrue(result["candidate_active"])
        self.assertFalse(result["timely_exact"])

    def test_accepted_routes_and_geometry(self):
        for v in VARIANTS:
            self.assertFalse(activation("ML", v, live({})))
            if v == "stock":
                continue
            dfe = v in ("norm", "slow")
            short = ["150 36", "300 36"] if v == "repeat" else ["600 36", "1200 36", "2400 30"]
            for geometry in short:
                file = (v if dfe else "file") + " " + geometry
                block = (v if dfe else "block") + " " + geometry
                self.assertTrue(activation("MF", v, {"markers": {file: 2}}))
                self.assertTrue(activation("ML", v, live({block: 3})))
                self.assertTrue(activation("ML", v, live({block: 2}, 1)))
                if not dfe:
                    self.assertFalse(activation("ML", v, live({file: 1}, 1)))
        for rate in (150, 300):
            self.assertTrue(self.score(live({f"block {rate} 288": 3}))["candidate_active"])

    def test_bad_routes_counts_and_fallbacks(self):
        for v, d in (
            ("repeat", live({"file 150 36": 1})),
            ("repeat", live({"file 150 36": 1}, forced=1)),
            ("repeat", live({"file 150 36": 2}, 1)),
            ("repeat", live({"file 150 36": 1, "file 300 36": 1}, 1)),
            ("repeat", live({"file 150 288": 1}, 1)),
            ("repeat", live({"file 600 36": 1}, 1)),
            ("repeat", live({"block 150 30": 1})),
            ("repeat", live({"file 300 36": True}, 1)),
            ("repeat", live({"file 300 36": 1}, True)),
            ("short", live({"file 150 36": 1}, 1)),
            ("short", live({"file 2400 36": 1}, 1)),
            ("norm", live({"file 1200 36": 1}, 1)),
            ("stock", live({"block 600 36": 1})),
            ("slow", live({"norm 1200 36": 1})),
            ("repeat", live({"other 150 36": 1}, 1)),
        ):
            with self.subTest(variant=v, markers=d["markers"]), self.assertRaises(ValueError):
                self.score(d, v)
        with self.assertRaises(ValueError):
            activation("MF", "repeat", {"markers": {"block 150 36": 1}})
        d = live({"file 150 36": 1}, 1)
        d["clock"]["fallback"] = False
        with self.assertRaisesRegex(ValueError, "station observation"):
            self.score(d)


class Tasks(unittest.TestCase):
    row = dict(id="h0434", seed=60000, panel="H", tx="greybeard")

    def test_partition_and_seed(self):
        pieces = parts(self.row, "public")
        self.assertEqual([k for k, _ in pieces], ["h0434-a", "h0434-b", "h0434-c"])
        self.assertEqual([len(pairs) for _, pairs in pieces], [8, 8, 10])
        pairs = [p for _, item in pieces for p in item]
        self.assertEqual(pairs, observations(self.row, "public"))
        self.assertEqual(len(set(pairs)), len(pairs))
        self.assertIn(("ML", "repeat"), pieces[-1][1])
        ledger = {"h0434": self.row}
        for task, item in pieces:
            self.assertEqual(public_task(task, 60000, None, ledger), (self.row, item))
        for task, seed in (
            ("h0434", 60000),
            ("h0434-d", 60000),
            ("h0434-c", 60001),
            ("h0434-a-b", 60000),
        ):
            with self.assertRaises(ValueError):
                public_task(task, seed, None, ledger)

    def test_unaffected_tasks(self):
        for lane, row in (
            ("public", dict(id=KAT)),
            ("public", dict(self.row, id="v0022", panel="V")),
            ("reference", self.row),
            ("reference", dict(self.row, tx="brain", panel="D")),
        ):
            self.assertEqual(parts(row, lane), [(row["id"], observations(row, lane))])
        self.assertFalse(parts(dict(self.row, tx="brain"), "public"))


if __name__ == "__main__":
    unittest.main()

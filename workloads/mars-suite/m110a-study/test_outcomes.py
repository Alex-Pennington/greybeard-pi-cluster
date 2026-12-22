"""Synthetic controller tests. Run python3 -I test_outcomes.py from the study directory."""

from copy import deepcopy
import sys
import tempfile
from pathlib import Path
import unittest

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
from outcomes import COUNTS, KAT, compare, digest, export, primary_root, read
from plan import encode, sha


class Projection(unittest.TestCase):
    def setUp(self):
        self.header = dict(
            arch="arm64",
            lane="public",
            task="h0001",
            seed=11,
            lock="a" * 64,
            runtime={"cpu": "host"},
            master=dict(payload_sha256="b" * 64, pcm="c" * 64, wav="d" * 64),
        )
        packet = dict(
            data="01ff",
            mode="75S",
            accepted=True,
            eom=True,
            complete=True,
            eom_source="receiver",
            quality=1,
            close_us=42,
            chunks=[[1, 0, 2]],
        )
        self.record = dict(
            profile="ML",
            variant="stock",
            input="c" * 64,
            binary="e" * 64,
            header="f" * 64,
            data=dict(cost={}, clock={}, acquired=1, markers={}, messages=[packet]),
            score=dict(payload_exact=True, bytes=2, first_us=1, last_us=2),
        )
        self.ref = digest(self.header, [self.record])

    def test_timing_and_environment_are_not_delivery(self):
        self.header["runtime"]["cpu"] = "other"
        r = self.record
        r["header"] = "1" * 64
        r["data"].update(cost={"wall_s": 19}, clock={"wake_us": 87654, "starved": 1})
        r["data"]["messages"][0].update(close_us=11999, chunks=[[72, 0, 2]], sequence=5)
        r["score"].update(
            first_us=72,
            last_us=99,
            finish_delta_us=10000,
            before_end_bytes=0,
            progressive=None,
            timing_valid=False,
            timely_exact=None,
        )
        self.assertEqual(self.ref, digest(self.header, [r]))

    def test_outcome_changes(self):
        for path, value in [
            ("input", "d" * 64),
            ("variant", "short"),
            ("binary", "1" * 64),
            ("data.acquired", 0),
            ("data.markers", {"block 75 30": 1}),
            ("data.messages.0.data", "01fe"),
            ("data.messages.0.complete", False),
            ("data.messages.0.eom", None),
            ("data.messages.0.eom_bit_errors", 1),
            ("data.messages.0.quality", 2),
            ("data.messages.0.mode", "75L"),
            ("data.messages.0.accepted", None),
            ("score.payload_exact", False),
            ("score.ordered", False),
            ("score.accepted_wrong", True),
        ]:
            with self.subTest(path=path):
                r = deepcopy(self.record)
                obj = r
                *steps, key = path.split(".")
                for k in steps:
                    obj = obj[int(k)] if k.isdigit() else obj[k]
                obj[key] = value
                self.assertNotEqual(self.ref, digest(self.header, [r]))
        for key, value in [("seed", 12), ("task", "h0002"), ("arch", "x86_64"), ("lock", "2" * 64)]:
            self.assertNotEqual(self.ref, digest(dict(self.header, **{key: value}), [self.record]))
        self.header["master"]["payload_sha256"] = "0" * 64
        self.assertNotEqual(self.ref, digest(self.header, [self.record]))

    def test_message_boundaries_and_order(self):
        x = self.record["data"]["messages"]
        x[:] = [dict(x[0], data="01"), dict(x[0], data="ff")]
        split = digest(self.header, [self.record])
        self.assertNotEqual(self.ref, split)
        x.reverse()
        self.assertNotEqual(split, digest(self.header, [self.record]))


class Passes(unittest.TestCase):
    def test_coverage_and_comparison(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            for lane, count in COUNTS.items():
                data = {str(i): sha(encode(i)) for i in range(count)}
                data[KAT] = "1" * 64

                def make(values, **stats):
                    m = export(folder, "arm64", lane, "a" * 64, set(data), values, stats)
                    return read(folder / m["file"])

                a = make(data)
                self.assertIsNotNone(a["root"])
                b = make(dict(reversed(data.items())), duplicates=2)
                self.assertEqual(a["root"], b["root"])
                self.assertEqual(compare(a, b)[1], 0)
                for failure in ["invalid", "conflicts"]:
                    bad = make(data, **{failure: 1})
                    self.assertIsNone(bad["root"])
                    self.assertEqual(compare(a, bad)[1], 2)
                partial = dict(data)
                partial.pop(KAT)
                self.assertIsNone(make(partial)["root"])
                partial = dict(data)
                partial.pop("0")
                c = make(partial)
                details, status = compare(a, c)
                self.assertEqual((details["left_only"], status), (["0"], 2))
                swapped = dict(a, tasks={**c["tasks"], "unexpected": data["0"]})
                swapped["root"] = primary_root(swapped)
                self.assertEqual(compare(a, swapped)[1], 2)
                change = make({**data, "1": "3" * 64})
                details, status = compare(a, change)
                self.assertEqual((details["changed"], status), (["1"], 1))
                self.assertNotEqual(a["root"], change["root"])
                q = make({**data, KAT: "4" * 64})
                self.assertEqual(a["root"], q["root"])
                self.assertEqual(compare(a, q)[1], 1)
                with self.assertRaises(ValueError):
                    make({**data, "unexpected": "3" * 64})
                with self.assertRaises(ValueError):
                    compare(a, dict(a, bundle="b" * 64))
                with self.assertRaises(ValueError):
                    primary_root(dict(a, format="unknown"))
                file = folder / f"outcomes-arm64-{lane}.json"
                file.write_bytes(encode(dict(a, root="0" * 64)))
                with self.assertRaises(ValueError):
                    read(file)


if __name__ == "__main__":
    unittest.main()

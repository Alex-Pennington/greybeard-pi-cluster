"""Offline checks for the issue allowlist, planner, measurements and evidence."""
from collections import Counter
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import kg7hf as replay
import spool


class Replay(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.cases = [r["replay_id"] for r in replay.reference_rows()]
        self.names = ["board-%02d" % i for i in range(80)]
        self.ready = {n: ("ready", {}) for n in self.names}
        for module in (replay, spool):
            helper = patch.object(module, "POOL", self.root)
            helper.start()
            self.addCleanup(helper.stop)

    def summary(self):
        return dict(workload=replay.WORKLOAD, package=replay.PIN, bundle_sha256=replay.BUNDLE_SHA,
                    scheduled_workers=80, accepted=8, records=16, verified_records=160,
                    different_records=0, resources=dict(boards=80), missing=0,
                    copies=dict.fromkeys(self.cases, 10),
                    qualification=[dict(copies={replay.SMOKE: 1}) for _ in range(2)])

    def test_reviewed_only(self):
        pkg = replay.packet()
        for row in replay.reference_rows():
            self.assertNotIn("--profile", pkg.commands(row["mode"])["paul"])
        self.assertRaises(ValueError, spool.enqueue, "policy", 99)
        self.assertRaises(FileNotFoundError, spool.enqueue, "policy", 5)
        self.assertIsNone(spool.next_job())

    def test_corrupt_artifact(self):
        root = self.root / "workloads" / replay.WORKLOAD
        root.mkdir(parents=True)
        (root / "current").write_text(replay.BUNDLE_SHA)
        (root / (replay.BUNDLE_SHA + ".zip")).write_bytes(b"changed")
        self.assertRaises(ValueError, replay.artifact)
        (root / "current").write_text("../invalid")
        self.assertRaises(ValueError, replay.artifact)

    def test_balanced_placement(self):
        plan = replay.assignments(self.names, self.cases)
        self.assertEqual(Counter(plan.values()), dict.fromkeys(self.cases, 10))
        self.assertEqual(plan, replay.assignments(self.names[::-1], self.cases))
        self.assertRaises(ValueError, replay.assignments, self.names[:7], self.cases)
        self.assertRaises(ValueError, replay.assignments, self.names + self.names, self.cases)
        self.assertRaises(ValueError, replay.assignments, self.names, [self.cases[0]] * 8)

    @patch.object(replay, "fingerprint", return_value="pin")
    def test_fifo_admission_and_immutable_publication(self, fingerprint):
        first = spool.enqueue("policy", 5)["id"]
        second = spool.enqueue("policy")["id"]
        def runner(state, audit, folder_name):
            folder = self.root / "jobs" / folder_name
            folder.mkdir(parents=True)
            (folder / "summary").write_text(json.dumps(self.summary()))
        with patch.object(replay, "submit", side_effect=runner) as submit:
            held = dict(self.ready)
            held[self.names[-1]] = ("held", {})
            spool.consume("policy", held, None, self.fail)
            submit.assert_not_called()
            self.assertEqual(spool.report(first)["status"], "queued")
            spool.consume("policy", self.ready, None, self.fail)
            self.assertEqual(submit.call_count, 1)
            self.assertEqual(spool.report(first)["result"]["verified_records"], 160)
            self.assertEqual(spool.report(second)["status"], "queued")
            other = self.root / "other"
            other.mkdir()
            (other / "summary").write_text(json.dumps(self.summary()))
            self.assertRaises(ValueError, spool.publish, spool.get(first), other)

    @patch.object(replay, "fingerprint", side_effect=["pin", "changed"])
    def test_drift_never_runs(self, fingerprint):
        key = spool.enqueue("policy", 5)["id"]
        with patch.object(replay, "submit") as submit:
            spool.consume("policy", self.ready, None, self.fail)
            submit.assert_not_called()
        self.assertEqual(spool.report(key)["status"], "interrupted")

    def test_valid_miss_is_evidence(self):
        summary = self.summary()
        replay.validate(dict(summary, different_records=1))
        for error in (dict(records=15), dict(accepted=7), dict(verified_records=158),
                      dict(copies={}), dict(qualification=[]), dict(bundle_sha256="wrong")):
            self.assertRaises(ValueError, replay.validate, dict(summary, **error))

    def test_untrusted_receipts(self):
        for i, name in enumerate(("../../escape", "metrics.json", "out/unassigned/rx.wav")):
            receipt = self.root / f"bad-{i}.zip"
            with zipfile.ZipFile(receipt, "w") as z:
                z.writestr(name, b"x")
            self.assertRaises(ValueError, replay.unpack, receipt, self.root / "dest", self.cases[0])
            self.assertFalse((self.root / "dest").exists())

    def test_identity_and_budgets(self):
        facts = dict(boot="unit", kernel="linux", python="3.13")
        point = dict(temp=50000, flags="throttled=0x0", swap=0, available=500000)
        row = dict(name="test", case=self.cases[0], sha=replay.BUNDLE_SHA, arch="aarch64",
                   exit=1, affinity=[2], rss_kib=14000, child_hwm_kib=12000, rss_samples=8,
                   seconds=1.0, cpu_seconds=.9, staged_bytes=100, output_bytes=80, scratch_bytes=300,
                   samples=[point, point], **facts)
        args = ("test", self.cases[0], facts)
        replay.check_metrics(row, *args)
        for changes in (dict(case=self.cases[1]), dict(boot="new"), dict(affinity=[0, 1]),
                        dict(sha="other"), dict(seconds=float("nan")), dict(exit=2),
                        dict(scratch_bytes=65 << 20), dict(rss_kib=512 << 10)):
            self.assertRaises(ValueError, replay.check_metrics, dict(row, **changes), *args)
        for changes in (dict(flags="throttled=0x50005"), dict(swap=1), dict(temp=75000)):
            altered = copy.deepcopy(row)
            altered["samples"][1].update(changes)
            self.assertRaises(ValueError, replay.check_metrics, altered, *args)


if __name__ == "__main__":
    unittest.main()

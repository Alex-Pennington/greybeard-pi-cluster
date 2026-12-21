"""Offline tests: an x86 request stows and resumes like an arm64 one, under the x86 checks."""
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import general_job as job
import spool
import stow
import x86_general
import x86_lane
from test_stow import rewrite
from test_x86_bundle import FakeRoute, X86Staged, NAME


class X86Resume(X86Staged):
    def setUp(self):
        super().setUp()
        pool = patch.object(stow, "POOL", self.root)
        pool.start()
        self.addCleanup(pool.stop)
        self.routes = []

    def drive(self, key, limit=12):
        for _ in range(limit):
            route = FakeRoute(self, slots=("x86-munin.0", "x86-munin.1", "x86-munin.2"))
            self.routes.append(route)
            with patch.object(x86_lane, "LaneRoute", return_value=route):
                spool.consume("policy", {}, lambda names: self.fail("Pi audit"), None)
            if spool.get(key)["status"] in spool.DONE:
                break
        return spool.get(key)

    def stopped(self):
        key = spool.enqueue("policy", workload=NAME)["id"]
        for _ in range(2):
            route = FakeRoute(self)
            with patch.object(x86_lane, "LaneRoute", return_value=route):
                spool.consume("policy", {}, lambda names: self.fail("Pi audit"), None)
        stow.request_stop(key)
        route = FakeRoute(self)
        with patch.object(x86_lane, "LaneRoute", return_value=route):
            spool.consume("policy", {}, lambda names: self.fail("Pi audit"), None)
        self.assertEqual(spool.get(key)["failure"], "operator stop")
        return key

    def played(self):
        return [t for r in self.routes for c in r.calls if c[0] == "play" for t in c[1]]

    def test_an_x86_resume_credits_receipts_that_reverify(self):
        first = self.stopped()
        self.assertGreater(spool.get(first)["stowed"], 0)
        key = spool.enqueue("policy", workload=NAME)["id"]
        done = self.drive(key)
        self.assertEqual(done["status"], "completed", done.get("failure"))
        result = json.loads((spool.path(key) / "result").read_bytes())
        self.assertGreater(result["carried"], 0)
        self.assertEqual(result["carried"] + result["fresh"], len(self.spec["tasks"]))
        self.assertEqual(result["carried_from"], [first])
        self.assertEqual(result["accepted"], len(self.spec["tasks"]))

    def test_an_x86_receipt_that_fails_the_x86_checks_today_is_not_credited(self):
        first = self.stopped()
        for receipt in (self.root / "jobs").glob(first + "-1/wave-*/x86-*.zip"):
            rewrite(receipt, landlock_abi=4)      # Below ABI 6: refused by metrics() under the x86 checks.
        key = spool.enqueue("policy", workload=NAME)["id"]
        result = self.finish_with(key)
        self.assertEqual(result["carried"], 0)
        self.assertEqual(result["fresh"], len(self.spec["tasks"]))
        credit = json.loads((self.root / "jobs" / (key + "-1") / "carried").read_bytes())
        self.assertTrue(credit["refused"])

    def finish_with(self, key):
        done = self.drive(key)
        self.assertEqual(done["status"], "completed", done.get("failure"))
        return json.loads((spool.path(key) / "result").read_bytes())

    def test_a_changed_x86_worker_file_changes_the_digest(self):
        real = Path.read_bytes
        base = job.worker_digest(job.X86)
        for name in x86_general.WORKER_FILES:
            with self.subTest(name=name):
                def edited(path, name=name):
                    return real(path) + b"#" if Path(path).name == name else real(path)
                with patch.object(Path, "read_bytes", edited):
                    self.assertNotEqual(job.worker_digest(job.X86), base)
                    self.assertEqual(job.worker_digest(job.ARM64), job.worker_digest())

    def test_a_different_worker_digest_credits_nothing(self):
        self.stopped()
        key = spool.enqueue("policy", workload=NAME)["id"]
        with patch.object(job, "worker_digest", return_value="0" * 64):
            result = self.finish_with(key)
        self.assertEqual(result["carried"], 0)

    def test_the_worker_digest_is_per_target(self):
        self.assertNotEqual(job.worker_digest(job.ARM64), job.worker_digest(job.X86))
        self.assertEqual(job.worker_digest(), job.worker_digest(job.ARM64))
        self.assertEqual(set(x86_general.WORKER_FILES), {"x86_slot.py", "x86_gate.py", "x86_task.py", "x86_hosts.py", "x86.py"})
        self.assertEqual(stow.MACHINE, job.MACHINE)
        self.assertIn("stow.py", job.CODE)


if __name__ == "__main__":
    unittest.main()

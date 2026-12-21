"""Offline tests for the soak scheduler inside the managed FIFO."""
import hashlib
import json
import time
import unittest
from unittest.mock import patch

import general_job as job
import manage
import spool
from test_general_job import NAME, Staged, Waves, dump, issue1_shaped

OTHER = "rhizomatica/mercury-rung-sweep"


class Soaks(Staged):
    def setUp(self):
        super().setUp()
        spec = issue1_shaped()
        spec["tasks"] = spec["tasks"][:3]
        spec["commands"] = {g: spec["commands"][g] for g in ("smoke", "zero")}
        spec["bundle"]["sha256"] = job.digest(self.bundle)
        raw = dump(spec)
        (self.root / "workloads" / NAME / "job.yaml").write_bytes(raw)
        self.pin = hashlib.sha256(raw).hexdigest()
        job.REGISTRY[NAME] = self.pin
        job.stage(NAME, self.bundle)
        stage = self.root / "stage"
        stage.mkdir()
        self.plays = []
        for p in (patch.object(manage, "play", self.fake_play), patch.object(job, "STAGE", stage),
                  patch.object(job, "sandbox", return_value=0),
                  patch("subprocess.check_output", return_value="rev")):
            p.start()
            self.addCleanup(p.stop)
        job.staged_bundle.cache_clear()
        self.state = {n: ("ready", dict(boot="boot-" + n, available=800000)) for n in "abcdefgh"}

    fake_play = Waves.fake_play

    def audit(self, names):
        return self.root, sorted(names)

    def consume(self):
        spool.consume("policy", self.state, self.audit, None)

    def approve(self, *entries):
        (self.root / "soaks.json").write_text(json.dumps(dict(soaks=list(entries))))

    def entry(self, **extra):
        return dict(dict(workload=NAME, manifest=self.pin, priority=1, issue=1, stop="until-removed"), **extra)

    def finish_primary(self):
        key = spool.enqueue("policy", workload=NAME)["id"]
        for _ in range(10):
            self.consume()
            if spool.get(key)["status"] == "completed":
                return key
        self.fail("primary did not complete")

    def run_until(self, key, status="completed"):
        for _ in range(10):
            if spool.get(key)["status"] == status:
                return
            self.consume()
        self.assertEqual(spool.get(key)["status"], status)

    def status(self):
        return json.loads((self.root / "soak-status.json").read_text())

    def test_no_file_no_soak(self):
        self.finish_primary()
        count = len(spool.ids())
        self.assertIsNone(spool.soak_due("policy"))
        self.consume()
        self.assertEqual(len(spool.ids()), count)
        (self.root / "soaks.json").write_text("{not json")
        self.assertIsNone(spool.soak_due("policy"))
        self.assertIn("file", self.status())

    def test_soak_waits_for_completed_primary(self):
        self.approve(self.entry())
        self.assertIsNone(spool.soak_due("policy"))
        self.assertIn("awaiting a completed primary", self.status()["0:" + NAME])
        primary = self.finish_primary()
        fields = spool.soak_due("policy")
        self.assertEqual((fields["primary"], fields["soak"], fields["issue"]), (primary, True, 1))

    def test_priority_order_and_unregistered_entry_skipped(self):
        self.finish_primary()
        other = dict(workload=OTHER, manifest="f" * 64, priority=1, issue=7, stop="until-removed")
        self.approve(self.entry(priority=2), other)
        self.assertEqual(spool.soak_due("policy")["workload"], NAME)
        self.assertEqual(self.status()["1:" + OTHER], "workload is not registered with the general runner")
        self.approve(self.entry(manifest="e" * 64))
        self.assertIsNone(spool.soak_due("policy"))
        log = (self.root / "soak-log.jsonl").read_text().splitlines()
        self.assertGreaterEqual(len(log), 2)

    def test_soak_only_when_idle_and_new_ticket_per_pass(self):
        primary = self.finish_primary()
        self.approve(self.entry(stop=dict(passes=2)))
        waiting = spool.enqueue("policy", workload=NAME)["id"]
        self.assertIsNone(spool.soak_due("policy"))
        self.assertEqual(spool.next_job()["id"], waiting)
        self.run_until(waiting)
        self.consume()
        first = [k for k in spool.ids() if spool.get(k).get("soak")]
        self.assertEqual(len(first), 1)
        self.run_until(first[0])
        self.consume()
        passes = [k for k in spool.ids() if spool.get(k).get("soak")]
        self.assertEqual(len(passes), 2)
        self.assertNotIn(primary, passes)
        self.run_until(passes[1])
        self.assertEqual(spool.get(passes[0])["attempts"], 1)
        self.assertIsNone(spool.soak_due("policy"))
        self.assertEqual(self.status()["0:" + NAME], "stop condition reached: passes")
        self.assertTrue(spool.report(passes[0])["soak"])
        # The ledger carries the soak fields a later public contract reads.
        for number, key in enumerate(passes, 1):
            ticket = spool.get(key)
            self.assertEqual((ticket["soak"], ticket["soak_pass"], ticket["stop"], ticket["primary"],
                              ticket["paused"]), (True, number, dict(passes=2), waiting, False))  # latest primary

    def test_primary_preempts_at_wave_boundary(self):
        self.finish_primary()
        self.approve(self.entry())
        self.consume()  # The soak's first wave, then it yields.
        soak = next(k for k in spool.ids() if spool.get(k).get("soak"))
        self.assertEqual(spool.get(soak)["status"], "running")
        primary = spool.enqueue("policy", workload=NAME)["id"]
        self.consume()
        self.assertTrue((self.root / "jobs" / (soak + "-1") / "paused").is_file())
        self.assertEqual(spool.get(primary)["status"], "running")
        self.assertEqual((spool.get(soak)["paused"], spool.get(soak)["paused_for"]), (True, primary))
        self.assertTrue(spool.report(soak)["paused"])
        self.run_until(primary)
        self.consume()
        self.assertFalse(spool.get(soak)["paused"])   # resumed
        self.run_until(soak)
        self.assertEqual(spool.get(soak)["attempts"], 1)

    def test_policy_release_fails_only_the_soak(self):
        primary = self.finish_primary()
        self.approve(self.entry())
        self.consume()
        soak = next(k for k in spool.ids() if spool.get(k).get("soak"))
        with patch.object(job, "CODE", job.CODE + ("test_soak.py",)):
            self.consume()
        self.assertEqual(spool.report(soak)["failure"], "reviewed build changed")
        self.assertEqual(spool.get(primary)["status"], "completed")
        self.assertIsNotNone(spool.soak_due("policy"))

    def test_code_change_mid_pass_fails_the_ticket_and_a_fresh_pass_follows(self):
        """general_job.CODE changing under a running until-removed soak is a policy release:
        the ticket fails, the entry is not halted, and the next idle consume starts pass 2."""
        primary = self.finish_primary()
        self.approve(self.entry())
        self.consume()
        first = next(k for k in spool.ids() if spool.get(k).get("soak"))
        self.assertEqual(spool.get(first)["status"], "running")
        with patch.object(job, "CODE", job.CODE + ("test_soak.py",)):
            self.consume()
            self.assertEqual(spool.get(first)["status"], "interrupted")
            self.assertEqual(spool.get(first)["failure"], "reviewed build changed")
            self.consume()
            second = [k for k in spool.ids() if spool.get(k).get("soak") and k != first]
            self.assertEqual(len(second), 1)
            self.assertEqual((spool.get(second[0])["soak_pass"], spool.get(second[0])["status"]), (2, "running"))
            self.assertEqual(self.status()["0:" + NAME], "eligible")
            self.run_until(second[0])
        self.assertEqual(spool.get(primary)["status"], "completed")

    def test_failed_pass_halts_until_entry_changes_and_deadline(self):
        self.finish_primary()
        self.approve(self.entry())
        ticket = spool.start_soak("policy")
        spool.save(dict(ticket, status="failed", failure="ValueError"))
        self.assertIsNone(spool.soak_due("policy"))
        self.approve(self.entry(issue=2))
        self.assertIsNotNone(spool.soak_due("policy"))
        self.approve(self.entry(stop=dict(until=time.time() - 1)))
        self.assertIsNone(spool.soak_due("policy"))
        self.approve(self.entry(stop="forever"))
        self.assertIsNone(spool.soak_due("policy"))


if __name__ == "__main__":
    unittest.main()

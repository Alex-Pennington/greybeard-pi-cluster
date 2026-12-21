"""A request interrupted by a restart or a code change is queued again by the controller (2026-12-21)."""
import json
import unittest
import unittest.mock
from unittest.mock import patch

import general_job as job
import spool
import stow
from test_interrupted import SoakBase, job_name

NAME = job_name()


class Requeue(SoakBase):
    def setUp(self):
        super().setUp()
        pool = patch.object(stow, "POOL", self.root)
        pool.start()
        self.addCleanup(pool.stop)

    def codes(self, n):
        """n distinct code changes: each extends CODE with one more real file."""
        return job.CODE + ("test_requeue.py", "test_soak.py", "test_stow.py", "test_spool.py")[:n]

    def change(self, n):
        return patch.object(job, "CODE", self.codes(n))

    def child_of(self, key):
        return next(spool.get(k) for k in spool.ids() if spool.get(k).get("requeued_from") == key)

    def test_a_build_change_mid_run_requeues_once_and_the_new_request_resumes(self):
        key = spool.enqueue("policy", workload=NAME)["id"]
        for _ in range(3):
            self.consume()
        before = spool.get(key)
        self.assertEqual(before["status"], "running")
        with self.change(1):
            self.consume()
            first = spool.get(key)
            self.assertEqual((first["status"], first["failure"]), ("interrupted", "reviewed build changed"))
            children = [spool.get(k) for k in spool.ids() if spool.get(k).get("requeued_from") == key]
            self.assertEqual(len(children), 1)                         # once
            child = children[0]
            self.assertEqual((child["status"], child["workload"], child["runner"]), ("queued", NAME, "general"))
            self.assertEqual(first["requeued_to"], child["id"])
            self.assertEqual(spool.report(child["id"])["requeued_from"], key)
            self.assertEqual(spool.report(key)["requeued_to"], child["id"])
            for _ in range(12):
                if spool.get(child["id"])["status"] in spool.DONE:
                    break
                self.consume()
            done = spool.report(child["id"])
            self.assertEqual(done["status"], "completed", done)
            self.assertGreater(done["result"]["carried"], 0)          # it resumed
            self.assertEqual(done["result"]["carried_from"], [key])
            self.assertEqual([k for k in spool.ids() if spool.get(k).get("requeued_from")], [child["id"]])
        log = [json.loads(line) for line in (self.root / "requeue-log.jsonl").read_text().splitlines()]
        self.assertEqual([(e["request"], e["outcome"]) for e in log], [(key, "requeued")])

    def test_an_operator_stop_is_not_requeued(self):
        key = spool.enqueue("policy", workload=NAME)["id"]
        self.consume()
        stow.request_stop(key)
        self.consume()
        item = spool.get(key)
        self.assertEqual((item["status"], item["failure"]), ("interrupted", "operator stop"))
        self.assertNotIn("requeued_to", item)
        self.assertEqual(spool.ids(), [key])

    def test_other_stops_and_faults_are_not_requeued(self):
        key = spool.enqueue("policy", workload=NAME)["id"]
        for failure in ("operator stop", "ValueError", "VerifierUnreachable", "InvalidEvidence", "TimedOut", "TaskTimeout"):
            record = dict(spool.get(key), status="interrupted", failure=failure)
            self.assertIsNone(spool.requeue("policy", record), failure)
        self.assertEqual(spool.ids(), [key])

    def test_a_task_timeout_ends_interrupted_and_is_not_requeued(self):
        key = spool.enqueue("policy", workload=NAME)["id"]
        with patch.object(job, "submit", side_effect=job.TaskTimeout(["x"], [7200])), \
                self.assertRaises(job.TaskTimeout):
            self.consume()
        item = spool.get(key)
        self.assertEqual((item["status"], item["failure"]), ("interrupted", "TaskTimeout"))
        self.assertNotIn("requeued_to", item)
        self.assertEqual(spool.ids(), [key])

    def test_a_soak_pass_is_not_requeued(self):
        self.finish_primary()
        self.approve(self.entry())
        ticket = spool.start_soak("policy")
        record = dict(ticket, status="interrupted", failure="reviewed build changed")
        self.assertIsNone(spool.requeue("policy", record))
        self.assertEqual(len([k for k in spool.ids() if spool.get(k).get("requeued_from")]), 0)

    def test_another_runner_is_not_requeued(self):
        key = spool.enqueue("policy")["id"]          # the synthetic campaign
        record = dict(spool.get(key), status="interrupted", failure="reviewed build changed")
        self.assertIsNone(spool.requeue("policy", record))
        self.assertEqual(spool.ids(), [key])

    def test_an_unregistered_workload_is_not_requeued_and_says_why(self):
        key = spool.enqueue("policy", workload=NAME)["id"]
        del job.REGISTRY[NAME]
        self.consume()
        item = spool.get(key)
        self.assertEqual((item["status"], item["failure"]), ("interrupted", "reviewed build changed"))
        self.assertEqual(spool.ids(), [key])
        self.assertIn("not registered", item["not_requeued"])
        self.assertEqual(spool.report(key)["not_requeued"], item["not_requeued"])
        log = [json.loads(line) for line in (self.root / "requeue-log.jsonl").read_text().splitlines()]
        self.assertEqual([(e["outcome"], e["why"]) for e in log], [("not requeued", item["not_requeued"])])

    def test_a_re_registered_manifest_is_not_requeued(self):
        key = spool.enqueue("policy", workload=NAME)["id"]
        for _ in range(2):
            self.consume()                            # it has run: the attempt records the pin it ran
        job.REGISTRY[NAME] = "ab" * 32
        self.consume()
        item = spool.get(key)
        self.assertEqual(item["status"], "interrupted")
        self.assertIn("manifest pin changed", item["not_requeued"])
        self.assertEqual(spool.ids(), [key])

    def test_a_queued_request_keeps_its_place_ahead_of_newer_ones(self):
        first = spool.enqueue("policy", workload=NAME)["id"]
        second = spool.enqueue("policy", workload=NAME)["id"]
        third = spool.enqueue("policy", workload=NAME)["id"]
        with self.change(1):
            self.consume()
        child = spool.get(first)["requeued_to"]
        self.assertEqual([i["id"] for i in spool.unfinished()], [child, second, third])
        self.assertEqual(spool.next_job()["id"], child)
        self.assertEqual(spool.ids()[:2], [first, child])         # right behind the original
        self.assertLess(child, second)

    def test_a_chain_of_three_restart_stops_with_no_new_receipt_stops_requeuing(self):
        key = spool.enqueue("policy", workload=NAME)["id"]
        chain = [key]
        for n in (1, 2, 3):
            with self.change(n):
                self.consume()
            item = spool.get(chain[-1])
            self.assertEqual((item["status"], item["failure"]), ("interrupted", "reviewed build changed"))
            if n < 3:
                chain.append(item["requeued_to"])
                self.assertEqual(spool.get(chain[-1])["idle_restarts"], n)
        self.assertNotIn("requeued_to", spool.get(chain[-1]))
        self.assertIn("3 restart stops in a row", spool.get(chain[-1])["not_requeued"])
        self.assertEqual(len(chain), 3)
        self.assertEqual(spool.unfinished(), [])
        log = [json.loads(line) for line in (self.root / "requeue-log.jsonl").read_text().splitlines()]
        self.assertEqual([e["outcome"] for e in log], ["requeued", "requeued", "not requeued"])

    def test_progress_resets_the_loop_guard(self):
        key = spool.enqueue("policy", workload=NAME)["id"]
        chain = [key]
        for n in (1, 2):
            with self.change(n):
                self.consume()
            chain.append(spool.get(chain[-1])["requeued_to"])
        self.assertEqual(spool.get(chain[-1])["idle_restarts"], 2)
        with self.change(2):                    # the third request runs waves and accepts receipts
            for _ in range(3):
                self.consume()
        self.assertGreater(spool.new_receipts(dict(spool.get(chain[-1]))), 0)
        with self.change(3):
            self.consume()
        item = spool.get(chain[-1])
        self.assertIn("requeued_to", item)       # not stopped: this one carried new receipts
        self.assertEqual(spool.get(item["requeued_to"])["idle_restarts"], 0)

    def test_the_restart_limit_requeues_too(self):
        key = spool.enqueue("policy", workload=NAME)["id"]
        spool.save(dict(spool.get(key), status="running", attempts=3))
        self.consume()
        item = spool.get(key)
        self.assertEqual((item["status"], item["failure"]), ("interrupted", "controller restart limit"))
        self.assertEqual(spool.get(item["requeued_to"])["requeued_from"], key)


if __name__ == "__main__":
    unittest.main()

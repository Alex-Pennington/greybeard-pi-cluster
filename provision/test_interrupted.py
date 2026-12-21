"""A request that ends for a resumable reason is "interrupted"; "failed" is for refusals (2026-12-21)."""
import json
import time
import unittest
import unittest.mock

import general_job as job
import spool
import stow
from test_soak import Soaks as _Soaks


class SoakBase(_Soaks):
    """The soak harness without its own tests."""


for _name in [n for n in dir(_Soaks) if n.startswith("test_")]:
    setattr(SoakBase, _name, None)   # not callable: the loader skips it
del _Soaks


class Status(unittest.TestCase):
    def test_a_general_request_is_interrupted_by_anything_stow_would_credit(self):
        general = dict(runner="general")
        for reason in ("reviewed build changed", "controller restart limit", "operator stop", "VerifierUnreachable",
                       "ValueError", "CalledProcessError", "OSError", "TimeoutExpired"):
            with self.subTest(reason=reason):
                self.assertEqual(spool.stop_status(general, reason), "interrupted")
                self.assertTrue(stow.eligible(dict(general, id="b", workload="w/x", status="interrupted", failure=reason),
                                              "a", "w/x"))

    def test_invalid_evidence_stays_failed_and_is_never_a_source(self):
        general = dict(runner="general")
        self.assertEqual(spool.stop_status(general, "InvalidEvidence"), "failed")
        self.assertFalse(stow.eligible(dict(general, id="b", workload="w/x", status="failed",
                                            failure="InvalidEvidence"), "a", "w/x"))

    def test_the_other_runners_are_interrupted_by_a_build_change_or_the_restart_limit_only(self):
        for runner in ({}, dict(runner="other")):
            self.assertEqual(spool.stop_status(runner, "reviewed build changed"), "interrupted")
            self.assertEqual(spool.stop_status(runner, "controller restart limit"), "interrupted")
            for reason in ("ValueError", "InvalidEvidence", "operator stop", "KeyError"):
                self.assertEqual(spool.stop_status(runner, reason), "failed")

    def test_interrupted_is_terminal_and_never_the_next_job(self):
        self.assertIn("interrupted", spool.DONE)
        self.assertEqual(sorted(spool.DONE), ["completed", "failed", "interrupted"])

    def test_older_failed_records_remain_sources(self):
        old = dict(runner="general", id="b", workload="w/x", status="failed", failure="operator stop")
        self.assertTrue(stow.eligible(old, "a", "w/x"))
        self.assertFalse(stow.eligible(dict(old, soak=True), "a", "w/x"))
        self.assertFalse(stow.eligible(dict(old, status="completed"), "a", "w/x"))
        self.assertFalse(stow.eligible(dict(old, status="running"), "a", "w/x"))
        self.assertFalse(stow.eligible(dict(old, status="interrupted", soak=True), "a", "w/x"))


class Soaks(SoakBase):
    def test_an_interrupted_pass_is_not_a_failed_pass(self):
        self.finish_primary()
        self.approve(self.entry())
        for reason in ("reviewed build changed", "controller restart limit", "VerifierUnreachable", "ValueError"):
            with self.subTest(reason=reason):
                ticket = spool.start_soak("policy")
                spool.save(dict(ticket, status="interrupted", failure=reason))
                self.assertIsNotNone(spool.soak_due("policy"), "the entry must not halt")
                self.assertEqual(self.status()["0:" + job_name()], "eligible")

    def test_an_operator_stop_of_a_soak_pass_still_halts_its_entry(self):
        self.finish_primary()
        self.approve(self.entry())
        ticket = spool.start_soak("policy")
        spool.save(dict(ticket, status="interrupted", failure="operator stop"))
        self.assertIsNone(spool.soak_due("policy"))
        self.approve(self.entry(issue=2))
        self.assertIsNotNone(spool.soak_due("policy"))

    def test_a_failed_pass_still_halts(self):
        self.finish_primary()
        self.approve(self.entry())
        ticket = spool.start_soak("policy")
        spool.save(dict(ticket, status="failed", failure="InvalidEvidence"))
        self.assertIsNone(spool.soak_due("policy"))

    def test_an_interrupted_pass_does_not_count_toward_passes(self):
        self.finish_primary()
        self.approve(self.entry(stop=dict(passes=1)))
        ticket = spool.start_soak("policy")
        spool.save(dict(ticket, status="interrupted", failure="reviewed build changed"))
        fields = spool.soak_due("policy")
        self.assertIsNotNone(fields)
        self.assertEqual(fields["soak_pass"], 2)

    def test_an_interrupted_primary_does_not_satisfy_the_soak_link(self):
        primary = spool.enqueue("policy", workload=job_name())["id"]
        spool.save(dict(spool.get(primary), status="interrupted", failure="operator stop"))
        self.approve(self.entry())
        self.assertIsNone(spool.soak_due("policy"))
        self.assertIn("awaiting a completed primary", self.status()["0:" + job_name()])

    def test_an_interrupted_soak_ticket_is_not_unfinished(self):
        self.finish_primary()
        self.approve(self.entry())
        ticket = spool.start_soak("policy")
        spool.save(dict(ticket, status="interrupted", failure="reviewed build changed", finished=time.time()))
        self.assertEqual([i["id"] for i in spool.unfinished()], [])
        self.assertIsNone(spool.next_job())


class Consume(SoakBase):
    def test_a_build_change_interrupts_a_queued_general_request_and_keeps_its_reason(self):
        key = spool.enqueue("policy", workload=job_name())["id"]
        with unittest.mock.patch.object(job, "CODE", job.CODE + ("test_interrupted.py",)):
            self.consume()
        item = spool.get(key)
        self.assertEqual((item["status"], item["failure"]), ("interrupted", "reviewed build changed"))
        self.assertEqual(spool.report(key)["status"], "interrupted")

    def test_a_refusal_fails_the_request(self):
        key = spool.enqueue("policy", workload=job_name())["id"]

        def refuse(*args, **kwargs):
            raise job.InvalidEvidence("Repeated invalid evidence, retained for review")
        with unittest.mock.patch.object(job, "submit", refuse), self.assertRaises(job.InvalidEvidence):
            self.consume()
        item = spool.get(key)
        self.assertEqual((item["status"], item["failure"]), ("failed", "InvalidEvidence"))
        self.assertEqual(item["failure_reason"], "Repeated invalid evidence, retained for review")

    def test_a_fault_interrupts_and_keeps_failure_reason(self):
        key = spool.enqueue("policy", workload=job_name())["id"]

        def fault(*args, **kwargs):
            raise job.VerifierUnreachable("sandbox unreachable")
        with unittest.mock.patch.object(job, "submit", fault), self.assertRaises(job.VerifierUnreachable):
            self.consume()
        item = spool.get(key)
        self.assertEqual((item["status"], item["failure"], item["failure_reason"]),
                         ("interrupted", "VerifierUnreachable", "sandbox unreachable"))


def job_name():
    from test_general_job import NAME
    return NAME


if __name__ == "__main__":
    unittest.main()

"""One task's exhausted attempts close that task as failed and the request runs on (2026-12-22); the systemic stop
and the smoke task still end it as InvalidEvidence. Unit tests of general_job's rules and the x86 lane on its
simulator. The Pi lane's path is test_stow's (StopAndResume) and test_x86_large's NoRetry."""
import collections
import unittest
import unittest.mock

import general_job as job
import test_x86_lane as tl
from test_general_job import NAME

BAD = ["InvalidEvidence", "bad_alloc"]


def spec(n=4):
    return dict(smoke=dict(task="s"), tasks=[dict(id="s")] + [dict(id="t%d" % i) for i in range(1, n)])


class Rules(unittest.TestCase):
    def test_exhausted_names_tasks_past_their_attempts_but_never_the_smoke_or_an_accepted_one(self):
        attempts = collections.Counter(s=3, t1=3, t2=2, t3=3)
        self.assertEqual(job.exhausted(spec(), attempts, {job.key("t3")}), ["t1"])

    def test_systemic_needs_the_ratio_and_a_window_with_no_verified_attempt(self):
        tried = [("t%d" % i, None) for i in range(1, 9)]       # eight tasks tried, all verified
        bad = [("t1", BAD)] * 3 + [("t2", BAD)] * 3 + [("t3", BAD)] * 2
        self.assertTrue(job.systemic(tried + bad, ["t1", "t2", "t3"]))            # 3 of 8 > 25 %, last 8 bad
        self.assertFalse(job.systemic(tried + bad, ["t1", "t2"]))                 # 2 of 8 is 25 %: not more
        self.assertFalse(job.systemic(tried + bad[:-1] + [("t4", None)], ["t1", "t2", "t3"]))   # one verified
        self.assertFalse(job.systemic(bad[:7], ["t1", "t2", "t3"]))               # a window of 7 is too short
        self.assertFalse(job.systemic(tried + bad, []))

    def test_systemic_leaves_out_the_failures_known_from_an_earlier_request(self):
        old = [("k%d" % i, BAD) for i in range(10)]
        names = [t for t, _ in old]
        new = [("t%d" % (i % 3), BAD) for i in range(8)]
        self.assertTrue(job.systemic(old, names))
        self.assertFalse(job.systemic(old, names, known=set(names)))
        self.assertTrue(job.systemic(new + old, names + ["t0", "t1"], known=set(names)))    # as without the old ones
        # Neither half of the rule is met by known failures: not the ratio, not the window.
        self.assertFalse(job.systemic([("g%d" % i, None) for i in range(9)] + new + old, names + ["t0"],
                                      known=set(names)))
        self.assertFalse(job.systemic(new[:7] + old, names + ["t0", "t1"], known=set(names)))
        # A known task that verifies now shows that the build works.
        self.assertFalse(job.systemic(new + [("k0", None)], ["t0", "t1"], known=set(names)))

    def test_the_reason_is_each_failed_tasks_last_failure(self):
        outcomes = [("t1", ["ValueError", "first"]), ("t2", None), ("t1", BAD)]
        self.assertEqual(job.failure_reasons(outcomes, ["t1", "t3"]), {"t1": BAD, "t3": ["unknown", ""]})


class Systemic(tl.Lane):
    """Every task's receipts are bad. The whole-batch rule (whole_failed) would stop this first; with it out of the
    way the systemic stop must, before every task has used its attempts."""

    cap = 4

    def test_a_run_of_failures_across_tasks_ends_invalid_evidence(self):
        self.step()
        self.finish_task(0)
        with unittest.mock.patch.object(tl.x86_lane, "whole_failed", return_value=False), \
                self.assertRaises(job.InvalidEvidence):
            for _ in range(20):
                self.step()
                for unit in self.sim.running():
                    self.sim.finish(unit, out=b"not a receipt")
        self.assertLessEqual(len(self.sim.started), 1 + 3 * 3)  # InvalidEvidence, never a completion with every task failed


class Lane(tl.Lane):
    cap = 4

    def test_the_smoke_tasks_failures_end_the_request_at_once(self):
        with self.assertRaises(job.InvalidEvidence):
            for _ in range(4):
                self.step()
                for unit in self.sim.running():
                    self.sim.finish(unit, out=b"not a receipt")
        self.assertEqual(set(self.sim.tasks), {self.ids[0]})       # nothing but the smoke ever ran

    def test_validate_refuses_a_failed_smoke_or_an_empty_failed_list(self):
        self.step()
        self.finish_task(0)
        for _ in range(3):
            self.step()
            for unit in self.sim.running():
                self.sim.finish(unit, out=b"not a receipt" if self.sim.task_of(unit) == self.ids[2] else None)
        summary = None
        for _ in range(4):
            summary = self.step() or summary
            for unit in self.sim.running():
                self.sim.finish(unit)
        job.validate(summary, NAME)
        for bad in (dict(summary, failed_tasks={}), dict(summary, failed_tasks={self.ids[0]: BAD}),
                    dict(summary, failed_tasks={"no-such": BAD}), dict(summary, accepted=summary["accepted"] + 1)):
            with self.assertRaises(ValueError):
                job.validate(bad, NAME)


if __name__ == "__main__":
    unittest.main()

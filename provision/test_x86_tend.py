"""Offline tests for x86_lane's tending: a finished task's slot gets new work between the lane's passes and
between the other requests' steps, not only at the request's own step in the next pass."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import spool  # noqa: E402
import test_x86_backfill as backfill  # noqa: E402
import test_x86_lane as lane  # noqa: E402
import x86_lane  # noqa: E402
from test_general_job import NAME  # noqa: E402


class Tended(lane.Lane):
    """The Lane fixture, with a spool record for its request and tending's own routes built on the simulator."""

    def setUp(self):
        super().setUp()
        x86_lane.TEND.clear()
        self.addCleanup(x86_lane.TEND.clear)
        self.job = dict(status="running")
        for p in (patch.object(x86_lane, "record", lambda folder: self.job and dict(self.job)),
                  patch.object(x86_lane, "LaneRoute", side_effect=lambda name, spec, request, **kw: self.route(
                      name=name, folder=request, **kw))):
            p.start()
            self.addCleanup(p.stop)

    def sleep(self, seconds):
        self.now[0] += seconds

    def pace(self):
        return x86_lane.pace(15, clock=lambda: self.now[0], sleep=self.sleep)

    def two_running(self):
        self.step()
        self.finish_task(0)
        self.step()
        self.assertEqual(self.tasks_running(), sorted([self.ids[1], self.ids[2]]))


class Tending(Tended):
    def test_pace_gives_a_finished_slot_new_work_within_seconds_and_without_another_pass(self):
        self.step()
        self.finish_task(0)
        began, launched, now = self.now[0], [], self.now

        class Timed(list):
            def append(self, unit):
                launched.append(now[0] - began)
                super().append(unit)
        self.sim.started = Timed(self.sim.started)
        self.pace()
        self.assertEqual(self.tasks_running(), sorted([self.ids[1], self.ids[2]]))
        self.assertLessEqual(max(launched), 5.0)
        self.assertLessEqual(self.now[0] - began, x86_lane.TEND_SECONDS)

    def test_a_receipt_another_step_collected_is_refilled_at_once(self):
        self.two_running()
        self.finish_task(2)
        x86_lane.drain(self.folder, NAME, route=self.route(), harvest=True)    # as others() does: launches nothing
        self.assertEqual(self.tasks_running(), [self.ids[1]])
        x86_lane.tend(lambda: self.now[0])      # No unit is due: the drop in flight is what asks.
        self.assertEqual(self.tasks_running(), sorted([self.ids[1], self.ids[3]]))

    def test_a_drain_for_any_other_reason_ends_the_tending(self):
        self.two_running()
        self.finish_task(2)
        x86_lane.drain(self.folder, NAME, route=self.route())      # stop, preemption, a changed build
        self.pace()
        self.assertEqual(self.tasks_running(), [self.ids[1]])

    def test_a_changed_or_ended_request_is_not_tended(self):
        for after in (None, dict(status="running", build="another")):
            with self.subTest(after=after):
                x86_lane.TEND.clear()
                self.job = dict(status="running")
                self.step()
                started = len(self.sim.started)
                for unit in self.sim.running():
                    self.sim.finish(unit)
                self.job = after
                self.pace()
                self.assertEqual(len(self.sim.started), started)
                self.assertEqual(x86_lane.TEND, {})

    def test_an_error_while_tending_drops_the_request_and_leaves_its_units(self):
        self.two_running()
        self.finish_task(2)
        with patch.object(x86_lane, "step", side_effect=RuntimeError("boom")), \
                patch.object(x86_lane, "deferred") as said:
            self.pace()
        self.assertEqual(said.call_args[0][0], "tend " + self.folder)
        self.assertEqual(x86_lane.TEND, {})
        self.assertEqual(len(x86_lane.inflight()), 2)

    def test_the_pass_ends_at_the_bound_while_units_still_run(self):
        self.two_running()
        began = self.now[0]
        self.pace()
        self.assertLessEqual(self.now[0] - began, x86_lane.TEND_SECONDS)
        self.assertEqual(x86_lane.TEND, {})
        self.assertEqual(self.tasks_running(), sorted([self.ids[1], self.ids[2]]))


class Record(backfill.Both):
    def test_only_a_running_unstopped_unpaused_attempt_has_a_record(self):
        key = self.primary()
        self.tick()
        folder = key + "-1"
        self.assertEqual(x86_lane.record(folder)["id"], key)
        self.assertIsNone(x86_lane.record(key + "-2"))
        self.assertIsNone(x86_lane.record("req-1"))
        spool.save(dict(spool.get(key), paused=True))
        self.assertIsNone(x86_lane.record(folder))
        spool.save(dict(spool.get(key), paused=False))
        (spool.path(key) / "stop").write_text("stop")
        self.assertIsNone(x86_lane.record(folder))


if __name__ == "__main__":
    unittest.main()

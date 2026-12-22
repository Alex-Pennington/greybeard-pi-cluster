"""Offline tests for operator priorities (Alex, 2026-12-22): the order primaries run in, the file that holds
it, and the soak priority edit that must not move a soak's place or approve a halted entry again."""
import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import general_job as job
import priorities
import spool

A, B = "mars-suite/a", "mars-suite/b"


class Base(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.pool = Path(scratch.name)
        (self.pool / "requests").mkdir()
        for setting in (patch.object(spool, "POOL", self.pool),
                        patch.object(job, "REGISTRY", {A: "a" * 64, B: "b" * 64})):
            setting.start()
            self.addCleanup(setting.stop)
        self.serial = 0

    def request(self, workload, status="queued", **more):
        self.serial += 1
        ident = "%019d-000000000000" % self.serial
        (self.pool / "requests" / ident).mkdir()
        item = dict(id=ident, status=status, workload=workload, runner="general", lane=spool.ARM64,
                    created=float(self.serial), attempts=int(status != "queued"))
        item.update(more)
        spool.save(item)
        return ident

    def order(self):
        return [i["id"] for i in spool.primaries(spool.unfinished())]


class Order(Base):
    def test_with_nothing_set_the_order_is_the_fifo(self):
        ids = [self.request(B), self.request(A), self.request(B)]
        self.assertEqual(self.order(), ids)
        self.assertEqual(spool.next_job()["id"], ids[0])

    def test_a_lower_number_runs_first_and_equals_stay_fifo(self):
        first, other, second = self.request(B), self.request(A), self.request(B)
        priorities.set_primary(self.pool, B, 101, "cli")
        self.assertEqual(self.order(), [other, first, second])
        priorities.set_primary(self.pool, A, 101, "cli")
        self.assertEqual(self.order(), [first, other, second])
        priorities.set_primary(self.pool, B, 5, "cli")
        self.assertEqual(spool.next_job()["id"], first)

    def test_non_general_requests_hold_the_default(self):
        control = self.request(spool.SYNTHETIC, runner=None)
        general = self.request(A)
        self.assertEqual(self.order(), [control, general])
        priorities.set_primary(self.pool, A, 99, "cli")
        self.assertEqual(self.order(), [general, control])

    def test_a_primary_goes_before_a_soak_whatever_their_numbers(self):
        soak = self.request(A, soak=True, priority=0)
        primary = self.request(B)
        priorities.set_primary(self.pool, B, 999, "cli")
        self.assertEqual(spool.next_job()["id"], primary)
        self.assertNotEqual(soak, primary)

    def test_the_priority_follows_the_workload_through_a_requeue(self):
        old = self.request(B, status="interrupted", failure="reviewed build changed", manifest="b" * 64)
        self.request(A)
        priorities.set_primary(self.pool, B, 10, "cli")
        with patch.object(spool.general_job, "approved"), patch.object(
                spool, "enqueue", side_effect=lambda policy, **kw: dict(id=self.request(
                    kw["workload"], requeued_from=kw["requeued_from"]))):
            with contextlib.redirect_stdout(io.StringIO()):
                fresh = spool.requeue("policy", spool.get(old))
        self.assertEqual(spool.next_job()["id"], fresh)

    def test_a_bad_file_means_defaults_and_never_a_stopped_lane(self):
        ids = [self.request(B), self.request(A)]
        path = self.pool / priorities.FILE
        for text in ("not json", "[1]", '{"priorities": 3}', '{"priorities": {"%s": "1"}}' % A,
                     '{"priorities": {"%s": true}}' % A, '{"priorities": {"%s": -1}}' % A,
                     '{"priorities": {"%s": 1.0}}' % A, "[" * 30000, " " * (priorities.MAX_BYTES + 1)):
            path.write_text(text)
            self.assertEqual(self.order(), ids, text[:40])
        path.unlink()
        (self.pool / "real").write_text(json.dumps(dict(priorities={A: 1})))
        path.symlink_to(self.pool / "real")
        self.assertEqual(self.order(), ids)
        path.unlink()
        path.mkdir()
        self.assertEqual(self.order(), ids)

    def test_one_bad_entry_leaves_the_others_in_force(self):
        first, second = self.request(B), self.request(A)
        (self.pool / priorities.FILE).write_text(json.dumps(dict(priorities={A: 1, B: "x"})))
        self.assertEqual(self.order(), [second, first])


class Changes(Base):
    def log(self):
        path = self.pool / priorities.LOG
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def test_a_change_is_logged_with_old_and_new_and_the_default_is_not_stored(self):
        self.assertEqual(priorities.set_primary(self.pool, A, 7, "web")["previous"], 100)
        self.assertEqual(priorities.table(self.pool), {A: 7})
        priorities.set_primary(self.pool, A, 7, "web")          # no change, no line
        priorities.set_primary(self.pool, A, priorities.DEFAULT, "cli")
        self.assertEqual(priorities.table(self.pool), {})
        self.assertEqual([(l["workload"], l["old"], l["new"], l["via"]) for l in self.log()],
                         [(A, 100, 7, "web"), (A, 7, 100, "cli")])
        self.assertTrue(all(type(l["utc"]) is float for l in self.log()))

    def test_refusals_write_nothing(self):
        for workload, value in ((("mars-suite/unknown"), 1), (None, 1), (["x"], 1), (A, -1), (A, 1000),
                                (A, "1"), (A, True), (A, 1.5), (A, None)):
            with self.assertRaises(priorities.Refused):
                priorities.set_primary(self.pool, workload, value, "cli")
        self.assertFalse((self.pool / priorities.FILE).exists())
        (self.pool / priorities.FILE).write_text("{broken")
        with self.assertRaisesRegex(priorities.Refused, "malformed"):
            priorities.set_primary(self.pool, A, 1, "cli")
        self.assertEqual((self.pool / priorities.FILE).read_text(), "{broken")
        self.assertEqual(self.log(), [])

    def test_the_cli_lists_and_sets(self):
        self.request(B)
        self.request(A)
        with contextlib.redirect_stdout(io.StringIO()) as out:
            priorities.main([A, "3"])
            priorities.main([])
        listed = json.loads(out.getvalue().splitlines()[-1])
        self.assertEqual([(r["workload"], r["priority"]) for r in listed["primaries"]], [(A, 3), (B, 100)])
        with self.assertRaisesRegex(SystemExit, "not registered"):
            priorities.main(["mars-suite/unknown", "3"])


class Soaks(Base):
    def setUp(self):
        super().setUp()
        self.entries = [dict(workload=A, manifest="a" * 64, priority=1, issue=4, stop="until-removed", note="keep"),
                        dict(workload=B, manifest="b" * 64, priority=2, issue=5, stop=dict(passes=3))]
        self.write(x86_backfill=False)

    def write(self, **top):
        (self.pool / "soaks.json").write_text(json.dumps(dict(soaks=self.entries, **top)))

    def read(self):
        return json.loads((self.pool / "soaks.json").read_text())

    def test_only_the_priority_changes_and_the_identity_does_not(self):
        before = [spool.nomination(e) for e in self.entries]
        priorities.set_soak(self.pool, A, 50, "web")
        data = self.read()
        self.assertEqual(data["x86_backfill"], False)
        self.assertEqual(data["soaks"][1], self.entries[1])
        self.assertEqual(data["soaks"][0], dict(self.entries[0], priority=50, nomination_priority=1))
        self.assertEqual([spool.nomination(e) for e in data["soaks"]], before)
        priorities.set_soak(self.pool, A, 60, "web")
        self.assertEqual(self.read()["soaks"][0]["nomination_priority"], 1)
        priorities.set_soak(self.pool, A, 1, "web")             # back to the approved value: as it was
        self.assertEqual(self.read()["soaks"][0], self.entries[0])

    def test_an_entry_that_has_run_keeps_its_turn_and_a_new_one_takes_the_new_number(self):
        ran, fresh = (spool.nomination(e) for e in self.entries)
        jobs = [dict(soak=True, nomination=ran, created=5.0)]
        priorities.set_soak(self.pool, A, 0, "cli")
        priorities.set_soak(self.pool, B, 9, "cli")
        rows = [(i, "arm64", dict(nomination=spool.nomination(e), priority=e["priority"]))
                for i, e in enumerate(self.read()["soaks"])]
        order = [index for index, _, _ in spool.soak_rank(rows, jobs)["arm64"]]
        self.assertEqual(order, [1, 0])     # the entry with no pass goes first; the one that ran waits its turn

    def test_a_soak_workload_with_no_entry_or_a_bad_file_is_refused(self):
        with patch.object(job, "REGISTRY", {A: "a" * 64, B: "b" * 64, "mars-suite/c": "c" * 64}):
            with self.assertRaisesRegex(priorities.Refused, "no soak entry"):
                priorities.set_soak(self.pool, "mars-suite/c", 1, "cli")
        (self.pool / "soaks.json").write_text("{broken")
        with self.assertRaisesRegex(priorities.Refused, "soaks.json"):
            priorities.set_soak(self.pool, A, 1, "cli")


class PiLane(Base):
    """One Pi primary at a time: a priority change takes effect at the next wave, and the request left
    behind keeps its attempt and clears its boards' cache."""

    def test_the_one_put_behind_is_paused_and_charged_nothing(self):
        behind = self.request(B, status="running", attempts=1)
        ahead = self.request(A)
        priorities.set_primary(self.pool, A, 1, "cli")
        with patch.object(spool.general_job, "pause") as pause, patch.object(spool, "advance") as advance, \
                patch.object(spool, "recover_requeues"):
            spool.consume("policy", {}, None, None, lane=spool.ARM64)
        self.assertEqual(advance.call_args.args[4]["id"], ahead)
        pause.assert_called_once_with(behind + "-1", B)
        self.assertEqual(spool.get(behind)["attempts"], 1)
        self.assertEqual(spool.get(behind)["status"], "running")

    def test_with_nothing_set_nothing_is_paused(self):
        self.request(B, status="running", attempts=1)
        self.request(A)
        with patch.object(spool.general_job, "pause") as pause, patch.object(spool, "advance"), \
                patch.object(spool, "recover_requeues"):
            spool.consume("policy", {}, None, None, lane=spool.ARM64)
        pause.assert_not_called()


class SubmissionWarnings(unittest.TestCase):
    """`general_job.py check` warns; loading a job file does not apply these rules."""

    def warned(self, seconds, readme):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        path = Path(scratch.name) / "job.yaml"
        path.write_text("verifier: {memory_mib: 256}\n")
        if readme is not None:
            (path.parent / "README.md").write_text(readme)
        spec = dict(tasks=[dict(id="a", resources={}), dict(id="b", resources=dict(timeout_seconds=seconds))],
                    resources=dict.fromkeys(job.LIMITS, 60))
        return job.warnings(path, spec)

    def test_a_task_over_an_hour_is_warned_about(self):
        good = "Measured peak RSS 212 MiB, GNU time."
        self.assertEqual(self.warned(3600, good), [])
        (line,) = self.warned(3601, good)
        self.assertIn("1 of 2 tasks", line)

    def test_a_missing_measurement_is_warned_about(self):
        for readme in (None, "Peak RAM 160 MiB cap.", "Measure CPU and peak RSS."):
            (line,) = self.warned(60, readme)
            self.assertIn("memory measurement", line, readme)
        self.assertEqual(self.warned(60, "Local x86 pilot used 11 MiB receiver RSS."), [])


if __name__ == "__main__":
    unittest.main()

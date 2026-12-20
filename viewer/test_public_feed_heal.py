"""The producer leaves out rows the contract cannot carry, and heals around a job it cannot carry.

All data is synthetic. Each case runs through version 3 and version 4.
"""
import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import public_feed as feed
import test_public_feed_v2 as v2
import test_public_feed_v3 as v3
import test_public_feed_v4 as v4

NOW = v2.NOW
PROJECTIONS = (("v3", lambda data, dropped: feed.project_v3(data, NOW, lambda: True, dropped)),
               ("v4", lambda data, dropped: feed.project_v4(data, NOW, lambda: True, dropped)),
               ("v5", lambda data, dropped: feed.project_v5(data, NOW, lambda: True, dropped)))


def failed_general(**over):
    """A general request that failed before dispatch: total 0, no finished stamp."""
    return v3.general_row(status="failed", total=0, completed=0, finished=None, soak=False,
                          soak_info=None, issue=None, started=NOW - 900, **over)


def unstarted_failed(**over):
    """A general request that failed before it started: no start, a finish, work counted."""
    row = dict(status="failed", total=4, completed=0, started=None, finished=NOW - 600,
               soak=False, soak_info=None, issue=None)
    return v3.general_row(**dict(row, **over))


def ledger(*rows, current=None, queue=None):
    """A viewer snapshot: the replay completed at the end; `rows` follow the current request."""
    data = v3.general_viewer()
    data["recent"] = [data["recent"][0], *rows, data["recent"][1]]
    if current is not None:
        data["job"] = dict(current, wave=None, assigned=0, received=0, rejected=0, outcome=None,
                           waveforms=None, records=None)
        data["recent"][0] = current
        data["waves"] = []
    data["queue"] = queue or dict(queued=0, running=1, completed=5, failed=len(rows))
    return data


def broken_ledgers():
    """Ledgers whose rows (total 0, no start, no verified count, unknown kind) the contract cannot carry."""
    replay = dict(issue=5, title=v2.TITLE5, status="completed", started=v2.OLD, finished=v2.OLD + 190,
                  completed=8, total=8, unit="cases", soak=False)
    rows = (failed_general(), dict(replay, started=None), dict(replay, completed=None),
            dict(replay, issue=99, unit="widgets"))
    queue = dict(queued=0, running=1, completed=5, failed=len(rows))
    yield ledger(*rows, queue=queue)
    yield ledger(*rows, current=failed_general(), queue=dict(queue, running=0))
    yield ledger(*rows, current=v3.general_row(total=0, completed=0), queue=queue)


def invariants(test, doc, data):
    test.assertEqual(doc["recent"][0], {k: doc["job"][k] for k in feed.V3_ROW})  # recent[0] is the job
    for state in feed.QUEUE:  # no status more often than the queue counts it
        test.assertLessEqual(sum(r["status"] == state for r in doc["recent"]), doc["queue"][state])
    feed.recent_within_counts(doc, doc["queue"])
    feed.decode_any(v2.body_of(doc), NOW)  # the producer's own receiver rules accept it


class Healing(unittest.TestCase):
    def test_a_total_zero_failed_general_row_is_left_out(self):
        for _, project in PROJECTIONS:
            data = ledger(failed_general())
            dropped = []
            doc = project(data, dropped)
            self.assertEqual(len(doc["recent"]), 2)  # the running soak and the replay
            self.assertEqual(doc["job"]["kind"], "general")
            self.assertEqual(doc["queue"], data["queue"])  # the counts are the ledger's, unchanged
            self.assertEqual(dropped, [dict(rule="total", index=1, status="failed", kind="general")])
            invariants(self, doc, data)

    def test_a_failed_general_row_that_never_started_is_carried(self):
        for _, project in PROJECTIONS:
            row = unstarted_failed()
            data = ledger(row, queue=dict(queued=0, running=1, completed=5, failed=1))
            dropped = []
            doc = project(data, dropped)
            self.assertEqual(dropped, [])
            self.assertEqual(len(doc["recent"]), 3)
            carried = doc["recent"][1]
            self.assertEqual((carried["status"], carried["kind"], carried["started"]), ("failed", "general", None))
            self.assertEqual(carried["finished"], feed.stamp_of(NOW - 600))  # not clamped or invented
            invariants(self, doc, data)

    def test_a_row_that_never_started_is_carried_only_when_failed(self):
        for status in ("completed", "running", "queued"):
            row = unstarted_failed(status=status, completed=4 if status == "completed" else 0)
            for _, project in PROJECTIONS:
                data = ledger(row, queue=dict(queued=1, running=1, completed=5, failed=1))
                dropped = []
                doc = project(data, dropped)
                self.assertEqual(len(doc["recent"]), 2, status)
                self.assertEqual([(d["rule"], d["index"]) for d in dropped], [("identity", 1)], status)

    def test_a_failed_row_still_needs_a_finish_inside_the_snapshot(self):
        for finished in (NOW + 60,):
            data = ledger(unstarted_failed(finished=finished), queue=dict(queued=0, running=1, completed=5, failed=1))
            for _, project in PROJECTIONS:
                dropped = []
                project(data, dropped)
                self.assertEqual([d["rule"] for d in dropped], ["identity"])

    def test_rows_the_contract_cannot_carry_are_each_left_out_by_rule(self):
        replay = dict(issue=5, title=v2.TITLE5, status="completed", started=v2.OLD, finished=v2.OLD + 190,
                      completed=8, total=8, unit="cases", soak=False)
        bad = {
            "total": failed_general(),
            "identity": dict(replay, started=None),  # finished with no start
            "verified": dict(replay, completed=None),
            "kind": dict(replay, issue=99, unit="widgets"),
            "status": dict(replay, status="weird"),
            "completed": dict(replay, completed=7),  # completed but not all verified
            "projection": dict(replay, title=None),
        }
        for _, project in PROJECTIONS:
            for rule, row in bad.items():
                data = ledger(row, queue=dict(queued=1, running=1, completed=5, failed=2))
                dropped = []
                doc = project(data, dropped)
                self.assertEqual(len(doc["recent"]), 2, rule)
                self.assertEqual([d["index"] for d in dropped], [1], rule)
                invariants(self, doc, data)
                self.assertNotIn(json.dumps(row.get("title")), json.dumps(dropped))

    def test_no_row_data_reaches_the_drop_notes(self):
        row = failed_general(title="PRIVATE-TITLE")
        dropped = []
        feed.project_v3(ledger(row), NOW, lambda: True, dropped)
        self.assertNotIn("PRIVATE", json.dumps(dropped))
        self.assertEqual(set(dropped[0]), {"rule", "index", "status", "kind"})

    def test_a_current_job_with_total_zero_falls_back_to_the_newest_carriable_row(self):
        current = failed_general()
        data = ledger(current=current, queue=dict(queued=0, running=0, completed=5, failed=1))
        for _, project in PROJECTIONS:
            dropped = []
            doc = project(data, dropped)
            self.assertEqual(doc["job"]["kind"], "replay")
            self.assertEqual(doc["dispatch"], "idle")
            self.assertEqual(doc["queue"], data["queue"])  # a finished request still counts
            self.assertEqual(doc["waves"], [])
            self.assertEqual([(d["rule"], d["index"]) for d in dropped], [("total", 0)])
            invariants(self, doc, data)

    def test_a_current_running_job_that_cannot_be_carried_stops_counting_as_running(self):
        current = v3.general_row(total=0, completed=0)  # a running request whose registry read 0
        data = ledger(current=current, queue=dict(queued=0, running=1, completed=5, failed=0))
        for _, project in PROJECTIONS:
            doc = project(data, [])
            self.assertEqual(doc["job"]["kind"], "replay")
            self.assertEqual((doc["queue"]["running"], doc["queue"]["completed"]), (0, 5))
            self.assertEqual(doc["dispatch"], "idle")
            invariants(self, doc, data)

    def test_a_job_detail_the_contract_rejects_falls_back_to_its_own_row(self):
        data = v3.general_viewer()
        data["job"]["assigned"] = 5000  # more boards than the fleet has
        for _, project in PROJECTIONS:
            doc = project(data, [])
            self.assertEqual(doc["job"]["kind"], "general")  # the same request, without live detail
            self.assertEqual(doc["job"]["assigned"], 0)
            invariants(self, doc, data)

    def test_surplus_rows_beyond_the_queue_counts_are_trimmed(self):
        data = ledger(queue=dict(queued=0, running=1, completed=1, failed=0))
        data["recent"].append(dict(data["recent"][-1]))
        for _, project in PROJECTIONS:
            doc = project(data, [])
            self.assertEqual([r["status"] for r in doc["recent"]], ["running", "completed"])
            invariants(self, doc, data)

    def test_a_finished_time_outside_its_bounds_is_clamped_and_nothing_else(self):
        row = dict(v3.general_row(status="failed", soak=False, soak_info=None, issue=None, completed=3,
                                  total=9, started=NOW - 500, finished=NOW - 900))
        for _, project in PROJECTIONS:
            doc = project(ledger(row), [])
            shown = doc["recent"][1]
            self.assertEqual((shown["started"], shown["finished"]), (shown["started"], shown["started"]))
            self.assertEqual((shown["verified"], shown["total"]), (3, 9))

    def test_a_snapshot_a_row_cannot_fix_is_refused_and_names_its_check(self):
        for name, project in PROJECTIONS:
            data = ledger()
            data["fleet"]["expected"] = 0
            with self.assertRaises(feed.Refused) as caught:
                project(data, [])
            self.assertTrue(caught.exception.check.startswith("check_fleet"), caught.exception.check)
            self.assertNotIn("PRIVATE", caught.exception.check)
        data = ledger()
        data["queue"]["running"] = -1
        with self.assertRaises(feed.Refused) as caught:
            feed.project_v3(data, NOW, lambda: True, [])
        self.assertTrue(caught.exception.check.startswith("check_queue"))

    def test_the_queue_is_never_edited_when_nothing_was_left_out(self):
        data = v3.general_viewer()
        self.assertEqual(feed.project_v3(data, NOW, lambda: True, [])["queue"], data["queue"])
        self.assertEqual(feed.project_v3(data, NOW, lambda: True), v3.make(v3.general_viewer()))


class Journal(unittest.TestCase):
    def lines(self, folder, dropped, now):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            feed.log_dropped(dropped, folder, 3, now)
        return err.getvalue().splitlines()

    def test_one_line_per_group_once_an_hour(self):
        dropped = [dict(rule="total", index=1, status="failed", kind="general"),
                   dict(rule="total", index=4, status="failed", kind="general"),
                   dict(rule="identity", index=2, status="completed", kind="replay")]
        with tempfile.TemporaryDirectory() as folder:
            first = self.lines(folder, dropped, 1_000_000)
            self.assertEqual(len(first), 2)
            self.assertIn("rule=total status=failed kind=general count=2 index=1,4", first[1])
            self.assertEqual(self.lines(folder, dropped, 1_000_000 + 60), [])
            self.assertEqual(self.lines(folder, dropped, 1_000_000 + feed.DROP_LOG_EVERY), first)
            # a different group is not silenced by another's quiet period
            more = dropped + [dict(rule="kind", index=3, status="queued", kind="unknown")]
            self.assertEqual(len(self.lines(folder, more, 1_000_000 + feed.DROP_LOG_EVERY + 5)), 1)

    def test_main_logs_the_refusing_check_and_not_data(self):
        err = io.StringIO()
        refused = feed.Refused("Invalid Cluster watch snapshot")
        refused.check = "check_fleet:80"
        argv = ["public_feed.py", "--version", "3"]
        from unittest.mock import patch
        with patch.object(sys, "argv", argv), patch.object(feed, "export", side_effect=refused), \
                contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as stopped:
            feed.main()
        self.assertIn("check=check_fleet:80", err.getvalue())
        self.assertIn("Cluster watch export unavailable", str(stopped.exception))


if __name__ == "__main__":
    unittest.main()

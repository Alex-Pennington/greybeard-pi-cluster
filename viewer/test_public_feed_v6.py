"""Schema version 6 (the interrupted status) producer and validator tests. All data is synthetic.

The contract is greybeard-marscomap docs/cluster-feed.md at 3f9de20 (branch feat/cluster-watch-v6).
The site's receiver is checked against these bodies in test_feed_contract.py once it carries v6.
"""
import copy
import json
from pathlib import Path
import sys
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import public_feed as feed
import test_public_feed_v2 as v2
import test_public_feed_v3 as v3
import test_public_feed_v4 as v4
import test_public_feed_v5 as v5

NOW = v2.NOW
FIXTURE = HERE / "public-v6.json.example"
body_of = v2.body_of
STOP = NOW - 900


def stopped(**over):
    """A general request a code change cut short: terminal, finished at the stop time, no soak."""
    row = v3.general_row(status="interrupted", started=NOW - 1800, finished=STOP, completed=40,
                         soak=False, soak_info=None, issue=7)
    row.update(over)
    return row


def viewer(job=None, queue=None, rows=()):
    """A viewer snapshot with nothing open. `job` is current; the replay completed before it."""
    data = v5.viewer(v5.raw())
    job = stopped() if job is None else job
    data["job"] = dict(job, wave=None, assigned=0, received=0, rejected=0, outcome=None,
                       waveforms=None, records=None)
    data["waves"] = []
    data["recent"] = [job, *rows, data["recent"][1]]
    data["queue"] = queue or dict(queued=0, running=0, completed=5, failed=0, interrupted=1 + len(rows))
    data["general"] = dict(data["queue"])
    data["yielded"] = 0
    return data


def make(data=None, dropped=None, running=True):
    return feed.project_v6(data or viewer(), NOW, lambda: running, dropped)


def make5(data, dropped=None):
    return feed.project_v5(data, NOW, lambda: True, dropped)


def sample():
    return json.loads(FIXTURE.read_text())


def put(doc, path, value):
    target = doc
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    return doc


class Projection(unittest.TestCase):
    def test_fixture_is_the_projection_and_validates(self):
        doc = make()
        self.assertEqual(doc, sample())
        self.assertEqual(feed.decode_any(FIXTURE.read_bytes(), NOW), doc)
        self.assertEqual(doc["version"], 6)
        self.assertEqual((doc["job"]["status"], doc["dispatch"]), ("interrupted", "idle"))
        self.assertEqual(doc["queue"], dict(running=0, queued=0, completed=5, failed=0, interrupted=1))
        self.assertEqual(doc["job"]["finished"], feed.stamp_of(STOP))
        self.assertEqual(doc["recent"][0], {k: doc["job"][k] for k in doc["recent"][0]})

    def test_an_interrupted_job_is_never_counted_as_failed(self):
        doc = make()
        self.assertEqual(doc["queue"]["failed"], 0)
        self.assertEqual(doc["throughput"]["failed"], v5.FAILED)  # the ledger's own count, untouched

    def test_a_running_job_is_current_beside_interrupted_rows(self):
        data = v3.general_viewer(soak=False)
        data["queue"] = dict(queued=0, running=1, completed=5, failed=0, interrupted=1)
        data["general"] = dict(data["queue"])
        data["recent"].insert(1, stopped())
        data["throughput"] = v5.raw()
        data["x86"] = v4.MUNIN_READY
        doc = make(data)
        self.assertEqual((doc["job"]["status"], doc["dispatch"]), ("running", "active"))
        self.assertEqual([r["status"] for r in doc["recent"]], ["running", "interrupted", "completed"])
        feed.validate_v6(doc, NOW)

    def test_an_interrupted_row_before_dispatch_has_no_start_and_a_stop_time(self):
        data = viewer(rows=[stopped(started=None, completed=0)])
        doc = make(data)
        self.assertEqual(doc["recent"][1]["started"], None)
        self.assertEqual(doc["recent"][1]["finished"], feed.stamp_of(STOP))

    def test_a_row_without_a_stop_time_is_left_out_not_repaired(self):
        dropped = []
        doc = make(viewer(rows=[stopped(finished=None)]), dropped,)
        self.assertEqual([r["status"] for r in doc["recent"]], ["interrupted", "completed"])
        self.assertEqual([(d["rule"], d["status"]) for d in dropped], [("stopped", "interrupted")])

    def test_an_interrupted_soak_pass_is_carried_with_yielded_false(self):
        row = stopped(soak=True, soak_info=v3.soak_info(yielded=True))   # it was yielding when it was stopped
        doc = make(viewer(rows=[row]))
        self.assertEqual(len(doc["recent"]), 3)
        self.assertEqual(doc["recent"][1]["soak"]["yielded"], False)

    def test_the_x86_and_throughput_blocks_are_version_5s(self):
        data = viewer()
        v5doc = make5(data)
        doc = make(data)
        for key in ("fleet", "x86", "throughput", "waves"):
            self.assertEqual(doc[key], v5doc[key])


class Version5Unchanged(unittest.TestCase):
    """The live v5 output stays valid when the ledger holds interrupted requests."""

    def test_a_v5_body_is_still_a_valid_v5_body(self):
        body = v5.FIXTURE.read_bytes()
        self.assertEqual(feed.decode_any(body, NOW)["version"], 5)
        self.assertEqual(feed.decode_v5(body, NOW)["version"], 5)

    def test_every_earlier_fixture_still_validates(self):
        for number, name in enumerate(("public-v1.json.example", "public-v2.json.example",
                                       "public-v3.json.example", "public-v4.json.example"), 1):
            with self.subTest(version=number):
                feed.decode_any((HERE / name).read_bytes(), NOW)

    def test_v5_omits_an_interrupted_row_and_counts_nothing_for_it(self):
        data = viewer(rows=[stopped(), stopped(started=None)])
        data["queue"] = dict(queued=0, running=0, completed=5, failed=0, interrupted=3)
        dropped = []
        doc = make5(data, dropped)
        feed.validate_v5(doc, NOW)
        self.assertEqual(doc["version"], 5)
        self.assertEqual(set(doc["queue"]), {"running", "queued", "completed", "failed"})
        self.assertNotIn("interrupted", json.dumps(doc))
        self.assertEqual(doc["queue"]["failed"], 0)             # not counted as failed
        self.assertTrue(all(r["status"] != "interrupted" for r in doc["recent"]))
        self.assertEqual(doc["throughput"]["checked"], v5.CHECKED)   # throughput still counts the work
        self.assertTrue(dropped and all(d["status"] == "unknown" for d in dropped))

    def test_v5_of_a_ledger_with_a_running_job_ignores_interrupted_rows(self):
        data = v3.general_viewer(soak=False)
        data["queue"] = dict(queued=0, running=1, completed=5, failed=0, interrupted=1)
        data["recent"].insert(1, stopped())
        data["throughput"], data["x86"] = v5.raw(), v4.MUNIN_READY
        doc = make5(data)
        self.assertEqual([r["status"] for r in doc["recent"]], ["running", "completed"])
        self.assertEqual(doc["dispatch"], "active")

    def test_a_version_5_body_may_not_carry_interrupted(self):
        for change in (lambda d: d["queue"].update(interrupted=0),
                       lambda d: d["recent"][0].update(status="interrupted", finished="2025-12-31T23:59:00Z")):
            doc = v5.sample()
            change(doc)
            with self.assertRaises(ValueError):
                feed.decode_v5(body_of(doc), NOW)

    def test_the_state_in_force_returns_to_version_5(self):
        make()
        self.assertEqual(feed.states(), feed.QUEUE)
        doc = sample()
        with self.assertRaises(ValueError):
            feed.decode_v5(body_of(doc), NOW)

    def test_a_version_5_body_relabelled_version_6_needs_the_new_key(self):
        doc = v5.sample()
        doc["version"] = 6
        with self.assertRaises(ValueError):
            feed.decode_v6(body_of(doc), NOW)
        doc["queue"]["interrupted"] = 0
        self.assertEqual(feed.decode_v6(body_of(doc), NOW)["version"], 6)


class Validator(unittest.TestCase):
    def refused(self, change, note=""):
        doc = sample()
        change(doc)
        with self.assertRaises(ValueError, msg=note):
            feed.decode_v6(body_of(doc), NOW)

    def accepted(self, change):
        doc = sample()
        change(doc)
        return feed.decode_v6(body_of(doc), NOW)

    def test_the_fixture_is_valid(self):
        self.assertEqual(feed.decode_v6(FIXTURE.read_bytes(), NOW)["version"], 6)

    def test_queue_interrupted_is_required_exact_and_bounded(self):
        self.refused(lambda d: d["queue"].pop("interrupted"))
        self.refused(lambda d: d["queue"].update(extra=0))
        for bad in (-1, 100001, True, 1.0, "1"):
            self.refused(lambda d, bad=bad: d["queue"].update(interrupted=bad), repr(bad))
        self.accepted(lambda d: d["queue"].update(interrupted=100000))
        self.accepted(lambda d: d["queue"].update(interrupted=1))

    def test_interrupted_is_counted_in_every_sum(self):
        # recent holds no more than the queue's total, and no status more often than its count.
        self.refused(lambda d: d["queue"].update(interrupted=0), "interrupted row beyond its count")
        self.refused(lambda d: d["queue"].update(interrupted=0, completed=1), "recent rows outnumber the queue")
        self.accepted(lambda d: d["queue"].update(interrupted=7, completed=9))

    def test_finished_is_required_on_an_interrupted_row_and_started_may_be_null(self):
        def second(doc):
            doc["recent"][1] = dict(doc["recent"][0], title=doc["recent"][1]["title"], issue=5)
            doc["queue"].update(interrupted=2, completed=4)
            return doc["recent"][1]

        def both(doc, **change):
            for row in (doc["job"], doc["recent"][0]):
                row.update(change)

        self.refused(lambda d: both(d, finished=None), "finished null")
        self.accepted(lambda d: both(d, started=None))
        self.refused(lambda d: both(d, started=None, finished=None), "no start and no stop")
        self.refused(lambda d: both(d, finished=feed.stamp_of(NOW - 7200)), "finished before started")
        self.refused(lambda d: both(d, finished=feed.stamp_of(NOW + 1)), "finished after utc")
        # The same rules on a recent row that is not the job.
        self.accepted(lambda d: second(d).update(started=None))
        self.refused(lambda d: second(d).update(finished=None))
        self.refused(lambda d: second(d).update(started=None, finished=None))
        self.refused(lambda d: second(d).update(finished=feed.stamp_of(NOW - 7200)))

    def test_a_row_that_is_not_interrupted_keeps_the_version_5_rules(self):
        self.refused(lambda d: d["recent"][1].update(started=None), "a completed row that never started")
        self.refused(lambda d: d["recent"][1].update(status="running"))
        self.refused(lambda d: d["recent"][1].update(status="halted"))
        self.accepted(lambda d: d["recent"][1].update(status="failed") or d["queue"].update(failed=1, completed=4))

    def test_soak_yielded_is_false_on_an_interrupted_row(self):
        def soaked(doc, yielded):
            for row in (doc["job"], doc["recent"][0]):
                row["soak"] = {"pass": 3, "stop": {"rule": "until-removed"}, "repeats": 7, "yielded": yielded}
        self.accepted(lambda d: soaked(d, False))
        self.refused(lambda d: soaked(d, True))

    def test_dispatch_may_be_idle_or_paused_never_active_beside_an_interrupted_job(self):
        self.accepted(lambda d: d.update(dispatch="idle"))
        self.accepted(lambda d: d.update(dispatch="paused"))
        self.refused(lambda d: d.update(dispatch="active"))
        self.refused(lambda d: d.update(dispatch="stopped"))

    def test_an_interrupted_job_holds_no_board_and_follows_the_failed_job_rules(self):
        self.refused(lambda d: d["job"].update(assigned=1))
        self.refused(lambda d: d["job"].update(received=1))
        self.refused(lambda d: d["job"].update(waveforms=0))     # general counts none
        self.refused(lambda d: d["job"].update(outcome={}))
        self.refused(lambda d: d["job"].update(verified=d["job"]["total"] + 1))
        self.accepted(lambda d: (d["job"].update(verified=0), d["recent"][0].update(verified=0)))
        self.accepted(lambda d: (d["job"].update(verified=d["job"]["total"]),
                                 d["recent"][0].update(verified=d["job"]["total"])))   # need not be short of total

    def test_recent_zero_is_the_job(self):
        self.refused(lambda d: d["recent"][0].update(title="Another job"))

    def test_the_version_key_and_the_cap(self):
        self.refused(lambda d: d.update(version=5))
        self.refused(lambda d: d.update(version=7))
        self.refused(lambda d: d.update(extra=1))
        self.refused(lambda d: d.pop("throughput"))
        self.assertLessEqual(len(FIXTURE.read_bytes()), feed.MAX_BYTES_V6)

    def test_worst_case_fits_the_cap(self):
        doc = sample()
        row = doc["recent"][0]
        doc["recent"] = [dict(row, title="A" * 80, status="interrupted") for _ in range(feed.MAX_RECENT)]
        doc["job"].update(title="A" * 80)
        doc["recent"][0] = {k: doc["job"][k] for k in row}
        doc["queue"].update(interrupted=100000, completed=100000, failed=100000, running=0, queued=0)
        body = body_of(doc)
        self.assertLessEqual(len(body), feed.MAX_BYTES_V6)
        feed.decode_v6(body, NOW)


class Publisher(unittest.TestCase):
    def test_version_6_has_its_own_file_and_publisher_state(self):
        import publish_feed as pub
        self.assertEqual(feed.FILES[6], "cluster-watch-v6.json")
        self.assertEqual(pub.STATES[6], "publish-state-v6.json")
        self.assertEqual(pub.STATES[5], "publish-state-v5.json")

    def test_the_cli_offers_version_6_and_the_installed_default_is_unchanged(self):
        self.assertIn("choices=(1, 2, 3, 4, 5, 6, 7), default=1", (HERE / "public_feed.py").read_text())

    def test_save_and_decode_round_trip_a_v6_file(self):
        import tempfile
        with tempfile.TemporaryDirectory(dir=HERE.parent / ".tmp") as folder:
            feed.save(FIXTURE.read_bytes(), folder, feed.FILES[6])
            self.assertEqual(feed.decode_any((Path(folder) / feed.FILES[6]).read_bytes(), NOW), sample())


if __name__ == "__main__":
    unittest.main()

"""A resumed general request (provision/stow.py) on the viewer and the public feed."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import public_feed
import server

WORKLOAD = "mars-suite/modem-110-short"


def put(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value))


class ResumedRequest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.pool = Path(scratch.name)
        (self.pool / "enrolled").mkdir()
        for setting in (patch.object(server.spool, "POOL", self.pool),
                        patch.object(server.manage, "state", return_value={}),
                        patch.object(server, "HERE", self.pool)):
            setting.start()
            self.addCleanup(setting.stop)
        server._unit_cache.clear()
        # A stopped primary: three verified receipts in one wave, stowed in place.
        self.stopped = f"{1:019d}-000000000000"
        put(self.pool / "requests" / self.stopped / "job", dict(
            id=self.stopped, workload=WORKLOAD, runner="general", attempts=1, status="failed",
            failure="operator stop", started=100, finished=200, stowed=3))
        old = self.pool / "jobs" / (self.stopped + "-1")
        keys = ["%032x" % i for i in range(3)]
        put(old / "wave-0000" / "plan", {"assignments": {"PRIVATE%d" % i: {"key": k} for i, k in enumerate(keys)}})
        put(old / "wave-0000" / "checked", dict(accepted=keys, verified=keys, failed={}, lost=[], refused=[],
                                                peaks={"temperature_c": 50}))
        for i, k in enumerate(keys):
            put(old / "wave-0000" / ("PRIVATE%d.zip" % i), "")
            (old / "accepted").mkdir(exist_ok=True)
            os.link(old / "wave-0000" / ("PRIVATE%d.zip" % i), old / "accepted" / (k + ".zip"))
        # The resumed primary: the three carried by hard link, then one fresh smoke receipt.
        self.resumed = f"{2:019d}-000000000000"
        put(self.pool / "requests" / self.resumed / "job", dict(
            id=self.resumed, workload=WORKLOAD, runner="general", attempts=1, status="running", started=300))
        new = self.pool / "jobs" / (self.resumed + "-1")
        (new / "accepted").mkdir(parents=True)
        for k in keys:
            os.link(old / "accepted" / (k + ".zip"), new / "accepted" / (k + ".zip"))
        put(new / "carried", dict(tasks={k: self.stopped for k in keys}, sources=[self.stopped], refused={}))
        smoke = "%032x" % 99
        put(new / "wave-0000" / "plan", {"assignments": {"PRIVATE9": {"key": smoke}}})
        put(new / "wave-0000" / "checked", dict(accepted=[smoke], verified=[smoke], failed={}, lost=[],
                                                refused=[], peaks={"temperature_c": 51}))
        put(new / "wave-0000" / "PRIVATE9.zip", "")
        os.link(new / "wave-0000" / "PRIVATE9.zip", new / "accepted" / (smoke + ".zip"))
        put(new / "progress", dict(completed=4, wave=1, assigned=0, total=274, carried=3))

    def test_carried_tasks_count_as_completed_from_the_start(self):
        data = server.snapshot()
        self.assertEqual((data["job"]["status"], data["job"]["completed"], data["job"]["total"]),
                         ("running", 4, 274))
        self.assertNotIn("PRIVATE", json.dumps(data))

    def test_throughput_counts_each_verified_receipt_once(self):
        data = server.snapshot()
        # Three verified in the stopped request's wave and one fresh smoke: carried links add nothing.
        self.assertEqual(sum(data["throughput"]["checked"]), 4)

    def test_public_feed_stays_valid(self):
        data = server.snapshot()
        for project, validate in ((public_feed.project_v3, public_feed.validate_v3),
                                  (public_feed.project_v4, public_feed.validate_v4),
                                  (public_feed.project_v5, public_feed.validate_v5)):
            with self.subTest(project.__name__):
                doc = project(data, data["generated_at"], lambda: True)
                validate(doc, data["generated_at"])
                self.assertNotIn("PRIVATE", json.dumps(doc))
                self.assertNotIn(self.stopped, json.dumps(doc))


    def interrupt(self, **drop):
        record = self.pool / "requests" / self.stopped / "job"
        item = json.loads(record.read_text())
        item.update(status="interrupted")
        for key in drop:
            item.pop(key, None)
        record.write_text(json.dumps(item))

    def test_an_interrupted_request_is_its_own_queue_count_and_not_failed(self):
        self.interrupt()
        data = server.snapshot()
        self.assertEqual((data["queue"]["interrupted"], data["queue"]["failed"]), (1, 0))
        self.assertEqual(data["general"]["interrupted"], 1)
        row = next(r for r in data["recent"] if r["status"] == "interrupted")
        self.assertEqual((row["finished"], row["started"]), (200, 100))

    def test_an_interrupted_request_without_a_stop_stamp_takes_the_record_time(self):
        self.interrupt(finished=None, started=None)
        row = next(r for r in server.snapshot()["recent"] if r["status"] == "interrupted")
        self.assertIsNotNone(row["finished"])
        self.assertIsNone(row["started"])

    def test_the_feeds_carry_it_in_version_6_and_omit_it_in_version_5(self):
        self.interrupt()
        data = server.snapshot()
        now = data["generated_at"]
        v6 = public_feed.project_v6(data, now, lambda: True)
        public_feed.validate_v6(v6, now)
        self.assertEqual(v6["queue"]["interrupted"], 1)
        self.assertEqual([r["status"] for r in v6["recent"]].count("interrupted"), 1)
        v5 = public_feed.project_v5(data, now, lambda: True)
        public_feed.validate_v5(v5, now)
        self.assertNotIn("interrupted", json.dumps(v5))
        self.assertEqual(v5["queue"]["failed"], 0)
        for body in (v5, v6):
            self.assertNotIn("PRIVATE", json.dumps(body))
        self.assertEqual(sum(v6["throughput"]["checked"]), sum(v5["throughput"]["checked"]))   # same work counted


if __name__ == "__main__":
    unittest.main()

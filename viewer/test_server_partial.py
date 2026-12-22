"""A general request that completed with failed tasks (provision/general_job.exhausted, 2026-12-22) on the viewer
and the feed. The viewer shows it completed with its failed count; the feed contract has no such state (a
completed row needs verified == total), so the feed leaves the row out as a row it cannot carry and counts it
completed, as it does for any finished row it cannot show."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import public_feed as feed
import server
from test_server_lanes import PI, X86, put


class Partial(unittest.TestCase):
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
        server._link_cache.clear()
        self.done = f"{1:019d}-000000000000"
        self.partial = f"{2:019d}-000000000000"
        put(self.pool / "requests" / self.done / "job", dict(
            id=self.done, workload=PI, runner="general", lane="arm64", attempts=1, status="completed",
            started=10, finished=20))
        put(self.pool / "requests" / self.done / "result", dict(workload=PI, tasks=3, accepted=3, missing=0))
        put(self.pool / "requests" / self.partial / "job", dict(
            id=self.partial, workload=X86, runner="general", lane="x86_64", attempts=1, status="completed",
            started=30, finished=40, failed_tasks=1))
        put(self.pool / "requests" / self.partial / "result", dict(
            workload=X86, tasks=62, accepted=61, missing=0,
            failed_tasks={"short/110A-2400L-2f-2ms-5hz/d1c1": ["InvalidEvidence", "bad_alloc"]}))

    def test_the_viewer_shows_it_completed_with_its_failed_count(self):
        data = server.snapshot()
        row = next(r for r in data["recent"] if r["title"] == X86)
        self.assertEqual((row["status"], row["completed"], row["total"], row["failed_tasks"]), ("completed", 61, 62, 1))
        self.assertEqual(data["queue"]["completed"], 2)
        link = next(r for r in server.runs_snapshot()["runs"] if r["workload"] == X86)["links"][-1]
        self.assertEqual(link["failure"], "completed with 1 failed task")

    def test_every_feed_version_still_validates_and_leaves_the_row_out(self):
        data = server.snapshot()
        now = data["generated_at"]
        for name in ("project_v3", "project_v4", "project_v5", "project_v6"):
            with self.subTest(version=name):
                doc = getattr(feed, name)(data, now, lambda: True)
                self.assertEqual(feed.decode_any(json.dumps(doc).encode(), now), doc)
                self.assertNotIn(X86, [r["title"] for r in doc["recent"]])
                self.assertEqual(doc["job"]["status"], "completed")
                self.assertEqual(doc["job"]["verified"], doc["job"]["total"])


if __name__ == "__main__":
    unittest.main()

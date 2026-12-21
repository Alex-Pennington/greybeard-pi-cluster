"""Two requests running at once, one per hardware class (provision/spool.py lanes), on the viewer and the feed."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import public_feed as feed
import server

PI = "mars-suite/modem-110-short"
X86 = "mars-suite/kg7hf-110a-x86"


def put(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value))


class TwoRunning(unittest.TestCase):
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
        self.pi = f"{1:019d}-000000000000"
        self.x86 = f"{2:019d}-000000000000"
        self.old = f"{0:019d}-000000000000"
        put(self.pool / "requests" / self.old / "job", dict(
            id=self.old, workload=PI, runner="general", lane="arm64", attempts=1, status="completed",
            started=10, finished=20))
        put(self.pool / "requests" / self.old / "result", dict(workload=PI, tasks=3, accepted=3, missing=0))
        for key, name, lane in ((self.pi, PI, "arm64"), (self.x86, X86, "x86_64")):
            put(self.pool / "requests" / key / "job", dict(
                id=key, workload=name, runner="general", lane=lane, attempts=1, status="running", started=300))
            put(self.pool / "jobs" / (key + "-1") / "progress", dict(completed=1, wave=1, assigned=0, total=3))

    def test_both_running_requests_are_counted_and_listed(self):
        data = server.snapshot()
        self.assertEqual(data["queue"]["running"], 2)
        self.assertEqual(sorted(r["lane"] for r in data["recent"] if r["status"] == "running"), ["arm64", "x86_64"])

    def test_the_shown_job_is_the_arm64_lanes_first_then_the_x86_lanes(self):
        self.assertEqual(server.snapshot()["job"]["lane"], "arm64")
        put(self.pool / "requests" / self.pi / "job", dict(
            id=self.pi, workload=PI, runner="general", lane="arm64", attempts=1, status="completed", started=300,
            finished=400))
        put(self.pool / "requests" / self.pi / "result", dict(workload=PI, tasks=3, accepted=3, missing=0))
        data = server.snapshot()
        self.assertEqual((data["job"]["lane"], data["job"]["status"]), ("x86_64", "running"))

    def test_the_feed_carries_two_running_in_every_version_that_shows_jobs(self):
        data = server.snapshot()
        now = data["generated_at"]
        for name in ("project_v3", "project_v4", "project_v5", "project_v6"):
            with self.subTest(version=name):
                doc = getattr(feed, name)(data, now, lambda: True)
                self.assertEqual(doc["queue"]["running"], 2)
                self.assertEqual(doc["job"]["status"], "running")
                self.assertEqual(doc["dispatch"], "active")
                self.assertEqual([r["status"] for r in doc["recent"]].count("running"), 2)
                self.assertEqual(doc["recent"][0]["title"], doc["job"]["title"])
                body = json.dumps(doc).encode()
                self.assertEqual(feed.decode_any(body, now), doc)

    def test_an_interrupted_row_beside_two_running_still_validates_in_v6(self):
        put(self.pool / "requests" / self.old / "job", dict(
            id=self.old, workload=PI, runner="general", lane="arm64", attempts=1, status="interrupted",
            failure="operator stop", started=10, finished=20))
        data = server.snapshot()
        doc = feed.project_v6(data, data["generated_at"], lambda: True)
        self.assertEqual((doc["queue"]["running"], doc["queue"]["interrupted"]), (2, 1))
        feed.validate_v6(doc, data["generated_at"])
        v5 = feed.project_v5(data, data["generated_at"], lambda: True)
        self.assertEqual(v5["queue"]["running"], 2)


if __name__ == "__main__":
    unittest.main()

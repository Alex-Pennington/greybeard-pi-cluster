"""`./fleet status` reports the public feed's last-sent age and a stale flag. Synthetic files only."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import fleet_status

NOW = 1_800_000_000


class FeedReport(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.path = Path(scratch.name) / "publish-state-v6.json.sent"

    def put(self, **data):
        self.path.write_text(json.dumps(data))

    def test_fresh_feed_shows_its_age(self):
        self.put(seq=7, time=NOW - 90, since=NOW - 9999)
        report = fleet_status.feed(self.path, NOW)
        self.assertEqual((report["state"], report["age_s"], report["stale"], report["last_seq"]), ("fresh", 90, False, 7))

    def test_a_feed_older_than_three_intervals_is_flagged_stale(self):
        self.put(seq=7, time=NOW - 181)
        report = fleet_status.feed(self.path, NOW)
        self.assertEqual((report["state"], report["stale"], report["limit_s"]), ("STALE", True, 180))
        self.put(seq=7, time=NOW - 180)
        self.assertFalse(fleet_status.feed(self.path, NOW)["stale"])

    def test_never_sent_counts_from_first_look(self):
        self.put(since=NOW - 400)
        report = fleet_status.feed(self.path, NOW)
        self.assertEqual((report["state"], report["last_sent"], report["age_s"]), ("STALE", None, 400))

    def test_no_record_and_a_corrupt_record_never_raise(self):
        self.assertEqual(fleet_status.feed(self.path, NOW), {"state": "no publisher record"})
        self.path.write_text("{broken")
        self.assertEqual(fleet_status.feed(self.path, NOW), {"state": "no publisher record"})

    def test_the_command_prints_the_feed_key_beside_the_status(self):
        import contextlib
        import io
        import runpy
        out = io.StringIO()
        with mock.patch.object(fleet_status.manage, "status", return_value={"pis": 1}), \
                mock.patch("os.umask"), contextlib.redirect_stdout(out):
            runpy.run_path(fleet_status.__file__, run_name="__main__")
        printed = json.loads(out.getvalue())
        self.assertEqual(printed["pis"], 1)
        self.assertIn("state", printed["feed"])


if __name__ == "__main__":
    unittest.main()

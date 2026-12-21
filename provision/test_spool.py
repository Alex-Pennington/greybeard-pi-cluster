"""Offline queue integrity and restart tests."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import spool


class Requests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        (self.root / "jobs").mkdir()
        dest = patch.object(spool, "POOL", self.root)
        dest.start()
        self.addCleanup(dest.stop)
        self.workers = {"a": ("ready", {}), "b": ("ready", {})}
        self.finished = []

    def execute(self, members, audit, folder_name):
        folder = self.root / "jobs" / folder_name
        folder.mkdir()
        (folder / "summary").write_text(json.dumps(dict(
            accepted=1024, streams=2048, missing=0, scheduled_workers=2)))
        self.finished.append(folder_name)

    def consume(self):
        spool.consume("review", self.workers, None, self.execute)

    def test_fifo_and_result_once(self):
        a, b = (spool.enqueue("review")["id"] for _ in range(2))
        spool.consume("review", {}, None, self.execute)
        self.assertEqual(spool.report(a)["status"], "queued")
        self.consume()
        self.assertEqual(spool.report(a)["result"]["accepted"], 1024)
        self.assertEqual(spool.report(b)["status"], "queued")
        self.consume()
        self.consume()
        self.assertEqual(self.finished, [a+"-1", b+"-1"])
        self.assertRaises(ValueError, spool.publish, spool.get(a), self.root / "jobs" / (b+"-1"))

    def test_partial_attempt_retained(self):
        key = spool.enqueue("review")["id"]
        spool.save(dict(spool.get(key), status="running", attempts=1))
        (self.root / "jobs" / (key+"-1")).mkdir()
        self.consume()
        self.assertEqual(self.finished, [key+"-2"])
        self.assertEqual(spool.report(key)["attempts"], 2)

    def test_recover_already_finished(self):
        key = spool.enqueue("review")["id"]
        spool.save(dict(spool.get(key), status="running", attempts=1))
        self.execute({}, None, key+"-1")
        self.consume()
        self.assertEqual(self.finished, [key+"-1"])
        self.assertEqual(spool.report(key)["status"], "completed")

    def test_changed_build_and_restart_limit(self):
        key = spool.enqueue("changed")["id"]
        self.consume()
        self.assertEqual(spool.report(key)["status"], "interrupted")
        key = spool.enqueue("review")["id"]
        spool.save(dict(spool.get(key), status="running", attempts=3))
        self.consume()
        self.assertEqual(spool.report(key)["status"], "interrupted")
        self.assertFalse(self.finished)

    def test_no_arbitrary_requests(self):
        for key in ("..", "/tmp", "a-b", "shell", "1"*19+"-"+"a"*12+"/.."):
            self.assertRaises(ValueError, spool.path, key)
        key = spool.enqueue("review")["id"]
        spool.save(dict(spool.get(key), workload="external"))
        self.consume()
        self.assertEqual(spool.report(key)["status"], "failed")
        self.assertFalse(self.finished)


if __name__ == "__main__":
    unittest.main()

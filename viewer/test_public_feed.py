"""No credentials or network, all test data is synthetic."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import public_feed as feed

NOW = 1767225600
FIXTURE = HERE / "public-v1.json.example"


def sample():
    return json.loads(FIXTURE.read_text())


def local():
    data = sample()
    data.update(generated_at=NOW, stale=False, recent=["PRIVATE"])
    data.pop("utc")
    data.pop("seq")
    job = data["job"]
    wave = job.pop("last_wave")
    job.pop("kind")
    job.update(issued_by="PRIVATE", title="PRIVATE", issue=6, unit="bases",
               completed=job.pop("verified"), outcome={"text": "PRIVATE"})
    data["waves"] = [dict(wave, details="PRIVATE")]
    data["queue"]["path"] = "PRIVATE"
    data["fleet"].update(details="PRIVATE", history_warnings=5, swap_mib=4)
    data["fleet"]["holds"]["who"] = "PRIVATE"
    return data


class FeedTest(unittest.TestCase):
    def test_fixture_and_privacy(self):
        doc = feed.project(local(), NOW)
        self.assertEqual(doc, feed.decode(FIXTURE.read_bytes(), NOW))
        self.assertNotIn("PRIVATE", json.dumps(doc))

    def test_version_one_has_no_recent_list(self):
        self.assertNotIn("recent", feed.project(local(), NOW))
        self.assertNotIn("recent", json.loads(FIXTURE.read_bytes()))

    def test_job_states(self):
        data = local()
        j = data["job"]
        queue = data["queue"]
        queue["running"] = queue["queued"] = 0
        j.update(completed=792, waveforms=4752, records=9504, assigned=0,
                 received=0, status="completed")
        result = feed.project(data, NOW)
        self.assertEqual(result["job"]["verified"], 792)
        j.update(status="failed", completed=80, waveforms=480, records=960)
        queue["failed"] = 1
        feed.project(data, NOW)
        j.update(status="queued", completed=0, records=0, waveforms=0)
        data["waves"] = []
        queue["queued"] = 1
        feed.project(data, NOW)
        data["job"] = None
        for key in feed.QUEUE:
            queue[key] = 0
        self.assertIsNone(feed.project(data, NOW)["job"])

    def test_other_workloads(self):
        data = local()
        j = data["job"]
        j.update(issue=5, unit="cases", completed=0, assigned=8, received=2,
                 total=8, waveforms=0, records=0)
        doc = feed.project(data, NOW)
        self.assertEqual(doc["job"]["kind"], "replay")
        self.assertIsNone(doc["job"]["last_wave"])
        j.update(issue=None, unit="tasks", completed=5, total=1024,
                 assigned=0, received=0, waveforms=None, records=None)
        doc = feed.project(data, NOW)
        self.assertEqual(doc["job"]["kind"], "synthetic")
        self.assertIsNone(doc["job"]["records"])
        j.update(issue=42, unit="PRIVATE")
        with self.assertRaises((KeyError, ValueError)):
            feed.project(data, NOW)

    def test_missing_telemetry_and_wave_timing(self):
        data = local()
        data["waves"][-1]["seconds"] = None
        data["fleet"].update(peak_c=None, oldest_sample_s=None)
        self.assertIsNone(feed.project(data, NOW)["job"]["last_wave"]["seconds"])
        data["stale"] = True
        with self.assertRaises(ValueError):
            feed.project(data, NOW)

    def test_untrusted_bodies(self):
        raw = FIXTURE.read_bytes()
        for bad in [b"", b"null", b"\xff", b"[" * 1500, raw + b" " * 16384,  # over the 16384 byte cap
                    raw.replace(b'"version": 1', b'"version": 1, "version": 1'),
                    raw.replace(b'54.2', b'NaN'), raw.replace(b'54.2', b'1e400')]:
            with self.assertRaises(ValueError):
                feed.decode(bad, NOW)
        for path, value in (
                ("version", True), ("seq", 0), ("seq", True), ("seq", 2**53), ("extra", "PRIVATE"), ("utc", "PRIVATE"),
                ("utc", "2026-01-01T00:00:61Z"), ("queue.queued", -1), ("queue.running", 100001),
                ("fleet.ready", 75), ("fleet.holds.power", 2), ("fleet.holds.who", "PRIVATE"),
                ("fleet.held", True), ("fleet.peak_c", 123), ("job.title", "PRIVATE"),
                ("job.kind", "PRIVATE"), ("job.status", "completed"), ("job.total", 100001),
                ("job.verified", 81), ("job.received", 61), ("job.assigned", -1),
                ("job.records", 958), ("job.waveforms", 481), ("job.last_wave.seconds", 0),
                ("job.last_wave.accepted", 82), ("job.last_wave.peak_c", "PRIVATE")):
            doc = sample()
            row = doc
            *keys, end = path.split(".")
            for key in keys:
                row = row[key]
            row[end] = value
            with self.subTest(path=path), self.assertRaises(ValueError):
                feed.decode(json.dumps(doc).encode(), NOW)

    def test_time_boundaries(self):
        raw = FIXTURE.read_bytes()
        for now in [NOW - 600, NOW, NOW + 301]:
            feed.decode(raw, now)
        with self.assertRaises(ValueError):
            feed.decode(raw, NOW - 601)
        with self.assertRaises(ValueError):
            feed.project(local(), NOW + 301)
        self.assertEqual(feed.project(local(), NOW + 300)["seq"], NOW)
        self.assertEqual(feed.project(local(), NOW)["utc"], sample()["utc"])

    def test_wire_bounds(self):
        doc = sample()
        doc["seq"] = 2**53 - 1
        doc["queue"].update(queued=100000)
        doc["fleet"].update(expected=1000, oldest_sample_s=604800, peak_c=0.25)
        doc["job"]["last_wave"].update(seconds=0.03125, peak_c=1)
        raw = json.dumps(doc).encode()
        self.assertEqual(feed.decode(raw.ljust(16384), NOW), doc)  # the cap is 16384 bytes for every version
        with self.assertRaises(ValueError):
            feed.decode(raw.ljust(16385), NOW)
        doc["job"]["last_wave"].update(seconds=None, peak_c=None)
        feed.validate(doc, NOW)

    def test_controller_consistency(self):
        for change in ({"queued": 0, "running": 0}, {"running": 2}):
            obj = local()
            obj["queue"].update(change)
            with self.assertRaises(ValueError):
                feed.project(obj, NOW)
        obj = local()
        obj["job"] = None
        with self.assertRaises(ValueError):
            feed.project(obj, NOW)


    @patch.object(feed.time, "time", return_value=NOW)
    def test_atomic_file(self, _):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "cluster-watch.json"
            body = FIXTURE.read_bytes()
            feed.save(body, folder)
            self.assertEqual(target.read_bytes(), body)
            self.assertEqual(target.stat().st_mode & 0o777, 0o600)
            with self.assertRaises(ValueError):
                feed.save(b'{"untrusted":"PRIVATE"}', folder)
            changed = sample()
            feed.save(body, folder)
            changed["utc"] = "2026-01-01T00:00:01Z"
            with self.assertRaises(ValueError):
                feed.save(json.dumps(changed).encode(), folder)
            changed["seq"] += 1
            new = json.dumps(changed).encode()
            with patch.object(feed.os, "replace", side_effect=OSError), self.assertRaises(OSError):
                feed.save(new, folder)
            self.assertEqual(target.read_bytes(), body)
            self.assertEqual(list(Path(folder).iterdir()), [target])
            feed.save(new, folder)
            self.assertEqual(target.read_bytes(), new)
            with self.assertRaises(ValueError):
                feed.save(body, folder)
            changed["seq"] += 1
            with self.assertRaises(ValueError):
                feed.save(json.dumps(changed).encode(), folder)
            self.assertEqual(target.read_bytes(), new)

    @patch.object(feed.http.client, "HTTPConnection")
    def test_loopback_only(self, connect):
        client = connect.return_value
        response = client.getresponse.return_value
        response.status = 200
        response.getheader.return_value = "application/json; charset=utf-8"
        response.read.return_value = json.dumps(local()).encode()
        body = feed.export(NOW)
        connect.assert_called_once_with("127.0.0.1", 8787, timeout=30)
        client.request.assert_called_once_with("GET", "/api/status")
        client.close.assert_called_once()
        self.assertEqual(json.loads(body), sample())
        for status, kind, data in [(301, "text/html", b"redirect"),
                                   (503, "application/json", b"{}"),
                                   (200, "text/plain", body),
                                   (200, "application/json", b"x" * 65537)]:
            response.status, response.getheader.return_value, response.read.return_value = status, kind, data
            with self.assertRaises(ValueError):
                feed.export(NOW)


if __name__ == "__main__":
    unittest.main()

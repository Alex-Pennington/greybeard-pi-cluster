"""Health records and boot boundary checks without hardware."""
import json
from pathlib import Path
import tempfile
import unittest

from observations import alerts, observe
from unittest.mock import patch
from manage import current_preflight


class HealthLog(unittest.TestCase):
    def test_firmware_flags(self):
        self.assertEqual(alerts("throttled=0x0"), [])
        self.assertEqual(alerts("throttled=0x50000"),
                         ["historical_undervoltage", "historical_throttling"])
        self.assertEqual(alerts("throttled=0x5"), ["active_undervoltage", "active_throttling"])
        self.assertEqual(alerts(""), ["unknown_telemetry"])
        self.assertEqual(alerts("throttled=0x100"), ["unknown_flag"])

    def test_overlapping_same_boot_preflight(self):
        a = dict(serial="a", machine="b", card="c", boot="d", python="p", kernel="k",
                 now=15, healthy=True)
        b = dict(a, now=18.1)
        with patch("manage.valid", side_effect=lambda _, row, now: row["healthy"]):
            self.assertTrue(current_preflight({}, a, b, 20))
            self.assertFalse(current_preflight({}, b, a, 20))
            self.assertFalse(current_preflight({}, dict(a, healthy=False), b, 20))
            self.assertFalse(current_preflight({}, a, dict(b, healthy=False), 20))
            for field in ("serial", "machine", "card", "boot", "python", "kernel"):
                self.assertFalse(current_preflight({}, a, dict(b, **{field: "changed"}), 20))

    def test_invalid_run_preserved_on_clean_reboot(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            (base / "snapshots").mkdir()
            name = "gb-" + "a"*12
            row = dict(boot="first", flags="throttled=0x0", now=1, serial="a", card="b", machine="c")
            self.assertFalse(observe(base, name, row, "audit"))
            self.assertTrue(observe(base, name, row, "enrollment"))
            fault = dict(row, now=2, flags="throttled=0x50000")
            self.assertTrue(observe(base, name, fault, "audit"))
            self.assertFalse(observe(base, name, row, "audit"))
            self.assertFalse(observe(base, name, row, "enrollment"))
            snapshot = base / "snapshots" / (name+".json")
            self.assertEqual(json.loads(snapshot.read_bytes())["flags"], fault["flags"])
            new = dict(row, now=3, boot="second")
            self.assertTrue(observe(base, name, new, "enrollment"))
            self.assertFalse(observe(base, name, fault, "audit"))
            self.assertRaises(ValueError, observe, base, name, dict(new, card="other"), "enrollment")
            history = base / "history" / (name+".jsonl")
            records = [json.loads(s) for s in history.read_text().splitlines()]
            self.assertEqual(len(records), 3)
            self.assertEqual(records[1]["alerts"][0], "historical_undervoltage")
            self.assertEqual(records[-1]["alerts"], [])
            self.assertNotIn("card", records[-1])
            self.assertEqual(history.stat().st_mode & 0o777, 0o600)

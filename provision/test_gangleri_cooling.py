"""Offline firmware fixture, no privileged operations."""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import gangleri_cooling as cooling


class Cooling(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.state = self.root / "state"
        self.attrs = self.root / cooling.ATTR
        self.fan = self.attrs / cooling.FAN
        self.options = self.fan.parent / "possible_values"
        self.board = self.root / "class/dmi/id/board_name"
        self.turbo = self.attrs / "TurboMode/current_value"
        for path, value in ((self.board, "0YJMC0"), (self.board.with_name("product_name"), "OptiPlex 5070"),
                            (self.fan, "Disabled"), (self.options, "Disabled;Enabled;"),
                            (self.turbo, "Enabled"), (self.attrs / "pending_reboot", "0")):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(value)
        self.output = StringIO()
        output = redirect_stdout(self.output)
        output.__enter__()
        self.addCleanup(output.__exit__, None, None, None)

    def change(self, action):
        cooling.change(action, self.root, self.state)

    def test_round_trip(self):
        self.change("apply")
        self.assertEqual(cooling.read(self.fan), "Enabled")
        with patch.object(Path, "write_text", side_effect=AssertionError):
            self.change("apply")
        self.change("revert")
        self.change("revert")
        self.assertEqual(cooling.read(self.fan), "Disabled")
        self.assertEqual(cooling.read(self.turbo), "Enabled")

    def test_already_full(self):
        self.fan.write_text("Enabled")
        self.change("apply")
        self.change("revert")
        self.assertEqual(cooling.read(self.fan), "Enabled")

    def test_missing_and_invalid(self):
        for path in (self.options, self.fan, self.board):
            original = path.read_text()
            path.unlink()
            with self.assertRaises(ValueError):
                self.change("apply")
            path.write_text(original)
        self.fan.write_text("manual")
        with self.assertRaises(ValueError):
            self.change("apply")
        self.assertFalse((self.state / "previous").exists())

    def test_failed_write_and_bad_backup_keep_safe_mode(self):
        with patch.object(Path, "write_text", return_value=0):
            with self.assertRaises(ValueError):
                self.change("apply")
        self.assertEqual(cooling.read(self.fan), "Disabled")
        self.change("apply")
        with patch.object(Path, "write_text", side_effect=OSError):
            with self.assertRaises(OSError):
                self.change("revert")
        self.assertEqual(cooling.read(self.state / "previous"), "Disabled")
        (self.state / "previous").write_text("low")
        with self.assertRaises(ValueError):
            self.change("revert")
        self.assertEqual(cooling.read(self.fan), "Enabled")

    def test_status_and_bad_sensor(self):
        hw = self.root / "class/hwmon/hwmon0"
        hw.mkdir(parents=True)
        (hw / "temp1_input").write_text("81000")
        (hw / "fan1_input").write_text("2400")
        with patch.object(Path, "write_text", side_effect=AssertionError):
            cooling.status(self.root)
        self.assertIn("81.0 C", self.output.getvalue())
        self.assertIn("2400.0 RPM", self.output.getvalue())
        (hw / "temp1_input").write_text("error")
        self.change("apply")
        self.assertEqual(cooling.read(self.fan), "Enabled")

    def test_pending_override_with_stale_readback(self):
        self.change("apply")
        self.fan.write_text("Disabled")
        (self.attrs / "pending_reboot").write_text("1")
        with patch.object(Path, "write_text", autospec=True) as write:
            self.change("revert")
            write.assert_called_once_with(self.fan, "Disabled\n")

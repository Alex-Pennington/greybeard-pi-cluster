import unittest
from unittest.mock import patch

import power_window as window
from power_window import power_ok, voltage_history


class PowerWindow(unittest.TestCase):
    def sample(self, t=325.0, flags="throttled=0x50000", extra=""):
        events = voltage_history(
            "[   9.111111] kernel: hwmon hwmon1: Undervoltage detected!\n"
            "[  11.222222] kernel: hwmon hwmon1: Voltage normalised\n"
            "[  20.000000] kernel: Under-voltage detected! (0x00050005)\n"
            "[  25.000000] kernel: Voltage normalized (0x00050000)\n"+extra)
        return dict(flags=flags, power=dict(events, uptime=t))

    def test_300_seconds_from_most_recent_normalisation(self):
        self.assertFalse(power_ok(self.sample(324.999999)))
        self.assertTrue(power_ok(self.sample()))
        self.assertTrue(power_ok(self.sample(flags="throttled=0x10000")))
        self.assertEqual(self.sample()["power"]["drops"], 2)

    def test_repeat_resets_clock(self):
        event = "[ 324.000000] kernel: Undervoltage detected!\n"
        self.assertFalse(power_ok(self.sample(999, extra=event)))
        event += "[ 325.000001] kernel: Voltage normalised\n"
        self.assertFalse(power_ok(self.sample(625, extra=event)))
        self.assertTrue(power_ok(self.sample(626, extra=event)))

    def test_active_or_unrelated_or_invalid(self):
        for flags in ("throttled=0x50005", "throttled=0x1", "throttled=0x4",
                      "throttled=0x80000", "throttled=0x40000", "throttled=0x50002", ""):
            self.assertFalse(power_ok(self.sample(900, flags)))
        for v in (float("inf"),float("nan"),-1,None,"900",False):
            self.assertFalse(power_ok(self.sample(v)))
        for power in (None, {}, dict(uptime=700), dict(restored=25, uptime=700)):
            self.assertFalse(power_ok(dict(flags="throttled=0x50000", power=power)))

    def test_clean_reboot_and_first_boot_are_distinct(self):
        row = dict(flags="throttled=0x0", power=dict(uptime=299))
        self.assertTrue(power_ok(row))
        self.assertFalse(power_ok(row, returning=True))
        row["power"]["uptime"] = 300
        self.assertTrue(power_ok(row, returning=True))

    def test_unknown_and_clean_telemetry(self):
        with patch.object(window.subprocess, "check_output", side_effect=OSError) as journal:
            window.power_sample("throttled=0x0")
            journal.assert_not_called()
            data = window.power_sample("throttled=0x50000")
            journal.assert_called_once()
            self.assertFalse(power_ok(dict(flags="throttled=0x50000", power=data)))

    def test_maintenance_checks_the_same_power_window(self):
        from pathlib import Path
        from seed_master import yaml
        play, = yaml.safe_load(Path(__file__).with_name("maintenance.yml").read_text())
        task, = [t for t in play["tasks"] if "good power" in t["name"]]
        self.assertNotIn('power.stdout != "throttled=0x0"', task.get("failed_when", ""))
        check = task["ansible.builtin.command"]["stdin"]
        self.assertIn("/power_window.py", check)
        self.assertIn("get_throttled", check)
        self.assertIn("if not power_ok(", check)
        self.assertTrue(power_ok(self.sample()))
        self.assertFalse(power_ok(self.sample(324.999)))
        self.assertFalse(power_ok(self.sample(600, "throttled=0x50005")))

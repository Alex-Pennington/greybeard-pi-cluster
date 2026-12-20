"""Offline tests: operator power tolerance applies only to marked boards and only to power."""
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

import general_job
import general_worker
import indicators
import manage
import spool
import tolerance
from power_window import power_tolerable

MARKED, PLAIN = "gb-" + "a" * 12, "gb-" + "b" * 12
# Recurring under-voltage: restored on this boot, but too recently for power_ok's five minutes.
HISTORY = dict(flags="throttled=0x50000", power=dict(uptime=120.0, lost=30.0, restored=31.0, drops=3))


class Floor(unittest.TestCase):
    def test_only_under_voltage_history_is_tolerable(self):
        restored = HISTORY["power"]
        for flags, ok in (("throttled=0x50000", True), ("throttled=0x10000", True),
                          # Temperature and frequency history are never relaxed.
                          ("throttled=0x80000", False), ("throttled=0x20000", False),
                          ("throttled=0xe0000", False), ("throttled=0xd0000", False),
                          ("throttled=0x70000", False), ("throttled=0x30000", False),
                          # Any active bit stops work.
                          ("throttled=0x50005", False), ("throttled=0x10001", False), ("throttled=0x50002", False),
                          ("throttled=0x50004", False), ("throttled=0x50008", False), ("throttled=0x1", False),
                          ("throttled=0x0", False), ("", False), ("throttled=zz", False)):
            with self.subTest(flags):
                self.assertEqual(power_tolerable(dict(flags=flags, power=dict(restored))), ok)

    def test_journal_last_voltage_event_must_be_a_restoration(self):
        for power, ok in ((dict(uptime=120.0, lost=30.0, restored=31.0, drops=1), True),
                          (dict(uptime=120.0, lost=40.0, restored=31.0, drops=2), False),  # dropped again
                          (dict(uptime=120.0, lost=40.0, drops=1), False),                  # never restored
                          (dict(uptime=120.0, drops=0), True),           # no voltage event this boot
                          (dict(uptime=120.0, drops=2), False),          # count without a time
                          (dict(uptime=120.0, lost=float("nan"), restored=31.0), False),
                          (None, False)):
            with self.subTest(power):
                self.assertEqual(power_tolerable(dict(flags="throttled=0x50000", power=power)), ok)

    def test_the_worker_journal_parser_feeds_the_floor(self):
        from power_window import voltage_history
        dropped = voltage_history("[   12.5] hwmon hwmon1: Undervoltage detected!\n"
                                  "[   13.0] hwmon hwmon1: Voltage normalised\n"
                                  "[   90.0] hwmon hwmon1: Undervoltage detected!\n")
        self.assertFalse(power_tolerable(dict(flags="throttled=0x50000", power=dict(dropped, uptime=100.0))))
        back = voltage_history("[   12.5] hwmon hwmon1: Undervoltage detected!\n"
                               "[   13.0] hwmon hwmon1: Voltage normalised\n")
        self.assertTrue(power_tolerable(dict(flags="throttled=0x50000", power=dict(back, uptime=100.0))))


class Pool(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for module in (tolerance, manage, indicators, spool):
            p = patch.object(module, "POOL", self.root)
            p.start()
            self.addCleanup(p.stop)
        (self.root / "power-tolerate").mkdir()
        (self.root / "power-tolerate" / MARKED).touch()

    def events(self, name):
        log = self.root / "power-tolerate-events" / (name + ".jsonl")
        return log.read_text().splitlines() if log.is_file() else []

    def test_admit_is_read_only_and_dispatch_logs_once(self):
        row = dict(HISTORY, boot="b1")
        self.assertFalse(tolerance.admit(PLAIN, row))
        self.assertTrue(tolerance.admit(MARKED, row))
        self.assertEqual(self.events(MARKED), [])
        self.assertFalse((self.root / "power-tolerate-events").exists())
        for _ in range(2):
            tolerance.note({MARKED: ("ready", row), PLAIN: ("ready", row)}, "dispatch")
        self.assertEqual(len(self.events(MARKED)), 1)
        self.assertEqual(self.events(PLAIN), [])
        self.assertFalse(tolerance.admit(MARKED, dict(row, flags="throttled=0x50005")))
        (self.root / "power-tolerate" / MARKED).unlink()
        self.assertFalse(tolerance.admit(MARKED, row))

    def test_symlink_or_bad_label_is_not_a_marker(self):
        (self.root / "power-tolerate" / PLAIN).symlink_to(self.root / "power-tolerate" / MARKED)
        (self.root / "power-tolerate" / "PRIVATE").touch()
        self.assertEqual(tolerance.marked(), {MARKED})

    def put(self, sub, name, data):
        (self.root / sub).mkdir(exist_ok=True)
        (self.root / sub / (name + ".json")).write_text(json.dumps(data))

    def state(self, **facts):
        now = time.time()
        for name in (MARKED, PLAIN):
            self.put("seen", name, dict(checked_in=now, boot="b1"))
            self.put("snapshots", name, dict(dict(HISTORY, boot="b1", temp="50000", swap=0, available=500000), **facts))
            self.put("managed", name, dict(boot="b1", policy="p", smoke=dict(conditions=4)))
        roster = {n: dict(name=n) for n in (MARKED, PLAIN)}
        with patch.object(manage, "roster", return_value=roster), patch.object(manage, "policy", return_value="p"), \
                patch.object(manage, "valid", return_value=True):
            return {n: s for n, (s, _) in manage.state().items()}

    def test_state_holds_only_unmarked_board_for_power(self):
        (self.root / "power-hold").mkdir()
        (self.root / "power-hold" / MARKED).write_text("Power warning requiring inspection\n")
        self.assertEqual(self.state(), {MARKED: "ready", PLAIN: "held"})
        self.assertEqual(self.state(flags="throttled=0x50005"), {MARKED: "held", PLAIN: "held"})

    def test_never_applies_to_swap_or_temperature(self):
        self.assertEqual(self.state(swap=256), {MARKED: "held", PLAIN: "held"})
        self.assertEqual(self.state(temp="76000"), {MARKED: "held", PLAIN: "held"})

    def test_state_and_valid_never_write_event_logs(self):
        # status and the viewer call these; they stay read-only.
        self.assertEqual(self.state(), {MARKED: "ready", PLAIN: "held"})
        rec = dict(name=MARKED, mac="m")
        row = dict(HISTORY, boot="b1", name=MARKED, mac="m", model="Raspberry Pi 4 Model B Rev 1.5",
                   arch="aarch64", cpus=4, kib=900000, available=500000, swap=0, temp="50000")
        manage.valid(rec, row, time.time())
        self.assertFalse((self.root / "power-tolerate-events").exists())

    def test_distributed_pilot_never_receives_a_tolerated_board(self):
        members = {MARKED: ("ready", dict(HISTORY)), PLAIN: ("ready", dict(flags="throttled=0x0", power={}))}
        seen = []

        def audit(names):
            seen.append(names)
            raise RuntimeError("stop")
        with patch.object(manage, "state", return_value=members), patch.object(manage, "audit", audit):
            self.assertRaises(RuntimeError, manage.distributed_pilot, 1)
            self.assertRaises(ValueError, manage.distributed_pilot, 2)  # only one board qualifies
        self.assertEqual(seen, [[PLAIN]])

    def test_indicator_does_not_hold_marked_board(self):
        state = self.root / "admin-state"
        (state / "incoming").mkdir(parents=True)
        (self.root / "admin.json").write_text("{}")
        recs = []
        for name in (MARKED, PLAIN):
            recs.append(dict(name=name, address="10.0.0.1", mac="m", ssh="s", digest="d"))
            self.put("snapshots", name, dict(boot="b1", serial="s", card="c", flags="throttled=0x50005"))
            self.put("seen", name, dict(boot="b1", checked_in=time.time()))
        with patch.object(indicators, "STATE", state), patch.object(indicators, "records", return_value=recs):
            indicators.send()
        self.assertFalse((self.root / "power-hold" / MARKED).exists())
        self.assertTrue((self.root / "power-hold" / PLAIN).exists())
        self.assertEqual(json.loads(self.events(MARKED)[0])["where"], "indicator")

    def test_other_workloads_never_receive_a_tolerated_board(self):
        seen = []
        members = {MARKED: ("ready", dict(HISTORY)), PLAIN: ("ready", dict(flags="throttled=0x0")),
                   "gb-" + "c" * 12: ("ready", dict(flags="throttled=0x0"))}
        (self.root / "jobs").mkdir()
        spool.enqueue("review")

        def run(state, audit, folder_name):
            seen.append(sorted(state))
            raise RuntimeError("stop")
        self.assertRaises(RuntimeError, spool.consume, "review", members, None, run)
        self.assertEqual(seen, [sorted([PLAIN, "gb-" + "c" * 12])])


class Worker(unittest.TestCase):
    point = dict(HISTORY, swap=0, temp=50000, available=500000, carrier=1)

    def test_worker_records_instead_of_stopping(self):
        self.assertFalse(general_worker.healthy(dict(self.point)))
        point = dict(self.point)
        self.assertTrue(general_worker.healthy(point, True))
        self.assertTrue(point["power_tolerated"])
        for bad in (dict(swap=4), dict(temp=75000), dict(flags="throttled=0x50005")):
            with self.subTest(bad):
                self.assertFalse(general_worker.healthy(dict(self.point, **bad), True))

    def test_controller_sample_check_follows_the_plan(self):
        self.assertFalse(general_job.sample_ok(dict(self.point), False))
        self.assertTrue(general_job.sample_ok(dict(self.point), True))
        self.assertFalse(general_job.sample_ok(dict(self.point, swap=1), True))
        self.assertFalse(general_job.sample_ok(dict(self.point, temp=80000), True))


if __name__ == "__main__":
    unittest.main()

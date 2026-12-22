"""Offline tests for the manager's swap recovery, on test_clear_swap's one-board fixture."""
import contextlib
import io
import json
import time
import unittest
from unittest.mock import patch

import manage
import swap_recovery as recovery
import test_clear_swap as cs


class Recovery(unittest.TestCase):
    setUp_board, enter, set_boot, reboot = cs.ClearSwap.setUp, cs.ClearSwap.enter, cs.ClearSwap.set_boot, cs.ClearSwap.reboot

    def setUp(self):
        self.setUp_board()
        self.enter(patch.object(recovery, "POOL", self.root))
        self.enter(patch.object(recovery, "REBOOT", None))
        self.proof_on_boot, self.locks_free = True, []
        self.run.side_effect = self.rebooting

    def rebooting(self, argv, stdout, **kwargs):
        """The protected runner, run by the recovery's thread. Records whether the locks were free."""
        try:
            with manage.exclusive("configure"), manage.exclusive("workload"):
                self.locks_free.append(True)
        except BlockingIOError:
            self.locks_free.append(False)
        result = self.reboot(argv, stdout, **kwargs)
        if self.reboots and not self.proof_on_boot:
            (self.root / "verified/board.json").unlink()
        return result

    def step(self, **kwargs):
        with contextlib.redirect_stdout(io.StringIO()):
            recovery.step(**kwargs)
            if recovery.REBOOT is not None:
                recovery.REBOOT.join(10)

    def events(self):
        path = self.root / "swap-recovery.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.is_file() else []

    def names(self):
        return [e["event"] for e in self.events()]

    def data(self):
        return recovery.read()

    def age_pending(self, seconds):
        data = self.data()
        data["pending"]["utc"] -= seconds
        recovery.save(data)

    def new_proof(self):
        self.set_boot(dict(self.row, boot="second", swap=0))

    def test_reboot_and_release_are_separate_steps_with_no_lock_held_while_rebooting(self):
        self.step()
        self.assertEqual(self.locks_free, [True])
        self.assertEqual(self.drain.read_text(), cs.cli.SWAP)
        self.assertEqual(self.names(), ["clear-swap", "rebooted"])
        first = self.events()[0]
        self.assertEqual((first["board"], first["swap_kib"], first["recovery_today"]), ("board", 5376, 1))
        self.play.assert_not_called()                      # release is a later pass
        self.step()
        self.assertEqual(self.names()[-1], "released")
        self.assertFalse(self.drain.exists())
        self.assertIsNone(self.data()["pending"])

    def test_release_waits_for_the_proof_of_the_new_boot(self):
        self.proof_on_boot = False
        self.step()
        for _ in range(3):
            self.step()
        self.play.assert_not_called()
        self.audit.assert_not_called()
        self.assertEqual(self.data()["pending"]["tries"], 0)
        self.assertTrue(self.drain.exists())
        self.new_proof()
        self.step()
        self.assertEqual(self.names()[-1], "released")

    def test_no_proof_in_time_leaves_the_board_drained_with_the_reason(self):
        self.proof_on_boot = False
        self.step()
        self.age_pending(recovery.RETURN_SECONDS)
        self.step()
        last = self.events()[-1]
        self.assertEqual(last["event"], "given up")
        self.assertIn("no administrative proof", last["reason"])
        self.assertEqual(self.drain.read_text(), cs.cli.SWAP)
        self.assertIsNone(self.data()["pending"])

    def test_a_board_that_does_not_come_back_is_given_up(self):
        self.reboots = False
        self.step()
        self.assertIn("clear-swap failed", self.names())
        self.step()
        self.assertEqual(self.data()["pending"]["board"], "board")
        self.age_pending(recovery.RETURN_SECONDS)
        self.step()
        self.assertEqual(self.names()[-1], "given up")
        self.assertIn("boot is unchanged", self.events()[-1]["reason"])
        self.assertTrue(self.drain.exists())

    def test_refused_releases_are_bounded(self):
        self.step()
        self.audit.return_value = (self.root, [])
        for _ in range(recovery.RELEASE_TRIES + 2):
            self.step()
        self.assertEqual(self.names().count("release failed"), recovery.RELEASE_TRIES)
        self.assertEqual(self.names()[-1], "given up")
        self.assertTrue(self.drain.exists())

    def test_the_daily_limit_per_board(self):
        for _ in range(recovery.DAILY_LIMIT):
            self.set_boot(self.row)
            (self.root / "managed/board.json").write_text(json.dumps(dict(
                boot="first", policy="published", smoke=dict(conditions=4))))
            self.step()
            self.step()
            self.assertEqual(self.names()[-1], "released")
        self.set_boot(self.row)
        (self.root / "managed/board.json").write_text(json.dumps(dict(
            boot="first", policy="published", smoke=dict(conditions=4))))
        before = self.run.call_count
        self.step()
        self.assertEqual(self.run.call_count, before)
        self.assertFalse(self.drain.exists())
        data = self.data()
        data["boards"]["board"] = [time.time() - recovery.DAY - 1] * 2
        recovery.save(data)
        self.step()
        self.assertEqual(self.run.call_count, before + 1)

    def test_a_kill_between_the_drain_and_the_record_leaves_no_unknown_drain(self):
        class Dead(BaseException):
            pass
        real = recovery.operation

        def operation(*args, **kwargs):
            real(*args, **kwargs)           # the drain is written
            raise Dead()
        with patch.object(recovery, "operation", operation), self.assertRaises(Dead):
            self.step()
        self.assertTrue(self.drain.is_file())
        self.assertEqual(self.data()["pending"]["board"], "board")
        self.age_pending(recovery.RETURN_SECONDS)
        self.step()
        self.assertIn("given up", self.names())
        self.assertTrue(self.drain.is_file())

    def untouched(self, **kwargs):
        self.step(**kwargs)
        self.run.assert_not_called()
        self.assertEqual(self.data()["boards"], {})

    def test_a_board_the_running_request_holds_is_left(self):
        self.untouched(claim=lambda name: False)
        self.assertFalse(self.drain.exists())

    def test_every_other_hold_is_left(self):
        for field, value in (("temp", "76000"), ("field", "bad"), ("available", 1000), ("flags", "throttled=0x50005")):
            with self.subTest(field):
                self.set_boot(dict(self.row, **{field: value}))
                self.untouched()
                self.assertFalse(self.drain.exists())
        self.set_boot(self.row)
        self.power.write_text("Power warning requiring inspection\n")
        self.untouched()
        self.power.unlink()
        self.drain.write_text("Previous power or maintenance hold. Retest after inspection.\n")
        self.untouched()

    def test_an_unreconciled_wave_on_the_board_is_waited_for(self):
        with patch.object(cs.cli, "unfinished_wave", return_value="request"):
            self.untouched()

    def test_a_busy_lock_counts_nothing(self):
        with manage.exclusive("workload"):
            self.untouched()
        self.assertFalse(self.drain.exists())

    def test_the_switch_and_the_breaker_stop_it(self):
        (self.root / "swap-recovery-off").touch()
        self.untouched()
        (self.root / "swap-recovery-off").unlink()
        recovery.save(dict(boards={}, pending=None, given_up=[time.time()] * recovery.BREAKER))
        self.untouched()

    def test_an_operator_who_takes_the_board_over_ends_the_recovery(self):
        self.proof_on_boot = False
        self.step()
        self.drain.unlink()
        self.step()
        self.assertEqual(self.names()[-1], "handed over")
        self.assertIsNone(self.data()["pending"])

    def test_nothing_else_starts_while_a_reboot_runs(self):
        with patch.object(recovery, "REBOOT") as thread:
            thread.is_alive.return_value = True
            with contextlib.redirect_stdout(io.StringIO()):
                recovery.step()
        self.run.assert_not_called()
        self.assertFalse(self.drain.exists())


if __name__ == "__main__":
    unittest.main()

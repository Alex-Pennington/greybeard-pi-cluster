"""Offline tests for the power restart, by hand and by the manager, on test_clear_swap's one-board fixture."""
import contextlib
import io
import json
import os
from pathlib import Path
import tempfile
import time
import types
import unittest
from unittest.mock import patch

import maintenance_cli as cli
import manage
import power_restart as restart
import swap_off
import swap_recovery
import test_clear_swap as cs
import tolerance

WARNING = b"Power warning requiring inspection\n"
PROTECTED = ("maintenance.yml", "run_maintenance.py")


class Fixture(unittest.TestCase):
    """One board held by a power warning whose history bit cannot clear."""
    setUp_board, enter, set_boot, reboot = cs.ClearSwap.setUp, cs.ClearSwap.enter, cs.ClearSwap.set_boot, cs.ClearSwap.reboot
    invoke, request, wave = cs.ClearSwap.invoke, cs.ClearSwap.request, cs.ClearSwap.wave

    def setUp(self):
        self.setUp_board()
        for module, name, value in ((swap_recovery, "POOL", self.root), (swap_recovery, "REBOOT", None),
                                    (restart, "REBOOT", None), (tolerance, "POOL", self.root)):
            self.enter(patch.object(module, name, value))
        installed = self.root/"installed"
        installed.mkdir()
        for name in PROTECTED:
            (installed/name).write_bytes((manage.HERE/name).read_bytes())
        self.enter(patch.object(swap_off, "INSTALLED", installed))
        self.stuck = dict(self.row, swap=0, flags="throttled=0x50000", power=dict(uptime=9000.0))
        self.boot(self.stuck)
        self.hold()
        self.run.side_effect = self.rebooting
        self.reboots, self.locks_free, self.operations = True, [], []

    def boot(self, row, mode="flash"):
        self.set_boot(row, mode=mode)

    def hold(self, age=3600, content=WARNING):
        self.power.write_bytes(content)
        os.utime(self.power, (time.time() - age,) * 2)

    def rebooting(self, argv, stdout, **kwargs):
        """The protected runner. Records whether the locks were free and simulates the new boot."""
        self.operations.append(argv[-1])
        try:
            with manage.exclusive("configure"), manage.exclusive("workload"):
                self.locks_free.append(True)
        except BlockingIOError:
            self.locks_free.append(False)
        if not self.reboots:
            stdout.write(b"board : ok=3 changed=0 unreachable=1 failed=0\n")
            return types.SimpleNamespace(returncode=2)
        if argv[-1] == "power-restart":
            self.boot(dict(self.stuck, boot="second", flags="throttled=0x0", power=dict(uptime=40.0)))
        else:
            self.boot(dict(self.row, boot="second", swap=0), mode="off")
        stdout.write(b"board : ok=8 changed=1 unreachable=0 failed=0\n")
        return types.SimpleNamespace(returncode=0)

    def refused(self, why):
        with self.assertRaises(SystemExit) as ctx:
            self.invoke("power-restart")
        self.assertIn(why, str(ctx.exception.code))
        self.run.assert_not_called()
        self.assertFalse(self.drain.exists())


class ByHand(Fixture):
    def test_it_restarts_with_no_drain_and_leaves_the_hold_byte_identical(self):
        before = self.power.stat().st_mtime
        out = self.invoke("power-restart")
        self.assertIn("The power hold stays", out)
        self.assertEqual(self.operations, ["power-restart"])
        self.assertEqual(self.run.call_args.kwargs["timeout"], cli.REBOOT_TIMEOUT)
        self.assertEqual((self.power.read_bytes(), self.power.stat().st_mtime), (WARNING, before))
        self.assertFalse(self.drain.exists())
        record, = self.root.glob("maintenance-*/power-restart")
        self.assertEqual(json.loads(record.read_text())["boot"], "first")

    def test_a_failed_restart_writes_no_drain(self):
        self.reboots = False
        with self.assertRaises(SystemExit) as ctx:
            self.invoke("power-restart")
        self.assertIn("stays held", str(ctx.exception.code))
        self.assertFalse(self.drain.exists())
        self.assertEqual(self.power.read_bytes(), WARNING)

    def test_each_refusal(self):
        cases = (
            (dict(flags="throttled=0x50005"), "No restart during a dip"),
            (dict(flags="throttled=0x10001"), "No restart during a dip"),
            (dict(flags="throttled=0x0"), "No restart during a dip"),
            (dict(flags="throttled=0xd0000"), "No restart during a dip"),
            (dict(power=None), "No power reading"),
            (dict(power=dict(uptime=299.0)), "No power reading"),
            (dict(power=dict(uptime=9000.0, lost=100.0, restored=101.0)), "times a voltage drop"),
            (dict(power=dict(uptime=9000.0, lost=100.0)), "times a voltage drop"),
            (dict(temp="76000"), "another admission field"),
            (dict(swap=4), "another admission field"),
            (dict(available=1000), "another admission field"),
            (dict(field="bad"), "another admission field"),
        )
        for change, why in cases:
            with self.subTest(change=change):
                self.boot(dict(self.stuck, **change))
                self.refused(why)

    def test_refusals_of_holds_drains_proof_and_waves(self):
        self.boot(self.stuck, mode="off")
        self.refused("administrative proof")
        self.boot(self.stuck)
        self.hold(content=b"Operator words\n")
        self.refused("Unrecognized")
        self.power.unlink()
        self.refused("No power hold")
        self.boot(dict(self.stuck, flags="throttled=0x0"), mode="off")
        self.refused("Not held (ready)")
        self.boot(self.stuck)
        self.hold()
        self.drain.write_text(cli.OWN)
        with self.assertRaises(SystemExit) as ctx:
            self.invoke("power-restart")
        self.assertIn("Drain already", str(ctx.exception.code))
        self.drain.unlink()
        self.boot(dict(self.stuck, swap=4))
        with patch.object(tolerance, "tolerated", return_value=True):     # its labels are board names
            self.refused("tolerated")
        self.boot(self.stuck)
        self.wave(self.request(), 0, ["board"], checked=False)
        self.refused("Running request")
        self.run.assert_not_called()

    def test_an_old_protected_copy_is_refused_before_anything(self):
        (swap_off.INSTALLED/"maintenance.yml").write_text("older")
        self.refused("protected copy of maintenance.yml")
        self.assertEqual(list(self.root.glob("maintenance-*")), [])


class Automatic(Fixture):
    def step(self, **kwargs):
        with contextlib.redirect_stdout(io.StringIO()):
            swap_recovery.step(**kwargs)
            for module in (swap_recovery, restart):
                if module.REBOOT is not None:
                    module.REBOOT.join(10)

    def events(self):
        path = self.root/"power-restart.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.is_file() else []

    def names(self):
        return [e["event"] for e in self.events()]

    def age_pending(self, seconds=restart.RETURN_SECONDS):
        data = restart.read()
        data["pending"]["utc"] -= seconds
        restart.save(data)

    def untouched(self, **kwargs):
        self.step(**kwargs)
        self.run.assert_not_called()
        self.assertEqual(restart.read()["boards"], {})
        self.assertIsNone(restart.read()["pending"])

    def test_restart_then_returned_once_the_hold_is_gone(self):
        self.step()
        self.assertEqual(self.operations, ["power-restart"])
        self.assertEqual(self.locks_free, [True])
        self.assertEqual(self.names(), ["restart", "restarted"])
        self.assertFalse(self.drain.exists())
        self.assertEqual(self.power.read_bytes(), WARNING)
        self.assertEqual(restart.standing("board", time.time()), "restarting")
        self.step()                                    # the hold is still there: only looking
        self.assertEqual(self.run.call_count, 1)
        self.play.assert_not_called()
        self.audit.assert_not_called()
        self.power.unlink()                            # what manage.apply(recovering=True) does
        self.step()
        self.assertEqual(self.names()[-1], "returned")
        self.assertIsNone(restart.read()["pending"])

    def test_the_new_boot_is_one_the_power_recovery_takes(self):
        self.step()
        row = dict(self.stuck, boot="second", flags="throttled=0x0", power=dict(uptime=400.0))
        self.boot(row)
        self.assertEqual(manage.returnable("board", {"board": self.board}, {"board": ("held", row)}),
                         [self.power])

    def test_given_up_with_the_reason(self):
        for change, why in ((None, "boot is unchanged"), (dict(), "hold is still there"),
                            (dict(flags="throttled=0x50000"), "flags again")):
            with self.subTest(why=why):
                (self.root/"power-restart.json").unlink(missing_ok=True)
                self.boot(self.stuck)
                self.hold()
                self.reboots = False
                self.step()
                if change is not None:
                    self.boot(dict(self.stuck, boot="second", **dict(dict(flags="throttled=0x0"), **change)))
                self.age_pending()
                self.step()
                self.assertEqual(self.names()[-1], "given up")
                self.assertIn(why, self.events()[-1]["reason"])
                self.assertTrue(self.power.exists())

    def test_an_offline_board_is_given_up(self):
        self.step()
        (self.root/"seen/board.json").write_text(json.dumps(dict(boot="second", checked_in=0)))
        self.age_pending()
        self.step()
        self.assertIn("offline", self.events()[-1]["reason"])

    def test_a_kill_between_the_record_and_the_reboot_ends_in_given_up(self):
        class Dead(BaseException):
            pass
        with patch.object(swap_recovery, "operation", side_effect=Dead), self.assertRaises(Dead):
            self.step()
        self.assertEqual(restart.read()["pending"]["board"], "board")
        self.age_pending()
        self.step()
        self.assertEqual(self.names()[-1], "given up")
        self.assertIsNone(restart.read()["pending"])

    def test_the_daily_limit_logs_once(self):
        for _ in range(restart.DAILY_LIMIT):
            self.boot(self.stuck)
            self.hold()
            self.step()
            self.power.unlink()
            self.step()
        self.boot(self.stuck)
        self.hold()
        for _ in range(3):
            self.step()
        self.assertEqual(self.run.call_count, restart.DAILY_LIMIT)
        self.assertEqual(self.names().count("limit reached"), 1)
        self.assertEqual(restart.standing("board", time.time()), "limit")
        data = restart.read()
        data["boards"]["board"] = [time.time() - restart.DAY - 1] * 2
        restart.save(data)
        self.step()
        self.assertEqual(self.run.call_count, restart.DAILY_LIMIT + 1)

    def test_the_breaker_logs_once_and_stops(self):
        restart.save(dict(restart.read(), given_up=[time.time()] * (restart.BREAKER - 1),
                          pending=dict(board="board", boot="first", utc=0)))
        self.step()
        self.step()
        self.assertEqual(self.names(), ["given up", "stopped"])
        self.run.assert_not_called()
        self.assertEqual(restart.standing("board", time.time()), "stopped")

    def test_a_young_hold_waits(self):
        self.hold(age=restart.HOLD_AGE - 60)
        self.untouched()

    def test_an_active_low_voltage_board_and_an_unfinished_wave_are_left(self):
        self.boot(dict(self.stuck, flags="throttled=0x50005"))
        self.untouched()
        self.boot(self.stuck)
        with patch.object(cli, "unfinished_wave", return_value="request"):
            self.untouched()
        self.untouched(claim=lambda name: False)

    def test_a_busy_lock_counts_nothing(self):
        with manage.exclusive("workload"):
            self.untouched()

    def test_an_old_protected_copy_counts_nothing_and_logs_once(self):
        (swap_off.INSTALLED/"run_maintenance.py").write_text("older")
        self.untouched()
        self.untouched()
        self.assertEqual(self.names(), ["not installed"])

    def test_each_off_switch_stops_only_its_own(self):
        (self.root/"power-restart-off").touch()
        self.untouched()
        self.assertEqual(restart.standing("board", time.time()), "off")
        (self.root/"power-restart-off").unlink()
        (self.root/"swap-recovery-off").touch()
        swap_recovery.save(dict(boards={}, pending=dict(board="other", boot="b", utc=0, tries=0), given_up=[]))
        self.step()
        self.assertEqual(self.operations, ["power-restart"])

    def swap_held(self):
        self.power.unlink()
        self.boot(self.row, mode="off")

    def test_swap_recovery_goes_first(self):
        swap_recovery.save(dict(boards={}, pending=dict(board="other", boot="b", utc=0, tries=0), given_up=[]))
        with patch.object(swap_recovery, "release"):
            self.untouched()
        swap_recovery.save(dict(boards={}, pending=None, given_up=[]))
        with patch.object(swap_recovery, "REBOOT") as thread:
            thread.is_alive.return_value = True
            self.untouched()

    def test_no_swap_recovery_starts_while_a_power_restart_is_pending(self):
        self.swap_held()
        restart.save(dict(restart.read(), pending=dict(board="other", boot="b", utc=time.time())))
        self.step()
        self.run.assert_not_called()
        self.assertFalse(self.drain.exists())
        (self.root/"power-restart-off").touch()
        self.step()
        self.assertEqual(self.operations, ["reboot"])

    def test_no_swap_recovery_starts_while_a_power_restart_thread_lives(self):
        self.swap_held()
        with patch.object(restart, "REBOOT") as thread:
            thread.is_alive.return_value = True
            self.step()
        self.run.assert_not_called()
        self.assertFalse(self.drain.exists())

    def test_a_fault_in_the_power_restart_does_not_stop_the_swap_recovery(self):
        self.swap_held()
        with patch.object(restart, "step", side_effect=ValueError("broken")), \
                patch.object(manage, "REPORTED", {}):
            self.step()
        self.assertEqual(self.operations, ["reboot"])
        self.assertEqual(self.drain.read_text(), cli.SWAP)


class Play(unittest.TestCase):
    def tasks(self):
        from seed_master import yaml
        play, = yaml.safe_load((manage.HERE/"maintenance.yml").read_text())
        return {t["name"]: t for t in play["tasks"]}

    def test_the_strict_check_still_applies_to_every_other_operation(self):
        tasks = self.tasks()
        strict = tasks["Require good power at the start of maintenance"]
        self.assertEqual(strict["when"],
                         "operation not in ['llama-stop', 'llama-purge'] and operation != 'power-restart'")
        self.assertIn("if not power_ok(", strict["ansible.builtin.command"]["stdin"])
        relaxed = tasks["Require no low voltage or throttling now before a power restart"]
        self.assertEqual(relaxed["when"], "operation == 'power-restart'")
        reboot = tasks["Reboot only the selected board and wait for the same SSH identity"]
        self.assertEqual(reboot["when"], "operation in ['reboot', 'power-restart']")
        names = list(tasks)
        self.assertLess(names.index(relaxed["name"]), names.index(reboot["name"]))

    def test_the_relaxed_check_passes_history_only(self):
        script = self.tasks()["Require no low voltage or throttling now before a power restart"]
        source = (manage.HERE/"power_window.py").read_text()
        check = script["ansible.builtin.command"]["stdin"].split("}}", 1)[1]
        for flags, passes in (("throttled=0x0", True), ("throttled=0x10000", True), ("throttled=0x50000", True),
                              ("throttled=0x50005", False), ("throttled=0x10001", False),
                              ("throttled=0x80008", False), ("", False)):
            with self.subTest(flags=flags), patch("subprocess.check_output", return_value=flags + "\n"):
                code = compile(source + check, "check", "exec")
                if passes:
                    exec(code, {})
                else:
                    self.assertRaises(SystemExit, exec, code, {})

    def test_the_protected_runner_takes_it_only_with_a_flashing_indicator(self):
        import run_maintenance
        proof = dict.fromkeys(("digest", "boot", "card", "serial", "address"), "x")
        for mode, operation, passes in (("flash", "power-restart", True), ("off", "power-restart", False),
                                        ("on", "power-restart", False), ("flash", "reboot", False),
                                        ("off", "reboot", True)):
            seen = dict(proof, verified=True, uid=0, mode=mode, lan="192.0.2.0/24")
            with (self.subTest(mode=mode, operation=operation), tempfile.TemporaryDirectory() as tmp,
                  patch.object(run_maintenance, "read", return_value=seen),
                  patch.object(run_maintenance, "check"),
                  patch.object(run_maintenance, "inventory", return_value={}),
                  patch.object(run_maintenance, "PRIVATE", Path(tmp)),
                  patch.dict("os.environ", CREDENTIALS_DIRECTORY=tmp),
                  patch.object(run_maintenance.subprocess, "call", return_value=0) as call):
                if passes:
                    run_maintenance.run("gb-0123456789ab", operation, [])
                else:
                    self.assertRaises(ValueError, run_maintenance.run, "gb-0123456789ab", operation, [])
                self.assertEqual(call.called, passes)


if __name__ == "__main__":
    unittest.main()

"""Turning swap off: the on-board script on a fake root, and the controller route with its refusals."""
from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import tempfile
import time
import types
import unittest
from unittest.mock import patch

import indicators
import maintenance_cli as cli
import manage
import spool
import swap_control as control
import swap_off
import threading
import swap_recovery

USED = 235 * 1024


class Board:
    """A fake root filesystem, with systemctl and swapoff acting on it."""

    def __init__(self, root, rpi=True, dphys=False, devices=("/dev/zram0",), used=USED, available=700000):
        self.root, self.calls, self.stuck = root, [], False
        self.used, self.available = used, available
        for name in ("proc", "etc/systemd/system", "usr/sbin", "usr/lib/systemd/system-generators"):
            (root/name).mkdir(parents=True)
        if rpi:
            (root/control.GENERATOR).touch()
        if dphys:
            (root/"usr/sbin/dphys-swapfile").touch()
        self.swaps(devices)

    def swaps(self, devices):
        (self.root/"proc/swaps").write_text("Filename Type Size Used Priority\n" + "".join(
            "%s partition 900000 %d 100\n" % (d, self.used) for d in devices))
        total = 900000 if devices else 0
        (self.root/"proc/meminfo").write_text("MemAvailable: %d kB\nSwapTotal: %d kB\nSwapFree: %d kB\n"
                                              % (self.available, total, total - self.used if devices else 0))

    def run(self, argv, check=True):
        self.calls.append(argv)
        units = self.root/"etc/systemd/system"
        if argv[0] == control.SWAPOFF and not self.stuck:
            self.swaps([d for d in control.active(self.root) if d != argv[1]])
        elif argv[1:2] == ["mask"]:
            for unit in argv[2:]:
                if not (units/unit).is_symlink():
                    (units/unit).symlink_to("/dev/null")
        elif argv[1:2] == ["unmask"]:
            for unit in argv[2:]:
                (units/unit).unlink()


class OnBoard(unittest.TestCase):
    def board(self, **kwargs):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        return Board(Path(tmp.name), **kwargs)

    def test_rpi_swap_off_persists_and_repeats_without_change(self):
        b = self.board()
        self.assertFalse(control.status(b.root)["kept_off"])
        first = control.off(b.root, b.run)
        self.assertEqual((first["changed"], first["active"], first["total_kib"], first["kept_off"]),
                         (True, [], 0, True))
        self.assertIn("Mechanism=none", (b.root/control.DROPIN).read_text())
        self.assertEqual((b.root/control.DROPIN).stat().st_mode & 0o777, 0o644)
        # The writeback timer requires the zram swap unit: it is stopped before swapoff, and masked.
        self.assertEqual(b.calls[0], [control.SYSTEMCTL, "stop", *control.WRITEBACK])
        self.assertTrue(control.masked(b.root, "rpi-zram-writeback.timer"))
        self.assertTrue(control.masked(b.root, "dev-zram0.swap"))
        count = len(b.calls)
        self.assertFalse(control.off(b.root, b.run)["changed"])
        self.assertEqual(len(b.calls), count)

    def test_dphys_is_disabled_and_masked(self):
        b = self.board(rpi=False, dphys=True, devices=("/var/swap",))
        self.assertTrue(control.off(b.root, b.run)["kept_off"])
        self.assertIn([control.SYSTEMCTL, "disable", control.DPHYS], b.calls)
        self.assertTrue(control.masked(b.root, control.DPHYS))
        self.assertFalse((b.root/control.DROPIN).exists())

    def test_refuses_before_any_change(self):
        cases = (
            (dict(available=USED + control.SPARE_KIB - 1), "", "not enough memory"),
            (dict(devices=("/dev/sda2",)), "", "unsupported"),
            (dict(rpi=False), "", "unsupported"),
            (dict(), "/dev/sda2 none swap sw 0 0\n", "fstab"),
        )
        for kwargs, fstab, why in cases:
            with self.subTest(why=why, kwargs=kwargs):
                b = self.board(**kwargs)
                (b.root/"etc/fstab").write_text(fstab)
                with self.assertRaisesRegex(control.Refused, why):
                    control.off(b.root, b.run)
                self.assertEqual(b.calls, [])
                self.assertFalse((b.root/control.DROPIN).exists())

    def test_enough_memory_at_the_boundary(self):
        b = self.board(available=USED + control.SPARE_KIB)
        self.assertEqual(control.off(b.root, b.run)["active"], [])

    def test_swap_still_active_fails(self):
        b = self.board()
        b.stuck = True
        with self.assertRaisesRegex(RuntimeError, "still active"):
            control.off(b.root, b.run)

    def test_swap_on_removes_only_what_off_added(self):
        b = self.board()
        control.off(b.root, b.run)
        back = control.on(b.root, b.run)
        self.assertEqual((back["changed"], back["reboot_needed"], back["ours"]), (True, True, False))
        self.assertFalse((b.root/control.DROPIN).exists())
        self.assertFalse(control.on(b.root, b.run)["changed"])
        other = b.root/control.DROPIN
        other.write_text("[Main]\nMechanism=zram\n")
        control.on(b.root, b.run)
        self.assertTrue(other.exists())

    def test_fixed_operations_only(self):
        b = self.board()
        for operation in ("swapoff", "rm", ""):
            self.assertRaises(SystemExit, control.main, operation, b.root)
        with patch.object(control.os, "geteuid", return_value=1000):
            self.assertRaises(SystemExit, control.main, "swap-off", b.root)
        self.assertEqual(control.main("status", b.root)["active"], ["/dev/zram0"])


class Route(unittest.TestCase):
    NAMES = ("a", "b", "c")

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = p = Path(tmp.name)
        for sub in ("snapshots", "seen", "managed", "drain", "power-hold", "verified", "requests", "jobs",
                    "installed"):
            (p/sub).mkdir()
        for mod in (cli, manage, indicators, spool, swap_off):
            self.enter(patch.object(mod, "POOL", p))
        self.enter(patch.object(indicators, "STATE", p))
        self.enter(patch.object(swap_off, "INSTALLED", p/"installed"))
        for name in swap_off.FILES:
            (p/"installed"/name).write_bytes((manage.HERE/name).read_bytes())
        self.db = {n: dict(name=n, address="192.0.2." + str(i), digest="pin", mac="mac", ssh="fixture")
                   for i, n in enumerate(self.NAMES, 10)}
        for mod in (cli, manage):
            self.enter(patch.object(mod, "roster", return_value=self.db))
        self.enter(patch.object(manage, "policy", return_value="published"))
        self.enter(patch.object(manage, "valid", side_effect=lambda rec, row, now: row["swap"] == 0))
        self.play = self.enter(patch.object(manage, "play", side_effect=self.check))
        self.run = self.enter(patch.object(swap_off.subprocess, "run", side_effect=self.root_play))
        self.swap = {n: "on" for n in self.NAMES}
        self.results, self.unreachable, self.ran = {}, set(), []
        (p/"admin.json").touch()
        for name in self.NAMES:
            self.board(name)

    def enter(self, mock):
        self.addCleanup(mock.stop)
        return mock.start()

    def board(self, name, mode="off", **facts):
        p, file = self.root, name + ".json"
        row = dict(dict(boot="first", card="card", serial="one", flags="throttled=0x0", temp="41000",
                        swap=5376, available=300000, worker="inactive"), **facts)
        (p/"snapshots"/file).write_text(json.dumps(row))
        (p/"verified"/file).write_text(json.dumps(dict(
            boot="first", card="card", serial="one", uid=0, verified=True,
            address=self.db[name]["address"], digest="pin", mode=mode)))
        (p/"seen"/file).write_text(json.dumps(dict(boot="first", checked_in=time.time())))
        (p/"managed"/file).write_text(json.dumps(dict(boot="first", policy="published",
                                                      smoke=dict(conditions=4))))

    def check(self, what, names, folder):
        self.assertEqual(what, "swap_check")
        ok = {n: 0 for n in names if n not in self.unreachable}
        for name in ok:
            kind = self.swap[name]
            (folder/(name+".json")).write_text(json.dumps(dict(
                active=["/dev/zram0"] if kind == "on" else [], total_kib=9 if kind == "on" else 0,
                kept_off=kind == "off", ours=kind == "off", used_kib=0)))
        return ok

    def root_play(self, argv, stdout, **kwargs):
        name, operation = argv[-2:]
        self.assertIn("RuntimeMaxSec=%d" % swap_off.TIMEOUT, argv)
        self.ran.append(name)
        self.assertEqual((self.root/"drain"/name).is_file(), True)     # never runs on an undrained board
        why = self.results.get(name)
        if why:
            stdout.write(('fatal: [%s]: FAILED! => {"rc": 1, "stderr": "%s"}\n' % (name, why)).encode())
            stdout.write(("%s : ok=4 changed=0 unreachable=0 failed=1\n" % name).encode())
            return types.SimpleNamespace(returncode=2)
        self.swap[name] = "off" if operation == "swap-off" else "unkept"
        stdout.write(("%s : ok=5 changed=1 unreachable=0 failed=0\n" % name).encode())
        return types.SimpleNamespace(returncode=0)

    def invoke(self, target="all", operation="swap-off"):
        out = io.StringIO()
        with patch("sys.argv", ["maintenance_cli", target, operation]), redirect_stdout(out):
            cli.main()
        return out.getvalue()

    def drain(self, name):
        path = self.root/"drain"/name
        return path.read_text() if path.exists() else None

    def test_fleet_turns_swap_off_and_a_second_run_skips(self):
        out = self.invoke()
        self.assertIn("swap-off: 3 done, 0 already done, 0 left out", out)
        self.assertEqual(sorted(self.ran), list(self.NAMES))
        self.assertEqual([self.drain(n) for n in self.NAMES], [None] * 3)
        self.ran.clear()
        self.assertIn("0 done, 3 already done", self.invoke())
        self.assertEqual(self.ran, [])

    def test_swap_only_hold_returns_by_the_ordinary_health_check_without_reboot(self):
        self.assertEqual(manage.state()["a"][0], "held")
        self.invoke("a")
        row = json.loads((self.root/"snapshots/a.json").read_text())
        (self.root/"snapshots/a.json").write_text(json.dumps(dict(row, swap=0)))   # the next snapshot
        self.assertEqual(manage.state()["a"][0], "ready")
        self.assertEqual(row["boot"], "first")

    def test_left_out_with_a_reason(self):
        (self.root/"power-hold/a").write_text("Power warning requiring inspection\n")
        (self.root/"drain/b").write_text("Operator hold\n")
        self.unreachable.add("c")
        out = self.invoke()
        for line in ("a: power hold", "b: drained by another hold", "c: unreachable", "3 left out"):
            self.assertIn(line, out)
        self.assertEqual(self.ran, [])
        self.assertEqual(self.drain("b"), "Operator hold\n")
        self.assertIsNone(self.drain("a"))
        self.assertEqual((self.root/"power-hold/a").read_text(), "Power warning requiring inspection\n")

    def test_other_refusals(self):
        cases = ((dict(temp="76000"), "temperature"), (dict(worker="active"), "queue running"),
                 (dict(mode="flash"), "PWR LED off"))
        for change, why in cases:
            with self.subTest(why=why):
                self.board("a", **change)
                with self.assertRaises(SystemExit):
                    self.invoke("a")
        self.board("a")
        with patch.object(cli, "unfinished_wave", return_value="request-1"):
            self.assertIn("unfinished wave of request request-1", self.invoke())
        self.assertEqual(self.ran, [])

    def test_memory_refusal_leaves_no_drain_and_clear_swap_still_applies(self):
        self.results["a"] = "SWAP-REFUSED: not enough memory: 1 KiB available"
        out = self.invoke()
        self.assertIn("a: not enough memory", out)
        self.assertIn("2 done", out)
        self.assertIsNone(self.drain("a"))
        self.assertEqual(manage.state()["a"][0], "held")

    def test_failure_keeps_the_drain_and_a_rerun_or_release_finishes(self):
        self.results["a"] = "SWAP-FAILED: swap is still active"
        with self.assertRaises(SystemExit):
            self.invoke("a")
        self.assertEqual(self.drain("a"), cli.SWAPOFF)
        self.assertIn(cli.SWAPOFF, cli.CREATED)
        del self.results["a"]
        self.assertIn("1 done", self.invoke("a"))
        self.assertIsNone(self.drain("a"))

    def test_power_warning_on_a_retained_drain_goes_to_power_recovery(self):
        (self.root/"drain/a").write_text(cli.SWAPOFF)
        (self.root/"power-hold/a").write_text("Power warning requiring inspection\n")
        self.assertIn("power hold stays", self.invoke("a", "release"))
        self.assertIsNone(self.drain("a"))

    def test_operator_maintenance_drain_stays_on_a_single_board(self):
        (self.root/"drain/a").write_text(cli.OWN)
        self.invoke("a")
        self.assertEqual(self.drain("a"), cli.OWN)

    def test_status_counts_without_locks_on_boards_or_root(self):
        self.swap.update(b="off", c="unkept")
        with manage.exclusive("workload"):                   # answers while a wave holds the lock
            out = self.invoke(operation="swap-status")
        for line in ("off and kept off: 1", "SWAP ACTIVE: 1", "would return after a reboot: 1", "not reached: 0"):
            self.assertIn(line, out)
        self.run.assert_not_called()

    def test_swap_on_only_where_swap_was_turned_off(self):
        self.swap.update(a="off")
        out = self.invoke(operation="swap-on")
        self.assertEqual(self.ran, ["a"])
        self.assertIn("next reboot", out)

    def test_waits_for_a_dispatch_to_drain_then_hands_the_lock_back(self):
        taken, release = threading.Event(), threading.Event()
        seen = []

        def dispatch():                 # What the Pi lane does: hold the lock until a command wants it.
            with manage.exclusive("workload"):
                taken.set()
                deadline = time.monotonic() + 30
                while not manage.lock_wanted() and time.monotonic() < deadline:
                    time.sleep(.05)
                seen.append((manage.lock_wanted(), list(self.ran)))
            release.set()
        lane = threading.Thread(target=dispatch)
        lane.start()
        self.assertTrue(taken.wait(5))
        with redirect_stderr(io.StringIO()):
            out = self.invoke()
        lane.join(5)
        self.assertEqual(seen, [(True, [])])        # asked first, ran nothing while the lock was held
        self.assertIn("3 done", out)
        self.assertFalse(manage.lock_wanted())
        with manage.exclusive("configure"), manage.exclusive("workload"):
            pass                                    # handed back

    def test_a_refused_command_hands_the_lock_back_too(self):
        (self.root/"lock-wanted").touch()
        (self.root/"installed/swap_control.py").write_text("old")
        with self.assertRaises(SystemExit):
            self.invoke()
        self.assertFalse(manage.lock_wanted())

    def test_swap_recovery_leaves_a_board_swap_off_holds_or_has_done(self):
        self.enter(patch.object(swap_recovery, "POOL", self.root))
        self.enter(patch.object(swap_recovery, "REBOOT", None))
        (self.root/"drain/a").write_text(cli.SWAPOFF)
        with redirect_stdout(io.StringIO()):
            self.invoke("b")                        # its snapshot still shows the old swap
        self.ran.clear()
        (self.root/"drain/c").write_text("Operator hold\n")
        self.assertEqual(manage.state()["b"][0], "held")
        with redirect_stdout(io.StringIO()):
            swap_recovery.step()
        self.assertEqual(self.ran, [])
        self.assertEqual(self.run.call_count, 1)    # swap-off's own, no reboot
        self.assertEqual(self.drain("a"), cli.SWAPOFF)
        self.assertIsNone(self.drain("b"))
        self.assertEqual(swap_recovery.read()["boards"], {})
        # A later boot is judged on its own snapshot, and swap-on withdraws the note.
        self.assertTrue(swap_recovery.turned_off("b", dict(boot="first")))
        self.assertFalse(swap_recovery.turned_off("b", dict(boot="second")))
        self.invoke("b", "swap-on")
        self.assertFalse((self.root/"swap-kept-off/b").exists())

    def test_busy_controller_changes_nothing(self):
        # A controller that can wait for the lock waits; this checks what happens when it cannot.
        with patch.object(cli, "when_free", lambda act: act(), create=True), \
                manage.exclusive("workload"), self.assertRaisesRegex(SystemExit, "Controller busy"):
            self.invoke()
        self.assertEqual(list((self.root/"drain").iterdir()), [])
        self.assertEqual(self.ran, [])

    def test_stale_protected_copy_refuses_before_any_drain(self):
        (self.root/"installed/swap_control.py").write_text("old")
        with self.assertRaisesRegex(SystemExit, "differs from this checkout"):
            self.invoke()
        self.assertEqual(list((self.root/"drain").iterdir()), [])
        self.assertEqual(self.ran, [])


class Play(unittest.TestCase):
    def test_root_task_and_installer(self):
        from seed_master import yaml
        play, = yaml.safe_load((manage.HERE/"maintenance.yml").read_text())
        task, = [t for t in play["tasks"] if "swap" in t["name"]]
        self.assertEqual(task["ansible.builtin.command"]["argv"],
                         ["/usr/bin/python3", "-I", "-B", "-", "{{ operation }}"])
        self.assertIn("/swap_control.py", task["ansible.builtin.command"]["stdin"])
        self.assertIn("swap_control.py", (manage.HERE/"setup-indicators").read_text())
        source = (manage.HERE/"swap_control.py").read_text()
        self.assertFalse("{{" in source or "{%" in source)


if __name__ == "__main__":
    unittest.main()

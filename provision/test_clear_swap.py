"""Exercise the swap-only hold route offline: drain, reboot through the playbook, release."""
from contextlib import redirect_stdout
import fcntl
import io
import json
import subprocess
from pathlib import Path
import tempfile
import time
import types
import unittest
from unittest.mock import patch

import indicators
import maintenance_cli as cli
import manage
import matrix_job
import spool

REQUEST = "1000000000000000000-000000000001"


class ClearSwap(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = p = Path(tmp.name)
        for sub in ("snapshots", "seen", "managed", "drain", "power-hold", "verified", "requests", "jobs"):
            (p/sub).mkdir()
        for mod in (cli, manage, indicators, spool):
            self.enter(patch.object(mod, "POOL", p))
        self.enter(patch.object(indicators, "STATE", p))
        self.board = dict(name="board", address="192.0.2.14", digest="pin", mac="mac", ssh="fixture")
        for mod in (cli, manage):
            self.enter(patch.object(mod, "roster", return_value={"board": self.board}))
        self.enter(patch.object(manage, "policy", return_value="published"))
        # Stand in for the full admission field list: swap plus one other field.
        self.enter(patch.object(manage, "valid", side_effect=lambda rec, row, now:
                                row["swap"] == 0 and row.get("field") == "good"))
        self.audit = self.enter(patch.object(manage, "audit", return_value=(p, ["board"])))
        self.play = self.enter(patch.object(manage, "play", return_value={"board": 0}))
        self.enter(patch.object(manage, "smoke_manifest", return_value=dict(digest="work")))
        self.enter(patch.object(manage, "smoke_receipt", return_value=dict(conditions=4)))
        self.run = self.enter(patch.object(cli.subprocess, "run", side_effect=self.reboot))
        self.reboots = True
        self.drain, self.power = p/"drain/board", p/"power-hold/board"
        (p/"admin.json").touch()
        self.row = dict(boot="first", card="card", serial="one", flags="throttled=0x0",
                        temp="41000", swap=5376, available=747000, field="good")
        self.set_boot(self.row)
        (p/"managed/board.json").write_text(json.dumps(dict(boot="first", policy="published",
                                                              smoke=dict(conditions=4))))

    def enter(self, mock):
        self.addCleanup(mock.stop)
        return mock.start()

    def set_boot(self, row, mode="off", checked=None):
        p = self.root
        (p/"snapshots/board.json").write_text(json.dumps(row))
        (p/"verified/board.json").write_text(json.dumps(dict(
            boot=row["boot"], card="card", serial="one", uid=0, verified=True,
            address=self.board["address"], digest="pin", mode=mode)))
        (p/"seen/board.json").write_text(json.dumps(dict(
            boot=row["boot"], checked_in=time.time() if checked is None else checked)))

    def reboot(self, argv, stdout, **kwargs):
        """The protected runner: record its argv, simulate a new boot that clears swap."""
        self.assertEqual(argv[-2:], ["board", "reboot"])
        if self.reboots:
            self.set_boot(dict(self.row, boot="second", swap=0))
            stdout.write(b"board : ok=8 changed=1 unreachable=0 failed=0 skipped=4\n")
            return types.SimpleNamespace(returncode=0)
        stdout.write(b"board : ok=3 changed=0 unreachable=1 failed=0 skipped=0\n")
        return types.SimpleNamespace(returncode=2)

    def invoke(self, action="clear-swap", target="board"):
        out = io.StringIO()
        with patch("sys.argv", ["maintenance_cli", target, action]), redirect_stdout(out):
            cli.main()
        return out.getvalue()

    def refused(self, why, action="clear-swap"):
        with self.assertRaises(SystemExit) as ctx:
            self.invoke(action)
        self.assertIn(why, str(ctx.exception.code))
        self.run.assert_not_called()

    def request(self, workload=matrix_job.WORKLOAD, status="running"):
        folder = self.root/"requests"/REQUEST
        folder.mkdir()
        (folder/"job").write_text(json.dumps(dict(id=REQUEST, status=status, attempts=1,
                                                  workload=workload, created=0, build="pin")))
        return self.root/"jobs"/(REQUEST + "-1")

    def wave(self, job, index, names, checked=True):
        folder = job/("wave-%04d" % index)
        folder.mkdir(parents=True)
        (folder/"plan").write_text(json.dumps(dict(assignments={n: dict(base="b") for n in names})))
        if checked:
            (folder/"checked").write_text("{}")

    def test_swap_only_board_drains_reboots_and_releases(self):
        self.assertEqual(manage.state()["board"][0], "held")
        self.assertIn("Ansible reboot passed.", self.invoke())
        self.assertEqual(self.drain.read_text(), cli.SWAP)
        record, = self.root.glob("maintenance-*/clear-swap")
        self.assertEqual(json.loads(record.read_text())["drain_created"], True)
        self.assertEqual(self.run.call_count, 1)
        self.assertEqual(manage.state()["board"][0], "drained")
        self.play.assert_not_called()
        self.assertIn("released", self.invoke("release"))
        self.assertFalse(self.drain.exists())
        self.assertEqual(json.loads((self.root/"managed/board.json").read_text())["boot"], "second")
        self.assertEqual(self.play.call_args.args[1], ["board"])
        self.assertEqual(manage.state()["board"][0], "ready")

    def test_failed_reboot_keeps_drain_and_retries_with_reboot(self):
        self.reboots = False
        self.assertRaises(SystemExit, self.invoke)
        self.assertEqual(self.drain.read_text(), cli.SWAP)
        self.refused_release_before_new_boot()
        self.reboots = True
        self.invoke("reboot")
        self.assertEqual(self.drain.read_text(), cli.SWAP)
        self.invoke("release")
        self.assertFalse(self.drain.exists())

    def refused_release_before_new_boot(self):
        # Same boot, swap still in use: the release health and admission checks hold the drain.
        self.audit.return_value = (self.root, [])
        self.assertRaises(SystemExit, self.invoke, "release")
        self.assertTrue(self.drain.exists())
        self.audit.return_value = (self.root, ["board"])

    def test_refuse_power_held_and_leave_marker_byte_identical(self):
        for content in (b"Power warning requiring inspection\n",
                        b"Prior firmware warning retained across reimaging\n"):
            self.power.write_bytes(content)
            self.refused("Power hold")
            self.refused("held", "release")
            self.assertEqual(self.power.read_bytes(), content)
            self.assertFalse(self.drain.exists())

    def test_power_hold_after_clear_hands_drain_to_power_recovery(self):
        # The live deadlock: clear-swap's reboot, then a boot-time under-voltage writes a power
        # hold. Release refuses a power-held board and recovery skips a drained one.
        self.invoke()
        warning = b"Power warning requiring inspection\n"
        self.power.write_bytes(warning)
        self.set_boot(dict(self.row, boot="second", swap=0, flags="throttled=0x50000"))
        self.assertEqual(indicators.release_markers("board", dict(self.row, boot="second")), [])
        self.assertIn("power hold stays", self.invoke("release"))
        self.assertFalse(self.drain.exists())
        self.assertEqual(self.power.read_bytes(), warning)          # never touched
        record, = self.root.glob("maintenance-*/swap-drain-handover")
        self.assertEqual(json.loads(record.read_text())["drain"], cli.SWAP)
        self.assertEqual((record.parent/"drain").read_text(), cli.SWAP)  # archived, not deleted
        self.play.assert_not_called()                                # no role run, no admission
        self.assertEqual(manage.state()["board"][0], "held")
        # Automatic power recovery can now archive the power hold on its own schedule.
        self.assertEqual(indicators.release_markers("board", dict(self.row, boot="second")), [self.power])

    def test_a_power_hold_after_the_memory_controller_change_is_handed_over_too(self):
        self.set_boot(dict(self.row, swap=0))

        def passed(argv, stdout, **kwargs):
            stdout.write(b"board : ok=5 changed=1 unreachable=0 failed=0\n")
            return types.SimpleNamespace(returncode=0)
        self.run.side_effect = passed
        self.invoke("cgroup-memory-on")
        self.assertEqual(self.drain.read_text(), cli.CGROUP)
        self.power.write_bytes(b"Power warning requiring inspection\n")
        self.assertIn("power hold stays", self.invoke("release"))
        self.assertFalse(self.drain.exists())
        self.assertTrue(self.power.exists())

    def test_handover_only_for_clear_swaps_own_drain(self):
        self.power.write_bytes(b"Power warning requiring inspection\n")
        for content in (cli.OWN, "Operator hold\n", "Previous power or maintenance hold. Retest after inspection.\n"):
            with self.subTest(content=content):
                self.drain.write_text(content)
                self.assertRaises(SystemExit, self.invoke, "release")
                self.assertEqual(self.drain.read_text(), content)
        self.assertEqual(list(self.root.glob("maintenance-*/swap-drain-handover")), [])

    def test_refuse_health_held_for_other_reasons(self):
        cases = (
            (dict(temp="76000"), "not only swap"),
            (dict(temp=""), "not only swap"),
            (dict(available=131072), "not only swap"),
            (dict(flags="throttled=0x50005"), "not only swap"),
            (dict(field="bad"), "another admission field"),
            (dict(swap=0, field="bad"), "Not held for swap"),
        )
        for change, why in cases:
            with self.subTest(change=change):
                self.set_boot(dict(self.row, **change))
                self.refused(why)
                self.assertFalse(self.drain.exists())

    def test_refuse_unadmitted_or_unproven_boot(self):
        self.set_boot(self.row, mode="flash")
        self.refused("administrative proof")
        self.set_boot(self.row)
        for applied in (dict(boot="older", policy="published", smoke=dict(conditions=4)),
                        dict(boot="first", policy="published")):
            (self.root/"managed/board.json").write_text(json.dumps(applied))
            self.refused("Not admitted")
        self.assertFalse(self.drain.exists())

    def test_accept_admission_under_an_earlier_policy(self):
        # A controller move changes the policy; held boards keep their receipt from before it.
        (self.root/"managed/board.json").write_text(json.dumps(
            dict(boot="first", policy="stale", smoke=dict(conditions=4))))
        self.invoke()
        self.assertEqual(self.drain.read_text(), cli.SWAP)

    def test_refuse_ready_offline_and_drained(self):
        self.set_boot(dict(self.row, swap=0))
        self.refused("Not held (ready)")
        self.set_boot(self.row, checked=time.time() - 3600)
        self.refused("Not held (offline)")
        self.set_boot(self.row)
        self.drain.write_text("Operator hold\n")
        self.refused("Not held (drained)")
        self.refused("Other hold", "release")
        self.assertEqual(self.drain.read_text(), "Operator hold\n")

    def test_refuse_board_in_unfinished_wave(self):
        job = self.request()
        self.wave(job, 0, ["board", "peer"])
        self.wave(job, 1, ["board"], checked=False)
        self.refused("Running request " + REQUEST)
        self.assertFalse(self.drain.exists())

    def test_refuse_board_in_current_wave_while_progress_assigned(self):
        job = self.request()
        self.wave(job, 0, ["board"])
        (job/"progress").write_text(json.dumps(dict(completed_bases=0, wave=1, assigned=1, total=792)))
        self.refused("Running request")

    def test_accept_board_only_in_finished_waves(self):
        job = self.request()
        self.wave(job, 0, ["board"])
        self.wave(job, 1, ["peer"], checked=False)
        (job/"progress").write_text(json.dumps(dict(completed_bases=3, wave=2, assigned=1, total=792)))
        self.invoke()
        self.assertEqual(self.drain.read_text(), cli.SWAP)

    def test_completed_matrix_does_not_block_but_other_running_work_does(self):
        job = self.request(status="completed")
        self.wave(job, 0, ["board"], checked=False)
        (self.root/"requests"/REQUEST/"job").write_text(json.dumps(dict(
            id=REQUEST, status="running", attempts=1, workload=spool.SYNTHETIC)))
        self.refused("Running request")
        (self.root/"requests"/REQUEST/"job").write_text(json.dumps(dict(
            id=REQUEST, status="completed", attempts=1, workload=matrix_job.WORKLOAD)))
        self.invoke()
        self.assertTrue(self.drain.exists())

    def general(self, soak=True):
        job = self.request(workload="mars-suite/modem-110-short")
        (self.root/"requests"/REQUEST/"job").write_text(json.dumps(dict(
            id=REQUEST, status="running", attempts=1, workload="mars-suite/modem-110-short",
            runner="general", soak=soak, created=0, build="pin")))
        return job

    def test_running_soak_blocks_only_boards_in_its_waves(self):
        job = self.general()
        self.wave(job, 0, ["board"])
        self.wave(job, 1, ["peer"], checked=False)
        (job/"progress").write_text(json.dumps(dict(completed=1, wave=2, assigned=0, total=274)))
        # The general runner's cleanup plans are not waves and never block.
        (job/"cleanup-x1").mkdir()
        (job/"cleanup-x1"/"plan").write_text(json.dumps(dict(assignments={"board": dict(boot="-")})))
        self.invoke()
        self.assertEqual(self.drain.read_text(), cli.SWAP)

    def test_running_general_request_blocks_a_board_in_its_unchecked_or_current_wave(self):
        for soak in (True, False):
            with self.subTest(soak=soak):
                job = self.general(soak)
                self.wave(job, 0, ["board"], checked=False)
                self.refused("Running request " + REQUEST)
                (job/"wave-0000"/"checked").write_text("{}")
                (job/"progress").write_text(json.dumps(dict(completed=0, wave=1, assigned=1, total=274)))
                self.refused("Running request " + REQUEST)
                import shutil
                shutil.rmtree(self.root/"requests"/REQUEST)
                shutil.rmtree(job)

    def test_paused_soak_does_not_block(self):
        job = self.general()
        self.wave(job, 0, ["board"])
        # Stale progress from the wave in flight when the primary preempted it.
        (job/"progress").write_text(json.dumps(dict(completed=0, wave=1, assigned=1, total=274)))
        (job/"paused").write_text("{}")
        self.invoke()
        self.assertEqual(self.drain.read_text(), cli.SWAP)

    def test_paused_soak_with_wave_left_by_a_restart_still_blocks(self):
        job = self.general()
        self.wave(job, 0, ["board"], checked=False)
        (job/"paused").write_text("{}")
        self.refused("Running request " + REQUEST)

    def test_a_reboot_that_never_returns_is_given_up_on_with_the_drain_kept(self):
        def hang(argv, stdout, timeout=None, **kwargs):
            self.assertEqual(timeout, cli.REBOOT_TIMEOUT)
            raise subprocess.TimeoutExpired(argv, timeout)
        self.run.side_effect = hang
        with self.assertRaises(SystemExit) as ctx:
            self.invoke()
        self.assertIn("timed out", str(ctx.exception.code))
        self.assertEqual(self.drain.read_text(), cli.SWAP)

    def test_busy_controller_is_a_clear_refusal(self):
        with (self.root/"workload.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            with patch.object(manage, "LOCK_WAIT", 0):
                self.refused("Controller busy")
        self.assertFalse(self.drain.exists())


if __name__ == "__main__":
    unittest.main()

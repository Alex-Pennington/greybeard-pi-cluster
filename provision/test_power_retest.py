"""Exercise the single-board inspection path without any live equipment."""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

import indicators
import maintenance_cli as cli
import manage


class PowerRecovery(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = p = Path(tmp.name)
        for sub in ("snapshots", "seen", "managed", "drain", "power-hold", "verified", "incoming",
                    "previous-commission/snapshots", "previous-commission/drain"):
            (p/sub).mkdir(parents=True)
        for mod in (cli, manage, indicators):
            self.enter(patch.object(mod, "POOL", p))
        self.enter(patch.object(indicators, "STATE", p))
        self.board = dict(name="board", address="192.0.2.14", digest="pin", mac="mac", ssh="fixture")
        self.row = dict(boot="new", card="card", serial="one", flags="throttled=0x0",
                        temp="32000", swap=0, available=400000)
        self.proof = dict(boot="new", card="card", serial="one", flags="throttled=0x0", uid=0,
                          verified=True, address=self.board["address"], digest="pin", mode="flash")
        for mod in (cli, manage):
            self.enter(patch.object(mod, "roster", return_value={"board": self.board}))
        self.enter(patch.object(indicators, "records", return_value=[self.board]))
        self.enter(patch.object(manage, "policy", return_value="published"))
        self.enter(patch.object(manage, "valid", return_value=True))
        self.audit = self.enter(patch.object(manage, "audit", return_value=(p, ["board"])))
        self.play = self.enter(patch.object(manage, "play", return_value={"board": 0}))
        self.enter(patch.object(manage, "smoke_manifest", return_value=dict(digest="work")))
        self.smoke = self.enter(patch.object(manage, "smoke_receipt", return_value=dict(conditions=4)))
        self.power, self.drain = p/"power-hold/board", p/"drain/board"
        self.power.write_text("Power warning requiring inspection\n")
        (p/"admin.json").touch()
        (p/"release").write_text(json.dumps(dict(policy="published")))
        (p/"snapshots/board.json").write_text(json.dumps(self.row))
        (p/"verified/board.json").write_text(json.dumps(self.proof))
        (p/"seen/board.json").write_text(json.dumps(dict(boot="new", checked_in=time.time())))

    def enter(self, mock):
        self.addCleanup(mock.stop)
        return mock.start()

    def invoke(self, target="board", action="power-inspected"):
        with patch("sys.argv", ["maintenance_cli", target, action]), redirect_stdout(io.StringIO()):
            cli.main()

    def test_retest_keeps_board_excluded_until_fresh_admin_proof(self):
        self.invoke()
        self.assertEqual(self.audit.call_count, 2)
        self.assertEqual(self.play.call_args.args[1], ["board"])
        self.assertEqual(self.smoke.call_args.args[1:3], ("board", "new"))
        self.assertFalse(self.power.exists())
        self.assertEqual(manage.state()["board"][0], "awaiting_admin")
        indicators.send()
        self.assertEqual(indicators.read(self.root/"incoming/board.json")["mode"], "off")
        (self.root/"verified/board.json").write_text(json.dumps(dict(self.proof, mode="off")))
        self.assertEqual(manage.state()["board"][0], "ready")

    def test_reject_unrelated_drain_lease_or_ordinary_release(self):
        self.assertRaises(SystemExit, self.invoke, self.board["address"])
        self.assertRaises(SystemExit, self.invoke, "board", "release")
        self.drain.write_text("Operator hold")
        self.assertRaises(SystemExit, self.invoke)
        self.assertEqual(self.drain.read_text(), "Operator hold")
        self.assertTrue(self.power.exists())
        self.play.assert_not_called()

    def test_refuse_bad_firmware_or_unverified_start(self):
        for proof in (dict(flags="throttled=0x50000"), dict(mode="off"), dict(boot="wrong")):
            (self.root/"verified/board.json").write_text(json.dumps(dict(self.proof, **proof)))
            self.assertRaises(SystemExit, self.invoke)
            self.assertTrue(self.power.exists())
        self.play.assert_not_called()

    def test_hold_survives_failed_health_and_changed_boot(self):
        self.audit.side_effect = [(self.root, []), (self.root, ["board"]), (self.root, [])]
        self.assertRaises(SystemExit, self.invoke)
        self.play.assert_not_called()
        self.assertRaises(SystemExit, self.invoke)
        self.assertTrue(self.power.exists())
        self.audit.side_effect = None

        def reboot(*args):
            (self.root/"snapshots/board.json").write_text(json.dumps(dict(self.row, boot="restarted")))
            return dict(conditions=4)
        self.smoke.side_effect = reboot
        self.assertRaises(SystemExit, self.invoke)
        self.assertTrue(self.power.exists())
        self.assertFalse((self.root/"managed/board.json").exists())

    def test_previous_power_hold_checks_serial_and_prior_drains(self):
        self.power.write_text("Prior firmware warning retained across reimaging\n")
        self.drain.write_text("Previous power or maintenance hold. Retest after inspection.\n")
        prev = self.root/"previous-commission"
        old = dict(boot="old", serial="other", flags="throttled=0x50000")
        (prev/"snapshots/board.json").write_text(json.dumps(old))
        self.assertRaises(SystemExit, self.invoke)
        (prev/"snapshots/board.json").write_text(json.dumps(dict(old, serial="one")))
        (prev/"drain/board").write_text("Other reason")
        self.assertRaises(SystemExit, self.invoke)
        (prev/"drain/board").unlink()
        self.invoke()
        self.assertFalse(self.power.exists())
        self.assertFalse(self.drain.exists())
        self.assertEqual(len(list(self.root.glob("return-*/power-hold"))), 1)
        self.assertEqual(len(list(self.root.glob("return-*/drain"))), 1)

    def test_normal_maintenance_release_still_requires_its_own_hold(self):
        self.power.unlink()
        (self.root/"verified/board.json").write_text(json.dumps(dict(self.proof, mode="off")))
        self.drain.write_text("Ansible maintenance\n")
        self.invoke(action="release")
        self.assertFalse(self.drain.exists())
        self.assertEqual(manage.state()["board"][0], "ready")

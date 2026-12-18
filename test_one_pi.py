import argparse
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import one_pi


class AuditTest(unittest.TestCase):
    @patch("one_pi.subprocess.run")
    def test_pinned(self, run):
        with self.assertRaises(ValueError):
            one_pi.collect("pi01", identity="id")
        run.assert_not_called()
        run.return_value.stdout = b"{}"
        with self.assertRaises(ValueError):
            one_pi.collect("pi01", identity="id", known_hosts="pins")
        cmd = run.call_args.args[0]
        for option in ("-oStrictHostKeyChecking=yes", "-oUserKnownHostsFile=pins",
                       "-oIdentitiesOnly=yes", "-oHostKeyAlgorithms=ssh-ed25519"):
            self.assertIn(option, cmd)

    def test_swap_table(self):
        from reference.audit import swap_devices
        self.assertIsNone(swap_devices(None))
        self.assertEqual(swap_devices("Filename Type Size Used Priority\n"), "")
        self.assertEqual(swap_devices("Filename Type\n/dev/zram0 partition\n/var/swap file"),
                         "/dev/zram0\n/var/swap")

    def test_reject_targets(self):
        for bad in ("-oProxyCommand=x", "one two", "one,two", "pi@-o", "pi*", ""):
            with self.assertRaises(argparse.ArgumentTypeError):
                one_pi.destination(bad)

    @patch("one_pi.subprocess.run")
    def test_one(self, run):
        row = dict(model="Raspberry Pi 5 Model B Rev 1.0", memory_KiB={"MemTotal": 900000},
                   needs_review=["clock_sync"])
        run.return_value.stdout = json.dumps(row).encode()
        self.assertEqual(one_pi.collect("lab@pi01"), row)
        run.assert_called_once()
        command = run.call_args.args[0]
        self.assertEqual(command[-2:], ["lab@pi01", "python3 -I -B -"])
        self.assertIn("-oStrictHostKeyChecking=yes", command)
        self.assertTrue(run.call_args.kwargs["check"])
        self.assertEqual(run.call_args.kwargs["input"], one_pi.PROBE.read_bytes())
        with tempfile.TemporaryDirectory() as d:
            path = Path(one_pi.save(row, Path(d) / "local"))
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(json.loads(path.read_text()), row)

    @patch("one_pi.subprocess.run")
    def test_failures(self, run):
        for payload in (b"not JSON", b'{"model":"PC"}', b'{}'):
            run.return_value.stdout = payload
            with self.assertRaises(ValueError):
                one_pi.collect("pi01")
        run.side_effect = subprocess.CalledProcessError(255, "ssh")
        with self.assertRaises(subprocess.CalledProcessError):
            one_pi.collect("pi01")


if __name__ == "__main__":
    unittest.main()

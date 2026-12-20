"""Offline master and per-board initialization controls."""
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

import build_master as master
import clone_firstboot as first


class Master(unittest.TestCase):
    def test_common_configuration(self):
        config = master.initialization("worker", "ssh-ed25519 placeholder")
        self.assertNotIn("hostname", config)
        self.assertNotIn("ssh_keys", config)
        self.assertNotIn("password", config)
        self.assertTrue(config["preserve_hostname"])
        self.assertFalse(config["ssh_pwauth"])
        self.assertTrue(config["disable_root"])
        self.assertTrue(config["users"][0]["lock_passwd"])
        self.assertNotIn("sudo", config["users"][0])
        self.assertEqual(config["runcmd"][0][-1], master.INIT)

    def test_reject_unsafe_identity(self):
        for name in ("root", "Name", "worker\nadmin", "user#"):
            self.assertRaises(ValueError, master.initialization, name, "ssh-ed25519 placeholder")
        self.assertRaises(ValueError, master.initialization, "worker", "bad-input")

    def test_dhcp_and_name_fallback(self):
        self.assertEqual(first.board_name("nodea.example", ""), "nodea")
        a = first.board_name("localhost", "02:00:00:00:00:01")
        b = first.board_name("raspberrypi", "02:00:00:00:00:02")
        self.assertRegex(a, r"^gb-[0-9a-f]{12}$")
        self.assertNotEqual(a, b)
        self.assertEqual(a, first.board_name("debian", "02:00:00:00:00:01\n"))
        for bad in ("", "not a valid address", "ff:ff:ff:ff:ff:ff", "00:00:00:00:00:00"):
            self.assertRaises(ValueError, first.board_name, "localhost", bad)

    def test_hosts_repeat(self):
        old = "127.0.0.1 localhost\n127.0.1.1 old-name\n::1 localhost\n"
        updated = first.hosts_text(old, "worker")
        self.assertNotIn("old-name", updated)
        self.assertIn("::1 localhost", updated)
        self.assertEqual(updated, first.hosts_text(updated, "worker"))

    def test_package_identity(self):
        raw = (b"Package: example\nStatus: install ok installed\n"
               b"Architecture: arm64\nVersion: 2:1.0\n")
        self.assertEqual(master.packages(raw), {"example|arm64": "2:1.0"})
        self.assertRaises(ValueError, master.packages, raw + b"\n" + raw)
        self.assertEqual(master.packages(raw.replace(b"installed", b"unpacked")), {})

    def test_no_special_inputs(self):
        with tempfile.TemporaryDirectory() as folder, patch("build_master.run") as run:
            source = Path(folder)/"mock"
            source.write_text("stub")
            link = Path(folder)/"link"
            link.symlink_to(source)
            out = Path(folder)/"output"
            for candidate in (link, Path(folder), source):
                self.assertRaises(ValueError, master.build, candidate, source, source, out)
                self.assertFalse(out.exists())
            run.assert_not_called()

    def test_update_manifest_and_offline_install(self):
        from hashlib import sha256
        import json
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            file = directory / "example.deb"
            file.write_bytes(b"original")
            manifest = directory / "packages.json"
            record = {"sha256": sha256(file.read_bytes()).hexdigest(), "version": "1.0"}
            manifest.write_text(json.dumps({"example": record}))
            with patch("clone_firstboot.subprocess.run") as dpkg, \
                    patch("clone_firstboot.subprocess.check_output") as query:
                file.write_bytes(b"changed")
                self.assertRaises(ValueError, first.install_updates, directory)
                dpkg.assert_not_called()
                file.write_bytes(b"original")
                query.return_value = "install ok installed|arm64|0.9"
                self.assertRaises(RuntimeError, first.install_updates, directory)
                self.assertFalse((directory / "installed").exists())
                query.side_effect = ["install ok installed|arm64|1.0", b""]
                first.install_updates(directory)
                self.assertEqual(dpkg.call_args.args[0][-1], str(file))
                self.assertEqual((directory / "installed").read_text(), "verified\n")
                self.assertFalse(file.exists())

    def test_dirty_boot_flag_must_match_backup(self):
        import struct
        from subprocess import CompletedProcess
        from contextlib import redirect_stdout
        from io import StringIO
        with tempfile.TemporaryDirectory() as folder, patch("build_master.run") as call, \
                patch("build_master.subprocess.run") as fsck:
            call.return_value = b" /dev/loop-test\n"
            file = Path(folder) / "image"
            primary = bytearray(512)
            struct.pack_into("<H", primary, 50, 6)
            backup = primary.copy()
            primary[65] = 1
            file.write_bytes(primary + bytes(512 * 5) + backup)
            dirty = CompletedProcess([], 1, b"Dirty bit is set.")
            def repair(*args, **kw):
                if "-n" in args[0]:
                    return dirty
                with file.open("r+b") as output:
                    output.write(backup)
                return CompletedProcess([], 1)
            fsck.side_effect = repair
            with redirect_stdout(StringIO()):
                master.check_boot(file, 0, 512 * 7)
            self.assertEqual(fsck.call_count, 2)
            self.assertEqual(file.read_bytes()[:512], backup)
            primary[70] = 1
            file.write_bytes(primary + bytes(512 * 5) + backup)
            fsck.reset_mock()
            self.assertRaises(ValueError, master.check_boot, file, 0, 512 * 7)
            self.assertEqual(fsck.call_count, 1)
            self.assertIn("-n", fsck.call_args.args[0])
            self.assertEqual(file.read_bytes()[:512], primary)

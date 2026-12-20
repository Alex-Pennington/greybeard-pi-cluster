"""Offline scope, identity, media release and ejection safeguards."""
import copy
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

import duplicate as dup


def example():
    rows = []
    for i in range(16):
        rows.append(dict(device=dict(name=f"device-{i}", diskseq=i+20, major_minor=f"8:{i}",
                                     port=f"2-9.{i//4+1}.{i%4+1}"), reported_address=str(i)))
    ports = [r["device"]["port"] for r in rows]
    previous = [dict(device=dict(diskseq=i)) for i in range(16)]
    remaining = {str(i) for i in range(16)}
    return rows, ports, previous, remaining


class Duplicator(unittest.TestCase):
    def test_one_record_per_slot(self):
        rows, ports, previous, remaining = example()
        dup.check_set(rows, ports, previous, remaining)
        for field in ("name", "diskseq", "port", "major_minor"):
            broken = copy.deepcopy(rows)
            broken[2]["device"][field] = broken[1]["device"][field]
            self.assertRaises(ValueError, dup.check_set, broken, ports, previous, remaining)
        self.assertRaises(ValueError, dup.check_set, rows[:-1], ports, previous, remaining)

    def test_no_reusing_other_media(self):
        rows, ports, previous, remaining = example()
        rows[0]["device"]["diskseq"] = 1
        self.assertRaises(ValueError, dup.check_set, rows, ports, previous, remaining)
        rows[0]["device"]["diskseq"] = 20
        rows[1]["reported_address"] = rows[0]["reported_address"]
        self.assertRaises(ValueError, dup.check_set, rows, ports, previous, remaining)
        rows[1]["reported_address"] = "unknown card"
        self.assertRaises(ValueError, dup.check_set, rows, ports, previous, remaining)

    def test_exact_length_and_digest(self):
        _, ports, _, _ = example()
        disks = list(zip(ports, range(16)))
        sealed = dict(sha256="test", bytes=4097)
        good = [dict(port=port, match=True, **sealed) for port in ports]
        self.assertTrue(dup.full_match(good, disks, sealed))
        for change in (dict(sha256="bad"), dict(match=False), dict(bytes=4096),
                       dict(port=ports[1]), dict(port="unknown")):
            self.assertFalse(dup.full_match([dict(good[0], **change)]+good[1:], disks, sealed))
        self.assertFalse(dup.full_match(good[:-1], disks, sealed))

    def test_needs_all_ejections(self):
        _, ports, _, _ = example()
        good = [dict(port=port, exit=0) for port in ports]
        self.assertTrue(dup.all_ejected(good, ports))
        self.assertFalse(dup.all_ejected([dict(good[0], exit=1)]+good[1:], ports))
        self.assertFalse(dup.all_ejected(good[:-1]+[good[0]], ports))

    def test_partition_bounds(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "test-disk"
            raw = bytearray(512)
            path.write_bytes(raw)
            self.assertRaises(ValueError, dup.layout, path)
            raw[510:] = b"\x55\xaa"
            struct.pack_into("<II", raw, 454, 20, 4)
            struct.pack_into("<II", raw, 470, 24, 7)
            path.write_bytes(raw)
            self.assertEqual(dup.layout(path), ((10240, 2048), (12288, 3584)))

    def test_refuse_unrelated_mount(self):
        with patch.object(dup, "mounts", return_value={"disk1": ["/boot"]}), \
                patch.object(dup, "command") as run:
            self.assertRaises(ValueError, dup.unmount, dict(port="slot"))
            run.assert_not_called()

    def test_final_guard_prevents_second_write(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(dup, "command") as run, \
                patch.object(dup, "intake") as intake:
            base = Path(tmp)
            (base / "tray-03").mkdir()
            (base / "tray-03/batch-started.json").write_text("{}")
            self.assertRaises(ValueError, dup.write_batch, 3, base, None, "pin")
            run.assert_not_called()
            intake.assert_not_called()

    def test_factory_signature(self):
        cfg = b"dtoverlay=gpio-shutdown,gpio_pin=21\r\n"
        release = b"VERSION_CODENAME=buster\n"
        original = b"static ip_address=192.0.2.20/24\n"
        pub = b"ssh-ed25519 fixture\n"
        ref = dict(boot_config_sha256=dup.hashlib.sha256(cfg.replace(b"\r", b"")).hexdigest(),
                   public_identity=dup.hashlib.sha256(b"fixture").hexdigest())
        with patch.object(dup, "command", side_effect=[cfg, release, original, pub]):
            profile = dup.factory_profile(dict(name="fixture"), ref)
            self.assertEqual(profile["reported_address"], "192.0.2.20")
            self.assertNotIn("public", profile)
        with patch.object(dup, "command", side_effect=[cfg, release, b"interface eth0\n", pub]):
            self.assertEqual(dup.factory_profile(dict(name="fixture"), ref)["reported_address"], "")
        for new in ([cfg, release, original, b"ssh-ed25519 other\n"],
                    [cfg, b"VERSION_CODENAME=other", original, pub],
                    [cfg, release, original*2, pub]):
            with patch.object(dup, "command", side_effect=new):
                self.assertRaises(ValueError, dup.factory_profile, dict(name="fixture"), ref)


if __name__ == "__main__":
    unittest.main()

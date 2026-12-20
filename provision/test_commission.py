"""No live board, lamp, card, account or credential required."""
import base64
import configparser
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

import commission_cards
import indicator_controller as admin
import indicators
import inventory
import manage
import power_led
import seed_master
from seed_master import admin_profile as policy


def example_key(tag):
    wire = b"\0\0\0\x0bssh-ed25519\0\0\0\x20" + bytes([tag]) * 32
    return "ssh-ed25519 " + base64.b64encode(wire).decode()


def candidate():
    user = dict(users=[dict(name="operator", lock_passwd=True, ssh_authorized_keys=[example_key(1)])],
                ssh_pwauth=False, disable_root=True,
                runcmd=[["/usr/bin/python3", "-I", "-B", "/usr/local/lib/greybeard/clone_firstboot.py"]])
    values = dict(lan="192.0.2.0/24", operator=example_key(2), maintenance=example_key(3))
    settings = json.dumps(dict(ca="test", endpoints=["example.invalid"], invitation="a"*64))
    return seed_master.seed(user, settings, values)


class AdminTests(unittest.TestCase):
    def test_release_includes_both_dedicated_authorizations(self):
        c = candidate()
        self.assertTrue(policy.approved(c))
        self.assertTrue(c["runcmd"][0][-1].endswith("/boot_admin.py"))
        self.assertTrue(c["users"][0]["lock_passwd"])
        self.assertFalse(c["ssh_pwauth"])
        self.assertNotIn("sudo", c["users"][0])
        row, = [v for v in c["write_files"] if v["path"] == policy.AUTH]
        self.assertEqual(row["permissions"], "0600")
        self.assertEqual(row["owner"], "root:root")
        self.assertNotIn(example_key(1), row["content"])
        self.assertIn(example_key(2), row["content"])
        self.assertIn(example_key(3), row["content"])

    def test_reboot_uses_noninteractive_maintenance_ssh(self):
        config = configparser.ConfigParser()
        config.read(Path(__file__).with_name("admin-ansible.cfg"))
        self.assertFalse(config.getboolean("ssh_connection", "usetty", fallback=True))
        self.assertTrue(config.getboolean("defaults", "host_key_checking"))

    def test_prohibit_drift_in_root_policy(self):
        for field, value in (("permissions", "0666"), ("owner", "operator"), ("content", "PermitRootLogin yes")):
            c = candidate()
            row, = [v for v in c["write_files"] if v["path"] == policy.DROPIN]
            row[field] = value
            self.assertFalse(policy.approved(c))
        c = candidate()
        c["users"][0]["ssh_authorized_keys"] = [example_key(3)]
        self.assertFalse(policy.approved(c))
        c = candidate()
        c["write_files"].append(dict(path="/root/.ssh/authorized_keys"))
        self.assertFalse(policy.approved(c))

    def test_restrict_key_type_and_scope(self):
        for bad in ("", "root", example_key(1)+"\n", example_key(1)+" comment"):
            self.assertRaises(ValueError, policy.public, bad)
        for subnet in ("0.0.0.0/0", "127.0.0.0/8", "8.8.8.0/24"):
            self.assertRaises(ValueError, policy.files, dict(lan=subnet), [])

    def test_request_binding_and_strict_ssh(self):
        import hashlib
        k = example_key(4)
        digest = "SHA256:" + base64.b64encode(hashlib.sha256(
            base64.b64decode(k.split()[1])).digest()).decode().rstrip("=")
        mac = "02:00:00:00:00:11"
        name = inventory.node_name(mac)
        r = dict(boot="c"*8+"-dddd"*3+"-"+"f"*12, card="9"*32, serial="a"*16, name=name,
                 digest=digest, ssh=k, mode="flash", address="192.0.2.20", mac=mac)
        cfg = dict(lan="192.0.2.0/24", previous={name: r["serial"]})
        admin.check(r, name, cfg)
        for bad in (dict(serial="b"*16), dict(address="192.0.2.255"), dict(mode="test"),
                    dict(address="192.0.3.55"), dict(ssh=example_key(1)), dict(boot="bad"),
                    dict(ansible_connection="local"), dict(digest="fake")):
            self.assertRaises(ValueError, admin.check, dict(r, **bad), name, cfg)
        inv = admin.inventory({name:r}, Path("/tmp/fake"), Path("/tmp/fixture"))
        var = inv["workers"]["hosts"][name]
        self.assertEqual(var["ansible_user"], "root")
        self.assertIn("StrictHostKeyChecking=yes", var["ansible_ssh_args"])
        self.assertIn("HostKeyAlias="+name, var["ansible_ssh_args"])

    def test_earlier_boot_cannot_unlock_first_job(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            p = root / "verified"
            p.mkdir()
            r = dict(name="test", digest="test", address="192.0.2.20")
            row = dict(boot="current", serial="board", card="one")
            proof = dict(**r, **row, verified=True, uid=0, mode="off")
            (p/"test.json").write_text(json.dumps(proof))
            with patch.object(indicators, "STATE", root):
                self.assertEqual(indicators.confirmed(r, row), proof)
                for bad in (dict(boot="prior"), dict(serial="other"), dict(card="two")):
                    self.assertFalse(indicators.confirmed(r, dict(row, **bad)))
                self.assertFalse(indicators.confirmed(dict(r, digest="changed"), row))

    def test_admission_waits_for_off(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            (p/"admin.json").write_text("{}")
            (p/"seen").mkdir()
            (p/"snapshots").mkdir()
            (p/"seen/node.json").write_text(json.dumps(dict(boot="current", checked_in=time.time())))
            row = dict(boot="current", flags="throttled=0x0", temp="36000", swap=0, available=450000)
            (p/"snapshots/node.json").write_text(json.dumps(row))
            with patch.object(manage, "POOL", p), patch.object(manage, "policy", return_value="x"), \
                    patch.object(manage, "roster", return_value={"node": {}}), \
                    patch.object(indicators, "confirmed") as confirm:
                confirm.return_value = {}
                self.assertEqual(manage.state()["node"][0], "awaiting_admin")
                confirm.return_value = dict(mode="off")
                self.assertEqual(manage.state()["node"][0], "pending")
                (p/"power-hold").mkdir()
                (p/"power-hold/node").touch()
                self.assertEqual(manage.state()["node"][0], "held")


class PowerTests(unittest.TestCase):
    def test_inspected_clean_flash_does_not_recreate_the_hold(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            for sub in ("snapshots", "seen", "power-hold", "verified", "incoming"):
                (p/sub).mkdir()
            (p/"admin.json").touch()
            rec = dict(name="board", address="192.0.2.11", mac="test", ssh="test", digest="test")
            row = dict(boot="now", serial="test", card="test", flags="throttled=0x0")
            proof = dict(**row, uid=0, verified=True, address=rec["address"], digest="test", mode="flash")
            hold = p/"power-hold/board"
            hold.write_text("Power warning requiring inspection\n")
            (p/"snapshots/board.json").write_text(json.dumps(row))
            (p/"seen/board.json").write_text(json.dumps(dict(boot="now", checked_in=time.time())))
            (p/"verified/board.json").write_text(json.dumps(proof))
            with patch.object(indicators, "POOL", p), patch.object(indicators, "STATE", p), \
                    patch.object(indicators, "records", return_value=[rec]):
                indicators.send()
                self.assertTrue(hold.exists())
                self.assertFalse((p/"incoming/board.json").exists())
                hold.rename(p/"inspected")
                indicators.send()
                self.assertFalse(hold.exists())
                self.assertEqual(indicators.read(p/"incoming/board.json")["mode"], "off")
                proof["flags"] = "throttled=0x50000"
                (p/"verified/board.json").write_text(json.dumps(proof))
                indicators.send()
                self.assertTrue(hold.exists())

    def test_modes(self):
        for mask, expected in ((0, "off"), (1, "flash"), (0x50000, "flash"), (0x50005, "flash"),
                               (0x80000, "on"), (0x20002, "on")):
            self.assertEqual(indicators.display_mode(dict(flags=f"throttled={mask:#x}"), False), expected)
        self.assertEqual(indicators.display_mode(dict(flags="throttled=0x0"), True), "flash")
        self.assertEqual(indicators.display_mode({}, False), "on")

    def test_light_changes_and_readback(self):
        states = dict(trigger="[default-on] timer none", brightness="1", delay_on="50", delay_off="50")
        def write(path, text):
            self.assertEqual(path.parent.name, "PWR")
            s = text.strip()
            states[path.name] = f"[{s}]" if path.name == "trigger" else s
        with patch.object(Path, "write_text", write), patch.object(power_led, "read", lambda p: states[p.name]):
            led = Path("/test/PWR")
            power_led.display(led, "off")
            self.assertEqual(states["brightness"], "0")
            self.assertEqual(states["trigger"], "[none]")
            power_led.display(led, "flash")
            self.assertEqual(states["trigger"], "[timer]")
            self.assertEqual((states["delay_on"], states["delay_off"]), ("400", "600"))
            power_led.display(led, "off")
            self.assertEqual(states["brightness"], "0")

    def test_disallow_wrong_boot_before_touching_led(self):
        with patch.object(power_led.os, "geteuid", return_value=0), patch.object(power_led, "read", return_value="stale"), \
                patch.object(power_led, "display") as show:
            self.assertRaises(RuntimeError, power_led.main, "fresh", "board", "card", "off")
            show.assert_not_called()

    def test_live_flag_overrides_old_request(self):
        def read(path):
            return next(v for k,v in (("boot_id", "fresh"), ("serial-number", "board"),
                                       ("cid", "card"), ("ssh-policy", "verified")) if str(path).endswith(k))
        output = io.StringIO()
        with patch.object(power_led.os, "geteuid", return_value=0), patch.object(power_led, "read", read), \
                patch.object(power_led.subprocess, "check_output", return_value="throttled=0x1"), \
                patch.object(power_led, "display") as show, redirect_stdout(output):
            power_led.main("fresh", "board", "card", "off")
            self.assertEqual(show.call_args.args[1], "flash")
            self.assertEqual(json.loads(output.getvalue())["mode"], "flash")


class FreshCards(unittest.TestCase):
    def test_require_complete_tray_no_reuse(self):
        ports = [f"reader-{x}" for x in range(16)]
        rows = [dict(device=dict(name=str(i), major_minor=i, port=p, diskseq=2+i),
                     prior_identity=str(i)) for i,p in enumerate(ports)]
        check = commission_cards.check_rows
        check(rows, ports, [], set(), 1)
        for args in ((rows[:-1], [], 1), (rows, [rows[0]], 1), (rows, [], 2)):
            self.assertRaises(ValueError, check, args[0], ports, args[1], set(), args[2])
        rows[-1]["prior_identity"] = rows[0]["prior_identity"]
        self.assertRaises(ValueError, check, rows, ports, [], set(), 1)

    def test_only_final_bank_can_reserve_one_empty_pilot_socket(self):
        ports = [f"reader-{x}" for x in range(16)]
        select = commission_cards.output_ports
        self.assertEqual(select(ports, 5, None), ports)
        with patch.object(commission_cards.d, "reader", return_value="fixture"), \
                patch.object(commission_cards.d, "inserted", return_value=[]) as inserted:
            self.assertRaises(ValueError, select, ports, 4, ports[-1])
            self.assertRaises(ValueError, select, ports, 5, "outside")
            selected = select(ports, 5, ports[-1])
            self.assertEqual(selected, ports[:-1])
            inserted.return_value = ["occupied"]
            self.assertRaises(ValueError, select, ports, 5, ports[-1])
        prior = [dict(device=dict(diskseq=1+i), reported_address=i) for i in range(32)]
        prior.extend(dict(device=dict(diskseq=33+i), prior_identity=str(i)) for i in range(32))
        rows = [dict(device=dict(name=str(i), major_minor=i, port=p, diskseq=65+i),
                     prior_identity=str(i+32)) for i,p in enumerate(selected)]
        check = commission_cards.check_rows
        check(rows, selected, prior, set(range(32)), 0, final_partial=True)
        self.assertRaises(ValueError, check, rows, selected, prior, set(range(32)), 0)
        self.assertRaises(ValueError, check, rows, selected, prior[:-1], set(range(32)), 0, final_partial=True)
        self.assertRaises(ValueError, check, rows, selected, prior, set(range(32)), 66, final_partial=True)
        receipts = [dict(port=p, exit=0) for p in selected]
        self.assertTrue(commission_cards.released(receipts, selected))
        self.assertFalse(commission_cards.released(receipts, ports))
        self.assertFalse(commission_cards.released(receipts[:-1], selected))
        receipts[-1]["exit"] = 1
        self.assertFalse(commission_cards.released(receipts, selected))

"""Offline enrollment, image, admission and result controls. No hardware required."""
import base64
import json
from pathlib import Path
import stat
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

import batch
import campaign
import enroll
import inventory
import manage
import seed_master
import worker_health

LAN = "192.0.2."
MAC = "02:00:00:00:00:01"
BOOT = "a" * 8 + "-abcd" * 3 + "-" + "a" * 12


def message(mac=MAC, tag=1):
    raw = b"\0\0\0\x0bssh-ed25519\0\0\0\x20" + bytes([tag]) * 32
    return dict(ssh="ssh-ed25519 " + base64.b64encode(raw).decode(),
                mac=mac, invitation="temporary", boot=BOOT)


def config():
    return dict(lan=LAN + "0/24", expires=time.time()+90, slots=1, invitation="temporary")


def device():
    return enroll.identity(config(), LAN + "5", message())


class Enrollment(unittest.TestCase):
    def test_label(self):
        self.assertEqual(device()["name"], inventory.node_name(MAC))
        for value in ("", "host", MAC+"\n", "ff:ff:ff:ff:ff:ff"):
            with self.assertRaises(ValueError):
                inventory.node_name(value)

    def test_malformed_registration(self):
        for changes in (dict(ssh="oops"), dict(ssh=message()["ssh"]+"\n"),
                        dict(address="127.0.0.1"), dict(boot="bad"), dict(mac=1)):
            with self.assertRaises(ValueError):
                enroll.identity(config(), LAN+"7", dict(message(), **changes))
        for addr in ("127.0.0.1", LAN+"255", LAN+"0"):
            self.assertRaises(ValueError, enroll.identity, config(), addr, message())

    def test_invitation_and_limit(self):
        cfg = config()
        self.assertIsNone(enroll.authorize(cfg, device(), "temporary", []))
        self.assertRaises(ValueError, enroll.authorize, cfg, device(), "unrelated", [])
        other = enroll.identity(cfg, LAN + "8", message("02:00:00:00:00:02", 2))
        self.assertRaises(ValueError, enroll.authorize, cfg, device(), "temporary",
                          [dict(other, source="image")])
        cfg["expires"] = time.time()-1
        self.assertRaises(ValueError, enroll.authorize, cfg, device(), "temporary", [])
        self.assertEqual(enroll.authorize(cfg, dict(device(), address=LAN+"7"), "", [device()]),
                         device())

    def test_pin_replacement_and_address_collisions(self):
        a = device()
        b = enroll.identity(config(), LAN+"8", message("02:00:00:00:00:02", 2))
        for bad in (dict(a, ssh=b["ssh"]), dict(b, digest=a["digest"]), dict(b, address=a["address"])):
            self.assertRaises(ValueError, enroll.authorize, config(), bad, "temporary", [a])

    def test_private_records(self):
        with tempfile.TemporaryDirectory() as private:
            folder = Path(private)
            path = folder / (device()["name"] + ".json")
            inventory.atomic(path, json.dumps(device()))
            self.assertEqual(list(inventory.records(folder)), [device()])
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            path.chmod(0o644)
            self.assertRaises(ValueError, list, inventory.records(folder))
            inventory.atomic(path, json.dumps(dict(device(), digest="unexpected")))
            self.assertRaises(ValueError, list, inventory.records(folder))

    def test_refusal_before_ssh(self):
        with tempfile.TemporaryDirectory() as private, patch.object(enroll, "POOL", Path(private)), \
                patch.object(enroll, "command", return_value=[]), patch.object(enroll, "verify_ssh") as ssh:
            cfg = dict(config(), dev="example")
            self.assertRaises(ValueError, enroll.process, cfg, LAN+"5", json.dumps(message()))
            ssh.assert_not_called()

    def test_authorized_first_checkin(self):
        with tempfile.TemporaryDirectory() as private, patch.object(enroll, "POOL", Path(private)), \
                patch.object(enroll, "command", return_value=[dict(lladdr=MAC)]), \
                patch.object(enroll, "verify_ssh", return_value={
                    "boot": BOOT, "machine": "sample", "card": "sample", "serial": "sample",
                    "cloud": "done", "synced": "yes", "checkin": "active"}) as ssh:
            for folder in ("enrolled", "snapshots", "seen"):
                (Path(private)/folder).mkdir()
            cfg = dict(config(), dev="example")
            enroll.process(cfg, LAN+"5", json.dumps(message()))
            enroll.process(cfg, LAN+"5", json.dumps(dict(message(), invitation="")))
            self.assertEqual(len(list(inventory.records(Path(private)/"enrolled"))), 1)
            ssh.assert_called_once()


    def test_warming_node_reverified(self):
        with tempfile.TemporaryDirectory() as private, patch.object(enroll, "POOL", Path(private)), \
                patch.object(enroll, "command", return_value=[dict(lladdr=MAC)]), \
                patch.object(enroll, "verify_ssh", return_value={
                    "boot": BOOT, "machine": "sample", "card": "sample", "serial": "sample",
                    "cloud": "incomplete", "synced": "no", "checkin": "active"}) as ssh:
            for folder in ("enrolled", "snapshots", "seen"):
                (Path(private)/folder).mkdir()
            cfg = dict(config(), dev="example")
            enroll.process(cfg, LAN+"5", json.dumps(message()))
            enroll.process(cfg, LAN+"5", json.dumps(dict(message(), invitation="")))
            self.assertEqual(ssh.call_count, 2)

    def test_rotating_pending_batches(self):
        names = [f"node-{i}" for i in range(18)]
        with tempfile.TemporaryDirectory() as private, patch.object(manage, "POOL", Path(private)), \
                patch.object(manage, "read", return_value={"policy": "released"}), \
                patch.object(manage, "policy", return_value="released"), \
                patch.object(manage, "state", return_value={k: ("pending", {}) for k in names}), \
                patch.object(manage, "apply", return_value={"configured": 0}) as apply:
            manage.reconcile()
            manage.reconcile()
            self.assertEqual(len(apply.call_args_list[0].args[0]), 16)
            self.assertEqual(apply.call_args_list[1].args[0][:2], names[-2:])


class Boot(unittest.TestCase):
    def test_common_seed(self):
        cfg = dict(users=[dict(name="worker")], runcmd=[
            ["/usr/bin/python3", "-I", "-B", "/usr/local/lib/greybeard/clone_firstboot.py"]])
        settings = json.dumps(dict(invitation="x"*64, endpoints=["example.invalid"], ca="sample"))
        result = seed_master.seed(cfg, settings)
        self.assertEqual(result["runcmd"][0], cfg["runcmd"][0])
        self.assertEqual(len(result["write_files"]), 4)
        self.assertNotIn("hostname", result)
        self.assertNotIn("ssh_keys", result)
        self.assertNotIn("sudo", str(result["users"]))
        self.assertIn("enable-linger", result["runcmd"][-2])
        self.assertEqual(result["runcmd"][-1][2], "worker")
        self.assertRaises(ValueError, seed_master.seed, result, settings)

    def test_cloud_init_reports(self):
        warning = ("Could not find module named cc_netplan_nm_patch "
                   "(searched ['cc_netplan_nm_patch', 'cloudinit.config.cc_netplan_nm_patch'])")
        for code, warnings, status in ((0, [], "done"), (2, [warning], "degraded-netplan-module"),
                                       (2, [warning, "new issue"], "unexpected-warning")):
            data = dict(status="done", datasource="nocloud",
                        recoverable_errors={"WARNING": warnings} if warnings else {})
            proc = subprocess.CompletedProcess([], code, json.dumps(data))
            with patch.object(worker_health.subprocess, "run", return_value=proc):
                self.assertEqual(worker_health.cloud(), status)


class Workload(unittest.TestCase):
    def test_admission_requires_measured_results_and_boot_match(self):
        spec = manage.smoke_manifest()
        sample = dict(flags="throttled=0x0", temp=39000, available=700000, utc=time.time())
        name = device()["name"]
        rows = [dict(manifest=spec["digest"], task=task, host=name, boot=BOOT, cpu=1,
                     errors=errors, seconds=0.5, rss_KiB=20000, before=sample, after=sample,
                     hw_class="pi4", arch="aarch64")
                for task, errors in zip(spec["tasks"], spec["errors"])]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"results"
            path.write_text("\n".join(json.dumps(r) for r in rows))
            self.assertEqual(manage.smoke_receipt(path, name, BOOT, spec)["bits"], 400000)
            self.assertRaises(ValueError, manage.smoke_receipt, path, name, "other", spec)
            rows[1]["errors"] += 1
            path.write_text("\n".join(json.dumps(r) for r in rows))
            self.assertRaises(ValueError, manage.smoke_receipt, path, name, BOOT, spec)
            path.write_text(json.dumps(rows[0]))
            self.assertRaises(ValueError, manage.smoke_receipt, path, name, BOOT, spec)

    def test_manifest_and_result(self):
        spec = batch.spec_for("3.13.5")
        tasks = spec["tasks"]
        self.assertEqual(len(tasks), 1024)
        self.assertEqual(len({v for t in tasks for v in t["streams"].values()}), 2048)
        digest = batch.pilot.digest(batch.pilot.canonical(spec))
        sample = dict(flags="throttled=0x0", temp=40000, available=700000, utc=time.time())
        name = device()["name"]
        row = dict(manifest=digest, task=tasks[0], host=name, boot=BOOT, cpu=1,
                   errors=0, seconds=0.3, rss_KiB=20123, before=sample, after=sample,
                   hw_class="pi4", arch="aarch64")
        campaign.check_row(row, tasks[0], digest, name, dict(boot=BOOT))
        for changes in (dict(boot="different"), dict(task=tasks[1]), dict(errors=1),
                        dict(hw_class="x86"), dict(arch="x86_64"), dict(hw_class=None),
                        dict(cpu=4), dict(seconds=float("nan")), dict(errors=False),
                        dict(after=dict(sample, temp=75000))):
            self.assertRaises(ValueError, campaign.check_row, dict(row, **changes),
                              tasks[0], digest, name, dict(boot=BOOT))

    def test_recovery_avoids_previous_worker(self):
        with patch.object(campaign, "attempt", return_value=[]) as dispatch:
            campaign.recover(None, {}, {}, ["one", "two"], [dict(host="one", count=8, start=0)])
            self.assertEqual(dispatch.call_args.args[3:], (["two"], [0], 8))

    def test_power_event_holds_worker_until_a_clean_boot(self):
        rec = device()
        name = rec["name"]
        base = dict(boot=BOOT, temp="32000", available=750000, swap=0)

        def check(flags):
            def local(path):
                if path.parent.name == "seen":
                    return dict(checked_in=time.time(), boot=BOOT)
                if path.parent.name == "snapshots":
                    return dict(base, flags=flags)
                return {}
            with tempfile.TemporaryDirectory() as folder, patch.object(manage, "POOL", Path(folder)), \
                    patch.object(manage, "roster", return_value={name: rec}), \
                    patch.object(manage, "policy", return_value="reviewed"), \
                    patch.object(manage, "read", side_effect=local):
                return manage.state()[name][0]
        self.assertEqual(check("throttled=0x50000"), "held")
        self.assertEqual(check("throttled=0x1"), "held")
        self.assertEqual(check("throttled=0x0"), "pending")

    def test_private_roster(self):
        rec = device()
        name = rec["name"]
        with tempfile.TemporaryDirectory() as folder, patch.object(manage, "POOL", Path(folder)), \
                patch.object(manage, "roster", return_value={name: rec}), \
                patch.object(manage, "state", return_value={name: ("offline", {"model": "=1+1"})}):
            self.assertEqual(manage.export_inventory()["workers"], 1)
            roster = Path(folder)/"workers.csv"
            text = roster.read_text()
            self.assertEqual(roster.stat().st_mode & 0o777, 0o600)
            self.assertIn("'=1+1", text)
            self.assertNotIn(rec["ssh"], text)

    def test_a_board_is_admitted_on_a_100_or_a_1000_link_at_full_duplex_only(self):
        rec, now = device(), time.time()
        row = dict(name=rec["name"], mac=rec["mac"], boot="b", model="Raspberry Pi 4 Model B Rev 1.5", arch="aarch64",
                   cpus=4, kib=927316, available=700000, swap=0, flags="throttled=0x0", power={}, temp="40000",
                   synced="yes", speed="100", duplex="full", carrier="1", worker="inactive", checkin="active",
                   linger="yes", ready="verified", gpio=True, free=20 * 2**30, root=29 * 2**30, cloud="done",
                   code=manage.pilot.build(), now=now,
                   versions={pkg: "install ok installed|arm64|" + ver for pkg, ver in manage.PACKAGES.items()})
        for change, admitted in (({}, True), (dict(speed="1000"), True), (dict(speed="10"), False),
                                 (dict(speed="2500"), False), (dict(speed=""), False), (dict(speed="-1"), False),
                                 (dict(speed="1000", duplex="half"), False), (dict(speed="1000", carrier="0"), False)):
            with self.subTest(change=change):
                self.assertEqual(manage.valid(rec, dict(row, **change), now), admitted)

    def test_incomplete_facts_never_admit(self):
        self.assertFalse(manage.valid(device(), {}, time.time()))
        self.assertFalse(manage.valid(device(), {"name": device()["name"]}, time.time()))


if __name__ == "__main__":
    unittest.main()

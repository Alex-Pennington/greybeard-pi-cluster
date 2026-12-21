"""The x86 group of the viewer. Synthetic stored evidence in a scratch pool; no network, no SSH."""
import base64
import contextlib
import copy
import json
import os
from pathlib import Path
import platform
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import server
import public_feed as feed
import test_public_feed_v2 as v2
import test_public_feed_v3 as v3

import x86
import x86_hosts


def key():
    raw = b"\0\0\0\x0bssh-ed25519\0\0\0\x20" + os.urandom(32)
    return "ssh-ed25519 " + base64.b64encode(raw).decode()


def good_row(**changes):
    row = dict(hw_class="x86", name="munin", arch="x86_64", boot="boot-1", machine="m",
               python=platform.python_version(), kernel="k", os="o", cpus=8, kib=31 << 20, scratch_kib=100 << 20, scratch_total_kib=200 << 20,
               available=20 << 20, swap=12345, synced="yes", now=time.time(), load=["0.1"] * 3,
               nic="eno1", speed="1000", duplex="full", carrier="1", operstate="up", temp="45000",
               manager="degraded", linger="yes", delegated=["cpu", "memory", "pids"], running=0, yama="1",
               code=x86.code_hash(), confinement=x86.expected_confinement(), home=dict(x86.HOME_LAYOUT), loopback_present=dict(helper=False, profile=False), hooks=None, power="n/a", gpio="n/a", led="n/a", sd_card="n/a")
    row.update(changes)
    if row["hooks"] is None:       # The named record's own manager environment.
        row["hooks"] = x86.expected_hooks("x86-" + row["name"])
    return row


class X86Tests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.pool = Path(scratch.name)
        override = patch.object(x86_hosts, "POOL", self.pool)
        override.start()
        self.addCleanup(override.stop)
        x86_hosts.add("x86-saga", "saga.internal", "op", "/home/op/.ssh/id_ed25519", 4, False, key=key())
        x86_hosts.add("x86-munin", "munin.internal", "op", "/home/op/.ssh/id_ed25519", 4, True, key=key())

    def admit(self, **changes):
        x86.activate()
        row = good_row(**changes)
        x86.atomic(x86.base() / "snapshots" / "x86-munin.json", json.dumps(row))
        x86.atomic(x86.base() / "managed" / "x86-munin.json", json.dumps(dict(
            boot=row["boot"], role=x86.role_fingerprint(), slots=4, user="op", smoke=dict(conditions=4),
            cap=x86.cap({r["name"]: r for r in x86_hosts.records()}["x86-munin"], row))))
        return row

    def hosts(self, group=None):
        group = group or server.x86_group()
        self.assertTrue(group["available"], group)
        return {host["name"]: host for host in group["hosts"]}

    def test_munin_ready_with_four_slots_and_saga_disabled(self):
        self.admit(now=time.time() - 42)
        group = server.x86_group()
        hosts = self.hosts(group)
        self.assertEqual((group["ready"], group["slots_ready"], group["disabled"], group["designated"]),
                         (1, 4, 1, 2))
        munin, saga = hosts["x86-munin"], hosts["x86-saga"]
        self.assertEqual((munin["state"], munin["slots_ready"], munin["slots"], munin["arch"]),
                         ("ready", 4, 4, "x86_64"))
        self.assertIn(munin["probe_age_s"], range(42, 46))
        self.assertEqual(munin["not_applicable"], ["gpio", "led", "power", "sd_card"])
        self.assertEqual((saga["state"], saga["slots_ready"], saga["slots"], saga["enabled"]),
                         ("disabled", 0, 4, False))
        self.assertIsNone(saga["probe_age_s"])
        self.assertEqual(saga["not_applicable"], ["gpio", "led", "power", "sd_card"])
        self.assertEqual(group["offline"], 0)
        json.dumps(group, allow_nan=False)

    def test_stale_probe_shows_stale_with_its_age(self):
        self.admit(now=time.time() - 5000)
        munin = self.hosts()["x86-munin"]
        self.assertEqual((munin["state"], munin["slots_ready"]), ("stale", 0))
        self.assertIn(munin["probe_age_s"], range(5000, 5005))

    def test_no_probe_yet_is_offline_not_disabled(self):
        munin = self.hosts()["x86-munin"]
        self.assertEqual((munin["state"], munin["probe_age_s"]), ("offline", None))

    def test_missing_x86_folder_lists_hosts_without_evidence(self):
        group = server.x86_group()
        self.assertTrue(group["available"])
        self.assertEqual(self.hosts(group)["x86-saga"]["state"], "disabled")

    def test_missing_records_give_an_empty_available_group(self):
        with tempfile.TemporaryDirectory() as empty, patch.object(x86_hosts, "POOL", Path(empty)):
            group = server.x86_group()
        self.assertEqual((group["available"], group["hosts"], group["designated"]), (True, [], 0))

    def test_corrupt_evidence_marks_the_group_unavailable(self):
        self.admit()
        for name in ("snapshots", "managed"):
            for text in ("[1]", '"str"', "{not json", "[" * 5000):
                with self.subTest(name=name, text=text[:6]):
                    path = x86.base() / name / "x86-munin.json"
                    good = path.read_bytes()
                    path.write_text(text)
                    group = server.x86_group()
                    path.write_bytes(good)
                    if group["available"]:   # Tolerated by x86.py itself: still well formed.
                        self.assertIn("x86-munin", self.hosts(group))
                    else:
                        self.assertEqual(set(group), {"available", "reason"})
                        self.assertNotIn(str(self.pool), group["reason"])
        for text in ("[1]", "{bad"):
            path = x86.base() / "release"
            path.write_text(text)
            self.assertIn("available", server.x86_group())

    def test_unreadable_host_record_marks_the_group_unavailable(self):
        record = next((x86.base() / "hosts").glob("*munin.json"))
        record.chmod(0o666)  # x86_hosts refuses an unsafe record.
        group = server.x86_group()
        self.assertFalse(group["available"])
        self.assertTrue(group["reason"])
        self.assertNotIn(str(self.pool), group["reason"])

    def test_broken_import_marks_the_group_unavailable(self):
        with patch.dict(sys.modules, {"x86": None}):
            group = server.x86_group()
        self.assertFalse(group["available"])

    def test_pi_page_survives_every_x86_failure(self):
        members = {"a": ("ready", dict(temp="50000", available=256 * 1024, swap=0))}
        with tempfile.TemporaryDirectory() as scratch:
            pool = Path(scratch)
            (pool / "enrolled").mkdir()
            record = next((x86.base() / "hosts").glob("*munin.json"))
            record.chmod(0o666)
            with patch.object(server.spool, "POOL", pool), patch.object(server.manage, "state", return_value=members), \
                    patch.object(server, "HERE", pool):
                data = server.snapshot()
                status, body = server.Cache().status()
        self.assertEqual(status, 200)
        self.assertFalse(data["x86"]["available"])
        self.assertEqual((data["fleet"]["expected"], data["fleet"]["ready"]), (80, 1))
        self.assertFalse(json.loads(body)["stale"])

    def test_existing_keys_are_unchanged_and_x86_is_additive(self):
        with tempfile.TemporaryDirectory() as scratch:
            pool = Path(scratch)
            (pool / "enrolled").mkdir()
            with patch.object(server.spool, "POOL", pool), patch.object(server.manage, "state", return_value={}), \
                    patch.object(server, "HERE", pool):
                data = server.snapshot()
        self.assertEqual(sorted(data), sorted(["version", "generated_at", "stale", "fleet", "queue",
                                               "general", "yielded", "job", "waves", "recent", "x86", "throughput", "soak_queue"]))

    def test_public_feed_is_byte_identical_with_the_x86_key(self):
        self.admit()
        plain = v2.viewer()
        with_x86 = dict(copy.deepcopy(plain), x86=server.x86_group())
        broken = dict(copy.deepcopy(plain), x86=dict(available=False, reason="X"))
        for project in (feed.project, lambda d, n: feed.project_v2(d, n, running=lambda: True),
                        lambda d, n: feed.project_v3(d, n, running=lambda: True)):
            expected = json.dumps(project(copy.deepcopy(plain), v2.NOW), sort_keys=True)
            self.assertEqual(json.dumps(project(copy.deepcopy(with_x86), v2.NOW), sort_keys=True), expected)
            self.assertEqual(json.dumps(project(copy.deepcopy(broken), v2.NOW), sort_keys=True), expected)
        self.assertNotIn("x86", json.dumps(feed.project_v3(with_x86, v2.NOW, running=lambda: True)).lower())

    def test_bookings_show_as_aggregate_mib_per_host_and_stay_out_of_the_public_feed(self):
        import x86_book
        self.admit()
        before = server.x86_group()
        self.assertEqual(self.hosts(before)["x86-munin"]["booked_mib"], 0)
        x86_book.book("x86-munin", 3000, 600, "tyr-pi-cluster-saga")
        x86_book.book("x86-munin", 1000, 600, "ymir-gleipnir")
        x86_book.book("x86-munin", 500, 600, "tyr-pi-cluster-saga")
        group = server.x86_group()
        munin, saga = self.hosts(group)["x86-munin"], self.hosts(group)["x86-saga"]
        self.assertEqual((munin["booked_mib"], munin["booking_owners"]), (4500, ["tyr-pi-cluster-saga", "ymir-gleipnir"]))
        self.assertEqual((saga["booked_mib"], saga["booking_owners"]), (0, []))
        self.assertEqual(munin["state"], "ready")                       # Existing fields keep their meaning.
        # The public feed's x86 block is the same with and without bookings, and names no owner.
        self.assertEqual(feed.x86_totals(group), feed.x86_totals(before))
        self.assertNotIn("tyr", json.dumps(feed.x86_totals(group)))
        plain = v2.viewer()
        with_x86 = dict(copy.deepcopy(plain), x86=group)
        self.assertEqual(json.dumps(feed.project_v3(with_x86, v2.NOW, running=lambda: True), sort_keys=True),
                         json.dumps(feed.project_v3(plain, v2.NOW, running=lambda: True), sort_keys=True))

    def test_hosts_show_budget_cluster_task_memory_and_free_memory_outside_the_public_feed(self):
        import os
        import x86_book
        self.admit()
        before = server.x86_group()
        munin = self.hosts(before)["x86-munin"]
        self.assertEqual(munin["tasks_mib"], 0)
        self.assertIsInstance(munin["available_mib"], int)
        self.assertIn("mem_budget_mib", munin)
        self.assertIn("max_tasks", munin)
        x86_book.reserve("x86-munin", 7000, 1 << 30)                   # A live wave's declared peaks.
        try:
            group = server.x86_group()
            self.assertEqual(self.hosts(group)["x86-munin"]["tasks_mib"], 7000)
            self.assertEqual(self.hosts(group)["x86-saga"]["tasks_mib"], 0)
            self.assertEqual(feed.x86_totals(group), feed.x86_totals(before))
            plain = v2.viewer()
            self.assertEqual(json.dumps(feed.project_v3(dict(copy.deepcopy(plain), x86=group), v2.NOW,
                                                        running=lambda: True), sort_keys=True),
                             json.dumps(feed.project_v3(plain, v2.NOW, running=lambda: True), sort_keys=True))
        finally:
            x86_book.unreserve()
        self.assertEqual(self.hosts()["x86-munin"]["tasks_mib"], 0)

    def test_a_broken_booking_store_leaves_the_group_whole(self):
        self.admit()
        with patch("x86_book.summary", side_effect=OSError("gone")):
            munin = self.hosts()["x86-munin"]
        self.assertEqual((munin["state"], munin["booked_mib"]), ("ready", 0))

    def test_viewer_does_not_widen_pi_pin_inputs(self):
        source = (HERE / "server.py").read_text()
        self.assertNotIn("POLICY", source)
        self.assertNotIn("fingerprint", source)


if __name__ == "__main__":
    unittest.main()

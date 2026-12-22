"""Offline tests for staging a new x86 bundle on a busy host (x86_lane.stage_missing, x86_bundles.yml) and for the
per-host booking headroom (x86_book.headroom), 2026-12-22."""
import hashlib
import json
import os
import re
import shutil
import subprocess
import time
import unittest
from unittest.mock import patch

import general_job as job
import spool
import x86
import x86_book
import x86_hosts
import x86_lane
import test_x86_lane as tl
import test_x86_stage as ts
from test_general_job import NAME

HERE = tl.HERE
HOST = "x86-munin"


def receipt_path(host=HOST):
    return x86.base() / "managed" / (host + ".json")


class Restage(tl.Lane):
    """The Lane harness, with the bundle missing from the host's role receipt."""

    def setUp(self):
        super().setUp()
        x86.atomic(receipt_path(), json.dumps(dict(boot="b", role="r", slots=4, user="gbx86", cap=2, bundles=[],
                                                   smoke=dict(conditions=4))))
        x86_lane.STAGE_TRIES.clear()
        self.addCleanup(x86_lane.STAGE_TRIES.clear)
        self.plays = []

    def play(self, names, folder, staged, ok=True):
        self.plays.append((sorted(names), [e["sha"] for e in staged]))
        return list(names) if ok else []

    def entries(self):
        return [x86_lane.bundle_entry(NAME, job.approved(NAME)[0])]

    def test_a_missing_bundle_is_staged_on_a_busy_host_and_only_the_receipt_list_changes(self):
        x86.atomic(x86_lane.inflight_dir() / "u1.json", json.dumps(dict(
            unit="u1", host=HOST, worker=HOST + ".0", folder="f", request="other-1", workload="x/y",
            peak=448, disk=65, started=0)))
        before = json.loads(receipt_path().read_bytes())
        out = x86_lane.stage_missing(self.entries(), play=self.play)
        self.assertEqual(out, dict(staged=[HOST], failed=[]))
        after = json.loads(receipt_path().read_bytes())
        self.assertEqual(after["bundles"], [self.digest])
        self.assertEqual({k: v for k, v in after.items() if k not in ("bundles", "staged")},
                         {k: v for k, v in before.items() if k != "bundles"})       # role, slots, cap untouched
        self.assertEqual(self.sim.stopped, [])
        self.assertIn("u1", x86_lane.inflight())

    def test_a_host_is_not_tried_again_for_the_same_bundle_until_the_retry_time(self):
        clock = [1000.0]
        x86_lane.stage_missing(self.entries(), play=lambda *a: self.play(*a, ok=False), clock=lambda: clock[0])
        self.assertEqual(x86_lane.stage_missing(self.entries(), play=self.play, clock=lambda: clock[0] + 10), {})
        clock[0] += x86_lane.STAGE_RETRY
        self.assertEqual(x86_lane.stage_missing(self.entries(), play=self.play, clock=lambda: clock[0])["staged"], [HOST])
        self.assertEqual(len(self.plays), 2)

    def test_a_failed_play_or_a_reboot_writes_nothing(self):
        x86_lane.stage_missing(self.entries(), play=lambda *a: self.play(*a, ok=False))
        self.assertEqual(json.loads(receipt_path().read_bytes())["bundles"], [])
        x86_lane.STAGE_TRIES.clear()

        def rebooted(names, folder, staged):
            x86.atomic(receipt_path(), json.dumps(dict(json.loads(receipt_path().read_bytes()), boot="other")))
            return list(names)
        self.assertEqual(x86_lane.stage_missing(self.entries(), play=rebooted)["staged"], [])
        self.assertEqual(json.loads(receipt_path().read_bytes())["bundles"], [])

    def test_a_staged_bundle_is_not_sent_again(self):
        x86_lane.stage_missing(self.entries(), play=self.play)
        x86_lane.STAGE_TRIES.clear()
        self.assertEqual(x86_lane.stage_missing(self.entries(), play=self.play), {})
        self.assertEqual(len(self.plays), 1)

    def test_a_busy_x86_lock_defers_the_stage(self):
        with x86.exclusive():
            self.assertEqual(x86_lane.stage_missing(self.entries(), play=self.play), dict(deferred="x86 lock busy"))
        self.assertEqual(self.plays, [])

    def test_the_request_waits_for_the_stage_and_then_runs(self):
        with patch.object(x86_lane, "bundles_play", lambda *a: self.play(*a, ok=False)):
            self.assertIsNone(self.step())
        self.assertEqual(self.sim.started, [])
        self.assertIn("not staged", json.loads((self.root / "jobs" / self.folder / "waiting").read_bytes())["reason"])
        x86_lane.STAGE_TRIES.clear()
        with patch.object(x86_lane, "bundles_play", self.play):
            self.assertIsNone(self.step())
        self.assertEqual(len(self.sim.started), 1)          # staged by the step itself, then the smoke started
        self.assertFalse((self.root / "jobs" / self.folder / "waiting").exists())

    def test_apply_stages_on_the_busy_hosts_it_skips(self):
        x86.atomic(x86_lane.inflight_dir() / "u1.json", json.dumps(dict(
            unit="u1", host=HOST, worker=HOST + ".0", folder="f", request="other-1", workload="x/y",
            peak=448, disk=65, started=0)))
        calls = []
        with patch.object(x86, "apply", side_effect=lambda run=None: (x86.state(), dict(configured=0, failed=0))[1]), \
                patch.object(x86_lane, "stage_missing", side_effect=lambda **kw: calls.append(kw) or dict(staged=[HOST])):
            out = x86_lane.apply(wait=0)
        self.assertEqual((out["busy"], out["staged"]), ({HOST: 1}, dict(staged=[HOST])))
        self.assertEqual(calls[0]["hosts"], {HOST})

    def test_a_play_that_does_not_hash_to_its_pin_is_never_run(self):
        with patch.object(x86_lane, "BUNDLES_PLAY_SHA256", "0" * 64), \
                patch.object(subprocess, "Popen", side_effect=AssertionError("ran")):
            with self.assertRaises(ValueError):
                x86_lane.bundles_play([HOST], self.root, self.entries())


class Play(unittest.TestCase):
    """The stage-only play's text: the role's bundle tasks and nothing else, pinned, outside the role fingerprint."""

    def setUp(self):
        self.play = (HERE / "x86_bundles.yml").read_text()
        self.role = (HERE / "x86_role.yml").read_text()

    def test_the_pin_matches_the_file(self):
        self.assertEqual(hashlib.sha256((HERE / "x86_bundles.yml").read_bytes()).hexdigest(), x86_lane.BUNDLES_PLAY_SHA256)

    def test_the_stager_literal_is_the_roles_and_the_stagers_hash(self):
        literal = re.findall(r'x86_stager_sha256: "([0-9a-f]{64})"', self.play)
        self.assertEqual(literal, re.findall(r'x86_stager_sha256: "([0-9a-f]{64})"', self.role))
        self.assertEqual(literal[0], hashlib.sha256((HERE / "x86_stage.py").read_bytes()).hexdigest())

    def test_its_tasks_are_the_roles_bundle_tasks_byte_for_byte(self):
        tail = self.role[self.role.index("    - name: Require the bundle staging directory"):]
        self.assertTrue(self.play.endswith(tail))

    def test_it_touches_no_runner_no_slot_cap_and_no_unit(self):
        tasks = self.play[self.play.index("  tasks:"):]
        for word in ("x86_worker.py", "x86_task.py", "rehearse.py", "/slots", "x86_caps", "systemctl", "systemd"):
            self.assertNotIn(word, tasks)

    def test_it_is_not_in_the_role_fingerprint(self):
        self.assertNotIn("x86_bundles.yml", x86.ROLE)


@unittest.skipUnless(ts.ANSIBLE.exists(), "the controller's Ansible is not installed")
class RealPlay(ts.Stager):
    """x86_bundles.yml run for real against this machine, as ts.Role runs the whole role."""

    def test_it_stages_the_bundle_and_writes_nothing_else(self):
        home = self.root / "play" / "provision"
        home.mkdir(parents=True)
        for name in ("x86_bundles.yml", "x86_stage.py"):
            shutil.copy(HERE / name, home / name)
        inventory = self.root / "inventory"
        inventory.write_text("[x86]\nlocalhost ansible_connection=local ansible_python_interpreter=/usr/bin/python3\n")
        extra = self.root / "vars.json"
        import x86_general
        items = x86_general.staged()
        extra.write_text(json.dumps(dict(x86_bundles=items)))
        env = dict(os.environ, HOME=str(home), ANSIBLE_CONFIG=str(HERE / "ansible.cfg"),
                   ANSIBLE_HOME=str(self.root / "ansible-home"), ANSIBLE_LOCAL_TEMP=str(self.root / "ansible-tmp"),
                   ANSIBLE_NOCOLOR="1", TMPDIR=str(self.root))
        proc = subprocess.run([str(ts.ANSIBLE), "-i", str(inventory), str(home / "x86_bundles.yml"), "-e", "@" + str(extra)],
                              cwd=home, env=env, capture_output=True, text=True, timeout=300)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        account = home / ".local/lib/greybeard-x86"
        self.assertEqual(self.run_stage("check", root=account / "bundles")[1], "current")
        self.assertEqual(sorted(p.name for p in account.iterdir()), ["bundles", "x86_stage.py"])   # no runner, no slots


class Headroom(tl.Lane):
    """The lane leaves each host's booking headroom free; a booking may use it."""

    def setUp(self):
        super().setUp()
        x86_book.set_headroom(HOST, "auto")         # the harness sets 0; these tests use the default
        self.available = 40 << 20
        x86_lane.STAGE_TRIES.clear()

    def snapshot(self):
        x86.atomic(x86.base() / "snapshots" / (HOST + ".json"), json.dumps(dict(self.row(), now=time.time())))

    def test_the_default_and_the_operator_value(self):
        self.assertEqual(x86_book.headroom(HOST), 3072)
        self.assertEqual(x86_book.set_headroom(HOST, 1024)["booking_headroom_mib"], 1024)
        self.assertEqual(x86_book.headroom(HOST), 1024)
        self.assertEqual(x86_book.set_headroom(HOST, 0)["booking_headroom_mib"], 0)
        self.assertEqual(x86_book.headroom(HOST), 0)
        x86_book.set_headroom(HOST, "auto")
        self.assertEqual(x86_book.headroom(HOST), 3072)
        for bad in (-1, x86_hosts.BUDGET_MAX_MIB + 1, "1", 1.5, True):
            with self.assertRaises(ValueError):
                x86_book.set_headroom(HOST, bad)
        with self.assertRaises(ValueError):
            x86_book.set_headroom("x86-nosuch", 1)
        (x86_book.headroom_folder() / (HOST + ".json")).write_text("not json")
        self.assertEqual(x86_book.headroom(HOST), 3072)        # unreadable: the default, never zero

    def test_the_cli_sets_it(self):
        x86_book.main(["set", HOST, "--booking-headroom", "2048"])
        self.assertEqual(x86_book.headroom(HOST), 2048)
        x86_book.main(["set", HOST, "--booking-headroom", "auto"])
        self.assertEqual(x86_book.headroom(HOST), 3072)

    def test_the_fleet_script_routes_it_to_the_booking_module(self):
        text = (HERE.parent / "fleet").read_text()
        self.assertRegex(text, r'\*" --booking-headroom "\*\|\*" --booking-headroom="\*\) exec /usr/bin/python3 -B provision/x86_book.py')

    def test_the_lane_never_admits_into_the_headroom(self):
        route = self.route()
        route.load_running()
        self.assertEqual(route.free(x86_hosts.records()[0], self.row())[2], 24576 - 3072)

    def test_a_booking_fits_beside_a_lane_that_filled_everything_else(self):
        big = dict(peak_ram_mib=21504 - 448, scratch_mib=64, timeout_seconds=tl.LONG)
        x86.atomic(x86_lane.inflight_dir() / "u1.json", json.dumps(dict(
            unit="u1", host=HOST, worker=HOST + ".1", folder="f", request="other-1", workload="x/y",
            peak=big["peak_ram_mib"], disk=65, started=0)))
        self.step()                                      # the smoke (448) fills the rest of what the lane may use
        x86_book.reserve(HOST, 21504, 1 << 40)          # what the lane's reservation holds
        route = self.route()
        route.load_running()
        self.assertEqual(route.free(x86_hosts.records()[0], self.row())[2], 0)
        self.snapshot()
        x86_book.book(HOST, 3072, 600, "an-agent")       # the headroom is the booking's

    def test_a_task_over_every_budget_less_headroom_fails_the_request(self):
        route = self.route()
        route.limits[self.ids[1]] = dict(route.limits[self.ids[1]], peak_ram_mib=24576 - 3072 + 1)
        with self.assertRaises(job.Unplaceable) as error:
            route.fits()
        self.assertIn("booking headroom", str(error.exception))
        route.limits[self.ids[1]]["peak_ram_mib"] = 24576 - 3072
        route.fits()

    def test_a_refused_booking_makes_the_soak_give_way_until_it_fits(self):
        self.snapshot()
        with self.assertRaises(ValueError):
            x86_book.book(HOST, 30000, 600, "an-agent")
        self.assertTrue(x86_book.waiting(HOST))
        route = self.route(beside=[])
        route.ready()
        self.assertTrue(route.holds_back(HOST))
        self.assertFalse(x86_book.waiting(HOST, now=time.time() + x86_book.WAITING_SECONDS + 1))
        x86_book.book(HOST, 1000, 600, "an-agent")       # a booking that fits clears the note
        self.assertFalse(x86_book.waiting(HOST))
        again = self.route(beside=[])
        again.ready()
        self.assertFalse(again.holds_back(HOST))

    def test_the_status_report_carries_the_headroom(self):
        report = x86_book.annotate(dict(hosts={HOST: {}}))
        self.assertEqual(report["hosts"][HOST]["booking_headroom_mib"], 3072)


if __name__ == "__main__":
    unittest.main()

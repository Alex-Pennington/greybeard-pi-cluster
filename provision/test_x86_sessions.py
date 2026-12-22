"""Offline tests for the per-host lock on the controller's own SSH sessions (x86_lane.host_sessions, 2026-12-22):
a probe must never see another controller session to the same host as a foreign process."""
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import x86
import x86_lane

HERE = Path(__file__).resolve().parent
MUNIN, GANGLERI = dict(name="x86-munin"), dict(name="x86-gangleri")


class Sessions(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        for setting in (patch.object(x86, "base", lambda: Path(scratch.name)),
                        patch.object(x86_lane, "SESSION_SETTLE", 0)):
            setting.start()
            self.addCleanup(setting.stop)
        self.lock = threading.Lock()
        self.open = {}                  # host: sessions open now
        self.overlap = set()

    def session(self, host, seconds=0.2):
        with self.lock:
            self.open[host] = self.open.get(host, 0) + 1
            if self.open[host] > 1:
                self.overlap.add(host)
        time.sleep(seconds)
        with self.lock:
            self.open[host] -= 1

    def fake_ssh(self, cmd, **kw):
        self.session(cmd[0])
        return subprocess.CompletedProcess(cmd, 0, b"{}", b"")

    def together(self, *calls):
        threads = [threading.Thread(target=call) for call in calls]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

    def remote(self, rec, **kw):
        return lambda: x86.remote(rec, ["/bin/true"], **kw)

    def test_the_lane_installs_the_lock_once_on_import(self):
        self.assertTrue(x86.remote.host_locked and x86.play.host_locked)
        before = x86.remote, x86.play
        x86_lane.install()
        self.assertEqual((x86.remote, x86.play), before)

    def test_sessions_to_one_host_never_overlap_and_two_hosts_run_together(self):
        with patch.object(x86.x86_hosts, "command", lambda rec, pins: [rec["name"]]), \
                patch.object(x86.subprocess, "run", self.fake_ssh):
            started = time.monotonic()
            self.together(self.remote(MUNIN), self.remote(MUNIN), self.remote(MUNIN),
                          self.remote(GANGLERI), self.remote(GANGLERI))
            took = time.monotonic() - started
        self.assertEqual(self.overlap, set())
        self.assertGreaterEqual(took, 0.6)
        self.assertLess(took, 0.6 + 0.35)             # Gangleri's two ran beside Munin's three

    def test_a_launch_holds_the_lock_and_a_slot_that_keeps_its_session_does_not(self):
        seen = []

        def gated(rec, argv, token, timeout, pins, conf=None, detach=None):
            seen.append(detach)
            self.session(rec["name"])
            return 0, b""
        with patch.object(x86, "gated", gated):
            self.together(self.remote(MUNIN, token="t", detach=("u", 1)), self.remote(MUNIN, token="t", detach=("v", 1)))
            self.assertEqual(self.overlap, set())
            self.together(self.remote(MUNIN, token="t"), self.remote(MUNIN, token="t"))
        self.assertEqual(self.overlap, {"x86-munin"})        # x86.py's own runs, under x86.exclusive
        self.assertEqual(len(seen), 4)

    def test_a_play_holds_every_host_it_names(self):
        def play(names, folder, staged=(), caps=None):
            for name in names:
                self.session(name, 0)
            self.session("x86-munin", 0.3)
            return list(names)
        locked = self.wrap_play(play)
        with patch.object(x86.x86_hosts, "command", lambda rec, pins: [rec["name"]]), \
                patch.object(x86.subprocess, "run", self.fake_ssh):
            self.together(lambda: locked(["x86-munin", "x86-gangleri"], None),
                          lambda: (time.sleep(0.05), x86.remote(MUNIN, ["/bin/true"])))
        self.assertEqual(self.overlap, set())

    def wrap_play(self, play):
        """x86_lane.install's play wrapper around a fake play, as it wraps x86.play."""
        with patch.object(x86, "play", play), patch.object(x86, "remote", x86.remote.unlocked):
            x86_lane.install()
            return x86.play

    def test_the_stage_play_holds_its_hosts(self):
        held = []

        class Proc:
            pid = 0

            def __init__(self, *a, **kw):
                held.append(self.busy())

            @staticmethod
            def busy():
                import fcntl
                with (x86_lane.host_lock_folder() / "x86-munin.lock").open("a") as handle:
                    try:
                        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        return False
                    except BlockingIOError:
                        return True

            def wait(self, timeout=None):
                return 0
        folder = Path(x86.base()) / "stage"
        folder.mkdir()
        with patch.object(x86_lane.subprocess, "Popen", Proc):
            x86_lane.bundles_play(["x86-munin"], folder, [])
        self.assertEqual(held, [True])

    def test_a_name_that_is_not_a_host_takes_no_lock(self):
        with self.assertRaises(ValueError):
            with x86_lane.host_sessions(["../x"]):
                pass

    def test_the_lock_is_kept_for_the_settle_time(self):
        with patch.object(x86_lane, "SESSION_SETTLE", 0.2):
            started = time.monotonic()
            with x86_lane.host_sessions(["x86-munin"]):
                pass
            self.assertGreaterEqual(time.monotonic() - started, 0.2)


class Entry(unittest.TestCase):
    """Every controller x86 command runs in a process that has the lock installed."""

    def test_the_lane_entry_runs_every_other_x86_command(self):
        with patch.object(x86, "main", return_value=None) as main:
            x86_lane.main(["refresh"])
            x86_lane.main(["status", "--json"])
        self.assertEqual([c.args[0] for c in main.call_args_list], [["refresh"], ["status", "--json"]])
        with patch.object(x86, "main", side_effect=ValueError("No such host")), self.assertRaises(SystemExit) as end:
            x86_lane.main(["probe", "x86-nosuch"])
        self.assertEqual(str(end.exception), "No such host")

    def test_fleet_and_the_refresh_unit_go_through_the_lane(self):
        fleet = (HERE.parent / "fleet").read_text()
        block = fleet[fleet.index('if [ "${1-}" = x86 ]; then'):]
        block = block[:block.index("\nfi\n")]
        self.assertNotIn("provision/x86.py", block)
        self.assertIn('exec /usr/bin/python3 -B provision/x86_lane.py "$@"', block)
        unit = (HERE / "x86-refresh.service.in").read_text()
        self.assertIn("ExecStart=/usr/bin/python3 -B @ROOT@/provision/x86_lane.py refresh", unit)


if __name__ == "__main__":
    unittest.main()

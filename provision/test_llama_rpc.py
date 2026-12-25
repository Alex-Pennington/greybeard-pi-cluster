"""The llama.cpp RPC window: the on-board script on a fake root, the controller route and the plan."""
from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
import json
import math
import os
from pathlib import Path
import pty
import re
import shutil
import signal
import socket
import struct
import subprocess
import tempfile
import threading
import time
import types
import unittest
from unittest.mock import patch

import cgroup_control as cgroup
import indicators
import llama_rpc
import llama_rpc_control as control
import llama_rpc_plan as planner
import maintenance_cli as cli
import manage
import spool
import swap_off

SERVER = b"pinned server build"
SHA = hashlib.sha256(SERVER).hexdigest()
COORDINATOR = "192.0.2.200"
GROUP = "/system.slice/greybeard-llama-rpc.service"


class Board:
    """A fake root filesystem, with systemctl, systemd-run and vcgencmd acting on it."""

    def __init__(self, root, controllers="cpuset cpu io memory pids", swap=0, available=700000,
                 flags="throttled=0x0", temp="41000"):
        self.root, self.calls, self.state, self.limit, self.flags = root, [], "inactive", "536870912", flags
        self.enforced = True
        for name in ("proc/sys/net/ipv4", "proc/sys/net/core", "sys/fs/cgroup", "var/lib",
                     "sys/class/thermal/thermal_zone0", "run", str(Path(control.BINARY).parent)):
            (root/name).mkdir(parents=True)
        (root/"sys/fs/cgroup/cgroup.controllers").write_text(controllers + "\n")
        (root/"proc/meminfo").write_text("MemAvailable: %d kB\nSwapTotal: %d kB\nSwapFree: %d kB\n"
                                         % (available, swap, swap))
        (root/"sys/class/thermal/thermal_zone0/temp").write_text(temp + "\n")
        for name, value in (("net/ipv4/tcp_low_latency", "0"), ("net/core/rmem_max", "212992"),
                            ("net/core/wmem_max", "212992")):
            (root/"proc/sys"/name).write_text(value + "\n")
        (root/control.BINARY).write_bytes(SERVER)

    def run(self, argv, check=True):
        self.calls.append(argv)
        group = self.root/"sys/fs/cgroup"/GROUP[1:]
        if argv[0] == control.VCGENCMD:
            return self.flags + "\n"
        if argv[0] == control.SYSTEMD_RUN:
            self.state = "active"
            group.mkdir(parents=True)
            if self.enforced:
                (group/"memory.max").write_text(self.limit + "\n")
                (group/"memory.swap.max").write_text("0\n")
                (group/"memory.current").write_text("104857600\n")
                (group/"memory.peak").write_text("209715200\n")
                (group/"memory.swap.current").write_text("0\n")
                (group/"memory.stat").write_text("anon 73400320\nfile 31457280\nkernel 0\n")
                (group/"memory.events").write_text("low 0\nmax 7\noom 0\noom_kill 0\n")
            return ""
        if argv[1] == "stop":
            self.state = "inactive"
            for file in group.glob("*"):
                file.unlink()
            return ""
        if argv[1] == "show":
            return "ActiveState=%s\nResult=success\nControlGroup=%s\n" % (
                self.state, GROUP if self.state == "active" else "")
        return ""

    def start(self, sha=SHA, listening=True, free=8 * 2**30):
        return control.start(self.root, sha, COORDINATOR, run=self.run, address=lambda peer: "192.0.2.10",
                             listening=lambda address: listening, free_disk=lambda root: free)

    def sysctls(self):
        return {name: (self.root/"proc/sys"/name).read_text().strip() for name in control.SYSCTLS}


class OnBoard(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.board = Board(Path(tmp.name))

    def test_start_runs_the_unit_under_the_limits_and_stop_restores_the_board(self):
        board = self.board
        before = board.sysctls()
        result = board.start()
        self.assertEqual((result["changed"], result["unit"], result["memory_max"]), (True, "active", 512 * 2**20))
        self.assertEqual((result["memory_current"], result["memory_peak"], result["swap_current"]),
                         (100 * 2**20, 200 * 2**20, 0))
        self.assertEqual((result["anon"], result["file"], result["oom_kills"]), (70 * 2**20, 30 * 2**20, 0))
        launch = next(c for c in board.calls if c[0] == control.SYSTEMD_RUN)
        for item in ("MemoryMax=512M", "MemorySwapMax=0", "OOMPolicy=stop", "IPAddressDeny=any",
                     "IPAddressAllow=" + COORDINATOR, "DynamicUser=yes"):
            self.assertIn(item, launch)
        self.assertEqual(launch[1], "--unit=greybeard-llama-rpc")
        self.assertEqual(launch[-8:], ["/" + control.BINARY, "--host", "192.0.2.10", "--port", "50052",
                                       "--threads", "3", "--cache"])
        self.assertEqual(board.sysctls(), control.SYSCTLS)
        self.assertEqual(board.start()["changed"], False)                # a second start changes nothing
        self.assertEqual(json.loads((board.root/control.SAVED).read_text()), before)
        after = control.stop(board.root, run=board.run)
        self.assertEqual((after["changed"], after["unit"], after["sysctl_saved"]), (True, "inactive", False))
        self.assertEqual(board.sysctls(), before)
        self.assertEqual(control.stop(board.root, run=board.run)["changed"], False)

    def test_purge_stops_and_removes_only_the_cached_tensors(self):
        board = self.board
        board.start()
        private = board.root/"var/lib/private/greybeard-llama-rpc"       # as DynamicUser lays it out
        (private/"rpc").mkdir(parents=True)
        (board.root/control.STATE).symlink_to(private)
        for name in ("0123456789abcdef", "fedcba9876543210"):
            (private/"rpc"/name).write_bytes(b"tensor")
        (private/"rpc/folder").mkdir()
        (private/"other").write_text("kept")
        result = control.purge(board.root, run=board.run)
        self.assertEqual((result["cache_files_removed"], result["unit"], result["changed"]), (2, "inactive", True))
        self.assertEqual(sorted(f.name for f in private.rglob("*")), ["folder", "other", "rpc"])
        self.assertEqual(control.purge(board.root, run=board.run)["changed"], False)

    def test_refuses_before_any_change(self):
        cases = ((dict(controllers="cpuset cpu io pids"), {}, "no memory cgroup controller"),
                 (dict(swap=102400), {}, "swap is configured"),
                 (dict(flags="throttled=0x50000"), {}, "power or throttle flags"),
                 (dict(temp="71000"), {}, "temperature"),
                 (dict(available=655359), {}, "not enough memory"),
                 ({}, dict(sha="0" * 64), "not the pinned build"),
                 ({}, dict(free=2 * 2**30 - 1), "less than 2 GiB free"))
        for made, asked, why in cases:
            with self.subTest(why=why), tempfile.TemporaryDirectory() as tmp:
                board = Board(Path(tmp), **made)
                before = board.sysctls()
                with self.assertRaisesRegex(control.Refused, why):
                    board.start(**asked)
                self.assertEqual(board.sysctls(), before)
                self.assertFalse((board.root/control.SAVED).exists())
                self.assertFalse([c for c in board.calls if c[0] == control.SYSTEMD_RUN])

    def test_enough_memory_at_the_boundary(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertTrue(Board(Path(tmp), available=655360).start()["changed"])

    def test_a_limit_the_kernel_does_not_hold_or_a_silent_server_is_stopped_and_restored(self):
        for change in (dict(enforced=False), dict(limit="max"), dict(listening=False)):
            with self.subTest(change=change), tempfile.TemporaryDirectory() as tmp:
                board = Board(Path(tmp))
                before = board.sysctls()
                listening = change.pop("listening", True)
                vars(board).update(change)
                with self.assertRaises(RuntimeError):
                    board.start(listening=listening)
                self.assertEqual((board.state, board.sysctls()), ("inactive", before))
                self.assertFalse((board.root/control.SAVED).exists())

    def test_listening_reads_the_socket_table_and_never_connects(self):
        root = self.board.root
        table = root/"proc/net/tcp"
        table.parent.mkdir()
        head = "  sl  local_address rem_address   st tx_queue rx_queue\n"
        row = "   0: %s 00000000:0000 %s 00000000:00000000\n"
        for local, state, expected in (("0A0200C0:C384", "0A", True), ("0A0200C0:C384", "01", False),
                                       ("0B0200C0:C384", "0A", False), ("0A0200C0:C385", "0A", False)):
            table.write_text(head + row % (local, state))
            with patch.object(control.time, "sleep"):
                self.assertEqual(control.listening("192.0.2.10", root, tries=1), expected, (local, state))

    def test_the_unprivileged_status_can_see_the_saved_settings_and_stop_leaves_no_folder(self):
        folder = (self.board.root/control.SAVED).parent
        old = control.os.umask(0o077)
        self.addCleanup(control.os.umask, old)
        self.board.start()
        self.assertEqual(folder.stat().st_mode & 0o777, 0o755)
        control.stop(self.board.root, run=self.board.run)
        self.assertFalse(folder.exists())

    def test_purge_never_follows_a_link_left_in_the_cache_place(self):
        root = self.board.root
        (root/control.STATE).mkdir()
        (root/"etc").mkdir()
        (root/"etc/passwd").write_text("kept")
        (root/control.STATE/"rpc").symlink_to(root/"etc")
        with self.assertRaisesRegex(RuntimeError, "is a link"):
            control.purge(root, run=self.board.run)
        self.assertTrue((root/"etc/passwd").exists())

    def test_fixed_operations_only(self):
        with self.assertRaisesRegex(SystemExit, "LLAMA-FAILED"):
            control.main(["reboot"], self.board.root)
        with patch.object(control.os, "geteuid", return_value=1000):
            with self.assertRaisesRegex(SystemExit, "LLAMA-FAILED"):
                control.main(["stop"], self.board.root)
        with patch.object(control.os, "geteuid", return_value=0):
            for argv in (["start"], ["start", SHA, "8.8.8.8"], ["start", "x", COORDINATOR]):
                with self.assertRaisesRegex(SystemExit, "LLAMA-FAILED"):
                    control.main(argv, self.board.root)
        self.assertEqual(control.main(["status"], self.board.root)["unit"], "inactive")     # any account


class Route(unittest.TestCase):
    NAMES = ("a", "b", "c", "d", "e")

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = p = Path(tmp.name)
        for sub in ("snapshots", "seen", "managed", "drain", "power-hold", "verified", "requests", "jobs",
                    "installed/llama-rpc"):
            (p/sub).mkdir(parents=True)
        for mod in (cli, manage, indicators, spool, swap_off, llama_rpc):
            self.enter(patch.object(mod, "POOL", p))
        self.lacking, self.missing, self.live, self.booted = set(), set(), {}, {}
        self.enter(patch.object(indicators, "STATE", p))
        self.enter(patch.object(llama_rpc, "INSTALLED", p/"installed"))
        self.pin = p/"pin"
        self.pin.write_text(SHA + "\n")
        self.enter(patch.object(llama_rpc, "PIN", self.pin))
        for name in llama_rpc.FILES:
            (p/"installed"/name).write_bytes((manage.HERE/name).read_bytes())
        (p/"installed"/llama_rpc.BINARY).write_bytes(SERVER)
        self.db = {n: dict(name=n, address="192.0.2." + str(i), digest="pin", mac="mac", ssh="fixture")
                   for i, n in enumerate(self.NAMES, 10)}
        for mod in (manage, cli):
            self.enter(patch.object(mod, "roster", return_value=self.db))
        self.enter(patch.object(manage, "audit", side_effect=lambda names: (p, names)))
        self.enter(patch.object(manage, "smoke_manifest", return_value=dict(digest="work")))
        self.enter(patch.object(manage, "smoke_receipt", return_value=dict(conditions=4)))
        self.enter(patch.object(llama_rpc, "PROOF_WAIT", 0))
        self.enter(patch.object(llama_rpc, "SECOND_LOOK", 0))
        self.after, self.during = {}, lambda name, operation: None
        self.enter(patch.object(manage, "policy", return_value="published"))
        self.enter(patch.object(manage, "valid", side_effect=lambda rec, row, now: row["swap"] == 0))
        self.enter(patch.object(manage, "play", side_effect=self.check))
        self.run = self.enter(patch.object(llama_rpc.subprocess, "run", side_effect=self.root_play))
        self.units = dict.fromkeys(self.NAMES, "inactive")
        self.results, self.dirty, self.ran, self.free = {}, set(), [], {}
        (p/"admin.json").touch()
        (p/manage.PI_HOLD).write_text("{}")
        for index, name in enumerate(self.NAMES):
            self.board(name, available=700000 + index)

    def enter(self, mock):
        self.addCleanup(mock.stop)
        return mock.start()

    def board(self, name, mode="off", **facts):
        p, file = self.root, name + ".json"
        row = dict(dict(boot="first", card="card", serial="one", flags="throttled=0x0", temp="41000",
                        swap=0, available=700000, worker="inactive"), **facts)
        (p/"snapshots"/file).write_text(json.dumps(row))
        (p/"verified"/file).write_text(json.dumps(dict(
            boot="first", card="card", serial="one", uid=0, verified=True,
            address=self.db[name]["address"], digest="pin", mode=mode)))
        (p/"seen"/file).write_text(json.dumps(dict(boot="first", checked_in=time.time())))
        (p/"managed"/file).write_text(json.dumps(dict(boot="first", policy="published",
                                                      smoke=dict(conditions=4))))

    def check(self, what, names, folder, extra=(), halt=None):
        if what == "apply":                     # release's own role run
            return {n: 0 for n in names}
        self.assertEqual(what, "llama_rpc_check")
        names = [n for n in names if n not in self.missing]
        for name in names:
            active = self.units[name] == "active"
            row = dict(
                unit=self.units[name], result="success", memory_controller=name not in self.lacking,
                memory_max=control.MEMORY_MAX if active else None,
                memory_current=300 * 2**20 if active else None, memory_peak=400 * 2**20 if active else None,
                swap_current=0 if active else None, anon=280 * 2**20 if active else None,
                file=20 * 2**20 if active else None, oom_kills=0 if active else None, link_mbps="100",
                swap_total_kib=0, available_kib=400000 if active else 700000,
                sysctl={}, sysctl_saved=active or name in self.dirty, binary_sha256=SHA, temp="52000",
                flags="throttled=0x0", port=control.PORT, disk_free=self.free.get(name, 8 * 2**30))
            (folder/(name+".json")).write_text(json.dumps(dict(row, **self.live.get(name, {}))))
        return {n: 0 for n in names}

    def root_play(self, argv, stdout, **kwargs):
        at = next(i for i, item in enumerate(argv) if item.endswith("/run_maintenance.py"))
        name, operation, *extra = argv[at + 1:]
        self.ran.append((name, operation))
        self.during(name, operation)
        mark = cli.CGROUP if operation in ("cgroup-memory-on", "reboot") else llama_rpc.MARK
        self.assertEqual((self.root/"drain"/name).read_text(), mark)    # only on its own drained board
        if operation == "llama-start":
            self.assertEqual(extra, [SHA, COORDINATOR])
        why = self.results.get((name, operation))
        if why:
            stdout.write(('fatal: [%s]: FAILED! => {"rc": 1, "stderr": "%s"}\n' % (name, why)).encode())
            stdout.write(("%s : ok=4 changed=0 unreachable=0 failed=1\n" % name).encode())
            return types.SimpleNamespace(returncode=2)
        if operation in ("cgroup-memory-on", "reboot"):
            if operation == "reboot" and name not in self.missing:
                self.reboot(name)
            stdout.write(("%s : ok=5 changed=1 unreachable=0 failed=0\n" % name).encode())
            return types.SimpleNamespace(returncode=0)
        self.assertIn(operation, ("llama-start", "llama-stop", "llama-purge"))
        self.units[name] = "active" if operation == "llama-start" else "inactive"
        stdout.write(("%s : ok=5 changed=1 unreachable=0 failed=0\n" % name).encode())
        return types.SimpleNamespace(returncode=0)

    def reboot(self, name):
        """A new boot with the memory controller, its check-in and its PWR-off proof."""
        p, file = self.root, name + ".json"
        for sub, change in (("snapshots", {}), ("verified", {}), ("seen", {})):
            row = json.loads((p/sub/file).read_text())
            (p/sub/file).write_text(json.dumps({**row, "boot": "second", **self.booted.get(name, {}).get(sub, {})}))
        self.lacking.discard(name)
        self.live.update({name: self.after[name]} if name in self.after else {})

    def invoke(self, *argv):
        out = io.StringIO()
        with redirect_stdout(out):
            llama_rpc.main(list(argv))
        return out.getvalue()

    def start(self, *more):
        return self.invoke("start", "--coordinator", COORDINATOR, *more)

    def drains(self):
        return sorted(f.name for f in (self.root/"drain").iterdir())

    def test_window_opens_on_the_first_boards_by_name_and_stop_returns_them(self):
        out = self.start()
        self.assertIn("window open on 2 boards", out)
        self.assertEqual(self.drains(), ["a", "b"])
        self.assertEqual(manage.state()["a"][0], "drained")              # out of every plan while it serves
        record = json.loads((self.root/"llama-rpc/window.json").read_text())
        self.assertEqual([b["name"] for b in record["boards"]], ["a", "b"])
        shown = json.loads(self.invoke("status"))
        self.assertEqual((shown["window"], shown["boards"]["a"]["current_mib"], shown["boards"]["a"]["peak_mib"],
                          shown["boards"]["a"]["limit_mib"]), ("open", 300.0, 400.0, 512.0))
        with self.assertRaisesRegex(SystemExit, "open or half closed"):
            self.start()
        other = json.loads(self.invoke("status", "--boards", "c"))["boards"]     # any board, window or not
        self.assertEqual((list(other), other["c"]["memory_controller"], other["c"]["unit"]), (["c"], True, "inactive"))
        out = self.invoke("stop")
        self.assertIn("2 boards restored and released, 0 left drained", out)
        self.assertEqual(self.drains(), [])
        self.assertFalse((self.root/"llama-rpc/window.json").exists())
        self.assertEqual(manage.state()["a"][0], "ready")
        self.assertIn("0 boards restored", self.invoke("stop"))          # a second stop finds nothing
        self.assertEqual(json.loads(self.invoke("status", "--boards", "a"))["window"], "none")
        self.start()
        self.ran.clear()
        self.assertIn("cache was removed", self.invoke("stop", "--purge-cache"))
        self.assertEqual(sorted(self.ran), [("a", "llama-purge"), ("b", "llama-purge")])

    def test_start_needs_the_pi_hold_the_pin_the_protected_copies_and_a_sane_request(self):
        (self.root/manage.PI_HOLD).unlink()
        with self.assertRaisesRegex(SystemExit, "drain-pi"):
            self.start()
        (self.root/manage.PI_HOLD).write_text("{}")
        self.pin.write_text("to be built\n")
        with self.assertRaisesRegex(SystemExit, "No reviewed ARM64 server build"):
            self.start()
        self.pin.write_text(SHA + "\n")
        (self.root/"installed"/llama_rpc.BINARY).write_bytes(b"another build")
        with self.assertRaisesRegex(SystemExit, "not the pinned build"):
            self.start()
        (self.root/"installed"/llama_rpc.BINARY).write_bytes(SERVER)
        (self.root/"installed/maintenance.yml").write_text("changed")
        with self.assertRaisesRegex(SystemExit, "protected copy of maintenance.yml"):
            self.start()
        (self.root/"installed/maintenance.yml").write_bytes((manage.HERE/"maintenance.yml").read_bytes())
        for argv, why in ((("--count", "5"), "--beyond-pilot"), (("--count", "81", "--beyond-pilot"), "1 to 80"),
                          (("--boards", "a", "a"), "distinct enrolled"), (("--boards", "zz"), "distinct enrolled")):
            with self.subTest(argv=argv), self.assertRaisesRegex(SystemExit, why):
                self.start(*argv)
        with self.assertRaisesRegex(SystemExit, "never a worker"):
            self.invoke("start", "--coordinator", "192.0.2.10")
        with self.assertRaisesRegex(SystemExit, "private address"):
            self.invoke("start", "--coordinator", "8.8.8.8")
        self.assertEqual((self.ran, self.drains()), ([], []))
        self.assertIn("window open on 5 boards", self.start("--count", "5", "--beyond-pilot"))

    def test_only_healthy_idle_boards(self):
        (self.root/"power-hold/a").write_text("Power warning requiring inspection\n")
        (self.root/"drain/b").write_text("Operator hold\n")
        self.board("c", flags="throttled=0x50000")
        self.board("d", available=655359)
        with self.assertRaisesRegex(SystemExit, "1 healthy idle boards, 2 asked for"):
            self.start()
        with self.assertRaises(SystemExit) as stopped:
            self.start("--boards", "a", "b", "c", "d", "e", "--beyond-pilot")
        for line in ("a: not ready (held)", "b: not ready (drained)", "c: not ready (held)",
                     "d: less than 640 MiB available"):
            self.assertIn(line, str(stopped.exception))
        self.board("d", temp="70000")
        with patch.object(llama_rpc.tolerance, "tolerated", side_effect=lambda name: name == "e"):
            with self.assertRaises(SystemExit) as stopped:
                self.start("--boards", "d", "e")
        self.assertIn("d: temperature", str(stopped.exception))
        self.assertIn("e: admitted only by power tolerance", str(stopped.exception))
        self.board("d")
        with patch.object(cli, "unfinished_wave", return_value="request-1"):
            with self.assertRaisesRegex(SystemExit, "unfinished wave of request request-1"):
                self.start("--boards", "d")
        self.assertEqual((self.ran, self.drains()), ([], ["b"]))
        self.assertEqual((self.root/"drain/b").read_text(), "Operator hold\n")

    def test_one_board_that_cannot_start_ends_the_whole_window(self):
        self.results[("d", "llama-start")] = "LLAMA-REFUSED: no memory cgroup controller on this board"
        with self.assertRaises(SystemExit) as stopped:
            self.start("--boards", "e", "d")
        self.assertIn("d: no memory cgroup controller", str(stopped.exception))
        self.assertEqual(self.ran.count(("e", "llama-stop")), 1)
        self.assertNotIn(("d", "llama-stop"), self.ran)                  # a refusal changed nothing there
        self.assertEqual((self.drains(), self.units["e"]), ([], "inactive"))
        self.assertFalse((self.root/"llama-rpc/window.json").exists())

    def test_a_failed_start_or_stop_keeps_that_drain_until_stop_succeeds(self):
        self.results[("d", "llama-start")] = "LLAMA-FAILED: the server does not listen"
        self.results[("d", "llama-stop")] = "LLAMA-FAILED: could not restore net/core/rmem_max"
        with self.assertRaises(SystemExit) as stopped:
            self.start("--boards", "e", "d")
        self.assertIn("d: still drained: could not restore", str(stopped.exception))
        self.assertEqual(self.drains(), ["d"])
        self.assertEqual(json.loads(self.invoke("status"))["window"], "half closed")
        with self.assertRaisesRegex(SystemExit, "open or half closed"):
            self.start()
        del self.results[("d", "llama-stop")]
        self.dirty.add("d")                                                # stopped, yet not as it was
        with self.assertRaises(SystemExit):
            self.invoke("stop")
        self.assertEqual(self.drains(), ["d"])
        self.dirty.clear()
        self.assertIn("1 boards restored and released", self.invoke("stop"))
        self.assertEqual(self.drains(), [])

    def test_plan_needs_every_server_and_prints_the_coordinator_command(self):
        summary = self.root/"summary.json"
        summary.write_text(json.dumps(dict(layers=4, block_bytes=[100 * 2**20] * 4, output_bytes=50 * 2**20,
                                           other_bytes=60 * 2**20, kv_bytes_per_token=1024)))
        with self.assertRaisesRegex(SystemExit, "No window"):
            self.invoke("plan", "--summary", str(summary))
        self.start("--boards", "e", "d")
        out = self.invoke("plan", "--summary", str(summary), "--model", "/models/test.gguf")
        self.assertIn("--rpc 192.0.2.14:50052,192.0.2.13:50052", out)
        self.assertIn("--n-gpu-layers 5 --tensor-split 1,4", out)
        self.assertIn("--batch-size 64 --ubatch-size 64", out)
        self.free["e"] = 3 * 2**29 - 1
        with self.assertRaisesRegex(SystemExit, "Less than 1.5 GiB free on: e"):
            self.invoke("plan", "--summary", str(summary))
        self.free.clear()
        self.units["d"] = "failed"
        with self.assertRaisesRegex(SystemExit, "Not every server is running: d"):
            self.invoke("plan", "--summary", str(summary))


class Fleet(Route):
    """keep-going, pick, watch, prepare and the expert plan through the command."""
    for name in [n for n in vars(Route) if n.startswith("test_")]:
        vars()[name] = None
    del name

    def quiet(self, *argv):
        """(stdout, stderr, exit status or message) of one command."""
        out, err, code = io.StringIO(), io.StringIO(), 0
        with redirect_stdout(out), redirect_stderr(err):
            try:
                llama_rpc.main(list(argv))
            except SystemExit as stopped:
                code = stopped.code
        return out.getvalue(), err.getvalue(), code

    def test_keep_going_drops_clean_refusals_only(self):
        self.results[("b", "llama-start")] = "LLAMA-REFUSED: swap is configured"
        self.results[("d", "llama-start")] = "LLAMA-REFUSED: less than 2 GiB free for the tensor cache"
        three = ("--boards", "c", "b", "a", "d", "--keep-going")
        with self.assertRaisesRegex(SystemExit, "Not started"):          # more refusals than allowed
            self.start(*three, "1")
        self.assertEqual((self.drains(), self.units["a"]), ([], "inactive"))
        out = self.start(*three, "2")
        self.assertIn("window open on 2 boards", out)
        self.assertIn("b: swap is configured", out)
        record = json.loads((self.root/"llama-rpc/window.json").read_text())
        self.assertEqual([b["name"] for b in record["boards"]], ["c", "a"])      # the order asked for
        self.assertEqual(self.drains(), ["a", "c"])
        self.invoke("stop")
        self.results[("d", "llama-start")] = "LLAMA-FAILED: the server does not listen"
        with self.assertRaisesRegex(SystemExit, "Not started"):          # a failure closes everything
            self.start(*three, "4")
        self.assertEqual((self.drains(), set(self.units.values())), ([], {"inactive"}))
        for name in ("a", "b"):
            self.results[(name, "llama-start")] = "LLAMA-REFUSED: swap is configured"
        with self.assertRaisesRegex(SystemExit, "Not started"):          # never an empty window
            self.start("--boards", "a", "b", "--keep-going", "2")

    def test_keep_going_never_drops_a_refusal_for_power_or_temperature(self):
        for change in (dict(flags="throttled=0x50000"), dict(temp="70000")):
            with self.subTest(change=change), tempfile.TemporaryDirectory() as tmp:
                with self.assertRaises(control.Refused) as refused:     # the board's own words
                    Board(Path(tmp), **change).start()
                self.results[("b", "llama-start")] = "LLAMA-REFUSED: " + str(refused.exception)
                with self.assertRaisesRegex(SystemExit, "Not started"):
                    self.start("--boards", "a", "b", "c", "--keep-going", "3")
                self.assertEqual((self.drains(), set(self.units.values())), ([], {"inactive"}))

    def test_start_refuses_a_board_with_a_server_or_no_answer_before_any_drain(self):
        for unit in ("active", "activating"):
            self.units["b"] = unit
            with self.assertRaisesRegex(SystemExit, "b: a server is already running"):
                self.start("--boards", "a", "b", "--keep-going", "1")
        self.assertEqual(self.quiet("pick", "--count", "2")[0], "a\nc\n")
        self.units["b"] = "failed"                                       # start clears a failed unit
        self.missing.add("b")
        with self.assertRaisesRegex(SystemExit, "b: not reached by the live check"):
            self.start("--boards", "a", "b", "--keep-going", "1")
        self.assertEqual((self.ran, self.drains()), ([], []))
        self.missing.clear()
        self.start("--boards", "a", "b")

    def test_pick_names_prepared_boards_first_in_a_stable_order(self):
        self.lacking |= {"a", "c"}
        self.live["d"] = dict(swap_total_kib=102400)
        (self.root/"drain/e").write_text("Operator hold\n")
        out, err, code = self.quiet("pick", "--count", "2")
        self.assertEqual((out, code), ("b\na\n", 0))
        self.assertIn("c: fit, not among the 2 asked for", err)
        self.assertIn("d: swap is configured", err)
        self.assertIn("e: not ready (drained)", err)
        self.board("b", available=900000)
        self.assertEqual(self.quiet("pick", "--count", "2")[0], out)
        out, _, code = self.quiet("pick", "--count", "4")
        self.assertEqual((out, code), ("", "3 healthy idle boards, 4 asked for."))
        self.assertEqual((self.ran, self.drains()), ([], ["e"]))
        self.start("--count", "2")
        self.assertEqual(self.drains(), ["a", "b", "e"])                 # start takes what pick names

    def test_watch_prints_extremes_and_stops_at_the_first_fault(self):
        self.assertIn("No window", self.quiet("watch", "--once")[2])
        self.start("--boards", "a", "b")
        out, err, code = self.quiet("watch", "--once")
        self.assertEqual((err, code), ("", 0))
        self.assertEqual(out, "reached 2/2, servers active 2, highest 52.0 C, other flags 0, highest anon 280.0 MiB, "
                              "oom kills 0, lowest available 390.6 MiB\n")
        for change, why in ((dict(unit="failed"), "not active"), (dict(flags="throttled=0x50000"), "flags"),
                            (dict(temp="70000"), "70 C"), (dict(oom_kills=1), "oom kill"),
                            (dict(available_kib=131071), "under 128 MiB")):
            with self.subTest(why=why):
                self.live["b"] = change
                out, err, code = self.quiet("watch", "--once")
                self.assertEqual(code, 1)
                self.assertTrue(err.startswith("b: "), err)
                self.assertIn(why, err)
                self.assertFalse(re.search(r"\bb\b", out), out)
        self.live.clear()
        self.missing.add("b")
        with patch.object(llama_rpc.time, "sleep") as sleep:
            out, err, code = self.quiet("watch", "--once")
        self.assertEqual((code, out.count("reached 1/2"), sleep.call_count), (1, 2, 1))
        self.assertIn("b: not reached, twice", err)
        self.missing.clear()
        with patch.object(llama_rpc.time, "sleep", side_effect=lambda s: (self.root/"llama-rpc/window.json").unlink()):
            self.assertIn("window is closed", self.quiet("watch")[0])
        self.assertTrue((self.root/"llama-rpc/watch.jsonl").read_text().count("\n") > 5)
        self.assertLessEqual(len(list(self.root.glob("llama-rpc-check-*"))), 1)    # watch keeps no folders

    def flow(self, *samples):
        """Fake plays for watch, one a sample: each is a dict of changes, or a function to call first."""
        samples = list(samples)

        def play(what, names, folder, extra=(), halt=None):
            now = samples.pop(0)
            now = now() if callable(now) else now
            self.live = now or {}
            return self.check(what, names, folder, extra)
        return patch.object(manage, "play", side_effect=play)

    def test_watch_reports_a_hot_board_while_another_hangs_and_ends_the_play(self):
        self.start("--boards", "a", "b", "c")
        self.live["c"] = dict(temp="71000", flags="throttled=0x4")
        err, ended = io.StringIO(), []

        def play(what, names, folder, extra=(), halt=None):
            self.check(what, [n for n in names if n != "a"], folder)     # a hangs, by name before c
            limit = time.monotonic() + 20
            while "c: " not in err.getvalue() and time.monotonic() < limit:
                time.sleep(0.01)
            ended.append(("c: " in err.getvalue(), halt.wait(20)))       # said before the play is over
            return {}
        with patch.object(manage, "play", side_effect=play), patch.object(llama_rpc, "FAULT_GRACE", 0.1), \
                redirect_stderr(err), redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as stopped:
            llama_rpc.main(["watch"])
        self.assertEqual((stopped.exception.code, ended), (1, [(True, True)]))
        self.assertEqual(err.getvalue(), "c: power or throttle flags: throttled=0x4; 70 C or more\n")

    def test_watch_bounds_a_sample_keeps_its_rows_and_names_every_fault(self):
        self.start("--boards", "a", "b", "c")
        ended = []

        def hang(what, names, folder, extra=(), halt=None):
            self.check(what, [n for n in names if n != "a"], folder)
            ended.append(halt.wait(20))
            if len(ended) == 2:
                self.live["c"] = dict(oom_kills=2)
            raise RuntimeError("Ansible returned inconsistent results")
        with patch.object(manage, "play", side_effect=hang), patch.object(llama_rpc, "SAMPLE_MOST", 0.1), \
                patch.object(llama_rpc.time, "sleep"):
            out, err, code = self.quiet("watch")
        self.assertEqual((out.count("reached 2/3"), code, ended), (2, 1, [True, True]))
        self.assertEqual(err, "a: not reached, twice in a row\n")       # not b or c, whose reports had landed
        self.missing.add("a")
        with self.flow({}, dict(b=dict(temp="70000"), c=dict(oom_kills=2))), patch.object(llama_rpc.time, "sleep"):
            out, err, code = self.quiet("watch")
        self.assertEqual((sorted(err.splitlines()), code),
                         (["a: not reached, twice in a row", "b: 70 C or more", "c: oom kill"], 1))
        with patch.object(manage, "play", side_effect=ValueError("Require distinct enrolled workers")):
            with self.assertRaises(ValueError):                          # a broken check is no missed board
                self.quiet("watch")

    def test_watch_needs_an_unreadable_value_twice_in_a_row(self):
        self.start("--boards", "a", "b")
        for change, what in ((dict(flags=""), "flags"), (dict(temp=""), "temperature"),
                             (dict(oom_kills=None), "oom kills"), (dict(available_kib=None), "available memory"),
                             (dict(unit="inactive", result="", oom_kills=None), "unit, oom kills")):
            with self.subTest(what=what), patch.object(llama_rpc.time, "sleep"):
                bad = dict(b=change)
                with self.flow(bad, {}, bad, bad) as play:
                    out, err, code = self.quiet("watch")
                self.assertEqual((err, code, play.call_count),
                                 ("b: no reading of " + what + ", twice in a row\n", 1, 4))
                with self.flow(bad, {}) as play:                         # --once takes the second sample
                    self.assertEqual((self.quiet("watch", "--once")[1:], play.call_count), (("", 0), 2))

    def test_watch_ends_plainly_during_a_stop_and_follows_a_new_window(self):
        file = self.root/"llama-rpc/window.json"
        self.start("--boards", "a", "b")

        def begins():                           # a stop begins while the sample runs
            file.write_text(json.dumps(dict(json.loads(file.read_text()), closing=True)))
            return dict(b=dict(unit="inactive"))
        with self.flow(begins):
            out, err, code = self.quiet("watch")
        self.live.clear()
        self.assertEqual((err, code), ("", 0))
        self.assertTrue(out.endswith("The window is closing.\n"), out)
        self.assertEqual(json.loads(self.invoke("status"))["window"], "half closed")
        marks, close = [], llama_rpc.close
        with patch.object(llama_rpc, "close", side_effect=lambda *a: marks.append(llama_rpc.window()) or close(*a)):
            self.invoke("stop")
            self.start("--boards", "a", "b")
            self.invoke("stop")
        self.assertEqual([mark["closing"] for mark in marks], [True, True])          # before any server ends
        self.start("--boards", "a", "b")

        def again(seconds):
            self.invoke("stop")
            self.start("--boards", "c", "d", "e", "--beyond-pilot")
            self.live["d"] = dict(oom_kills=1)
        with patch.object(llama_rpc.time, "sleep", side_effect=again):
            out, err, code = self.quiet("watch")
        self.assertIn("reached 2/2", out)
        self.assertIn("Another window is open. Watching its boards.\nreached 3/3", out)
        self.assertEqual((err, code), ("d: oom kill\n", 1))

    def test_prepare_changes_reboots_checks_and_releases_a_group_at_a_time(self):
        self.lacking |= {"a", "b", "c"}
        out, _, code = self.quiet("prepare", "--boards", "a", "b", "c", "d", "--group", "2")
        self.assertEqual(code, 0, out)
        self.assertIn("3 prepared, 1 already prepared, 0 left out, 0 failed, 0 stopped with their group, 0 not started", out)
        self.assertEqual(sorted(self.ran[:4]), [("a", "cgroup-memory-on"), ("a", "reboot"),
                                                ("b", "cgroup-memory-on"), ("b", "reboot")])
        self.assertEqual(self.ran[4:], [("c", "cgroup-memory-on"), ("c", "reboot")])
        self.assertEqual((self.drains(), manage.state()["a"][0]), ([], "ready"))

    def test_prepare_leaves_unfit_boards_out_and_carries_on(self):
        self.lacking |= set(self.NAMES)
        (self.root/"drain/a").write_text("Operator hold\n")
        self.board("b", flags="throttled=0x50000")
        with patch.object(cli, "unfinished_wave", side_effect=lambda name: "request-1" if name == "c" else None):
            out, _, code = self.quiet("prepare", "--boards", "a", "b", "c", "d")
        self.assertEqual(code, 1)
        self.assertIn("1 prepared, 0 already prepared, 3 left out, 0 failed, 0 stopped with their group, 0 not started", out)
        self.assertIn("unfinished wave of request request-1", out)
        self.assertEqual(self.drains(), ["a"])
        self.assertEqual({name for name, _ in self.ran}, {"d"})
        self.assertEqual((self.root/"drain/a").read_text(), "Operator hold\n")

    def fresh(self):
        """Every board ready again and without the controller."""
        for kept in (self.results, self.missing, self.live, self.booted, self.ran, self.after):
            kept.clear()
        self.during = lambda name, operation: None
        for name in self.NAMES:
            self.board(name)
            for hold in ("drain", "power-hold"):
                (self.root/hold/name).unlink(missing_ok=True)
        self.lacking |= set(self.NAMES)

    def three(self):
        return self.quiet("prepare", "--boards", "a", "b", "c", "--group", "2")

    def test_prepare_stops_the_whole_group_at_the_step_that_failed(self):
        hand = ("./fleet maintain %s cgroup-memory-on", "./fleet maintain %s reboot", "./fleet llama-rpc status --boards %s",
                "./fleet maintain %s release")
        # case: why b failed, the last step b did, the last step a did
        cases = dict(change=("cgroup-memory-on: Maintenance failed", 0, 1), play=("reboot: Maintenance failed", 1, 2),
                     gone=("did not come back", 2, 3), controller=("no memory controller", 2, 3),
                     hot=("65 C", 2, 3), flags=("power or throttle flags after the reboot", 2, 3),
                     swap=("swap changed", 2, 3), proof=("no PWR-off proof", 3, 3), same=("no PWR-off proof", 3, 3),
                     hold=("power hold after the reboot", 3, 3))
        for case, (why, reached, other) in cases.items():
            with self.subTest(case=case):
                self.fresh()
                if case in ("change", "play"):
                    self.results[("b", dict(change="cgroup-memory-on", play="reboot")[case])] = "boom"
                self.after.update({k: {"b": v} for k, v in dict(
                    controller=dict(memory_controller=False), hot=dict(temp="65000"),
                    flags=dict(flags="throttled=0x50000"), swap=dict(swap_total_kib=5)).items()}.get(case, {}))
                self.booted.update(dict(proof={"b": dict(verified=dict(mode="flash"))},
                                        same={"b": {k: dict(boot="first") for k in ("snapshots", "verified", "seen")}}
                                        ).get(case, {}))
                original = self.reboot

                def reboot(name):
                    original(name)
                    if name == "b" and case == "gone":
                        self.missing.add("b")
                    if name == "b" and case == "hold":
                        (self.root/"power-hold/b").write_text("Power warning requiring inspection\n")
                with patch.object(self, "reboot", side_effect=reboot):
                    out, _, code = self.three()
                self.assertEqual(code, 1)
                self.assertIn("0 prepared, 0 already prepared, 0 left out, 1 failed, 1 stopped with their group, "
                              "1 not started", out)
                lines = {line[2]: line for line in out.splitlines() if line.startswith("  ")}
                self.assertEqual(sorted(lines), ["a", "b"])
                self.assertIn("b: FAILED, still drained, last step done: " + llama_rpc.REACHED[reached] + ": ", lines["b"])
                self.assertIn(why, lines["b"])
                self.assertIn("a: stopped, still drained, last step done: " + llama_rpc.REACHED[other], lines["a"])
                for name, step in (("a", other), ("b", reached)):
                    for index, text in enumerate(hand):
                        self.assertEqual(text % name in lines[name], index >= step, (name, text))
                self.assertEqual(self.drains(), ["a", "b"])              # nobody was released
                self.assertEqual(("a", "reboot") in self.ran, case != "change")
                self.assertNotIn("c", {name for name, _ in self.ran})
                self.assertEqual((self.root/"llama-rpc/prepare.txt").read_text(), out[out.index("llama-rpc prepare:"):])

    def test_prepare_releases_nobody_after_a_failed_release(self):
        self.fresh()
        with patch.object(manage, "audit", side_effect=lambda names: (self.root, [] if names == ["a"] else names)):
            out, _, code = self.three()
        self.assertEqual((code, self.drains()), (1, ["a", "b"]))
        self.assertIn("a: FAILED, still drained, last step done: checked on the new boot: release: Health check failed", out)
        self.assertIn("b: stopped, still drained", out)
        self.assertIn("1 not started", out)

    def test_prepare_touches_nothing_while_a_board_is_lost(self):
        for case, why in (("other", "e: drained by an unfinished"), ("named", "b: drained by an unfinished"),
                          ("silent", "e: drained by an unfinished memory controller change; it does not answer"),
                          ("offline", "b: offline"), ("unreached", "b: not reached by the live check")):
            with self.subTest(case=case):
                self.fresh()
                left = {"other": "e", "silent": "e", "named": "b"}.get(case)
                if left:
                    (self.root/"drain"/left).write_text(cli.CGROUP)
                if case == "offline":
                    (self.root/"seen/b.json").unlink()
                self.missing |= {"silent": {"e"}, "unreached": {"b"}}.get(case, set())
                code = self.three()[2]
                self.assertIn("Nothing was changed", code)
                self.assertIn(why, code)
                if case in ("other", "named"):          # no controller: the change comes before any release
                    self.assertLess(code.index("cgroup-memory-on"), code.index(" release"))
                if case == "silent":
                    self.assertNotIn(" release", code)
                self.assertEqual((self.ran, self.drains()), ([], [left] if left else []))
        self.fresh()
        self.lacking.discard("b")
        (self.root/"drain/b").write_text(cli.CGROUP)
        code = self.three()[2]
        self.assertIn("the controller is there: ./fleet llama-rpc status --boards b", code)
        self.assertNotIn("cgroup-memory-on", code)

    def test_prepare_looks_for_a_lost_board_again_before_each_group(self):
        for case in ("silent", "offline", "drained"):
            with self.subTest(case=case):
                self.fresh()

                def lose(name, operation):
                    if (name, operation) == ("a", "reboot"):
                        if case == "silent":
                            self.missing.add("c")
                        elif case == "offline":
                            (self.root/"seen/d.json").unlink()           # named, and not of the next group
                        else:
                            (self.root/"drain/e").write_text(cli.CGROUP)
                self.during = lose
                out, _, code = self.quiet("prepare", "--boards", "a", "b", "c", "d", "--group", "2")
                self.assertEqual(code, 1)
                self.assertIn("2 prepared", out)
                self.assertIn(dict(silent="c: FAILED, not drained: not reached", offline="d: FAILED, not drained: offline",
                                   drained="e: FAILED, still drained: drained by an unfinished")[case], out)
                self.assertEqual({name for name, _ in self.ran}, {"a", "b"})

    def busy(self):
        """Which controller locks another process would find taken."""
        out = []
        for name in ("configure", "workload"):
            try:
                with manage.exclusive(name):
                    pass
            except BlockingIOError:
                out.append(name)
        return out

    def test_prepare_holds_both_locks_from_the_drain_to_the_first_look(self):
        self.fresh()
        held, original = [], self.check

        def check(what, names, folder, extra=(), halt=None):
            held.append((what, "drained" if self.drains() else "free", self.busy()))
            return original(what, names, folder, extra)
        self.during = lambda name, operation: held.append((operation, "drained", self.busy()))
        proven = llama_rpc.proven

        def after(*args):
            held.append(("proven", "drained", self.busy()))
            return proven(*args)
        with patch.object(manage, "play", side_effect=check), patch.object(llama_rpc, "proven", side_effect=after):
            self.assertEqual(self.quiet("prepare", "--boards", "a")[2], 0)
        both = ["configure", "workload"]
        self.assertEqual(held, [("llama_rpc_check", "free", []), ("llama_rpc_check", "free", both),
                                ("cgroup-memory-on", "drained", both), ("reboot", "drained", both),
                                ("llama_rpc_check", "drained", both), ("proven", "drained", []),
                                ("apply", "drained", both)])              # release's own locks

    def test_prepare_waits_for_a_busy_lock_and_gives_up_without_a_change(self):
        for name in ("configure", "workload"):
            for patient in (True, False):
                with self.subTest(name=name, patient=patient):
                    self.fresh()
                    lock = manage.exclusive(name)
                    lock.__enter__()
                    freed = []

                    def sleep(seconds):
                        if patient and not freed:
                            lock.__exit__(None, None, None)
                            freed.append(name)
                    when_free = manage.when_free
                    with patch.object(manage, "when_free", side_effect=lambda act: when_free(
                            act, sleep=sleep, wait=60 if patient else 0)):
                        out, err, code = self.quiet("prepare", "--boards", "a")
                    self.assertIn("The controller is busy", err)
                    if patient:
                        self.assertEqual((code, freed), (0, [name]))
                    else:
                        lock.__exit__(None, None, None)
                        self.assertEqual((code, self.ran, self.drains()), (1, [], []))
                        self.assertIn("Controller busy", err)
                        self.assertIn("1 not started", out)

    def test_only_one_prepare_at_a_time(self):
        self.fresh()
        with manage.exclusive("llama-rpc-prepare"):
            self.assertIn("Another prepare is running", self.quiet("prepare", "--boards", "a")[2])
        self.assertEqual((self.ran, self.drains()), ([], []))

    def test_prepare_checks_each_board_again_right_before_the_reboot(self):
        def drop():
            (self.root/"drain/b").unlink()

        def other():
            (self.root/"drain/b").write_text("Operator hold\n")

        def hold():
            (self.root/"power-hold/b").write_text("Power warning requiring inspection\n")

        def rebooted():
            self.reboot("b")

        def offline():
            (self.root/"seen/b.json").unlink()
        for change, why in ((drop, "its drain was removed"), (other, "its drain was removed or replaced"),
                            (hold, "power hold before the reboot"), (rebooted, "status changed"),
                            (offline, "status changed before the reboot (offline)")):
            with self.subTest(change=change.__name__):
                self.fresh()
                maintain = cli.maintain

                def then(name, operation, *more, **options):
                    maintain(name, operation, *more, **options)
                    if (name, operation) == ("b", "cgroup-memory-on"):
                        change()
                with patch.object(cli, "maintain", side_effect=then):
                    out, _, code = self.three()
                self.assertEqual(code, 1)
                self.assertIn("b: FAILED", out)
                self.assertIn(why, out)
                self.assertEqual({operation for _, operation in self.ran}, {"cgroup-memory-on"})

    def test_prepare_leaves_out_a_board_with_live_flags_or_a_server(self):
        self.fresh()
        self.live["a"] = dict(flags="throttled=0x50005")                 # the snapshot is still clean
        self.units["b"] = "active"
        out, _, code = self.quiet("prepare", "--boards", "a", "b", "c", "--group", "3")
        self.assertEqual((code, {name for name, _ in self.ran}, self.drains()), (1, {"c"}, []))
        self.assertIn("1 prepared, 0 already prepared, 2 left out", out)
        self.assertIn("a: left out: power flags or a running server", out)
        self.assertIn("b: left out: power flags or a running server", out)

    def test_the_change_and_the_reboot_are_bounded_only_in_a_group(self):
        self.fresh()
        self.assertEqual(self.quiet("prepare", "--boards", "a")[2], 0)
        limits = [[item for item in call.args[0] if "RuntimeMaxSec" in item] for call in self.run.call_args_list]
        self.assertEqual(limits, [["RuntimeMaxSec=300"], ["RuntimeMaxSec=900"]])
        self.run.reset_mock()
        (self.root/"drain/b").write_text(cli.CGROUP)
        with redirect_stdout(io.StringIO()):
            cli.maintain("b", "cgroup-memory-on", [], manage.new_dir("maintenance"))
        self.assertEqual(self.run.call_args.args[0], [                    # the operator's route, word for word
            "sudo", "-n", "systemd-run", "--collect", "--quiet", "--wait", "--pipe", "--uid=greybeard-admin",
            "--gid=greybeard-admin", "-p", "NoNewPrivileges=yes", "-p",
            "LoadCredential=maintenance:/etc/greybeard-admin/maintenance", "/usr/bin/python3", "-I", "-B",
            "/opt/greybeard-admin/run_maintenance.py", "b", "cgroup-memory-on"])
        self.assertIsNone(self.run.call_args.kwargs["timeout"])

    def test_ctrl_c_on_a_real_terminal_waits_for_the_root_play(self):
        """A pty, a stand-in sudo that works for a second, Ctrl-C at once: nothing may return before it ends."""
        bin, done = self.root/"bin", self.root/"done"
        bin.mkdir()
        (bin/"sudo").write_text("#!/bin/sh\ntouch %s/began\nsleep 1\ntouch %s\n" % (self.root, done))
        (bin/"sudo").chmod(0o755)
        for call in ('llama_rpc.each(["a", "b"], "llama-start")',
                     'llama_rpc.Prepare({}, ["a"], []).together(["a"], "reboot", 900, 2)'):
            for file in (done, self.root/"began"):
                file.unlink(missing_ok=True)
            code = ("import sys; sys.path.insert(0, %r)\nfrom pathlib import Path\n"
                    "import llama_rpc, manage, maintenance_cli as cli\n"
                    "for m in (llama_rpc, manage, cli): m.POOL = Path(%r)\n"
                    "try:\n    %s\nexcept (KeyboardInterrupt, SystemExit): pass\n" % (
                        str(manage.HERE), str(self.root), call))
            pid, terminal = pty.fork()
            if not pid:
                os.environ["PATH"] = str(bin) + ":" + os.environ["PATH"]
                os.execv("/usr/bin/python3", ["python3", "-B", "-c", code])
            deadline = time.monotonic() + 20
            while not (self.root/"began").exists() and time.monotonic() < deadline:
                time.sleep(0.02)
            os.write(terminal, b"\x03")
            if "each" in call:              # start and stop also hold back a second one.
                time.sleep(0.3)
                os.write(terminal, b"\x03")
            os.waitpid(pid, 0)              # The locks are held until this returns.
            self.assertTrue(done.exists(), call)
            os.close(terminal)

    def test_an_interrupt_waits_until_the_threads_have_started(self):
        submit = llama_rpc.ThreadPoolExecutor.submit

        def cut(pool, *args):
            os.kill(os.getpid(), signal.SIGINT)
            started.append(submit(pool, *args))
            return started[-1]
        for call in (lambda: llama_rpc.sample(["a"]),
                     lambda: llama_rpc.Prepare(self.db, ["a", "b"], []).together(["a", "b"], "reboot", 1, 2)):
            started = []
            with patch.object(llama_rpc.ThreadPoolExecutor, "submit", cut), redirect_stdout(io.StringIO()), \
                    redirect_stderr(io.StringIO()), self.assertRaises(KeyboardInterrupt):
                call()
            self.assertTrue(started and all(job.done() for job in started))
        self.assertEqual(len(started), 2)

    def test_a_rebooted_board_gets_a_second_look(self):
        self.fresh()
        original, looks = self.check, []

        def check(what, names, folder, extra=(), halt=None):
            if what == "llama_rpc_check" and self.drains():
                looks.append(sorted(names))
                names = [n for n in names if n != "b" or len(looks) > 1]
            return original(what, names, folder, extra)
        with patch.object(manage, "play", side_effect=check):
            out, _, code = self.quiet("prepare", "--boards", "a", "b", "--group", "2")
        self.assertEqual((code, looks), (0, [["a", "b"], ["b"]]), out)

    def test_prepare_waits_for_the_proof_of_the_new_boot(self):
        self.fresh()
        self.booted["a"] = dict(verified=dict(mode="flash"))
        waits = []

        def sleep(seconds):
            waits.append(seconds)
            if len(waits) == 2:
                file = self.root/"verified/a.json"
                file.write_text(json.dumps(dict(json.loads(file.read_text()), mode="off")))
        with patch.object(llama_rpc, "PROOF_WAIT", 60), patch.object(llama_rpc, "SECOND_LOOK", 0), \
                patch.object(llama_rpc.time, "sleep", side_effect=sleep):
            out, _, code = self.quiet("prepare", "--boards", "a")
        self.assertEqual((code, waits), (0, [llama_rpc.PROOF_POLL] * 2), out)

    def test_an_interrupted_prepare_says_what_it_leaves(self):
        def signalled(number):
            return lambda: os.kill(os.getpid(), number)
        for operation, reached in (("cgroup-memory-on", 1), ("reboot", 2)):
            for number in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
                with self.subTest(operation=operation, number=number):
                    self.fresh()
                    out, err = io.StringIO(), io.StringIO()

                    def during(name, now):
                        if (name, now) == ("b", operation):
                            signalled(number)()
                            limit = time.monotonic() + 20
                            while "Interrupted" not in err.getvalue() and time.monotonic() < limit:
                                time.sleep(0.01)
                            said.append(out.getvalue().count("llama-rpc prepare:"))
                            locks.append(self.busy())
                    self.during, said, locks = during, [], []
                    with redirect_stdout(out), redirect_stderr(err), self.assertRaisesRegex(SystemExit, "Interrupted"):
                        llama_rpc.main(["prepare", "--boards", "a", "b", "c", "--group", "2"])
                    self.assertEqual((said, locks), ([1], [["configure", "workload"]]))     # at once, locks held
                    last = out.getvalue()[out.getvalue().rindex("llama-rpc prepare:"):]
                    for name in ("a", "b"):
                        self.assertIn("%s: stopped, still drained, last step done: %s"
                                      % (name, llama_rpc.REACHED[reached]), last)
                    self.assertIn("1 not started", last)
                    self.assertEqual(self.drains(), ["a", "b"])
                    self.assertEqual({now for _, now in self.ran} == {"cgroup-memory-on"}, reached == 1)
        self.fresh()
        with patch.object(llama_rpc, "proven", side_effect=OSError("disk")), self.assertRaises(OSError):
            with redirect_stdout(io.StringIO()) as out:
                llama_rpc.main(["prepare", "--boards", "a"])
        self.assertIn("a: stopped, still drained, last step done: checked on the new boot", out.getvalue())
        self.assertEqual(signal.getsignal(signal.SIGTERM), signal.SIG_DFL)          # handlers are put back

    def test_prepare_refuses_a_bad_request_before_any_change(self):
        for argv, why in ((("--boards", "a", "a"), "distinct"), (("--boards", "zz"), "distinct"),
                          (("--boards", "a", "--group", "9"), "1 to 8")):
            self.assertIn(why, self.quiet("prepare", *argv)[2])
        (self.root/"installed/cgroup_control.py").write_text("changed")
        self.assertIn("protected copy of cgroup_control.py", self.quiet("prepare", "--boards", "a")[2])
        self.assertEqual((self.ran, self.drains()), ([], []))

    def test_expert_plan_through_the_command(self):
        summary = self.root/"summary.json"
        summary.write_text(json.dumps(moe()))
        self.start("--boards", "b", "a")
        out = self.invoke("plan", "--summary", str(summary), "--experts", "--extra", "192.0.2.99:50052:1000")
        self.assertIn("--rpc 192.0.2.11:50052,192.0.2.10:50052,192.0.2.99:50052", out)
        self.assertIn('"mode": "pairs"', out)
        self.assertIn("Safe only with the patched coordinator, llama-server-moe, which sends weights in 11 MiB", out)
        self.assertIn("about 660 MiB under its 512 MiB limit", out)
        self.assertIn("\nllama-server-moe --model", out)
        for extra, why in (("192.0.2.12:50052:100", "never a board"), ("8.8.8.8:50052:100", "private"),
                           ("192.0.2.99:x:100", "ADDRESS:PORT:MIB")):
            with self.assertRaisesRegex(SystemExit, why):
                self.invoke("plan", "--summary", str(summary), "--experts", "--extra", extra)
        with self.assertRaisesRegex(SystemExit, "belongs to plan --experts"):
            self.invoke("plan", "--summary", str(summary), "--extra", "192.0.2.99:50052:1000")


EACH = 230686720        # One expert tensor of the real Q3_K_S file.


def moe(gate=EACH, up=EACH, down=EACH, layers=48):
    """A summary shaped like the real model: about 1.6 GiB that is not an expert tensor."""
    downs = down if isinstance(down, list) else [down] * layers
    experts = [[gate, up, downs[i]] for i in range(layers)]
    rest = 1600 * 2**20
    return dict(layers=layers, block_bytes=[sum(block) for block in experts], expert_bytes=experts,
                output_bytes=0, other_bytes=rest, kv_bytes_per_token=1024)


def ends(count):
    return ["10.0.%d.%d:50052" % (i // 200, i % 200 + 1) for i in range(count)]


def placed(plan):
    """{tensor name: endpoint} by matching every expert name against the override patterns."""
    argv = plan["argv"]
    rules = [rule.split("=") for rule in argv[argv.index("--override-tensor") + 1].split(",")]
    out = {}
    for block in range(48):
        for part in planner.EXPERTS:
            name = "blk.%d.ffn_%s_exps.weight" % (block, part)
            found = [device for pattern, device in rules if re.search(pattern, name)]
            assert len(found) <= 1, (name, found)
            if found:
                out[name] = found[0][len("RPC0["):-1]
    return out


class Experts(unittest.TestCase):
    def test_summary_sizes_expert_tensors_from_dimensions_and_type(self):
        def string(value):
            return struct.pack("<Q", len(value)) + value.encode()

        def number(key, value):
            return string(key) + struct.pack("<II", 4, value)

        meta = [string("general.architecture") + struct.pack("<I", 8) + string("moe"), number("moe.block_count", 1),
                number("moe.embedding_length", 256), number("moe.attention.head_count", 8)]
        infos, offset = b"", 0
        for part, kind, space in (("gate", 11, 448), ("up", 12, 608), ("down", 14, 864)):
            infos += string("blk.0.ffn_%s_exps.weight" % part) + struct.pack("<IQQIQ", 2, 256, 4, kind, offset)
            offset += space                                             # more than the tensor: padding
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp)/"m.gguf"
            head = b"GGUF" + struct.pack("<IQQ", 3, 3, len(meta)) + b"".join(meta) + infos
            file.write_bytes(head + b"\0" * (-len(head) % 32 + offset))
            found = planner.summarize(file)
            self.assertEqual(found["expert_bytes"], [[440, 576, 840]])
            self.assertEqual(found["block_bytes"], [448 + 608 + 864])
            self.assertEqual(planner.summarize(gguf(Path(tmp)/"d.gguf"))["expert_bytes"], [])

    def test_72_boards_hold_all_144_tensors_and_a_growing_window_moves_none(self):
        plans = {n: planner.plan_experts(moe(), ends(n)) for n in (16, 32, 71, 72, 80)}
        maps = {n: placed(plan) for n, plan in plans.items()}
        for small, large in ((16, 32), (32, 71), (71, 72)):
            self.assertEqual(maps[small], {k: maps[large][k] for k in maps[small]})
        full = plans[72]
        self.assertEqual((len(maps[72]), full["tensors_on_boards"], full["tensors_on_coordinator"],
                          full["blocks_on_boards"], full["mode"]), (144, 144, 0, 48, "pairs"))
        self.assertEqual(full["per_board_mib"], [440] * 72)
        self.assertEqual((full["coordinator_weights_mib"], full["coordinator_mib"]), (1600, 1696))
        self.assertEqual((plans[71]["tensors_on_coordinator"], plans[71]["coordinator_weights_mib"]), (2, 2040))
        self.assertEqual({k for k in maps[72] if k not in maps[71]},
                         {"blk.46.ffn_down_exps.weight", "blk.47.ffn_down_exps.weight"})
        self.assertEqual((plans[16]["tensors_on_boards"], plans[32]["tensors_on_boards"]), (32, 64))
        self.assertEqual((plans[80]["boards"], plans[80]["boards_used"]), (80, 72))
        for plan in plans.values():
            self.assertLessEqual(max(plan["per_board_mib"]), 448)
        names = ends(72)                    # three boards for two blocks
        for block, part, board in ((0, "gate", 0), (0, "up", 0), (1, "up", 1), (0, "down", 2), (1, "down", 2),
                                   (11, "gate", 16)):
            self.assertEqual(maps[72]["blk.%d.ffn_%s_exps.weight" % (block, part)], names[board])

    def test_the_command_line_and_exact_name_anchoring(self):
        argv = planner.plan_experts(moe(), ends(3), model="/m.gguf")["argv"]
        at = argv.index("--override-tensor")
        self.assertEqual(argv.count("--override-tensor"), 1)
        self.assertEqual(argv[at + 1].split(",")[0], r"^blk\.0\.ffn_(gate|up)_exps\.weight$=RPC0[10.0.0.1:50052]")
        self.assertEqual(argv[:at], ["llama-server-moe", "--model", "/m.gguf", "--rpc", ",".join(ends(3)),
                                     "--n-gpu-layers", "0"])
        self.assertEqual(argv[at + 2:], ["--load-mode", "mmap", "--no-repack", "--no-op-offload", "--fit", "off",
                                         "--ctx-size", "2048", "--batch-size", "64", "--ubatch-size", "64",
                                         "--parallel", "1", "--host", "127.0.0.1"])
        for pattern in (rule.split("=")[0] for rule in argv[at + 1].split(",")):
            for other in ("blk.10.ffn_gate_exps.weight", "blk.11.ffn_down_exps.weight", "blk.1.ffn_gate_shexp.weight",
                          "blk.1.ffn_gate_exps.weight_x", "v.blk.1.ffn_gate_exps.weight"):
                self.assertIsNone(re.search(pattern, other), (pattern, other))

    def test_one_tensor_a_board_when_gate_and_up_do_not_share(self):
        down = [288 * 2**20 if i % 2 else 420 * 2**20 for i in range(48)]
        summary = moe(288 * 2**20, 288 * 2**20, down)
        small, full = (planner.plan_experts(summary, ends(n)) for n in (16, 72))
        self.assertEqual((full["mode"], full["blocks_on_boards"], full["tensors_on_boards"],
                          full["tensors_on_coordinator"]), ("single", 24, 72, 72))
        self.assertEqual(full["per_board_mib"][:6], [288, 288, 420, 288, 288, 288])
        self.assertEqual(full["coordinator_weights_mib"], 1600 + 48 * 576 + 24 * 420 + 24 * 288
                         - (24 * 576 + 12 * 420 + 12 * 288))
        self.assertEqual(placed(small), {k: placed(full)[k] for k in placed(small)})
        self.assertEqual(placed(full)["blk.1.ffn_gate_exps.weight"], ends(72)[3])
        # The mode is the model's: one large down tensor at the end decides it for a window of any size.
        late = moe(down=[EACH] * 47 + [300 * 2**20])
        self.assertEqual(planner.plan_experts(late, ends(3))["mode"], "single")

    def test_extra_servers_take_whole_tensors_after_the_boards(self):
        summary = moe(288 * 2**20, 288 * 2**20, 420 * 2**20)
        extra = [("10.9.0.1:50052", 1000 * 2**20), ("10.9.0.2:6000", 500 * 2**20)]
        plan = planner.plan_experts(summary, ends(72), extra=extra)
        self.assertEqual((plan["extra_mib"], plan["tensors_on_extras"], plan["tensors_on_coordinator"]),
                         ([996, 288], 4, 68))
        where = placed(plan)
        self.assertEqual([where["blk.24.ffn_%s_exps.weight" % part] for part in planner.EXPERTS],
                         ["10.9.0.1:50052"] * 3)
        self.assertEqual(where["blk.25.ffn_gate_exps.weight"], "10.9.0.2:6000")
        argv = plan["argv"]
        self.assertEqual(argv[argv.index("--rpc") + 1], ",".join(ends(72) + [e for e, _ in extra]))
        self.assertEqual(planner.plan_experts(moe(), ends(72), extra=extra)["extra_mib"], [0, 0])
        self.assertEqual(planner.extra_server("10.9.0.1:50052:4096"), ("10.9.0.1:50052", 4096 * 2**20))
        for text in ("10.9.0.1:50052", "host:50052:10", "127.0.0.1:50052:10", "10.9.0.1:0:10",
                     "10.9.0.1:70000:10", "10.9.0.1:50052:0"):
            with self.subTest(text=text), self.assertRaises(planner.Unfit):
                planner.extra_server(text)

    def test_no_boards_at_all(self):
        summary = moe(500 * 2**20, 500 * 2**20, 500 * 2**20, layers=2)          # more than a board could hold
        extra = ["10.9.0.1:50052:1500", "10.9.0.2:6000:1000"]
        plan = planner.plan_experts(summary, [], extra=[planner.extra_server(text) for text in extra])
        self.assertEqual((plan["mode"], plan["boards"], plan["boards_used"], plan["per_board_mib"], plan["extra_mib"],
                          plan["tensors_on_extras"], plan["tensors_on_coordinator"], plan["coordinator_weights_mib"]),
                         ("extras", 0, 0, [], [1500, 1000], 5, 1, 1600 + 500))
        self.assertEqual(placed(plan)["blk.1.ffn_gate_exps.weight"], "10.9.0.2:6000")
        self.assertEqual(plan["argv"][plan["argv"].index("--rpc") + 1], "10.9.0.1:50052,10.9.0.2:6000")
        with self.assertRaisesRegex(planner.Unfit, "1 to 95"):
            planner.plan_experts(summary, [])
        with self.assertRaisesRegex(planner.Unfit, "no expert tensor fits"):
            planner.plan_experts(summary, [], extra=[("10.9.0.1:50052", 499 * 2**20)])
        with tempfile.TemporaryDirectory() as tmp:
            tool = Path(tmp)/"llama_rpc_plan.py"        # alone in a folder: nothing of the fleet to read
            tool.write_bytes((manage.HERE/tool.name).read_bytes())
            (Path(tmp)/"s.json").write_text(json.dumps(summary))
            run = lambda *more: subprocess.run(["/usr/bin/python3", "-I", "-B", tool.name, "experts", "s.json", "/m x.gguf",
                                                *more], cwd=tmp, capture_output=True, text=True)
            for options in (["--extra", *extra], ["--extra", extra[0], "--extra", extra[1]]):
                done = run(*options)
                shown, note, command = done.stdout.splitlines()
                self.assertEqual(json.loads(shown), {k: v for k, v in plan.items() if k != "argv"})
                self.assertEqual(note, planner.PATCHED_ONLY)
                self.assertTrue(command.startswith("llama-server-moe --model '/m x.gguf' --rpc 10.9.0.1:50052,"), command)
            self.assertEqual(run("--extra", "10.9.0.1:50052").stderr, "No plan: an extra server is ADDRESS:PORT:MIB\n")
            self.assertEqual(run().returncode, 2)
            self.assertEqual(sorted(f.name for f in Path(tmp).iterdir()), ["llama_rpc_plan.py", "s.json"])

    def test_limits(self):
        with self.assertRaisesRegex(planner.Unfit, "needs 449 MiB"):
            planner.plan_experts(moe(down=449 * 2**20), ends(3))
        with self.assertRaisesRegex(planner.Unfit, "1 to 95"):
            planner.plan_experts(moe(), ends(96))
        with self.assertRaisesRegex(planner.Unfit, "1 to 95"):
            planner.plan_experts(moe(), ends(95), extra=[("10.9.0.1:50052", 1)])
        with self.assertRaisesRegex(planner.Unfit, "twice"):
            planner.plan_experts(moe(), ends(2), extra=[(ends(1)[0], 1)])
        with self.assertRaisesRegex(planner.Unfit, "run summarize again"):
            planner.plan_experts(dict(moe(), expert_bytes=[]), ends(3))
        with self.assertRaisesRegex(planner.Unfit, "1 to 15"):
            planner.plan(moe(), ends(16))


def gguf(path, layers=3, block=4096, output=True, extra=()):
    """A GGUF version 3 file with only the header this reader uses and empty weights of the stated sizes."""
    def string(value):
        raw = value.encode()
        return struct.pack("<Q", len(raw)) + raw

    def pair(key, kind, value):
        return string(key) + struct.pack("<I", kind) + value

    meta = [pair("general.architecture", 8, string("llama")), pair("general.name", 8, string("fixture")),
            pair("llama.block_count", 4, struct.pack("<I", layers)),
            pair("llama.embedding_length", 4, struct.pack("<I", 64)),
            pair("llama.attention.head_count", 4, struct.pack("<I", 8)),
            pair("llama.attention.head_count_kv", 4, struct.pack("<I", 2)),
            pair("tokenizer.ggml.tokens", 9, struct.pack("<IQ", 8, 2) + string("a") + string("b")),
            pair("tokenizer.ggml.scores", 9, struct.pack("<IQ", 6, 2) + struct.pack("<ff", 0, 0)), *extra]
    names = ["token_embd.weight"] + ["blk.%d.%s" % (i, part) for i in range(layers) for part in ("attn", "ffn")]
    names += ["output_norm.weight"] + (["output.weight"] if output else [])
    sizes = {name: block // 2 if name.startswith("blk.") else 1024 if "embd" in name or name == "output.weight"
             else 32 for name in names}
    infos, offset = b"", 0
    for name in names:
        infos += string(name) + struct.pack("<IQIQ", 1, sizes[name], 0, offset)
        offset += sizes[name]
    head = b"GGUF" + struct.pack("<IQQ", 3, len(names), len(meta)) + b"".join(meta) + infos
    head += b"\0" * (-len(head) % 32)
    path.write_bytes(head + b"\0" * offset)
    return path


class Plan(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.ends = ["192.0.2.%d:50052" % i for i in range(10, 25)]

    def summary(self, mib, layers=32, output=400):
        return dict(layers=layers, block_bytes=[mib * 2**20] * layers, output_bytes=output * 2**20,
                    other_bytes=10 * 2**20, kv_bytes_per_token=4096)

    def test_summary_reads_block_sizes_from_the_header_alone(self):
        found = planner.summarize(gguf(self.folder/"m.gguf"))
        self.assertEqual((found["layers"], found["block_bytes"], found["output_bytes"], found["tied_output"]),
                         (3, [4096] * 3, 1024, False))
        self.assertEqual((found["other_bytes"], found["kv_bytes_per_token"]), (1024 + 32, 4 * 64 * 2 // 8))
        tied = planner.summarize(gguf(self.folder/"t.gguf", output=False))
        self.assertEqual((tied["output_bytes"], tied["tied_output"], tied["embedding_bytes"]), (0, True, 1024))
        for name, data, why in (("bad.gguf", b"GGML" + b"\0" * 64, "not a GGUF"),):
            (self.folder/name).write_bytes(data)
            with self.assertRaisesRegex(planner.Unfit, why):
                planner.summarize(self.folder/name)
        split = struct.pack("<Q", 11) + b"split.count" + struct.pack("<IH", 2, 3)
        with self.assertRaisesRegex(planner.Unfit, "split GGUF"):
            planner.summarize(gguf(self.folder/"s.gguf", extra=[split]))

    def test_whole_blocks_within_each_workers_share_and_the_rest_on_the_coordinator(self):
        plan = planner.plan(self.summary(140), self.ends[:4], model="/m.gguf")
        # 358 MiB a worker, 148 MiB a block with its cache at 2048 tokens: two blocks a worker.
        self.assertEqual((plan["worker_share_mib"], plan["per_worker_items"], plan["per_worker_mib"]),
                         (358, [2, 2, 2, 3], [296, 296, 296, 296]))
        self.assertEqual((plan["blocks_on_workers"], plan["blocks_on_coordinator"]), (8, 24))
        self.assertEqual(plan["coordinator_mib"], 24 * 148 + 10 + 400)
        argv = plan["argv"]
        self.assertEqual(argv[argv.index("--rpc") + 1], ",".join(self.ends[:4]))
        self.assertEqual((argv[argv.index("--n-gpu-layers") + 1], argv[argv.index("--tensor-split") + 1]),
                         ("9", "2,2,2,3"))
        self.assertEqual(argv.count("--override-tensor"), 1)             # llama.cpp keeps only the last one given
        self.assertEqual(argv[argv.index("--override-tensor") + 1], r"output\.weight=CPU,token_embd\.weight=CPU")

    def test_a_small_model_uses_only_the_workers_it_needs(self):
        plan = planner.plan(self.summary(100, layers=4), self.ends[:4])
        self.assertEqual((plan["workers"], plan["per_worker_items"], plan["all_blocks_offloaded"]),
                         (2, [1, 4], True))
        self.assertEqual(plan["argv"][plan["argv"].index("--rpc") + 1], ",".join(self.ends[2:4]))

    def test_limits(self):
        with self.assertRaisesRegex(planner.Unfit, "one block with its cache needs 368 MiB"):
            planner.plan(self.summary(360), self.ends[:4])
        large = planner.plan(self.summary(300, layers=64), self.ends)   # the shape of a 32B model at Q4_K_M
        self.assertEqual((large["per_worker_items"], large["blocks_on_coordinator"]), ([1] * 14 + [2], 49))
        self.assertGreater(large["coordinator_mib"], 15000)             # far more than a Pi holds
        with self.assertRaisesRegex(planner.Unfit, "1 to 15 RPC servers"):
            planner.plan(self.summary(100), self.ends + ["192.0.2.99:50052"])
        with self.assertRaisesRegex(planner.Unfit, "1 to 15 RPC servers"):
            planner.plan(self.summary(100), [])
        with self.assertRaisesRegex(planner.Unfit, "64 or 128"):
            planner.plan(self.summary(100), self.ends[:2], batch=512)
        with self.assertRaisesRegex(planner.Unfit, "context"):
            planner.plan(self.summary(100), self.ends[:2], context=32768)
        most = planner.plan(self.summary(140), self.ends)                # all 15: 30 of 32 blocks
        self.assertEqual((most["workers"], most["blocks_on_workers"]), (15, 30))


class MemoryController(unittest.TestCase):
    LINE = "console=serial0,115200 console=tty1 root=PARTUUID=0a1b2c3d-02 rootfstype=ext4 fsck.repair=yes rootwait"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for name in ("boot/firmware", "sys/fs/cgroup", "proc"):
            (self.root/name).mkdir(parents=True)
        self.file = self.root/cgroup.CMDLINE
        self.file.write_text(self.LINE + "\n")
        (self.root/"sys/fs/cgroup/cgroup.controllers").write_text("cpuset cpu io pids\n")
        (self.root/"proc/cmdline").write_text("cgroup_disable=memory " + self.LINE + "\n")

    def test_on_adds_one_word_for_the_next_boot_and_off_removes_only_it(self):
        self.assertEqual(cgroup.status(self.root), dict(active=False, configured=False, running=False))
        result = cgroup.change(self.root, True)
        self.assertEqual((result["changed"], result["reboot_needed"], result["configured"], result["active"]),
                         (True, True, True, False))
        self.assertEqual(self.file.read_text(), self.LINE + " cgroup_memory=1 cgroup_enable=memory\n")
        self.assertEqual(sorted(f.name for f in self.file.parent.iterdir()), ["cmdline.txt"])
        again = cgroup.change(self.root, True)
        self.assertEqual((again["changed"], again["reboot_needed"]), (False, True))      # not booted yet
        (self.root/"sys/fs/cgroup/cgroup.controllers").write_text("cpuset cpu io memory pids\n")
        self.assertEqual(cgroup.change(self.root, True)["reboot_needed"], False)           # after the reboot
        self.assertEqual(cgroup.change(self.root, False)["changed"], True)
        self.assertEqual(self.file.read_text(), self.LINE + "\n")

    def test_off_gives_back_the_same_bytes_and_a_cut_write_leaves_the_old_file(self):
        for raw in (self.LINE.encode(), self.LINE.encode() + b"\n"):
            self.file.write_bytes(raw)
            cgroup.change(self.root, True)
            self.assertEqual(self.file.read_bytes().count(b"cgroup_enable=memory"), 1)
            cgroup.change(self.root, False)
            self.assertEqual(self.file.read_bytes(), raw)
        self.file.with_name("cmdline.greybeard-new").write_text("half a li")         # left by a cut
        with patch.object(cgroup.os, "replace", side_effect=OSError), self.assertRaises(OSError):
            cgroup.change(self.root, True)
        self.assertEqual(self.file.read_bytes(), raw)
        self.assertEqual(cgroup.change(self.root, True)["configured"], True)
        self.assertEqual([f.name for f in self.file.parent.iterdir()], ["cmdline.txt"])

    def test_refuses_a_file_it_does_not_understand_and_changes_nothing(self):
        for content, why in ((self.LINE + "\nsecond line\n", "not one line"), ("", "not one line"),
                             ("console=tty1  rootwait root=/dev/mmcblk0p2\n", "repeated spaces"),
                             ("console=tty1 rootwait\n", "no root="),
                             (self.LINE + " cgroup_disable=memory\n", "itself disables")):
            with self.subTest(why=why):
                self.file.write_text(content)
                with self.assertRaisesRegex(cgroup.Refused, why):
                    cgroup.change(self.root, True)
                self.assertEqual(self.file.read_text(), content)
        for raw in (self.LINE.encode() + b"\r\n", self.LINE.encode() + b" \xe9\n", self.LINE.encode() + b"\tquiet\n",
                    self.LINE.encode() + b" cgroup_enable=memory\n"):
            with self.subTest(raw=raw[-12:]):
                self.file.write_bytes(raw)
                with self.assertRaises(cgroup.Refused):
                    cgroup.change(self.root, True)
                self.assertEqual(self.file.read_bytes(), raw)
        self.file.unlink()
        with self.assertRaisesRegex(SystemExit, "CGROUP-REFUSED"), patch.object(cgroup.os, "geteuid", return_value=0):
            cgroup.main("memory-on", self.root)

    def test_fixed_operations_only(self):
        with self.assertRaisesRegex(SystemExit, "CGROUP-FAILED"):
            cgroup.main("reboot", self.root)
        with patch.object(cgroup.os, "geteuid", return_value=1000):
            with self.assertRaisesRegex(SystemExit, "CGROUP-FAILED"):
                cgroup.main("memory-on", self.root)
        self.assertEqual(cgroup.main("status", self.root)["configured"], False)


ANSIBLE = os.environ.get("GREYBEARD_ANSIBLE") or next(
    (p for p in (str(manage.POOL/"venv/bin/ansible-playbook"), "/opt/greybeard-admin/venv/bin/ansible-playbook")
     if os.access(p, os.X_OK)), None) or shutil.which("ansible-playbook")


@unittest.skipUnless(ANSIBLE and os.getuid() != 0, "needs ansible-playbook and an unprivileged user")
class CheckPlay(unittest.TestCase):
    """llama_rpc_check.yml under the real Ansible on this machine, with one ssh server that never speaks."""
    def test_a_silent_board_holds_back_no_report_and_no_process_stays(self):
        with tempfile.TemporaryDirectory() as tmp, socket.socket() as silent:
            root, names = Path(tmp), ["gb-00000000000a", "gb-00000000000b"]
            silent.bind(("127.0.0.1", 0))
            silent.listen(8)
            hosts = {names[0]: dict(ansible_connection="local"),
                     names[1]: dict(ansible_host="127.0.0.1", ansible_port=silent.getsockname()[1], ansible_timeout=60)}
            for name in ("ansible.cfg", "llama_rpc_check.yml"):
                (root/name).write_bytes((manage.HERE/name).read_bytes())
            (root/"llama_rpc_control.py").write_text("print('{\"unit\": \"active\"}')\n")
            (root/"inventory.py").write_text("#!/usr/bin/python3\nprint(%r)\n" % json.dumps(dict(
                workers=dict(hosts=names), _meta=dict(hostvars=hosts))))
            (root/"inventory.py").chmod(0o700)
            (root/"venv/bin").mkdir(parents=True)
            (root/"venv/bin/ansible-playbook").symlink_to(ANSIBLE)
            landed, start = [], time.monotonic()
            with patch.object(manage, "POOL", root), patch.object(manage, "HERE", root), \
                    patch.object(manage, "ROOT", root), patch.object(manage, "roster", return_value=hosts), \
                    patch.object(llama_rpc, "FAULT_GRACE", 1):
                seen = llama_rpc.sample(names, lambda name, row: landed.append(name) or True)
            self.assertEqual(seen, {names[0]: dict(unit="active")})
            self.assertEqual(landed, names[:1])
            self.assertLess(time.monotonic() - start, 45)               # the silent one alone would take 60 s
            left = [entry.name for entry in Path("/proc").iterdir() if entry.name.isdigit()
                    and str(root).encode() in self.command(entry)]
            port = b"Port=%d" % silent.getsockname()[1]
            left += [entry.name for entry in Path("/proc").iterdir() if entry.name.isdigit()
                     and port in self.command(entry)]
            self.assertEqual(left, [])

    @staticmethod
    def command(entry):
        try:
            return (entry/"cmdline").read_bytes()
        except OSError:
            return b""


class Wiring(unittest.TestCase):
    def test_the_protected_route_takes_the_two_operations_and_checks_the_start_arguments(self):
        import run_maintenance
        text = (manage.HERE/"maintenance.yml").read_text()
        self.assertEqual(text.count("'llama-start', 'llama-stop', 'llama-purge'"), 4)
        self.assertEqual(text.count("'cgroup-memory-on', 'cgroup-memory-off'"), 4)
        self.assertIn("cgroup-memory-on", (manage.HERE/"maintenance_cli.py").read_text())
        self.assertIn("llama_rpc_control.py", text)
        self.assertIn("llama-rpc", (manage.HERE.parent/"fleet").read_text())
        with patch.object(run_maintenance, "read", return_value=dict(lan="192.0.2.0/24")):
            for extra in ([], [SHA], [SHA, "198.51.100.7"], ["x" * 64, COORDINATOR], [SHA, COORDINATOR, "more"]):
                with self.subTest(extra=extra), self.assertRaises(ValueError):
                    run_maintenance.run("gb-0123456789ab", "llama-start", extra)
            with self.assertRaises(ValueError):
                run_maintenance.run("gb-0123456789ab", "llama-stop", [SHA])
            with self.assertRaises(ValueError):
                run_maintenance.run("gb-0123456789ab", "llama-purge", [])

    def test_only_ending_a_window_accepts_a_lit_indicator(self):
        import run_maintenance
        proof = dict.fromkeys(("digest", "boot", "card", "serial", "address"), "x")
        for mode, operation, passes in (("flash", "llama-stop", True), ("on", "llama-purge", True),
                                        ("flash", "cgroup-memory-on", False), ("on", "reboot", False),
                                        ("off", "reboot", True)):
            seen = dict(proof, verified=True, uid=0, mode=mode, lan="192.0.2.0/24")
            with (self.subTest(mode=mode, operation=operation), tempfile.TemporaryDirectory() as tmp,
                  patch.object(run_maintenance, "read", return_value=seen), patch.object(run_maintenance, "check"),
                  patch.object(run_maintenance, "inventory", return_value={}),
                  patch.object(run_maintenance, "PRIVATE", Path(tmp)),
                  patch.dict("os.environ", CREDENTIALS_DIRECTORY=tmp),
                  patch.object(run_maintenance.subprocess, "call", return_value=0) as call):
                if passes:
                    run_maintenance.run("gb-0123456789ab", operation, [])
                else:
                    self.assertRaises(ValueError, run_maintenance.run, "gb-0123456789ab", operation, [])
                self.assertEqual(call.called, passes)
        text = (manage.HERE/"maintenance.yml").read_text()
        power = text[text.index("- name: Require good power"):text.index("- name: Verify effective")]
        self.assertIn("when: operation not in ['llama-stop', 'llama-purge']", power)

    def test_constants_agree(self):
        self.assertEqual(planner.MEMORY_MAX_MIB * 2**20, control.MEMORY_MAX)
        self.assertEqual(llama_rpc.NEED_KIB, 640 * 1024)
        self.assertIn("MemoryMax=%dM" % planner.MEMORY_MAX_MIB, control.launch("192.0.2.10", COORDINATOR))


if __name__ == "__main__":
    unittest.main()

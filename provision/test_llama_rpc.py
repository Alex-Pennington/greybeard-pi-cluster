"""The llama.cpp RPC window: the on-board script on a fake root, the controller route and the plan."""
from contextlib import redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import struct
import tempfile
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
        self.enter(patch.object(manage, "roster", return_value=self.db))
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

    def check(self, what, names, folder):
        self.assertEqual(what, "llama_rpc_check")
        for name in names:
            active = self.units[name] == "active"
            (folder/(name+".json")).write_text(json.dumps(dict(
                unit=self.units[name], result="success", memory_controller=True,
                memory_max=control.MEMORY_MAX if active else None,
                memory_current=300 * 2**20 if active else None, memory_peak=400 * 2**20 if active else None,
                swap_current=0 if active else None, anon=280 * 2**20 if active else None,
                file=20 * 2**20 if active else None, oom_kills=0 if active else None, link_mbps="100",
                swap_total_kib=0, available_kib=400000,
                sysctl={}, sysctl_saved=active or name in self.dirty, binary_sha256=SHA, temp="52000",
                flags="throttled=0x0", port=control.PORT, disk_free=self.free.get(name, 8 * 2**30))))
        return {n: 0 for n in names}

    def root_play(self, argv, stdout, **kwargs):
        at = argv.index(str(llama_rpc.INSTALLED/"run_maintenance.py"))
        name, operation, *extra = argv[at + 1:]
        self.ran.append((name, operation))
        self.assertEqual((self.root/"drain"/name).read_text(), llama_rpc.MARK)   # only on its own drained board
        if operation == "llama-start":
            self.assertEqual(extra, [SHA, COORDINATOR])
        why = self.results.get((name, operation))
        if why:
            stdout.write(('fatal: [%s]: FAILED! => {"rc": 1, "stderr": "%s"}\n' % (name, why)).encode())
            stdout.write(("%s : ok=4 changed=0 unreachable=0 failed=1\n" % name).encode())
            return types.SimpleNamespace(returncode=2)
        self.assertIn(operation, ("llama-start", "llama-stop", "llama-purge"))
        self.units[name] = "active" if operation == "llama-start" else "inactive"
        stdout.write(("%s : ok=5 changed=1 unreachable=0 failed=0\n" % name).encode())
        return types.SimpleNamespace(returncode=0)

    def invoke(self, *argv):
        out = io.StringIO()
        with redirect_stdout(out):
            llama_rpc.main(list(argv))
        return out.getvalue()

    def start(self, *more):
        return self.invoke("start", "--coordinator", COORDINATOR, *more)

    def drains(self):
        return sorted(f.name for f in (self.root/"drain").iterdir())

    def test_window_opens_on_the_boards_with_most_memory_and_stop_returns_them(self):
        out = self.start()
        self.assertIn("window open on 2 boards", out)
        self.assertEqual(self.drains(), ["d", "e"])
        self.assertEqual(manage.state()["e"][0], "drained")              # out of every plan while it serves
        record = json.loads((self.root/"llama-rpc/window.json").read_text())
        self.assertEqual([b["name"] for b in record["boards"]], ["e", "d"])
        shown = json.loads(self.invoke("status"))
        self.assertEqual((shown["window"], shown["boards"]["e"]["current_mib"], shown["boards"]["e"]["peak_mib"],
                          shown["boards"]["e"]["limit_mib"]), ("open", 300.0, 400.0, 512.0))
        with self.assertRaisesRegex(SystemExit, "open or half closed"):
            self.start()
        other = json.loads(self.invoke("status", "--boards", "a"))["boards"]     # any board, window or not
        self.assertEqual((list(other), other["a"]["memory_controller"], other["a"]["unit"]), (["a"], True, "inactive"))
        out = self.invoke("stop")
        self.assertIn("2 boards restored and released, 0 left drained", out)
        self.assertEqual(self.drains(), [])
        self.assertFalse((self.root/"llama-rpc/window.json").exists())
        self.assertEqual(manage.state()["e"][0], "ready")
        self.assertIn("0 boards restored", self.invoke("stop"))          # a second stop finds nothing
        self.assertEqual(json.loads(self.invoke("status", "--boards", "a"))["window"], "none")
        self.start()
        self.ran.clear()
        self.assertIn("cache was removed", self.invoke("stop", "--purge-cache"))
        self.assertEqual(sorted(self.ran), [("d", "llama-purge"), ("e", "llama-purge")])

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
        for argv, why in ((("--count", "5"), "--beyond-pilot"), (("--count", "16", "--beyond-pilot"), "1 to 15"),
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
            self.start()
        self.assertIn("d: no memory cgroup controller", str(stopped.exception))
        self.assertEqual(self.ran.count(("e", "llama-stop")), 1)
        self.assertNotIn(("d", "llama-stop"), self.ran)                  # a refusal changed nothing there
        self.assertEqual((self.drains(), self.units["e"]), ([], "inactive"))
        self.assertFalse((self.root/"llama-rpc/window.json").exists())

    def test_a_failed_start_or_stop_keeps_that_drain_until_stop_succeeds(self):
        self.results[("d", "llama-start")] = "LLAMA-FAILED: the server does not listen"
        self.results[("d", "llama-stop")] = "LLAMA-FAILED: could not restore net/core/rmem_max"
        with self.assertRaises(SystemExit) as stopped:
            self.start()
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
        self.start()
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

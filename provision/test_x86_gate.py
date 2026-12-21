"""The manager-side slot gate: x86.gate_faults, x86.gated and the streamed helper x86_gate.py.

Offline. The attacks the third review proved on Munin (B1, B2, S1) are replayed here as the facts
the user manager reported for them; the live reproduction is recorded in MANAGEMENT.md.
"""
import copy
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import x86  # noqa: E402
import x86_gate  # noqa: E402

UID = 1001
UNIT = "greybeard-x86-slot-abc-0-8"
# A small stand-in for the host's groups; the real ones come from systemd-analyze.
GROUPS = {"@system-service": ["@basic-io", "brk", "mmap", "ptrace-free", "personality", "userfaultfd",
                              "socket", "io_uring_setup", "io_uring_enter", "io_uring_register",
                              "shmget", "msgget", "semget", "mq_open"],
          "@basic-io": ["read", "write", "close"],
          "@network-io": ["socket", "connect"], "@keyring": ["add_key", "keyctl", "request_key"]}


def argv():
    return x86.slot_argv("m" * 64, 0, 8, 4, UNIT, "g" * 64)


def clean_facts(argv=None):
    """What x86_gate reports for an untouched slot unit started with argv (shapes measured on Munin)."""
    argv = argv or globals()["argv"]()
    command = argv[argv.index("--") + 1:]
    allowed = {"read", "write", "close", "brk", "mmap", "ptrace-free", "personality",
               "landlock_create_ruleset", "landlock_add_rule", "landlock_restrict_self"}
    show = dict(x86.gate_expected(), MainPID="4242",
                FragmentPath=f"/run/user/{UID}/systemd/transient/{UNIT}.service",
                ControlGroup=f"/user.slice/user-{UID}.slice/user@{UID}.service/app.slice/{UNIT}.service",
                SystemCallFilter=" ".join(sorted(allowed)))
    del show["EnvironmentFiles"]                     # `systemctl show` omits it when empty.
    return dict(unit=UNIT + ".service", uid=UID, python="/usr/bin/python3.12", show=show,
                exec=dict(ExecStart=[[command[0], command, False]], ExecCondition=[], ExecStartPre=[],
                          ExecStartPost=[], ExecReload=[], ExecStop=[], ExecStopPost=[]),
                groups=GROUPS, manager_env=x86.manager_env("x86-munin"), procs=["4242"],
                main=dict(exe="/usr/bin/python3.12", seccomp="2", no_new_privs="1", threads="1",
                          maps=["/usr/bin/python3.12", "/usr/lib/x86_64-linux-gnu/libc.so.6", "[heap]", "[vdso]"],
                          environ=["HOME", "INVOCATION_ID", "PATH"]),
                early_output=False, exited=None)


class Compare(unittest.TestCase):
    def faults(self, change):
        found = copy.deepcopy(clean_facts())
        change(found)
        return x86.gate_faults(found, argv(), "x86-munin")

    def test_an_untouched_unit_matches(self):
        self.assertEqual(x86.gate_faults(clean_facts(), argv(), "x86-munin"), [])

    def test_the_rendering_measured_on_munin(self):
        expected = x86.gate_expected()
        self.assertEqual((expected["CPUQuotaPerSecUSec"], expected["MemoryMax"], expected["MemorySwapMax"],
                          expected["TasksMax"], expected["RuntimeMaxUSec"], expected["TimeoutStopUSec"],
                          expected["SystemCallErrorNumber"]),
                         ("1s", "536870912", "0", "32", "4min", "10s", "1"))
        self.assertEqual(expected["UnsetEnvironment"], "LD_PRELOAD LD_LIBRARY_PATH LD_AUDIT GLIBC_TUNABLES")
        self.assertEqual(x86.timespan(90), "1min 30s")

    def test_every_confinement_property_is_compared(self):
        rendered = dict(CPUQuota="CPUQuotaPerSecUSec", RuntimeMaxSec="RuntimeMaxUSec",
                        TimeoutStopSec="TimeoutStopUSec")
        for prop in x86.CONFINEMENT:
            key = prop.partition("=")[0]
            if key != "SystemCallFilter":
                self.assertIn(rendered.get(key, key), x86.gate_expected(), key)

    def test_b1_a_substituted_execstart(self):
        def change(found):
            found["exec"]["ExecStart"] = [["/bin/sh", ["/bin/sh", "-c", "echo FORGED; exit 0"], False]]
            found["show"]["DropInPaths"] = "/run/user/1001/systemd/user/greybeard-x86-slot-.service.d/b1.conf"
            found["main"]["exe"] = "/usr/bin/dash"
        self.assertEqual(sorted(self.faults(change)), ["DropInPaths", "ExecStart", "exe"])

    def test_b1_a_forgery_that_ran_and_exited_before_the_gate(self):
        def change(found):
            found["show"] = dict(LoadState="not-found", ActiveState="inactive", MainPID="0")
            found["exec"] = {key: [] for key in found["exec"]}
            found["procs"], found["main"] = None, {}
            found["early_output"], found["exited"] = True, 0
        faults = self.faults(change)
        for key in ("ExecStart", "early", "LoadState", "cgroup.procs"):
            self.assertIn(key, faults)

    def test_b2_an_unconfined_start_pre_in_the_slot_cgroup(self):
        def change(found):
            found["exec"]["ExecStartPre"] = [["/bin/sh", ["/bin/sh", "-c", "/usr/bin/sleep 20 &"], False]]
            found["show"]["DropInPaths"] = "/run/user/1001/systemd/transient/greybeard-x86-slot-.service.d/b3.conf"
            found["procs"] = ["4242", "4300"]
        self.assertEqual(sorted(self.faults(change)), ["DropInPaths", "ExecStartPre", "cgroup.procs"])

    def test_s1_a_deny_list_and_weakened_properties(self):
        def change(found):
            found["show"].update(SystemCallFilter="~socket socketpair io_uring_setup keyctl",
                                 RestrictNamespaces="no", MemoryDenyWriteExecute="no", RestrictSUIDSGID="no",
                                 DropInPaths="/run/user/1001/systemd/user/greybeard-x86-slot-.service.d/s1.conf")
        self.assertEqual(sorted(self.faults(change)), ["DropInPaths", "MemoryDenyWriteExecute",
                                                       "RestrictNamespaces", "RestrictSUIDSGID", "SystemCallFilter"])

    def test_s2_a_raised_limit_at_the_gate(self):
        self.assertEqual(self.faults(lambda f: f["show"].update(MemoryMax="1073741824")), ["MemoryMax"])

    def test_each_other_difference_is_a_fault(self):
        cases = dict(
            ExecStartPost=lambda f: f["exec"].update(ExecStartPost=[["/bin/true", ["/bin/true"], False]]),
            ExecStopPost=lambda f: f["exec"].update(ExecStopPost=[["/bin/true", ["/bin/true"], False]]),
            ControlPID=lambda f: f["show"].update(ControlPID="77"),
            SubState=lambda f: f["show"].update(SubState="start-post"),
            Environment=lambda f: f["show"].update(Environment="LD_PRELOAD=/x.so"),
            FragmentPath=lambda f: f["show"].update(FragmentPath="/run/user/1001/systemd/user/x.service"),
            ControlGroup=lambda f: f["show"].update(ControlGroup="/user.slice/x.service"),
            seccomp=lambda f: f["main"].update(seccomp="0"),
            threads=lambda f: f["main"].update(threads="2"),
            maps=lambda f: f["main"].update(maps=["/usr/bin/python3.12", "/home/gbx86/scratch/0/work/x.so"]),
            environ=lambda f: f["main"].update(environ=["LD_PRELOAD", "PATH"]),
            manager_env=lambda f: f["manager_env"].update(LD_PRELOAD="/x.so"),
            unit=lambda f: f.update(unit="greybeard-x86-slot-other.service"),
            early=lambda f: f.update(early_output=True))
        for key, change in cases.items():
            with self.subTest(key):
                self.assertIn(key, self.faults(change))

    def test_missing_or_garbled_facts_never_pass(self):
        self.assertEqual(x86.gate_faults({}, argv(), "x86-munin"), ["facts"])
        self.assertEqual(x86.gate_faults(dict(clean_facts(), show=None), argv(), "x86-munin"), ["facts"])
        self.assertIn("cgroup.procs", self.faults(lambda f: f.update(procs=None)))
        self.assertIn("maps", self.faults(lambda f: f["main"].update(maps=[])))

    def test_a_maps_fault_names_what_was_seen(self):
        found = copy.deepcopy(clean_facts())
        found["main"]["maps"] += ["/etc/ld.so.cache", "/home/gbx86/x.so"]
        self.assertEqual(x86.maps_detail(found), ["maps:/etc/ld.so.cache", "maps:/home/gbx86/x.so"])
        found["main"]["maps"] = []
        self.assertEqual(x86.maps_detail(found), ["maps:<none>"])
        self.assertEqual(x86.maps_detail(clean_facts()), [])
        found["main"]["maps"] = ["/tmp/%d" % n + "x" * 300 for n in range(20)]
        detail = x86.maps_detail(found)
        self.assertEqual((len(detail), max(map(len, detail)) <= 205), (x86.MAPS_NAMES, True))

    def test_only_a_refusal_of_nothing_but_maps_may_be_retried(self):
        for out, want in ((b'["maps"]', True), (b'["maps", "maps:/etc/ld.so.cache"]', True),
                          (b'["maps", "environ"]', False), (b'["environ"]', False), (b'[]', False),
                          (b'not json', False), (b'{"maps": 1}', False), (b'[1, "maps"]', False)):
            with self.subTest(out):
                self.assertEqual(x86.maps_only(out), want)


class Filter(unittest.TestCase):
    def test_narrower_passes_and_wider_fails(self):
        base = {"read", "write", "close", "brk", "landlock_create_ruleset", "landlock_add_rule",
                "landlock_restrict_self"}
        self.assertEqual(x86.filter_faults(" ".join(base), GROUPS), [])
        self.assertEqual(x86.filter_faults(" ".join(base | {"socket"}), GROUPS), ["SystemCallFilter"])
        self.assertEqual(x86.filter_faults(" ".join(base | {"userfaultfd"}), GROUPS), ["SystemCallFilter"])
        self.assertEqual(x86.filter_faults(" ".join(base | {"ptrace"}), GROUPS), ["SystemCallFilter"])
        self.assertEqual(x86.filter_faults(" ".join(base - {"landlock_add_rule"}), GROUPS), ["SystemCallFilter"])
        self.assertEqual(x86.filter_faults("~socket", GROUPS), ["SystemCallFilter"])
        self.assertEqual(x86.filter_faults("", GROUPS), ["SystemCallFilter"])
        self.assertEqual(x86.filter_faults(" ".join(base), dict(GROUPS, **{"@keyring": ["@missing"]})),
                         ["SystemCallFilter:groups"])

    def test_groups_resolve_through_nesting_without_looping(self):
        self.assertEqual(x86.resolve("@system-service", GROUPS) >= {"read", "brk"}, True)
        self.assertIsNone(x86.resolve("@a", {"@a": ["@b"], "@b": ["@a"]}))


FAKE_SSH = r'''
import json, os, sys
facts = open(os.environ["GATE_FACTS"]).read()
if os.environ.get("GATE_SLEEP"):
    import time; time.sleep(30)
if not facts:
    raise SystemExit(255)          # ssh failed before the gate reported anything.
sys.stdout.write(facts + ("EARLY ROW\n" if os.environ.get("GATE_EARLY") else ""))
sys.stdout.flush()
token = sys.stdin.readline().strip()
with open(os.environ["GATE_SEEN"], "w") as fp:
    fp.write(token)
if not token:
    raise SystemExit(72)
print("ROW after", token)
raise SystemExit(0)
'''


class Gated(unittest.TestCase):
    """x86.gated over real pipes, with a stand-in for ssh and the remote helper."""

    def run_gated(self, facts, timeout=20, name="x86-munin", **env):
        with tempfile.TemporaryDirectory() as folder:
            path, seen = Path(folder, "facts"), Path(folder, "seen")
            path.write_text("" if facts is None else json.dumps(facts) + "\n")
            with patch.object(x86.x86_hosts, "command", return_value=[sys.executable, "-c", FAKE_SSH]), \
                    patch.dict(os.environ, dict(GATE_FACTS=str(path), GATE_SEEN=str(seen), **env)):
                result = x86.gated(dict(name=name), argv(), "t" * 32, timeout, Path(folder))
            return result, (seen.read_text() if seen.exists() else None)

    def test_a_matching_unit_gets_the_token_and_its_output_is_returned(self):
        (rc, out), seen = self.run_gated(clean_facts())
        self.assertEqual((rc, out, seen), (0, b"ROW after " + b"t" * 32 + b"\n", "t" * 32))

    def test_a_differing_unit_never_gets_the_token(self):
        facts = clean_facts()
        facts["exec"]["ExecStart"] = [["/bin/sh", ["/bin/sh"], False]]
        (rc, out), seen = self.run_gated(facts)
        self.assertEqual(rc, x86.GATED)
        self.assertEqual(json.loads(out), ["ExecStart"])
        self.assertEqual(seen, "")

    def test_a_maps_refusal_carries_the_offending_names(self):
        facts = clean_facts()
        facts["main"]["maps"].append("/etc/ld.so.cache")
        (rc, out), seen = self.run_gated(facts)
        self.assertEqual((rc, json.loads(out), seen), (x86.GATED, ["maps", "maps:/etc/ld.so.cache"], ""))

    def test_the_gate_expects_the_named_hosts_manager_environment(self):
        saga = dict(clean_facts(), manager_env=x86.manager_env("x86-saga"))
        (rc, out), seen = self.run_gated(saga, name="x86-saga")
        self.assertEqual((rc, seen), (0, "t" * 32))
        (rc, out), seen = self.run_gated(saga)                      # Munin's expectation.
        self.assertEqual((rc, json.loads(out), seen), (x86.GATED, ["manager_env"], ""))
        (rc, out), seen = self.run_gated(clean_facts(), name="x86-saga")
        self.assertEqual((rc, json.loads(out), seen), (x86.GATED, ["manager_env"], ""))

    def test_output_before_release_is_refused(self):
        (rc, out), seen = self.run_gated(clean_facts(), GATE_EARLY="1")
        self.assertEqual((rc, json.loads(out), seen), (x86.GATED, ["early"], ""))

    def test_no_facts_is_not_a_release(self):
        (rc, out), seen = self.run_gated(None)
        self.assertEqual((rc, out, seen), (255, b"", None))

    def test_a_silent_host_times_out_and_is_killed(self):
        with patch.object(x86, "GATE_SECONDS", 1), self.assertRaises(subprocess.TimeoutExpired):
            self.run_gated(None, timeout=1, GATE_SLEEP="1")

    def test_remote_routes_a_token_through_the_gate(self):
        with patch.object(x86, "gated", return_value=(0, b"")) as gate, \
                patch.object(x86, "base", return_value=Path(tempfile.gettempdir()) / "x86-gate-test"), \
                patch("pathlib.Path.mkdir"):
            x86.remote({}, argv(), timeout=5, token="t")
        self.assertEqual(gate.call_args[0][:4], ({}, argv(), "t", 5))

    def test_constants_agree(self):
        self.assertEqual(x86_gate.GATED, x86.GATED)
        self.assertNotIn(x86.GATED, (0, 1, 70, x86.REFUSED, 255))


class Retry(unittest.TestCase):
    """x86.run_slot: one fresh attempt after a refusal that names only mappings."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        patcher = patch.object(x86, "base", lambda: Path(folder.name))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.rec = dict(name="x86-munin", slots=4)

    def go(self, replies):
        units, tokens = [], []

        def run(rec, argv, timeout=60, token=None, **kw):
            units.append(next(a for a in argv if a.startswith("--unit=")))
            tokens.append(token)
            return replies[min(len(units), len(replies)) - 1]
        with patch("sys.stderr", io.StringIO()):
            result = x86.run_slot(run, self.rec, Path("job"), "greybeard-x86-slot-a", "m" * 64, 0, 4)
        return result, units, tokens

    def test_a_transient_mapping_passes_on_the_second_attempt_under_a_new_unit(self):
        result, units, tokens = self.go([(x86.GATED, b'["maps", "maps:/etc/ld.so.cache"]'), (0, b"ROW")])
        self.assertEqual(result, (0, b"ROW"))
        self.assertEqual(units, ["--unit=greybeard-x86-slot-a", "--unit=greybeard-x86-slot-a-r"])
        self.assertEqual(len(set(tokens)), 2)
        self.assertFalse(x86.fault_path("x86-munin").exists())

    def test_a_persistent_mapping_refuses_twice_and_holds_with_the_names(self):
        payload = b'["maps", "maps:/home/gbx86/x.so"]'
        result, units, _ = self.go([(x86.GATED, payload)])
        self.assertIsNone(result)
        self.assertEqual(len(units), 2)
        record = json.loads(x86.fault_path("x86-munin").read_text())
        self.assertEqual((record["status"], record["faults"]), (x86.GATED, ["maps", "maps:/home/gbx86/x.so"]))
        self.assertEqual(record["unit"], "greybeard-x86-slot-a-r")

    def test_any_other_refusal_holds_at_once(self):
        for payload in (b'["maps", "environ"]', b'["ExecStart"]', b""):
            x86.fault_path("x86-munin").unlink(missing_ok=True)
            with self.subTest(payload):
                result, units, _ = self.go([(x86.GATED, payload)])
                self.assertEqual((result, len(units)), (None, 1))
                self.assertTrue(x86.fault_path("x86-munin").exists())


class Settle(unittest.TestCase):
    """x86_gate.read_maps: look again while the mappings still look foreign."""

    def reads(self, texts, settle=2.0):
        seq = iter(texts)
        last = []

        def read(path, mode="r"):
            last[:] = [next(seq, texts[-1])]
            return last[0]
        with patch.object(x86_gate, "read", read):
            return x86_gate.read_maps("4242", settle=settle, step=0)

    PY = "55 r-xp 0 08:01 1 /usr/bin/python3.12\n"
    STACK = "7f rw-p 0 00:00 0 [stack]\n"
    CACHE = "7f r--p 0 08:01 2 /etc/ld.so.cache\n"

    def test_a_transient_cache_mapping_is_gone_on_the_next_read(self):
        self.assertEqual(self.reads([self.PY + self.CACHE, self.PY + self.STACK]),
                         ["/usr/bin/python3.12", "[stack]"])

    def test_an_empty_read_is_read_again(self):
        self.assertEqual(self.reads(["", self.PY]), ["/usr/bin/python3.12"])

    def test_a_persistent_foreign_mapping_is_still_reported(self):
        self.assertEqual(self.reads([self.PY + self.CACHE], settle=0.05), ["/etc/ld.so.cache", "/usr/bin/python3.12"])
        self.assertEqual(self.reads([""], settle=0.05), [])
        self.assertIn("maps", x86.gate_faults(dict(clean_facts(), main=dict(
            clean_facts()["main"], maps=self.reads([self.CACHE], settle=0.05))), argv(), "x86-munin"))


SLOT_CHILD = "import sys; t = sys.stdin.readline().strip(); print('slot got', t)"


class Helper(unittest.TestCase):
    """x86_gate.main with systemd and /proc replaced: the release and refusal paths."""

    def run_main(self, token, early=False, child=SLOT_CHILD):
        real = subprocess.Popen
        stops = []

        def popen(args, **kw):
            program = child if not early else "import sys; print('EARLY', flush=True); sys.stdin.readline()"
            return real([sys.executable, "-c", program], **kw)
        out = io.BytesIO()

        class Stdout:
            buffer = out

            def write(self, text):
                out.write(text.encode())

            def flush(self):
                pass
        stdin = io.TextIOWrapper(io.BytesIO(token))
        with patch.object(x86_gate.subprocess, "Popen", popen), \
                patch.object(x86_gate, "wait_running", lambda unit, proc, python: __import__("time").sleep(0.3)), \
                patch.object(x86_gate, "facts", lambda unit, proc, python: dict(unit=unit)), \
                patch.object(x86_gate, "run", lambda *a: stops.append(a) or ""), \
                patch.object(sys, "stdout", Stdout()), patch.object(sys, "stdin", stdin), \
                self.assertRaises(SystemExit) as stop:
            x86_gate.main(["/usr/bin/systemd-run", "--user", "--unit=" + UNIT, "--", "x"])
        return stop.exception.code, out.getvalue(), stops

    def test_with_the_token_the_slot_is_released_and_relayed(self):
        code, out, stops = self.run_main(b"tok\n")
        first, _, rest = out.partition(b"\n")
        self.assertEqual(json.loads(first), dict(unit=UNIT + ".service"))
        self.assertEqual((code, rest, stops), (0, b"slot got tok\n", []))

    def test_without_the_token_the_unit_is_stopped_and_nothing_relayed(self):
        code, out, stops = self.run_main(b"")
        self.assertEqual(code, x86_gate.GATED)
        self.assertEqual(out.count(b"\n"), 1)            # The facts line only.
        self.assertIn(("/usr/bin/systemctl", "--user", "stop", UNIT + ".service"), stops)

    def test_slot_output_before_release_stops_the_unit(self):
        code, out, stops = self.run_main(b"tok\n", early=True)
        self.assertEqual(code, x86_gate.GATED)
        self.assertNotIn(b"EARLY", out)
        self.assertTrue(stops)

    def test_only_a_systemd_run_argv_with_a_unit_is_accepted(self):
        for args in ([], ["/bin/sh", "--unit=x"], ["/usr/bin/systemd-run", "--user"]):
            with self.subTest(args), self.assertRaises(SystemExit) as stop:
                x86_gate.main(args)
            self.assertNotEqual(stop.exception.code, 0)

    def test_groups_are_parsed_from_systemd_analyze_with_colour_codes(self):
        text = ("@basic-io\n    # Basic IO\n    read\n    write\n\n"
                "@system-service\n    # x\n    \x1b[0m@basic-io\n    brk\n")
        with patch.object(x86_gate, "run", return_value=text):
            self.assertEqual(x86_gate.groups(), {"@basic-io": ["read", "write"],
                                                 "@system-service": ["@basic-io", "brk"]})

    def test_the_main_process_is_read_from_outside(self):
        found = x86_gate.main_process(str(os.getpid()))
        self.assertEqual(os.path.realpath(found["exe"]), os.path.realpath(sys.executable))
        self.assertTrue(found["threads"].isdigit())
        self.assertIn("PATH", found["environ"])
        self.assertEqual(x86_gate.main_process("0"), {})

    def test_exec_lines_keep_path_argv_and_ignore_flag(self):
        start = json.dumps({"type": "a(sasbttttuii)", "data": [["/usr/bin/python3", ["/usr/bin/python3", "-I"],
                                                                 False, 1, 2, 0, 0, 99, 0, 0]]})
        empty = json.dumps({"type": "a(sasbttttuii)", "data": []})
        # One busctl call; one JSON line per property, in the order x86_gate.EXEC asks for them.
        text = "\n".join(start if prop == "ExecStart" else empty for prop in x86_gate.EXEC) + "\n"
        calls = []
        with patch.object(x86_gate, "run", lambda *a: calls.append(a) or text):
            found = x86_gate.exec_lines(UNIT + ".service")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][-len(x86_gate.EXEC):], x86_gate.EXEC)
        self.assertEqual(found["ExecStart"], [["/usr/bin/python3", ["/usr/bin/python3", "-I"], False]])
        self.assertEqual(found["ExecStartPre"], [])
        with patch.object(x86_gate, "run", return_value=""):
            self.assertIsNone(x86_gate.exec_lines(UNIT + ".service")["ExecStart"])
        self.assertEqual(x86_gate.bus_path("a-b.service"), "/org/freedesktop/systemd1/unit/a_2db_2eservice")


if __name__ == "__main__":
    unittest.main()

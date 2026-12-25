"""The dedicated x86 slot account and the confinement every slot runs under (issue 18).

Offline. SSH, systemd-run and Ansible are mocked. The launcher's Landlock and check are
covered in test_x86_slot.py.
"""
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import x86  # noqa: E402
import x86_gate  # noqa: E402
import x86_hosts  # noqa: E402
import x86_probe  # noqa: E402
import x86_synthetic  # noqa: E402
from test_x86 import Pool, good_row  # noqa: E402

_spec = importlib.util.spec_from_file_location("x86_slot", HERE / "x86_slot.py")
slot = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(slot)

# These need a mount or network namespace, or root. A user manager on a host that restricts
# unprivileged user namespaces starts the unit without them in force.
SILENT = ("PrivateNetwork", "ProtectSystem", "ProtectHome", "PrivateTmp", "IPAddressDeny",
          "ReadWritePaths", "InaccessiblePaths")


class Confinement(unittest.TestCase):
    def test_slot_is_a_confined_service_not_a_bare_scope(self):
        argv = x86.slot_argv("m" * 64, 0, 8, 4, "greybeard-x86-slot-t", "g" * 64)
        self.assertEqual(argv[:len(x86.UNIT)], list(x86.UNIT))
        self.assertNotIn("--scope", argv)
        self.assertIn("--wait", argv)
        self.assertIn("--pipe", argv)
        head = argv[:argv.index("--")]
        self.assertEqual([a[2:] for a in head if a.startswith("-p")], list(x86.CONFINEMENT))
        self.assertEqual(argv[argv.index("--") + 1:], ["/usr/bin/python3", "-I", "-B", "-c", x86.launcher(),
                                                      "slot", "greybeard-x86-slot-t", "g" * 64,
                                                      x86.code_hash(), "m" * 64, "0", "8", "4"])

    def test_slot_never_runs_an_installed_launcher_or_runner_path(self):
        argv = x86.slot_argv("m" * 64, 0, 8, 4, "u", "g" * 64)
        self.assertFalse(any(".local/lib" in a for a in argv if a != x86.launcher()))
        self.assertEqual(x86.launcher(), (HERE / "x86_slot.py").read_text())
        self.assertEqual(x86.gate_source(), (HERE / "x86_gate.py").read_text())

    def test_every_program_is_named_by_absolute_path(self):
        self.assertEqual(x86.UNIT[0], "/usr/bin/systemd-run")
        self.assertTrue(x86.CLEAN_ENV.startswith("exec /usr/bin/env -i PATH=/usr/bin:/bin "))
        import re
        programs = re.findall(r'run\("([^"]+)"', x86.gate_source())
        self.assertTrue(programs)
        self.assertTrue(all(p.startswith("/usr/bin/") for p in programs), programs)
        self.assertEqual(x86_gate.ENV["PATH"], "/usr/bin:/bin")

    def test_io_uring_keyring_and_lifetime(self):
        for prop in ("SystemCallFilter=~io_uring_setup", "SystemCallFilter=~io_uring_enter",
                     "SystemCallFilter=~io_uring_register", "SystemCallFilter=~@keyring",
                     "KeyringMode=private", "SystemCallFilter=landlock_create_ruleset",
                     "SystemCallFilter=landlock_add_rule", "SystemCallFilter=landlock_restrict_self"):
            self.assertIn(prop, x86.CONFINEMENT)
        self.assertIn("RuntimeMaxSec=%d" % x86.SLOT_RUNTIME_MAX, x86.CONFINEMENT)
        self.assertLess(x86.SLOT_RUNTIME_MAX, x86.SLOT_TIMEOUT)
        # The deny entries follow the allow list, so they remove from it.
        self.assertLess(x86.CONFINEMENT.index("SystemCallFilter=@system-service"),
                        x86.CONFINEMENT.index("SystemCallFilter=~io_uring_setup"))

    def test_sysv_ipc_personality_and_loader_environment(self):
        for prop in ("SystemCallFilter=~shmget", "SystemCallFilter=~msgget", "SystemCallFilter=~semget",
                     "SystemCallFilter=~mq_open", "LockPersonality=yes", "UnsetEnvironment=LD_PRELOAD",
                     "UnsetEnvironment=LD_LIBRARY_PATH", "UnsetEnvironment=LD_AUDIT",
                     "UnsetEnvironment=GLIBC_TUNABLES"):
            self.assertIn(prop, x86.CONFINEMENT)
        self.assertLess(x86.CONFINEMENT.index("SystemCallFilter=@system-service"),
                        x86.CONFINEMENT.index("SystemCallFilter=~shmget"))
        self.assertEqual(len([p for p in x86.CONFINEMENT if p.startswith("UnsetEnvironment=")]), 4)

    def test_refusal_status_matches_the_launcher(self):
        self.assertEqual(x86.REFUSED, slot.REFUSED)
        self.assertNotEqual(x86.REFUSED, 70)   # 70 is an ordinary refusal: no fault.

    def test_one_syscall_or_group_per_filter_property(self):
        for prop in x86.CONFINEMENT:
            if prop.startswith("SystemCallFilter="):
                self.assertNotIn(" ", prop)
                self.assertRegex(prop, x86_probe.PROPERTY)

    def test_existing_per_slot_limits_are_kept(self):
        for prop in ("CPUQuota=100%", "MemoryMax=512M", "MemorySwapMax=0", "TasksMax=32"):
            self.assertIn(prop, x86.CONFINEMENT)
        self.assertEqual(x86.SLOT_KIB << 10, 512 << 20)

    def test_only_observable_properties_are_listed(self):
        for prop in x86.CONFINEMENT:
            self.assertFalse(prop.startswith(SILENT), prop)
            self.assertRegex(prop, x86_probe.PROPERTY)
        for required in ("NoNewPrivileges=yes", "RestrictNamespaces=yes", "PrivateUsers=yes",
                         "SystemCallFilter=~@network-io", "MemoryDenyWriteExecute=yes"):
            self.assertIn(required, x86.CONFINEMENT)

    def test_expected_observation_matches_the_limits(self):
        self.assertEqual(x86.expected_confinement(), dict(
            landlock=True, selfcheck=[], scratch_write=True, code_readonly=True, outside_write=True,
            devnull=True, proc_self=True, signal=True, landlock_tcp=True, socket=True, network=True,
            io_uring=True, ipc=True, personality=True, x32=True, keyring=True, process_vm=True,
            namespaces=True, no_new_privs=True, seccomp=True, wx=True, suid=True,
            users=True, cpu="100000 100000", memory=str(512 << 20), swap="0", tasks="32"))
        # The launcher checks the same limits from inside the unit.
        expected = x86.expected_confinement()
        self.assertEqual(slot.LIMITS, {"cpu.max": expected["cpu"], "memory.max": expected["memory"],
                                       "memory.swap.max": expected["swap"], "pids.max": expected["tasks"]})

    def test_confinement_is_in_the_role_fingerprint(self):
        before = x86.role_fingerprint()
        with patch.object(x86, "CONFINEMENT", x86.CONFINEMENT[:-1]):
            self.assertNotEqual(x86.role_fingerprint(), before)
        self.assertEqual(x86.role_fingerprint(), before)
        with patch.object(x86, "UNIT", x86.UNIT[:-1]):
            self.assertNotEqual(x86.role_fingerprint(), before)
        self.assertIn("x86_slot.py", x86.ROLE)
        self.assertIn("x86_gate.py", x86.ROLE)

    def test_the_role_runs_no_slot(self):
        # Every slot, the admission smoke included, runs from the controller behind the gate.
        text = (HERE / "x86_role.yml").read_text()
        for word in ("systemd-run", "x86_launcher", "x86_confinement", "command:", "smoke_digest"):
            self.assertNotIn(word, text)

    def test_userfaultfd_is_denied(self):
        self.assertIn("SystemCallFilter=~userfaultfd", x86.CONFINEMENT)


class Probe(unittest.TestCase):
    def test_controller_streams_the_properties_to_the_probe(self):
        seen = {}

        def remote(rec, argv, stdin=b"", timeout=60):
            seen["argv"] = argv
            return 1, b""
        rec = dict(name="x86-t", enabled=True)
        source = x86.launcher()
        with patch.object(x86, "remote", remote), patch.object(x86, "atomic"), \
                patch.object(x86, "launcher", return_value=source), \
                patch.object(x86, "base", return_value=Path("/nonexistent")), \
                patch("pathlib.Path.mkdir"), patch("pathlib.Path.open"):
            x86.probe(rec)
        self.assertEqual(seen["argv"], ["/usr/bin/python3", "-I", "-B", "-", source, *x86.CONFINEMENT])

    def test_remote_arguments_reach_the_host_unchanged(self):
        captured = {}

        def run(cmd, **kw):
            captured["cmd"] = cmd
            return subprocess.CompletedProcess(cmd, 0, b"", b"")
        argv = x86.slot_argv("m", 0, 8, 4, "u", "g" * 64)
        with patch.object(x86_hosts, "command", return_value=["/usr/bin/ssh", "h"]), \
                patch.object(x86, "base", return_value=HERE / "nonexistent"), \
                patch("pathlib.Path.mkdir"), patch.object(subprocess, "run", run):
            getattr(x86.remote, "unlocked", x86.remote)({}, argv)  # x86.py's remote, not x86_lane's lock
        self.assertEqual(captured["cmd"][:2], ["/usr/bin/ssh", "h"])
        words = shlex.split(captured["cmd"][2])
        self.assertEqual(words[:5], ["exec", "/usr/bin/env", "-i", "PATH=/usr/bin:/bin",
                                     "XDG_RUNTIME_DIR=/run/user/$(/usr/bin/id -u)"])
        self.assertEqual(words[5:], argv)

    def test_no_properties_means_no_unit_and_no_evidence(self):
        with patch.object(subprocess, "run") as run:
            self.assertEqual(x86_probe.confinement("src", ()), {})
            self.assertEqual(x86_probe.confinement("", x86.CONFINEMENT), {})
            self.assertEqual(x86_probe.confinement("src", ("NoNewPrivileges=yes; id",)), {})
            self.assertEqual(x86_probe.confinement("src", ("NoNewPrivileges=yes", "x y")), {})
        run.assert_not_called()

    def test_probe_starts_slot_named_units_and_reports_what_they_saw(self):
        observed = {k: v for k, v in x86.expected_confinement().items() if k != "landlock_tcp"}
        calls = []

        def run(argv, **kw):
            calls.append((argv, kw))
            body = observed if "check" in argv[-2:] else dict(landlock_tcp=True)
            return subprocess.CompletedProcess(argv, 0, "noise\n" + json.dumps(body) + "\n", "")
        with patch.object(subprocess, "run", run), \
                patch.object(x86_probe, "remove_check_scratch") as remove:
            self.assertEqual(x86_probe.confinement(x86.launcher(), x86.CONFINEMENT), x86.expected_confinement())
        remove.assert_called_once_with()
        (argv, kw), (tcp, _) = calls
        self.assertEqual(argv[:6], ["/usr/bin/systemd-run", "--user", "--wait", "--pipe", "--quiet", "--collect"])
        # The slot prefix: a drop-in planted for slots reaches the check unit too.
        self.assertTrue(argv[7].startswith("--unit=greybeard-x86-slot-check-"))
        self.assertEqual([a[2:] for a in argv[:argv.index("--")] if a.startswith("-p")],
                         list(x86.CONFINEMENT))
        # check is told its own unit name, which its self-check compares with its cgroup.
        self.assertEqual(argv[argv.index("--") + 1:], ["/usr/bin/python3", "-I", "-B", "-c", x86.launcher(), "check",
                                                      argv[7][len("--unit="):]])
        self.assertEqual(kw["env"], dict(PATH="/usr/bin:/bin", XDG_RUNTIME_DIR="/run/user/%d" % os.getuid()))
        # The tcp unit differs only in allowing socket(): Landlock's TCP rule is measured alone.
        self.assertEqual(tcp[7], argv[7] + "-tcp")
        tcp_props = [a[2:] for a in tcp[:tcp.index("--")] if a.startswith("-p")]
        self.assertEqual(set(x86.CONFINEMENT) - set(tcp_props),
                         {"SystemCallFilter=~@network-io", "RestrictAddressFamilies=AF_UNIX"})
        self.assertEqual(set(tcp_props) - set(x86.CONFINEMENT), {"RestrictAddressFamilies=AF_INET"})
        self.assertEqual(tcp[-1], "tcp")

    def test_a_refused_tcp_unit_reports_landlock_tcp_false(self):
        def run(argv, **kw):
            if argv[-1] == "tcp":
                return subprocess.CompletedProcess(argv, 70, "", "")
            return subprocess.CompletedProcess(argv, 0, json.dumps(dict(landlock=True)), "")
        with patch.object(subprocess, "run", run), patch.object(x86_probe, "remove_check_scratch"):
            self.assertEqual(x86_probe.confinement("src", x86.CONFINEMENT), dict(landlock=True, landlock_tcp=False))

    def test_failed_or_garbled_check_is_no_evidence(self):
        for proc in (subprocess.CompletedProcess([], 1, json.dumps(x86.expected_confinement()), ""),
                     subprocess.CompletedProcess([], 0, "not json", ""),
                     subprocess.CompletedProcess([], 0, "", ""),
                     subprocess.CompletedProcess([], 0, "[1]", "")):
            with self.subTest(proc.stdout), patch.object(subprocess, "run", return_value=proc), \
                    patch.object(x86_probe, "remove_check_scratch"):
                self.assertEqual(x86_probe.confinement("src", x86.CONFINEMENT), {})
        with patch.object(subprocess, "run", side_effect=subprocess.TimeoutExpired("x", 15)), \
                patch.object(x86_probe, "remove_check_scratch"):
            self.assertEqual(x86_probe.confinement("src", x86.CONFINEMENT), {})

    def test_every_probe_program_is_absolute_with_a_fixed_environment(self):
        calls = []

        def run(argv, **kw):
            calls.append((argv, kw))
            return subprocess.CompletedProcess(argv, 1, "", "")
        with patch.object(subprocess, "run", run):
            x86_probe.probe()
        self.assertTrue(calls)
        for argv, kw in calls:
            self.assertTrue(argv[0].startswith("/usr/bin/"), argv)
            self.assertEqual(kw["env"]["PATH"], "/usr/bin:/bin")

    def test_home_layout_classifies_owner_and_writability(self):
        with tempfile.TemporaryDirectory() as scratch:
            home = Path(scratch)
            (home / "scratch").mkdir()
            (home / ".pam_environment").write_text("")
            real = Path.lstat

            def lstat(path):
                info = real(path)
                mode = {".config": 0o40750, ".local": 0o40770}.get(path.name)
                return info if mode is None else os.stat_result((mode, *info[1:4], 0, *info[5:]))
            (home / ".config").mkdir()
            (home / ".local").mkdir()
            with patch.object(x86_probe, "HOME", home), patch.object(Path, "lstat", lstat):
                found = x86_probe.layout()
        self.assertEqual(found["scratch"], "user")
        self.assertEqual(found[".config"], "root")
        self.assertEqual(found[".local"], "other")        # Root-owned but group-writable.
        self.assertEqual(found[".pam_environment"], "other")  # The account's own file.
        self.assertEqual(found[".ssh/rc"], "absent")
        self.assertEqual(set(found), set(x86.HOME_LAYOUT))

    def test_running_count_includes_slot_services(self):
        queries = []

        def query(*args):
            queries.append(args)
            return ""
        with patch.object(x86_probe, "query", query), \
                patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 1, "", "")):
            row = x86_probe.probe()
        self.assertTrue(all(q[0].startswith("/usr/bin/") for q in queries))
        listing = next(q for q in queries if "list-units" in q and "--state=running" in q
                       and "--type=service,scope" in q)
        self.assertIn("greybeard-x86-slot-*", listing)
        self.assertEqual(row["confinement"], {})


class Hooks(unittest.TestCase):
    """What an unconfined process of the slot account could leave behind, as the probe sees it."""

    def setUp(self):
        area = tempfile.TemporaryDirectory()
        self.addCleanup(area.cleanup)
        self.home = Path(area.name) / "home"
        self.runtime = Path(area.name) / "run"
        (self.home / ".config/systemd/user").mkdir(parents=True)
        (self.runtime / "systemd/transient").mkdir(parents=True)
        (self.runtime / "systemd/generator.late").mkdir(parents=True)
        for name, value in (("HOME", self.home), ("RUNTIME", self.runtime), ("USER", "gbx86")):
            override = patch.object(x86_probe, name, value)
            override.start()
            self.addCleanup(override.stop)
        uid = os.getuid()
        self.env = "\n".join(k + "=" + v.replace("{home}", str(self.home)).replace("{user}", "gbx86")
                             .replace("{uid}", str(uid)) for k, v in x86.manager_env("x86-munin").items())
        self.dropin_paths = ""
        self.units = "dbus.service loaded active running D-Bus\ndbus.socket loaded active running x\n"
        self.cron = subprocess.CompletedProcess([], 1, "", "You (gbx86) are not allowed to use this program (crontab)\n")
        self.calls = []

    def fake_query(self, *args):
        self.calls.append(args)
        if "show-environment" in args:
            return self.env
        if "DropInPaths" in args:
            return self.dropin_paths
        if "list-units" in args and x86_probe.SLOT_PREFIX + "*" in args:   # Running slot services.
            return "".join(line + "\n" for line in self.units.splitlines()
                           if line.startswith(x86_probe.SLOT_PREFIX) and ".service " in line
                           and " running " in line)
        if "list-units" in args:
            return self.units
        return ""

    def fake_run(self, argv, **kw):
        self.calls.append(tuple(argv))
        if argv[0] == "/usr/bin/crontab":
            return self.cron
        return subprocess.CompletedProcess(argv, 0, "", "")

    def hooks(self):
        with patch.object(x86_probe, "query", self.fake_query), patch.object(subprocess, "run", self.fake_run), \
                patch.object(x86_probe, "processes", return_value=[]):
            return x86_probe.hooks()

    def test_a_clean_account_matches_the_expectation(self):
        self.assertEqual(self.hooks(), x86.expected_hooks("x86-munin"))
        helper = next(c for c in self.calls if c[0] == "/usr/bin/systemd-run")
        unit = next(a for a in helper if a.startswith("--unit="))[len("--unit="):]
        self.assertTrue(unit.startswith("greybeard-x86-slot-check-"))
        self.assertIn("-pRemainAfterExit=yes", helper)
        self.assertIn(("/usr/bin/systemctl", "--user", "show", "-p", "DropInPaths", "--value", unit), self.calls)
        self.assertIn(("/usr/bin/systemctl", "--user", "stop", unit), self.calls)

    def test_allowed_units_match_the_controller(self):
        self.assertEqual(x86_probe.ALLOWED_UNITS, x86.USER_UNITS)

    def test_each_planted_hook_is_reported(self):
        self.dropin_paths = "/run/user/1/systemd/user/greybeard-x86-slot-.service.d/x.conf"
        self.assertEqual(self.hooks()["dropins"], [self.dropin_paths])
        self.dropin_paths = ""
        (self.runtime / "systemd/user/greybeard-x86-slot-.service.d").mkdir(parents=True)
        (self.runtime / "systemd/user.control").mkdir(parents=True)
        (self.runtime / "systemd/user.control/x.service.d").mkdir()
        (self.runtime / "systemd/transient/evil.timer").write_text("")
        (self.runtime / "systemd/transient/greybeard-x86-slot-a-0-0.service").write_text("")
        (self.runtime / "systemd/generator.late/service.d").mkdir()
        (self.runtime / "systemd/generator.late/app-x@autostart.service").write_text("")
        (self.home / ".config/systemd/user/pipewire.service").symlink_to("/dev/null")
        (self.home / ".config/systemd/user/evil.service").write_text("")
        self.env += "\nLD_PRELOAD=/x.so"
        self.units += "pipewire.service loaded active running x\ngreybeard-x86-slot-a-0-0.service loaded active running x\n"
        self.cron = subprocess.CompletedProcess([], 1, "", "no crontab for gbx86\n")
        found = self.hooks()
        self.assertEqual(found["runtime"], ["greybeard-x86-slot-.service.d"])
        self.assertEqual(found["control"], ["x.service.d"])
        self.assertEqual(found["transient"], ["evil.timer"])
        self.assertEqual(found["dropins"], ["generator.late/service.d"])
        self.assertEqual(found["user_config"], ["evil.service"])
        self.assertEqual(found["environment"]["LD_PRELOAD"], "/x.so")
        self.assertEqual(found["units"], ["pipewire.service"])
        self.assertEqual(found["cron"], "empty")
        for key in set(found) - {"processes"}:    # processes: its own test below.
            self.assertNotEqual(found[key], x86.expected_hooks("x86-munin")[key], key)

    def test_the_slot_prefix_exempts_nothing_in_the_transient_directory(self):
        # B3: a slot-named timer, a drop-in directory and a stale unit file were all invisible.
        transient = self.runtime / "systemd/transient"
        transient.mkdir(parents=True, exist_ok=True)
        (transient / "greybeard-x86-slot-a-0-0.service").write_text("")      # Running: allowed.
        (transient / "greybeard-x86-slot-b3.timer").write_text("")
        (transient / "greybeard-x86-slot-b3.service").write_text("")         # Not running.
        (transient / "greybeard-x86-slot-.service.d").mkdir()
        (transient / "greybeard-x86-slot-x.path").write_text("")
        (transient / "greybeard-x86-slot-y.socket").write_text("")
        (transient / "greybeard-x86-slot-l-0-0.service").symlink_to("/dev/null")
        self.units += ("greybeard-x86-slot-a-0-0.service loaded active running x\n"
                       "greybeard-x86-slot-b3.timer loaded active waiting x\n"
                       "greybeard-x86-slot-z.path loaded inactive dead x\n"
                       "greybeard-x86-slot-q.service loaded active exited x\n")
        found = self.hooks()
        self.assertEqual(found["transient"], sorted(["greybeard-x86-slot-b3.timer", "greybeard-x86-slot-b3.service",
                                                     "greybeard-x86-slot-.service.d", "greybeard-x86-slot-x.path",
                                                     "greybeard-x86-slot-y.socket",
                                                     "greybeard-x86-slot-l-0-0.service"]))
        # Timers, paths and sockets count; a slot-named non-service counts in any state; an active
        # slot service that is not running counts too.
        self.assertEqual(found["units"], ["greybeard-x86-slot-b3.timer", "greybeard-x86-slot-q.service",
                                          "greybeard-x86-slot-z.path"])

    def test_the_transient_directory_is_read_before_any_probe_unit_starts(self):
        # A transient drop-in directory is consumed by the next slot-named unit (measured), so the
        # probe lists hooks before its check units, and lists the directory before its helper.
        order = []
        with patch.object(x86_probe, "hooks", lambda: order.append("hooks") or {}), \
                patch.object(x86_probe, "confinement", lambda *a: order.append("confinement") or {}), \
                patch.object(subprocess, "run", self.fake_run), patch.object(x86_probe, "query", self.fake_query):
            x86_probe.probe("src", x86.CONFINEMENT)
        self.assertEqual(order, ["hooks", "confinement"])
        order.clear()
        with patch.object(x86_probe, "transient", lambda running: order.append("transient") or []), \
                patch.object(x86_probe, "dropins", lambda: order.append("dropins") or []):
            self.hooks()
        self.assertEqual(order, ["transient", "dropins"])

    def test_generator_output_beyond_xdg_autostart_is_a_hook(self):
        late = self.runtime / "systemd/generator.late"
        (late / "app-x@autostart.service").write_text("")
        (late / "xdg-desktop-autostart.target.wants").mkdir()
        (late / "xdg-desktop-autostart.target.wants/app-x@autostart.service").symlink_to("../app-x@autostart.service")
        self.assertEqual(self.hooks()["dropins"], [])
        (late / "xdg-desktop-autostart.target.wants/evil.service").symlink_to("/tmp/evil.service")
        (late / "app-y@autostart.service.d").mkdir()
        (late / "greybeard-x86-slot-x.timer").write_text("")
        (late / "default.target.wants").mkdir()
        self.assertEqual(self.hooks()["dropins"], sorted([
            "generator.late/xdg-desktop-autostart.target.wants/evil.service",
            "generator.late/app-y@autostart.service.d", "generator.late/greybeard-x86-slot-x.timer",
            "generator.late/default.target.wants"]))

    def test_a_helper_that_cannot_start_is_not_a_pass(self):
        def run(argv, **kw):
            return subprocess.CompletedProcess(argv, 1, "", "")
        with patch.object(x86_probe, "query", self.fake_query), patch.object(subprocess, "run", run):
            self.assertEqual(x86_probe.dropins(), ["<no helper unit>"])

    def test_cron_states(self):
        for proc, state in ((subprocess.CompletedProcess([], 0, "* * * * * x\n", ""), "present"),
                            (subprocess.CompletedProcess([], 1, "", "no crontab for gbx86"), "empty"),
                            (subprocess.CompletedProcess([], 1, "", "You (gbx86) are not allowed"), "denied"),
                            (subprocess.CompletedProcess([], 1, "", "?"), "unknown")):
            with self.subTest(state), patch.object(subprocess, "run", return_value=proc):
                self.assertEqual(x86_probe.cron(), state)

    def test_lingering_processes_outside_the_manager_are_reported(self):
        uid = str(os.getuid())
        manager = "0::/user.slice/user-%s.slice/user@%s.service/" % (uid, uid)
        files = {"/proc/self/cgroup": "0::/user.slice/user-%s.slice/session-1.scope" % uid}
        tables = {"1": manager + "init.scope", "2": manager + "session.slice/dbus.service",
                  "3": manager + "app.slice/greybeard-x86-slot-a-0-0.service",
                  "4": "0::/user.slice/user-%s.slice/session-1.scope" % uid,
                  "5": "0::/user.slice/user-%s.slice/session-9.scope" % uid,
                  "6": manager + "app.slice/pipewire.service", "7": "0::/system.slice/cron.service"}
        for pid, group in tables.items():
            files["/proc/%s/cgroup" % pid] = group
            files["/proc/%s/status" % pid] = "Name:\tx\nUid:\t%s\t%s\t%s\t%s\n" % ((uid if pid != "7" else "0",) * 4)
        with patch.object(x86_probe.os, "listdir", return_value=list(tables) + ["self", "net"]), \
                patch.object(x86_probe, "read", lambda path: files.get(str(path), "")):
            self.assertEqual(x86_probe.processes(), ["pipewire.service", "session-9.scope"])


class Admission(Pool):
    def test_confined_host_is_ready(self):
        self.admit()
        self.assertEqual(x86.state()["x86-munin"][0], "ready")

    def test_missing_confinement_holds_the_host(self):
        self.admit(confinement={})
        status, _, _, found = x86.state()["x86-munin"]
        self.assertEqual(status, "held")
        self.assertIs(found["confined"], False)
        self.assertIn("confined", x86.status()["hosts"]["x86-munin"]["failed"])

    def test_each_missing_property_holds_the_host(self):
        expected = x86.expected_confinement()
        for name, value in expected.items():
            broken = dict(expected, **{name: False if value is True else "max"})
            with self.subTest(name):
                self.admit(confinement=broken)
                self.assertEqual(x86.state()["x86-munin"][0], "held")
            with self.subTest(name + " absent"):
                self.admit(confinement={k: v for k, v in expected.items() if k != name})
                self.assertEqual(x86.state()["x86-munin"][0], "held")
        snapshot = good_row()
        del snapshot["confinement"]
        x86.atomic(x86.base() / "snapshots" / "x86-munin.json", json.dumps(snapshot))
        self.assertEqual(x86.state()["x86-munin"][0], "held")

    def test_home_layout_must_match(self):
        for broken in ({}, dict(x86.HOME_LAYOUT, **{".config": "user"}),
                       dict(x86.HOME_LAYOUT, **{".pam_environment": "absent"})):
            with self.subTest(broken):
                self.admit(home=broken)
                status, _, _, found = x86.state()["x86-munin"]
                self.assertEqual(status, "held")
                self.assertIs(found["home"], False)

    def test_receipt_must_record_the_records_account(self):
        self.admit()
        self.assertEqual(x86.state()["x86-munin"][0], "ready")
        x86_hosts.update("x86-munin", user="gbx86")
        self.assertEqual(x86.state()["x86-munin"][0], "pending")
        receipt = json.loads((x86.base() / "managed" / "x86-munin.json").read_text())
        del receipt["user"]
        x86_hosts.update("x86-munin", user="op")
        x86.atomic(x86.base() / "managed" / "x86-munin.json", json.dumps(receipt))
        self.assertEqual(x86.state()["x86-munin"][0], "pending")

    def test_any_hook_holds_the_host(self):
        expected = x86.expected_hooks("x86-munin")
        broken = dict(dropins=["x.conf"], runtime=["x"], control=["x"], transient=["x"], user_config=["x"],
                      environment=dict(expected["environment"], LD_PRELOAD="/x.so"), cron="empty",
                      units=["pipewire.service"], processes=["session-9.scope"])
        self.assertEqual(set(broken), set(expected))
        for key, value in broken.items():
            with self.subTest(key):
                self.admit(hooks=dict(expected, **{key: value}))
                status, _, _, found = x86.state()["x86-munin"]
                self.assertEqual(status, "held")
                self.assertIs(found["hooks"], False)
        self.admit(hooks={})
        self.assertEqual(x86.state()["x86-munin"][0], "held")

    def test_a_refused_slot_holds_the_host_until_cleared(self):
        self.admit()
        # One slot, so the slices run one after another: only the first reaches the host.
        rec = dict({r["name"]: r for r in x86_hosts.records()}["x86-munin"], slots=1)
        calls = []

        def run(rec, argv, timeout=60, token=None):
            calls.append(argv)
            return x86.REFUSED, b""
        with tempfile.TemporaryDirectory() as root, patch.object(sys, "stderr", io.StringIO()) as err:
            log = x86.dispatch(Path(root), "m" * 64, {"tasks": []}, {}, [rec], [0, 8, 16], 0, run)
        self.assertEqual([ok for _, _, ok, _ in log], [False, False, False])
        self.assertEqual(len(calls), 1)            # No further slices go to a refusing host.
        self.assertIn("slot refused: confinement differs", err.getvalue())
        record = json.loads(x86.fault_path("x86-munin").read_text())
        self.assertEqual(record["status"], x86.REFUSED)
        status, _, _, found = x86.state()["x86-munin"]
        self.assertEqual(status, "held")
        self.assertIs(found["fault"], False)
        with patch.object(sys, "stdout", io.StringIO()) as out:
            x86.main(["clear", "x86-munin"])
        self.assertEqual(json.loads(out.getvalue()), dict(cleared=True))
        self.assertEqual(x86.state()["x86-munin"][0], "ready")
        self.assertEqual(x86.clear("x86-munin"), dict(cleared=False))
        with self.assertRaises(ValueError):
            x86.clear("x86-nonesuch")

    def test_a_gate_refusal_holds_the_host_and_records_what_differed(self):
        self.admit()
        rec = dict({r["name"]: r for r in x86_hosts.records()}["x86-munin"], slots=1)
        calls = []

        def run(rec, argv, timeout=60, token=None):
            calls.append(argv)
            return x86.GATED, json.dumps(["DropInPaths", "ExecStart"]).encode()
        with tempfile.TemporaryDirectory() as root, patch.object(sys, "stderr", io.StringIO()) as err:
            log = x86.dispatch(Path(root), "m" * 64, {"tasks": []}, {}, [rec], [0, 8], 0, run)
        self.assertEqual([ok for _, _, ok, _ in log], [False, False])
        self.assertEqual(len(calls), 1)
        self.assertIn("gate refused", err.getvalue())
        record = json.loads(x86.fault_path("x86-munin").read_text())
        self.assertEqual((record["status"], record["faults"]), (x86.GATED, ["DropInPaths", "ExecStart"]))
        self.assertEqual(x86.state()["x86-munin"][0], "held")

    def test_every_slot_gets_its_own_token_and_only_its_digest_travels(self):
        self.admit()
        rec = {r["name"]: r for r in x86_hosts.records()}["x86-munin"]
        seen = []

        def run(rec, argv, timeout=60, token=None):
            seen.append((argv, token))
            return 1, b""
        with tempfile.TemporaryDirectory() as root:
            x86.dispatch(Path(root), "m" * 64, {"tasks": []}, {}, [rec], [0, 8], 0, run)
        tokens = [token for _, token in seen]
        self.assertEqual(len(set(tokens)), 2)
        for argv, token in seen:
            body = argv[argv.index("--") + 1:]
            unit = next(a for a in argv if a.startswith("--unit="))[len("--unit="):]
            self.assertEqual(body[5:8], ["slot", unit, hashlib.sha256(token.encode()).hexdigest()])
            self.assertNotIn(token, " ".join(argv))

    def test_an_ordinary_refusal_is_not_a_fault(self):
        self.admit()
        rec = {r["name"]: r for r in x86_hosts.records()}["x86-munin"]
        with tempfile.TemporaryDirectory() as root:
            x86.dispatch(Path(root), "m" * 64, {"tasks": []}, {}, [rec], [0], 0, lambda *a, **k: (70, b""))
        self.assertFalse(x86.fault_path("x86-munin").exists())
        self.assertEqual(x86.state()["x86-munin"][0], "ready")

    def test_pids_controller_must_be_delegated(self):
        self.admit(delegated=["cpu", "memory"])
        self.assertEqual(x86.state()["x86-munin"][0], "held")

    def test_changed_confinement_needs_activation(self):
        self.admit()
        with patch.object(x86, "CONFINEMENT", x86.CONFINEMENT + ("LockPersonality=yes",)):
            self.assertEqual(x86.state()["x86-munin"][0], "pending")
            self.assertFalse(x86.status()["released_role"])

    def test_play_stages_files_only(self):
        captured = {}

        class Proc:
            pid = 0

            def __init__(self, cmd, **kw):
                captured["cmd"] = cmd

            def wait(self, timeout=None):
                return 0
        folder = self.pool / "job"
        folder.mkdir()
        with patch.object(subprocess, "Popen", Proc):
            x86.play(["x86-munin"], folder)
        # The only extra vars are the general-runner bundles to stage: none here.
        cmd = captured["cmd"]
        self.assertEqual([cmd[i + 1] for i, a in enumerate(cmd) if a == "-e"], ["@" + str(folder / "bundles.json")])
        self.assertEqual(json.loads((folder / "bundles.json").read_text()), dict(x86_bundles=[], x86_caps={}))
        self.assertFalse(any(x86.launcher() in a for a in captured["cmd"]))


class Lifetime(Pool):
    """A lost slot unit is stopped from the controller; RuntimeMaxSec is the backstop."""

    def dispatch(self, outcome):
        calls = []

        def run(rec, argv, timeout=60, token=None):
            calls.append((argv, timeout))
            if argv[0] == "/usr/bin/systemctl":
                return 0, b""
            if isinstance(outcome, Exception):
                raise outcome
            return outcome, b""
        rec = {r["name"]: r for r in x86_hosts.records()}["x86-munin"]
        with tempfile.TemporaryDirectory() as root:
            x86.dispatch(Path(root), "m" * 64, {"tasks": []}, {}, [rec], [0], 0, run)
        return calls

    def stops(self, calls):
        return [argv for argv, _ in calls if argv[0] == "/usr/bin/systemctl"]

    def test_timeout_stops_the_unit(self):
        calls = self.dispatch(subprocess.TimeoutExpired("ssh", x86.SLOT_TIMEOUT))
        unit = next(a for a in calls[0][0] if a.startswith("--unit="))[len("--unit="):]
        self.assertEqual(calls[0][1], x86.SLOT_TIMEOUT)
        self.assertEqual(self.stops(calls), [["/usr/bin/systemctl", "--user", "stop", unit]])

    def test_ssh_failure_stops_the_unit(self):
        self.assertEqual(len(self.stops(self.dispatch(255))), 1)
        self.assertEqual(len(self.stops(self.dispatch(OSError("link")))), 1)

    def test_a_finished_slot_is_not_stopped(self):
        self.assertEqual(self.stops(self.dispatch(0)), [])
        self.assertEqual(self.stops(self.dispatch(70)), [])
        with patch.object(sys, "stderr", io.StringIO()):
            self.assertEqual(self.stops(self.dispatch(x86.REFUSED)), [])


class SyntheticDispatch(Pool):
    """The mixed synthetic campaign's x86 share runs every slot under the confined launcher."""

    def test_every_x86_synthetic_slot_is_confined_and_landlocked(self):
        seen = []

        def remote(rec, argv, stdin=b"", timeout=60, token=None):
            seen.append(argv)
            if argv[0] != "/usr/bin/systemctl":
                self.assertEqual(argv[argv.index("--") + 8], hashlib.sha256(token.encode()).hexdigest())
            return 1, b""
        rec = {r["name"]: r for r in x86_hosts.records()}["x86-munin"]
        with tempfile.TemporaryDirectory() as root, patch.object(x86, "remote", remote):
            outcome = x86_synthetic.run(Path(root), "m" * 64, {"tasks": []}, {}, [rec], [0, 8])
        self.assertEqual(outcome["reasons"], ["x86 retries exhausted"])
        slots = [argv for argv in seen if argv[0] != "/usr/bin/systemctl"]
        self.assertEqual(len(slots), 6)   # Two slices, three attempts each.
        for argv in slots:
            unit = next(a for a in argv if a.startswith("--unit="))
            self.assertEqual(argv, x86.slot_argv("m" * 64, int(unit.rsplit("-", 1)[1]), x86.SLICE,
                                                 rec["slots"], unit[len("--unit="):], argv[argv.index("--") + 8]))
            self.assertEqual(argv[:len(x86.UNIT)], list(x86.UNIT))
            self.assertEqual([a[2:] for a in argv[:argv.index("--")] if a.startswith("-p")],
                             list(x86.CONFINEMENT))
            body = argv[argv.index("--") + 1:]
            self.assertEqual(body[:6], ["/usr/bin/python3", "-I", "-B", "-c", x86.launcher(), "slot"])
            self.assertEqual(body[8], x86.code_hash())


class Account(Pool):
    def setUp(self):
        super().setUp()
        self.key = self.pool / "gbx86_ed25519"
        self.key.write_text("private\n")

    def test_set_refuses_a_missing_key_file(self):
        with self.assertRaisesRegex(ValueError, "No private key"):
            x86_hosts.update("x86-munin", user="gbx86", identity=str(self.pool / "absent"))
        rec = {r["name"]: r for r in x86_hosts.records()}["x86-munin"]
        self.assertEqual((rec["user"], rec["identity"]), ("op", "/home/op/.ssh/id_ed25519"))

    def test_set_switches_account_and_key_and_keeps_the_pin(self):
        before = {r["name"]: r for r in x86_hosts.records()}["x86-munin"]
        result = x86_hosts.update("x86-munin", user="gbx86", identity=str(self.key))
        self.assertEqual(result["ssh"], "<pinned>")
        after = {r["name"]: r for r in x86_hosts.records()}["x86-munin"]
        self.assertEqual((after["user"], after["identity"]), ("gbx86", str(self.key)))
        for field in ("host", "ssh", "digest", "slots", "enabled"):
            self.assertEqual(after[field], before[field])
        hostvars = x86_hosts.inventory()["_meta"]["hostvars"]["x86-munin"]
        self.assertEqual(hostvars["ansible_user"], "gbx86")
        self.assertEqual(hostvars["ansible_ssh_private_key_file"], str(self.key))
        self.assertIn("gbx86@munin.internal", x86_hosts.command(after, self.pool))

    def test_set_refuses_a_bad_account_or_relative_key(self):
        for change in (dict(user="Root!"), dict(user=""), dict(identity="keys/gbx86")):
            with self.subTest(change), self.assertRaises(ValueError):
                x86_hosts.update("x86-munin", **change)
        rec = {r["name"]: r for r in x86_hosts.records()}["x86-munin"]
        self.assertEqual(rec["user"], "op")

    def test_set_without_account_flags_leaves_them_alone(self):
        x86_hosts.update("x86-munin", slots=2)
        rec = {r["name"]: r for r in x86_hosts.records()}["x86-munin"]
        self.assertEqual((rec["user"], rec["identity"], rec["slots"]),
                         ("op", "/home/op/.ssh/id_ed25519", 2))

    def test_cli_set_user_and_identity(self):
        with patch("builtins.print") as out:
            x86.main(["set", "x86-munin", "--user", "gbx86", "--identity", str(self.key)])
        shown = json.loads(out.call_args[0][0])
        self.assertEqual((shown["user"], shown["identity"], shown["ssh"]),
                         ("gbx86", str(self.key), "<pinned>"))


if __name__ == "__main__":
    unittest.main()

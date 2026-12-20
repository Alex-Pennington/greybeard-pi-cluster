"""The dedicated x86 slot account and the confinement every slot runs under (issue 18).

Offline. SSH, systemd-run and Ansible are mocked; the probe's check program runs locally,
unconfined, only to show it reports every field and denies nothing by itself.
"""
import json
from pathlib import Path
import shlex
import subprocess
import sys
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import x86  # noqa: E402
import x86_hosts  # noqa: E402
import x86_probe  # noqa: E402
from test_x86 import Pool, good_row  # noqa: E402

# These need a mount or network namespace, or root. A user manager on a host that restricts
# unprivileged user namespaces starts the unit without them in force.
SILENT = ("PrivateNetwork", "ProtectSystem", "ProtectHome", "PrivateTmp", "IPAddressDeny",
          "ReadWritePaths", "InaccessiblePaths")


class Confinement(unittest.TestCase):
    def test_slot_is_a_confined_service_not_a_bare_scope(self):
        argv = x86.slot_argv("m" * 64, 0, 8, 4, "greybeard-x86-slot-t")
        self.assertEqual(argv[:len(x86.UNIT)], list(x86.UNIT))
        self.assertNotIn("--scope", argv)
        self.assertIn("--wait", argv)
        self.assertIn("--pipe", argv)
        head = argv[:argv.index("--")]
        self.assertEqual([a[2:] for a in head if a.startswith("-p")], list(x86.CONFINEMENT))
        self.assertEqual(argv[argv.index("--") + 1:][-4:], ["m" * 64, "0", "8", "4"])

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
            network=True, namespaces=True, no_new_privs=True, seccomp=True, wx=True, suid=True,
            users=True, cpu="100000 100000", memory=str(512 << 20), swap="0", tasks="32"))

    def test_confinement_is_in_the_role_fingerprint(self):
        before = x86.role_fingerprint()
        with patch.object(x86, "CONFINEMENT", x86.CONFINEMENT[:-1]):
            self.assertNotEqual(x86.role_fingerprint(), before)
        self.assertEqual(x86.role_fingerprint(), before)

    def test_role_smoke_uses_the_same_unit_and_properties(self):
        text = (HERE / "x86_role.yml").read_text()
        self.assertNotIn("--scope", text)
        self.assertIn("x86_unit", text)
        self.assertIn("x86_confinement | map('regex_replace', '^', '-p')", text)
        self.assertNotIn("x86_cpu_quota", text)


class Probe(unittest.TestCase):
    def test_controller_streams_the_properties_to_the_probe(self):
        seen = {}

        def remote(rec, argv, stdin=b"", timeout=60):
            seen["argv"] = argv
            return 1, b""
        rec = dict(name="x86-t", enabled=True)
        with patch.object(x86, "remote", remote), patch.object(x86, "atomic"), \
                patch.object(x86, "base", return_value=Path("/nonexistent")), \
                patch("pathlib.Path.mkdir"), patch("pathlib.Path.open"):
            x86.probe(rec)
        self.assertEqual(seen["argv"], ["/usr/bin/python3", "-I", "-B", "-", *x86.CONFINEMENT])

    def test_remote_arguments_reach_the_host_unchanged(self):
        captured = {}

        def run(cmd, **kw):
            captured["cmd"] = cmd
            return subprocess.CompletedProcess(cmd, 0, b"", b"")
        argv = x86.slot_argv("m", 0, 8, 4, "u")
        with patch.object(x86_hosts, "command", return_value=["/usr/bin/ssh", "h"]), \
                patch.object(x86, "base", return_value=HERE / "nonexistent"), \
                patch("pathlib.Path.mkdir"), patch.object(subprocess, "run", run):
            x86.remote({}, argv)
        self.assertEqual(captured["cmd"][:2], ["/usr/bin/ssh", "h"])
        self.assertEqual(shlex.split(captured["cmd"][2]), argv)

    def test_no_properties_means_no_unit_and_no_evidence(self):
        with patch.object(subprocess, "run") as run:
            self.assertEqual(x86_probe.confinement(()), {})
            self.assertEqual(x86_probe.confinement(("NoNewPrivileges=yes; id",)), {})
            self.assertEqual(x86_probe.confinement(("NoNewPrivileges=yes", "x y")), {})
        run.assert_not_called()

    def test_probe_starts_one_confined_unit_and_reports_what_it_saw(self):
        observed = dict(x86.expected_confinement())
        calls = []

        def run(argv, **kw):
            calls.append(argv)
            return subprocess.CompletedProcess(argv, 0, "noise\n" + json.dumps(observed) + "\n", "")
        with patch.object(subprocess, "run", run):
            self.assertEqual(x86_probe.confinement(x86.CONFINEMENT), observed)
        argv = calls[0]
        self.assertEqual(argv[:6], ["systemd-run", "--user", "--wait", "--pipe", "--quiet", "--collect"])
        self.assertTrue(argv[6].startswith("--unit=greybeard-x86-confcheck-"))
        self.assertEqual([a[2:] for a in argv[:argv.index("--")] if a.startswith("-p")],
                         list(x86.CONFINEMENT))
        self.assertEqual(argv[argv.index("--") + 1:-1], ["/usr/bin/python3", "-I", "-B", "-c"])

    def test_failed_or_garbled_check_is_no_evidence(self):
        for proc in (subprocess.CompletedProcess([], 1, json.dumps(x86.expected_confinement()), ""),
                     subprocess.CompletedProcess([], 0, "not json", ""),
                     subprocess.CompletedProcess([], 0, "", ""),
                     subprocess.CompletedProcess([], 0, "[1]", "")):
            with self.subTest(proc.stdout), patch.object(subprocess, "run", return_value=proc):
                self.assertEqual(x86_probe.confinement(x86.CONFINEMENT), {})
        with patch.object(subprocess, "run", side_effect=subprocess.TimeoutExpired("x", 15)):
            self.assertEqual(x86_probe.confinement(x86.CONFINEMENT), {})

    def test_check_program_reports_every_field_and_grants_nothing_unconfined(self):
        proc = subprocess.run([sys.executable, "-I", "-B", "-c", x86_probe.CHECK],
                              capture_output=True, text=True, timeout=30)
        row = json.loads(proc.stdout)
        self.assertEqual(set(row), set(x86.expected_confinement()))
        self.assertFalse(row["network"])
        self.assertFalse(row["seccomp"] and row["network"] and row["wx"])
        self.assertNotEqual(row, x86.expected_confinement())

    def test_running_count_includes_slot_services(self):
        queries = []

        def query(*args):
            queries.append(args)
            return ""
        with patch.object(x86_probe, "query", query):
            row = x86_probe.probe()
        listing = next(q for q in queries if "list-units" in q)
        self.assertIn("--type=service,scope", listing)
        self.assertEqual(row["confinement"], {})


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

    def test_pids_controller_must_be_delegated(self):
        self.admit(delegated=["cpu", "memory"])
        self.assertEqual(x86.state()["x86-munin"][0], "held")

    def test_changed_confinement_needs_activation(self):
        self.admit()
        with patch.object(x86, "CONFINEMENT", x86.CONFINEMENT + ("LockPersonality=yes",)):
            self.assertEqual(x86.state()["x86-munin"][0], "pending")
            self.assertFalse(x86.status()["released_role"])

    def test_play_passes_the_unit_and_properties_to_the_role(self):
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
            x86.play(["x86-munin"], folder, "d" * 64)
        extra = json.loads(captured["cmd"][-1])
        self.assertEqual(extra, dict(x86_unit=list(x86.UNIT), x86_confinement=list(x86.CONFINEMENT)))


class Account(Pool):
    def test_set_switches_account_and_key_and_keeps_the_pin(self):
        before = {r["name"]: r for r in x86_hosts.records()}["x86-munin"]
        result = x86_hosts.update("x86-munin", user="gbx86", identity="/srv/keys/gbx86_ed25519")
        self.assertEqual(result["ssh"], "<pinned>")
        after = {r["name"]: r for r in x86_hosts.records()}["x86-munin"]
        self.assertEqual((after["user"], after["identity"]), ("gbx86", "/srv/keys/gbx86_ed25519"))
        for field in ("host", "ssh", "digest", "slots", "enabled"):
            self.assertEqual(after[field], before[field])
        hostvars = x86_hosts.inventory()["_meta"]["hostvars"]["x86-munin"]
        self.assertEqual(hostvars["ansible_user"], "gbx86")
        self.assertEqual(hostvars["ansible_ssh_private_key_file"], "/srv/keys/gbx86_ed25519")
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
            x86.main(["set", "x86-munin", "--user", "gbx86", "--identity", "/srv/keys/k"])
        shown = json.loads(out.call_args[0][0])
        self.assertEqual((shown["user"], shown["identity"], shown["ssh"]),
                         ("gbx86", "/srv/keys/k", "<pinned>"))


if __name__ == "__main__":
    unittest.main()

"""Offline tests of the x86 worker class. No network, no SSH, no Ansible."""
import base64
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import platform
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import call, patch
import zipfile

import fleet_status
import general_job
import kg7hf
import manage
import matrix_job
import spool
import test_general_job as staged_job
import tolerance
import x86
import x86_book
import x86_hosts
import x86_probe
import x86_worker
from test_x86_gate import argv as GATE_ARGV, clean_facts as GATE_FACTS  # noqa: E402

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
# Modules that define a Pi pin: the role policy, the synthetic build and each request pin.
PIN_MODULES = {"manage", "spool", "kg7hf", "matrix_job", "general_job"}
PIN_DEFINITION = re.compile(r"^def (?:policy\(\)|(?:fingerprint|build)\(policy\b)", re.M)
# The synthetic campaign is the one Pi workload that uses x86 slots (#15). Its pin reads exactly
# these x86 files and its modules may name the class; every other pin and module stays x86-free.
SYNTHETIC_X86_INPUTS = {"x86_synthetic.py", "x86.py", "x86_hosts.py", "x86_worker.py"}
# The only places a Pi module may name the x86 class: the synthetic pin's file list and the
# function that lazily loads the x86 share. Never a module-level import.
SCOPED = {"spool.py": "def build(policy):", "campaign.py": "def x86_class():",
          "general_job.py": "def x86_class(lane=False):"}


def unscoped(path):
    """The module text with its one scoped function (if any) cut out."""
    text = path.read_text()
    if path.name not in SCOPED:
        return text
    start = text.index(SCOPED[path.name])
    end = text.index("\ndef ", start + 1)
    return text[:start] + text[end:]
X86_REFERENCE = re.compile(r"\bx86\w*\.(?:py|yml)\b|\b(?:import|from)\s+x86\w*|\bfleet_status\b")


def x86_class_files():
    """Every file the x86 class adds or changes. None may be an input to a Pi pin."""
    return ({path.resolve() for path in HERE.glob("x86*")}
            | {HERE / "fleet_status.py", HERE / "test_x86.py", ROOT / "fleet"})


def key():
    raw = b"\0\0\0\x0bssh-ed25519\0\0\0\x20" + os.urandom(32)
    return "ssh-ed25519 " + base64.b64encode(raw).decode()


def good_row(**changes):
    row = dict(hw_class="x86", name="munin", arch="x86_64", boot="boot-1", machine="m",
               python=platform.python_version(), kernel="k", os="o", cpus=8, kib=31 << 20, scratch_kib=100 << 20, scratch_total_kib=200 << 20,
               available=20 << 20, swap=12345, synced="yes", now=time.time(), load=["0.1"] * 3,
               nic="eno1", speed="1000", duplex="full", carrier="1", operstate="up", temp="45000",
               manager="degraded", linger="yes", delegated=["cpu", "memory", "pids"], running=0,
               yama="1",
               code=x86.code_hash(), confinement=x86.expected_confinement(), home=dict(x86.HOME_LAYOUT),
               loopback_present=dict(helper=False, profile=False),
               hooks=None,
               power="n/a", gpio="n/a", led="n/a", sd_card="n/a")
    row.update(changes)
    if row["hooks"] is None:       # The named record's own manager environment.
        row["hooks"] = x86.expected_hooks("x86-" + row["name"])
    return row


class Pool(unittest.TestCase):
    """A private controller pool with a disabled Saga and an enabled Munin record."""

    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.pool = Path(scratch.name)
        for module in (x86_hosts, manage, spool, matrix_job, kg7hf):
            override = patch.object(module, "POOL", self.pool)
            override.start()
            self.addCleanup(override.stop)
        (self.pool / "enrolled").mkdir()
        (self.pool / "known.json").write_text("{}")
        self.saga = x86_hosts.add("x86-saga", "saga.internal", "op", "/home/op/.ssh/id_ed25519",
                                  4, False, key=key())
        self.munin = x86_hosts.add("x86-munin", "munin.internal", "op", "/home/op/.ssh/id_ed25519",
                                   4, True, key=key())

    def admit(self, name="x86-munin", **changes):
        """Store a passing snapshot and a current-boot role receipt for one host."""
        x86.activate()
        row = good_row(**dict(dict(hooks=x86.expected_hooks(name)), **changes))
        x86.atomic(x86.base() / "snapshots" / (name + ".json"), json.dumps(row))
        rec = {r["name"]: r for r in x86_hosts.records()}[name]
        x86.atomic(x86.base() / "managed" / (name + ".json"), json.dumps(dict(
            boot=row["boot"], role=x86.role_fingerprint(), slots=rec["slots"], user=rec["user"],
            cap=x86.cap(rec, row), smoke=dict(conditions=4))))
        return row


class PinsExcludeX86(Pool):
    """No x86-class file is an input to the Pi role policy or to any request pin.

    Structural: the tests record the files each pin reads on this tree, so they hold on any
    main and fail if an x86 module ever joins a Pi pin input set.
    """

    def reads(self):
        """Compute every Pi pin and return {pin: resolved paths it read}. Keeps the values too."""
        original, found, self.pin_values = Path.read_bytes, {}, {}
        spec = dict(bundle=dict(sha256="b" * 64), tasks=[])

        def staged(path):
            return matrix_job.BUNDLE if path.name == "matrix.zip" else matrix_job.REFERENCE
        pins = dict(
            policy=manage.policy,
            synthetic=lambda: spool.build("policy"),
            issue_5=lambda: kg7hf.fingerprint("policy"),
            issue_6=lambda: matrix_job.fingerprint("policy"),
            general=lambda: general_job.fingerprint("policy", "project/job"))
        with patch.object(kg7hf, "packet", return_value=None), \
                patch.object(kg7hf, "artifact", return_value=("bundle", None)), \
                patch.object(matrix_job, "digest", side_effect=staged), \
                patch.object(general_job, "approved", return_value=(spec, "p" * 64)), \
                patch.object(general_job, "digest", return_value="b" * 64):
            for label, compute in pins.items():
                seen = set()

                def recording(path, seen=seen):
                    seen.add(Path(path).resolve())
                    return original(path)
                with patch.object(Path, "read_bytes", recording):
                    self.pin_values[label] = compute()
                found[label] = seen
        return found

    def test_every_pin_module_is_covered(self):
        defined = {path.stem for path in HERE.glob("*.py")
                   if not path.name.startswith(("test_", "x86")) and path.name != "fleet_status.py"
                   and PIN_DEFINITION.search(path.read_text())}
        self.assertEqual(defined - PIN_MODULES, set(),
                         "A new Pi pin exists; add it to PinsExcludeX86.reads")

    def test_recorder_sees_each_pin_input(self):
        found = self.reads()
        expected = dict(policy=("apply.yml", "batch_worker.py"),
                        synthetic=("campaign.py", "../reference/pilot.py"),
                        issue_5=("kg7hf.py", "manage.py"), issue_6=("matrix_job.py", "manage.py"),
                        general=("general_job.py", "spool.py"))
        for label, names in expected.items():
            with self.subTest(label):
                for name in names:
                    self.assertIn((HERE / name).resolve(), found[label])

    def test_no_x86_file_is_a_pin_input(self):
        ours = x86_class_files()
        self.assertIn((HERE / "x86.py").resolve(), ours)
        for label, inputs in self.reads().items():
            if label == "synthetic":
                continue
            with self.subTest(label):
                self.assertEqual(inputs & ours, set())

    def test_synthetic_pin_reads_exactly_the_x86_dispatch_route_and_worker(self):
        found = self.reads()["synthetic"] & x86_class_files()
        self.assertEqual({path.name for path in found}, SYNTHETIC_X86_INPUTS)
        self.assertFalse(found & set(self.reads()["policy"]))

    def test_x86_change_fails_a_queued_synthetic_request_only(self):
        self.reads()
        plain, original, ours = dict(self.pin_values), Path.read_bytes, x86_class_files()

        def edited(path):
            data = original(path)
            return data + b"#" if Path(path).resolve() in ours else data
        with patch.object(Path, "read_bytes", edited):
            self.reads()
        for label, value in plain.items():
            with self.subTest(label):
                if label == "synthetic":
                    self.assertNotEqual(self.pin_values[label], value)
                else:
                    self.assertEqual(self.pin_values[label], value)

    def test_an_x86_general_request_pin_reads_exactly_the_x86_route(self):
        """An x86_64 manifest runs on x86 slots, so its general pin reads the route, the dispatch,
        the launcher, the gate and the slot-side task runner. An arm64 manifest's pin reads none."""
        import x86_general
        original, seen = Path.read_bytes, set()
        spec = dict(bundle=dict(sha256="b" * 64), target=dict(architecture="x86_64"), tasks=[])

        def recording(path):
            seen.add(Path(path).resolve())
            return original(path)
        with patch.object(general_job, "approved", return_value=(spec, "p" * 64)), \
                patch.object(general_job, "digest", return_value="b" * 64), \
                patch.object(Path, "read_bytes", recording):
            general_job.fingerprint("policy", "project/job")
        self.assertEqual({p.name for p in seen & x86_class_files()}, set(x86_general.PIN_FILES))
        self.assertEqual(set(x86_general.PIN_FILES), {"x86_general.py", "x86.py", "x86_hosts.py",
                                                      "x86_slot.py", "x86_gate.py", "x86_task.py",
                                                      "x86_book.py", "x86_lane.py"})
        self.assertEqual(self.reads()["general"] & x86_class_files(), set())

    def test_adding_x86_to_a_pin_is_caught(self):
        with patch.object(manage, "POLICY", manage.POLICY + ("x86.py",)):
            self.assertTrue(self.reads()["policy"] & x86_class_files())
        with patch.object(general_job, "CODE", general_job.CODE + ("x86_worker.py",)):
            self.assertTrue(self.reads()["general"] & x86_class_files())

    def test_no_pi_module_names_the_x86_class(self):
        for path in sorted(HERE.glob("*.py")) + sorted(HERE.glob("*.yml")):
            if path.name.startswith(("test_", "x86")) or path.name == "fleet_status.py":
                continue
            with self.subTest(path.name):
                self.assertIsNone(X86_REFERENCE.search(unscoped(path)))
        self.assertIsNotNone(X86_REFERENCE.search("import x86_hosts"))

    def test_campaign_loads_x86_only_lazily(self):
        text = (HERE / "campaign.py").read_text()
        self.assertIsNotNone(X86_REFERENCE.search(text))
        self.assertIsNone(X86_REFERENCE.search(unscoped(HERE / "campaign.py")))
        import ast
        tree = ast.parse(text)
        top = [n for n in tree.body if isinstance(n, (ast.Import, ast.ImportFrom))]
        names = {a.name for n in top for a in n.names} | {n.module for n in top if isinstance(n, ast.ImportFrom)}
        self.assertFalse({n for n in names if n and n.startswith("x86")})

    def test_broken_x86_never_breaks_pi_admission_or_issues_5_and_6(self):
        with tempfile.TemporaryDirectory() as broken:
            for name in ("x86.py", "x86_synthetic.py", "x86_hosts.py"):
                Path(broken, name).write_text("raise RuntimeError('broken x86 module')\n")
            code = ("import sys; sys.path.insert(0, sys.argv[1]); import manage, kg7hf, matrix_job, campaign;"
                    "assert manage.smoke_receipt and campaign.check_row;"
                    "assert campaign.x86_class() is None;"
                    "assert not [m for m in sys.modules if m.startswith('x86')], sorted(sys.modules);"
                    "print('ok')")
            proc = subprocess.run([sys.executable, "-B", "-c", code, broken], cwd=HERE,
                                  capture_output=True, text=True, timeout=60)
        self.assertEqual((proc.returncode, proc.stdout.strip()), (0, "ok"), proc.stderr)

    def test_spool_names_x86_only_in_the_synthetic_pin(self):
        text = (HERE / "spool.py").read_text()
        start = text.index("def build(policy):")
        end = text.index("\ndef ", start + 1)
        self.assertIsNotNone(X86_REFERENCE.search(text[start:end]))
        self.assertIsNone(X86_REFERENCE.search(text[:start] + text[end:]))

    def test_x86_role_is_separate(self):
        role = {(HERE / name).resolve() for name in x86.ROLE if Path(name).name.startswith("x86")}
        self.assertTrue(role)
        self.assertLessEqual(role, x86_class_files())
        self.assertFalse({Path(name).name for name in manage.POLICY} & {p.name for p in role})


# Munin's manager environment after host setup, as MANAGER_ENV records it. Pinned here so a change
# to the baseline is a visible test change.
MUNIN_ENV = {
    "HOME": "{home}", "LANG": "en_US.UTF-8", "LOGNAME": "{user}", "USER": "{user}",
    "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:/usr/games:"
            "/usr/local/games:/snap/bin:/snap/bin",
    "SHELL": "/bin/sh", "XDG_RUNTIME_DIR": "/run/user/{uid}",
    "GTK_MODULES": "gail:atk-bridge", "QT_ACCESSIBILITY": "1",
    "XDG_DATA_DIRS": "/usr/local/share/:/usr/share/:/var/lib/snapd/desktop",
    "DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/{uid}/bus",
    "GSM_SKIP_SSH_AGENT_WORKAROUND": "true",
    "SSH_AUTH_SOCK": "/run/user/{uid}/gnupg/S.gpg-agent.ssh"}
# What Munin's manager sets since its first reboot after host setup (x86_book.HOST_ENVIRONMENTS).
MUNIN_BOOTED_ENV = {k: v for k, v in MUNIN_ENV.items() if k not in ("GSM_SKIP_SSH_AGENT_WORKAROUND", "SSH_AUTH_SOCK")}
# Saga's fresh slot-account manager, as its probe reported it (hooks.environment, placeholders).
SAGA_ENV = {
    "DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/{uid}/bus", "HOME": "{home}",
    "LANG": "en_US.UTF-8", "LOGNAME": "{user}",
    "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:/usr/games:"
            "/usr/local/games:/snap/bin:/snap/bin",
    "QTWEBENGINE_DICTIONARIES_PATH": "/usr/share/hunspell-bdic/", "QT_ACCESSIBILITY": "1",
    "SHELL": "/bin/sh", "USER": "{user}",
    "XDG_DATA_DIRS": "/usr/local/share/:/usr/share/:/var/lib/snapd/desktop",
    "XDG_RUNTIME_DIR": "/run/user/{uid}"}
# Gangleri's fresh slot-account manager, as its probe reported it (hooks.environment, placeholders).
GANGLERI_ENV = {
    "HOME": "{home}", "LANG": "en_US.UTF-8", "LOGNAME": "{user}",
    "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:/usr/games:"
            "/usr/local/games:/snap/bin",
    "SHELL": "/bin/sh", "USER": "{user}",
    "XDG_DATA_DIRS": "/home/gbx86/.local/share/flatpak/exports/share:/var/lib/flatpak/exports/share:"
                     "/usr/local/share/:/usr/share/",
    "XDG_RUNTIME_DIR": "/run/user/{uid}", "GTK_MODULES": "gail:atk-bridge", "QT_ACCESSIBILITY": "1",
    "DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/{uid}/bus"}


# Har's fresh slot-account manager, as its probe reported it (hooks.environment, placeholders).
HAR_ENV = {
    "HOME": "{home}", "LANG": "en_US.UTF-8", "LOGNAME": "{user}",
    "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:/usr/games:"
            "/usr/local/games:/snap/bin",
    "SHELL": "/bin/sh", "USER": "{user}",
    "XDG_DATA_DIRS": "/home/gbx86/.local/share/flatpak/exports/share:/var/lib/flatpak/exports/share:"
                     "/usr/local/share/:/usr/share/",
    "XDG_RUNTIME_DIR": "/run/user/{uid}", "GTK_MODULES": "gail:atk-bridge", "QT_ACCESSIBILITY": "1",
    "DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/{uid}/bus"}


class ManagerEnvironment(Pool):
    """The per-host manager environment: MANAGER_ENV plus a reviewed MANAGER_ENV_DIFFERENCES entry."""

    def admit_saga(self, env):
        x86_hosts.update("x86-saga", enable=True)
        self.admit("x86-saga", hooks=dict(x86.expected_hooks("x86-munin"), environment=env))
        return x86.state()["x86-saga"]

    def test_munin_lacks_only_the_two_agent_variables(self):
        """The baseline keeps them. A manager that first starts with the agent units masked sets neither."""
        self.assertEqual(x86.MANAGER_ENV, MUNIN_ENV)
        self.assertEqual(x86.manager_env.real("x86-munin"), MUNIN_ENV)
        self.assertEqual(x86.manager_env("x86-munin"), MUNIN_BOOTED_ENV)
        self.assertNotIn("x86-munin", x86.MANAGER_ENV_DIFFERENCES)
        self.admit()
        self.assertEqual(x86.state()["x86-munin"][0], "ready")
        for env in (MUNIN_ENV, dict(MUNIN_BOOTED_ENV, SSH_AUTH_SOCK=MUNIN_ENV["SSH_AUTH_SOCK"]),
                    dict(MUNIN_BOOTED_ENV, LD_PRELOAD="/x.so"),
                    dict(MUNIN_BOOTED_ENV, PATH="/tmp:" + MUNIN_ENV["PATH"])):
            with self.subTest(env=sorted(set(env.items()) ^ set(MUNIN_BOOTED_ENV.items()))):
                self.admit(hooks=dict(x86.expected_hooks("x86-munin"), environment=env))
                self.assertEqual(x86.state()["x86-munin"][0], "held")
                self.assertEqual(x86.gate_faults(dict(GATE_FACTS(), manager_env=env), GATE_ARGV(), "x86-munin"),
                                 ["manager_env"])

    def test_saga_passes_with_its_map_and_fails_without(self):
        self.assertEqual(x86.manager_env("x86-saga"), SAGA_ENV)
        self.assertEqual(x86.expected_hooks("x86-saga")["environment"], SAGA_ENV)
        status, _, _, found = self.admit_saga(SAGA_ENV)
        self.assertEqual((status, found["hooks"]), ("ready", True))
        self.assertEqual(x86.gate_faults(dict(GATE_FACTS(), manager_env=SAGA_ENV), GATE_ARGV(), "x86-saga"), [])
        with patch.dict(x86.MANAGER_ENV_DIFFERENCES, clear=True):
            self.assertNotEqual(x86.manager_env("x86-saga"), SAGA_ENV)
            status, _, _, found = self.admit_saga(SAGA_ENV)
            self.assertEqual((status, found["hooks"]), ("held", False))
            self.assertEqual(x86.gate_faults(dict(GATE_FACTS(), manager_env=SAGA_ENV), GATE_ARGV(), "x86-saga"),
                             ["manager_env"])
        # Munin's environment is not Saga's, and Saga's is not Munin's.
        self.assertEqual(self.admit_saga(MUNIN_ENV)[0], "held")
        self.assertEqual(x86.gate_faults(dict(GATE_FACTS(), manager_env=SAGA_ENV), GATE_ARGV(), "x86-munin"),
                         ["manager_env"])

    def test_gangleri_environment_is_exact_and_the_others_are_unchanged(self):
        self.assertEqual(x86.manager_env("x86-gangleri"), GANGLERI_ENV)
        self.assertEqual(x86.expected_hooks("x86-gangleri")["environment"], GANGLERI_ENV)

    def test_har_environment_is_exact(self):
        """The entry lives in x86_book (HOST_ENVIRONMENTS), which every x86 reader imports."""
        self.assertEqual(x86.manager_env("x86-har"), HAR_ENV)
        self.assertEqual(x86.expected_hooks("x86-har")["environment"], HAR_ENV)
        self.assertEqual(x86.gate_faults(dict(GATE_FACTS(), manager_env=HAR_ENV), GATE_ARGV(), "x86-har"), [])
        for env in (MUNIN_ENV, SAGA_ENV, dict(HAR_ENV, PATH=MUNIN_ENV["PATH"]),
                    dict(HAR_ENV, PATH="/tmp:" + HAR_ENV["PATH"]),
                    dict(HAR_ENV, XDG_DATA_DIRS=MUNIN_ENV["XDG_DATA_DIRS"]),
                    dict(HAR_ENV, SSH_AUTH_SOCK=MUNIN_ENV["SSH_AUTH_SOCK"])):
            with self.subTest(env=sorted(set(env.items()) ^ set(HAR_ENV.items()))):
                self.assertEqual(self.gate_env(env), ["manager_env"])

    def test_the_entries_obey_the_rules_of_x86s_own_map(self):
        want = {"x86-har": HAR_ENV, "x86-munin": MUNIN_BOOTED_ENV}
        self.assertEqual(set(x86_book.HOST_ENVIRONMENTS), set(want))
        for name, env in want.items():
            with self.subTest(name):
                self.assertNotIn(name, x86.MANAGER_ENV_DIFFERENCES)
                with patch.dict(x86.MANAGER_ENV_DIFFERENCES, {name: x86_book.HOST_ENVIRONMENTS[name]}):
                    x86.differences()               # Forbidden variables, a widened PATH: refused here.
                    self.assertEqual(x86.manager_env.real(name), env)

    def test_the_entries_move_no_other_host_and_not_the_role_fingerprint(self):
        plain = x86.manager_env.real
        for name in ("x86-saga", "x86-gangleri", "x86-thridi", "x86-jafnhar", "x86-other"):
            self.assertEqual(x86.manager_env(name), plain(name))
        before = x86.role_fingerprint()
        with patch.dict(x86_book.HOST_ENVIRONMENTS, clear=True):
            self.assertEqual(x86.role_fingerprint(), before)
            self.assertEqual(x86.manager_env("x86-har"), MUNIN_ENV)
            self.assertEqual(self.gate_env(HAR_ENV), ["manager_env"])

    def test_har_is_refused_by_x86_alone(self):
        with patch.object(x86, "manager_env", x86.manager_env.real):
            self.assertEqual(self.gate_env(HAR_ENV), ["manager_env"])

    def test_packing_the_environments_twice_wraps_once(self):
        wrapped = x86.manager_env
        x86_book.pack_environments()
        self.assertIs(x86.manager_env, wrapped)

    def gate_env(self, env):
        return x86.gate_faults(dict(GATE_FACTS(), manager_env=env), GATE_ARGV(), "x86-har")

    def test_thridi_only_lacks_desktop_variables(self):
        gone = {"GSM_SKIP_SSH_AGENT_WORKAROUND", "GTK_MODULES", "QT_ACCESSIBILITY", "SSH_AUTH_SOCK"}
        self.assertEqual(x86.manager_env("x86-thridi"),
                         {k: v for k, v in x86.MANAGER_ENV.items() if k not in gone})
        self.assertEqual(x86.manager_env("x86-saga"), SAGA_ENV)
        self.assertEqual(x86.manager_env("x86-munin"), MUNIN_BOOTED_ENV)
        self.assertEqual(x86.gate_faults(dict(GATE_FACTS(), manager_env=GANGLERI_ENV), GATE_ARGV(),
                                         "x86-gangleri"), [])
        for env in (MUNIN_ENV, SAGA_ENV, dict(GANGLERI_ENV, PATH=MUNIN_ENV["PATH"]),
                    dict(GANGLERI_ENV, PATH="/tmp:" + GANGLERI_ENV["PATH"]),
                    dict(GANGLERI_ENV, XDG_DATA_DIRS=MUNIN_ENV["XDG_DATA_DIRS"]),
                    dict(GANGLERI_ENV, SSH_AUTH_SOCK=MUNIN_ENV["SSH_AUTH_SOCK"])):
            with self.subTest(env=sorted(set(env.items()) ^ set(GANGLERI_ENV.items()))):
                self.assertEqual(x86.gate_faults(dict(GATE_FACTS(), manager_env=env), GATE_ARGV(),
                                                 "x86-gangleri"), ["manager_env"])
        self.assertEqual(x86.gate_faults(dict(GATE_FACTS(), manager_env=GANGLERI_ENV), GATE_ARGV(), "x86-saga"),
                         ["manager_env"])

    def test_path_and_replaces_are_refused_when_they_widen(self):
        base = MUNIN_ENV["PATH"].split(":")
        bad = dict(
            new_dir=self.entry(path=MUNIN_ENV["PATH"] + ":/tmp"),
            new_dir_first=self.entry(path="/opt/x:" + MUNIN_ENV["PATH"]),
            reordered=self.entry(path=":".join([base[1], base[0]] + base[2:])),
            relative=self.entry(path="/usr/bin:bin"),
            dot=self.entry(path="/usr/bin:."),
            empty=self.entry(path=""),
            empty_entry=self.entry(path="/usr/bin::/bin"),
            traversal=self.entry(path="/usr/bin/../../tmp"),
            extra_copy=self.entry(path=MUNIN_ENV["PATH"] + ":/usr/bin"),
            not_text=self.entry(path=["/usr/bin"]),
            replace_path=self.entry(replaces={"PATH": "/usr/bin"}),
            replace_home=self.entry(replaces={"HOME": "/x"}),
            replace_preload=self.entry(replaces={"LD_PRELOAD": "/x.so"}),
            replace_module=self.entry(replaces={"GTK_MODULES": "x"}),
            replace_not_in_base=self.entry(replaces={"FOO": "1"}),
            replace_not_text=self.entry(replaces={"XDG_DATA_DIRS": 1}),
            replace_and_add=self.entry(adds={"FOO": "1"}, replaces={"FOO": "2"}),
            replace_and_omit=self.entry(omits=("XDG_DATA_DIRS",), replaces={"XDG_DATA_DIRS": "/usr/share/"}),
            replaces_list=self.entry(replaces=[("XDG_DATA_DIRS", "/usr/share/")]),
            replaces_empty_list=self.entry(replaces=[]), replaces_none=self.entry(replaces=None),
            unknown_key=self.entry(prepend="/x"))
        for label, entry in bad.items():
            with self.subTest(label), patch.dict(x86.MANAGER_ENV_DIFFERENCES, {"x86-munin": entry}):
                for load in (x86.differences, lambda: x86.manager_env("x86-saga"), x86.role_fingerprint):
                    self.assertRaises(ValueError, load)
        for label, entry in dict(narrow=self.entry(path="/usr/bin:/bin"), same=self.entry(path=MUNIN_ENV["PATH"]),
                                 xdg=self.entry(replaces={"XDG_DATA_DIRS": "/usr/share/"})).items():
            with self.subTest(label), patch.dict(x86.MANAGER_ENV_DIFFERENCES, {"x86-munin": entry}):
                self.assertEqual(x86.manager_env("x86-munin")["PATH" if "path" in entry else "XDG_DATA_DIRS"],
                                 entry.get("path") or "/usr/share/")

    def test_a_relative_entry_is_refused_even_if_the_baseline_had_one(self):
        with patch.dict(x86.MANAGER_ENV, PATH="/usr/bin:bin"), \
                patch.dict(x86.MANAGER_ENV_DIFFERENCES, {"x86-munin": self.entry()}, clear=True):
            self.assertEqual(x86.differences(), {"x86-munin": self.entry()})
            x86.MANAGER_ENV_DIFFERENCES["x86-munin"] = self.entry(path="/usr/bin:bin")
            self.assertRaises(ValueError, x86.differences)

    def test_path_and_replaces_change_the_role_fingerprint(self):
        before = x86.role_fingerprint()
        for entry in (self.entry(path="/usr/bin:/bin"), self.entry(replaces={"XDG_DATA_DIRS": "/usr/share/"})):
            with patch.dict(x86.MANAGER_ENV_DIFFERENCES, {"x86-munin": entry}):
                self.assertNotEqual(x86.role_fingerprint(), before)
        gangleri = dict(x86.MANAGER_ENV_DIFFERENCES["x86-gangleri"])
        for key, value in (("path", "/usr/bin"), ("replaces", {"XDG_DATA_DIRS": "/usr/share/"})):
            with patch.dict(x86.MANAGER_ENV_DIFFERENCES, {"x86-gangleri": dict(gangleri, **{key: value})}):
                self.assertNotEqual(x86.role_fingerprint(), before)

    def test_saga_with_any_further_difference_is_held(self):
        for env in (dict(SAGA_ENV, LD_PRELOAD="/x.so"), dict(SAGA_ENV, SSH_AUTH_SOCK=MUNIN_ENV["SSH_AUTH_SOCK"]),
                    dict(SAGA_ENV, QTWEBENGINE_DICTIONARIES_PATH="/tmp/x"),
                    dict(SAGA_ENV, PATH="/tmp:" + SAGA_ENV["PATH"]),
                    {k: v for k, v in SAGA_ENV.items() if k != "QTWEBENGINE_DICTIONARIES_PATH"}):
            with self.subTest(env=sorted(set(env.items()) ^ set(SAGA_ENV.items()))):
                self.assertEqual(self.admit_saga(env)[0], "held")

    def entry(self, **changes):
        entry = dict(adds={}, omits=(), reason="reviewed")
        entry.update(changes)
        return entry

    def test_a_forbidden_variable_in_the_map_is_refused(self):
        for var in ("PATH", "HOME", "SHELL", "USER", "LOGNAME", "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS",
                    "LD_PRELOAD", "LD_LIBRARY_PATH", "LD_AUDIT", "PYTHONPATH", "PYTHONSTARTUP", "GCONV_PATH",
                    "MY_PRELOAD", "GLIBC_TUNABLES", "GI_TYPELIB_PATH", "QT_PLUGIN_PATH", "GTK_PATH"):
            for entry in (self.entry(adds={var: "/x"}),
                          *((self.entry(omits=(var,)),) if var in x86.MANAGER_ENV else ())):
                with self.subTest(var=var, entry=entry), \
                        patch.dict(x86.MANAGER_ENV_DIFFERENCES, {"x86-munin": entry}):
                    for load in (x86.differences, lambda: x86.manager_env("x86-saga"),
                                 lambda: x86.expected_hooks("x86-munin"), x86.role_fingerprint):
                        self.assertRaises(ValueError, load)
        row = self.admit()
        with patch.dict(x86.MANAGER_ENV_DIFFERENCES, {"x86-munin": self.entry(adds={"LD_PRELOAD": "/x.so"})}):
            self.assertRaises(ValueError, x86.activate)
            # Admission refuses outright: no host of any name is checked against a refused map.
            self.assertRaises(ValueError, x86.checks, {"name": "x86-munin", "slots": 4, "user": "op"},
                              row, {}, {}, time.time())
            self.assertRaises(ValueError, x86.state)

    def test_the_map_holds_only_exact_reviewed_differences(self):
        bad = dict(module=self.entry(adds={"GTK3_MODULES": "x"}), gio=self.entry(adds={"GIO_EXTRA_MODULES": "/x"}),
                   wildcard=self.entry(adds={"QT_*": "1"}), lower=self.entry(adds={"qt": "1"}),
                   replaces=self.entry(adds={"LANG": "C"}), absent=self.entry(omits=("NOT_THERE",)),
                   repeated=self.entry(omits=("GTK_MODULES", "GTK_MODULES")), value=self.entry(adds={"FOO": 1}),
                   reason=self.entry(reason=" "), keys=dict(adds={}, omits=()),
                   omits_list=self.entry(omits=["GTK_MODULES"]))
        for label, entry in bad.items():
            with self.subTest(label), patch.dict(x86.MANAGER_ENV_DIFFERENCES, {"x86-munin": entry}):
                self.assertRaises(ValueError, x86.differences)
        with patch.dict(x86.MANAGER_ENV_DIFFERENCES, {"saga": self.entry()}):
            self.assertRaises(ValueError, x86.differences)
        with patch.dict(x86.MANAGER_ENV_DIFFERENCES, {"x86-munin": self.entry(omits=("GTK_MODULES",))}):
            self.assertNotIn("GTK_MODULES", x86.manager_env("x86-munin"))   # Omitting a module list narrows.

    def test_a_map_change_changes_the_role_fingerprint(self):
        before = x86.role_fingerprint()
        with patch.dict(x86.MANAGER_ENV_DIFFERENCES, {"x86-munin": self.entry(adds={"FOO": "1"})}):
            self.assertNotEqual(x86.role_fingerprint(), before)
        with patch.dict(x86.MANAGER_ENV, LANG="C"):
            self.assertNotEqual(x86.role_fingerprint(), before)
        self.assertEqual(x86.role_fingerprint(), before)


class Records(Pool):
    def test_records_are_private_and_pinned(self):
        file = self.pool / "x86" / "hosts" / "x86-munin.json"
        self.assertEqual(file.stat().st_mode & 0o777, 0o600)
        self.assertEqual([r["name"] for r in x86_hosts.records()], ["x86-munin", "x86-saga"])
        self.assertEqual(self.munin["ssh"], "<pinned>")
        os.chmod(file, 0o644)
        with self.assertRaises(ValueError):
            x86_hosts.records()

    def test_existing_pin_is_never_replaced(self):
        with self.assertRaises(ValueError):
            x86_hosts.add("x86-munin", "munin.internal", "op", "/k", 4, True, key=key())
        changed = x86_hosts.update("x86-munin", slots=2, enable=False)
        self.assertEqual((changed["slots"], changed["enabled"]), (2, False))
        rec = {r["name"]: r for r in x86_hosts.records()}["x86-munin"]
        self.assertEqual(rec["host"], "munin.internal")

    def test_tampered_record_is_refused(self):
        file = self.pool / "x86" / "hosts" / "x86-munin.json"
        rec = json.loads(file.read_text())
        rec["ssh"] = key()
        file.write_text(json.dumps(rec))
        with self.assertRaisesRegex(ValueError, "Pinned public key changed"):
            x86_hosts.records()

    def test_pin_from_trusted_known_hosts_only(self):
        known = self.pool / "known_hosts"
        trusted = key()
        known.write_text(f"other.internal {key()}\nnew.internal {trusted}\n"
                         f"new.internal ssh-rsa AAAAB3NzaC1yc2E=\n")
        rec = x86_hosts.add("x86-new", "new.internal", "op", "/k", 2, True, known_hosts=known)
        self.assertEqual(rec["digest"], x86_hosts.fingerprint(trusted))
        with self.assertRaisesRegex(ValueError, "found 0"):
            x86_hosts.add("x86-absent", "absent.internal", "op", "/k", 2, True, known_hosts=known)
        known.write_text(f"two.internal {key()}\ntwo.internal {key()}\n")
        with self.assertRaisesRegex(ValueError, "found 2"):
            x86_hosts.add("x86-two", "two.internal", "op", "/k", 2, True, known_hosts=known)
        known.write_text(f"@revoked bad.internal {key()}\n")
        with self.assertRaises(ValueError):
            x86_hosts.add("x86-bad", "bad.internal", "op", "/k", 2, True, known_hosts=known)

    def test_ssh_route_is_strictly_pinned(self):
        rec = {r["name"]: r for r in x86_hosts.records()}["x86-munin"]
        argv = x86_hosts.command(rec, self.pool)
        for option in ("-oStrictHostKeyChecking=yes", "-oUpdateHostKeys=no", "-oBatchMode=yes",
                       "-oHostKeyAlias=x86-munin", "-oGlobalKnownHostsFile=/dev/null"):
            self.assertIn(option, argv)
        self.assertNotIn("-oStrictHostKeyChecking=no", argv)
        self.assertEqual(argv[-1], "op@munin.internal")
        pin = (self.pool / "x86-munin.pin").read_text().split()
        self.assertEqual(pin[0], "x86-munin")

    def test_pin_file_is_replaced_atomically_and_only_on_change(self):
        rec = dict(self.munin)
        where = self.pool / "pins"
        where.mkdir()
        path = x86_hosts.pin_file(rec, where)
        first = path.stat().st_ino
        self.assertEqual(path.read_text(), rec["name"] + " " + rec["ssh"] + "\n")
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        with patch.object(x86_hosts.os, "replace", side_effect=AssertionError("rewrote")):
            self.assertEqual(x86_hosts.pin_file(rec, where), path)  # Unchanged: never rewritten.
        rec["ssh"] = key()
        x86_hosts.pin_file(rec, where)
        self.assertNotEqual(path.stat().st_ino, first)  # A new file renamed over, never truncated.
        self.assertEqual(path.read_text(), rec["name"] + " " + rec["ssh"] + "\n")
        self.assertEqual(sorted(p.name for p in where.iterdir()), [path.name])

    def test_example_template_parses(self):
        example = json.loads((HERE / "x86-hosts.example").read_text())
        names = {rec["name"]: rec for rec in example["hosts"]}
        self.assertFalse(names["x86-saga"]["enabled"])
        self.assertTrue(names["x86-munin"]["enabled"])
        self.assertEqual(names["x86-munin"]["slots"], 4)


class SagaStaysDisabled(Pool):
    def test_disabled_record_is_never_scheduled(self):
        self.admit("x86-saga")
        self.admit("x86-munin")
        members = x86.state()
        self.assertEqual(members["x86-saga"][0], "disabled")
        self.assertEqual(members["x86-munin"][0], "ready")
        self.assertEqual(list(x86_hosts.inventory()["_meta"]["hostvars"]), ["x86-munin"])
        self.assertNotIn("x86-saga", (self.pool / "x86" / "known_hosts").read_text())
        saga = {r["name"]: r for r in x86_hosts.records()}["x86-saga"]
        with self.assertRaises(ValueError):
            x86.probe(saga)
        summary = Campaign.run_fake(self)
        self.assertEqual(set(summary["hosts"]), {"x86-munin"})
        self.assertEqual(x86.status()["disabled"], 1)


class Refresh(Pool):
    """The scheduled refresh probes enabled hosts only and keeps the last evidence on failure."""

    def recorder(self, outcome=None):
        calls = []

        def fake(rec, keep_evidence=False):
            calls.append(rec["name"])
            return outcome or dict(boot="boot-1")
        return calls, fake

    def test_disabled_host_is_never_contacted(self):
        calls, fake = self.recorder()
        ssh = []
        with patch.object(x86, "remote", side_effect=lambda rec, *a, **k: ssh.append(rec["name"]) or (1, b"")):
            result = x86.refresh(probe_fn=fake)
            x86.refresh()  # The real probe path, with SSH recorded rather than run.
        self.assertEqual(calls, ["x86-munin"])
        self.assertEqual(set(ssh), {"x86-munin"})
        self.assertEqual(result, dict(probed={"x86-munin": "probed"}, failed=0))
        self.assertFalse((self.pool / "x86" / "snapshots" / "x86-saga.json").exists())

    def test_skips_cleanly_while_another_x86_job_holds_the_lock(self):
        calls, fake = self.recorder()
        with x86.exclusive():
            # flock is per open file description, so a second open in this process conflicts.
            outcome = x86.refresh(probe_fn=fake)
        self.assertEqual(calls, [])
        self.assertIn("skipped", outcome)
        self.assertEqual(outcome["probed"], {})
        self.assertFalse(outcome.get("failed"))

    def test_failed_probe_keeps_last_good_snapshot(self):
        good = self.admit()
        with patch.object(x86, "remote", return_value=(255, b"")):
            result = x86.refresh()
        self.assertEqual(result["probed"], {"x86-munin": "failed"})
        self.assertEqual(result["failed"], 1)
        kept = x86.read(x86.base() / "snapshots" / "x86-munin.json")
        self.assertEqual(kept["boot"], good["boot"])
        self.assertNotIn("error", kept)
        history = (x86.base() / "history" / "x86-munin.jsonl").read_text().splitlines()
        self.assertEqual(json.loads(history[-1])["error"], "probe failed")

    def test_manual_probe_still_records_the_failure(self):
        self.admit()
        with patch.object(x86, "remote", return_value=(255, b"")):
            x86.probe(x86_hosts.enabled()[0])
        self.assertEqual(x86.read(x86.base() / "snapshots" / "x86-munin.json")["error"], "probe failed")

    def test_exception_names_only_its_class_and_run_continues(self):
        self.admit()
        extra = x86_hosts.add("x86-extra", "secret-host.internal", "op", "/home/op/.ssh/id_ed25519",
                              2, True, key=key())

        def fake(rec, keep_evidence=False):
            if rec["name"] == "x86-extra":
                raise OSError("connect to secret-host.internal 10.1.2.3 failed")
            return dict(boot="b")
        err = io.StringIO()
        with patch("sys.stderr", err):
            result = x86.refresh(probe_fn=fake)
        self.assertEqual(result["probed"], {"x86-extra": "failed", "x86-munin": "probed"})
        self.assertEqual(err.getvalue().strip(), "x86 refresh: x86-extra: OSError")
        self.assertNotIn("secret-host", json.dumps(result) + err.getvalue())

    def test_runtime_is_bounded(self):
        x86_hosts.add("x86-extra", "extra.internal", "op", "/home/op/.ssh/id_ed25519", 2, True, key=key())
        late = x86.REFRESH_SECONDS + 1
        clock = iter([0, 0, late, late])
        calls, fake = self.recorder()
        result = x86.refresh(now=lambda: next(clock), probe_fn=fake)
        self.assertEqual(calls, ["x86-extra"])
        self.assertEqual(result["probed"], {"x86-extra": "probed", "x86-munin": "deferred"})
        self.assertEqual(result["failed"], 1)

    def test_cli_exit_status_and_output(self):
        out = io.StringIO()
        with patch.object(x86, "remote", return_value=(255, b"")), patch("sys.stdout", out):
            with self.assertRaises(SystemExit) as caught:
                x86.main(["refresh"])
        self.assertEqual(caught.exception.code, 1)
        self.assertNotIn("munin.internal", out.getvalue())
        with x86.exclusive(), patch("sys.stdout", io.StringIO()):
            x86.main(["refresh"])  # A skip exits 0.

    def test_unit_templates_fit_the_stale_limit(self):
        timer = (HERE / "x86-refresh.timer").read_text()
        unit = (HERE / "x86-refresh.service.in").read_text()
        self.assertIn("OnUnitActiveSec=5min", timer)
        self.assertIn("RandomizedDelaySec=45", timer)
        self.assertIn("provision/x86_lane.py refresh", unit)
        self.assertIn("Type=oneshot", unit)
        timeout = int(re.search(r"TimeoutStartSec=(\d+)", unit)[1])
        self.assertGreater(timeout, x86.REFRESH_SECONDS + 40)
        self.assertLess(300 + 45 + timeout, x86.FRESH_SECONDS)


class Admission(Pool):
    def test_passing_host_is_ready_and_pi_checks_are_not_applicable(self):
        self.admit()
        status, _, _, found = x86.state()["x86-munin"]
        self.assertEqual(status, "ready")
        for name in ("power", "gpio", "led", "sd_card"):
            self.assertEqual(found[name], "n/a")
            self.assertIsNot(found[name], True)
        summary = x86.status()
        self.assertEqual((summary["ready"], summary["slots_ready"]), (1, 4))
        self.assertEqual(summary["hosts"]["x86-munin"]["not_applicable"],
                         ["gpio", "led", "power", "sd_card"])

    def test_an_x86_package_temperature_under_90_admits(self):
        self.admit(temp="86000")
        status, _, _, found = x86.state()["x86-munin"]
        self.assertEqual((status, found["temperature"]), ("ready", True))
        self.admit(temp="90000")
        self.assertEqual(x86.state()["x86-munin"][3]["temperature"], False)

    def test_host_without_sensor_still_admits(self):
        self.admit(temp="")
        status, _, _, found = x86.state()["x86-munin"]
        self.assertEqual((status, found["temperature"]), ("ready", "n/a"))

    def test_each_requirement_holds_the_host(self):
        cases = dict(arch=dict(arch="aarch64"), clock=dict(synced="no"), busy=dict(running=1),
                     link=dict(speed="10"), carrier=dict(carrier="0"), operstate=dict(operstate="down"),
                     memory=dict(available=(4 << 20) + 100), temperature=dict(temp="90000"),
                     slots=dict(running=5), cores=dict(cpus=6), manager=dict(manager="offline"),
                     cgroup=dict(delegated=["pids"]), garbage=dict(speed="fast"),
                     yama_off=dict(yama="0"), yama_missing=dict(yama=""))
        for label, change in cases.items():
            with self.subTest(label):
                self.admit(**change)
                self.assertEqual(x86.state()["x86-munin"][0], "held")
        # A stale installed role is a pending host, not a held one.
        self.admit(code="0" * 64)
        self.assertEqual(x86.state()["x86-munin"][0], "pending")

    def test_receipt_for_another_slot_cap_is_pending(self):
        self.admit()
        x86_hosts.update("x86-munin", slots=2)
        self.assertEqual(x86.state()["x86-munin"][0], "pending")

    def test_role_boot_and_freshness(self):
        self.admit()
        x86.atomic(x86.base() / "managed" / "x86-munin.json", json.dumps(dict(
            boot="older-boot", role=x86.role_fingerprint(), smoke=dict(conditions=4))))
        self.assertEqual(x86.state()["x86-munin"][0], "pending")
        self.admit()
        x86.atomic(x86.base() / "release", json.dumps(dict(role="0" * 64)))
        self.assertEqual(x86.state()["x86-munin"][0], "pending")
        self.assertFalse(x86.status()["released_role"])
        self.admit(now=time.time() - 5000)
        self.assertEqual(x86.state()["x86-munin"][0], "stale")
        (x86.base() / "snapshots" / "x86-munin.json").unlink()
        self.assertEqual(x86.state()["x86-munin"][0], "offline")

    def test_swap_is_recorded_not_admitted_on(self):
        self.admit(swap=1 << 20)
        self.assertEqual(x86.state()["x86-munin"][0], "ready")


class PiOnlyIssues(Pool):
    """Issues 5 and 6 select from manage.state(), which only reads Pi enrollment records."""

    def setUp(self):
        super().setUp()
        self.admit()
        self.assertEqual(x86.state()["x86-munin"][0], "ready")

    def test_manage_state_never_contains_x86(self):
        self.assertEqual(manage.state(), {})
        self.assertEqual(manage.status()["enrolled"], 0)

    def test_issue_6_never_selects_x86(self):
        pis = {f"gb-{i:012x}": ("ready", {}) for i in range(2)}
        members = {**manage.state(), **pis}
        chosen = []

        def audit(names):
            chosen.extend(names)
            raise RuntimeError("stop after selection")
        with patch.object(matrix_job, "references", return_value={}), \
                self.assertRaises(RuntimeError):
            matrix_job.submit(members, audit, "t6")
        self.assertEqual(sorted(chosen), sorted(pis))
        self.assertFalse(any(name.startswith("x86") for name in chosen))

    def test_issue_6_waits_when_only_x86_is_ready(self):
        with patch.object(matrix_job, "fingerprint", return_value="v1"):
            key = spool.enqueue("policy", 6)["id"]
            spool.consume("policy", manage.state(), None, self.fail)
        self.assertEqual(spool.report(key)["status"], "queued")

    def test_issue_5_waits_when_only_x86_is_ready(self):
        with patch.object(kg7hf, "fingerprint", return_value="v1"):
            key = spool.enqueue("policy", 5)["id"]
            spool.consume("policy", manage.state(), None, self.fail)
        self.assertEqual(spool.report(key)["status"], "queued")

    def test_play_refuses_an_x86_label(self):
        with self.assertRaisesRegex(ValueError, "enrolled"):
            manage.play("general", ["x86-munin"], self.pool)

    def test_issue_5_never_selects_x86(self):
        pis = {f"gb-{i:012x}": ("ready", {}) for i in range(8)}
        self.assertEqual(x86.state()["x86-munin"][0], "ready")
        bundle = self.pool / "bundle.zip"
        bundle.write_bytes(b"x")
        picked = []

        def phase(root, label, assignments, *rest):
            picked.extend(assignments)
            raise RuntimeError("stop after selection")
        with patch.object(manage, "state", return_value=pis), \
                patch.object(kg7hf, "packet"), \
                patch.object(kg7hf, "artifact", return_value=("s", bundle)), \
                patch.object(kg7hf, "digest", return_value=kg7hf.BUNDLE_SHA), \
                patch.object(kg7hf.zipfile, "ZipFile"), \
                patch.object(kg7hf, "phase", phase), \
                patch("subprocess.check_output", return_value="rev"), \
                self.assertRaisesRegex(RuntimeError, "stop after selection"):
            kg7hf.submit(manage.state(), None, "t5")
        self.assertEqual(picked, ["gb-000000000000"])
        self.assertFalse(any(name.startswith("x86") for name in picked))


class MainRoutesNeverSelectX86(Pool):
    """The general runner, soaks and power tolerance select from manage.state(), never x86."""

    def setUp(self):
        super().setUp()
        self.admit()
        self.assertEqual(x86.state()["x86-munin"][0], "ready")
        bundle = self.pool / "bundle.zip"
        with zipfile.ZipFile(bundle, "w") as z:
            z.writestr("build/m110_tx", staged_job.BINARY)
            z.writestr("verify_task.py", "raise SystemExit(0)\n")
            z.writestr("conformance/run_line.py", "print('ok')\n")
        spec = staged_job.issue1_shaped()
        spec["tasks"] = spec["tasks"][:8]  # Enough for a wave of four: it would reach any ready host.
        spec["commands"] = {g: spec["commands"][g] for g in ("smoke", "zero")}
        spec["bundle"]["sha256"] = general_job.digest(bundle)
        raw = staged_job.dump(spec)
        folder = self.pool / "workloads" / staged_job.NAME
        folder.mkdir(parents=True)
        (folder / "job.yaml").write_bytes(raw)
        self.pin = hashlib.sha256(raw).hexdigest()
        stage = self.pool / "stage"
        stage.mkdir()
        for override in (patch.object(general_job, "POOL", self.pool),
                         patch.object(general_job, "WORKLOADS", self.pool / "workloads"),
                         patch.object(general_job, "STORE", self.pool / "store"),
                         patch.object(general_job, "REGISTRY", {staged_job.NAME: self.pin}),
                         patch.object(general_job, "STAGE", stage),
                         patch.object(general_job, "sandbox", return_value=0),
                patch.object(general_job, "preflight"),
                         patch.object(tolerance, "POOL", self.pool),
                         patch.object(manage, "play", self.fake_play),
                         patch("subprocess.check_output", return_value="rev")):
            override.start()
            self.addCleanup(override.stop)
        general_job.stage(staged_job.NAME, bundle)
        self.plays, self.audited = [], []
        # Two Pis: a request runs with both, and one Pi alone is below the dispatch floor, so an
        # x86 row that leaked into the selection would be dispatched or would unblock a wait.
        self.pis = {f"gb-{i:012x}": ("ready", dict(boot=f"boot-{i}", available=800000)) for i in range(2)}
        self.one = dict(list(self.pis.items())[:1])

    fake_play = staged_job.Waves.fake_play

    def audit(self, names):
        self.audited.extend(names)
        return self.pool, sorted(names)

    def consume(self, state):
        spool.consume("policy", state, self.audit, None)

    def dispatched(self):
        return {name for names in self.plays for name in names} | set(self.audited)

    def run_until(self, key, state):
        for _ in range(12):
            self.consume(state)
            if spool.get(key)["status"] == "completed":
                return
        self.fail(spool.report(key))

    def approve_soak(self):
        (self.pool / "soaks.json").write_text(json.dumps(dict(soaks=[dict(
            workload=staged_job.NAME, manifest=self.pin, priority=1, issue=1,
            stop=dict(passes=1))])))

    def test_general_runner_waits_when_only_x86_is_ready(self):
        key = spool.enqueue("policy", workload=staged_job.NAME)["id"]
        self.consume(manage.state())
        self.consume({**manage.state(), **self.one})
        self.assertEqual(spool.report(key)["status"], "queued")
        self.assertEqual(self.dispatched(), set())

    def test_general_runner_never_selects_x86(self):
        key = spool.enqueue("policy", workload=staged_job.NAME)["id"]
        self.run_until(key, {**manage.state(), **self.pis})
        self.assertTrue(self.dispatched())
        self.assertLessEqual(self.dispatched(), set(self.pis))

    def test_general_submit_alone_never_selects_x86(self):
        chosen = []

        def audit(names):
            chosen.extend(names)
            raise RuntimeError("stop after selection")
        with self.assertRaises(RuntimeError), patch.object(general_job, "preflight"):
            general_job.submit({**manage.state(), **self.pis}, audit, "direct", name=staged_job.NAME)
        self.assertTrue(chosen)
        self.assertLessEqual(set(chosen), set(self.pis))

    def test_soak_waits_when_only_x86_is_ready(self):
        primary = spool.enqueue("policy", workload=staged_job.NAME)["id"]
        self.run_until(primary, self.pis)
        self.plays, self.audited = [], []
        self.approve_soak()
        self.consume(manage.state())
        self.consume({**manage.state(), **self.one})
        soak = spool.next_job()
        self.assertTrue(soak and soak["soak"])
        self.assertEqual(soak["status"], "queued")
        self.assertEqual(self.dispatched(), set())

    def test_soak_never_selects_x86(self):
        primary = spool.enqueue("policy", workload=staged_job.NAME)["id"]
        self.run_until(primary, self.pis)
        self.plays, self.audited = [], []
        self.approve_soak()
        state = {**manage.state(), **self.pis}
        self.consume(state)
        soak = spool.next_job()
        self.assertTrue(soak and soak["soak"])
        self.run_until(soak["id"], state)
        self.assertTrue(self.dispatched())
        self.assertLessEqual(self.dispatched(), set(self.pis))

    def test_power_tolerance_never_applies_to_x86(self):
        folder = self.pool / "power-tolerate"
        folder.mkdir()
        pi = next(iter(self.pis))
        for name in ("x86-munin", "x86-saga", pi):
            (folder / name).touch()
        history = dict(flags="throttled=0x50000", power=dict(lost=None, restored=None))
        self.assertTrue(tolerance.tolerated(pi))
        self.assertTrue(tolerance.admit(pi, history))
        self.assertEqual(tolerance.marked(), frozenset({pi}))
        for name in ("x86-munin", "x86-saga"):
            with self.subTest(name):
                self.assertFalse(tolerance.tolerated(name))
                self.assertFalse(tolerance.admit(name, history))
                self.assertFalse(tolerance.by_tolerance(name, history))
        tolerance.note({"x86-munin": ("ready", history)}, "dispatch")
        self.assertFalse((self.pool / "power-tolerate-events").exists())
        self.assertNotIn("x86-munin", manage.state())


class Campaign(Pool):
    def fake_host(self, conflict=False, fail_first=False):
        lock = threading.Lock()
        self.active, self.peak, self.calls = 0, 0, []

        def run(rec, argv, timeout, token=None):
            mid, start, count, slots = argv[-4], int(argv[-3]), int(argv[-2]), int(argv[-1])
            self.assertEqual(argv[:len(x86.UNIT)], list(x86.UNIT))
            self.assertIn("-pCPUQuota=100%", argv)
            self.assertIn("-pMemoryMax=512M", argv)
            with lock:
                self.calls.append(start)
                self.active += 1
                self.peak = max(self.peak, self.active)
                first = self.calls.count(start) == 1
            time.sleep(0.002)
            spec = x86.spec_for(platform.python_version())
            lines = []
            for i in range(start, start + count):
                task = spec["tasks"][i]
                errors = x86.pilot.simulate(task) + (1 if conflict and not first and i == 1 else 0)
                sample = dict(utc=time.time(), temp=45000, available=20 << 20, load=0.1)
                lines.append(json.dumps(dict(
                    manifest=mid, task=task, errors=errors, host="munin", boot="boot-1",
                    seconds=0.1, before=sample, after=sample, slot=start // count % slots,
                    rss_KiB=20000, cpu=0, hw_class="x86", arch="x86_64")))
            with lock:
                self.active -= 1
            if fail_first and first and start == 0:
                return 1, "\n".join(lines[:3]).encode()
            if conflict and first and start == 0:
                return 1, "\n".join(lines).encode()  # Published, then reported failed.
            return 0, "\n".join(lines).encode()
        return run

    def run_fake(self, **kw):
        self.admit()

        def expected(task):
            return round(task["bits"] * x86.pilot.expected(task))
        with patch.object(x86.pilot, "simulate", side_effect=expected):
            return x86.campaign(run=Campaign.fake_host(self, **kw), probe_fn=lambda rec: good_row())

    def test_synthetic_control_on_x86_slots(self):
        summary = self.run_fake()
        self.assertTrue(summary["verified"])
        self.assertEqual((summary["tasks"], summary["accepted"], summary["streams"]), (1024, 1024, 2048))
        self.assertEqual(summary["hosts"]["x86-munin"],
                         dict(hw_class="x86", arch="x86_64", tasks=1024, slots=4))
        self.assertLessEqual(self.peak, 4)
        root = Path((x86.base() / "latest-campaign").read_text())
        row = json.loads((root / "accepted" / "7.json").read_bytes())
        self.assertEqual((row["hw_class"], row["arch"]), ("x86", "x86_64"))
        self.assertTrue(root.is_relative_to(self.pool / "x86" / "jobs"))
        self.assertFalse((self.pool / "jobs").exists())

    def test_failed_slice_is_retried(self):
        summary = self.run_fake(fail_first=True)
        self.assertEqual(summary["unsuccessful_batches"], 1)
        self.assertEqual(self.calls.count(0), 2)

    def test_conflicting_retry_fails_the_campaign(self):
        self.admit()
        with patch.object(x86.pilot, "simulate",
                          side_effect=lambda t: round(t["bits"] * x86.pilot.expected(t))):
            run = self.fake_host(conflict=True)
            with self.assertRaisesRegex(ValueError, "conflicting retry"):
                x86.campaign(run=run, probe_fn=lambda rec: good_row())

    def test_no_admitted_host(self):
        with self.assertRaisesRegex(ValueError, "No admitted x86 host"):
            x86.campaign(run=self.fail, probe_fn=self.fail)

    def test_preflight_must_pass(self):
        self.admit()
        with self.assertRaisesRegex(ValueError, "Preflight failed"):
            x86.campaign(run=self.fail, probe_fn=lambda rec: good_row(synced="no"))

    def test_bad_row_is_rejected(self):
        spec = x86.spec_for("3.12.3")
        mid = x86.pilot.digest(x86.pilot.canonical(spec))
        task = spec["tasks"][1]
        sample = dict(utc=1.0, temp=None, available=20 << 20)
        row = dict(manifest=mid, task=task, errors=0, host="munin", boot="b", seconds=0.1,
                   before=sample, after=sample, slot=0, rss_KiB=1, cpu=0, hw_class="x86", arch="x86_64")
        worker = dict(host="munin", boot="b", slots=4)
        x86.check_row(row, task, mid, worker)
        for change in (dict(hw_class="pi4"), dict(arch="aarch64"), dict(slot=4), dict(boot="c"),
                       dict(rss_KiB=1 << 30), dict(after=dict(sample, temp=90000)),
                       dict(before=dict(sample, temp=95000))):
            with self.subTest(change), self.assertRaises(ValueError):
                x86.check_row(dict(row, **change), task, mid, worker)
        x86.check_row(dict(row, before=dict(sample, temp=86000), after=dict(sample, temp=89999)),
                      task, mid, worker)


class Apply(Pool):
    def test_unreleased_role_is_not_applied(self):
        self.assertEqual(x86.apply(), {"policy_update_required": True})

    def test_receipt_after_verified_smoke(self):
        x86.activate()
        row = good_row()
        x86.atomic(x86.base() / "snapshots" / "x86-munin.json", json.dumps(row))
        self.assertEqual(x86.state()["x86-munin"][0], "pending")
        slots = []

        def run(rec, argv, timeout=60, token=None):
            # The smoke is a gated slot from the controller, like every slot: four conditions.
            slots.append((argv, token))
            mid, start, count = argv[-4], int(argv[-3]), int(argv[-2])
            spec = x86.spec_for(row["python"])
            sample = dict(utc=time.time(), temp=None, available=20 << 20, load=0.1)
            lines = [json.dumps(dict(manifest=mid, task=t, errors=x86.pilot.simulate(t),
                                     host="munin", boot="boot-1", seconds=0.5, before=sample,
                                     after=sample, slot=0, rss_KiB=1, cpu=0, hw_class="x86",
                                     arch="x86_64")) for t in spec["tasks"][start:start + count]]
            return 0, ("\n".join(lines) + "\n").encode()
        with patch.object(x86, "play", side_effect=lambda names, folder, staged=(), caps=None: list(names)), \
                patch.object(x86, "probe", return_value=row), \
                patch.object(x86.pilot, "simulate", side_effect=lambda t: 0 if t["eb_n0_db"] is None else 7):
            self.assertEqual(x86.apply(run=run), dict(configured=1, failed=0))
        self.assertEqual(x86.state()["x86-munin"][0], "ready")
        (argv, token), = slots
        self.assertEqual(argv[-3:-1], ["0", "4"])
        self.assertIsNotNone(token)
        receipt = json.loads((x86.base() / "managed" / "x86-munin.json").read_text())
        self.assertTrue((Path(receipt["evidence"]) / "x86-munin.smoke").exists())

    def test_a_refused_smoke_writes_no_receipt_and_holds_the_host(self):
        x86.activate()
        row = good_row()
        x86.atomic(x86.base() / "snapshots" / "x86-munin.json", json.dumps(row))
        with patch.object(x86, "play", side_effect=lambda names, folder, staged=(), caps=None: list(names)), \
                patch.object(x86, "probe", return_value=row), patch("sys.stderr"):
            self.assertEqual(x86.apply(run=lambda rec, argv, timeout=60, token=None: (x86.GATED, b"[]")),
                             dict(configured=0, failed=1))
        self.assertFalse((x86.base() / "managed" / "x86-munin.json").exists())
        self.assertTrue(x86.fault_path("x86-munin").exists())


class HostSide(unittest.TestCase):
    def test_worker_and_probe_agree_with_controller(self):
        with tempfile.TemporaryDirectory() as folder:
            runner = Path(folder)
            for name in x86.CODE:
                shutil.copy(HERE / name, runner / Path(name).name)
            with patch.object(x86_probe, "RUNNER", runner):
                self.assertEqual(x86_probe.code(), x86.code_hash())
            module = importlib.util.spec_from_file_location("x86_worker_copy", runner / "x86_worker.py")
            worker = importlib.util.module_from_spec(module)
            module.loader.exec_module(worker)
            ours = x86.spec_for(platform.python_version())
            self.assertEqual(x86.pilot.canonical(worker.spec()), x86.pilot.canonical(ours))

    def test_probe_is_read_only_and_marks_pi_checks_not_applicable(self):
        row = x86_probe.probe()
        self.assertEqual(row["hw_class"], "x86")
        for name in ("power", "gpio", "led", "sd_card"):
            self.assertEqual(row[name], "n/a")
        for name in ("boot", "arch", "available", "speed", "temp", "running", "delegated", "code"):
            self.assertIn(name, row)
        self.assertIn("readable", row["scratch_kills"])          # What the launcher logged for scratch kills.
        self.assertIsInstance(row["scratch_kills"]["entries"], list)


class Status(Pool):
    def test_status_keeps_pi_fields_and_adds_x86(self):
        self.admit()
        with patch.object(manage, "status", return_value=dict(expected=80, ready=0)):
            result = fleet_status.status()
        self.assertEqual((result["expected"], result["ready"]), (80, 0))
        self.assertEqual(result["x86"]["ready"], 1)
        self.assertEqual(result["x86"]["hosts"]["x86-munin"]["state"], "ready")

    def test_status_against_manage_status(self):
        self.admit()
        pi = manage.status()
        result = fleet_status.status()
        self.assertNotIn("x86", pi)
        self.assertEqual({k: v for k, v in result.items() if k != "x86"}, pi)
        self.assertEqual((result["enrolled"], result["ready"], result["expected"]), (0, 0, 80))
        self.assertEqual(result["x86"]["ready"], 1)

    def test_bad_x86_record_never_hides_the_pi_report(self):
        (self.pool / "x86" / "hosts" / "x86-munin.json").write_text("{}")
        with patch.object(manage, "status", return_value=dict(expected=80)):
            result = fleet_status.status()
        self.assertEqual(result["expected"], 80)
        self.assertIn("error", result["x86"])

    def test_corrupt_x86_files_never_hide_the_pi_report(self):
        self.admit()
        for label, text in (("list", "[1]"), ("string", '"str"'), ("deep", "[" * 100000)):
            for target in ("snapshots/x86-munin.json", "release", "managed/x86-munin.json"):
                with self.subTest(label=label, target=target):
                    path = self.pool / "x86" / target
                    path.parent.mkdir(exist_ok=True)
                    path.write_text(text)
                    with patch.object(manage, "status", return_value=dict(expected=80)):
                        result = fleet_status.status()
                    self.assertEqual(result["expected"], 80)
                    self.assertIn("x86", result)
                    self.admit()


class SlotCap(unittest.TestCase):
    """x86_worker.claim() enforces the cap the role installed on the host."""

    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.dir = Path(scratch.name)
        self.cap = self.dir / "slots"
        for module_override in (patch.object(x86_worker, "RUNTIME", self.dir),
                                patch.object(x86_worker, "CAP_FILE", self.cap)):
            module_override.start()
            self.addCleanup(module_override.stop)
        self.handles = []
        self.addCleanup(lambda: [h.close() for h in self.handles])

    def claim(self, argument):
        index, handle = x86_worker.claim(argument)
        self.handles.append(handle)
        return index

    def test_cap_is_respected(self):
        self.cap.write_text("2\n")
        self.assertEqual([self.claim(2), self.claim(2)], [0, 1])
        with self.assertRaisesRegex(SystemExit, "busy"):
            self.claim(2)

    def test_larger_argument_is_refused_beyond_the_installed_cap(self):
        self.cap.write_text("2\n")
        self.assertEqual([self.claim(16), self.claim(16)], [0, 1])
        with self.assertRaisesRegex(SystemExit, "busy"):
            self.claim(16)
        self.assertFalse((self.dir / "greybeard-x86-slot-2.lock").exists())

    def test_smaller_argument_wins(self):
        self.cap.write_text("4\n")
        self.claim(1)
        with self.assertRaisesRegex(SystemExit, "busy"):
            self.claim(1)

    def test_missing_or_invalid_cap_file_refuses(self):
        with self.assertRaisesRegex(SystemExit, "No installed slot cap"):
            self.claim(4)
        for text in ("", "many", "0", "17"):
            with self.subTest(text):
                self.cap.write_text(text)
                with self.assertRaises(SystemExit):
                    self.claim(4)

    def test_lock_is_released_when_the_process_exits(self):
        self.cap.write_text("1\n")
        code = ("import sys; from pathlib import Path\n"
                f"sys.path[:0] = {[str(HERE), str(HERE.parent / 'cluster'), str(HERE.parent / 'reference')]!r}\n"
                "import x86_worker as w\n"
                f"w.RUNTIME = Path({str(self.dir)!r}); w.CAP_FILE = Path({str(self.cap)!r})\n"
                "held = w.claim(1); print('held', flush=True); sys.stdin.readline()\n")
        child = subprocess.Popen([sys.executable, "-I", "-B", "-c", code], stdin=subprocess.PIPE,
                                 stdout=subprocess.PIPE, text=True)
        self.addCleanup(child.stdout.close)
        try:
            self.assertEqual(child.stdout.readline().strip(), "held")
            with self.assertRaisesRegex(SystemExit, "busy"):
                self.claim(1)
        finally:
            child.communicate("\n", timeout=20)
        self.assertEqual(self.claim(1), 0)


class RoleAndControl(Pool):
    def test_role_installs_the_slot_cap_and_runs_no_slot(self):
        text = (HERE / "x86_role.yml").read_text()
        self.assertIn("dest: .local/lib/greybeard-x86/slots", text)
        self.assertIn('x86_caps | default({}))[inventory_hostname] | default(x86_slots)', text)
        self.assertNotIn("systemd-run", text)

    def test_smoke_unit_name_is_unique_per_run(self):
        units = []

        def run(rec, argv, timeout=60, token=None):
            units.append(next(a for a in argv if a.startswith("--unit="))[len("--unit="):])
            return 1, b""
        rec = {r["name"]: r for r in x86_hosts.records()}["x86-munin"]
        folder = self.pool / "job"
        folder.mkdir()
        for _ in range(2):
            self.assertIsNone(x86.smoke(rec, "d" * 64, "b00t1d00-x", folder, run))
        self.assertEqual(len(set(units)), 2)
        for unit in units:
            self.assertTrue(unit.startswith("greybeard-x86-slot-smoke-" + "d" * 12 + "-b00t1d00-"))

    def test_duplicate_host_or_key_is_refused_before_writing(self):
        before = sorted(p.name for p in (self.pool / "x86" / "hosts").iterdir())
        with self.assertRaisesRegex(ValueError, "Repeated x86 host"):
            x86_hosts.add("x86-other", "munin.internal", "op", "/k", 2, True, key=key())
        shared = json.loads((self.pool / "x86" / "hosts" / "x86-munin.json").read_text())["ssh"]
        with self.assertRaisesRegex(ValueError, "Repeated x86 digest"):
            x86_hosts.add("x86-other", "other.internal", "op", "/k", 2, True, key=shared)
        self.assertEqual(sorted(p.name for p in (self.pool / "x86" / "hosts").iterdir()), before)
        self.assertEqual(len(x86_hosts.records()), 2)

    def test_ansible_gets_the_strict_pin_in_ssh_args(self):
        hostvars = x86_hosts.inventory()["_meta"]["hostvars"]["x86-munin"]
        self.assertNotIn("ansible_ssh_common_args", hostvars)
        args = shlex.split(hostvars["ansible_ssh_args"])
        pins = str(self.pool / "x86" / "known_hosts")
        for option in ("-oStrictHostKeyChecking=yes", "-oUpdateHostKeys=no",
                       "-oUserKnownHostsFile=" + pins, "-oHostKeyAlias=x86-munin"):
            self.assertIn(option, args)
        self.assertNotIn("ansible_ssh_args", x86_hosts.inventory()["x86"]["vars"])

    def run_play(self, outcome=None):
        folder = self.pool / "job"
        folder.mkdir()
        seen = {}

        class Proc:
            pid = 4242

            def __init__(self, cmd, **kw):
                seen.update(kw)
                self.waits = 0

            def wait(self, timeout=None):
                self.waits += 1
                if outcome == "timeout" and self.waits == 1:
                    raise subprocess.TimeoutExpired("ansible-playbook", timeout)
                return 0
        with patch.object(subprocess, "Popen", Proc), patch.object(x86.os, "killpg") as kill:
            try:
                x86.play(["x86-munin"], folder)
            finally:
                self.killed = kill.call_args_list
        return seen

    def test_play_forces_host_key_checking_over_the_callers_environment(self):
        with patch.dict(os.environ, {"ANSIBLE_HOST_KEY_CHECKING": "False"}):
            seen = self.run_play()
        self.assertEqual(seen["env"]["ANSIBLE_HOST_KEY_CHECKING"], "True")
        self.assertTrue(seen["start_new_session"])

    def test_play_timeout_kills_the_process_group_and_errors_clearly(self):
        with patch.object(x86, "PLAY_SECONDS", 1), \
                self.assertRaisesRegex(ValueError, "exceeded 1 s and was killed.*no receipt"):
            self.run_play("timeout")
        self.assertEqual(self.killed, [call(4242, signal.SIGKILL)])


PI_PYTHON = "3.13.5"


class MixedSynthetic(Pool):
    """#15 and #16: `./fleet submit`, `recovery` and synthetic `enqueue` use Pi and x86 slots.

    Recording stand-ins replace every network edge: the Ansible verify play (manage.audit),
    GNU Parallel over the pinned Pi transport (campaign.dispatch), and the pinned x86 SSH
    route (x86.remote and x86.probe). Nothing here opens a socket.
    """

    def setUp(self):
        super().setUp()
        import campaign
        self.campaign = campaign
        self.pis = {f"gb-{i:012x}": ("ready", dict(boot=f"boot-gb-{i:012x}", python=PI_PYTHON))
                    for i in range(2)}
        self.audits, self.pi_calls, self.x86_calls, self.probes = [], [], [], []
        self.fail_x86 = False
        self.diverge = set()          # Task IDs the x86 stand-in miscomputes, every time.
        self.after = None             # Post-run probe row factory, once dispatch has started.
        self.python = {}              # Per-host Python override for the preflight probe.
        self.partial = lambda rec, start: 0  # Rows a host returns before it reports failure.
        self.manage_state = manage.state  # The real Pi roster, before the stand-in below.

        def expected(task):
            return round(task["bits"] * x86.pilot.expected(task))
        for override in (patch.object(campaign, "POOL", self.pool),
                         patch.object(campaign, "records", lambda folder: [
                             dict(name=n, digest="d-" + n) for n in self.pis]),
                         patch.object(campaign, "dispatch", self.pi_dispatch),
                         patch.object(manage, "audit", self.audit),
                         patch.object(manage, "state", lambda: dict(self.pis)),
                         patch.object(x86, "remote", self.x86_remote),
                         patch.object(x86, "probe", self.x86_probe),
                         patch.object(x86.pilot, "simulate", side_effect=expected),
                         # 1,024 durable publishes per run; durability is not under test here.
                         patch.object(x86.pilot.os, "fsync", lambda fd: None),
                         patch("x86_synthetic.PROBE_BACKOFF", (0, 0))):
            override.start()
            self.addCleanup(override.stop)

    def audit(self, names):
        self.audits.append(list(names))
        folder = Path(tempfile.mkdtemp(dir=self.pool))
        for name in names:
            (folder / (name + ".json")).write_text(json.dumps(dict(
                boot=self.pis[name][1]["boot"], counters=dict(rx_errors=0))))
        return folder, sorted(names)

    def pi_dispatch(self, work, folder, names, digest, starts, size, interrupt=False):
        """GNU Parallel's files, as the real run writes them, from rows a Pi batch_worker emits."""
        folder.mkdir(mode=0o700)
        (folder / "workers").write_text("".join("1/" + n + "\n" for n in names))
        (folder / "request").write_text(json.dumps(dict(starts=starts, size=size, interrupt=interrupt)))
        tasks = x86.rehearse.manifest()["tasks"]
        sample = dict(flags="throttled=0x0", temp=40000, available=700000, utc=time.time())
        log, out = ["Seq\tHost\tExitval\tSignal"], []
        for seq, start in enumerate(starts, 1):
            name = names[(seq - 1) % len(names)]
            self.pi_calls.append((name, start))
            count = 1 if interrupt else size
            for task in tasks[start:start + count]:
                out.append(f"{seq}\t" + json.dumps(dict(
                    manifest=digest, task=task, errors=x86.pilot.simulate(task), host=name,
                    boot=self.pis[name][1]["boot"], hw_class="pi4", arch="aarch64", seconds=0.1,
                    before=sample, after=sample, rss_KiB=20000, cpu=0)))
            log.append(f"{seq}\t{name}\t{1 if interrupt else 0}\t0")
        (folder / "joblog").write_text("\n".join(log) + "\n")
        (folder / "out").write_text("".join(line + "\n" for line in out))
        (folder / "exit").write_text("1" if interrupt else "0")
        return int(interrupt)

    def x86_probe(self, rec):
        self.probes.append(rec["name"])
        if self.after and self.x86_calls:
            return self.after(rec)
        return good_row(name=rec["name"][4:], python=self.python.get(rec["name"], platform.python_version()))

    def x86_remote(self, rec, argv, stdin=b"", timeout=60, token=None):
        mid, start, count, slots = argv[-4], int(argv[-3]), int(argv[-2]), int(argv[-1])
        self.x86_calls.append((rec["name"], start))
        if self.fail_x86:
            return 1, b""
        partial = self.partial(rec, start)
        spec = x86.spec_for(platform.python_version())
        sample = dict(utc=time.time(), temp=45000, available=20 << 20, load=0.1)
        body = "\n".join(json.dumps(dict(
            manifest=mid, task=task, errors=x86.pilot.simulate(task) + (task["id"] in self.diverge),
            host=rec["name"][4:], boot="boot-1",
            seconds=0.05, before=sample, after=sample, slot=0, rss_KiB=20000, cpu=0,
            hw_class="x86", arch="x86_64")) for task in spec["tasks"][start:start + count][:partial or count]).encode()
        return (1 if partial else 0), body

    def fleet(self, *argv):
        """`./fleet <argv>`: the shell wrapper execs manage.main with these arguments."""
        out = __import__("io").StringIO()
        with patch.object(sys, "argv", ["manage.py", *argv]), \
                __import__("contextlib").redirect_stdout(out):
            manage.main()
        return json.loads(out.getvalue())

    def accepted(self):
        root = Path((self.pool / "latest-campaign").read_text())
        return root, [json.loads((root / "accepted" / f"{i}.json").read_bytes()) for i in range(1024)]

    def test_fleet_submit_verifies_with_tasks_on_both_classes(self):
        self.admit()
        result = self.fleet("submit")
        self.assertEqual((result["accepted"], result["streams"], result["missing"]), (1024, 2048, 0))
        self.assertFalse({"manifest", "x86_manifest"} & set(result))
        pi, other = result["classes"]["pi4"], result["classes"]["x86"]
        self.assertEqual((pi["arch"], other["arch"]), ("aarch64", "x86_64"))
        self.assertGreater(pi["tasks"], 0)
        self.assertGreater(other["tasks"], 0)
        self.assertEqual(pi["tasks"] + other["tasks"], 1024)
        self.assertEqual((other["slots"], other["scheduled_workers"], other["controller_replays"]), (4, 1, 2))
        # Top-level worker counts stay the Pi counts they always were.
        self.assertEqual((result["workers"], result["scheduled_workers"]), (2, 2))
        self.assertEqual(result["smallest_share"] + result["largest_share"], pi["tasks"])
        root, rows = self.accepted()
        classes = {(r["hw_class"], r["arch"]) for r in rows}
        self.assertEqual(classes, {("pi4", "aarch64"), ("x86", "x86_64")})
        self.assertEqual({n for n, _ in self.x86_calls}, {"x86-munin"})
        self.assertEqual({n for n, _ in self.pi_calls}, set(self.pis))
        self.assertFalse({s for _, s in self.x86_calls} & {s for _, s in self.pi_calls})
        self.assertTrue(root.is_relative_to(self.pool / "jobs"))
        context = json.loads((root / "context").read_bytes())
        self.assertEqual(context["x86"], dict(hosts=["x86-munin"], excluded={"x86-saga": "disabled"}))

    def test_recovery_runs_mixed_and_keeps_the_interruption_on_a_pi(self):
        self.admit()
        result = self.fleet("recovery")
        self.assertTrue(result["conflict_rejected"])
        self.assertIn(0, {s for _, s in self.pi_calls})
        self.assertNotIn(0, {s for _, s in self.x86_calls})
        self.assertGreater(result["classes"]["x86"]["tasks"], 0)

    def test_enqueued_synthetic_request_completes_on_both_classes(self):
        self.admit()
        key = spool.enqueue("policy")["id"]
        spool.consume("policy", manage.state(), manage.audit, self.campaign.submit)
        report = spool.report(key)
        self.assertEqual(report["status"], "completed")
        self.assertEqual(set(report["result"]["classes"]), {"pi4", "x86"})
        self.assertNotIn("x86_manifest", report["result"])
        self.assertNotIn("manifest", report["result"])
        self.assertTrue(self.x86_calls)

    def test_disabled_host_is_never_selected_even_with_passing_evidence(self):
        self.admit("x86-saga")
        self.admit("x86-munin")
        self.fleet("submit")
        self.assertNotIn("x86-saga", {n for n, _ in self.x86_calls} | set(self.probes))

    def test_stale_host_is_never_selected(self):
        self.admit(now=time.time() - 5000)
        result = self.fleet("submit")
        self.assertEqual(set(result["classes"]), {"pi4"})
        self.assertEqual((self.x86_calls, self.probes), ([], []))
        root, rows = self.accepted()
        self.assertEqual({r["hw_class"] for r in rows}, {"pi4"})
        self.assertEqual(json.loads((root / "context").read_bytes())["x86"]["excluded"]["x86-munin"], "stale")

    def test_unadmitted_hosts_are_never_selected(self):
        for label, changes in (("held", dict(synced="no")), ("pending", dict(boot="boot-2"))):
            with self.subTest(label):
                self.admit()
                row = good_row(**changes)
                x86.atomic(x86.base() / "snapshots" / "x86-munin.json", json.dumps(row))
                self.x86_calls.clear()
                result = self.fleet("submit")
                self.assertEqual(set(result["classes"]), {"pi4"})
                self.assertEqual(self.x86_calls, [])

    def test_failed_live_preflight_leaves_the_pi_campaign_alone(self):
        self.admit()
        with patch.object(x86, "probe", lambda rec: good_row(synced="no")):
            result = self.fleet("submit")
        self.assertEqual(set(result["classes"]), {"pi4"})
        self.assertEqual(self.x86_calls, [])

    def test_busy_x86_class_leaves_the_pi_campaign_alone(self):
        self.admit()
        with x86.exclusive():
            result = self.fleet("submit")
        self.assertEqual(set(result["classes"]), {"pi4"})
        self.assertEqual(self.x86_calls, [])

    def test_x86_slots_never_stand_in_for_the_pi_minimum(self):
        self.admit()
        self.pis = dict(list(self.pis.items())[:1])
        with self.assertRaisesRegex(ValueError, "two ready Pi workers"):
            self.fleet("submit")
        key = spool.enqueue("policy")["id"]
        spool.consume("policy", manage.state(), manage.audit, self.fail)
        self.assertEqual(spool.report(key)["status"], "queued")
        self.assertEqual(self.x86_calls, [])

    def assert_all_on_pis(self, result, reason):
        other = result["classes"]["x86"]
        self.assertEqual(other["tasks"], 0)
        self.assertIn(reason, other["dropped_reasons"])
        self.assertGreater(other["fallback_slices"], 0)
        self.assertEqual(result["classes"]["pi4"]["tasks"], 1024)
        root, rows = self.accepted()
        self.assertEqual({(r["hw_class"], r["arch"]) for r in rows}, {("pi4", "aarch64")})
        return root

    def test_failed_x86_slices_fall_back_to_the_pis(self):
        self.admit()
        self.fail_x86 = True
        result = self.fleet("submit")
        self.assert_all_on_pis(result, "x86 retries exhausted")
        self.assertEqual(len([c for c in self.x86_calls if c[1] == self.x86_calls[0][1]]), 3)

    def test_controller_replay_divergence_falls_back_to_the_pis(self):
        self.admit()
        # Noisy tasks only, so the row passes check_row and only the controller replay catches it.
        self.diverge = set(range(7, 1024, 8))
        result = self.fleet("submit")
        root = self.assert_all_on_pis(result, "controller replay differs")
        self.assertEqual(result["classes"]["x86"]["controller_replays"], 0)
        self.assertTrue(list((root / "x86-dropped").glob("*.json")))

    def test_x86_dispatch_fault_falls_back_to_the_pis(self):
        self.admit()

        def broken(rec, argv, stdin=b"", timeout=60, token=None):
            self.x86_calls.append((rec["name"], int(argv[-3])))
            raise RuntimeError("stand-in fault")
        with patch.object(x86, "remote", broken):
            result = self.fleet("submit")
        self.assert_all_on_pis(result, "x86 dispatch fault: RuntimeError")

    def test_rebooted_x86_host_falls_back_to_the_pis(self):
        self.admit()
        self.after = lambda rec: good_row(boot="boot-2")
        result = self.fleet("submit")
        self.assert_all_on_pis(result, "x86 host rebooted during campaign")
        self.assertEqual(result["classes"]["x86"]["post_check"], {"rebooted": 1})

    def test_unreadable_post_run_probe_is_not_a_reboot(self):
        self.admit()
        self.after = lambda rec: dict(now=time.time(), error="probe failed")
        before = len(self.probes)
        result = self.fleet("submit")
        other = result["classes"]["x86"]
        self.assertEqual(other["post_check"], {"probe failed": 1})
        self.assertGreater(other["tasks"], 0)
        self.assertEqual(other["dropped_reasons"], [])
        self.assertEqual(len(self.probes) - before, 4)  # One preflight, three post-run tries.

    def test_slice_shared_by_a_rebooted_host_and_its_retry_host_moves_whole(self):
        """Saga returns half a slice and fails; Munin's retry fills the rest; Saga then reads a
        new boot ID. Every x86 row of those slices, Munin's too, must move before the Pi rerun."""
        x86_hosts.update("x86-saga", enable=True)
        self.admit("x86-saga")
        self.admit("x86-munin")
        self.partial = lambda rec, start: 4 if rec["name"] == "x86-saga" else 0
        self.after = lambda rec: good_row(name=rec["name"][4:],
                                          boot="boot-2" if rec["name"] == "x86-saga" else "boot-1")
        result = self.fleet("submit")
        root, rows = self.accepted()
        self.assertIn("x86 host rebooted during campaign", result["classes"]["x86"]["dropped_reasons"])
        self.assertNotIn("saga", {r["host"] for r in rows})
        shared = {s for n, s in self.x86_calls if n == "x86-saga"} & {s for n, s in self.x86_calls if n == "x86-munin"}
        self.assertTrue(shared, "the stand-in never split a slice between the two hosts")
        for start in shared:
            self.assertEqual({rows[i]["hw_class"] for i in range(start, start + 8)}, {"pi4"})
        self.assertEqual(result["accepted"], 1024)

    def test_drop_moves_every_x86_row_of_a_shared_slice(self):
        import x86_synthetic
        root = Path(tempfile.mkdtemp(dir=self.pool))
        (root / "accepted").mkdir()
        for i in range(16):
            host, cls = ("saga", "x86") if i < 4 else ("munin", "x86") if i < 8 else ("gb-0", "pi4")
            (root / "accepted" / f"{i}.json").write_text(json.dumps(dict(host=host, hw_class=cls)))
        self.assertEqual(x86_synthetic.drop(root, [], {"saga"}), [0])
        self.assertEqual(sorted(int(p.stem) for p in (root / "accepted").glob("*.json")), list(range(8, 16)))
        self.assertEqual(x86_synthetic.dropped(root), set(range(8)))

    def test_validate_catches_an_x86_row_that_slipped_past_dispatch(self):
        self.admit()
        self.fleet("submit")
        root, rows = self.accepted()
        index = next(i for i, r in enumerate(rows) if r["hw_class"] == "x86")
        for change in (dict(slot=99), dict(rss_KiB=1 << 30), dict(boot="boot-9")):
            with self.subTest(change):
                path = root / "accepted" / f"{index}.json"
                original = path.read_bytes()
                path.write_bytes(x86.pilot.canonical(dict(rows[index], **change)))
                with self.assertRaises(ValueError):
                    self.campaign.validate(root)
                path.write_bytes(original)

    def test_a_held_host_beside_a_ready_one_is_never_selected(self):
        x86_hosts.update("x86-saga", enable=True)
        self.admit("x86-saga")
        self.admit("x86-munin")
        x86.atomic(x86.base() / "snapshots" / "x86-saga.json", json.dumps(good_row(synced="no")))
        self.assertEqual(x86.state()["x86-saga"][0], "held")
        result = self.fleet("submit")
        self.assertGreater(result["classes"]["x86"]["tasks"], 0)
        self.assertNotIn("x86-saga", set(self.probes) | {n for n, _ in self.x86_calls})
        root, _ = self.accepted()
        self.assertEqual(json.loads((root / "context").read_bytes())["x86"]["excluded"], {"x86-saga": "held"})

    def test_failed_x86_record_write_falls_back_to_the_pis(self):
        self.admit()
        real = x86.atomic

        def failing(path, payload):
            if Path(path).name == "x86-decisions":
                raise OSError("disk full")
            return real(path, payload)
        with patch.object(x86, "atomic", failing):
            result = self.fleet("submit")
        self.assert_all_on_pis(result, "x86 record fault: OSError")

    def test_post_check_fault_falls_back_to_the_pis(self):
        self.admit()
        with patch("x86_synthetic.post_check", side_effect=OSError("probe route gone")):
            result = self.fleet("submit")
        self.assert_all_on_pis(result, "x86 post-run fault: OSError")

    def test_setup_and_summary_faults_never_fail_the_campaign(self):
        self.admit()
        with patch("x86_synthetic.roster", side_effect=KeyError("name")):
            result = self.fleet("submit")
        self.assertEqual(set(result["classes"]), {"pi4"})
        root, _ = self.accepted()
        self.assertEqual(json.loads((root / "context").read_bytes())["x86"]["excluded"]["*"],
                         "x86 setup fault: KeyError")
        with patch("x86_synthetic.summary_extra", side_effect=TypeError("x")):
            result = self.fleet("submit")
        self.assertEqual(result["classes"]["x86"]["summary_fault"], "TypeError")
        with patch("x86_synthetic.share", side_effect=ValueError("x")):
            result = self.fleet("submit")
        self.assertEqual(result["classes"]["x86"]["tasks"], 0)

    def test_python_version_guard_excludes_every_x86_host(self):
        x86_hosts.update("x86-saga", enable=True)
        self.admit("x86-saga")
        self.admit("x86-munin")
        self.python = {"x86-saga": "3.0.0"}
        result = self.fleet("submit")
        self.assertEqual(set(result["classes"]), {"pi4"})
        self.assertEqual(self.x86_calls, [])
        root, _ = self.accepted()
        excluded = json.loads((root / "context").read_bytes())["x86"]["excluded"]
        self.assertEqual(excluded, {"x86-saga": "x86 Python versions differ",
                                    "x86-munin": "x86 Python versions differ"})

    def test_missing_python_field_or_unreadable_release_excludes_x86(self):
        self.admit()
        row = good_row()
        del row["python"]
        with patch.object(x86, "probe", lambda rec: row):
            self.assertEqual(set(self.fleet("submit")["classes"]), {"pi4"})
        real = x86.read

        def denied(path):
            if Path(path).name == "release":
                raise PermissionError(path)
            return real(path)
        with patch.object(x86, "read", denied):
            self.assertEqual(set(self.fleet("submit")["classes"]), {"pi4"})
        self.assertEqual(self.x86_calls, [])

    def test_x86_lock_is_taken_only_when_a_host_is_ready(self):
        self.admit(now=time.time() - 5000)
        with x86.exclusive():
            self.fleet("submit")
        root, _ = self.accepted()
        self.assertEqual(json.loads((root / "context").read_bytes())["x86"]["excluded"],
                         {"x86-munin": "stale", "x86-saga": "disabled"})

    def test_broken_x86_module_runs_the_campaign_on_the_pis(self):
        self.admit()
        with patch.dict(sys.modules, {"x86_synthetic": None}):
            result = self.fleet("submit")
        self.assertEqual(set(result["classes"]), {"pi4"})
        self.assertEqual(self.x86_calls, [])
        root, _ = self.accepted()
        self.assertEqual(json.loads((root / "context").read_bytes())["x86"]["excluded"],
                         {"*": "x86 module unavailable"})

    def test_pis_always_keep_at_least_one_slice(self):
        import x86_synthetic
        starts = list(range(0, 1024, 8))
        pis, rest = x86_synthetic.share(starts, 2, 10 ** 6)
        self.assertEqual((len(pis), len(rest)), (1, 127))
        self.assertEqual(x86_synthetic.share(starts, 2, 0), (starts, []))
        pis, rest = x86_synthetic.share(starts, 2, 2)
        self.assertEqual((len(pis), len(rest), pis + rest), (64, 64, starts))

    def test_x86_records_stay_out_of_the_pi_counts(self):
        self.admit()
        self.fleet("submit")
        self.assertEqual(list((self.pool / "enrolled").iterdir()), [])
        with patch.object(manage, "state", self.manage_state):
            self.assertEqual(manage.state(), {})
            self.assertEqual(manage.status()["enrolled"], 0)

    def test_validate_refuses_a_row_under_the_wrong_class(self):
        self.admit()
        self.fleet("submit")
        root, rows = self.accepted()
        pi_row = next(i for i, r in enumerate(rows) if r["hw_class"] == "pi4")
        x86_row = next(i for i, r in enumerate(rows) if r["hw_class"] == "x86")
        for index, changes in ((pi_row, dict(hw_class="x86")), (pi_row, dict(arch="x86_64")),
                               (x86_row, dict(hw_class="pi4")), (pi_row, dict(hw_class=None))):
            with self.subTest(index=index, changes=changes):
                path = root / "accepted" / f"{index}.json"
                original = path.read_bytes()
                path.write_bytes(x86.pilot.canonical(dict(rows[index], **changes)))
                with self.assertRaises((ValueError, KeyError)):
                    self.campaign.validate(root)
                path.write_bytes(original)
        self.assertEqual(self.campaign.validate(root)["accepted"], 1024)

    def test_pi_only_run_reports_one_class(self):
        result = self.fleet("submit")
        self.assertEqual(set(result["classes"]), {"pi4"})
        self.assertEqual(result["classes"]["pi4"]["tasks"], 1024)
        self.assertNotIn("x86_manifest", result)


class PilotStaysPi(Pool):
    """`./fleet pilot` is the 64-task fixed pilot. It stays Pi-only; `./fleet x86 pilot` is x86's."""

    def setUp(self):
        super().setUp()
        self.admit()
        self.assertEqual(x86.state()["x86-munin"][0], "ready")

    def test_pilot_waits_when_only_x86_is_ready(self):
        with self.assertRaisesRegex(ValueError, "Insufficient healthy workers"):
            manage.distributed_pilot(1)

    def test_pilot_never_selects_x86(self):
        pis = {f"gb-{i:012x}": ("ready", dict(flags="throttled=0x0")) for i in range(2)}
        chosen = []

        def audit(names):
            chosen.extend(names)
            raise RuntimeError("stop after selection")
        with patch.object(manage, "state", return_value={**manage.state(), **pis}), \
                patch.object(manage, "audit", audit), self.assertRaises(RuntimeError):
            manage.distributed_pilot(2)
        self.assertEqual(sorted(chosen), sorted(pis))
        # A third worker can only come from x86, so the pilot must refuse rather than use it.
        chosen.clear()
        with patch.object(manage, "state", return_value={**manage.state(), **pis}), \
                patch.object(manage, "audit", audit), \
                self.assertRaisesRegex(ValueError, "Insufficient healthy workers"):
            manage.distributed_pilot(3)
        self.assertEqual(chosen, [])


class PiRecordsCarryClass(unittest.TestCase):
    """#16: every Pi task record names hw_class pi4 and arch aarch64."""

    def test_batch_worker_rows_carry_the_class(self):
        import batch_worker
        self.assertEqual((batch_worker.HW_CLASS, batch_worker.ARCH), ("pi4", "aarch64"))
        text = (HERE / "batch_worker.py").read_text()
        self.assertIn("hw_class=HW_CLASS, arch=ARCH", text)

    def test_batch_worker_emits_the_class_on_a_pi(self):
        import batch_worker
        out = __import__("io").StringIO()
        sample = dict(flags="throttled=0x0", temp=40000, available=700000, utc=1.0)
        spec = batch_worker.rehearse.manifest()
        spec["batch"] = hashlib.sha256((HERE / "batch_worker.py").read_bytes()).hexdigest()
        spec["guard"] = hashlib.sha256((HERE / "pilot_worker.py").read_bytes()
                                       + (HERE / "power_window.py").read_bytes()).hexdigest()
        mid = batch_worker.pilot.digest(batch_worker.pilot.canonical(spec))
        with patch.object(batch_worker.platform, "machine", return_value="aarch64"), \
                patch.object(batch_worker.resource, "setrlimit"), \
                patch.object(batch_worker.os, "sched_setaffinity"), \
                patch.object(batch_worker, "health", return_value=sample), \
                patch.object(batch_worker.Path, "read_text", return_value="boot-x\n"), \
                patch.object(batch_worker.pilot, "simulate", return_value=0), \
                __import__("contextlib").redirect_stdout(out):
            batch_worker.run(mid, 0, 2)
        rows = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertEqual(len(rows), 2)
        self.assertEqual({(r["hw_class"], r["arch"]) for r in rows}, {("pi4", "aarch64")})

    def test_pilot_worker_rows_carry_the_class(self):
        """Run pilot_worker.main on a stand-in Pi: every row it prints names pi4 and aarch64."""
        import pilot_worker
        with tempfile.TemporaryDirectory() as home:
            root = Path(home) / "greybeard"
            root.mkdir()
            for name in ("pilot.py", "audit.py"):
                shutil.copy(ROOT / "reference" / name, root / name)
            expected = hashlib.sha256(b"".join((root / n).read_bytes() for n in ("pilot.py", "audit.py"))).hexdigest()
            sample = dict(temp=40000, available=700000, utc=1.0, flags="throttled=0x0")
            out = __import__("io").StringIO()
            scratch = tempfile.TemporaryDirectory
            with patch.object(pilot_worker.Path, "home", return_value=Path(home)), \
                    patch.object(pilot_worker.platform, "node", return_value="gb-000000000000"), \
                    patch.object(pilot_worker.platform, "machine", return_value="aarch64"), \
                    patch.object(pilot_worker.resource, "setrlimit"), \
                    patch.object(pilot_worker.os, "umask"), \
                    patch.object(pilot_worker, "health", return_value=sample), \
                    patch.object(pilot_worker.tempfile, "TemporaryDirectory",
                                 lambda dir=None: scratch(dir=home)), \
                    patch.object(sys, "argv", ["pilot_worker.py", "gb-000000000000", expected, "0", "32"]), \
                    patch.dict(sys.modules), \
                    __import__("contextlib").redirect_stdout(out):
                sys.modules.pop("pilot", None)
                pilot_worker.main()
        rows = json.loads(out.getvalue())["rows"]
        self.assertEqual(len(rows), 2)
        self.assertEqual({(r["hw_class"], r["arch"]) for r in rows}, {("pi4", "aarch64")})

    def pilot_folder(self, tmp, hw_class="pi4"):
        """A one-worker, 64-task pilot run directory as pilot.yml and the verify play leave it."""
        import verify_batch
        folder, health = Path(tmp) / "run", Path(tmp) / "health"
        folder.mkdir()
        health.mkdir()
        name, python = "gb-000000000000", "3.13.5"
        tasks = list(verify_batch.pilot.tasks())
        manifest = dict(tasks=tasks, code_sha256=verify_batch.pilot.build(), python=python)
        mid = verify_batch.pilot.digest(verify_batch.pilot.canonical(manifest))
        samples = [dict(flags="throttled=0x0", temp=40000, available=700000, utc=float(i)) for i in range(65)]
        rows = [dict(task=t, manifest=mid, errors=round(t["bits"] * verify_batch.pilot.expected(t)),
                     seconds=1.0, host=name, boot="b", model="Raspberry Pi 4 Model B", rss_KiB=1000,
                     flags=["throttled=0x0"] * 2, hw_class=hw_class, arch="aarch64") for t in tasks]
        (folder / "selected").write_text(name + "\n")
        (folder / "health").write_text(str(health))
        (folder / "start").write_text("0")
        (folder / "finish").write_text("70")
        (folder / (name + ".json")).write_text(json.dumps(dict(manifest=manifest, rows=rows, samples=samples)))
        (health / (name + ".json")).write_text(json.dumps(dict(boot="b", python=python, name=name,
                                                              model="Raspberry Pi 4 Model B")))
        return folder

    def test_pilot_verification_demands_and_groups_the_class(self):
        import verify_batch
        with tempfile.TemporaryDirectory() as tmp:
            summary = verify_batch.verify(self.pilot_folder(tmp))
        self.assertEqual(summary["classes"], {"pi4": dict(arch="aarch64", workers=1, tasks=64)})
        for wrong in ("x86", None):
            with self.subTest(wrong), tempfile.TemporaryDirectory() as tmp, \
                    self.assertRaisesRegex(ValueError, "hardware class"):
                verify_batch.verify(self.pilot_folder(tmp, wrong))


if __name__ == "__main__":
    unittest.main()

"""Planning and applying logic of setup-x86-account, against fake root directories. Nothing here
runs as root or touches the real host: the script's ROOT_UID points at the test's own uid."""
import base64
import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import x86

HERE = Path(__file__).resolve().parent
_loader = importlib.machinery.SourceFileLoader("setup_x86_account", str(HERE / "setup-x86-account"))
_spec = importlib.util.spec_from_loader("setup_x86_account", _loader)
setup = importlib.util.module_from_spec(_spec)
_loader.exec_module(setup)

BLOB = base64.b64encode(b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20" + bytes(range(32))).decode()
OTHER = base64.b64encode(b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20" + bytes(32)).decode()
KEY = ("ssh-ed25519", BLOB)
FROMS = ["127.0.0.1", "::1"]


def unit(root, rel, text=""):
    path = Path(root) / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def link(root, rel, target):
    path = Path(root) / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    os.symlink(target, path)


class FakeRoot:
    """A root directory with passwd, group and a few user units."""

    def __init__(self, scratch, account=None, shell="/bin/sh", extra_groups=()):
        self.root = Path(scratch)
        uid, gid = os.getuid(), os.getgid()
        passwd = ["root:x:0:0:root:/root:/bin/bash"]
        group = ["root:x:0:"]
        if account:
            passwd.append("%s:x:%d:%d::/home/%s:%s" % (account, uid, gid, account, shell))
            group.append("%s:x:%d:" % (account, gid))
            group.extend("%s:x:%d:%s" % (g, 900 + i, account) for i, g in enumerate(extra_groups))
        (self.root / "etc").mkdir()
        (self.root / "etc/passwd").write_text("\n".join(passwd) + "\n")
        (self.root / "etc/group").write_text("\n".join(group) + "\n")
        (self.root / "etc/login.defs").write_text("UID_MIN %d\n" % min(uid, 1000))
        (self.root / "home").mkdir()
        unit(self.root, "usr/lib/systemd/user/default.target", "[Unit]\nRequires=basic.target\n")
        unit(self.root, "usr/lib/systemd/user/basic.target",
             "[Unit]\nWants=sockets.target timers.target paths.target\n")
        link(self.root, "usr/lib/systemd/user/sockets.target.wants/dbus.socket", "../dbus.socket")
        unit(self.root, "usr/lib/systemd/user/dbus.socket", "[Socket]\nListenStream=%t/bus\n")
        unit(self.root, "usr/lib/systemd/user/agent.socket", "[Socket]\nListenStream=%t/a\n")
        link(self.root, "etc/systemd/user/sockets.target.wants/agent.socket",
             "/usr/lib/systemd/user/agent.socket")
        self.host = setup.Host(self.root)


class Base(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.scratch = self._dir.name
        self._root_uid = setup.ROOT_UID
        setup.ROOT_UID = os.getuid()

    def tearDown(self):
        setup.ROOT_UID = self._root_uid
        self._dir.cleanup()


class LayoutTest(unittest.TestCase):
    def test_owners_match_what_the_probe_requires(self):
        owners = {rel: owner for rel, owner, _, _ in setup.LAYOUT}
        for rel, cls in x86.HOME_LAYOUT.items():
            if cls == "absent":
                self.assertIn(rel, setup.ABSENT)
            else:
                self.assertEqual(owners.get(rel), cls, rel)
        writable = {rel for rel, owner, _, _ in setup.LAYOUT if owner == "user"}
        self.assertEqual(writable, {"scratch", ".local/lib/greybeard-x86", ".ansible"})

    def test_root_paths_are_never_group_or_world_writable(self):
        for rel, owner, mode, _ in setup.LAYOUT:
            self.assertFalse(mode & 0o022, rel)
            if owner == "root":
                self.assertTrue(mode & 0o040, "%s must be group-readable for sshd and the manager" % rel)

    def test_hooks_expect_masks_only_and_cron_denied(self):
        hooks = x86.expected_hooks("x86-munin")
        self.assertEqual(hooks["user_config"], [])
        self.assertEqual(hooks["cron"], "denied")
        self.assertEqual(setup.KEEP, {"dbus.socket", "dbus.service"})


class MaskTest(Base):
    def test_closure_from_the_start_targets(self):
        fake = FakeRoot(self.scratch)
        r = fake.root
        # A timer with an explicit unit, an Accept socket, a path unit, a drop-in Wants=.
        unit(r, "usr/lib/systemd/user/clean.timer", "[Timer]\nUnit=cleaner.service\n")
        link(r, "etc/systemd/user/timers.target.wants/clean.timer", "../clean.timer")
        unit(r, "usr/lib/systemd/user/per.socket", "[Socket]\nAccept=yes\n")
        link(r, "usr/lib/systemd/user/sockets.target.wants/per.socket", "../per.socket")
        unit(r, "usr/lib/systemd/user/watch.path", "[Path]\nPathExists=/x\n")
        link(r, "usr/lib/systemd/user/paths.target.wants/watch.path", "../watch.path")
        unit(r, "usr/lib/systemd/user/agent.socket.d/extra.conf", "[Unit]\nWants=helper.service\n")
        # Enabled for a graphical session only: never started by itself.
        link(r, "usr/lib/systemd/user/graphical-session-pre.target.wants/ssh-agent.service",
             "../ssh-agent.service")
        # Masked for every user already.
        link(r, "etc/systemd/user/timers.target.wants/old.timer", "../old.timer")
        link(r, "etc/systemd/user/old.timer", "/dev/null")
        found = setup.masks(fake.host)
        self.assertEqual(found, ["agent.service", "agent.socket", "clean.timer", "cleaner.service",
                                 "helper.service", "per.socket", "per@.service",
                                 "watch.path", "watch.service"])
        self.assertNotIn("dbus.socket", found)
        self.assertNotIn("dbus.service", found)
        self.assertFalse(any(name.endswith(".target") for name in found))

    def test_masked_unit_is_not_followed(self):
        fake = FakeRoot(self.scratch)
        link(fake.root, "etc/systemd/user/old.timer", "/dev/null")
        link(fake.root, "etc/systemd/user/timers.target.wants/old.timer", "../old.timer")
        found = setup.masks(fake.host)
        self.assertNotIn("old.timer", found)
        self.assertNotIn("old.service", found)


class DelegationTest(Base):
    def test_systemd_255_default_needs_no_dropin(self):
        unit(self.scratch, "usr/lib/systemd/system/user@.service", "[Service]\nDelegate=pids memory cpu\n")
        self.assertEqual(setup.delegation(setup.Host(self.scratch)), (["cpu", "memory", "pids"], False))

    def test_dropin_overrides_and_missing_controller_needs_one(self):
        unit(self.scratch, "usr/lib/systemd/system/user@.service", "[Service]\nDelegate=pids memory cpu\n")
        unit(self.scratch, "etc/systemd/system/user@.service.d/x.conf", "[Service]\nDelegate=pids\n")
        self.assertEqual(setup.delegation(setup.Host(self.scratch)), (["pids"], True))

    def test_no_delegate_line(self):
        unit(self.scratch, "usr/lib/systemd/system/user@.service", "[Service]\n")
        self.assertEqual(setup.delegation(setup.Host(self.scratch))[1], True)


class InputTest(Base):
    def write(self, name, text):
        path = Path(self.scratch) / name
        path.write_text(text)
        return path

    def test_public_key_only(self):
        good = self.write("k.pub", "ssh-ed25519 %s controller\n" % BLOB)
        self.assertEqual(setup.controller_key(good), KEY)
        for name, text in [("k", "ssh-ed25519 %s\n" % BLOB),
                           ("p.pub", "-----BEGIN OPENSSH PRIVATE KEY-----\nxx\n"),
                           ("r.pub", "ssh-rsa AAAAB3NzaC1yc2E= x\n"),
                           ("two.pub", "ssh-ed25519 %s\nssh-ed25519 %s\n" % (BLOB, OTHER)),
                           ("bad.pub", "ssh-ed25519 notbase64!\n")]:
            with self.assertRaises(setup.Refused, msg=name) as caught:
                setup.controller_key(self.write(name, text))
            self.assertNotIn("BEGIN", str(caught.exception))

    def test_sources(self):
        self.assertEqual(setup.sources(["127.0.0.1", "::1", "127.0.0.1", "10.0.0.0/24"]),
                         ["127.0.0.1", "::1", "10.0.0.0/24"])
        for bad in ([], ["0.0.0.0/0"], ["::/0"], ["host.example"], ["10.0.0.1/24"], ['1.2.3.4"']):
            with self.assertRaises(setup.Refused, msg=bad):
                setup.sources(bad)

    def test_key_line(self):
        self.assertEqual(setup.key_line(KEY, FROMS),
                         'restrict,from="127.0.0.1,::1" ssh-ed25519 %s greybeard-x86-controller\n' % BLOB)


class PlanTest(Base):
    def ops(self, actions):
        return [(op, args[0]) for _, op, args in actions]

    def test_fresh_account(self):
        fake = FakeRoot(self.scratch)
        actions, refusals, notes, wanted = setup.plan(fake.host, "gbx86", KEY, FROMS)
        self.assertEqual(refusals, [])
        ops = self.ops(actions)
        self.assertEqual(ops[0], ("useradd", "gbx86"))
        self.assertEqual(ops[-1], ("linger", "gbx86"))
        self.assertIn(("cron", "gbx86"), ops)
        self.assertEqual(wanted, ["agent.service", "agent.socket"])
        made = [arg for op, arg in ops if op in ("dir", "file")]
        self.assertEqual(made, [rel for rel, _, _, _ in setup.LAYOUT])
        self.assertLess(ops.index(("dir", ".config/systemd/user")), ops.index(("mask", "agent.socket")))
        self.assertLess(ops.index(("mask", "agent.socket")), ops.index(("linger", "gbx86")))

    def test_cron_allow_refuses(self):
        fake = FakeRoot(self.scratch)
        (fake.root / "etc/cron.allow").write_text("")
        _, refusals, _, _ = setup.plan(fake.host, "gbx86", KEY, FROMS)
        self.assertTrue(any("cron.allow" in r and "ignores cron.deny" in r for r in refusals))

    def test_cron_deny_already_lists_the_account(self):
        fake = FakeRoot(self.scratch)
        (fake.root / "etc/cron.deny").write_text("someone\ngbx86\n")
        actions, _, _, _ = setup.plan(fake.host, "gbx86", KEY, FROMS)
        self.assertNotIn("cron", [op for _, op, _ in actions])

    def test_group_without_user_refuses(self):
        fake = FakeRoot(self.scratch)
        with open(fake.root / "etc/group", "a") as f:
            f.write("gbx86:x:4242:\n")
        _, refusals, _, _ = setup.plan(fake.host, "gbx86", KEY, FROMS)
        self.assertTrue(any("group gbx86 exists" in r for r in refusals))

    def test_existing_account_of_another_shape_refuses(self):
        fake = FakeRoot(self.scratch, account="gbx86", shell="/bin/bash", extra_groups=("sudo",))
        _, refusals, _, _ = setup.plan(fake.host, "gbx86", KEY, FROMS)
        self.assertTrue(any("shell /bin/bash" in r for r in refusals))
        self.assertTrue(any("other groups: sudo" in r for r in refusals))

    def test_sudoers_entry_refuses(self):
        fake = FakeRoot(self.scratch, account="gbx86")
        unit(fake.root, "etc/sudoers.d/x", "gbx86 ALL=(ALL) NOPASSWD: ALL\n")
        _, refusals, _, _ = setup.plan(fake.host, "gbx86", KEY, FROMS)
        self.assertTrue(any("holds no sudo" in r for r in refusals))

    def test_usable_password_refuses(self):
        fake = FakeRoot(self.scratch, account="gbx86")
        unit(fake.root, "etc/shadow", "gbx86:$6$salt$hash:19000:0:99999:7:::\n")
        _, refusals, _, _ = setup.plan(fake.host, "gbx86", KEY, FROMS)
        self.assertTrue(any("usable password" in r for r in refusals))

    def test_home_contents_it_would_have_to_delete_refuse(self):
        fake = FakeRoot(self.scratch, account="gbx86")
        home = fake.root / "home/gbx86"
        (home / ".ssh").mkdir(parents=True)
        (home / ".ssh/rc").write_text("x")
        (home / ".ssh/authorized_keys2").write_text("x")
        (home / ".config/systemd/user").mkdir(parents=True)
        (home / ".config/systemd/user/evil.service").write_text("[Service]\n")
        (home / ".config/environment.d").mkdir()
        (home / ".pam_environment").write_text("X=1\n")
        (home / ".local/lib/python3.12").mkdir(parents=True)
        _, refusals, _, _ = setup.plan(fake.host, "gbx86", KEY, FROMS)
        text = "\n".join(refusals)
        for needle in (".ssh/rc", "authorized_keys2", "evil.service", "environment.d",
                       ".pam_environment", "python3.12"):
            self.assertIn(needle, text)

    def test_authorized_keys_other_key_refuses_same_key_is_rewritten(self):
        fake = FakeRoot(self.scratch, account="gbx86")
        ssh = fake.root / "home/gbx86/.ssh"
        ssh.mkdir(parents=True)
        (ssh / "authorized_keys").write_text('from="10.0.0.1" ssh-ed25519 %s old\n' % BLOB)
        actions, refusals, _, _ = setup.plan(fake.host, "gbx86", KEY, FROMS)
        self.assertEqual(refusals, [])
        self.assertIn(("file", ".ssh/authorized_keys"), self.ops(actions))
        (ssh / "authorized_keys").write_text("ssh-ed25519 %s a\nssh-ed25519 %s b\n" % (BLOB, OTHER))
        _, refusals, _, _ = setup.plan(fake.host, "gbx86", KEY, FROMS)
        self.assertTrue(any("another key" in r for r in refusals))

    def test_symlinked_directory_refuses(self):
        fake = FakeRoot(self.scratch, account="gbx86")
        home = fake.root / "home/gbx86"
        home.mkdir()
        os.symlink("/etc", home / ".config")
        _, refusals, _, _ = setup.plan(fake.host, "gbx86", KEY, FROMS)
        self.assertTrue(any(".config is not a directory" in r for r in refusals))


class ApplyTest(Base):
    def test_apply_then_replan_is_idempotent(self):
        fake = FakeRoot(self.scratch, account="gbx86")
        (fake.root / "var/lib/systemd/linger").mkdir(parents=True)
        actions, refusals, _, _ = setup.plan(fake.host, "gbx86", KEY, FROMS)
        self.assertEqual(refusals, [])
        calls = []

        def run(argv, check):
            calls.append(argv)
            if argv[0].endswith("loginctl"):
                (fake.root / "var/lib/systemd/linger/gbx86").write_text("")

        applier = setup.Applier(fake.host, "gbx86", run=run)
        applier.cron = lambda account: unit(fake.root, "etc/cron.deny", account + "\n")
        with contextlib.redirect_stdout(io.StringIO()):
            applier.apply(actions)
        self.assertEqual(calls, [["/usr/bin/loginctl", "enable-linger", "gbx86"]])
        home = fake.root / "home/gbx86"
        for rel, _, mode, kind in setup.LAYOUT:
            info = (home / rel).lstat()
            self.assertEqual(stat.S_IMODE(info.st_mode), mode, rel)
            self.assertEqual(stat.S_ISDIR(info.st_mode), kind == "dir", rel)
        self.assertEqual((home / ".ssh/authorized_keys").read_text(), setup.key_line(KEY, FROMS))
        self.assertEqual((home / ".pam_environment").read_text(), "")
        masked = home / ".config/systemd/user"
        self.assertEqual(sorted(os.listdir(masked)), ["agent.service", "agent.socket"])
        self.assertTrue(all(os.readlink(masked / n) == "/dev/null" for n in os.listdir(masked)))
        again, refusals, _, _ = setup.plan(fake.host, "gbx86", KEY, FROMS)
        self.assertEqual((again, refusals), ([], []))

    def test_never_follows_a_planted_link(self):
        fake = FakeRoot(self.scratch, account="gbx86")
        home = fake.root / "home/gbx86"
        home.mkdir()
        outside = Path(self.scratch) / "outside"
        outside.mkdir()
        os.symlink(outside, home / ".cache")
        applier = setup.Applier(fake.host, "gbx86")
        with self.assertRaises(OSError):
            applier.dir(".cache", "root", 0o750)
        with self.assertRaises(OSError):
            applier.file(".cache/x", "root", 0o640, "")
        self.assertEqual(os.listdir(outside), [])


class MainTest(Base):
    def key(self):
        path = Path(self.scratch) / "k.pub"
        path.write_text("ssh-ed25519 %s c\n" % BLOB)
        return str(path)

    def test_dry_run_prints_plan_and_changes_nothing(self):
        fake = FakeRoot(self.scratch)
        unit(fake.root, "usr/lib/systemd/system/user@.service", "[Service]\nDelegate=pids memory cpu\n")
        key = self.key()
        before = sorted(str(p) for p in fake.root.rglob("*"))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = setup.main(["--dry-run", "--controller-key", key, "--from", "127.0.0.1"],
                            host=fake.host)
        self.assertEqual(rc, 0)
        self.assertEqual(before, sorted(str(p) for p in fake.root.rglob("*")))
        text = out.getvalue()
        self.assertIn("masks (2)", text)
        self.assertIn("no drop-in needed", text)
        self.assertIn("dry run: nothing changed", text)
        self.assertNotIn(BLOB, text)

    @unittest.skipIf(os.getuid() == 0, "runs as root")
    def test_refuses_without_root_unless_dry_run(self):
        fake = FakeRoot(self.scratch)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            rc = setup.main(["--controller-key", self.key(), "--from", "127.0.0.1"], host=fake.host)
        self.assertEqual(rc, 2)
        self.assertIn("run as root", err.getvalue())

    def test_refuses_bad_account_names(self):
        fake = FakeRoot(self.scratch)
        for name in ("root", "Gbx86", "../x", ""):
            with contextlib.redirect_stderr(io.StringIO()):
                rc = setup.main(["--dry-run", "--account", name, "--controller-key", self.key(),
                                 "--from", "127.0.0.1"], host=fake.host)
            self.assertEqual(rc, 2, name)

    def test_refusal_changes_nothing(self):
        fake = FakeRoot(self.scratch)
        (fake.root / "etc/cron.allow").write_text("")
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            rc = setup.main(["--dry-run", "--controller-key", self.key(), "--from", "127.0.0.1"],
                            host=fake.host)
        self.assertEqual(rc, 1)


class LoopbackTest(Base):
    """setup-x86-account --loopback: the helper interpreter, its AppArmor profile, the load and the check."""

    def setUp(self):
        super().setUp()
        self.checkout = Path(self.scratch + "-checkout")       # A worker's copy: no local/controller.
        self.checkout.mkdir()
        patcher = patch.object(setup, "CHECKOUT", self.checkout)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(lambda: __import__("shutil").rmtree(self.checkout, True))

    def test_a_controller_host_is_refused_by_each_of_three_signs(self):
        """The controller host never takes the capability: a loopback --from, a controller checkout the
        script runs from, or any user's controller checkout on the host."""
        fake = self.fake()
        self.assertEqual(setup.controller_signs(fake.host), [])
        self.assertEqual(setup.controller_signs(fake.host, ["192.0.2.7", "10.0.0.0/24"]), [])
        for value in ("127.0.0.1", "127.0.0.0/8", "::1"):
            signs = setup.controller_signs(fake.host, [value])
            self.assertEqual(len(signs), 1, value)
            self.assertIn("loopback", signs[0])
        (self.checkout / "local/controller").mkdir(parents=True)
        self.assertIn("controller checkout", setup.controller_signs(fake.host)[0])
        (self.checkout / "local/controller").rmdir()
        for home in ("home/rayven", "root"):
            marker = fake.root / home / "greybeard-pi-cluster/local/controller"
            marker.mkdir(parents=True)
            self.assertEqual(len(setup.controller_signs(fake.host)), 1, home)
            marker.rmdir()
        self.assertEqual(setup.controller_signs(fake.host), [])

    def test_loopback_and_loopback_only_refuse_a_controller_host_and_change_nothing(self):
        fake = self.fake()
        self.lingering(fake)
        key = self.key()
        before = sorted(str(p) for p in fake.root.rglob("*"))
        # Full mode with the controller's own loopback in --from (the operator guide's controller step).
        for flags in (["--dry-run", "--loopback", "--controller-key", key, "--from", "127.0.0.1"],
                      ["--dry-run", "--loopback", "--controller-key", key, "--from", "::1", "--from", "192.0.2.7"]):
            err = io.StringIO()
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
                rc = setup.main(flags, host=fake.host)
            self.assertEqual(rc, 1, flags)
            self.assertIn("refusing --loopback", err.getvalue())
        # A controller checkout, for both modes.
        (self.checkout / "local/controller").mkdir(parents=True)
        for flags in (["--dry-run", "--loopback", "--controller-key", key, "--from", "192.0.2.7"],
                      ["--dry-run", "--loopback-only"]):
            err = io.StringIO()
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
                rc = setup.main(flags, host=fake.host)
            self.assertEqual(rc, 1, flags)
            self.assertIn("controller checkout", err.getvalue())
        rc, out, err = self.only(fake)
        self.assertEqual(rc, 1)
        self.assertFalse((fake.root / setup.HELPER.lstrip("/")).exists())
        self.assertEqual(before, sorted(str(p) for p in fake.root.rglob("*")))
        # Without --loopback the full script is untouched by the guard (the controller host still runs it).
        err = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            rc = setup.main(["--dry-run", "--controller-key", key, "--from", "127.0.0.1"], host=fake.host)
        self.assertEqual(rc, 0, err.getvalue())

    def fake(self, account="gbx86", sub=""):
        if sub:
            os.mkdir(os.path.join(self.scratch, sub))
        fake = FakeRoot(os.path.join(self.scratch, sub) if sub else self.scratch, account=account)
        unit(fake.root, "usr/bin/python3.12", "#!interpreter bytes\n")
        link(fake.root, "usr/bin/python3", "python3.12")
        unit(fake.root, "etc/apparmor.d/abi/4.0", "")
        unit(fake.root, "usr/sbin/apparmor_parser", "")
        return fake

    def key(self):
        path = Path(self.scratch) / "k.pub"
        path.write_text("ssh-ed25519 %s c\n" % BLOB)
        return str(path)

    def ran(self, calls, label=setup.LABEL, namespace=True):
        def run(argv, **kw):
            calls.append(argv)
            out = json.dumps(dict(label=label, namespace=namespace)) if "runuser" in argv[0] else ""
            return subprocess.CompletedProcess(argv, 0, out, "")
        return run

    def test_constants_match_the_controller(self):
        self.assertEqual(setup.HELPER, x86.LOOPBACK_PYTHON)
        self.assertEqual(setup.PROFILE_NAME, x86.LOOPBACK_PROFILE)
        self.assertIn("profile %s %s flags=(unconfined)" % (setup.PROFILE_NAME, setup.HELPER), setup.PROFILE)
        self.assertIn("userns,", setup.PROFILE)
        # Nothing else: no include of a local file, no rule beyond userns.
        body = [l for l in setup.PROFILE.splitlines() if l.startswith("  ")]
        self.assertEqual(body, ["  userns,"])

    def test_the_profile_is_the_shape_ubuntu_ships(self):
        shipped = Path("/etc/apparmor.d/lxc-usernsexec")
        if not shipped.is_file():
            self.skipTest("no shipped userns profile on this host")
        text = shipped.read_text()
        for line in ("abi <abi/4.0>,", "include <tunables/global>", "flags=(unconfined) {", "  userns,"):
            self.assertIn(line, text)
            self.assertIn(line, setup.PROFILE)

    @unittest.skipUnless(os.path.exists("/usr/sbin/apparmor_parser"), "no apparmor_parser")
    def test_the_profile_parses(self):
        path = Path(self.scratch) / "profile"
        path.write_text(setup.PROFILE)
        proc = subprocess.run(["/usr/sbin/apparmor_parser", "-QTK", str(path)], capture_output=True, text=True)
        self.assertEqual((proc.returncode, proc.stderr), (0, ""))

    def test_without_the_flag_nothing_loopback_is_planned(self):
        fake = self.fake()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = setup.main(["--dry-run", "--controller-key", self.key(), "--from", "127.0.0.1"], host=fake.host)
        self.assertEqual(rc, 0)
        for word in ("greybeard-x86-python", "apparmor", "loopback"):
            self.assertNotIn(word, out.getvalue())

    def test_dry_run_plans_and_changes_nothing(self):
        fake = self.fake()
        key = self.key()
        before = sorted(str(p) for p in fake.root.rglob("*"))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = setup.main(["--dry-run", "--loopback", "--controller-key", key, "--from", "192.0.2.7"],
                            host=fake.host)
        self.assertEqual(rc, 0)
        self.assertEqual(before, sorted(str(p) for p in fake.root.rglob("*")))
        for text in ("install " + setup.HELPER, "write " + setup.PROFILE_PATH, "apparmor_parser -r"):
            self.assertIn(text, out.getvalue())

    def test_apply_installs_loads_and_checks(self):
        fake, calls = self.fake(), []
        actions, refusals, notes = setup.loopback_plan(fake.host, "gbx86")
        self.assertEqual(refusals, [])
        setup.Applier(fake.host, "gbx86", run=self.ran(calls)).apply(actions)
        helper = fake.root / setup.HELPER.lstrip("/")
        self.assertEqual(helper.read_bytes(), b"#!interpreter bytes\n")
        self.assertEqual(stat.S_IMODE(helper.stat().st_mode), 0o750)
        self.assertEqual(helper.stat().st_gid, os.getgid())
        profile = fake.root / setup.PROFILE_PATH.lstrip("/")
        self.assertEqual(profile.read_text(), setup.PROFILE)
        self.assertEqual(stat.S_IMODE(profile.stat().st_mode), 0o644)
        self.assertEqual(calls[0], ["/usr/sbin/apparmor_parser", "-r", setup.PROFILE_PATH])
        self.assertEqual(calls[1][:6], ["/usr/sbin/runuser", "-u", "gbx86", "--", setup.HELPER, "-I"])

    def test_a_second_run_changes_nothing(self):
        fake, calls = self.fake(), []
        actions, _, _ = setup.loopback_plan(fake.host, "gbx86")
        setup.Applier(fake.host, "gbx86", run=self.ran(calls)).apply(actions)
        again, refusals, _ = setup.loopback_plan(fake.host, "gbx86")
        self.assertEqual(refusals, [])
        self.assertEqual([op for _, op, _ in again], ["load"])    # Only the idempotent load and check remain.

    def test_a_changed_interpreter_is_refreshed(self):
        fake, calls = self.fake(), []
        setup.Applier(fake.host, "gbx86", run=self.ran(calls)).apply(setup.loopback_plan(fake.host, "gbx86")[0])
        (fake.root / "usr/bin/python3.12").write_text("newer\n")
        again, _, _ = setup.loopback_plan(fake.host, "gbx86")
        self.assertEqual([op for _, op, _ in again], ["helper", "load"])

    def test_a_helper_that_does_not_work_refuses(self):
        fake = self.fake()
        actions, _, _ = setup.loopback_plan(fake.host, "gbx86")
        for label, namespace in ((setup.LABEL, False), ("unconfined", True)):
            with self.assertRaises(setup.Refused):
                setup.Applier(fake.host, "gbx86", run=self.ran([], label, namespace)).apply(actions)


    def only(self, fake, *extra, calls=None):
        out, err = io.StringIO(), io.StringIO()
        runner = self.ran(calls if calls is not None else [])
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                patch.object(setup.os, "getuid", return_value=0):
            rc = setup.main(["--loopback-only", *extra], host=fake.host, run=runner)
        return rc, out.getvalue(), err.getvalue()

    def lingering(self, fake, account="gbx86"):
        unit(fake.root, "var/lib/systemd/linger/" + account)

    def test_loopback_only_needs_no_key_and_leaves_an_odd_account_alone(self):
        """Munin's hand-made account has home /var/lib/gbx86: the full script refuses it, this does not."""
        fake, calls = self.fake(), []
        (fake.root / "etc/passwd").write_text(
            "root:x:0:0:root:/root:/bin/bash\ngbx86:x:%d:%d::/var/lib/gbx86:/bin/bash\n" % (os.getuid(), os.getgid()))
        self.lingering(fake)
        before = sorted(str(p) for p in fake.root.rglob("*"))
        rc, out, err = self.only(fake, "--dry-run")
        self.assertEqual((rc, err), (0, ""))
        self.assertEqual(before, sorted(str(p) for p in fake.root.rglob("*")))
        self.assertNotIn("masks (", out)
        self.assertNotIn("mask ", out)
        rc, out, err = self.only(fake, calls=calls)
        self.assertEqual((rc, err), (0, ""))
        self.assertTrue((fake.root / setup.HELPER.lstrip("/")).is_file())
        self.assertTrue((fake.root / setup.PROFILE_PATH.lstrip("/")).is_file())
        added = sorted(set(str(p) for p in fake.root.rglob("*")) - set(before))
        self.assertTrue(all("libexec" in p or "apparmor.d" in p or "/usr/local" in p for p in added), added)
        self.assertEqual(calls[0], ["/usr/sbin/apparmor_parser", "-r", setup.PROFILE_PATH])
        self.assertFalse((fake.root / "var/lib/gbx86").exists())        # No home, no layout, no masks.
        self.assertFalse((fake.root / "home/gbx86").exists())

    def test_loopback_only_refuses_a_missing_account_group_or_linger(self):
        fake = self.fake(account=None)
        rc, out, err = self.only(fake)
        self.assertEqual(rc, 1)
        self.assertIn("does not exist", err)
        self.assertIn("nothing changed", err)
        self.assertFalse((fake.root / setup.HELPER.lstrip("/")).exists())
        fake = self.fake(sub="b")
        rc, out, err = self.only(fake)                                  # Account, no linger.
        self.assertEqual(rc, 1)
        self.assertIn("not lingering", err)
        self.assertFalse((fake.root / setup.PROFILE_PATH.lstrip("/")).exists())
        self.lingering(fake)
        (fake.root / "etc/group").write_text("root:x:0:\n")            # Primary group gone.
        rc, out, err = self.only(fake)
        self.assertEqual(rc, 1)
        self.assertIn("no primary group", err)

    def test_loopback_only_refuses_a_bad_combination_and_a_missing_apparmor(self):
        fake = self.fake()
        self.lingering(fake)
        for extra in (("--loopback",), ("--controller-key", self.key()), ("--from", "127.0.0.1")):
            rc, out, err = self.only(fake, *extra)
            self.assertEqual(rc, 2, extra)
        (fake.root / "usr/sbin/apparmor_parser").unlink()
        rc, out, err = self.only(fake)
        self.assertEqual(rc, 1)
        self.assertFalse((fake.root / setup.HELPER.lstrip("/")).exists())

    def test_the_full_script_still_needs_its_key(self):
        fake = self.fake()
        with contextlib.redirect_stderr(io.StringIO()) as err:
            rc = setup.main(["--dry-run"], host=fake.host)
        self.assertEqual(rc, 2)
        self.assertIn("--controller-key", err.getvalue())

    def test_a_missing_apparmor_or_a_linked_helper_refuses_before_changing_anything(self):
        fake = self.fake()
        (fake.root / "usr/sbin/apparmor_parser").unlink()
        self.assertTrue(setup.loopback_plan(fake.host, "gbx86")[1])
        (fake.root / "usr/sbin/apparmor_parser").write_text("")
        link(fake.root, setup.HELPER.lstrip("/"), "/usr/bin/python3")
        refusals = setup.loopback_plan(fake.host, "gbx86")[1]
        self.assertTrue(any("regular file" in r for r in refusals))


if __name__ == "__main__":
    unittest.main()

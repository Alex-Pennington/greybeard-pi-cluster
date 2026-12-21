"""Offline tests for x86_stage.py and the role's bundle tasks: one check, and for a stale bundle
one upload and one unpack, whatever the bundle's file count.

x86_stage.py runs on the host. Here it runs against a temporary directory standing for the slot
account's bundles/ folder, and (when the controller's Ansible is installed) through the real role
against the local machine with HOME in a temporary directory.
"""
import contextlib
import hashlib
import io
import json
import os
import re
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import unittest
from unittest import mock  # noqa: F401
import zipfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import x86  # noqa: E402
import x86_general  # noqa: E402
import x86_stage  # noqa: E402
import test_x86_bundle as tb  # noqa: E402

ANSIBLE = Path("/opt/greybeard-admin/venv/bin/ansible-playbook")


def snapshot(root):
    """{relative path: (mode, size, mtime_ns, inode)} of everything beneath root, without following links."""
    out = {}
    for where, dirs, names in os.walk(root):
        for name in dirs + names:
            path = os.path.join(where, name)
            info = os.lstat(path)
            out[os.path.relpath(path, root)] = (info.st_mode, info.st_size, info.st_mtime_ns, info.st_ino)
    return out


class Stager(tb.X86Staged):
    """A registered x86 bundle and a temporary slot account's bundles/ folder."""

    def setUp(self):
        super().setUp()
        self.binaries = self.spec["build"]["binaries"]
        self.raw, self.digest, self.blobs = x86_general.manifest(self.bundle, self.binaries)
        self.zipsha = hashlib.sha256(self.bundle.read_bytes()).hexdigest()
        self.home = self.root / "account"
        self.dest = self.home / ".local/lib/greybeard-x86/bundles"
        self.dest.mkdir(parents=True, mode=0o700)
        self.manifest = self.root / "manifest.json"
        self.manifest.write_bytes(self.raw)
        self.pins = json.dumps(self.binaries)

    def run_stage(self, mode, archive=None, manifest=None, digest=None, zipsha=None, pins=None, root=None):
        argv = ["x86_stage.py", mode, str(root or self.dest), digest or self.digest, zipsha or self.zipsha,
                pins or self.pins]
        if mode == "stage":
            argv += [str(archive or self.bundle), str(manifest or self.manifest)]
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = x86_stage.main(argv)
        return code, out.getvalue().strip(), err.getvalue().strip()

    def staged(self):
        self.assertEqual(self.run_stage("stage")[:2], (0, "staged"))
        self.assertEqual(self.run_stage("check"), (0, "current", ""))

    def zip_with(self, members, name="other.zip"):
        path = self.root / name
        with zipfile.ZipFile(path, "w") as z:
            for item in members:
                if isinstance(item, zipfile.ZipInfo):
                    z.writestr(item, b"x")
                else:
                    z.writestr(*item)
        return path

    def manifest_for(self, blobs, binaries=None):
        binaries = self.binaries if binaries is None else binaries
        files = [dict(path=p, mode=0o500 if p in binaries else 0o400, sha256=hashlib.sha256(b).hexdigest())
                 for p, b in sorted(blobs.items())]
        raw = x86_stage.canonical(dict(files=files))
        path = self.root / "m.json"
        path.write_bytes(raw)
        return path, hashlib.sha256(raw).hexdigest()


class Staging(Stager):
    def test_nothing_staged_reads_stale(self):
        self.assertEqual(self.run_stage("check")[:2], (0, "stale: no marker"))

    def test_stage_matches_what_the_controller_extracts_and_the_launcher_accepts(self):
        self.staged()
        controller = x86_general.extract(tb.NAME)
        self.assertEqual(controller, self.digest)
        for rel in self.blobs:
            self.assertEqual((self.dest / self.digest / rel).read_bytes(), self.blobs[rel])
            self.assertEqual(stat.S_IMODE((self.dest / self.digest / rel).stat().st_mode), 0o600)
        self.assertEqual((self.dest / (self.digest + ".json")).read_bytes(), self.raw)
        with mock.patch.object(tb.slot, "BUNDLES", str(self.dest)):
            files = tb.slot.staged_bundle(self.digest)
            copy = self.root / "launcher-copy"
            tb.slot.copy_bundle(self.digest, files, str(copy))
            self.assertEqual((copy / "bin/tool").read_bytes(), tb.TOOL)
            tb.slot.remove_scratch(str(copy))

    def test_marker_records_the_zip_the_manifest_and_the_pins(self):
        self.staged()
        marker = json.loads((self.dest / (self.digest + ".ok")).read_text())
        self.assertEqual(marker["zip"], self.zipsha)
        self.assertEqual(marker["manifest"], self.digest)
        self.assertEqual(marker["pins"], hashlib.sha256(x86_stage.canonical(self.binaries)).hexdigest())

    def test_a_current_stage_is_left_alone_by_the_check(self):
        self.staged()
        before = snapshot(self.dest)
        for _ in range(3):
            self.assertEqual(self.run_stage("check"), (0, "current", ""))
        self.assertEqual(snapshot(self.dest), before)

    def test_a_leftover_upload_and_temporary_trees_do_not_make_it_stale_and_are_tidied(self):
        self.staged()
        (self.dest / ".x-abandoned").mkdir()
        (self.dest / ".old-abandoned").mkdir()
        self.assertEqual(self.run_stage("check")[1], "current")
        self.assertEqual(self.run_stage("stage")[:2], (0, "staged"))
        self.assertEqual(sorted(p.name for p in self.dest.iterdir()),
                         sorted([self.digest, self.digest + ".json", self.digest + ".ok"]))

    def test_uploads_named_by_the_role_are_removed_after_a_stage(self):
        up_zip, up_json = self.dest / (".up-" + self.digest + ".zip"), self.dest / (".up-" + self.digest + ".json")
        shutil.copy(self.bundle, up_zip)
        shutil.copy(self.manifest, up_json)
        self.assertEqual(self.run_stage("stage", up_zip, up_json)[:2], (0, "staged"))
        self.assertFalse(up_zip.exists() or up_json.exists())

    def test_a_refused_stage_removes_the_upload_too(self):
        up_zip = self.dest / (".up-" + self.digest + ".zip")
        shutil.copy(self.bundle, up_zip)
        self.assertEqual(self.run_stage("stage", up_zip, zipsha="0" * 64)[0], 1)
        self.assertFalse(up_zip.exists())


class Stale(Stager):
    def test_a_missing_file_is_stale_and_restaged(self):
        self.staged()
        (self.dest / self.digest / "design").exists()
        (self.dest / self.digest / "verify_task.py").unlink()
        self.assertEqual(self.run_stage("check")[1], "stale: missing file verify_task.py")
        self.staged()
        self.assertTrue((self.dest / self.digest / "verify_task.py").is_file())

    def test_a_changed_file_is_stale_and_restaged(self):
        self.staged()
        target = self.dest / self.digest / "bin/tool"
        target.write_bytes(b"tampered")
        self.assertEqual(self.run_stage("check")[1], "stale: changed bin/tool")
        self.staged()
        self.assertEqual(target.read_bytes(), tb.TOOL)

    def test_a_changed_file_of_the_same_size_is_found(self):
        self.staged()
        target = self.dest / self.digest / "verify_task.py"
        data = target.read_bytes()
        target.write_bytes(bytes([data[0] ^ 1]) + data[1:])
        self.assertTrue(self.run_stage("check")[1].startswith("stale: changed"))

    def test_an_extra_file_a_link_and_a_special_file_are_stale(self):
        self.staged()
        top = self.dest / self.digest
        (top / "extra").write_bytes(b"x")
        self.assertEqual(self.run_stage("check")[1], "stale: extra file extra")
        (top / "extra").unlink()
        (top / "link").symlink_to("verify_task.py")
        self.assertEqual(self.run_stage("check")[1], "stale: symlink link")
        (top / "link").unlink()
        os.mkfifo(top / "fifo")
        self.assertEqual(self.run_stage("check")[1], "stale: special file fifo")
        (top / "fifo").unlink()
        self.assertEqual(self.run_stage("check")[1], "current")

    def test_a_file_replaced_by_a_link_is_stale(self):
        self.staged()
        target = self.dest / self.digest / "verify_task.py"
        real = self.root / "elsewhere"
        real.write_bytes(target.read_bytes())
        target.unlink()
        target.symlink_to(real)
        self.assertEqual(self.run_stage("check")[1], "stale: symlink verify_task.py")

    def test_a_linked_bundle_directory_is_stale(self):
        self.staged()
        real = self.root / "real"
        os.rename(self.dest / self.digest, real)
        (self.dest / self.digest).symlink_to(real)
        self.assertEqual(self.run_stage("check")[1], "stale: not a directory")

    def test_a_changed_manifest_or_marker_is_stale(self):
        self.staged()
        manifest = self.dest / (self.digest + ".json")
        manifest.write_bytes(self.raw + b" ")
        self.assertTrue(self.run_stage("check")[1].startswith("stale: manifest"))
        self.staged()
        (self.dest / (self.digest + ".ok")).unlink()
        self.assertEqual(self.run_stage("check")[1], "stale: no marker")

    def test_a_new_zip_pin_or_binary_pin_is_stale(self):
        self.staged()
        self.assertEqual(self.run_stage("check", zipsha="1" * 64)[1], "stale: marker differs")
        other = json.dumps({"bin/tool": "2" * 64})
        self.assertEqual(self.run_stage("check", pins=other)[1], "stale: marker differs")

    def test_a_partial_stage_with_no_marker_is_stale(self):
        (self.dest / self.digest / "bin").mkdir(parents=True)
        (self.dest / self.digest / "bin/tool").write_bytes(tb.TOOL)
        self.assertEqual(self.run_stage("check")[1], "stale: no marker")


class Refusals(Stager):
    def refused(self, code_out_err, text):
        code, out, err = code_out_err
        self.assertEqual((code, out), (1, ""))
        self.assertIn(text, err)

    def test_a_hash_mismatch_is_refused_and_leaves_the_old_stage_intact(self):
        self.staged()
        before = snapshot(self.dest)
        bad = self.zip_with([("bin/tool", tb.TOOL), ("verify_task.py", "raise SystemExit(1)\n"),
                             ("conformance/run_line.py", "print('ok')\n")])
        self.refused(self.run_stage("stage", archive=bad, zipsha=hashlib.sha256(bad.read_bytes()).hexdigest()),
                     "archive file differs from the manifest: verify_task.py")
        self.assertEqual(snapshot(self.dest), before)
        self.assertEqual(self.run_stage("check")[1], "current")

    def test_a_zip_that_is_not_the_pinned_one_is_refused(self):
        self.staged()
        before = snapshot(self.dest)
        other = self.zip_with([("bin/tool", tb.TOOL)])
        self.refused(self.run_stage("stage", archive=other), "archive differs from the registry pin")
        self.assertEqual(snapshot(self.dest), before)

    def test_a_hash_mismatch_on_a_first_stage_leaves_nothing_behind(self):
        bad = self.zip_with([("bin/tool", b"swapped"), ("verify_task.py", "raise SystemExit(0)\n"),
                             ("conformance/run_line.py", "print('ok')\n")])
        self.refused(self.run_stage("stage", archive=bad, zipsha=hashlib.sha256(bad.read_bytes()).hexdigest()),
                     "archive file differs from the manifest: bin/tool")
        self.assertEqual(list(self.dest.iterdir()), [])

    def test_a_manifest_that_does_not_hash_to_the_digest_is_refused(self):
        wrong = self.root / "wrong.json"
        wrong.write_bytes(self.raw + b" ")
        self.refused(self.run_stage("stage", manifest=wrong), "manifest differs from the approved digest")
        self.assertEqual(list(self.dest.iterdir()), [])

    def test_a_path_escape_member_is_refused(self):
        for name in ("../escape", "a/../../escape", "/etc/passwd", "a//b", "./a", ".hidden", "a/", "a b"):
            with self.subTest(name=name):
                archive = self.zip_with([("bin/tool", tb.TOOL), (name, b"x")])
                blobs = {"bin/tool": tb.TOOL, name: b"x"}
                path, digest = self.manifest_for({k: v for k, v in blobs.items() if x86_stage.path_ok(k)})
                code, out, err = self.run_stage("stage", archive=archive, manifest=path, digest=digest,
                                                zipsha=hashlib.sha256(archive.read_bytes()).hexdigest())
                self.assertEqual((code, out), (1, ""))
                self.assertIn("archive path", err)
                self.assertEqual(list(self.dest.iterdir()), [])
                self.assertFalse((self.root / "escape").exists())

    def test_a_manifest_path_that_escapes_is_refused(self):
        for name in ("../escape", "/abs", "a/../b", "a//b"):
            with self.subTest(name=name):
                raw = x86_stage.canonical(dict(files=[dict(path=name, mode=0o400, sha256="0" * 64)]))
                path = self.root / "bad.json"
                path.write_bytes(raw)
                self.refused(self.run_stage("stage", manifest=path, digest=hashlib.sha256(raw).hexdigest()),
                             "manifest entry malformed")

    def test_a_symlink_member_is_refused(self):
        info = zipfile.ZipInfo("verify_task.py")
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
        archive = self.zip_with([("bin/tool", tb.TOOL), info])
        path, digest = self.manifest_for({"bin/tool": tb.TOOL, "verify_task.py": b"x"})
        self.refused(self.run_stage("stage", archive=archive, manifest=path, digest=digest,
                                    zipsha=hashlib.sha256(archive.read_bytes()).hexdigest()),
                     "archive link or special member verify_task.py")
        self.assertEqual(list(self.dest.iterdir()), [])

    def test_a_directory_member_a_duplicate_and_an_unlisted_or_missing_file_are_refused(self):
        sha = lambda a: hashlib.sha256(a.read_bytes()).hexdigest()  # noqa: E731
        base = {"bin/tool": tb.TOOL, "verify_task.py": b"x"}
        path, digest = self.manifest_for(base)
        directory = self.zip_with([("bin/tool", tb.TOOL), ("verify_task.py", b"x"), ("sub/", b"")], "d.zip")
        self.refused(self.run_stage("stage", archive=directory, manifest=path, digest=digest, zipsha=sha(directory)),
                     "archive path sub/")
        extra = self.zip_with([("bin/tool", tb.TOOL), ("verify_task.py", b"x"), ("more.py", b"y")], "e.zip")
        self.refused(self.run_stage("stage", archive=extra, manifest=path, digest=digest, zipsha=sha(extra)),
                     "archive has a file the manifest does not list: more.py")
        short = self.zip_with([("bin/tool", tb.TOOL)], "s.zip")
        self.refused(self.run_stage("stage", archive=short, manifest=path, digest=digest, zipsha=sha(short)),
                     "archive lacks verify_task.py")
        self.assertEqual(list(self.dest.iterdir()), [])

    def test_a_file_inside_another_files_path_is_refused(self):
        raw = x86_stage.canonical(dict(files=[dict(path="a", mode=0o400, sha256="0" * 64),
                                              dict(path="a/b", mode=0o400, sha256="0" * 64)]))
        path = self.root / "nest.json"
        path.write_bytes(raw)
        self.refused(self.run_stage("stage", manifest=path, digest=hashlib.sha256(raw).hexdigest(),
                                    pins="{}"), "file inside another file: a/b")

    def test_binary_pins_and_modes_are_held(self):
        # A pinned binary missing from the manifest, or hashing to something else, or not 0500.
        self.refused(self.run_stage("stage", pins=json.dumps(dict(self.binaries, **{"bin/absent": "3" * 64}))),
                     "pinned binary missing: bin/absent")
        self.refused(self.run_stage("stage", pins=json.dumps({"bin/tool": "3" * 64})),
                     "pinned binary differs from its pin: bin/tool")
        self.refused(self.run_stage("stage", pins="{}"), "mode differs from the pins: bin/tool")
        self.assertEqual(list(self.dest.iterdir()), [])

    def test_modes_other_than_the_two_allowed_are_refused(self):
        raw = x86_stage.canonical(dict(files=[dict(path="a", mode=0o755, sha256="0" * 64)]))
        path = self.root / "mode.json"
        path.write_bytes(raw)
        self.refused(self.run_stage("stage", manifest=path, digest=hashlib.sha256(raw).hexdigest(), pins="{}"),
                     "mode not allowed: a")

    def test_oversize_members_are_refused(self):
        small = dict(FILE_MAX=8)
        with mock.patch.multiple(x86_stage, **small):
            self.refused(self.run_stage("stage"), "archive file oversize")
        with mock.patch.multiple(x86_stage, TOTAL_MAX=40):
            self.refused(self.run_stage("stage"), "archive oversize")
        with mock.patch.multiple(x86_stage, FILES_MAX=2):
            self.refused(self.run_stage("stage"), "manifest malformed")

    def test_a_tampered_stage_is_replaced_whole_and_nothing_is_left_beside_it(self):
        self.staged()
        (self.dest / self.digest / "bin/tool").write_bytes(b"tampered")
        (self.dest / self.digest / "stray").write_bytes(b"x")
        self.staged()
        self.assertFalse((self.dest / self.digest / "stray").exists())
        self.assertEqual(sorted(p.name for p in self.dest.iterdir()),
                         sorted([self.digest, self.digest + ".json", self.digest + ".ok"]))

    def test_usage_errors_exit_two(self):
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(x86_stage.main(["x86_stage.py", "stage", "a"]), 2)
            self.assertEqual(x86_stage.main(["x86_stage.py", "check", "a", "b", "c", "d", "e", "f"]), 2)


class Controller(Stager):
    def test_every_registered_x86_bundle_is_passed_to_the_role_with_its_pins(self):
        staged = x86_general.staged()
        self.assertEqual(len(staged), 1)
        item = staged[0]
        self.assertEqual(item["sha"], self.digest)
        self.assertEqual(item["zip_sha"], self.zipsha)
        self.assertEqual(Path(item["zip"]).read_bytes(), self.bundle.read_bytes())
        self.assertEqual(json.loads(item["binaries"]), self.binaries)
        self.assertEqual(Path(item["manifest"]).read_bytes(), self.raw)
        # The stager accepts exactly what the controller hands the role.
        code, out, _ = self.run_stage("stage", archive=item["zip"], manifest=item["manifest"], digest=item["sha"],
                                      zipsha=item["zip_sha"], pins=item["binaries"])
        self.assertEqual((code, out), (0, "staged"))

    def test_the_stager_is_covered_by_the_role_through_its_literal_not_the_role_tuple(self):
        # x86.py is untouched: x86_stage.py is not in ROLE, so no worker digest or request pin moves.
        # The role file, which is in ROLE, holds the stager's SHA-256 and the role refuses any other.
        self.assertNotIn("x86_stage.py", x86.ROLE)
        self.assertIn("x86_role.yml", x86.ROLE)
        literal = re.search(r'x86_stager_sha256: "([0-9a-f]{64})"', (HERE / "x86_role.yml").read_text())[1]
        self.assertEqual(literal, hashlib.sha256((HERE / "x86_stage.py").read_bytes()).hexdigest())

    def test_a_stager_change_without_a_role_change_fails_the_literal(self):
        text = (HERE / "x86_role.yml").read_text()
        changed = hashlib.sha256((HERE / "x86_stage.py").read_bytes() + b"#").hexdigest()
        self.assertNotIn(changed, text)


class RoleText(unittest.TestCase):
    text = (HERE / "x86_role.yml").read_text()

    def test_no_task_walks_the_files(self):
        # Staging is a fixed number of tasks per bundle: no copy of a directory tree, no per-file loop.
        self.assertNotIn("item.dir", self.text)
        self.assertNotIn('src: "{{ item.dir }}/"', self.text)
        self.assertIn("x86_stager_sha256", self.text)
        self.assertNotIn("find:", self.text)
        self.assertNotIn("with_fileglob", self.text)

    def test_every_bundle_is_checked_and_only_stale_ones_are_uploaded_and_unpacked(self):
        self.assertIn('loop: "{{ x86_bundles }}"', self.text)
        self.assertEqual(self.text.count('loop: "{{ bundles_to_stage }}"'), 3)
        self.assertIn("rejectattr('stdout', 'match', 'current')", self.text)
        for word in ("systemd-run", "become: true", "sudo"):
            self.assertNotIn(word, self.text)

    def test_the_account_runs_the_hosts_python_isolated_and_only_after_the_hash_check(self):
        self.assertEqual(self.text.count("/usr/bin/python3 -I -B .local/lib/greybeard-x86/x86_stage.py"), 2)
        self.assertLess(self.text.index("stager.stat.checksum == x86_stager_sha256"),
                        self.text.index("x86_stage.py check"))


@unittest.skipUnless(ANSIBLE.exists(), "the controller's Ansible is not installed")
class Role(Stager):
    """The real role, against this machine, as an unprivileged account whose home is a temp folder."""

    def setUp(self):
        super().setUp()
        self.inventory = self.root / "inventory"
        self.inventory.write_text("[x86]\nlocalhost ansible_connection=local ansible_python_interpreter=/usr/bin/python3\n")
        self.vars = self.root / "vars.json"
        self.items = x86_general.staged()
        self.vars.write_text(json.dumps(dict(x86_bundles=self.items, x86_caps={}, x86_slots=1)))
        # Local connection runs relative paths from the playbook's directory, as SSH runs them from
        # the account's home: copy the role's files into a temporary tree and make that the home.
        play = self.root / "play"
        for name in ("x86_role.yml", "x86_worker.py", "x86_task.py", "x86_stage.py"):
            (play / "provision").mkdir(parents=True, exist_ok=True)
            shutil.copy(HERE / name, play / "provision" / name)
        for rel in ("cluster/rehearse.py", "reference/pilot.py", "reference/audit.py"):
            (play / rel).parent.mkdir(exist_ok=True)
            shutil.copy(HERE / ".." / rel, play / rel)
        self.home = play / "provision"
        self.account = self.home / ".local/lib/greybeard-x86"

    def play(self):
        env = dict(os.environ, HOME=str(self.home), ANSIBLE_CONFIG=str(HERE / "ansible.cfg"),
                   ANSIBLE_HOME=str(self.root / "ansible-home"), ANSIBLE_LOCAL_TEMP=str(self.root / "ansible-tmp"),
                   ANSIBLE_NOCOLOR="1", TMPDIR=str(self.root))
        proc = subprocess.run([str(ANSIBLE), "-i", str(self.inventory), str(self.home / "x86_role.yml"),
                               "-e", "@" + str(self.vars)], cwd=self.home, env=env, capture_output=True,
                              text=True, timeout=300)
        return proc.returncode, proc.stdout + proc.stderr

    @staticmethod
    def recap(text):
        line = next(l for l in text.splitlines() if l.startswith("localhost") and "ok=" in l)
        return {k: int(v) for k, v in re.findall(r"(\w+)=(\d+)", line)}

    def test_apply_stages_then_is_a_noop_then_restages_tampering(self):
        code, text = self.play()
        self.assertEqual(code, 0, text)
        digest = self.items[0]["sha"]
        bundles = self.account / "bundles"
        self.assertEqual(self.run_stage("check", root=bundles)[1], "current")
        self.assertEqual(sorted(p.name for p in bundles.iterdir()), sorted([digest, digest + ".json", digest + ".ok"]))
        tasks = text.count("TASK [")
        before = snapshot(bundles)
        # A second apply changes nothing in the staging folder and uploads and unpacks nothing.
        code, again = self.play()
        self.assertEqual(code, 0, again)
        self.assertEqual(snapshot(bundles), before)
        self.assertEqual(self.recap(again)["changed"], 0, again)
        self.assertEqual(self.recap(again)["failed"], 0)
        self.assertEqual(tasks, again.count("TASK ["))
        # A tampered file and a partial stage are both staged again.
        (bundles / digest / "bin/tool").write_bytes(b"tampered")
        (bundles / digest / "verify_task.py").unlink()
        code, third = self.play()
        self.assertEqual(code, 0, third)
        self.assertEqual(self.run_stage("check", root=bundles)[1], "current")
        self.assertEqual((bundles / digest / "bin/tool").read_bytes(), tb.TOOL)
        self.assertTrue((bundles / digest / "verify_task.py").is_file())

    def test_a_stager_that_does_not_hash_to_the_literal_is_never_run(self):
        self.vars.write_text(json.dumps(dict(x86_bundles=self.items, x86_caps={}, x86_slots=1,
                                             x86_stager_sha256="5" * 64)))
        code, text = self.play()
        self.assertNotEqual(code, 0)
        self.assertIn("does not hash to the role's reviewed literal", text)
        self.assertFalse((self.account / "bundles").joinpath(self.items[0]["sha"] + ".ok").exists())

    def test_a_refused_zip_fails_the_host_and_keeps_the_old_stage(self):
        self.assertEqual(self.play()[0], 0)
        bundles = self.account / "bundles"
        before = snapshot(bundles)
        bad = dict(self.items[0], zip_sha="4" * 64)
        self.vars.write_text(json.dumps(dict(x86_bundles=[bad], x86_caps={}, x86_slots=1)))
        code, text = self.play()
        self.assertNotEqual(code, 0)
        self.assertIn("refused", text)
        after = snapshot(bundles)
        self.assertEqual({k: v for k, v in after.items() if not k.startswith(".up-")}, before)


if __name__ == "__main__":
    unittest.main()

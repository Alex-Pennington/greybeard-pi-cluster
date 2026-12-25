"""One ssh connection per board for a general play (manage.play), against sshd on 127.0.0.1.

Each board is an sshd of this user with its own host key. The inventory is the real inventory.py; only the
address and the port are replaced. The worker is a stand-in that sleeps and packs a receipt. The tests that
need Ansible run where the controller's venv, PATH or GREYBEARD_ANSIBLE has it; the others use a small
playbook stand-in that runs ssh with the options in the order Ansible gives them.
"""
import base64
import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import general_flow as flow
import general_job as job
import inventory
import manage

HERE = Path(__file__).resolve().parent
SSHD = "/usr/sbin/sshd"
ANSIBLE = os.environ.get("GREYBEARD_ANSIBLE") or next(
    (p for p in (str(manage.POOL / "venv/bin/ansible-playbook"), "/opt/greybeard-admin/venv/bin/ansible-playbook")
     if os.access(p, os.X_OK)), None) or shutil.which("ansible-playbook")

INVENTORY = '''#!/usr/bin/env python3
"""The real inventory of these records, with each board moved to its sshd on this host."""
import importlib.util, json, pathlib
here = pathlib.Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("real", here / "real_inventory.py")
real = importlib.util.module_from_spec(spec); spec.loader.exec_module(real)
out = real.inventory()
for name, port in json.loads((here / "ports.json").read_text()).items():
    out["_meta"]["hostvars"][name].update(ansible_host="127.0.0.1", ansible_port=port)
print(json.dumps(out))
'''

WORKER = '''
import hashlib, json, os, pathlib, shutil, sys, time, zipfile
action, token, name, boot, digest, raw = sys.argv[1:]
slot = pathlib.Path("/run/user/%d/gb-general-%s" % (os.getuid(), hashlib.md5((token + name).encode()).hexdigest()))
if action == "cleanup":
    shutil.rmtree(slot, ignore_errors=True)
elif action == "reserve":
    slot.mkdir(mode=0o700, exist_ok=True)
    print(slot)
else:
    time.sleep(json.loads(raw)["seconds"])
    with zipfile.ZipFile(slot / "receipt.zip", "w") as z:
        z.writestr("metrics.json", "{}")
'''

# Runs three ssh and one sftp for each board, one after the other, as Ansible orders their options.
PLAYBOOK = '''#!/usr/bin/python3 -B
import json, os, shlex, subprocess, sys, time
sys.path.insert(0, HERE)
args = sys.argv[1:]
extra = {}
for flag, value in zip(args, args[1:]):
    if flag == "-e" and value.startswith("{"):
        extra.update(json.loads(value))
inv = json.loads(subprocess.check_output([sys.executable, "-B", os.path.join(HERE, "inventory.py")]))
common = inv["workers"]["vars"]
names = open(args[args.index("--limit") + 1][1:]).read().split()
wait = json.load(open(os.path.join(HERE, "wait.json")))
code = 0
for name in names:
    host = inv["_meta"]["hostvars"][name]
    options = shlex.split(extra.get("ansible_ssh_args", common["ansible_ssh_args"])) + [
        "-oPort=%d" % host["ansible_port"], "-oIdentityFile=" + common["ansible_ssh_private_key_file"],
        "-oUser=" + common["ansible_user"]] + shlex.split(host["ansible_ssh_common_args"]) + shlex.split(
        os.environ["ANSIBLE_SSH_EXTRA_ARGS"])
    bad = 0
    for command in ["true", "true", "sleep %s" % wait]:
        bad = bad or subprocess.call(["ssh"] + options + ["127.0.0.1", command], stdin=subprocess.DEVNULL)
    bad = bad or subprocess.run(["sftp", "-b", "-"] + options + ["127.0.0.1"], input=b"pwd\\n").returncode
    print("%s : ok=%d changed=0 unreachable=%d failed=0" % (name, not bad, bool(bad)), flush=True)
    code = code or bad
sys.exit(4 if code else 0)
'''


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@unittest.skipUnless(os.path.exists(SSHD) and shutil.which("ssh-keygen") and os.path.isdir(manage.SOCKET_HOME),
                     "no sshd or no /run/user folder on this host")
class Rig(unittest.TestCase):
    boards = 2
    ansible = None

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="share-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.code = self.tmp / "provision"
        self.code.mkdir()
        for file in ("general.yml", "verify.yml", "power_window.py", "ansible.cfg", "dispatch.cfg"):
            shutil.copy(HERE / file, self.code)
        shutil.copy(HERE / "inventory.py", self.code / "real_inventory.py")
        (self.code / "inventory.py").write_text(INVENTORY)
        (self.code / "inventory.py").chmod(0o700)
        (self.code / "general_worker.py").write_text(WORKER)
        self.pool = self.tmp / "local/controller"
        for folder in (self.pool / "enrolled", self.pool / "venv/bin"):
            folder.mkdir(parents=True, mode=0o700)
        self.key("id")
        user = subprocess.check_output(["id", "-un"], text=True).strip()
        (self.tmp / "local/station").write_text("%s@127.0.0.1\n%s\nx\n" % (user, self.tmp / "id"))
        self.names, self.ports, self.servers, self.logs = [], {}, {}, {}
        for index in range(self.boards):
            self.board(index)
        (self.code / "ports.json").write_text(json.dumps(self.ports))
        self.wait(0)
        program = self.pool / "venv/bin/ansible-playbook"
        if self.ansible:
            program.symlink_to(self.ansible)
        else:
            program.write_text(PLAYBOOK.replace("HERE", repr(str(self.code))))
            program.chmod(0o700)
        # The folder of this test's sockets, told from any other play's on this host.
        self.home = tempfile.mkdtemp(prefix="t", dir="/run/user/%d" % os.geteuid())
        self.addCleanup(shutil.rmtree, self.home, True)
        for p in (patch.object(manage, "HERE", self.code), patch.object(manage, "ROOT", self.tmp),
                  patch.object(manage, "POOL", self.pool), patch.object(manage, "SOCKET_HOME", self.home)):
            p.start()
            self.addCleanup(p.stop)
        self.count = 0

    def key(self, name):
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(self.tmp / name)], check=True)
        return (self.tmp / (name + ".pub")).read_text()

    def board(self, index):
        mac = "02:00:00:00:00:%02x" % index
        name = inventory.node_name(mac)
        kind, raw = self.key(name).split()[:2]
        digest = base64.b64encode(hashlib.sha256(base64.b64decode(raw)).digest()).decode().rstrip("=")
        record = self.pool / "enrolled" / (name + ".json")
        record.write_text(json.dumps(dict(name=name, mac=mac, address="10.0.0.%d" % (index + 1),
                                          ssh=kind + " " + raw, digest="SHA256:" + digest)))
        record.chmod(0o600)
        self.names.append(name)
        self.ports[name], self.logs[name] = free_port(), self.tmp / (name + ".log")
        self.serve(name)

    def serve(self, name, key=None):
        conf = self.tmp / (name + ".conf")
        conf.write_text("ListenAddress 127.0.0.1\nPort %d\nHostKey %s\nAuthorizedKeysFile %s\nStrictModes no\n"
                        "PidFile none\nUsePAM no\nPasswordAuthentication no\nKbdInteractiveAuthentication no\n"
                        "Subsystem sftp internal-sftp\n" % (self.ports[name], self.tmp / (key or name), self.tmp / "id.pub"))
        server = subprocess.Popen([SSHD, "-D", "-f", str(conf), "-E", str(self.logs[name])], start_new_session=True)
        self.servers[name] = server
        self.addCleanup(self.stop, server)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            try:
                return socket.create_connection(("127.0.0.1", self.ports[name]), 1).close()
            except OSError:
                time.sleep(.02)
        self.fail("sshd did not start")

    def stop(self, server):
        if server.poll() is None:
            server.kill()
        server.wait()

    def wait(self, seconds):
        (self.code / "wait.json").write_text(json.dumps(seconds))

    def run_play(self, what="general", halt=None, seconds=None, action="reserve", names=None):
        names = names or self.names
        self.count += 1
        folder = self.tmp / ("wave-%04d" % self.count)
        folder.mkdir()
        self.folder = folder
        bundle = self.tmp / "bundle.zip"
        if not bundle.exists():
            bundle.write_bytes(os.urandom(200000))
        ticket = hashlib.md5(str(self.tmp).encode()).hexdigest()
        slots = [Path("/run/user/%d/gb-general-%s" % (os.getuid(), hashlib.md5((ticket + n).encode()).hexdigest()))
                 for n in names]
        for slot in slots:
            self.addCleanup(shutil.rmtree, slot, True)
        (folder / "plan").write_text(json.dumps(dict(
            action=action, ticket=ticket, artifact="0" * 64, bundle=str(bundle),
            assignments={n: dict(boot="b", seconds=seconds[n] if seconds else 0) for n in names})))
        return manage.play(what, sorted(names), folder, ("-e", "@" + str(folder / "plan")), halt=halt)

    def connections(self, name):
        return self.logs[name].read_text().count("Accepted publickey")

    def left(self):
        """Processes that hold a socket path of this test, and what is left in the folder of its sockets."""
        found = []
        for entry in Path("/proc").iterdir():
            try:
                if entry.name.isdigit() and self.home.encode() in (entry / "cmdline").read_bytes():
                    found.append((entry / "cmdline").read_bytes())
            except OSError:
                pass
        return found, os.listdir(self.home)

    def master(self):
        """Wait for a connection that has left the play's process group."""
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            if any(b"[mux]" in line for line in self.left()[0]):
                return
            time.sleep(.02)
        self.fail("no shared connection was opened")


class Sharing(Rig):
    def test_one_connection_per_board_and_nothing_left_after_a_normal_end(self):
        self.assertEqual(sorted(self.run_play()), sorted(self.names))
        self.assertEqual([self.connections(n) for n in self.names], [1, 1])
        self.assertEqual(self.left(), ([], []))
        self.run_play()                                     # A later play opens its own.
        self.assertEqual([self.connections(n) for n in self.names], [2, 2])

    def test_only_the_general_play_shares(self):
        for count, what in enumerate(("verify", "general_stop"), 1):
            self.assertEqual(sorted(self.run_play(what)), sorted(self.names))
            self.assertEqual([self.connections(n) for n in self.names], [4 * count] * 2)

    def test_a_wrong_host_key_is_refused(self):
        bad, good = self.names
        self.stop(self.servers[bad])
        self.key("other")
        self.serve(bad, "other")
        for _ in range(2):          # The refused board leaves nothing that a second play would go through.
            self.assertEqual(list(self.run_play()), [good])
        self.assertIn("Host key verification failed", (self.folder / "log").read_text())
        self.assertEqual(self.connections(bad), 0)
        self.assertEqual(self.left(), ([], []))

    def test_nothing_is_left_after_a_halt(self):
        halt = threading.Event()
        self.wait(60)
        done = []
        thread = threading.Thread(target=lambda: done.append(self.run_play(halt=halt)))
        thread.start()
        self.master()
        halt.set()
        thread.join(30)
        self.assertEqual(done, [{}])
        self.assertEqual(self.left(), ([], []))

    def test_nothing_is_left_after_a_timeout(self):
        self.wait(60)
        real, clock = subprocess.run, time.monotonic

        def late(cmd, **kwargs):    # The play's own 4500 s, shortened. subprocess.run ends ansible-playbook only.
            if kwargs.get("timeout") == 4500:
                kwargs["timeout"] = 2
            return real(cmd, **kwargs)
        for halt in (None, threading.Event()):
            began = clock()
            halted = manage.halted_run
            with patch("subprocess.run", late), \
                    patch.object(manage, "halted_run", lambda cmd, env, log, timeout, halt: halted(cmd, env, log, 2, halt)), \
                    self.assertRaises(subprocess.TimeoutExpired):
                self.run_play(halt=halt)
            self.assertEqual(self.connections(self.names[0]) + self.connections(self.names[1]), 1 if halt is None else 2)
            self.assertEqual(self.left(), ([], []))
            self.assertLess(clock() - began, 20)

    def test_a_board_that_went_silent_does_not_hold_the_next_play(self):
        self.wait(60)
        halt, done = threading.Event(), []
        thread = threading.Thread(target=lambda: done.append(self.run_play(halt=halt)))
        thread.start()
        self.master()
        bad, good = sorted(self.names)
        # The board stops answering, its connection still open: neither sshd nor the session's process runs.
        children = subprocess.run(["pgrep", "-f", "sshd.*" + str(self.tmp / bad) + ".conf"], capture_output=True,
                                  text=True).stdout.split()
        self.addCleanup(lambda: [subprocess.run(["kill", "-CONT", p], stderr=subprocess.DEVNULL) for p in children])
        self.assertTrue(children)
        for pid in children:
            os.kill(int(pid), signal.SIGSTOP)
        halt.set()
        thread.join(30)
        self.assertEqual(self.left(), ([], []))
        self.wait(0)
        began = time.monotonic()
        self.assertEqual(list(self.run_play()), [good])     # ConnectTimeout, as without sharing.
        self.assertLess(time.monotonic() - began, 40)
        self.assertEqual(self.left(), ([], []))


@unittest.skipUnless(os.path.isdir(manage.SOCKET_HOME), "no /run/user folder on this host")
class Socket(unittest.TestCase):
    def command(self, what, home=None):
        """The command and the environment manage.play would start."""
        seen = []

        def run(cmd, **kwargs):
            folder = next((a.split("ControlPath=")[1].split("/%r")[0] for a in cmd if "ControlPath=" in a), None)
            seen.extend((cmd, folder and (os.stat(folder).st_mode & 0o7777, os.stat(folder).st_uid), kwargs["env"]))
            raise OSError("stop here")
        with tempfile.TemporaryDirectory() as tmp, patch.object(manage, "roster", return_value={"a": {}}), \
                patch.object(manage, "SOCKET_HOME", home or manage.SOCKET_HOME), \
                patch("subprocess.run", run), self.assertRaises(OSError):
            manage.play(what, ["a"], Path(tmp))
        return seen

    def test_the_setting_is_given_to_the_two_general_plays_only(self):
        waves = ("general", "general_slots")        # Each play has its own folder: two on one board share nothing.
        with tempfile.TemporaryDirectory(prefix="t", dir=manage.SOCKET_HOME) as home:
            for what in waves:
                cmd, folder, env = self.command(what, home)
                self.assertEqual(folder, (0o700, os.geteuid()))
                self.assertEqual(env["PYTHONUNBUFFERED"], "1")
                args = json.loads(cmd[-1])["ansible_ssh_args"]
                self.assertIn("-oControlMaster=auto -oControlPersist=60 -oControlPath=" + home + "/gb-ssh-", args)
                self.assertTrue(args.endswith("/%r@%k"))
                self.assertEqual(os.listdir(home), [])
            for file in HERE.glob("*.yml"):
                if file.stem not in waves:
                    self.assertNotIn("Control", " ".join(self.command(file.stem, home)[0]), file.stem)

    def test_it_starts_with_the_inventorys_own_arguments(self):
        self.assertIn('"ansible_ssh_args": "%s",' % manage.SSH_ARGS, (HERE / "inventory.py").read_text())

    def test_the_longest_socket_path_fits(self):
        name = "/" + "u" * 32 + "@" + inventory.node_name("02:00:00:00:00:01")
        folder = manage.socket_folder()
        self.addCleanup(shutil.rmtree, folder, True)
        self.assertLessEqual(len(folder + name) + len("." + "x" * 16) + 1, 108)
        # At the limit: the longest folder accepted still binds under the name ssh uses, one more byte is refused.
        with tempfile.TemporaryDirectory(prefix="t", dir=manage.SOCKET_HOME) as base:
            # The bytes this folder leaves free go into the name.
            home, spare = base, manage.SOCKET_PATH_MAX - manage.SOCKET_NAME_MAX - len("/gb-ssh-12345678/") - len(base)
            name += "u" * spare
            os.mkdir(home + "h" * (spare + 1), 0o700)
            self.addCleanup(os.rmdir, home + "h" * (spare + 1))
            with patch.object(manage, "SOCKET_HOME", home):
                longest = manage.socket_folder() + name + "." + "x" * 16
            with socket.socket(socket.AF_UNIX) as s:
                s.bind(longest)
            with patch.object(manage, "SOCKET_HOME", home + "h" * (spare + 1)):
                self.assertIsNone(manage.socket_folder())

    def test_each_play_has_its_own_folder(self):
        one, two = manage.socket_folder(), manage.socket_folder()
        manage.end_sharing(one)
        self.assertFalse(os.path.exists(one))
        self.assertTrue(os.path.isdir(two))
        manage.end_sharing(two)
        self.assertFalse(os.path.exists(two))

    def test_a_process_forked_while_the_others_are_ended_is_ended_too(self):
        folder, started, kill = manage.socket_folder(), [], os.kill

        def start():
            started.append(subprocess.Popen(["/bin/sh", "-c", "sleep 30; :", folder], start_new_session=True))

        def late(pid, how):
            if len(started) == 1:
                start()
            kill(pid, how)
            next(p for p in started if p.pid == pid).wait()
        start()
        with patch("os.kill", late):
            manage.end_sharing(folder)
        self.addCleanup(lambda: [p.kill() for p in started if p.poll() is None])
        self.assertEqual([p.poll() for p in started], [-signal.SIGKILL] * 2)

    def test_without_a_private_folder_nothing_is_shared(self):
        with tempfile.TemporaryDirectory(prefix="t", dir=manage.SOCKET_HOME) as home:
            os.chmod(home, 0o750)
            self.assertNotIn("Control", " ".join(self.command("general", home)[0]))
            os.chmod(home, 0o700)
            self.assertIn("Control", " ".join(self.command("general", home)[0]))
            os.symlink(home, home + "l")
            self.addCleanup(os.unlink, home + "l")
            self.assertNotIn("Control", " ".join(self.command("general", home + "l")[0]))
        self.assertNotIn("Control", " ".join(self.command("general", home + "/gone")[0]))
        with patch("os.geteuid", return_value=os.geteuid() + 1):
            self.assertIsNone(manage.socket_folder())


@unittest.skipUnless(ANSIBLE, "Ansible is not installed on this host")
class Ansible(Rig):
    """The real general.yml under the real Ansible."""
    ansible = ANSIBLE

    def test_a_wave_uses_one_connection_and_its_log_tells_when_a_board_is_done(self):
        quick, slow = sorted(self.names)
        done, seen = [], {}
        thread = threading.Thread(target=lambda: done.append(self.run_play(seconds={quick: 0, slow: 6})))
        thread.start()
        while thread.is_alive():
            log = self.tmp / "wave-0001/log"
            for name in flow.ended(log) if log.exists() else ():
                seen.setdefault(name, (log.with_name(name + ".zip").exists(), "PLAY RECAP" in log.read_text()))
            time.sleep(.05)
        self.assertEqual(seen[quick], (True, False))        # Long before the wave's play ends.
        self.assertEqual(flow.ended(self.folder / "log"), {quick, slow})
        self.assertEqual(sorted(done[0]), [quick, slow])
        self.assertEqual([self.connections(n) for n in self.names], [1, 1])
        self.assertEqual(self.left(), ([], []))

    def audit(self, health):
        """manage.audit over the real verify.yml; health is what each board runs instead of worker_health.py."""
        (self.code / "worker_health.py").write_text(health)
        with patch.object(manage, "observe") as observed, patch.object(manage, "current_preflight", return_value=True):
            try:
                return manage.audit(self.names)
            finally:
                self.observed = {call.args[1]: call.args[2] for call in observed.call_args_list}

    # Every board runs on this host, so a board tells which it is by the port of its connection.
    HEALTH = """
import json, os
name = %r[os.environ["SSH_CONNECTION"].split()[-1]]
row = {key: key + name for key in ("machine", "serial", "boot", "card")}
row.update(name=name, mac=%r[name], text="\u00e9 {{ 1 }} ' \\\\")
"""

    def health(self, end):
        macs = {n: json.loads((self.pool / "enrolled" / (n + ".json")).read_text())["mac"] for n in self.names}
        return self.HEALTH % ({str(p): n for n, p in self.ports.items()}, macs) + end

    def test_the_audit_keeps_each_boards_own_answer_in_its_own_file(self):
        folder, qualified = self.audit(self.health("print(json.dumps(row))"))
        self.assertEqual(qualified, sorted(self.names))
        for name in self.names:
            file = folder / (name + ".json")
            self.assertEqual(file.stat().st_mode & 0o777, 0o600)
            row = json.loads(file.read_text())
            self.assertEqual((row["name"], row["boot"], row["text"]), (name, "boot" + name, "\u00e9 {{ 1 }} ' \\"))
            self.assertEqual(self.observed[name], row)
        self.assertEqual((folder / "all.json").stat().st_mode & 0o777, 0o600)

    def test_the_audit_leaves_out_a_board_that_failed_and_refuses_a_repeated_identity(self):
        for bad in sorted(self.names):      # Also the first, which would have run the one local write.
            folder, qualified = self.audit(self.health("assert name != %r\nprint(json.dumps(row))" % bad))
            self.assertEqual(qualified, [n for n in self.names if n != bad])
            self.assertFalse((folder / (bad + ".json")).exists())
        with self.assertRaisesRegex(ValueError, "Incomplete or repeated serial"):
            self.audit(self.health("row['serial'] = 'one'\nprint(json.dumps(row))"))

    def test_a_wrong_host_key_is_refused(self):
        bad, good = self.names
        self.stop(self.servers[bad])
        self.key("other")
        self.serve(bad, "other")
        self.assertEqual(list(self.run_play()), [good])
        self.assertEqual(self.connections(bad), 0)
        self.assertEqual(flow.ended(self.folder / "log"), {good})
        self.assertEqual(self.left(), ([], []))


if __name__ == "__main__":
    unittest.main()

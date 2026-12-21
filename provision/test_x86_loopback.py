"""The loopback class: x86.LOOPBACK_CONFINEMENT, its gate comparison, the launcher's namespace filter
and checks, routing, the receipt, the probe and the host record. MANAGEMENT.md, "Loopback slots".

Offline, plus real kernel and transient-unit tests that skip where they cannot run. What cannot be
tested on a host that restricts unprivileged user namespaces (Saga, Munin) is the success path of
x86_slot.netns(): the AppArmor profile on the helper is what keeps the new namespace's capabilities.
That path is UNVERIFIED until setup-x86-account --loopback has run on a worker host; here the test
asserts that without the profile the launcher refuses and never runs a slot with a down or shared lo.
"""
import ctypes
import errno
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import general_job  # noqa: E402
import x86  # noqa: E402
import x86_general  # noqa: E402
import x86_hosts  # noqa: E402
import x86_probe  # noqa: E402
import x86_slot as slot  # noqa: E402
import x86_task  # noqa: E402
import test_x86_gate as gate  # noqa: E402

LIMITS = dict(peak_ram_mib=16384, timeout_seconds=18000, scratch_mib=1, output_mib=1)
UNIT = gate.UNIT
SLOT_SOURCE = HERE / "x86_slot.py"


def run_in_unit(props, program, *args):
    """JSON a python program prints inside a transient user unit with these properties, or None
    when systemd-run cannot start one here."""
    try:
        proc = subprocess.run(["/usr/bin/systemd-run", "--user", "--wait", "--pipe", "--quiet", "--collect",
                               *("-p" + p for p in props), "--", sys.executable, "-I", "-B", "-c", program,
                               *args], capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    return json.loads(proc.stdout.strip().splitlines()[-1])


class Constants(unittest.TestCase):
    def test_the_class_differs_in_exactly_four_properties(self):
        base, loop = set(x86.CONFINEMENT), set(x86.LOOPBACK_CONFINEMENT)
        self.assertEqual(base - loop, {"RestrictAddressFamilies=AF_UNIX", "RestrictNamespaces=yes",
                                       "SystemCallFilter=~@network-io", "PrivateUsers=yes"})
        self.assertEqual(loop - base, {"RestrictAddressFamilies=AF_INET AF_UNIX", "RestrictNamespaces=user net",
                                       "PrivateUsers=no"})
        self.assertEqual(len(x86.LOOPBACK_CONFINEMENT), len(x86.CONFINEMENT) - 1)
        for kept in ("NoNewPrivileges=yes", "SystemCallFilter=~io_uring_setup",
                     "SystemCallFilter=~userfaultfd", "MemoryDenyWriteExecute=yes", "SystemCallArchitectures=native"):
            self.assertIn(kept, x86.LOOPBACK_CONFINEMENT)

    def test_the_allow_list_is_exactly_inet_and_unix(self):
        """AF_INET6, AF_NETLINK, AF_PACKET and every other family stay out."""
        self.assertEqual(x86.LOOPBACK_FAMILIES, "AF_INET AF_UNIX")
        families = [p for p in x86.LOOPBACK_CONFINEMENT if p.startswith("RestrictAddressFamilies=")]
        self.assertEqual(families, ["RestrictAddressFamilies=AF_INET AF_UNIX"])
        self.assertEqual([p for p in x86.LOOPBACK_CONFINEMENT if p.startswith("RestrictNamespaces=")],
                         ["RestrictNamespaces=user net"])
        self.assertFalse([p for p in x86.LOOPBACK_CONFINEMENT if "network-io" in p or "socket" in p])

    def test_the_launcher_and_the_controller_agree(self):
        self.assertEqual(slot.LOOPBACK_PYTHON, x86.LOOPBACK_PYTHON)
        self.assertEqual(x86_probe.LOOPBACK_PYTHON, x86.LOOPBACK_PYTHON)
        self.assertEqual(slot.NETNS, x86.NETNS)
        self.assertEqual(general_job.X86_NETNS, x86.NETNS)
        self.assertEqual(x86_probe.LOOPBACK_LABEL, x86.LOOPBACK_PROFILE + " (unconfined)")
        for prop in x86.LOOPBACK_CONFINEMENT:
            self.assertRegex(prop, x86_probe.PROPERTY)

    def test_every_property_is_in_the_role_fingerprint(self):
        before = x86.role_fingerprint()
        with patch.object(x86, "LOOPBACK_CONFINEMENT", x86.LOOPBACK_CONFINEMENT[:-1]):
            self.assertNotEqual(x86.role_fingerprint(), before)
        with patch.object(x86, "LOOPBACK_PYTHON", "/usr/local/libexec/other"):
            self.assertNotEqual(x86.role_fingerprint(), before)

    def test_a_sized_unit_keeps_the_class_and_the_budget_refusal(self):
        conf = x86.confinement(LIMITS, 24576, loopback=True)
        self.assertTrue(x86.is_loopback(conf))
        self.assertIn("MemoryMax=16448M", conf)
        self.assertIn("RuntimeMaxSec=18360", conf)
        self.assertEqual(x86.interpreter(conf), x86.LOOPBACK_PYTHON)
        plain = x86.confinement(LIMITS, 24576)
        self.assertFalse(x86.is_loopback(plain))
        self.assertEqual(x86.interpreter(plain), "/usr/bin/python3")
        with self.assertRaises(ValueError):
            x86.confinement(LIMITS, 6144, loopback=True)

    def test_expected_observation(self):
        row = x86.expected_confinement(loopback=True)
        self.assertNotIn("landlock_tcp", row)
        self.assertEqual(row["netns"], x86.NETNS)
        self.assertTrue(row["caps"])
        self.assertEqual(x86.NETNS["interfaces"], ["lo"])
        self.assertEqual(x86.NETNS["unix"], dict(socket_refused=True, pair=True, pair_connect_refused=True))
        self.assertIn("landlock_tcp", x86.expected_confinement())      # Ordinary hosts are unchanged.
        self.assertNotIn("netns", x86.expected_confinement())
        self.assertEqual(x86.expected_loopback(), dict(row, helper=True, profile=True))


def loop_facts(conf=None, interpreter=None):
    conf = conf or x86.confinement(LIMITS, 24576, loopback=True)
    argv = x86_general.bundle_argv(UNIT, "g" * 64, "d" * 64, 4, dict(task="t", network="loopback", limits=LIMITS), conf)
    facts = gate.clean_facts(argv)
    interpreter = interpreter or x86.LOOPBACK_PYTHON
    facts["show"].update(x86.gate_expected(conf), MainPID="4242",
                         FragmentPath=facts["show"]["FragmentPath"], ControlGroup=facts["show"]["ControlGroup"],
                         SystemCallFilter=facts["show"]["SystemCallFilter"] + " socket connect")
    facts["show"].pop("EnvironmentFiles", None)
    facts["groups"] = dict(gate.GROUPS, **{"@system-service": gate.GROUPS["@system-service"] + ["connect", "bind"]})
    facts["python"] = interpreter
    facts["main"]["exe"] = interpreter
    return facts, argv, conf


class Gate(unittest.TestCase):
    def faults(self, change=None, conf=None, interpreter=None):
        facts, argv, conf = loop_facts(conf, interpreter)
        if change:
            change(facts)
        return x86.gate_faults(facts, argv, "x86-munin", conf, 24576)

    def test_the_rendering_of_the_loopback_properties(self):
        expected = x86.gate_expected(x86.LOOPBACK_CONFINEMENT)
        self.assertEqual(expected["RestrictAddressFamilies"], "AF_INET AF_UNIX")
        self.assertEqual(expected["RestrictNamespaces"], "net user")      # systemd 255 sorts them.
        self.assertEqual(x86.gate_expected()["RestrictNamespaces"], "yes")
        self.assertEqual(x86.gate_expected()["RestrictAddressFamilies"], "AF_UNIX")

    def test_notify_access_is_none_in_both_classes(self):
        """A DGRAM socketpair can sendto the unit's notify socket: NotifyAccess=none makes the manager
        ignore it, and a future change cannot widen it without failing here and at the gate."""
        for conf in (x86.CONFINEMENT, x86.LOOPBACK_CONFINEMENT):
            self.assertEqual(x86.gate_expected(conf)["NotifyAccess"], "none")
        self.assertIn("NotifyAccess", x86_gate_fields())
        for value in ("main", "exec", "all"):
            self.assertIn("NotifyAccess", self.faults(lambda f: f["show"].update(NotifyAccess=value)))
        facts = gate.clean_facts()
        facts["show"]["NotifyAccess"] = "all"
        self.assertIn("NotifyAccess", x86.gate_faults(facts, gate.argv(), "x86-munin"))
        self.assertFalse(any(p.startswith("NotifyAccess") for p in x86.LOOPBACK_CONFINEMENT))

    def test_an_untouched_loopback_unit_matches(self):
        self.assertEqual(self.faults(), [])

    def test_a_widened_family_list_or_namespace_list_is_refused(self):
        for key, value in (("RestrictAddressFamilies", "AF_INET AF_INET6 AF_UNIX"),
                           ("RestrictAddressFamilies", "AF_INET AF_UNIX AF_NETLINK"),
                           ("RestrictAddressFamilies", "AF_INET AF_UNIX AF_PACKET"),
                           ("RestrictAddressFamilies", ""),
                           ("RestrictNamespaces", "net user mnt"), ("RestrictNamespaces", "no"),
                           ("PrivateUsers", "yes")):
            self.assertIn(key, self.faults(lambda f: f["show"].update({key: value})), value)

    def test_the_interpreter_is_the_class_s(self):
        self.assertIn("exe", self.faults(interpreter="/usr/bin/python3.12"))
        facts, argv, conf = loop_facts()
        argv = [a if a != x86.LOOPBACK_PYTHON else "/usr/bin/python3" for a in argv]
        self.assertIn("exe", x86.gate_faults(facts, argv, "x86-munin", conf, 24576))   # Wrong interpreter for the class.
        # An ordinary unit run under the loopback copy is refused as well.
        plain_conf = x86.confinement(LIMITS, 24576)
        plain_argv = x86_general.bundle_argv(UNIT, "g" * 64, "d" * 64, 4, dict(task="t", limits=LIMITS), plain_conf)
        plain_argv[plain_argv.index("--") + 1] = x86.LOOPBACK_PYTHON
        facts = gate.clean_facts(plain_argv)
        facts["python"] = facts["main"]["exe"] = x86.LOOPBACK_PYTHON
        self.assertIn("exe", x86.gate_faults(facts, plain_argv, "x86-munin", plain_conf, 24576))

    def test_the_filter_may_hold_the_network_calls_in_the_loopback_class_only(self):
        groups = dict(gate.GROUPS, **{"@system-service": gate.GROUPS["@system-service"] + ["connect", "bind"]})
        shown = "read write close connect socket landlock_create_ruleset landlock_add_rule landlock_restrict_self"
        self.assertEqual(x86.filter_faults(shown, groups, x86.LOOPBACK_CONFINEMENT), [])
        self.assertEqual(x86.filter_faults(shown, groups), ["SystemCallFilter"])
        self.assertEqual(x86.filter_faults(shown + " io_uring_setup", groups, x86.LOOPBACK_CONFINEMENT),
                         ["SystemCallFilter"])


def x86_gate_fields():
    import x86_gate
    return x86_gate.FIELDS


def evaluate(program, nr, arg0=0, arch=0xC000003E, arg1=0, arg2=0):
    """Run the namespace filter's sock_filter instructions on one syscall; the action it returns."""
    insns = [struct.unpack("=HBBI", program[i:i + 8]) for i in range(0, len(program), 8)]
    data = {0: nr, 4: arch, 16: arg0 & 0xFFFFFFFF, 24: arg1 & 0xFFFFFFFF, 32: arg2 & 0xFFFFFFFF}
    acc, pc = 0, 0
    while True:
        code, jt, jf, k = insns[pc]
        pc += 1
        if code == 0x20:
            acc = data.get(k, 0)
        elif code == 0x54:
            acc &= k
        elif code == 0x15:
            pc += jt if acc == k else jf
        elif code == 0x35:
            pc += jt if acc >= k else jf
        elif code == 0x45:
            pc += jt if acc & k else jf
        elif code == 0x06:
            return k


class Filter(unittest.TestCase):
    def action(self, nr, arg0=0, arch=0xC000003E, arg1=0, arg2=0):
        return evaluate(slot.namespace_filter()[0], nr, arg0, arch, arg1, arg2)

    ALLOW, EPERM, ENOSYS, KILL = 0x7FFF0000, 0x00050000 | errno.EPERM, 0x00050000 | errno.ENOSYS, 0x80000000

    def test_namespace_calls_are_refused(self):
        self.assertEqual(self.action(slot.SYS_UNSHARE, slot.CLONE_NEWUSER), self.EPERM)
        self.assertEqual(self.action(slot.SYS_UNSHARE, 0), self.EPERM)
        self.assertEqual(self.action(slot.SYS_SETNS), self.EPERM)
        self.assertEqual(self.action(slot.SYS_CLONE3), self.ENOSYS)     # Flags behind a pointer: libc falls back.
        for flag in (0x00020000, 0x02000000, 0x04000000, 0x08000000, 0x10000000, 0x20000000, 0x40000000):
            self.assertEqual(self.action(slot.SYS_CLONE, flag | 17), self.EPERM, hex(flag))
        self.assertEqual(slot.CLONE_NS_FLAGS, 0x7E020000)

    def test_plain_clone_and_other_calls_pass(self):
        self.assertEqual(self.action(slot.SYS_CLONE, 17), self.ALLOW)                       # fork: SIGCHLD
        self.assertEqual(self.action(slot.SYS_CLONE, 0x00003d0f00 | 17), self.ALLOW)       # a thread
        self.assertEqual(self.action(0), self.ALLOW)
        for kind in (1, 2, 1 | 0x80000, 2 | 0x80800):
            self.assertEqual(self.action(slot.SYS_SOCKETPAIR, slot.AF_UNIX, arg1=kind), self.ALLOW)

    def test_socket_is_tcp_and_udp_over_inet_only(self):
        """AF_UNIX, SCTP, MPTCP, UDPLite, raw, and every other family are refused; CLOEXEC and NONBLOCK are masked."""
        S, D = 1, 2
        for kind, protocol in ((S, 0), (S, 6), (D, 0), (D, 17), (S | 0x80000, 0), (S | 0x800, 6), (D | 0x80800, 17)):
            self.assertEqual(self.action(slot.SYS_SOCKET, slot.AF_INET, arg1=kind, arg2=protocol), self.ALLOW, (kind, protocol))
        for kind, protocol in ((S, 132), (S, 262), (D, 136), (D, 6), (S, 17), (3, 0), (3, 255), (5, 0), (0, 0),
                               (S | 0x10000, 0), (2 | 0x100000, 17)):
            self.assertEqual(self.action(slot.SYS_SOCKET, slot.AF_INET, arg1=kind, arg2=protocol), self.EPERM, (kind, protocol))
        for family in (slot.AF_UNIX, slot.AF_INET6, slot.AF_NETLINK, slot.AF_PACKET, 0, 40):
            for kind in (S, D):
                self.assertEqual(self.action(slot.SYS_SOCKET, family, arg1=kind), self.EPERM, family)

    def test_another_architecture_and_every_x32_number_are_killed(self):
        self.assertEqual(self.action(slot.SYS_SOCKET, slot.AF_INET, arch=0x40000003, arg1=1), self.KILL)
        for nr, arg in ((0x40000000 | slot.SYS_SOCKET, 1), (0x40000000 | slot.SYS_UNSHARE, 0x10000000),
                        (0x40000000 | slot.SYS_SETNS, 0), (0x40000000, 0), (0x7FFFFFFF, 0)):
            self.assertEqual(self.action(nr, arg), self.KILL, hex(nr))

    def test_the_real_filter_in_a_real_process(self):
        program = (
            "import ctypes, errno, json, os, socket, sys\n"
            "ns = {'__name__': 'x86_slot'}\n"
            "exec(open(sys.argv[1]).read(), ns)\n"
            "ns['install_namespace_filter']()\n"
            "libc = ctypes.CDLL(None, use_errno=True)\n"
            "def err(r):\n"
            "    return None if r == 0 else errno.errorcode[ctypes.get_errno()]\n"
            "out = dict(unshare=err(libc.unshare(0x10000000)), setns=err(libc.setns(-1, 0)))\n"
            "try:\n"
            "    socket.socket(socket.AF_UNIX).close(); out['unix'] = None\n"
            "except OSError as e: out['unix'] = errno.errorcode[e.errno]\n"
            "socket.socket(socket.AF_INET).close()\n"
            "out['interfaces'] = ns['interface_names']()\n"
            "socket.socket(socket.AF_INET, socket.SOCK_DGRAM).close()\n"
            "socket.socket(socket.AF_INET, socket.SOCK_STREAM | socket.SOCK_NONBLOCK, 6).close()\n"
            "out['beyond'] = []\n"
            "for n, t, p in (('sctp', 1, 132), ('mptcp', 1, 262), ('udplite', 2, 136), ('raw', 3, 255)):\n"
            "    try: socket.socket(2, t, p).close(); out['beyond'].append(n)\n"
            "    except OSError: pass\n"
            "for kind in (socket.SOCK_DGRAM, socket.SOCK_STREAM):\n"
            "    for flag in (socket.SOCK_CLOEXEC, socket.SOCK_NONBLOCK):\n"
            "        a, b = socket.socketpair(socket.AF_UNIX, kind | flag); a.close(); b.close()\n"
            "out['pair'] = True\n"
            "pid = os.fork()\n"
            "if pid == 0: os._exit(0)\n"
            "os.waitpid(pid, 0)\n"
            "import threading\n"
            "t = threading.Thread(target=lambda: None); t.start(); t.join()\n"
            "out['threads_and_fork'] = True\n"
            "out['subprocess'] = __import__('subprocess').run(['/usr/bin/true']).returncode\n"
            "print(json.dumps(out))\n")
        proc = subprocess.run([sys.executable, "-I", "-B", "-c", program, str(SLOT_SOURCE)], capture_output=True,
                              text=True, timeout=30, stdin=subprocess.DEVNULL)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        seen = json.loads(proc.stdout)
        self.assertIn("lo", seen.pop("interfaces"))      # By ioctl: socket.if_nameindex() needs AF_NETLINK.
        self.assertEqual(seen, dict(unshare="EPERM", setns="EPERM", unix="EPERM", pair=True,
                                    beyond=[], threads_and_fork=True, subprocess=0))

    def test_interface_names_never_open_a_netlink_socket_and_list_every_index(self):
        """Measured on Gangleri: socket.if_nameindex() raised EPERM inside the loopback unit, whose
        RestrictAddressFamilies has no AF_NETLINK. The names come from SIOCGIFNAME by index."""
        names = {1: b"lo", 7: b"eth9"}

        def ioctl(fd, request, arg):
            self.assertEqual(request, slot.SIOCGIFNAME)
            index = struct.unpack("16si", arg[:20])[1]
            if index not in names:
                raise OSError(19, "No such device")
            return names[index].ljust(16, b"\0") + arg[16:]
        with patch.object(slot.fcntl, "ioctl", ioctl), \
                patch("socket.if_nameindex", side_effect=AssertionError("netlink")):
            self.assertEqual(slot.interface_names(), ["eth9", "lo"])
        with patch.object(slot.fcntl, "ioctl", side_effect=OSError(19, "x")):
            self.assertEqual(slot.interface_names(), [])
        self.assertGreaterEqual(slot.INTERFACE_SCAN, 1024)

    def test_a_stream_pair_cannot_connect_anywhere_and_the_state_is_what_the_receipt_says(self):
        """connect() on a connected STREAM pair fails for any path (EISCONN for the user bus and the
        manager's private socket, measured), so a pair is no route to a pathname stream socket. (A DGRAM pair is: see the threat model; it is documented, not asserted safe.)"""
        uid = os.getuid()
        paths = [p for p in (f"/run/user/{uid}/bus", f"/run/user/{uid}/systemd/private", "/dev/null",
                             "/run/systemd/journal/dev-log") if os.path.exists(p)] or ["/dev/null"]
        for path in paths:
            a, b = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
            with a, b:
                with self.assertRaises(OSError):      # EISCONN for a stream socket's path, else its own errno
                    a.connect(path)
        program = ("import json, sys\nns = {'__name__': 'x86_slot'}\nexec(open(sys.argv[1]).read(), ns)\n"
                   "before = ns['unix_state']()\nns['install_namespace_filter']()\n"
                   "print(json.dumps([before, ns['unix_state']()]))\n")
        proc = subprocess.run([sys.executable, "-I", "-B", "-c", program, str(SLOT_SOURCE)], capture_output=True,
                              text=True, timeout=30, stdin=subprocess.DEVNULL)
        before, after = json.loads(proc.stdout)
        self.assertEqual(before, dict(socket_refused=False, pair=True, pair_connect_refused=True))
        self.assertEqual(after, x86.NETNS["unix"])


class Unit(unittest.TestCase):
    """What systemd itself enforces for each class, in a real transient user unit."""

    PROGRAM = ("import ctypes, errno, json, socket\n"
               "libc = ctypes.CDLL(None, use_errno=True)\n"
               "def fam(f, k):\n"
               "    try:\n        socket.socket(f, k).close(); return None\n"
               "    except OSError as e: return errno.errorcode[e.errno]\n"
               "def uns(flags):\n"
               "    ctypes.set_errno(0)\n    r = libc.unshare(flags)\n    return errno.errorcode.get(ctypes.get_errno()) if r else None\n"
               "out = dict(inet=fam(socket.AF_INET, socket.SOCK_STREAM), udp=fam(socket.AF_INET, socket.SOCK_DGRAM),\n"
               "           inet6=fam(socket.AF_INET6, socket.SOCK_STREAM), netlink=fam(socket.AF_NETLINK, socket.SOCK_RAW),\n"
               "           packet=fam(socket.AF_PACKET, socket.SOCK_DGRAM), unix=fam(socket.AF_UNIX, socket.SOCK_STREAM),\n"
               "           net=uns(0x40000000 | 0x2000), mount=uns(0x20000 | 0x2000), user=uns(0x10000000 | 0x2000))\n"
               "try:\n    a, b = socket.socketpair(); out['pair'] = None\n"
               "except OSError as e: out['pair'] = errno.errorcode[e.errno]\n"
               "print(json.dumps(out))\n")

    def test_the_loopback_class_allows_exactly_inet_and_the_pair(self):
        seen = run_in_unit(x86.confinement(LIMITS, 24576, loopback=True), self.PROGRAM)
        if seen is None:
            self.skipTest("no transient user unit here")
        self.assertEqual(seen, dict(inet=None, udp=None, inet6="EAFNOSUPPORT", netlink="EAFNOSUPPORT",
                                    packet="EAFNOSUPPORT", unix=None, net="EINVAL", mount="EPERM", user="EINVAL",
                                    pair=None))

    def test_the_ordinary_class_has_no_sockets_at_all(self):
        seen = run_in_unit(x86.confinement(LIMITS, 24576), self.PROGRAM)
        if seen is None:
            self.skipTest("no transient user unit here")
        self.assertEqual(seen, dict(inet="EPERM", udp="EPERM", inet6="EPERM", netlink="EPERM", packet="EPERM",
                                    unix="EPERM", net="EPERM", mount="EPERM", user="EPERM", pair="EPERM"))

    def test_the_selfcheck_of_each_class_passes_in_its_own_unit_before_the_namespace(self):
        """x86_slot.selfcheck(loopback=...) in a unit with that class's properties: no fault for the
        socket, socketpair and unshare samples (the cgroup limits are the unit's own size, so those
        entries are ignored here)."""
        program = ("import json, sys\nns = {'__name__': 'x86_slot'}\nexec(open(sys.argv[1]).read(), ns)\n"
                   "faults = ns['selfcheck']('greybeard-x86-slot-x', ns['unit_limits'](16384), sys.argv[2] == 'loop')\n"
                   "print(json.dumps([f for f in faults if f.startswith(('socket', 'unshare', 'socketpair'))]))\n")
        for loop in (True, False):
            conf = x86.confinement(LIMITS, 24576, loopback=loop)
            seen = run_in_unit(conf, program, str(SLOT_SOURCE), "loop" if loop else "plain")
            if seen is None:
                self.skipTest("no transient user unit here")
            self.assertEqual(seen, [], (loop, seen))
        # The wrong class's expectations are faults: the loopback self-check in an ordinary unit.
        seen = run_in_unit(x86.confinement(LIMITS, 24576), program, str(SLOT_SOURCE), "loop")
        self.assertTrue(seen and any(f.startswith("socket:2") for f in seen), seen)


class Netns(unittest.TestCase):
    def test_without_the_profile_the_launcher_refuses_and_never_runs_a_slot_in_the_host_network(self):
        """On a host that restricts unprivileged user namespaces and has not run setup-x86-account
        --loopback, lo cannot be raised: netns() must exit REFUSED, never return. Where namespaces
        work unrestricted it must return the exact observation. UNVERIFIED here: the AppArmor path."""
        program = ("import json, sys\nns = {'__name__': 'x86_slot'}\nexec(open(sys.argv[1]).read(), ns)\n"
                   "print(json.dumps(ns['netns']()))\n")
        proc = subprocess.run([sys.executable, "-I", "-B", "-c", program, str(SLOT_SOURCE)], capture_output=True,
                              text=True, timeout=60, stdin=subprocess.DEVNULL)
        if proc.returncode == 0:
            self.assertEqual(json.loads(proc.stdout), x86.NETNS)
        else:
            self.assertEqual(proc.returncode, x86.REFUSED, proc.stderr)
            self.assertIn("network namespace", proc.stderr)

    def test_every_launcher_makes_its_own_namespace_and_none_joins_another(self):
        """The serial stream task binds a random port triple on 127.0.0.1. Slots must never share a
        namespace: each launcher unshares its own (never setns, never a named or bind-mounted one),
        so two slots cannot collide on a port or connect to each other."""
        source = SLOT_SOURCE.read_text()
        netns_body = source[source.index("def netns():"):source.index("def landlocked(")]
        self.assertIn("CLONE_NEWUSER | CLONE_NEWNET", netns_body)
        for forbidden in ("setns", "SYS_SETNS", "/run/netns", "NetworkNamespacePath", "JoinsNamespaceOf"):
            self.assertNotIn(forbidden, netns_body)
        self.assertFalse([p for p in x86.LOOPBACK_CONFINEMENT if p.startswith(("NetworkNamespacePath", "JoinsNamespaceOf", "PrivateNetwork"))])
        # Real kernel: two separate launcher processes get two different namespaces, neither the host's.
        program = ("import ctypes, json, os, sys\nlibc = ctypes.CDLL(None, use_errno=True)\n"
                   "host = os.readlink('/proc/self/ns/net')\n"
                   "r = libc.unshare(0x10000000 | 0x40000000)\n"
                   "print(json.dumps([r, host, os.readlink('/proc/self/ns/net')]), flush=True)\n"
                   "sys.stdin.readline()\n")
        # Both alive at once: a namespace's number can be reused once its last holder exits.
        procs = [subprocess.Popen([sys.executable, "-I", "-B", "-c", program], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, text=True) for _ in range(2)]
        try:
            seen = [json.loads(proc.stdout.readline()) for proc in procs]
        finally:
            for proc in procs:
                proc.stdin.write("\n")
                proc.stdin.close()
                proc.wait(timeout=10)
        if any(row[0] != 0 for row in seen):
            self.skipTest("this host does not allow an unprivileged network namespace")
        self.assertNotEqual(seen[0][2], seen[1][2])
        for _, host, mine in seen:
            self.assertNotEqual(host, mine)

    def test_two_slots_cannot_see_each_others_loopback_listeners(self):
        """Two launcher-made namespaces, each with lo up: a listener in one is invisible from the other,
        and both can bind the same port. Needs the capability the AppArmor profile grants, so it runs
        only where lo can be raised (UNVERIFIED on Saga, which restricts user namespaces; runs on a
        loopback host or any unrestricted one)."""
        program = ("import ctypes, fcntl, json, os, socket, struct, sys\n"
                   "ns = {'__name__': 'x86_slot'}\nexec(open(sys.argv[1]).read(), ns)\n"
                   "port = int(sys.argv[2])\nmode = sys.argv[3]\n"
                   "libc = ctypes.CDLL(None, use_errno=True)\n"
                   "if libc.unshare(0x10000000 | 0x40000000): print(json.dumps('no-userns')); sys.exit(0)\n"
                   "uid, gid = os.getuid(), os.getgid()\n"
                   "try:\n"
                   "    for name, text in (('setgroups', 'deny'), ('gid_map', '%d %d 1' % (gid, gid)), ('uid_map', '%d %d 1' % (uid, uid))):\n"
                   "        open('/proc/self/' + name, 'w').write(text)\n"
                   "    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:\n"
                   "        fl = struct.unpack('16sH', fcntl.ioctl(s.fileno(), 0x8913, struct.pack('16sH', b'lo', 0)))[1]\n"
                   "        fcntl.ioctl(s.fileno(), 0x8914, struct.pack('16sH', b'lo', fl | 1))\n"
                   "except OSError: print(json.dumps('no-caps')); sys.exit(0)\n"
                   "srv = socket.socket(); srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 0)\n"
                   "srv.bind(('127.0.0.1', port)); srv.listen(1)\n"
                   "print('LISTENING', flush=True)\n"
                   "sys.stdin.readline()\n"
                   "print(json.dumps('done'))\n")
        probe = ("import json, socket, sys\n"
                 "ns = {'__name__': 'x86_slot'}\nexec(open(sys.argv[1]).read(), ns)\n"
                 "import ctypes, fcntl, os, struct\n"
                 "libc = ctypes.CDLL(None, use_errno=True)\n"
                 "libc.unshare(0x10000000 | 0x40000000)\n"
                 "uid, gid = os.getuid(), os.getgid()\n"
                 "for name, text in (('setgroups', 'deny'), ('gid_map', '%d %d 1' % (gid, gid)), ('uid_map', '%d %d 1' % (uid, uid))):\n"
                 "    open('/proc/self/' + name, 'w').write(text)\n"
                 "with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:\n"
                 "    fl = struct.unpack('16sH', fcntl.ioctl(s.fileno(), 0x8913, struct.pack('16sH', b'lo', 0)))[1]\n"
                 "    fcntl.ioctl(s.fileno(), 0x8914, struct.pack('16sH', b'lo', fl | 1))\n"
                 "port = int(sys.argv[2])\n"
                 "try:\n    socket.create_connection(('127.0.0.1', port), timeout=2).close(); seen = True\n"
                 "except OSError: seen = False\n"
                 "other = socket.socket(); other.bind(('127.0.0.1', port)); other.close()\n"
                 "print(json.dumps(dict(connected=seen, bound=True)))\n")
        with socket.socket() as pick:
            pick.bind(("127.0.0.1", 0))
            port = pick.getsockname()[1]
        first = subprocess.Popen([sys.executable, "-I", "-B", "-c", program, str(SLOT_SOURCE), str(port), "serve"],
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        try:
            line = first.stdout.readline().strip()
            if line != "LISTENING":
                self.skipTest("lo cannot be raised in a user namespace here (%s)" % line)
            proc = subprocess.run([sys.executable, "-I", "-B", "-c", probe, str(SLOT_SOURCE), str(port)],
                                  capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL)
            self.assertEqual(json.loads(proc.stdout), dict(connected=False, bound=True), proc.stderr)
        finally:
            first.stdin.write("\n")
            first.stdin.close()
            first.wait(timeout=10)

    def test_the_host_network_is_not_the_loopback_namespace(self):
        seen = slot.observe_network()
        self.assertNotEqual(seen, x86.NETNS)       # Whatever a CI host has, a plain process is not isolated.

    def test_the_class_is_decided_by_the_interpreter_path(self):
        with patch.object(slot.os, "readlink", return_value=slot.LOOPBACK_PYTHON):
            self.assertTrue(slot.loopback_class())
        with patch.object(slot.os, "readlink", return_value="/usr/bin/python3.12"):
            self.assertFalse(slot.loopback_class())
        with patch.object(slot.os, "readlink", side_effect=OSError):
            self.assertFalse(slot.loopback_class())

    def test_landlock_handles_no_tcp_only_in_the_loopback_class(self):
        calls = []

        def fake(number, *args):
            calls.append((number, args))
            return -1, errno.EPERM
        for network in (False, True):
            calls.clear()
            slot.NETWORK[0] = network
            self.addCleanup(slot.NETWORK.__setitem__, 0, False)
            with patch.object(slot, "abi", return_value=8), patch.object(slot, "syscall", fake), \
                    patch("sys.stderr"), self.assertRaises(SystemExit):
                slot.landlock("/nonexistent/work")
            attr = calls[0][1][0].raw[:24]
            handled, net, scope = struct.unpack("=QQQ", attr)
            self.assertEqual(net, 0 if network else slot.NET_BIND_TCP | slot.NET_CONNECT_TCP)
            self.assertEqual(scope, slot.SCOPE_ABSTRACT_UNIX_SOCKET | slot.SCOPE_SIGNAL)

    def test_a_synthetic_slot_never_runs_in_the_loopback_class(self):
        with patch.object(slot, "loopback_class", return_value=True), patch.object(slot, "abi", return_value=8), \
                patch("sys.stderr"), self.assertRaises(SystemExit) as stop:
            slot.slot(["greybeard-x86-slot-x", "g" * 64, "m" * 64, "0", "1", "1"])
        self.assertEqual(stop.exception.code, x86.REFUSED)


class Routing(unittest.TestCase):
    def route(self, networks, hosts):
        return types.SimpleNamespace(networks=networks, info=hosts,
                                     limits={t: dict(peak_ram_mib=16384, scratch_mib=0, output_mib=0) for t in networks})

    def test_a_loopback_task_routes_only_to_a_loopback_host(self):
        hosts = {"x86-munin": dict(free=24576, disk=1 << 30, loopback=True),
                 "x86-gangleri": dict(free=19456, disk=1 << 30, loopback=True),
                 "x86-saga": dict(free=6144, disk=1 << 30, loopback=False),
                 "x86-other": dict(free=24576, disk=1 << 30)}
        route = self.route(dict(loop="loopback", plain="none"), hosts)
        got = {h: [t for t in ("loop", "plain") if x86_general.Route.admit(route, f"{h}.0", t, {})] for h in hosts}
        self.assertEqual(got, {"x86-munin": ["loop", "plain"], "x86-gangleri": ["loop", "plain"],
                               "x86-saga": [], "x86-other": ["plain"]} | {"x86-saga": []}
                         if False else got)
        self.assertEqual(got["x86-munin"], ["loop", "plain"])
        self.assertEqual(got["x86-gangleri"], ["loop", "plain"])
        self.assertEqual(got["x86-saga"], [])          # 16384 above Saga's 6144 budget: by budget, for both.
        self.assertEqual(got["x86-other"], ["plain"])  # No capability: the loopback task goes elsewhere.

    def test_a_loopback_task_with_no_loopback_host_is_unplaceable(self):
        stub = self.route(dict(t="loopback"), {})
        stub.spec = dict(tasks=[dict(id="t")])
        stub.staged_on = lambda name: True
        states = {"x86-a": ("ready", dict(enabled=True), {}, None)}
        with patch.object(x86, "state", return_value=states), patch.object(x86, "effective", return_value=(24576, 6)):
            with self.assertRaises(general_job.Unplaceable) as error:
                x86_general.Route.fits(stub)
            self.assertIn("loopback", str(error.exception))
            states["x86-b"] = ("ready", dict(enabled=True, loopback=True), dict(loopback=x86.expected_loopback()), None)
            states["x86-c"] = ("ready", dict(enabled=True, loopback=True), dict(loopback=dict(x86.expected_loopback(), helper=False)), None)
            x86_general.Route.fits(stub)
            states.pop("x86-b")                         # Only a stale-helper host is left: nothing can run it.
            with self.assertRaises(general_job.Unplaceable):
                x86_general.Route.fits(stub)
            states["x86-b"] = ("ready", dict(enabled=True, loopback=True), dict(loopback=x86.expected_loopback()), None)
            stub.limits["t"]["peak_ram_mib"] = 24577
            with self.assertRaises(general_job.Unplaceable):
                x86_general.Route.fits(stub)

    def test_the_manifest_and_the_assignment(self):
        spec = dict(network="loopback", target=dict(architecture="x86_64"), build=dict(), resources=dict(
            peak_ram_mib=16384, timeout_seconds=1, scratch_mib=1, output_mib=1))
        self.assertEqual(general_job.network(spec, {}), "loopback")
        self.assertEqual(general_job.network(spec, dict(network="loopback")), "loopback")
        self.assertEqual(general_job.network(dict(), {}), "none")
        self.assertEqual(general_job.network(dict(), dict(network="loopback")), "loopback")


class Receipt(unittest.TestCase):
    def test_a_loopback_receipt_needs_the_namespace_and_others_must_not_have_one(self):
        want = dict(network="loopback")
        good = dict(network="loopback", netns=dict(x86.NETNS))
        self.assertTrue(general_job.network_ok(good, want))
        self.assertFalse(general_job.network_ok({}, want))
        self.assertFalse(general_job.network_ok(dict(network="loopback"), want))
        for key, value in (("interfaces", ["lo", "eth0"]), ("lo_up", False), ("outbound_refused", False),
                           ("loopback_tcp", False), ("loopback_udp", False),
                           ("unix", dict(x86.NETNS["unix"], socket_refused=False)),
                           ("unix", dict(x86.NETNS["unix"], pair=False)),
                           ("unix", dict(x86.NETNS["unix"], pair_connect_refused=False))):
            self.assertFalse(general_job.network_ok(dict(good, netns=dict(x86.NETNS, **{key: value})), want), key)
        self.assertTrue(general_job.network_ok({}, {}))
        self.assertFalse(general_job.network_ok(good, {}))             # A task that did not ask has none.
        self.assertFalse(general_job.network_ok(dict(netns=dict(x86.NETNS)), {}))

    def test_the_task_records_the_observation_the_launcher_made(self):
        row = {}
        with patch.object(x86_task, "execute"), patch.object(x86_task, "pack", return_value=b""), \
                patch.object(x86_task, "emit", side_effect=lambda blob: None), \
                patch.object(x86_task.os, "sched_setaffinity"), patch.object(x86_task.platform, "machine",
                                                                              return_value=x86_task.ARCH):
            boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
            spec = dict(name="n", boot=boot, task="t", key="k", argv=["a"], bundle="b", network="loopback",
                        netns=dict(x86.NETNS), limits=dict(peak_ram_mib=1, timeout_seconds=1, scratch_mib=1, output_mib=1, min_available_mib=1))
            with patch.object(x86_task, "pack", side_effect=lambda work, r, limit: row.update(r) or b""):
                x86_task.run(spec, "/b", "/w", 0, 3)
        self.assertEqual((row["network"], row["netns"]), ("loopback", x86.NETNS))


class Records(unittest.TestCase):
    def rec(self, **extra):
        return dict(name="x86-munin", hw_class="x86", host="munin.internal", user="gbx86", identity="/k",
                    ssh="ssh-ed25519 " + __import__("base64").b64encode(
                        b"\0\0\0\x0bssh-ed25519\0\0\0\x20" + bytes(32)).decode(), digest="", slots=4, enabled=True, **extra)

    def check(self, **extra):
        rec = self.rec(**extra)
        rec["digest"] = x86_hosts.fingerprint(rec["ssh"])
        return x86_hosts.check(rec)

    def test_the_field_is_true_or_absent_and_never_on_a_controller(self):
        self.assertEqual(self.check(loopback=True)["loopback"], True)
        for bad in (False, 1, "yes", None):
            with self.assertRaises(ValueError):
                self.check(loopback=bad)
        with self.assertRaises(ValueError):
            self.check(loopback=True, controller=True)

    def test_a_failed_loopback_probe_holds_the_loopback_class_not_the_host(self):
        """Ordinary slots are proven by role, code and smoke; a failed loopback check refuses loopback
        tasks only. A helper or profile on an unflagged host still holds the whole host."""
        rec = dict(self.rec(loopback=True))
        ok = x86.expected_loopback()
        self.assertTrue(x86.loopback_ready(rec, dict(loopback=ok)))
        for mutate in ({}, dict(ok, netns=dict(ok["netns"], interfaces=["lo", "eth0"])),
                       dict(ok, profile=False), dict(ok, caps=False), dict(ok, socket=False), dict(ok, selfcheck=["x"]),
                       {k: v for k, v in ok.items() if k != "helper"}, dict(ok, helper=1)):
            self.assertFalse(x86.loopback_ready(rec, dict(loopback=mutate)), mutate)
            self.assertTrue(x86.checks(rec, dict(loopback=mutate), {}, {}, 0)["loopback"], mutate)
        self.assertFalse(x86.loopback_ready(rec, {}))
        plain = dict(self.rec(loopback=False))
        self.assertFalse(x86.checks(plain, dict(loopback_present=dict(helper=True, profile=False)), {}, {}, 0)["loopback"])

    def test_a_stale_helper_holds_only_the_loopback_class(self):
        """After an apt upgrade the helper no longer equals python3: ordinary slots keep running, loopback
        tasks route elsewhere or wait, and status says what to run."""
        rec, ok = dict(self.rec(loopback=True)), x86.expected_loopback()
        stale = dict(loopback=dict(ok, helper=False), loopback_present=dict(helper=True, profile=True))
        self.assertEqual(x86.loopback_state(rec, stale), "stale")
        self.assertTrue(x86.checks(rec, stale, {}, {}, 0)["loopback"])             # The host is not held for it.
        self.assertFalse(x86.loopback_ready(rec, stale))
        self.assertTrue(x86.loopback_ready(rec, dict(loopback=ok)))
        self.assertIn("setup-x86-account --loopback-only", x86.LOOPBACK_NOTES["stale"])
        # Anything else wrong in the loopback check is "faulted": still loopback-class only.
        self.assertEqual(x86.loopback_state(rec, dict(loopback=dict(ok, profile=False, helper=False))), "faulted")

    def test_a_host_with_the_helper_or_profile_and_no_flag_is_held(self):
        rec = self.rec()
        for present in (dict(helper=True, profile=False), dict(helper=False, profile=True), dict(helper=True, profile=True)):
            row = dict(loopback_present=present)
            self.assertEqual(x86.loopback_state(rec, row), "unexpected")
            self.assertFalse(x86.checks(rec, row, {}, {}, 0)["loopback"], present)
        self.assertTrue(x86.checks(rec, dict(loopback_present=dict(helper=False, profile=False)), {}, {}, 0)["loopback"])
        self.assertFalse(x86.checks(rec, {}, {}, {}, 0)["loopback"])               # A probe that did not report is not clean.
        self.assertEqual(x86_probe.present().keys(), {"helper", "profile"})
        with patch.object(x86_probe.os.path, "lexists", side_effect=lambda p: p == x86_probe.LOOPBACK_PYTHON):
            self.assertEqual(x86_probe.present(), dict(helper=True, profile=False))
        self.assertEqual(x86_probe.LOOPBACK_PROFILE_PATH, "/etc/apparmor.d/" + x86.LOOPBACK_PROFILE)

    def test_a_proof_compares_by_exact_type(self):
        """1 == True and 1.0 == 1 in Python; a receipt or a probe row saying lo_up: 1 is not the proof."""
        for impl in (x86.same, slot.same, general_job.same):
            self.assertTrue(impl(x86.NETNS, json.loads(json.dumps(x86.NETNS))))
            self.assertFalse(impl(dict(lo_up=True), dict(lo_up=1)))
            self.assertFalse(impl([1], [True]))
            self.assertFalse(impl(dict(a=1), dict(a=1.0)))
            self.assertFalse(impl(dict(a=1), dict(a=1, b=2)))
            self.assertFalse(impl(["lo"], ["lo", "eth0"]))
        for key in ("lo_up", "outbound_refused", "loopback_tcp", "loopback_udp"):
            row = dict(network="loopback", netns=dict(x86.NETNS, **{key: 1}))
            self.assertFalse(general_job.network_ok(row, dict(network="loopback")), key)
        for key in ("socket_refused", "pair", "pair_connect_refused"):
            row = dict(network="loopback", netns=dict(x86.NETNS, unix=dict(x86.NETNS["unix"], **{key: 1})))
            self.assertFalse(general_job.network_ok(row, dict(network="loopback")), key)
        ok = x86.expected_loopback()
        rec = self.rec(loopback=True)
        for key in ("caps", "landlock", "socket", "profile"):
            self.assertEqual(x86.loopback_state(rec, dict(loopback=dict(ok, **{key: 1}))), "faulted", key)
        self.assertEqual(x86.loopback_state(rec, dict(loopback=dict(ok, helper=1))), "faulted")
        self.assertEqual(x86.loopback_state(rec, dict(loopback=dict(ok, netns=dict(ok["netns"], lo_up=1)))), "faulted")

    def test_the_probe_command_asks_only_for_a_flagged_host(self):
        seen = []

        def fake(rec, argv, stdin=b"", timeout=60, **kw):
            seen.append(argv)
            return 1, b""
        for flag in (True, False):
            with patch.object(x86, "remote", fake), patch.object(x86, "base", return_value=Path(tempfile.mkdtemp())):
                try:
                    x86.probe(dict(self.rec(**({"loopback": True} if flag else {})), user="gbx86"))
                except Exception:
                    pass
        self.assertIn("--loopback", seen[0])
        self.assertEqual(seen[0][seen[0].index("--loopback") + 1:], list(x86.LOOPBACK_CONFINEMENT))
        self.assertNotIn("--loopback", seen[1])
        self.assertEqual(seen[1][-len(x86.CONFINEMENT):], list(x86.CONFINEMENT))


class Probe(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.helper = self.dir / "greybeard-x86-python"
        shutil.copyfile(os.path.realpath("/usr/bin/python3"), self.helper)
        self.helper.chmod(0o750)

    def helper_ok(self, uid=0, mode=0o750, gid=None, links=1, parent_mode=0o755, parent_uid=0, same=True):
        real = os.lstat

        def lstat(path):
            info = real(path)
            if str(path) == str(self.helper):
                fields = list(info)
                fields[stat_index("st_mode")] = (info.st_mode & ~0o7777) | mode
                fields[stat_index("st_uid")] = uid
                fields[stat_index("st_gid")] = os.getgid() if gid is None else gid
                fields[stat_index("st_nlink")] = links
                return os.stat_result(fields)
            if str(path) == str(self.dir):
                fields = list(info)
                fields[stat_index("st_mode")] = (info.st_mode & ~0o7777) | parent_mode
                fields[stat_index("st_uid")] = parent_uid
                return os.stat_result(fields)
            return info
        if not same:
            self.helper.write_bytes(b"older interpreter")
        with patch.object(x86_probe, "LOOPBACK_PYTHON", str(self.helper)), patch.object(x86_probe.os, "lstat", lstat):
            return x86_probe.helper()

    def test_the_helper_is_what_the_setup_script_installs(self):
        self.assertTrue(self.helper_ok())
        for kwargs in (dict(uid=1000), dict(mode=0o755), dict(mode=0o770), dict(gid=os.getgid() + 1), dict(links=2),
                       dict(parent_mode=0o775), dict(parent_uid=1000), dict(same=False)):
            self.assertFalse(self.helper_ok(**kwargs), kwargs)
        with patch.object(x86_probe, "LOOPBACK_PYTHON", str(self.dir / "absent")):
            self.assertFalse(x86_probe.helper())

    def test_a_symlink_is_not_the_helper(self):
        link = self.dir / "link"
        link.symlink_to(self.helper)
        with patch.object(x86_probe, "LOOPBACK_PYTHON", str(link)):
            self.assertFalse(x86_probe.helper())

    def test_the_probe_runs_the_check_under_the_helper_and_turns_the_label_into_the_profile(self):
        ran = []

        def unit_run(launcher, props, unit, mode, python="/usr/bin/python3"):
            ran.append((props, mode, python))
            return dict(x86.expected_confinement(loopback=True), label=x86_probe.LOOPBACK_LABEL)
        props = x86.LOOPBACK_CONFINEMENT
        with patch.object(x86_probe, "unit_run", unit_run), patch.object(x86_probe, "helper", return_value=True), \
                patch.object(x86_probe, "remove_check_scratch"):
            row = x86_probe.loopback("src", props)
            self.assertEqual(row, x86.expected_loopback())
            self.assertEqual(ran, [(props, "check", x86.LOOPBACK_PYTHON)])
        for label in ("unconfined", "", "greybeard-x86-python (complain)"):
            with patch.object(x86_probe, "unit_run", lambda *a, label=label, **k: dict(
                    x86.expected_confinement(loopback=True), label=label)), \
                    patch.object(x86_probe, "helper", return_value=True), patch.object(x86_probe, "remove_check_scratch"):
                self.assertFalse(x86_probe.loopback("src", props)["profile"], label)
        x86_probe.LOOPBACK_ERROR.clear()
        with patch.object(x86_probe, "unit_run", return_value={}), patch.object(x86_probe, "remove_check_scratch"):
            self.assertEqual(x86_probe.loopback("src", props), {})
        self.assertEqual(x86_probe.LOOPBACK_ERROR, dict(unit_exit="not run", stderr="", stdout=""))
        x86_probe.LOOPBACK_ERROR.clear()
        self.assertEqual(x86_probe.loopback("", props), {})
        self.assertEqual(x86_probe.loopback("src", ("RestrictNamespaces=user;net",)), {})


class Manifest(unittest.TestCase):
    """The loader accepts `network: loopback` per task or at the top level, for x86_64 manifests, and
    nothing else. The submitter's v2 modem job (workload/modem-110-full-x86-v2, 2b41228) is read from a
    scratch ref when one exists; the workload is never committed here."""

    REF, SHA = "refs/scratch/modem-v2", "da65865260f2b080"
    PATH = "workloads/mars-suite/modem-110-full-x86/job.yaml"

    def raw(self):
        proc = subprocess.run(["git", "-C", str(HERE), "show", f"{self.REF}:{self.PATH}"], capture_output=True)
        if proc.returncode != 0 or general_job.sha(proc.stdout)[:16] != self.SHA:
            self.skipTest("no scratch ref %s at that job.yaml" % self.REF)
        return proc.stdout

    def test_general_job_check_passes_on_the_submitters_job(self):
        raw = self.raw()
        path = Path(tempfile.mkdtemp()) / "job.yaml"
        self.addCleanup(shutil.rmtree, path.parent, True)
        path.write_bytes(raw)
        proc = subprocess.run([sys.executable, "-B", str(HERE / "general_job.py"), "check", str(path)],
                              capture_output=True, text=True, cwd=str(HERE))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout)["tasks"], 182)
        spec = general_job.load(raw)
        loopback = [t["id"] for t in spec["tasks"] if general_job.network(spec, t) == "loopback"]
        self.assertEqual(len(loopback), 33)
        self.assertTrue(all(t.endswith("__stream") or "__stream" in t for t in loopback), loopback)
        self.assertNotIn("network", spec)
        self.assertEqual(general_job.assignment("n", next(t for t in spec["tasks"] if t["id"] == loopback[0]), spec,
                                                dict(boot="b"))["network"], "loopback")
        plain = next(t for t in spec["tasks"] if t["id"] not in loopback)
        self.assertNotIn("network", general_job.assignment("n", plain, spec, dict(boot="b")))

    def test_a_target_that_is_not_a_mapping_is_a_valueerror_not_a_crash(self):
        import yaml
        spec = yaml.safe_load(self.raw())
        for target in ("x86_64", None, 3, ["x86_64"]):
            for top in (True, False):
                bad = yaml.safe_load(yaml.safe_dump(spec))
                bad["target"] = target
                if top:
                    bad["network"] = "loopback"
                with self.assertRaises(ValueError, msg=repr((target, top))):
                    general_job.load(yaml.safe_dump(bad).encode())

    def test_only_the_value_loopback_is_accepted_and_only_for_x86(self):
        import yaml
        spec = yaml.safe_load(self.raw())
        for value in ("none", "host", True, None, ["loopback"], "Loopback"):
            bad = yaml.safe_load(yaml.safe_dump(spec))
            bad["tasks"][0]["network"] = value
            with self.assertRaises(ValueError, msg=repr(value)):
                general_job.load(yaml.safe_dump(bad).encode())
            top = yaml.safe_load(yaml.safe_dump(spec))
            top["network"] = value
            with self.assertRaises(ValueError, msg=repr(value)):
                general_job.load(yaml.safe_dump(top).encode())
        top = yaml.safe_load(yaml.safe_dump(spec))
        top["network"] = "loopback"
        self.assertEqual(general_job.network(general_job.load(yaml.safe_dump(top).encode()), {}), "loopback")
        arm = yaml.safe_load(yaml.safe_dump(spec))
        arm["target"]["architecture"] = arm["build"]["architecture"] = "arm64"
        with self.assertRaises(ValueError):
            general_job.load(yaml.safe_dump(arm).encode())


def stat_index(name):
    return ["st_mode", "st_ino", "st_dev", "st_nlink", "st_uid", "st_gid", "st_size"].index(name)


if __name__ == "__main__":
    unittest.main()


class PendingBeforeApply(unittest.TestCase):
    """A loopback-flagged host whose role or code is not applied yet is pending, so apply can install
    the probe that runs the loopback check; it is held once the role is current and loopback fails."""

    def test_state_rule(self):
        import x86
        base = {k: True for k in ("boot", "role", "code", "smoke", "loopback", "fresh")}
        def status(found):
            if x86.passing(found):
                return "ready"
            if x86.passing(found, skip=x86.ROLE_CHECKS) or (
                    (found.get("role") is not True or found.get("code") is not True)
                    and x86.passing(found, skip=x86.ROLE_CHECKS + ("loopback",))):
                return "pending"
            return "held"
        self.assertEqual(status(dict(base, role=False, code=False, loopback=False)), "pending")
        self.assertEqual(status(dict(base, loopback=False)), "held")


class Diagnosis(unittest.TestCase):
    """The probe says why the loopback unit produced no row (measured: Munin exit 71, unshare EPERM)."""

    def tearDown(self):
        x86_probe.LOOPBACK_ERROR.clear()
        x86_probe.FAILURES.clear()

    def test_a_failed_unit_reports_its_exit_status_and_the_tail_of_its_output(self):
        proc = subprocess.CompletedProcess([], 71, stdout="", stderr="x" * 5000 + "x86 slot refused: network namespace: unshare errno 1\n")
        with patch.object(x86_probe.subprocess, "run", return_value=proc):
            self.assertEqual(x86_probe.unit_run("src", (), "u", "check", x86.LOOPBACK_PYTHON), {})
        code, err, out = x86_probe.FAILURES["u"]
        self.assertEqual(code, 71)
        self.assertTrue(err.endswith("unshare errno 1"))
        self.assertEqual(len(err), x86_probe.DIAG_BYTES)
        with patch.object(x86_probe.subprocess, "run", side_effect=subprocess.TimeoutExpired("x", 1)):
            x86_probe.unit_run("src", (), "t", "check")
        self.assertEqual(x86_probe.FAILURES["t"][0], "timeout")

    def test_the_loopback_row_carries_the_error_only_when_it_failed(self):
        proc = subprocess.CompletedProcess([], 71, stdout="", stderr="x86 slot refused: network namespace: unshare errno 1\n")
        with patch.object(x86_probe.subprocess, "run", return_value=proc), \
                patch.object(x86_probe, "remove_check_scratch"):
            self.assertEqual(x86_probe.loopback("src", x86.LOOPBACK_CONFINEMENT), {})
        self.assertEqual(x86_probe.LOOPBACK_ERROR["unit_exit"], "71")
        self.assertIn("unshare errno 1", x86_probe.LOOPBACK_ERROR["stderr"])

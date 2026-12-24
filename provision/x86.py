"""The x86 worker class: pinned probes, admission, its own role and the synthetic control.

Nothing here feeds the Pi role fingerprint, the issue 5 and 6 pins or the synthetic build pin.
x86 hosts never enter enrolled/, so manage.state(), the REPLAY and MATRIX adapters and the
Pi synthetic campaign cannot see them. Evidence stays under local/controller/x86/.
"""
import argparse
import collections
import concurrent.futures
import contextlib
import errno
import fcntl
import getpass
import hashlib
import json
import math
import os
from pathlib import Path
import queue
import re
import secrets
import select
import shlex
import signal
import subprocess
import sys
import tempfile
import time

import x86_hosts
from x86_task import TEMP_LIMIT
from x86_hosts import HW_CLASS, SLOT_CPU_QUOTA, SLOT_MEMORY_MAX, records

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path += [str(ROOT / "cluster"), str(ROOT / "reference")]
import rehearse  # noqa: E402
import pilot  # noqa: E402

ARCH = "x86_64"
WORKLOAD = "synthetic-BPSK-AWGN-1024-v1/x86"
# Every file that shapes what an x86 host runs or how it is reached. `x86 activate` approves it.
ROLE = ("x86_role.yml", "x86_worker.py", "x86_probe.py", "x86_slot.py", "x86_gate.py", "x86_hosts.py",
        "x86_inventory.py", "x86_task.py", "x86_general.py",
        "../cluster/rehearse.py", "../reference/pilot.py", "../reference/audit.py")
# Staged on the host by the role, hashed there by x86_probe.code() and, before every slot, by
# x86_slot.verified() against code_hash(). Same order on both sides.
CODE = ("x86_worker.py", "../cluster/rehearse.py", "../reference/pilot.py", "../reference/audit.py",
        "x86_task.py")
# TEMP_LIMIT (x86_task, 90 °C) is the x86 class limit, applied only when the host exposes a sensor.
MIN_MBPS = 100
FRESH_SECONDS = 1000
HOST_RESERVE_KIB = 4 << 20  # 4 GiB kept for the host's own services.
SLOT_KIB = 512 << 10        # Matches SLOT_MEMORY_MAX.
NOT_APPLICABLE = ("power", "gpio", "led", "sd_card")
ROLE_CHECKS = ("boot", "role", "code", "smoke")
SLICE = 8
PLAY_SECONDS = 600
REFRESH_SECONDS = 200       # No new probe starts after this. Each probe is capped at 40 s.
REPLAYED = (0, 1, 2, 3, 1020, 1021, 1022, 1023)
SLOT_TASKS_MAX = 32
# Every slot, the role's smoke and the probe's check run as a transient user service under these
# properties, in the dedicated account's user manager, and then under x86_slot's Landlock ruleset.
# Only properties a confined process can be seen to obey are listed; x86_slot.check() observes
# each one. On a host that restricts unprivileged user namespaces a user manager starts the unit
# without PrivateNetwork, ProtectSystem or ProtectHome in force and ignores IPAddressDeny without
# root, so they are left out. Network isolation is by seccomp alone: @network-io is removed, so
# socket() and socketpair() fail with EPERM for every address family, which is what blocks UDP,
# pathname unix sockets and netlink; Landlock has no rule for them. io_uring, which has its own
# socket and connect operations the filter cannot see, is denied outright. Landlock adds a second
# layer for TCP only (every bind and connect denied), denies every write outside the slot's
# work directory, and scopes signals and abstract unix sockets to the slot's own domain. SysV IPC
# and POSIX message queues, which could reach another process of the account, are denied. The
# Landlock syscalls are allowed by name because @system-service lacks them. One syscall, group or
# variable per property, so the probe can validate each one. userfaultfd is denied as well (the
# kernel allows it unprivileged in user-mode-only form). The security boundary is that nothing
# unconfined runs as the slot account except the controller's own SSH sessions and its role;
# see MANAGEMENT.md, threat model. Behind it, tripwires: the controller's gate (x86_gate.py,
# gate_faults) compares the user manager's view of the exact slot unit with these properties
# before the launcher may start, and the launcher verifies them from inside (x86_slot.selfcheck)
# and refuses with x86_slot.REFUSED.
# process_vm_readv and process_vm_writev come in through @system-service's @ipc; they are denied
# outright, so cross-process memory access never rests on Yama alone (checks() still requires
# ptrace_scope >= 1 for ptrace itself).
# RuntimeMaxSec ends a slot the controller has lost (an SSH drop leaves a --wait unit running);
# dispatch also stops the unit when its call fails or times out.
SLOT_RUNTIME_MAX = 240
SLOT_TIMEOUT = 300           # The controller's SSH wait for one slot. Longer than RuntimeMaxSec.
# A general-runner task sizes its own unit (confinement()): MemoryMax is its peak_ram_mib plus
# MARGIN_MIB, which holds the launcher and the runner that share the unit's cgroup (x86_slot.MARGIN_MIB,
# a test keeps them equal), and RuntimeMaxSec is its timeout_seconds plus RUNTIME_MARGIN for staging.
# A task of 448 MiB and 200 s gets exactly the constants above: 512M and 240.
MARGIN_MIB = 64
RUNTIME_MARGIN = SLOT_RUNTIME_MAX - 200


def runtime_margin(seconds):
    """RuntimeMaxSec less timeout_seconds: at least RUNTIME_MARGIN, and 2% of a long task's
    timeout, so a 12 h task has 864 s for staging and teardown."""
    return max(RUNTIME_MARGIN, seconds // 50)

# A task whose timeout_seconds is at most this runs attached: one SSH session holds the gate and
# the receipt, as for every slot before. A longer task runs detached (x86_gate.py --detach): the
# controller's session ends once the gate releases the launcher, the receipt goes to a file on the
# host and the controller polls with short sessions. POLL_SECONDS is the gap between polls (a task
# over an hour polls every LONG_POLL_SECONDS). Contact lost for contact_budget() seconds of
# polls failing in a row, a unit inactive with no result for GONE_SECONDS in a row, or a unit
# still running DETACH_GRACE seconds past its RuntimeMaxSec, ends the attempt as lost. Losing
# contact never stops the unit: RuntimeMaxSec and the grace bound it.
ATTACHED_MAX_SECONDS = 200
POLL_SECONDS, LONG_POLL_SECONDS = 30, 60
DETACH_GRACE, DETACH_START, GONE_SECONDS = 120, 60, 120
CONTACT_MIN_SECONDS = 1800
# The relay's marker when it could not keep the receipt (write or fsync failed), and the status
# the controller gives a unit that systemd killed at RuntimeMaxSec with no receipt (a timeout).
RELAY_FAILED, UNIT_TIMEOUT = 74, 75


def contact_budget(seconds):
    """Wall time of polls failing in a row before a detached slot is given up as lost."""
    return max(CONTACT_MIN_SECONDS, seconds // 10)
CONFINEMENT = (
    "PrivateUsers=yes", "NoNewPrivileges=yes", "RestrictNamespaces=yes",
    "RestrictAddressFamilies=AF_UNIX", "SystemCallArchitectures=native",
    "SystemCallFilter=@system-service", "SystemCallFilter=landlock_create_ruleset",
    "SystemCallFilter=landlock_add_rule", "SystemCallFilter=landlock_restrict_self",
    "SystemCallFilter=~@network-io", "SystemCallFilter=~@keyring",
    "SystemCallFilter=~io_uring_setup", "SystemCallFilter=~io_uring_enter",
    "SystemCallFilter=~io_uring_register", "SystemCallFilter=~shmget",
    "SystemCallFilter=~msgget", "SystemCallFilter=~semget", "SystemCallFilter=~mq_open",
    "SystemCallFilter=~userfaultfd", "SystemCallFilter=~process_vm_readv",
    "SystemCallFilter=~process_vm_writev", "SystemCallErrorNumber=EPERM",
    "MemoryDenyWriteExecute=yes", "RestrictSUIDSGID=yes", "KeyringMode=private",
    "LockPersonality=yes", "UnsetEnvironment=LD_PRELOAD", "UnsetEnvironment=LD_LIBRARY_PATH",
    "UnsetEnvironment=LD_AUDIT", "UnsetEnvironment=GLIBC_TUNABLES",
    "CPUQuota=" + SLOT_CPU_QUOTA, "MemoryMax=" + SLOT_MEMORY_MAX, "MemorySwapMax=0",
    "TasksMax=" + str(SLOT_TASKS_MAX), "RuntimeMaxSec=" + str(SLOT_RUNTIME_MAX),
    "TimeoutStopSec=10",
    # The estate wins under contention: a slot is the first thing the kernel's OOM killer takes
    # and gets a fifth of the default CPU weight (cgroup v2, 100 by default).
    "OOMScoreAdjust=500", "CPUWeight=20")
# The loopback class (MANAGEMENT.md, "Loopback slots"). Only a host whose record says loopback
# runs it, and only for a task whose manifest says network loopback. The unit differs from
# CONFINEMENT in exactly three properties: the interpreter is LOOPBACK_PYTHON (a root-installed
# copy that an AppArmor profile lets create a user namespace), socket() and its network calls are
# no longer removed, and RestrictAddressFamilies and RestrictNamespaces widen to what the launcher
# needs. systemd's own PrivateNetwork is silently ignored by a user manager on a host that restricts
# unprivileged user namespaces (measured: "proceeding without"), so the launcher itself unshares a
# user and network namespace, maps the slot's uid, raises lo and verifies it (x86_slot.netns),
# before Landlock, and then denies every further namespace call with its own filter.
LOOPBACK_PYTHON = "/usr/local/libexec/greybeard-x86-python"
LOOPBACK_PROFILE = "greybeard-x86-python"      # The AppArmor profile name, attached to that path.
# AF_UNIX is in the unit's list only for socketpair(): systemd cannot split socket() from
# socketpair(), and the stream tasks pass m110_lan an anonymous pair (--rx-verdict-fd). Landlock
# (ABI 8) does not mediate a connect() to a pathname unix socket (measured: /run/user/UID/bus,
# systemd/private and the system bus all connect from inside a Landlock domain), so the launcher's
# own filter (x86_slot.namespace_filter) refuses socket(AF_UNIX) with EPERM: the pair is the only
# AF_UNIX object a slot can hold, and a connected STREAM pair cannot connect() anywhere (EISCONN).
# A DGRAM pair can: connect() or sendto() a pathname datagram socket (journald's /dev/log, the
# user manager's notify socket, measured). That is the residual, see MANAGEMENT.md, threat model.
# AF_INET6 is left out: the modem's socket list has none. Adding it later is this one word (and
# AF_INET6 in x86_slot.selfcheck/check, which then expect it to work).
LOOPBACK_FAMILIES = "AF_INET AF_UNIX"
LOOPBACK_NAMESPACES = "user net"
# PrivateUsers=no: with PrivateUsers=yes the user manager's executor creates the unit's user namespace
# while unconfined, and AppArmor (kernel.apparmor_restrict_unprivileged_userns=1, Ubuntu 24.04+) moves
# that process into its restricted `unprivileged_userns` profile. The helper's profile then only
# stacks with it (label `greybeard-x86-python//&unprivileged_userns`) and the launcher's own
# unshare(CLONE_NEWUSER) is refused (capable sys_admin DENIED, measured on Munin). The launcher
# creates the slot's one and only user namespace itself (uid and gid mapped to themselves, every
# capability dropped), so the final state is the same single-uid map the ordinary class has.
LOOPBACK_SWAPS = {"RestrictAddressFamilies=AF_UNIX": "RestrictAddressFamilies=" + LOOPBACK_FAMILIES,
                  "RestrictNamespaces=yes": "RestrictNamespaces=" + LOOPBACK_NAMESPACES,
                  "PrivateUsers=yes": "PrivateUsers=no"}
LOOPBACK_DROPS = ("SystemCallFilter=~@network-io",)
LOOPBACK_CONFINEMENT = tuple(LOOPBACK_SWAPS.get(p, p) for p in CONFINEMENT if p not in LOOPBACK_DROPS)


def is_loopback(conf):
    """True when conf is a loopback unit's property list (a sized variant included)."""
    return "RestrictAddressFamilies=" + LOOPBACK_FAMILIES in conf


def interpreter(conf):
    """The interpreter a unit with these properties runs the launcher under."""
    return LOOPBACK_PYTHON if is_loopback(conf) else "/usr/bin/python3"


# The launcher's exit status when the unit's confinement differs from CONFINEMENT. A slot that
# exits with it marks its host faulted: the host is held until `./fleet x86 clear NAME`.
REFUSED = 71
# The gate's status: the user manager's view of the slot unit differed from what the controller
# started, or the slot wrote before release. Also a host fault. Equal to x86_gate.GATED.
GATED = 72
GATE_SECONDS = 30            # From connecting to the gate's facts line.
LANDLOCK_CALLS = {"landlock_create_ruleset", "landlock_add_rule", "landlock_restrict_self"}
UNIT = ("/usr/bin/systemd-run", "--user", "--wait", "--pipe", "--quiet", "--collect", "--same-dir")
# Every remote command runs under this prefix: an empty environment, a fixed PATH, and the
# runtime directory systemctl --user and systemd-run need to find the user manager.
CLEAN_ENV = ('exec /usr/bin/env -i PATH=/usr/bin:/bin '
             'XDG_RUNTIME_DIR=/run/user/"$(/usr/bin/id -u)" ')
# The home layout the probe must observe. "root": owned by root and not group or world
# writable. "user": owned by the slot account. "absent": does not exist.
HOME_LAYOUT = {".": "root", ".ssh": "root", ".ssh/authorized_keys": "root", ".ssh/rc": "absent",
               ".config": "root", ".config/systemd": "root", ".config/systemd/user": "root",
               ".pam_environment": "root", ".local": "root",
               ".local/share": "root", ".local/lib": "root", ".local/state": "root",
               ".cache": "root", ".local/lib/greybeard-x86": "user", "scratch": "user"}
# The slot account's user manager environment, as `systemctl --user show-environment` reports it
# on Munin after host setup. The probe writes the account's own home, name and uid as {home},
# {user} and {uid}. Anything added (`systemctl --user set-environment`, an import from a desktop
# service) holds the host: the manager's environment reaches every slot. Another host's exact
# expectation is manager_env(name): this, changed only by its MANAGER_ENV_DIFFERENCES entry.
MANAGER_ENV = {
    "HOME": "{home}", "LANG": "en_US.UTF-8", "LOGNAME": "{user}", "USER": "{user}",
    "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:/usr/games:"
            "/usr/local/games:/snap/bin:/snap/bin",
    "SHELL": "/bin/sh", "XDG_RUNTIME_DIR": "/run/user/{uid}",
    "GTK_MODULES": "gail:atk-bridge", "QT_ACCESSIBILITY": "1",
    "XDG_DATA_DIRS": "/usr/local/share/:/usr/share/:/var/lib/snapd/desktop",
    "DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/{uid}/bus",
    "GSM_SKIP_SSH_AGENT_WORKAROUND": "true",
    "SSH_AUTH_SOCK": "/run/user/{uid}/gnupg/S.gpg-agent.ssh"}
# Reviewed differences from MANAGER_ENV, keyed by record name. "adds" holds each variable the host's
# manager has and Munin's lacks, with its exact value; "omits" holds each MANAGER_ENV variable the
# host's manager lacks. Exact names and values only: no wildcard, no value pattern. Anything else
# the host's manager differs by still holds it. role_fingerprint() hashes this map, so a change
# re-runs `x86 activate`, and differences() refuses the whole map if any entry names a variable in
# ENV_FORBIDDEN or matching ENV_FORBIDDEN_PATTERN, or adds one in ENV_NO_ADD. Those stay exactly
# as MANAGER_ENV has them on every host, with one exception: the optional key "path" gives PATH
# exactly, and is accepted only if its entries are absolute and are MANAGER_ENV["PATH"]'s entries
# in order with some left out (no new directory, nothing reordered), so it only narrows where code
# is found. The optional key "replaces" holds exact new values for MANAGER_ENV variables that are
# none of ENV_FORBIDDEN, ENV_NO_ADD or ENV_FORBIDDEN_PATTERN; a "replaces" variable is not also an
# addition or an omission. Saga's PATH equals Munin's, so it has no "path".
MANAGER_ENV_DIFFERENCES = {
    "x86-saga": dict(
        adds={"QTWEBENGINE_DICTIONARIES_PATH": "/usr/share/hunspell-bdic/"},
        omits=("GSM_SKIP_SSH_AGENT_WORKAROUND", "GTK_MODULES", "SSH_AUTH_SOCK"),
        reason="QTWEBENGINE_DICTIONARIES_PATH comes from root-owned /etc/environment.d "
               "(libqt6webengine6-data), not from the account; it names QtWebEngine's hunspell "
               "dictionary data, which no loader reads for code. Saga's fresh manager has no "
               "accessibility module, session-manager flag or agent socket."),
    "x86-gangleri": dict(
        adds={},
        omits=("GSM_SKIP_SSH_AGENT_WORKAROUND", "SSH_AUTH_SOCK"),
        path="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:/usr/games:"
             "/usr/local/games:/snap/bin",
        replaces={"XDG_DATA_DIRS": "/home/gbx86/.local/share/flatpak/exports/share:"
                                   "/var/lib/flatpak/exports/share:/usr/local/share/:/usr/share/"},
        reason="Linux Mint 22.3's fresh manager differs from Munin's in four ways, each narrower or "
               "equal. PATH lists /snap/bin once where Munin's lists it twice: the same directories "
               "in the same order, so no new place to find code. XDG_DATA_DIRS names the "
               "account's flatpak export directory and the system's, in place of snapd's: an "
               "XDG_DATA_DIRS entry is searched for data files (desktop entries, schemas, icons, "
               "MIME types), and neither python3 -I nor the bundle's binaries search it for code. "
               "The account cannot plant data there: /home/gbx86/.local/share is root-owned and "
               "0750 under setup-x86-account's LAYOUT, which the probe checks (HOME_LAYOUT), so "
               "flatpak/ cannot be created by the account. The fresh manager has no "
               "session-manager flag and no agent socket."),
    "x86-har": dict(
        adds={},
        omits=("GSM_SKIP_SSH_AGENT_WORKAROUND", "SSH_AUTH_SOCK"),
        path="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:/usr/games:"
             "/usr/local/games:/snap/bin",
        replaces={"XDG_DATA_DIRS": "/home/gbx86/.local/share/flatpak/exports/share:"
                                   "/var/lib/flatpak/exports/share:/usr/local/share/:/usr/share/"},
        reason="Linux Mint 22.3, the same four differences as x86-gangleri, each narrower or equal. "
               "PATH is the root-owned /etc/environment line alone: Mint pins snapd out "
               "(ubuntu-system-adjustments, /etc/apt/preferences.d/nosnap.pref), so no 990-snapd.conf "
               "lists /snap/bin a second time. XDG_DATA_DIRS is set by flatpak's "
               "/usr/lib/systemd/user-environment-generators/60-flatpak; it is searched for data "
               "files, and the account cannot create flatpak/ under its root-owned ~/.local/share. "
               "The two agent variables are set by gpg-agent's gpg-agent-ssh.socket, which host setup "
               "masks with a root-owned link before the manager first starts."),
    "x86-thridi": dict(
        adds={},
        omits=("GSM_SKIP_SSH_AGENT_WORKAROUND", "GTK_MODULES", "QT_ACCESSIBILITY", "SSH_AUTH_SOCK"),
        reason="Ubuntu 26.04 with no desktop session: the fresh manager has no session-manager flag, "
               "accessibility setting or agent socket. It adds nothing, and every value it has equals Munin's."),
}
# Variables that decide who a slot's processes are, where they find code or how they reach the
# manager. None may appear in MANAGER_ENV_DIFFERENCES, as an addition or an omission.
ENV_FORBIDDEN = frozenset((
    "PATH", "HOME", "SHELL", "USER", "LOGNAME", "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS",
    "GLIBC_TUNABLES", "LOCPATH", "NLSPATH", "BASH_ENV", "ENV",
    # *PATH variables a loader reads for code.
    "GI_TYPELIB_PATH", "GST_PLUGIN_PATH", "GST_PLUGIN_PATH_1_0", "GST_PLUGIN_SYSTEM_PATH",
    "GST_PLUGIN_SYSTEM_PATH_1_0", "GTK_PATH", "QT_PLUGIN_PATH", "QT_QPA_PLATFORM_PLUGIN_PATH",
    "QML2_IMPORT_PATH", "QML_IMPORT_PATH", "LIBRARY_PATH", "NODE_PATH", "LUA_PATH", "LUA_CPATH",
    "CLASSPATH", "PERL5LIB", "PERLLIB",
    "RUBYLIB"))
# Module lists a library loads code from. Never an addition; an omission only narrows what loads.
ENV_NO_ADD = frozenset(("GTK_MODULES", "GTK3_MODULES", "GIO_EXTRA_MODULES", "GIO_MODULE_DIR"))
ENV_FORBIDDEN_PATTERN = re.compile(r"LD_.*|PYTHON.*|GCONV.*|.*_PRELOAD")
ENV_NAME = re.compile(r"[A-Z_][A-Z0-9_]*")
# The only service, socket, path or timer units the slot account's manager may have active,
# besides greybeard-x86-slot-* (counted as `running`). Host setup masks the desktop units.
USER_UNITS = ("dbus.service", "dbus.socket")


def require(ok, why):
    if not ok:
        raise ValueError(why)


def base():
    return x86_hosts.folder()


def read(path):
    try:
        return json.loads(Path(path).read_bytes())
    except (FileNotFoundError, ValueError):
        return {}


def atomic(path, payload):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as tmp:
        tmp.write(payload)
    os.replace(tmp.name, path)


def role_fingerprint():
    h = hashlib.sha256()
    for name in ROLE:
        h.update(hashlib.sha256((HERE / name).read_bytes()).digest())
    h.update(hashlib.sha256("\n".join(CONFINEMENT).encode()).digest())
    h.update(hashlib.sha256("\n".join(LOOPBACK_CONFINEMENT + (LOOPBACK_PYTHON,)).encode()).digest())
    h.update(hashlib.sha256("\n".join(UNIT).encode()).digest())
    h.update(hashlib.sha256(json.dumps([MANAGER_ENV, differences()], sort_keys=True).encode()).digest())
    return h.hexdigest()


def narrower_path(path):
    """True if path is a PATH made only of MANAGER_ENV["PATH"]'s absolute entries, in their order,
    with none added and none reordered. It can only narrow where code is found."""
    if type(path) is not str:
        return False
    entries = path.split(":")
    if not all(e.startswith("/") for e in entries):
        return False
    remaining = iter(MANAGER_ENV["PATH"].split(":"))
    return all(e in remaining for e in entries)


def differences():
    """MANAGER_ENV_DIFFERENCES, checked whole. Raises ValueError on any entry that is not an exact,
    reviewed difference or that names a forbidden variable."""
    for name, entry in MANAGER_ENV_DIFFERENCES.items():
        require(type(name) is str and x86_hosts.NAME.fullmatch(name),
                "Invalid record name in the environment map")
        require(type(entry) is dict and {"adds", "omits", "reason"} <= set(entry)
                <= {"adds", "omits", "reason", "path", "replaces"}
                and type(entry["adds"]) is dict and type(entry["omits"]) is tuple
                and type(entry["reason"]) is str and entry["reason"].strip()
                and type(entry.get("replaces", {})) is dict,
                "Invalid environment map entry for " + name)
        names = list(entry["adds"]) + list(entry["omits"]) + list(entry.get("replaces", {}))
        require(len(set(names)) == len(names), "Repeated variable in the environment map for " + name)
        for var in names:
            require(type(var) is str and ENV_NAME.fullmatch(var),
                    "Invalid variable name in the environment map")
            require(var not in ENV_FORBIDDEN and not ENV_FORBIDDEN_PATTERN.fullmatch(var),
                    f"The environment map may not name {var} ({name})")
        require(not (set(entry["adds"]) | set(entry.get("replaces", {}))) & ENV_NO_ADD,
                "The environment map may not add or replace a module list: " + name)
        require(all(type(v) is str for v in entry["adds"].values())
                and all(type(v) is str for v in entry.get("replaces", {}).values()),
                "Invalid value in the environment map")
        require(not set(entry["adds"]) & set(MANAGER_ENV),
                "An addition replaces a MANAGER_ENV value: " + name)
        require(set(entry["omits"]) <= set(MANAGER_ENV), "An omission is not in MANAGER_ENV: " + name)
        require(set(entry.get("replaces", {})) <= set(MANAGER_ENV),
                "A replacement is not of a MANAGER_ENV variable: " + name)
        if "path" in entry:
            require(narrower_path(entry["path"]), "The path is not a narrowing of MANAGER_ENV's PATH: " + name)
    return MANAGER_ENV_DIFFERENCES


def manager_env(name):
    """The exact manager environment the probe and the gate must find on this record's host."""
    entry = differences().get(name, dict(adds={}, omits=()))
    env = {k: v for k, v in MANAGER_ENV.items() if k not in entry["omits"]}
    env.update(entry.get("replaces", {}))
    env.update(entry["adds"])
    if "path" in entry:
        env["PATH"] = entry["path"]
    return env


def confinement(limits=None, budget=None, loopback=False):
    """CONFINEMENT with one task's MemoryMax and RuntimeMaxSec. limits is the assignment's limits
    (peak_ram_mib and timeout_seconds); none gives the constant tuple. A peak_ram_mib above the
    host's memory budget (MiB) is refused here, before any unit starts. loopback gives the
    loopback class (LOOPBACK_CONFINEMENT) instead."""
    base_conf = LOOPBACK_CONFINEMENT if loopback else CONFINEMENT
    if limits is None:
        return base_conf
    peak, seconds = limits["peak_ram_mib"], limits["timeout_seconds"]
    if budget is not None and peak > budget:
        raise ValueError(f"peak_ram_mib {peak} is above the host's memory budget {budget}")
    size = {"MemoryMax": f"{peak + MARGIN_MIB}M", "RuntimeMaxSec": str(seconds + runtime_margin(seconds))}
    return tuple(f"{key}={size[key]}" if (key := prop.partition("=")[0]) in size else prop
                 for prop in base_conf)


# What a loopback slot's network namespace must show, from inside it (x86_slot.netns()): only lo,
# up; an outbound connect to a non-loopback address refused; a TCP and a UDP exchange on 127.0.0.1.
NETNS = dict(interfaces=["lo"], lo_up=True, outbound_refused=True, loopback_tcp=True, loopback_udp=True,
             unix=dict(socket_refused=True, pair=True, pair_connect_refused=True))


def expected_confinement(loopback=False):
    """What x86_slot.check() must observe inside a unit started under CONFINEMENT, or under
    LOOPBACK_CONFINEMENT with loopback: there `socket` and `network` are the loopback class's
    (AF_INET sockets work inside the namespace, socketpair(AF_UNIX) works, socket(AF_UNIX), AF_INET6
    and every other family are refused), `netns` is
    NETNS, and there is no landlock_tcp (Landlock handles no TCP: the namespace is the isolation)."""
    # selfcheck lists what x86_slot.selfcheck() and landlocked() found differing: a slot refuses
    # on any entry. landlock_tcp comes from a second unit whose filter allows socket(), so it is
    # Landlock's own TCP denial; in a slot seccomp denies socket() first (`socket`).
    row = dict(landlock=True, selfcheck=[], scratch_write=True, code_readonly=True,
               outside_write=True, devnull=True, proc_self=True, signal=True, landlock_tcp=True,
               socket=True, network=True, io_uring=True, ipc=True, personality=True, x32=True,
               keyring=True, process_vm=True, namespaces=True, no_new_privs=True, seccomp=True, wx=True,
               suid=True, users=True, cpu=f"{int(SLOT_CPU_QUOTA.rstrip('%')) * 1000} 100000",
               memory=str(SLOT_KIB << 10), swap="0", tasks=str(SLOT_TASKS_MAX))
    if loopback:
        del row["landlock_tcp"]
        row.update(netns=dict(NETNS), caps=True)
    return row


def same(a, b):
    """Equality of two JSON values by exact type: True is not 1, 1 is not 1.0. A proof compares
    with this, never with ==. (x86_slot.same and general_job.same are the same function; a test keeps them equal.)"""
    if type(a) is not type(b):
        return False
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(same(a[k], b[k]) for k in a)
    if isinstance(a, list):
        return len(a) == len(b) and all(same(x, y) for x, y in zip(a, b))
    return a == b


def loopback_state(rec, row):
    """The loopback capability of one host as its latest probe shows it:
      off        no flag, and neither the helper nor the profile file is on the host;
      unexpected no flag, but the helper or the profile file is there (a host that has them without the
                 flag is held: it was set up for loopback and never recorded, or the flag was dropped);
      ready      flagged, and the loopback check equals expected_loopback() exactly;
      stale      flagged and everything but the helper's own check holds: the helper is no longer
                 identical to the host's python3 (an upgrade), altered or mis-owned. Only the loopback
                 class is held, ordinary slots keep running: re-run setup-x86-account --loopback-only;
      faulted    flagged and anything else differs: only the loopback class is held, ordinary slots
                 keep running (the role, code and smoke checks prove them), and loopback tasks route
                 elsewhere or wait."""
    if not rec.get("loopback"):
        present = row.get("loopback_present")
        return "off" if same(present, dict(helper=False, profile=False)) else "unexpected"
    seen, want = row.get("loopback"), expected_loopback()
    if not isinstance(seen, dict) or type(seen.get("helper")) is not bool:
        return "faulted"
    rest = {k: v for k, v in seen.items() if k != "helper"}
    if not same(rest, {k: v for k, v in want.items() if k != "helper"}):
        return "faulted"
    return "ready" if seen["helper"] else "stale"


def loopback_ready(rec, row):
    """True when loopback-class tasks may run on this host."""
    return loopback_state(rec, row) == "ready"


LOOPBACK_NOTES = dict(stale="the loopback helper is not the host's python3 any more: re-run "
                            "setup-x86-account --loopback-only on the host",
                      unexpected="the loopback helper or profile is installed but the record has no loopback flag",
                      faulted="the loopback check failed on a host recorded as loopback: loopback tasks are held, "
                              "ordinary slots run")


def expected_loopback():
    """What the probe's loopback check must find on a host whose record says loopback: the
    loopback class's observed effects, the helper interpreter as the setup script installs it
    (`helper`) and the AppArmor profile attached to it (`profile`)."""
    return dict(expected_confinement(loopback=True), helper=True, profile=True)


def expected_hooks(name):
    """What the probe must find in the slot account's user manager on the named record's host:
    nothing an unconfined process of the account could have left to strip a slot's confinement
    before it starts, and the manager environment manager_env(name)."""
    return dict(dropins=[], runtime=[], control=[], transient=[], user_config=[],
                environment=manager_env(name), cron="denied", units=[], processes=[])


def fault_path(name):
    return base() / "faults" / (name + ".json")


def launcher():
    """The slot launcher source, streamed into every slot unit. Never installed on a host."""
    return (HERE / "x86_slot.py").read_text()


def code_hash():
    return hashlib.sha256(b"".join((HERE / name).read_bytes() for name in CODE)).hexdigest()


def gate_source():
    """The manager-side gate, streamed into the controller's SSH session for every slot."""
    return (HERE / "x86_gate.py").read_text()


def gate_digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def timespan(seconds):
    """A duration as `systemctl show` renders it: 240 is "4min", 10 is "10s"."""
    parts = []
    for name, size in (("d", 86400), ("h", 3600), ("min", 60), ("s", 1)):
        if seconds >= size:
            parts.append(f"{seconds // size}{name}")
            seconds %= size
    return " ".join(parts) or "0"


def gate_expected(conf=CONFINEMENT):
    """The unit's properties (conf, CONFINEMENT unless a task sized its own) and the slot unit's
    state as the user manager's `systemctl show` reports them (systemd 255, measured on Munin).
    SystemCallFilter is compared separately (filter_faults). A test keeps every CONFINEMENT
    property covered here or in filter_faults."""
    props = collections.defaultdict(list)
    for prop in conf:
        key, _, value = prop.partition("=")
        props[key].append(value)
    same = ("PrivateUsers", "NoNewPrivileges", "RestrictNamespaces", "RestrictAddressFamilies",
            "SystemCallArchitectures", "MemoryDenyWriteExecute", "RestrictSUIDSGID", "KeyringMode",
            "LockPersonality", "MemorySwapMax", "TasksMax", "OOMScoreAdjust", "CPUWeight")
    quota = int(props["CPUQuota"][0].rstrip("%"))
    size = props["MemoryMax"][0]
    expected = {key: props[key][0] for key in same}
    if expected["RestrictNamespaces"] != "yes":      # systemd lists the allowed namespaces sorted.
        expected["RestrictNamespaces"] = " ".join(sorted(expected["RestrictNamespaces"].split()))
    expected.update(
        SystemCallErrorNumber=str(getattr(errno, props["SystemCallErrorNumber"][0])),
        UnsetEnvironment=" ".join(props["UnsetEnvironment"]),
        CPUQuotaPerSecUSec=timespan(quota // 100) if quota % 100 == 0 else f"{quota * 10}ms",
        MemoryMax=str(int(size[:-1]) << {"K": 10, "M": 20, "G": 30}[size[-1]]),
        RuntimeMaxUSec=timespan(int(props["RuntimeMaxSec"][0])),
        TimeoutStopUSec=timespan(int(props["TimeoutStopSec"][0])),
        # Nothing added to the unit: no environment, no drop-in, no other command.
        Environment="", PassEnvironment="", EnvironmentFiles="", DropInPaths="",
        LoadState="loaded", ActiveState="active", SubState="running", Type="simple",
        ControlPID="0", Transient="yes",
        # A simple unit's own processes may not speak to the manager's notify socket. A loopback
        # slot can still send datagrams there (a DGRAM socketpair can sendto a pathname datagram
        # socket, MANAGEMENT.md threat model); this is what makes the manager ignore them.
        NotifyAccess="none")
    return expected


def resolve(name, groups, seen=()):
    """The syscalls one filter entry names, through the host's groups. None for an unknown group."""
    if not name.startswith("@"):
        return {name}
    if name in seen or name not in groups:
        return None
    found = set()
    for member in groups[name]:
        more = resolve(member, groups, seen + (name,))
        if more is None:
            return None
        found |= more
    return found


def filter_faults(shown, groups, conf=CONFINEMENT):
    """The unit's SystemCallFilter must be an allow list, no wider than CONFINEMENT resolved
    through the host's own groups, and must keep the Landlock calls. Narrower is not a fault
    (systemd 255 drops riscv_hwprobe from @system-service, measured); wider is."""
    allow, deny = set(), set()
    for prop in conf:
        key, _, value = prop.partition("=")
        if key == "SystemCallFilter":
            names = resolve(value.lstrip("~"), groups)
            if names is None:
                return ["SystemCallFilter:groups"]
            (deny if value.startswith("~") else allow).update(names)
    names = set(shown.split())
    if not shown or shown.startswith("~") or not names <= allow - deny or not LANDLOCK_CALLS <= names:
        return ["SystemCallFilter"]
    return []


def foreign(names):
    """Mappings outside /usr and the kernel's own areas (x86_slot.foreign_maps, read from outside)."""
    special = ("[heap]", "[stack]", "[vdso]", "[vvar]", "[vvar_vclock]", "[vsyscall]")
    return [name for name in names if name not in special
            and not (name.startswith("/usr/") and not name.endswith(" (deleted)"))]


def gate_faults(found, argv, name, conf=CONFINEMENT, budget=None):
    """Every way the gate's facts about one slot unit differ from what the controller started
    with argv. Empty only on an exact match; the gate token is sent only then. conf is the
    unit's properties (a task's own sizes) and budget the host's memory budget in MiB: a unit
    whose MemoryMax less MARGIN_MIB is above it is refused (`budget`)."""
    try:
        unit = next(a[len("--unit="):] for a in argv if a.startswith("--unit=")) + ".service"
        command = argv[argv.index("--") + 1:]
        shown, uid = found["show"], int(found["uid"])
        faults = [key for key, value in gate_expected(conf).items() if shown.get(key, "") != value]
        if budget is not None:
            size = shown.get("MemoryMax", "")
            if not size.isdigit() or (int(size) >> 20) - MARGIN_MIB > budget:
                faults.append("budget")
        if found["unit"] != unit:
            faults.append("unit")
        if shown.get("FragmentPath") != f"/run/user/{uid}/systemd/transient/{unit}":
            faults.append("FragmentPath")
        if shown.get("ControlGroup") != f"/user.slice/user-{uid}.slice/user@{uid}.service/app.slice/{unit}":
            faults.append("ControlGroup")
        pid = shown.get("MainPID", "0")
        if not pid.isdigit() or pid == "0" or found["procs"] != [pid]:
            faults.append("cgroup.procs")
        lines = found["exec"]
        if lines.get("ExecStart") != [[command[0], command, False]]:
            faults.append("ExecStart")
        faults += [key for key in ("ExecCondition", "ExecStartPre", "ExecStartPost", "ExecReload",
                                   "ExecStop", "ExecStopPost") if lines.get(key) != []]
        faults += filter_faults(shown.get("SystemCallFilter", ""), found["groups"], conf)
        main, python = found["main"], found["python"]
        # The interpreter is the one the unit's class names: a loopback unit runs the installed
        # copy and nothing else, an ordinary unit /usr/bin/python3.
        if is_loopback(conf):
            exe_ok = command[0] == LOOPBACK_PYTHON == python
        else:
            exe_ok = command[0] == "/usr/bin/python3" and python.startswith("/usr/bin/python3")
        if not (exe_ok and main.get("exe") == python):
            faults.append("exe")
        for key, want in (("seccomp", "2"), ("no_new_privs", "1"), ("threads", "1")):
            if main.get(key) != want:
                faults.append(key)
        if foreign(main.get("maps") or ["<none>"]):
            faults.append("maps")
        if main.get("environ") is None or any(re.fullmatch(r"LD_.*|GLIBC_TUNABLES", n) for n in main["environ"]):
            faults.append("environ")
        if found["manager_env"] != manager_env(name):
            faults.append("manager_env")
        if found["early_output"] is not False or found["exited"] is not None:
            faults.append("early")
    except (KeyError, TypeError, ValueError, AttributeError, StopIteration):
        return ["facts"]
    return faults


MAPS_NAMES = 8      # At most this many offending mapping names go into one fault record.


def maps_detail(found):
    """The mappings gate_faults refused, as "maps:NAME" entries (at most MAPS_NAMES, each cut at
    200 characters), so a fault record names what was seen. "maps:<none>" is an empty read: the
    process was gone or not yet mapped when the gate read it. Empty when maps are not in fault."""
    try:
        names = foreign(found["main"].get("maps") or ["<none>"])
    except (KeyError, TypeError, AttributeError):
        return []
    return ["maps:" + str(name)[:200] for name in sorted(names, key=str)[:MAPS_NAMES]]


def maps_only(out):
    """True when a gate refusal (its JSON payload) names nothing but mappings: the one refusal a
    single fresh attempt may clear. A persistent foreign mapping refuses again and holds."""
    try:
        faults = json.loads(out)
        return (isinstance(faults, list) and "maps" in faults
                and all(isinstance(f, str) and (f == "maps" or f.startswith("maps:")) for f in faults))
    except ValueError:
        return False


def spec_for(python):
    """The manifest an x86 slot builds from its installed copies (x86_worker.spec)."""
    spec = rehearse.manifest()
    spec["python"] = python
    spec["worker"] = hashlib.sha256((HERE / "x86_worker.py").read_bytes()).hexdigest()
    spec["hw_class"] = HW_CLASS
    return spec


@contextlib.contextmanager
def exclusive():
    base().mkdir(mode=0o700, parents=True, exist_ok=True)
    with (base() / "x86.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def remote(rec, argv, stdin=b"", timeout=60, token=None, conf=None, detach=None):
    """Run one argv on a host over its pinned SSH route. Output is data, never a command.
    With a token, argv is a slot unit and runs behind the gate (gated), whose properties are
    conf (a task's own, default CONFINEMENT) and which detaches when detach is (name, max bytes)."""
    pins = base() / "pins"
    pins.mkdir(mode=0o700, parents=True, exist_ok=True)
    if token is not None:
        return gated(rec, argv, token, timeout, pins, conf, detach)
    # One quoted string, so the remote shell passes each argument through unchanged, behind a
    # fixed prefix that empties the environment before any program the argv names runs.
    proc = subprocess.run(x86_hosts.command(rec, pins) + [CLEAN_ENV + shlex.join(argv)], input=stdin,
                          capture_output=True, timeout=timeout)
    return proc.returncode, proc.stdout


def read_until(proc, buffer, deadline, line):
    """Append the gate's output to buffer until a newline (line) or EOF. Raises on the deadline."""
    fd = proc.stdout.fileno()
    while not (line and b"\n" in buffer):
        left = deadline - time.monotonic()
        if left <= 0:
            raise subprocess.TimeoutExpired("ssh", 0)
        if select.select([fd], [], [], left)[0]:
            chunk = os.read(fd, 65536)
            if not chunk:
                return
            buffer += chunk


def gated(rec, argv, token, timeout, pins, conf=None, detach=None):
    """One slot behind the manager-side gate, in one SSH session (x86_gate.py). Returns (rc, out).
    The token is written only when gate_faults() finds nothing; otherwise (GATED, the faults as
    JSON). Raises subprocess.TimeoutExpired, after killing ssh, so the caller stops the unit.
    With detach (name, max bytes) the gate forks once the launcher is released, the session ends
    and out is one JSON line naming the file the receipt will land in (long_call polls it)."""
    command = ["/usr/bin/python3", "-I", "-B", "-c", gate_source(),
               *(["--detach", detach[0], str(detach[1])] if detach else []), *argv]
    deadline = time.monotonic() + timeout
    proc = subprocess.Popen(x86_hosts.command(rec, pins) + [CLEAN_ENV + shlex.join(command)],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            start_new_session=True)
    try:
        buffer = bytearray()
        read_until(proc, buffer, min(deadline, time.monotonic() + GATE_SECONDS), True)
        if b"\n" not in buffer:          # ssh or the gate failed before reporting.
            proc.stdin.close()
            return proc.wait(timeout=max(1, deadline - time.monotonic())), b""
        first, _, rest = bytes(buffer).partition(b"\n")
        try:
            faults = gate_faults(json.loads(first), argv, rec["name"], conf or CONFINEMENT,
                                 rec.get("mem_budget_mib") if conf else None) + (["early"] if rest else [])
        except ValueError:
            faults = ["facts"]
        if faults:
            proc.stdin.close()            # No token: the gate stops the unit.
            with contextlib.suppress(subprocess.TimeoutExpired):
                proc.wait(timeout=30)
            if "maps" in faults:
                faults += maps_detail(json.loads(first))
            return GATED, json.dumps(sorted(set(faults))).encode()
        proc.stdin.write(token.encode() + b"\n")
        proc.stdin.close()
        out = bytearray()
        read_until(proc, out, deadline, False)
        return proc.wait(timeout=max(1, deadline - time.monotonic())), bytes(out)
    except (subprocess.TimeoutExpired, BrokenPipeError):
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)
        proc.wait()
        raise subprocess.TimeoutExpired("ssh", timeout) from None


def probe(rec, keep_evidence=False):
    """Collect and store one host's facts. Store a failed probe too: negative evidence is kept.

    keep_evidence (the scheduled refresh) records a failure in the history only and leaves a
    good last snapshot in place, so status ages it to stale instead of overwriting it.
    """
    require(rec["enabled"], "A disabled x86 host is never probed")
    try:
        rc, out = remote(rec, ["/usr/bin/python3", "-I", "-B", "-", launcher(), *CONFINEMENT,
                              *(("--loopback", *LOOPBACK_CONFINEMENT) if rec.get("loopback") else ())],
                         (HERE / "x86_probe.py").read_bytes(), timeout=40)
        row = json.loads(out) if rc == 0 else {}
        if not isinstance(row, dict):
            row = {}
    except (OSError, ValueError, subprocess.SubprocessError):
        row = {}
    failed = not row
    row = row or dict(now=time.time(), error="probe failed")
    if not (failed and keep_evidence and read(base() / "snapshots" / (rec["name"] + ".json")).get("boot")):
        atomic(base() / "snapshots" / (rec["name"] + ".json"), json.dumps(row))
    history = base() / "history"
    history.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (history / (rec["name"] + ".jsonl")).open("a") as fp:
        fp.write(json.dumps(dict(row, probed=time.time())) + "\n")
    return row


def refresh(now=time.monotonic, probe_fn=None):
    """Scheduled probe of enabled hosts only. Skips cleanly while another x86 job holds the lock.

    Never touches a disabled host, never prints an address, key or error text, and stops
    starting new probes once REFRESH_SECONDS have passed. A failed probe keeps the last evidence.
    """
    probe_fn = probe_fn or probe
    try:
        with exclusive():
            deadline = now() + REFRESH_SECONDS
            outcome = {}
            for rec in x86_hosts.enabled():
                if now() >= deadline:
                    outcome[rec["name"]] = "deferred"
                    continue
                try:
                    row = probe_fn(rec, keep_evidence=True)
                    outcome[rec["name"]] = "probed" if row.get("boot") else "failed"
                except Exception as error:  # One host never stops the rest. Name the class only.
                    outcome[rec["name"]] = "failed"
                    print("x86 refresh: " + rec["name"] + ": " + type(error).__name__, file=sys.stderr)
    except BlockingIOError:
        return dict(skipped="another x86 job holds the lock", probed={})
    return dict(probed=outcome, failed=sum(v != "probed" for v in outcome.values()))


def checks(rec, row, receipt, release, now):
    """Each admission check: True, False, or "n/a". Only temperature may be n/a and still admit."""
    def test(fn):
        try:
            return bool(fn())
        except (KeyError, TypeError, ValueError, AttributeError):
            return False
    role = role_fingerprint()
    result = dict(
        arch=test(lambda: row["arch"] == ARCH),
        fresh=test(lambda: -30 <= now - row["now"] < FRESH_SECONDS),
        boot=test(lambda: row["boot"] and receipt.get("boot") == row["boot"]),
        # The receipt also records the slot cap installed on the host and the account the role
        # ran as, so `set --slots` or `set --user` re-applies before the host is admitted.
        role=test(lambda: receipt.get("role") == role == release.get("role")
                  and receipt.get("slots") == rec["slots"] and receipt.get("user") == rec["user"]
                  and receipt.get("cap") == cap(rec, row)),
        code=test(lambda: row["code"] == code_hash()),
        smoke=test(lambda: receipt["smoke"]["conditions"] == 4),
        clock=test(lambda: row["synced"] == "yes"),
        link=test(lambda: row["carrier"] == "1" and row["operstate"] == "up"
                  and int(row["speed"]) >= MIN_MBPS),
        memory=test(lambda: row["available"] > HOST_RESERVE_KIB + rec["slots"] * SLOT_KIB),
        temperature=("n/a" if row.get("temp") == "" else
                     test(lambda: 0 < int(row["temp"]) < TEMP_LIMIT)),
        slots=test(lambda: row["running"] == 0 and 0 < rec["slots"] <= max(1, row["cpus"] // 2)),
        manager=test(lambda: row["manager"] in ("running", "degraded")),
        cgroup=test(lambda: {"cpu", "memory", "pids"} <= set(row["delegated"])),
        # The memory budget leaves the host its floor and the task cap fits its cores.
        # The scratch filesystem was measured: disk admission has nothing to go on without it.
        capacity=test(lambda: 0 < effective(rec, row)[0] <= (int(row["kib"]) >> 10) - x86_hosts.HOST_FLOOR_MIB
                      and 0 < effective(rec, row)[1] <= int(row["cpus"])
                      and 0 < int(row["scratch_kib"]) <= int(row["scratch_total_kib"])),
        # Yama ptrace_scope 1 or more: a slot process may ptrace only its own descendants.
        yama=test(lambda: int(row["yama"]) >= 1),
        # Every confinement property observed in force. One missing property holds the host.
        confined=test(lambda: row["confinement"] == expected_confinement()),
        # The slot account's home is root-owned where a write could persist or reach a login.
        home=test(lambda: row["home"] == HOME_LAYOUT),
        # No drop-in, runtime unit, manager environment change, crontab or desktop service.
        hooks=test(lambda: row["hooks"] == expected_hooks(rec["name"])),
        # A record that says loopback: the helper, its profile and a working namespace, observed in a
        # loopback-class unit (expected_loopback). A host without the flag has nothing to show.
        # A loopback fault holds only the loopback class (Route admits loopback tasks on "ready" alone):
        # ordinary slots are proven by role, code and smoke, which a failed loopback check does not touch.
        # Only "unexpected", a helper or profile on a host never recorded for loopback, holds the host.
        loopback=test(lambda: loopback_state(rec, row) in ("off", "ready", "stale", "faulted")),
        # No slot on this host has refused its confinement since the operator last cleared it.
        fault=test(lambda: not fault_path(rec["name"]).exists()),
    )
    result.update({key: "n/a" for key in NOT_APPLICABLE})
    return result


def effective(rec, row):
    """(mem_budget_mib, max_tasks) for the general runner: the record's, else derived from row."""
    return x86_hosts.effective(rec, row)


def cap(rec, row):
    """The slot count the host installs: at least the record's slot cap (the synthetic campaign)
    and at least the general runner's task cap. The launcher enforces the lower of this and the
    count each run names."""
    return max(rec["slots"], effective(rec, row)[1])


def passing(result, skip=()):
    return all(value is True or (key == "temperature" and value == "n/a")
               for key, value in result.items() if key not in NOT_APPLICABLE and key not in skip)


def state(now=None):
    """{name: (status, record, snapshot, checks)}. A disabled host is "disabled" and never scheduled."""
    now = time.time() if now is None else now
    release = read(base() / "release")
    result = {}
    for rec in records():
        name = rec["name"]
        if not rec["enabled"]:
            result[name] = ("disabled", rec, {}, {})
            continue
        row = read(base() / "snapshots" / (name + ".json"))
        if not row.get("boot"):
            result[name] = ("offline", rec, row, {})
            continue
        found = checks(rec, row, read(base() / "managed" / (name + ".json")), release, now)
        if not found["fresh"]:
            status = "stale"
        elif passing(found):
            status = "ready"
        elif passing(found, skip=ROLE_CHECKS) or (
                (found.get("role") is not True or found.get("code") is not True)
                and passing(found, skip=ROLE_CHECKS + ("loopback",))):
            # The loopback check runs in the role's own probe, so a host whose role or code is not yet
            # applied cannot pass it: it is pending (apply may run), never admitted for tasks.
            status = "pending"
        else:
            status = "held"
        result[name] = (status, rec, row, found)
    return result


def status():
    """The separate `x86` key of ./fleet status. Reads stored evidence only."""
    members = state()
    counts = collections.Counter(s for s, *_ in members.values())
    release = read(base() / "release")
    return dict(
        hw_class=HW_CLASS, designated=len(members),
        enabled=sum(rec["enabled"] for _, rec, _, _ in members.values()),
        ready=counts["ready"],
        slots_ready=sum(rec["slots"] for s, rec, _, _ in members.values() if s == "ready"),
        **{key: counts[key] for key in ("pending", "held", "stale", "offline", "disabled")},
        released_role=bool(release) and release.get("role") == role_fingerprint(),
        hosts={name: dict(state=s, enabled=rec["enabled"], slots=rec["slots"],
                          mem_budget_mib=effective(rec, row)[0], max_tasks=effective(rec, row)[1],
                          arch=row.get("arch"), loopback=loopback_state(rec, row) if row else "off",
                          loopback_note=LOOPBACK_NOTES.get(loopback_state(rec, row) if row else "off", ""),
                          failed=sorted(k for k, v in found.items() if v is False),
                          not_applicable=sorted(k for k, v in found.items() if v == "n/a"))
               for name, (s, rec, row, found) in members.items()})


def activate():
    atomic(base() / "release", json.dumps(dict(role=role_fingerprint(), utc=time.time())))
    return dict(released_role=True)


def new_dir(label):
    parent = base() / "jobs"
    parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix=label + "-", dir=parent))


def bundles():
    """The registered x86 general-runner bundles staged on this controller, verified and
    extracted (x86_general.staged). Loaded lazily: the synthetic campaign never needs it."""
    import x86_general
    return x86_general.staged()


def play(names, folder, staged=(), caps=None):
    """Run the x86 role on the named enabled hosts. Returns the hosts Ansible reports clean.
    The role stages files only; the smoke slot runs afterwards, from the controller, behind the
    gate like every slot (apply). staged lists the general-runner bundles the role copies to
    the staging directory's bundles/ (untrusted storage, reverified by every bundle slot)."""
    selected = folder / "selected"
    selected.write_text("\n".join(sorted(names)) + "\n")
    extra = folder / "bundles.json"
    extra.write_text(json.dumps(dict(x86_bundles=list(staged), x86_caps=dict(caps or {}))))
    pool = x86_hosts.POOL
    env = dict(os.environ, ANSIBLE_CONFIG=str(HERE / "ansible.cfg"),
               ANSIBLE_HOME=str(pool / "ansible-home"),
               ANSIBLE_LOCAL_TEMP=str(pool / "ansible-home/tmp"),
               ANSIBLE_NOCOLOR="1", ANSIBLE_FORCE_COLOR="0",
               ANSIBLE_HOST_KEY_CHECKING="True")  # Overrides whatever the caller exported.
    env["PATH"] = str(pool / "venv/bin") + os.pathsep + env["PATH"]
    cmd = [str(pool / "venv/bin/ansible-playbook"), "-i", str(HERE / "x86_inventory.py"),
           str(HERE / "x86_role.yml"), "--limit", "@" + str(selected), "-e", "@" + str(extra),
           "--forks", str(len(names))]
    with (folder / "log").open("wb") as log:
        proc = subprocess.Popen(cmd, cwd=ROOT, env=env, stdout=log, stderr=log,
                                start_new_session=True)
        try:
            proc.wait(timeout=PLAY_SECONDS)
        except subprocess.TimeoutExpired:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
            raise ValueError(f"The x86 role run exceeded {PLAY_SECONDS} s and was killed. "
                             f"See {folder / 'log'}; no receipt was written") from None
    clean = []
    for line in (folder / "log").read_text(errors="replace").splitlines():
        m = re.match(r"^(x86-[a-z0-9-]+)\s+:\s+ok=", line)
        if m and m[1] in names:
            fields = {k: int(v) for k, v in re.findall(r"(\w+)=(\d+)", line)}
            if fields.get("ok") and fields.get("unreachable") == fields.get("failed") == 0:
                clean.append(m[1])
    return clean


def check_row(row, task, mid, worker):
    require(row["manifest"] == mid and pilot.canonical(row["task"]) == pilot.canonical(task),
            "Result input differs from the approved manifest")
    require(row["host"] == worker["host"] and row["boot"] == worker["boot"], "Result host or boot mismatch")
    require(row["hw_class"] == HW_CLASS and row["arch"] == ARCH, "Result hardware class mismatch")
    require(type(row["errors"]) is int and 0 <= row["errors"] <= task["bits"]
            and (task["eb_n0_db"] is not None or row["errors"] == 0)
            and 0 < row["seconds"] < 100 and 0 < row["rss_KiB"] <= SLOT_KIB
            and type(row["cpu"]) is int and type(row["slot"]) is int
            and 0 <= row["slot"] < worker["slots"], "Invalid task measurements")
    for point in ("before", "after"):
        sample = row[point]
        require((sample["temp"] is None or 0 < sample["temp"] < TEMP_LIMIT)
                and sample["available"] > HOST_RESERVE_KIB and math.isfinite(sample["utc"]),
                "Host guard failed")


def slot_argv(mid, start, count, slots, unit, gate):
    """One confined slot: the launcher waits for the token whose SHA-256 is gate, verifies its
    own confinement and the staged runner against code_hash(), applies Landlock, then runs it.
    The launcher travels in the argv, so the host cannot change it."""
    return [*UNIT, "--unit=" + unit, *("-p" + p for p in CONFINEMENT),
            "--", "/usr/bin/python3", "-I", "-B", "-c", launcher(), "slot", unit, gate, code_hash(),
            mid, str(start), str(count), str(slots)]


def hold(rec, unit, root, status=REFUSED, faults=b""):
    """A slot refused its confinement, or the gate refused the unit: a host fault. Hold the host
    and say so."""
    path = fault_path(rec["name"])
    reason = "gate refused: unit differs" if status == GATED else "slot refused: confinement differs"
    if not path.exists():
        try:
            found = json.loads(faults) if faults else []
        except ValueError:
            found = []
        atomic(path, json.dumps(dict(utc=time.time(), unit=unit, job=str(root), status=status,
                                     reason=reason, faults=found)))
    print(f"x86: {rec['name']} {reason}; host held until ./fleet x86 clear {rec['name']}",
          file=sys.stderr)


def run_slot(run, rec, root, unit, mid, start, count):
    """One gated slot. (rc, out), or None when it was lost or refused (refusals hold the host).
    A gate refusal that names only mappings gets one fresh attempt under a new unit: an early
    read can catch the launcher's startup (the loader's cache file, measured), while an injected
    mapping persists and holds the host on the second refusal."""
    for again in (False, True):
        token = secrets.token_hex(16)
        try:
            rc, out = run(rec, slot_argv(mid, start, count, rec["slots"], unit, gate_digest(token)),
                          timeout=SLOT_TIMEOUT, token=token)
        except (OSError, subprocess.SubprocessError):
            stop(run, rec, unit)  # A timeout or a dropped link can leave the unit running.
            return None
        if rc == 255:             # ssh's own failure: the unit may still be running.
            stop(run, rec, unit)
        if rc == GATED and not again and maps_only(out):
            unit += "-r"
            continue
        break
    if rc in (REFUSED, GATED):
        hold(rec, unit, root, rc, out if rc == GATED else b"")
        return None
    return rc, out


def clear(name):
    """Release a host held by a slot refusal, after the operator has found and removed the cause.
    The next probe must still pass every admission check."""
    require(name in {rec["name"] for rec in records()}, "No such x86 host")
    path = fault_path(name)
    held = path.exists()
    with contextlib.suppress(FileNotFoundError):
        path.unlink()
    return dict(cleared=held)


def long_call(rec, mode, name, unit="", timeout=60, run=None):
    """One short session of the gate's detached-task modes (x86_gate.long_main): poll answers a
    JSON line {rc, size, active}, fetch writes the receipt file, discard removes both files."""
    return (run or remote)(rec, ["/usr/bin/python3", "-I", "-B", "-c", gate_source(), mode, name, unit],
                           timeout=timeout)


def stop(run, rec, unit):
    """Stop a slot unit the controller lost. Best effort: RuntimeMaxSec is the backstop."""
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        run(rec, ["/usr/bin/systemctl", "--user", "stop", unit], timeout=30)


def smoke(rec, mid, boot, folder, run=None):
    """The four-condition admission slot, run from the controller behind the gate. Its output
    is kept as evidence in folder. None when the slot was lost, failed or refused."""
    run = run or remote
    unit = f"greybeard-x86-slot-smoke-{mid[:12]}-{boot[:8]}-{secrets.token_hex(4)}"
    result = run_slot(run, rec, folder, unit, mid, 0, 4)
    if result is None or result[0] != 0:
        return None
    atomic(folder / (rec["name"] + ".smoke"), result[1].decode(errors="replace"))
    return result[1]


def apply(run=None):
    """Install the approved x86 role on enabled hosts and store a per-boot receipt."""
    release = read(base() / "release")
    if release.get("role") != role_fingerprint():
        return {"policy_update_required": True}
    with exclusive():
        members = state()
        names = [n for n, (s, *_) in members.items() if s in ("pending", "ready")]
        if not names:
            return dict(configured=0, failed=0)
        groups = collections.defaultdict(list)
        for name in names:
            groups[members[name][2]["python"]].append(name)
        confirmed = []
        staged = bundles()
        for python, group in groups.items():
            spec = spec_for(python)
            mid = pilot.digest(pilot.canonical(spec))
            folder = new_dir("apply")
            caps = {n: cap(members[n][1], members[n][2]) for n in group}
            for name in play(group, folder, staged, caps):
                rec, before = members[name][1], members[name][2]
                try:
                    out = smoke(rec, mid, before["boot"], folder, run)
                    require(out is not None, "Synthetic admission slot failed or was refused")
                    after = probe(rec)
                    require(after.get("boot") == before["boot"], "Host rebooted during apply")
                    worker = dict(host=before["name"], boot=before["boot"], slots=rec["slots"])
                    rows = [json.loads(line) for line in out.splitlines() if line.strip()]
                    require(len(rows) == 4, "Incomplete synthetic admission test")
                    for row, task in zip(rows, spec["tasks"][:4]):
                        check_row(row, task, mid, worker)
                        require(row["errors"] == pilot.simulate(task),
                                "Synthetic admission result differs from controller replay")
                except (OSError, ValueError, KeyError, TypeError):
                    continue
                atomic(base() / "managed" / (name + ".json"), json.dumps(dict(
                    boot=before["boot"], role=release["role"], slots=rec["slots"], user=rec["user"],
                    cap=caps[name],
                    utc=time.time(), evidence=str(folder), bundles=[b["sha"] for b in staged],
                    smoke=dict(conditions=4, bits=400000, source=mid))))
                confirmed.append(name)
        return dict(configured=len(confirmed), failed=len(names) - len(confirmed))


def dispatch(root, mid, spec, roster, hosts, starts, attempt, run=None):
    """Run slices across every admitted slot. Never more concurrent slices per host than its cap.

    A malformed or invalid row ends that slice as failed. A conflicting replay fails the campaign.
    """
    run = run or remote
    tokens = queue.Queue()
    for rec in hosts:
        for _ in range(rec["slots"]):
            tokens.put(rec)
    tag = hashlib.sha256(root.name.encode()).hexdigest()[:12]
    accepted = root / "accepted"

    def one(start):
        rec = tokens.get()
        try:
            if fault_path(rec["name"]).exists():  # A host that refused once gets no more slices.
                return start, rec["name"], False, []
            result = run_slot(run, rec, root, f"greybeard-x86-slot-{tag}-{attempt}-{start}", mid, start, SLICE)
            if result is None:
                return start, rec["name"], False, []
            rc, out = result
        finally:
            tokens.put(rec)
        rows = []
        for offset, line in enumerate(out.splitlines()[:SLICE]):
            try:
                row = json.loads(line)
                check_row(row, spec["tasks"][start + offset], mid, roster[rec["name"]])
            except (ValueError, KeyError, TypeError):
                break
            rows.append(row)
        outcomes = []
        for offset, row in enumerate(rows):
            path = accepted / f"{start + offset}.json"
            existed = path.exists()
            pilot.publish(path, row)  # Raises on a conflicting retry.
            outcomes.append("replayed" if existed else "accepted")
        return start, rec["name"], rc == 0 and len(outcomes) == SLICE, outcomes

    with concurrent.futures.ThreadPoolExecutor(max_workers=tokens.qsize()) as pool:
        return list(pool.map(one, starts))


def campaign(run=None, probe_fn=None):
    """The 1,024-task synthetic control on admitted x86 slots, verified like the Pi control."""
    probe_fn = probe_fn or probe
    with exclusive():
        members = state()
        hosts = [rec for s, rec, _, _ in members.values() if s == "ready"]
        require(hosts, "No admitted x86 host")
        release, now = read(base() / "release"), time.time()
        before = {}
        for rec in hosts:
            row = probe_fn(rec)
            receipt = read(base() / "managed" / (rec["name"] + ".json"))
            require(passing(checks(rec, row, receipt, release, now)), "Preflight failed for " + rec["name"])
            before[rec["name"]] = row
        pythons = {row["python"] for row in before.values()}
        require(len(pythons) == 1, "Python versions differ")
        spec = spec_for(pythons.pop())
        mid = pilot.digest(pilot.canonical(spec))
        root = new_dir("ber")
        roster = {rec["name"]: dict(host=before[rec["name"]]["name"], boot=before[rec["name"]]["boot"],
                                    slots=rec["slots"], digest=rec["digest"]) for rec in hosts}
        atomic(root / "roster", json.dumps(roster))
        accepted = root / "accepted"
        accepted.mkdir(mode=0o700)
        (accepted / "manifest").write_bytes(pilot.canonical(spec))
        begin = time.time()
        starts = list(range(0, 1024, SLICE))
        log = dispatch(root, mid, spec, roster, hosts, starts, 0, run)
        for attempt in (1, 2, 3):
            done = {start for start, _, ok, _ in log if ok}
            failed = [start for start in starts if start not in done]
            if not failed:
                break
            require(attempt < 3, "Two retries exhausted")
            log += dispatch(root, mid, spec, roster, hosts, failed, attempt, run)
        atomic(root / "decisions", json.dumps(log))
        result = rehearse.validate(accepted, spec)
        rows = {t["id"]: json.loads((accepted / f"{t['id']}.json").read_bytes()) for t in spec["tasks"]}
        for i in REPLAYED:
            require(rows[i]["errors"] == pilot.simulate(spec["tasks"][i]), "Controller replay differs")
        for rec in hosts:
            row = probe_fn(rec)
            require(row.get("boot") == before[rec["name"]]["boot"], "Host rebooted during campaign")
        used = collections.Counter(r["host"] for r in rows.values())
        by_name = {v["host"]: k for k, v in roster.items()}
        result.update(
            workload=WORKLOAD, hw_class=HW_CLASS, arch=ARCH, tasks=len(rows),
            hosts={by_name[h]: dict(hw_class=HW_CLASS, arch=ARCH, tasks=n,
                                    slots=roster[by_name[h]]["slots"]) for h, n in used.items()},
            slots_used=len({(r["host"], r["slot"]) for r in rows.values()}),
            batches=len(log), unsuccessful_batches=sum(not ok for _, _, ok, _ in log),
            peak_c=max((r[p]["temp"] or 0) for r in rows.values() for p in ("before", "after")) / 1000,
            peak_kib=max(r["rss_KiB"] for r in rows.values()),
            replayed=len(REPLAYED), elapsed_s=round(time.time() - begin, 3), verified=True)
        atomic(root / "summary", json.dumps(result, indent=2))
        atomic(base() / "latest-campaign", str(root))
        result.pop("manifest")
        return result


def auto_or_int(text):
    return "auto" if text == "auto" else int(text)


def main(argv=None):
    os.umask(0o077)
    parser = argparse.ArgumentParser(prog="fleet x86", description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    add = sub.add_parser("add", help="Write a new private host record with a pinned key")
    add.add_argument("name")
    add.add_argument("--host", required=True, help="Host name the controller resolves")
    add.add_argument("--user", default=getpass.getuser())
    add.add_argument("--identity", default="~/.ssh/id_ed25519")
    add.add_argument("--slots", type=int, required=True)
    flag = add.add_mutually_exclusive_group(required=True)
    flag.add_argument("--enabled", dest="enable", action="store_true")
    flag.add_argument("--disabled", dest="enable", action="store_false")
    source = add.add_mutually_exclusive_group(required=True)
    source.add_argument("--key", help="Operator-supplied 'ssh-ed25519 BASE64' host key")
    source.add_argument("--from-known-hosts", nargs="?", const="~/.ssh/known_hosts",
                        help="Pin the one ed25519 key a trusted known_hosts file already holds")
    change = sub.add_parser("set", help="Change a record's slot cap, enabled flag or account")
    change.add_argument("name")
    change.add_argument("--slots", type=int)
    change.add_argument("--mem-budget", type=auto_or_int, metavar="MIB|auto",
                        help="Memory the general runner may commit on this host, in MiB; auto derives it")
    change.add_argument("--max-tasks", type=auto_or_int, metavar="N|auto",
                        help="Tasks the general runner may run at once on this host; auto derives it")
    change.add_argument("--controller", dest="controller", action="store_true", default=None,
                        help="This host also runs the controller: no derived budget or task cap")
    change.add_argument("--not-controller", dest="controller", action="store_false")
    change.add_argument("--loopback", dest="loopback", action="store_true", default=None,
                        help="This host has the loopback network capability (setup-x86-account --loopback)")
    change.add_argument("--no-loopback", dest="loopback", action="store_false")
    change.add_argument("--user", help="Account the slots run under on that host")
    change.add_argument("--identity", help="Controller private key for that account. Must exist")
    toggle = change.add_mutually_exclusive_group()
    toggle.add_argument("--enable", dest="enable", action="store_true", default=None)
    toggle.add_argument("--disable", dest="enable", action="store_false")
    sub.add_parser("list", help="Show designated hosts without key material")
    sub.add_parser("probe", help="Refresh stored facts for enabled hosts over pinned SSH")
    sub.add_parser("refresh", help="Scheduled probe of enabled hosts. Skips while an x86 job runs")
    sub.add_parser("status", help="Admission state from stored evidence. No network operations")
    sub.add_parser("activate", help="Approve the current x86 role fingerprint")
    sub.add_parser("apply", help="Install the approved x86 role and store per-boot receipts")
    sub.add_parser("pilot", help="Run and verify the 1,024-task synthetic control on x86 slots")
    release = sub.add_parser("clear", help="Release a host held because a slot refused its confinement")
    release.add_argument("name")
    args = parser.parse_args(argv)
    if args.action == "add":
        known = Path(args.from_known_hosts).expanduser() if args.from_known_hosts else None
        result = x86_hosts.add(args.name, args.host, args.user, args.identity, args.slots,
                               args.enable, key=args.key, known_hosts=known)
    elif args.action == "set":
        result = x86_hosts.update(args.name, slots=args.slots, enable=args.enable,
                                  user=args.user, identity=args.identity,
                                  mem_budget=args.mem_budget, max_tasks=args.max_tasks,
                                  controller=args.controller, loopback=args.loopback)
    elif args.action == "list":
        result = {"hosts": [dict(rec, ssh="<pinned>") for rec in records()]}
    elif args.action == "probe":
        result = {}
        for rec in x86_hosts.enabled():
            row = probe(rec)
            result[rec["name"]] = "probed" if row.get("boot") else "failed"
        result = dict(probed=result, x86=status())
    elif args.action == "refresh":
        result = refresh()
    elif args.action == "status":
        result = status()
    elif args.action == "activate":
        result = activate()
    elif args.action == "apply":
        result = apply()
    elif args.action == "clear":
        result = clear(args.name)
    else:
        result = campaign()
    print(json.dumps(result, sort_keys=True))
    if result.get("failed") or result.get("policy_update_required"):
        raise SystemExit(1)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, BlockingIOError) as error:
        raise SystemExit(str(error)) from None

#!/usr/bin/python3 -IB
"""Root-owned wrapper: run one project verifier in a transient systemd unit.

Installed by provision/setup-verify-sandbox as /usr/local/libexec/greybeard-verify,
callable by the controller user through one sudoers rule. The verifier runs as
a DynamicUser with no network, a read-only view of exactly two staged
directories, and a time and memory limit. It never runs as the controller user.
"""
import json
import os
from pathlib import Path
import re
import stat
import sys

STAGE = Path("/var/lib/greybeard-verify/stage")
TOKEN = re.compile(r"[ab][A-Za-z0-9_]{6,40}")
WORD = re.compile(r"[A-Za-z0-9._+=:,/-]{0,400}")
ARGV_BYTES = 64 * 1024


def fail(why):
    sys.stderr.write(why + "\n")
    raise SystemExit(64)


def staged(token, owner):
    if not TOKEN.fullmatch(token):
        fail("token")
    path = STAGE / token
    info = path.lstat()
    if not path.is_dir() or path.is_symlink() or info.st_uid != owner:
        fail("stage")
    return path


def read_argv(attempt):
    """argv.json from the controller-owned stage: a regular file, never a link, bounded."""
    try:
        fd = os.open(attempt / "argv.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        fail("argv file")
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > ARGV_BYTES:
            fail("argv file")
        raw = os.read(fd, ARGV_BYTES + 1)
    finally:
        os.close(fd)
    if len(raw) > ARGV_BYTES:
        fail("argv file")
    try:
        return json.loads(raw)
    except ValueError:
        fail("argv")


def check_argv(argv):
    if (type(argv) is not list or len(argv) < 3 or argv[:2] != ["/usr/bin/python3", "-I"]
            or not all(type(w) is str and WORD.fullmatch(w) for w in argv)
            or argv[2].startswith("/") or ".." in argv[2].split("/")):
        fail("argv")
    return argv


def systemd_argv(bundle, attempt, argv, seconds, memory):
    """The exact sandbox. Tests assert these properties."""
    props = [
        "DynamicUser=yes", "PrivateNetwork=yes", "IPAddressDeny=any", "RestrictAddressFamilies=AF_UNIX",
        "ProtectSystem=strict", "ProtectHome=yes", "PrivateTmp=yes", "PrivateDevices=yes",
        "NoNewPrivileges=yes", "CapabilityBoundingSet=", "ProtectKernelTunables=yes",
        "ProtectKernelModules=yes", "ProtectControlGroups=yes", "TemporaryFileSystem=/var/lib/greybeard-verify",
        "RestrictNamespaces=yes", "SystemCallFilter=@system-service", "ProtectProc=invisible",
        f"BindReadOnlyPaths={bundle}:/verify/bundle {attempt}/attempt:/verify/attempt",
        "WorkingDirectory=/verify/bundle", f"MemoryMax={memory}M", "MemorySwapMax=0",
        f"RuntimeMaxSec={seconds}", "TasksMax=64", "LimitCORE=0",
    ]
    cmd = ["/usr/bin/systemd-run", "--system", "--wait", "--pipe", "--collect", "--quiet",
           "--service-type=exec"]
    for prop in props:
        cmd += ["-p", prop]
    return cmd + ["--"] + argv


def main(args):
    if len(args) != 4 or os.geteuid() != 0:
        fail("usage: greybeard-verify BUNDLE_TOKEN ATTEMPT_TOKEN SECONDS MEMORY_MIB")
    owner = int(os.environ.get("SUDO_UID", "-1"))
    bundle, attempt = staged(args[0], owner), staged(args[1], owner)
    if not (args[0].startswith("b") and args[1].startswith("a") and args[2].isdigit() and args[3].isdigit()
            and 1 <= int(args[2]) <= 600 and 16 <= int(args[3]) <= 1024):
        fail("limits")
    argv = check_argv(read_argv(attempt))
    os.execv("/usr/bin/systemd-run", systemd_argv(bundle, attempt, argv, int(args[2]), int(args[3])))


if __name__ == "__main__":
    main(sys.argv[1:])

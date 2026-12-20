"""Read-only screening of a trusted, offline Greybeard Pi 4 master image."""
import argparse
import base64
import hashlib
import mmap
import os
from pathlib import Path
import re
import stat
import struct
import subprocess

import yaml
import admin_profile


def offsets(sector, size):
    """Support the two primary MBR partitions used by Raspberry Pi OS Lite."""
    if len(sector) != 512 or sector[510:] != b"\x55\xaa" or any(sector[478:510]):
        raise ValueError("expected two MBR partitions")
    parts = [struct.unpack_from("<B3xII", sector, pos + 4) for pos in (446, 462)]
    (fat, start, length), (linux, root, blocks) = parts
    if (fat not in (0x0b, 0x0c) or linux != 0x83 or min(start, length, blocks) == 0
            or start + length > root or (root + blocks) * 512 > size):
        raise ValueError("unexpected or incomplete partition layout")
    return start * 512, root * 512


class Image:
    def __init__(self, stream):
        self.fd = stream.fileno()
        boot, root = offsets(stream.read(512), os.fstat(self.fd).st_size)
        path = f"/proc/self/fd/{self.fd}"
        self.fat = f"{path}@@{boot}"
        self.ext = f"{path}?offset={root}"

    def read(self, *args):
        return subprocess.run(args, check=True, capture_output=True, timeout=30,
                              pass_fds=(self.fd,), env=dict(os.environ, LC_ALL="C"))

    def boot(self, name):
        return self.read("mtype", "-i", self.fat, "::" + name).stdout.decode()

    def root(self, operation, path):
        result = self.read("debugfs", "-R", operation + " " + path, self.ext)
        errors = result.stderr.splitlines()
        if errors and errors[0].startswith(b"debugfs "):
            errors.pop(0)
        if len(errors) == 1 and b"File not found by ext2_lookup" in errors[0]:
            return None
        if errors:
            raise ValueError("unreadable root filesystem")
        return result.stdout

    def entries(self, path):
        data = self.root("ls -p", path)
        if data is None:
            return set()
        names = {line.split(b"/")[5] for line in data.splitlines() if line}
        if not {b".", b".."} <= names:
            raise ValueError("unexpected directory listing")
        return names - {b".", b".."}


def mapping(text):
    data = yaml.safe_load(text)
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ValueError("expected a configuration mapping")
    return data


def check(image):
    # Only fixed labels leave this function. Never echo configuration data.
    flags = []
    if image.root("cat", "/etc/machine-id") not in (None, b"uninitialized\n"):
        flags.append("systemd first-boot state missing")
    dbus = image.root("stat", "/var/lib/dbus/machine-id")
    if dbus is not None and not any(b'Fast link dest: "' + target + b'"' in dbus
                                    for target in (b"/etc/machine-id", b"../../../etc/machine-id")):
        flags.append("separate D-Bus identity")
    if image.root("stat", "/var/lib/systemd/random-seed") is not None:
        flags.append("saved random seed")
    ssh = image.entries("/etc/ssh")
    if b"sshd_config" not in ssh:
        flags.append("SSH server configuration missing")
    if any(name.startswith(b"ssh_host_") for name in ssh):
        flags.append("SSH host keys present")
    unit = "regenerate_ssh_host_keys.service"
    link = image.root("stat", "/etc/systemd/system/sysinit.target.wants/" + unit)
    target = "/usr/lib/systemd/system/" + unit
    if (not link or b"Type: symlink" not in link or target.encode() not in link
            or not image.root("stat", target)):
        flags.append("stock SSH first-boot unit unconfirmed")
    if image.entries("/etc/systemd/system/" + unit + ".d"):
        flags.append("SSH key generation override")
    if image.entries("/var/lib/cloud"):
        flags.append("cached cloud-init state")
    if image.entries("/var/log/journal"):
        flags.append("existing system journals")
    if (image.entries("/var/lib/NetworkManager") - {b"NetworkManager.state"}
            or image.entries("/var/lib/dhcp") or image.entries("/etc/netplan")
            or image.entries("/etc/NetworkManager/system-connections")):
        flags.append("saved network state or profiles")

    user = mapping(image.boot("user-data"))
    meta = mapping(image.boot("meta-data"))
    net = mapping(image.boot("network-config"))
    fixed = any(k in cfg for cfg in (user, meta)
                for k in ("hostname", "local-hostname", "local_hostname", "fqdn"))
    if ((image.root("cat", "/etc/hostname") or b"").strip() or fixed
            or user.get("preserve_hostname") is not True):
        flags.append("automatic hostname policy unconfirmed")
    if ({"ssh_keys", "chpasswd", "password"} & user.keys()
            or user.get("ssh_pwauth") is not False
            or (user.get("disable_root") is not True and not admin_profile.approved(user))):
        flags.append("SSH policy requires review")
    accounts = user.get("users", [])
    if not isinstance(accounts, list) or not accounts or not all(
            isinstance(a, dict) and a.get("name") and a["name"] != "root"
            and a.get("lock_passwd") is True and isinstance(a.get("ssh_authorized_keys"), list)
            and a["ssh_authorized_keys"]
            and not any(key in a for key in ("passwd", "plain_text_passwd", "hashed_passwd", "sudo"))
            for a in accounts):
        flags.append("locked operator account unconfirmed")
    if net != {"version": 2, "ethernets": {"eth0": {"dhcp4": True}}}:
        flags.append("wired DHCP profile differs from baseline")
    if re.search(r"(?:^|\s)(?:ip|systemd\.(?:machine_id|hostname|condition_first_boot))=",
                 image.boot("cmdline.txt")):
        flags.append("kernel identity or network override")
    lines = [line.split("#", 1)[0].strip() for line in image.boot("config.txt").splitlines()]
    overlays = [line for line in lines if line.startswith("dtoverlay=gpio-shutdown")]
    if (len(overlays) != 1 or overlays[0].split(",")[0] != "dtoverlay=gpio-shutdown"
            or [v for v in overlays[0].split(",") if v.startswith("gpio_pin=")] != ["gpio_pin=21"]):
        flags.append("GPIO 21 shutdown overlay unconfirmed")
    return flags


def has_key_data(image, raw):
    magic = base64.b64encode(b"openssh-key-v1\0")
    pos = raw.find(magic)
    if pos < 0:
        return False
    # The stock 2026-12-16 Lite image contains one published cloud-init
    # example. Recognize only its exact bytes, at most once in the image.
    sample = image.root("cat", "/usr/share/doc/cloud-init/examples/cloud-config-ansible-managed.txt")
    expected = "d52229ed4e7fac5c7d82a1c61b616ce8ce52e8750ebc6c3ceb8af119eafd90ec"
    if not sample or hashlib.sha256(sample).hexdigest() != expected:
        return True
    start = pos - sample.index(magic)
    return (start < 0 or raw[start:start+len(sample)] != sample
            or raw.find(magic, pos+1) >= 0)


def released(image, stream):
    """Check the actual release after PiShrink and free-space cleanup."""
    flags = []
    unit = "/etc/systemd/system/pishrink-expand.service"
    link = image.root("stat", "/etc/systemd/system/sysinit.target.wants/pishrink-expand.service")
    expand = "/usr/local/sbin/pishrink-expand.sh"
    if (not link or unit.encode() not in link or
            ("ExecStart=" + expand).encode() not in (image.root("cat", unit) or b"") or
            not image.root("stat", expand)):
        flags.append("PiShrink expansion service unconfirmed")
    if image.root("stat", "/var/swap"):
        flags.append("pilot swap file present")
    # A directory listing cannot see deleted files retained in unused ext4 blocks.
    with mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ) as raw:
        if has_key_data(image, raw):
            flags.append("OpenSSH private key payload remains in image")
    return flags


def inspect(path, *, release=False):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("expected an offline regular file")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        if not os.path.samestat(info, os.fstat(stream.fileno())):
            raise ValueError("changed input")
        image = Image(stream)
        flags = check(image)
        if release:
            flags.extend(released(image, stream))
        if info.st_ctime_ns != os.fstat(stream.fileno()).st_ctime_ns or not os.path.samestat(info, path.lstat()):
            raise ValueError("changed input")
        return flags


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", action="store_true",
                        help="check expansion, swap and deleted OpenSSH key data after shrinking")
    parser.add_argument("image", type=Path)
    args = parser.parse_args()
    try:
        flags = inspect(args.image, release=args.release)
    except (OSError, ValueError, IndexError, TypeError, subprocess.SubprocessError, yaml.YAMLError):
        print("Inconclusive. Check the offline file, partition layout, configuration and tools.")
        return 2
    for flag in flags:
        print("Review required: " + flag)
    if not flags:
        print("No listed flags. Confirm sanitization, GPIO wiring and two independent boots separately.")
    return int(bool(flags))


if __name__ == "__main__":
    raise SystemExit(main())

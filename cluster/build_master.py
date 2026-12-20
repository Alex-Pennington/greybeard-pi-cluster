"""Prepare a private capture of the physical pilot for PiShrink."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import struct
import subprocess
import tempfile

import yaml
from clone_check import Image, inspect, offsets

HERE = Path(__file__).resolve().parent
INIT = "/usr/local/lib/greybeard/clone_firstboot.py"
SHUTDOWN = "dtoverlay=gpio-shutdown,gpio_pin=21"
# SHA-256 values from signed Trixie and Raspberry Pi indexes, 2026-12-19.
UPDATES = {
    "bluez": "159a4d81c4e2773acf98b818d1cd6ca9fb8532a6e9c6d4637c59106dc1d40c37",
    "libbluetooth3": "ceb07ab2240068277c106a7f8a6bc7b9b211a126266daf154923ab3c76bf41ca",
    "libtalloc2": "4842d66ca64608347d14ca62a027ece4e2a6512019991ba014a9cd721a2947bd",
    "libwbclient0": "958a889974d139911dcbf10f8fe83e7a4b66a1ae40ff7f37ec78ebcd2750d019",
}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def run(*args, **options):
    return subprocess.run(args, check=True, capture_output=True, **options).stdout


def packages(status):
    result = {}
    for entry in status.decode().split("\n\n"):
        fields = dict(line.split(": ", 1) for line in entry.splitlines()
                      if ": " in line and not line.startswith(" "))
        if fields.get("Status") == "install ok installed":
            name = fields["Package"] + "|" + fields["Architecture"]
            require(name not in result, "duplicate installed package")
            result[name] = fields["Version"]
    return result


def initialization(name, public):
    require(re.fullmatch("[a-z][a-z0-9_]{0,30}", name) and name != "root", "account")
    require(re.fullmatch(r"ssh-ed25519 [a-zA-Z0-9+/=]+", public), "public key type")
    return {
        "preserve_hostname": True, "manage_etc_hosts": False,
        "users": [{"name": name, "shell": "/bin/bash", "lock_passwd": True,
                   "ssh_authorized_keys": [public]}],
        "ssh_pwauth": False, "disable_root": True, "ssh_deletekeys": False,
        "runcmd": [["/usr/bin/python3", "-I", "-B", INIT]],
    }


def updates(directory):
    manifest = {}
    for name, digest in UPDATES.items():
        files = list(directory.glob(name + "_*.deb"))
        require(len(files) == 1 and stat.S_ISREG(files[0].lstat().st_mode), "update file")
        path = files[0]
        require(hashlib.sha256(path.read_bytes()).hexdigest() == digest, "package digest")
        def field(key):
            return run("dpkg-deb", "-f", path, key).decode().strip()
        require(field("Package") == name and field("Architecture") == "arm64", "update type")
        manifest[name] = (path, {"version": field("Version"), "sha256": digest})
    return manifest


def check_boot(pilot, boot, start):
    """Only correct the FAT32 dirty flag, only on the captured regular file."""
    loop = run("losetup", "--find", "--show", "--offset", str(boot),
               "--sizelimit", str(start - boot), pilot).decode().strip()
    try:
        result = subprocess.run(["fsck.vfat", "-n", loop], capture_output=True,
                                env=dict(os.environ, LC_ALL="C"))
        if result.returncode:
            with pilot.open("rb") as f:
                f.seek(boot)
                primary = f.read(512)
                backup_sector = struct.unpack_from("<H", primary, 50)[0]
                f.seek(boot + 512 * backup_sector)
                backup = f.read(512)
            expected = primary[:65] + b"\x00" + primary[66:]
            require(result.returncode == 1 and primary[65] == 1 and backup == expected
                    and b"Dirty bit is set." in result.stdout, "boot filesystem requires review")
            fixed = subprocess.run(["fsck.vfat", "-a", "-V", loop], capture_output=True)
            require(fixed.returncode in (0, 1), "boot volume repair failed")
            run("fsck.vfat", "-n", loop)
            with pilot.open("rb") as f:
                f.seek(boot)
                require(f.read(512) == backup, "boot sector verification")
            print("Cleared FAT dirty flag on capture. Boot filesystem check passed.", flush=True)
    finally:
        run("losetup", "-d", loop)


def clean(root, user, manifest):
    """Remove runtime state from the mounted image only. Preserve installed tools."""
    require(root.is_mount() and root != Path("/"), "image mount")
    home = root / "home" / user
    require(home.resolve() == home and (home / "greybeard").is_dir(), "pilot home")
    for directory in ("etc/ssh/sshd_config.d", "var/lib", "var/log", "etc/netplan",
                      "root", "usr/local/lib", "etc/hosts", "home/" + user + "/greybeard"):
        require((root / directory).resolve() == root / directory, "unexpected link")

    def remove(p):
        require(p.parent.resolve().is_relative_to(root), "path outside image")
        if p.is_symlink() or not p.is_dir():
            p.unlink(missing_ok=True)
        else:
            shutil.rmtree(p)

    for pattern in (
        "etc/hostname", "etc/ssh/ssh_host_*", "var/lib/systemd/random-seed",
        "var/lib/systemd/credential.secret", "var/lib/systemd/linger/*",
        "var/lib/systemd/timers/*", "var/lib/systemd/rfkill/*",
        "var/lib/systemd/coredump/*", "var/lib/cloud/*", "var/lib/dhcp/*",
        "var/lib/NetworkManager/*", "etc/NetworkManager/system-connections/*",
        "etc/netplan/*", "var/log/journal/*", "var/tmp/*", "var/swap",
        "root/.ssh/*", "root/.bash_history", "var/lib/systemd/timesync/clock",
    ):
        for item in root.glob(pattern):
            remove(item)
    for pattern in ("endurance-*", "greybeard/jobs/*", "greybeard/lock", ".bash_history",
                    ".cache", ".config/systemd/user/default.target.wants/greybeard.service"):
        for item in home.glob(pattern):
            remove(item)
    for item in (root / "var/log").rglob("*"):
        if not item.is_symlink() and item.is_file() and item.name != "README":
            item.write_bytes(b"")
    mid = root / "etc/machine-id"
    remove(mid)
    mid.write_bytes(b"uninitialized\n")
    mid.chmod(0o444)
    dbus = root / "var/lib/dbus/machine-id"
    remove(dbus)
    dbus.symlink_to("/etc/machine-id")
    hosts = root / "etc/hosts"
    hosts.write_text("".join(line for line in hosts.read_text().splitlines(True)
                             if line.split()[:1] != ["127.0.1.1"]))
    ssh = root / "etc/ssh/sshd_config.d/00-greybeard.conf"
    require(not ssh.is_symlink(), "unexpected ssh configuration link")
    ssh.write_text("PasswordAuthentication no\nKbdInteractiveAuthentication no\n"
                   "PermitRootLogin no\nAuthenticationMethods publickey\n")
    dest = root / INIT.lstrip("/")
    dest.parent.mkdir(mode=0o755)
    shutil.copyfile(HERE / dest.name, dest)
    for name, (deb, record) in manifest.items():
        copy = dest.parent / (name + ".deb")
        shutil.copyfile(deb, copy)
        require(hashlib.sha256(copy.read_bytes()).hexdigest() == record["sha256"], "update copy")
    (dest.parent / "packages.json").write_text(json.dumps(
        {name: record for name, (_, record) in manifest.items()}, sort_keys=True))
    # The first pilot predated the 100 Mb/s profile.
    for src in (HERE / "ethernet.py", HERE.parent / "station_check.py"):
        worker = home / "greybeard" / src.name
        require(not worker.is_symlink(), "unexpected worker link")
        shutil.copyfile(src, worker)
        os.chown(worker, home.stat().st_uid, home.stat().st_gid)


def build(pilot, pubkey, pins, package_dir):
    """Operate in place on a trusted regular file outside version control."""
    for item in (pilot, pubkey, pins):
        require(stat.S_ISREG(item.lstat().st_mode), "regular file required")
    require(pilot.stat().st_nlink == 1 and not pilot.resolve().is_relative_to(HERE.parent),
            "private capture required")
    require(pilot.stat().st_size > 1024 ** 3, "incomplete capture")
    public = " ".join(pubkey.read_text().split()[:2])
    run("ssh-keygen", "-lf", "-", input=(public + "\n").encode())
    with pilot.open("rb") as f:
        boot, start = offsets(f.read(512), pilot.stat().st_size)
        f.seek(0)
        image = Image(f)
        host = (image.root("cat", "/etc/ssh/ssh_host_ed25519_key.pub") or b"").split()[:2]
        require(len(host) == 2 and any(s.split()[1:3] == host for s in pins.read_bytes().splitlines()),
                "capture and pilot SSH pin differ")
        prior = yaml.safe_load(image.boot("user-data"))["users"][0]
        require(prior["ssh_authorized_keys"] == [public], "operator key mismatch")
        config = initialization(prior["name"], public)
        firmware = image.boot("config.txt")
        require("dtoverlay=gpio-shutdown" not in firmware, "existing GPIO settings")
        baseline = packages(image.root("cat", "/var/lib/dpkg/status"))
        require(all(name + "|arm64" in baseline for name in UPDATES), "package baseline")
    manifest = updates(package_dir)
    with tempfile.TemporaryDirectory(dir=pilot.parent) as tmp:
        stage = Path(tmp)
        mount = stage / "root"
        mount.mkdir()
        inputs = {
            "user-data": "#cloud-config\n" + yaml.safe_dump(config, sort_keys=False),
            "network-config": "version: 2\nethernets:\n  eth0:\n    dhcp4: true\n",
            "meta-data": "dsmode: local\ninstance-id: greybeard-arm64\n",
            "config.txt": firmware.rstrip() + "\n\n[all]\n" + SHUTDOWN + "\n",
        }
        for name, text in inputs.items():
            (stage / name).write_text(text)
        run("cloud-init", "schema", "--config-file", stage / "user-data")
        check_boot(pilot, boot, start)
        loop = run("losetup", "--find", "--show", "--offset", str(start), pilot).decode().strip()
        try:
            run("e2fsck", "-fn", loop)
            run("mount", "-t", "ext4", "-o", "nosuid,nodev,noexec", loop, mount)
            try:
                clean(mount, prior["name"], manifest)
            finally:
                run("umount", mount)
            run("e2fsck", "-fn", loop)
        finally:
            run("losetup", "-d", loop)
        fat = str(pilot) + "@@" + str(boot)
        for name, text in inputs.items():
            run("mcopy", "-o", "-i", fat, stage / name, "::" + name)
            require(run("mtype", "-i", fat, "::" + name) == text.encode(), "boot readback")
    flags = inspect(pilot)
    require(not flags, ", ".join(flags))
    print("Prepared the physical capture for PiShrink. Four local package updates pending first boot.")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    for arg in ("pilot", "pubkey", "pins", "package_dir"):
        cli.add_argument(arg, type=Path)
    args = cli.parse_args()
    try:
        build(*(p.absolute() for p in vars(args).values()))
    except (OSError, ValueError, KeyError, IndexError, yaml.YAMLError,
            subprocess.SubprocessError) as error:
        reason = str(error) if type(error) is ValueError else type(error).__name__
        if isinstance(error, subprocess.CalledProcessError):
            reason = f"{error.cmd[0]} exited with status {error.returncode}"
        raise SystemExit("Master preparation stopped. " + reason) from None

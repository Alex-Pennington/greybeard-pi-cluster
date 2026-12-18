"""Seed one verified stock image in prepare.sh's new private directory."""
from pathlib import Path
import os
import shutil
import subprocess
import sys
import tempfile


def run(*args, **kwargs):
    return subprocess.run(args, check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, **kwargs).stdout


def seed(host):
    os.umask(0o077)
    image = Path("node.img").resolve()
    offset = 520 * 1024**2  # Pinned stock image, partition 2
    if not image.is_file() or image.stat().st_size != 3120562176:
        raise ValueError("Unexpected image layout")
    with tempfile.TemporaryDirectory(dir=".") as tmp:
        work = Path(tmp).resolve()
        def debug(command, write=False):
            flags = ["-w"] if write else []
            return run("debugfs", *flags, "-R", command, "root.ext4", cwd=work)

        root = work / "root.ext4"
        with image.open("rb") as src, root.open("xb") as dst:
            src.seek(offset)
            shutil.copyfileobj(src, dst, 1024**2)
        run("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", host,
            "-f", "host", cwd=work)
        for suffix, mode in [("", "600"), (".pub", "644")]:
            target = "/etc/ssh/ssh_host_ed25519_key" + suffix
            debug(f"write host{suffix} {target}", True)
            debug(f"set_inode_field {target} mode 0100{mode}", True)
            for field in ("uid", "gid"):
                debug(f"set_inode_field {target} {field} 0", True)
            row = f"/100{mode}/0/0/{Path(target).name}/".encode()
            if row not in debug("ls -p /etc/ssh") or debug("cat " + target) != (work / ("host" + suffix)).read_bytes():
                raise ValueError("Host file verification failed")
        unit = "/etc/systemd/system/regenerate_ssh_host_keys.service.d"
        guard = b"[Unit]\nConditionPathExists=!/etc/ssh/ssh_host_ed25519_key\n"
        (work / "guard").write_bytes(guard)
        debug(f"mkdir {unit}", True)
        debug(f"write guard {unit}/seed.conf", True)
        for item in (unit, unit + "/seed.conf"):
            for field in ("uid", "gid"):
                debug(f"set_inode_field {item} {field} 0", True)
        if debug(f"cat {unit}/seed.conf") != guard:
            raise ValueError("First boot guard missing")
        run("e2fsck", "-fn", "root.ext4", cwd=work)
        with image.open("r+b") as dst, root.open("rb") as src:
            dst.seek(offset)
            shutil.copyfileobj(src, dst, 1024**2)
        run("cmp", "-i", f"{offset}:0", str(image), str(root))
        with open("known_hosts", "xb") as pins:
            pins.write((host + ".local ").encode() + (work / "host.pub").read_bytes())


if __name__ == "__main__":
    seed(sys.argv[1])

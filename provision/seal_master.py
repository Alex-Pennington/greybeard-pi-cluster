"""Seal an existing private enrollment derivative after read-only filesystem checks."""
import argparse
import contextlib
import hashlib
import json
import os
from pathlib import Path
import subprocess

from inventory import POOL, atomic
from seed_master import HERE, Image, inspect, require, configured_seed, sha, yaml
from clone_check import offsets
import build_master


@contextlib.contextmanager
def readonly(image, start, size):
    value = subprocess.check_output(["sudo", "-n", "losetup", "--find", "--read-only",
                                     "--offset", str(start), "--sizelimit", str(size),
                                     "--show", str(image)], text=True).strip()
    try:
        yield value
    finally:
        subprocess.run(["sudo", "-n", "losetup", "--detach", value], check=True, capture_output=True)


def seal(folder, settings=POOL / "join.json"):
    image = folder / "master.img"
    base = folder.parent
    physical = base / "master.img"
    source = json.loads((base / "release.json").read_bytes())
    derivative = json.loads((folder / "seeded.json").read_bytes())
    acquired = json.loads((folder / "captured.json").read_bytes())
    require(acquired["station_pin_match"] and acquired["size"] == 31914983424
            and source["physical_pilot"] and source["pishrink_expand"]
            and physical.is_file() and not physical.is_symlink()
            and sha(physical) == source["sha256"] == derivative["source"],
            "Physical source mismatch")
    require(image.is_file() and not image.is_symlink() and image.stat().st_mode & 0o077 == 0,
            "Expected private managed image")
    size = image.stat().st_size
    require(size == derivative["bytes"] == source["bytes"]
            and not inspect(image, release=True), "Release checks failed")
    with physical.open("rb") as origin, image.open("rb") as release:
        first = Image(origin)
        desired = configured_seed(yaml.safe_load(first.boot("user-data")), settings)
        start, linux = offsets(release.read(512), size)
        require(start == 8388608 and linux == 545259520, "Unexpected partition offsets")
        release.seek(0)
        staged = Image(release)
        require(yaml.safe_load(staged.boot("user-data")) == desired, "Bootstrap seed mismatch")
        require(staged.root("cat", build_master.INIT)
                == (HERE.parent / "cluster/clone_firstboot.py").read_bytes(),
                "Physical master first-boot implementation changed")
        directory = str(Path(build_master.INIT).parent)
        updates = json.loads(staged.root("cat", directory + "/packages.json"))
        require(updates.keys() == build_master.UPDATES.keys(), "Incomplete updates")
        for name, expected in build_master.UPDATES.items():
            payload = staged.root("cat", directory + "/" + name + ".deb")
            require(hashlib.sha256(payload).hexdigest() == updates[name]["sha256"] == expected,
                    "Unrecognized update")
    for partition, length, fsck in ((start, linux-start, ["fsck.vfat", "-n"]),
                                    (linux, size-linux, ["e2fsck", "-fn"])):
        with readonly(image, partition, length) as loop:
            subprocess.run(["sudo", "-n", *fsck, loop], check=True, capture_output=True)
    pin = sha(image)
    require(pin == derivative["output"], "Staged output changed")
    manifest = dict(sha256=pin, bytes=size, physical_pilot=True, pishrink_expand=True,
                    updates=updates, boot_check=True, root_check=True, checksum=True)
    receipt = folder / "release.json"
    if receipt.exists():
        require(json.loads(receipt.read_bytes()) == manifest, "Existing seal differs")
    else:
        atomic(folder / "master.img.sha256", pin + "  master.img\n")
        atomic(receipt, json.dumps(manifest, indent=2))
    print("Physical master, enrollment profile, release files, package set and filesystems verified.")


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--settings", type=Path, default=POOL / "join.json")
    args = parser.parse_args()
    seal(args.folder, args.settings)

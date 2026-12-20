"""Attach the headless enrollment seed to a sealed, private PiShrink derivative."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile

import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "cluster"))
from clone_check import Image, inspect  # noqa: E402

import admin_profile  # noqa: E402

BOOTSTRAP = "/usr/local/lib/greybeard/enrollment/"


def require(condition, why):
    if not condition:
        raise ValueError(why)


def seed(userdata, settings, admin=None):
    operator, = userdata["users"]
    name = operator["name"]
    require(re.fullmatch("[a-z][a-z0-9_-]*", name), "Unexpected account name")
    require(userdata["runcmd"] == [
        ["/usr/bin/python3", "-I", "-B", "/usr/local/lib/greybeard/clone_firstboot.py"]]
        and "write_files" not in userdata, "Unexpected image startup sequence")
    conf = json.loads(settings)
    require(conf["ca"] and len(conf["invitation"]) == 64 and conf["endpoints"],
            "Enrollment invitation is incomplete")
    contents = {file: (HERE / file).read_text() for file in (
        "checkin.py", "stage.py", "greybeard-checkin.service")}
    contents["join.json"] = settings
    result = dict(userdata)
    result["write_files"] = [
        dict(path=BOOTSTRAP + file, permissions="0400" if file == "join.json" else "0644",
             owner=name if file == "join.json" else "root:root", content=value)
        for file, value in contents.items()]
    result["runcmd"] = userdata["runcmd"] + [
        ["/usr/bin/systemctl", "try-restart", "avahi-daemon.service"],
        ["/usr/bin/loginctl", "enable-linger", name],
        ["/usr/sbin/runuser", "-u", name, "--", "/usr/bin/python3", "-I", "-B",
         BOOTSTRAP + "stage.py"]]
    if admin is not None:
        result["disable_root"] = False
        result["write_files"].extend(admin_profile.files(admin, operator["ssh_authorized_keys"]))
        result["write_files"].append(dict(path=BOOTSTRAP + "boot_admin.py", owner="root:root",
                                          permissions="0644", content=(HERE / "boot_admin.py").read_text()))
        result["runcmd"].insert(0, ["/usr/bin/python3", "-I", "-B", BOOTSTRAP + "boot_admin.py"])
        require(admin_profile.approved(result), "Invalid SSH administration profile")
    return result


def configured_seed(user, settings):
    profile = settings.with_name("admin.json")
    return seed(user, settings.read_text(),
                json.loads(profile.read_bytes()) if profile.exists() else None)


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def build(base, out, settings):
    os.umask(0o077)
    source = base / "master.img"
    provenance = json.loads((base / "release.json").read_bytes())
    require(stat.S_ISREG(source.lstat().st_mode) and (source.stat().st_mode & 0o077) == 0
            and provenance["physical_pilot"] and provenance["pishrink_expand"]
            and source.stat().st_size == provenance["bytes"] and sha(source) == provenance["sha256"]
            and not inspect(source, release=True), "Physical master verification failed")
    require(not settings.stat().st_mode & 0o077, "Private enrollment file required")
    with source.open("rb") as stream:
        original = Image(stream)
        user = yaml.safe_load(original.boot("user-data"))
        intended = configured_seed(user, settings)
        for executable in ("/usr/sbin/runuser", "/usr/bin/loginctl", "/usr/bin/systemctl"):
            require(original.root("stat", executable), "Missing first-boot helper")
        require(any(row.split(":")[0] == user["users"][0]["name"]
                    for row in original.root("cat", "/etc/passwd").decode().splitlines()),
                "Operator must already exist in the physical pilot")
    out.mkdir(mode=0o700, exist_ok=False)
    image = out / "master.img"
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        data = Path(tmp) / "user-data"
        data.write_text("#cloud-config\n" + yaml.safe_dump(intended, sort_keys=False))
        subprocess.run(["cloud-init", "schema", "--config-file", str(data)],
                       check=True, capture_output=True)
        subprocess.run(["cp", "--reflink=auto", "--sparse=always", "--", str(source), str(image)],
                       check=True, capture_output=True)
        subprocess.run(["mcopy", "-o", "-i", str(image) + "@@8388608", str(data), "::user-data"],
                       check=True, capture_output=True)
    with image.open("rb") as stream:
        staged = Image(stream)
        require(yaml.safe_load(staged.boot("user-data")) == intended, "Enrollment readback failed")
    with source.open("rb") as before, image.open("rb") as after:
        require(before.read(8388608) == after.read(8388608), "Disk identity changed")
        before.seek(545259520)
        after.seek(545259520)
        require(hashlib.file_digest(before, "sha256").digest()
                == hashlib.file_digest(after, "sha256").digest(), "Linux filesystem changed")
    require(not inspect(image, release=True), "Release check failed")
    for marker in ("captured.json", "prepared"):
        shutil.copyfile(base / marker, out / marker)
    (out / "seeded.json").write_text(json.dumps(dict(source=provenance["sha256"],
                                                    output=sha(image), bytes=image.stat().st_size)))
    print("Enrollment seed verified. Boot record and Linux partition are byte-identical.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("base", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--settings", type=Path, default=HERE.parent / "local/controller/join.json")
    args = parser.parse_args()
    build(args.base, args.out, args.settings)

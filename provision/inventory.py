#!/usr/bin/env python3
"""Ansible inventory for enrolled Greybeard boards. Never searches the network."""
import base64
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import shlex
import stat
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
LOCAL = ROOT / "local"
POOL = LOCAL / "controller"


def node_name(mac):
    if not re.fullmatch(r"(?:[0-9a-f]{2}:){5}[0-9a-f]{2}", mac) or int(mac[:2], 16) & 1:
        raise ValueError("Invalid Ethernet identity")
    return "gb-" + hashlib.sha256(("greybeard-wired:" + mac).encode()).hexdigest()[:12]


def records(folder):
    seen = {key: set() for key in ("address", "name", "mac", "digest")}
    for file in sorted(folder.glob("*.json")):
        if (not stat.S_ISREG(file.lstat().st_mode) or file.stat().st_mode & 0o077
                or file.stat().st_uid != os.geteuid()):
            raise ValueError("Unsafe enrollment record")
        rec = json.loads(file.read_text())
        ip = ipaddress.IPv4Address(rec["address"])
        if not ip.is_private or ip.is_loopback or ip.is_unspecified or ip.is_link_local:
            raise ValueError("Invalid worker address")
        if file.stem != rec["name"] or node_name(rec["mac"]) != rec["name"]:
            raise ValueError("Incorrect worker label")
        kind, raw = rec["ssh"].split(" ")
        binary = base64.b64decode(raw, validate=True)
        if (kind != "ssh-ed25519" or len(binary) != 51 or not binary.startswith(
                b"\0\0\0\x0bssh-ed25519\0\0\0\x20")):
            raise ValueError("Invalid public host key")
        digest = "SHA256:" + base64.b64encode(hashlib.sha256(binary).digest()).decode().rstrip("=")
        if digest != rec["digest"]:
            raise ValueError("Pinned public key changed")
        for key, values in seen.items():
            if rec[key] in values:
                raise ValueError("Repeated worker " + key)
            values.add(rec[key])
        yield rec


def atomic(path, payload):
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as tmp:
        tmp.write(payload)
    os.replace(tmp.name, path)


def inventory(local=LOCAL):
    target, identity, _ = (local / "station").read_text().splitlines()
    user = target.split("@")[0]
    if not re.fullmatch("[a-z][a-z0-9_-]*", user) or not Path(identity).is_file():
        raise ValueError("Missing controller account or identity")
    pool = local / "controller"
    hostvars, known = {}, []
    hosts = pool / "known_hosts"
    for rec in records(pool / "enrolled"):
        name = rec["name"]
        known.append(name + " " + rec["ssh"] + "\n")
        hostvars[name] = {
            "ansible_host": rec["address"],
            "worker_mac": rec["mac"],
            "ansible_ssh_common_args": shlex.join([
                "-oHostKeyAlias=" + name, "-oUserKnownHostsFile=" + str(hosts),
                "-oGlobalKnownHostsFile=/dev/null", "-oHostKeyAlgorithms=ssh-ed25519",
                "-oUpdateHostKeys=no", "-oStrictHostKeyChecking=yes",
                "-oIdentitiesOnly=yes", "-oBatchMode=yes", "-oForwardAgent=no",
                "-oClearAllForwardings=yes", "-oControlMaster=no", "-oControlPath=none",
            ]),
        }
    atomic(hosts, "".join(known))
    return {"_meta": {"hostvars": hostvars},
            "workers": {"hosts": list(hostvars), "vars": {
                "ansible_user": user, "ansible_ssh_private_key_file": identity,
                "ansible_python_interpreter": "/usr/bin/python3",
                "ansible_ssh_args": "-F /dev/null -oConnectTimeout=6",
                "ansible_pipelining": True,
            }}}


if __name__ == "__main__":
    os.umask(0o077)
    try:
        result = inventory()
        if sys.argv[1:] == ["--list"]:
            print(json.dumps(result))
        elif len(sys.argv) == 3 and sys.argv[1] == "--host":
            print(json.dumps(result["_meta"]["hostvars"].get(sys.argv[2], {})))
        else:
            raise ValueError("Expected --list or --host NAME")
    except (OSError, KeyError, ValueError, TypeError):
        raise SystemExit("Private enrollment records or controller identity require review.") from None

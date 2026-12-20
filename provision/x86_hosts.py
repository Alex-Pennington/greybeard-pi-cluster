"""Private records for operator-designated x86 hosts. Never searches the network.

One owner-only JSON file per host under local/controller/x86/hosts/. A record carries the host
name the controller connects to, the host's dedicated slot account and its key, the pinned ed25519
host key, a slot cap and an enabled flag. There is no invitation, enrollment or check-in for x86.
A key is pinned from an operator-supplied value or from an existing trusted known_hosts entry,
never accepted on first use.
"""
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import stat
import subprocess
import tempfile

from inventory import POOL

HW_CLASS = "x86"
NAME = re.compile(r"x86-[a-z0-9][a-z0-9-]{0,30}")
HOST = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?")
USER = re.compile(r"[a-z][a-z0-9_-]*")
MAX_SLOTS = 16
# Each slot's systemd scope. The host also keeps HOST_RESERVE_KIB for its own services.
SLOT_CPU_QUOTA = "100%"
SLOT_MEMORY_MAX = "512M"
FIELDS = {"name", "hw_class", "host", "user", "identity", "ssh", "digest", "slots", "enabled"}


def folder(pool=None):
    return (pool or POOL) / "x86"


def fingerprint(key):
    """Validate an ed25519 public key line and return its SHA256 fingerprint."""
    parts = key.split()
    if len(parts) < 2 or parts[0] != "ssh-ed25519":
        raise ValueError("Require an ssh-ed25519 public host key")
    binary = base64.b64decode(parts[1], validate=True)
    if len(binary) != 51 or not binary.startswith(b"\0\0\0\x0bssh-ed25519\0\0\0\x20"):
        raise ValueError("Invalid public host key")
    return "SHA256:" + base64.b64encode(hashlib.sha256(binary).digest()).decode().rstrip("=")


def check(rec, stem=None):
    if set(rec) != FIELDS:
        raise ValueError("Unexpected x86 record fields")
    if not NAME.fullmatch(rec["name"]) or (stem is not None and stem != rec["name"]):
        raise ValueError("Invalid x86 host label")
    if rec["hw_class"] != HW_CLASS:
        raise ValueError("Wrong hardware class")
    if not HOST.fullmatch(rec["host"]) or not USER.fullmatch(rec["user"]):
        raise ValueError("Invalid x86 host or account")
    if not Path(rec["identity"]).is_absolute():
        raise ValueError("Identity must be an absolute path")
    if rec["ssh"] != " ".join(rec["ssh"].split()[:2]) or fingerprint(rec["ssh"]) != rec["digest"]:
        raise ValueError("Pinned public key changed")
    if type(rec["slots"]) is not int or not 1 <= rec["slots"] <= MAX_SLOTS:
        raise ValueError("Invalid slot cap")
    if type(rec["enabled"]) is not bool:
        raise ValueError("enabled must be true or false")
    return rec


def records(pool=None):
    """Every designated x86 host, enabled or not, in name order."""
    hosts = folder(pool) / "hosts"
    seen = {key: set() for key in ("name", "host", "digest")}
    result = []
    for file in sorted(hosts.glob("*.json")) if hosts.is_dir() else []:
        info = file.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077
                or info.st_uid != os.geteuid()):
            raise ValueError("Unsafe x86 host record")
        rec = check(json.loads(file.read_text()), file.stem)
        for key, values in seen.items():
            if rec[key] in values:
                raise ValueError("Repeated x86 " + key)
            values.add(rec[key])
        result.append(rec)
    return result


def enabled(pool=None):
    return [rec for rec in records(pool) if rec["enabled"]]


def save(rec, pool=None):
    check(rec)
    hosts = folder(pool) / "hosts"
    hosts.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=hosts, delete=False) as tmp:
        json.dump(rec, tmp, indent=2, sort_keys=True)
        tmp.write("\n")
    os.chmod(tmp.name, 0o600)
    os.replace(tmp.name, hosts / (rec["name"] + ".json"))


def known_key(host, known_hosts):
    """The single ed25519 key a trusted known_hosts file already holds for this host."""
    proc = subprocess.run(["ssh-keygen", "-F", host, "-f", str(known_hosts)],
                          capture_output=True, text=True, timeout=10)
    keys = set()
    for line in proc.stdout.splitlines():
        fields = line.split()
        if not fields or fields[0].startswith("#"):
            continue
        if fields[0].startswith("@"):
            raise ValueError("known_hosts marks this host as revoked or a CA; pin by hand")
        if len(fields) >= 3 and fields[1] == "ssh-ed25519":
            keys.add(fields[1] + " " + fields[2])
    if len(keys) != 1:
        raise ValueError(f"Expected one trusted ed25519 key for {host}, found {len(keys)}")
    return keys.pop()


def add(name, host, user, identity, slots, enable, key=None, known_hosts=None, pool=None):
    """Write a new record. Refuse to replace an existing pin."""
    if (folder(pool) / "hosts" / (name + ".json")).exists():
        raise ValueError("Record exists. Change slots or enabled with `set`; a new key needs review")
    if (key is None) == (known_hosts is None):
        raise ValueError("Give exactly one of --key or --from-known-hosts")
    key = " ".join((key if key is not None else known_key(host, known_hosts)).split()[:2])
    digest = fingerprint(key)
    for other in records(pool):
        if other["host"] == host:
            raise ValueError("Repeated x86 host")
        if other["digest"] == digest:
            raise ValueError("Repeated x86 digest")
    rec = dict(name=name, hw_class=HW_CLASS, host=host, user=user,
               identity=str(Path(identity).expanduser()), ssh=key, digest=digest,
               slots=slots, enabled=enable)
    save(rec, pool)
    return dict(rec, ssh="<pinned>")


def update(name, slots=None, enable=None, pool=None, user=None, identity=None):
    """Change the slot cap, enabled flag, account or key only. The host and pin stay as recorded."""
    current = {rec["name"]: rec for rec in records(pool)}
    if name not in current:
        raise ValueError("No such x86 record")
    rec = dict(current[name])
    if slots is not None:
        rec["slots"] = slots
    if enable is not None:
        rec["enabled"] = enable
    if user is not None:
        rec["user"] = user
    if identity is not None:
        rec["identity"] = str(Path(identity).expanduser())
        if not Path(rec["identity"]).is_file():
            raise ValueError("No private key at that identity path")
    save(rec, pool)
    return dict(rec, ssh="<pinned>")


def pin_file(rec, where):
    """Write the per-host pin atomically, and only when it changes, so a concurrent SSH read of
    the same file never sees it truncated or half written."""
    path = Path(where) / (rec["name"] + ".pin")
    content = rec["name"] + " " + rec["ssh"] + "\n"
    try:
        if path.read_text() == content and stat.S_IMODE(path.stat().st_mode) == 0o600:
            return path
    except (FileNotFoundError, UnicodeDecodeError):
        pass
    with tempfile.NamedTemporaryFile("w", dir=where, prefix="." + rec["name"] + ".", delete=False) as tmp:
        tmp.write(content)
    os.chmod(tmp.name, 0o600)
    os.replace(tmp.name, path)
    return path


def ssh_options(rec, pins):
    """Strict, per-host pinned options shared by direct probes, dispatch and Ansible."""
    return [
        "-F", "/dev/null", "-i", rec["identity"],
        "-oIdentitiesOnly=yes", "-oBatchMode=yes", "-oForwardAgent=no",
        "-oClearAllForwardings=yes", "-oStrictHostKeyChecking=yes",
        "-oHostKeyAlgorithms=ssh-ed25519", "-oUpdateHostKeys=no",
        "-oHostKeyAlias=" + rec["name"], "-oUserKnownHostsFile=" + str(pins),
        "-oGlobalKnownHostsFile=/dev/null", "-oConnectTimeout=8",
        "-oServerAliveInterval=8", "-oServerAliveCountMax=2",
        "-oControlMaster=no", "-oControlPath=none"]


def command(rec, where):
    return ["/usr/bin/ssh", "-T", *ssh_options(rec, pin_file(rec, where)),
            rec["user"] + "@" + rec["host"]]


def inventory(pool=None):
    """Ansible inventory for enabled x86 hosts only. A disabled record never appears."""
    base = folder(pool)
    base.mkdir(mode=0o700, parents=True, exist_ok=True)
    pins = base / "known_hosts"
    hosts = enabled(pool)
    with tempfile.NamedTemporaryFile(mode="w", dir=base, delete=False) as tmp:
        tmp.write("".join(rec["name"] + " " + rec["ssh"] + "\n" for rec in hosts))
    os.replace(tmp.name, pins)
    hostvars = {}
    for rec in hosts:
        options = ssh_options(rec, pins)
        # The strict pinned options live in ansible_ssh_args, which replaces Ansible's default
        # ssh arguments. The play also forces ANSIBLE_HOST_KEY_CHECKING=True (x86.play).
        hostvars[rec["name"]] = {
            "ansible_host": rec["host"], "ansible_user": rec["user"],
            "ansible_ssh_private_key_file": rec["identity"],
            "ansible_ssh_args": shlex.join(["-F", "/dev/null", *options[4:]]),
            "x86_slots": rec["slots"], "x86_cpu_quota": SLOT_CPU_QUOTA,
            "x86_memory_max": SLOT_MEMORY_MAX,
        }
    return {"_meta": {"hostvars": hostvars},
            "x86": {"hosts": list(hostvars), "vars": {
                "ansible_python_interpreter": "/usr/bin/python3",
                "ansible_pipelining": True}}}

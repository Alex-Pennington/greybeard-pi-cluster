"""Run a fixed first Ansible play under a protected controller identity."""
import base64
import fcntl
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import shlex
import stat
import subprocess
import tempfile
import time

HERE = Path(__file__).resolve().parent
HOME = Path("/var/lib/greybeard-admin")
PRIVATE = HOME / "private"
PINS = PRIVATE / "pins"


def require(ok):
    if not ok:
        raise ValueError("Unverified LED request")


def read(path):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as fp:
        meta = os.fstat(fp.fileno())
        require(stat.S_ISREG(meta.st_mode) and meta.st_size < 65536)
        return json.loads(fp.read(65536))


def save(path, obj, mode):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode="w") as out:
        json.dump(obj, out)
        os.fchmod(out.fileno(), mode)
    os.replace(out.name, path)


def check(r, name, cfg):
    require(set(r) == {"name", "address", "mac", "ssh", "digest", "boot", "serial", "card", "mode"})
    require(all(isinstance(x, str) and x.isascii() for x in r.values()))
    require(r["mode"] in ("on", "off", "flash"))
    ip = ipaddress.IPv4Address(r["address"])
    net = ipaddress.IPv4Network(cfg["lan"])
    require(ip in net and ip not in (net.network_address, net.broadcast_address))
    require(re.fullmatch(r"(?:[0-9a-f]{2}:){5}[0-9a-f]{2}", r["mac"]))
    require(name == r["name"] == "gb-" + hashlib.sha256(
        ("greybeard-wired:" + r["mac"]).encode()).hexdigest()[:12])
    require(re.fullmatch(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}", r["boot"]))
    require(re.fullmatch(r"[a-f0-9]{16}", r["serial"]) and re.fullmatch(r"[a-f0-9]{32}", r["card"]))
    require(cfg["previous"].get(name, r["serial"]) == r["serial"])
    require(re.fullmatch(r"ssh-ed25519 [A-Za-z0-9+/]{68}", r["ssh"]))
    raw = base64.b64decode(r["ssh"].split()[1], validate=True)
    require(raw.startswith(b"\0\0\0\x0bssh-ed25519\0\0\0\x20") and len(raw) == 51)
    require(r["digest"] == "SHA256:" + base64.b64encode(hashlib.sha256(raw).digest()).decode().rstrip("="))


def pending(cfg):
    out = {}
    for path in sorted((HOME / "incoming").glob("gb-*.json"), key=lambda p: p.stat().st_mtime):
        if not re.fullmatch(r"gb-[0-9a-f]{12}", path.stem) or time.time()-path.stat().st_mtime > 180:
            continue
        try:
            r = read(path)
            check(r, path.stem, cfg)
            known = PINS / path.name
            if known.exists():
                old = read(known)
                require(all(r[k] == old[k] for k in ("mac", "digest", "serial", "card")))
            proof = HOME / "verified" / path.name
            if proof.exists():
                prev = read(proof)
                if all(prev.get(k) == r[k] for k in ("digest", "boot", "address", "card", "serial", "mode")):
                    continue
            neighbors = json.loads(subprocess.check_output([
                "/usr/sbin/ip", "-j", "neigh", "show", "to", r["address"], "dev", cfg["dev"]], timeout=5))
            require(any(n.get("lladdr") == r["mac"] for n in neighbors))
            out[path.stem] = r
        except (ValueError, TypeError, KeyError, OSError, subprocess.SubprocessError):
            print("Indicator request unavailable or declined", flush=True)
    return out


def inventory(rows, known, key):
    hosts = {}
    for n, r in rows.items():
        args = ["-F", "/dev/null", "-oBatchMode=yes", "-oConnectTimeout=7", "-oStrictHostKeyChecking=yes",
                "-oUserKnownHostsFile="+str(known), "-oGlobalKnownHostsFile=/dev/null", "-oHostKeyAlias="+n,
                "-oIdentitiesOnly=yes", "-oHostKeyAlgorithms=ssh-ed25519", "-oForwardAgent=no",
                "-oControlMaster=no", "-oControlPath=none", "-oClearAllForwardings=yes", "-oUpdateHostKeys=no"]
        hosts[n] = dict(ansible_host=r["address"], ansible_user="root", ansible_ssh_args=shlex.join(args),
                        ansible_ssh_private_key_file=str(key), ansible_python_interpreter="/usr/bin/python3",
                        ansible_pipelining=True, verified_boot=r["boot"], verified_card=r["card"],
                        verified_serial=r["serial"], indicator=r["mode"])
    return {"workers": {"hosts": hosts}}


def apply(rows, key):
    if not rows:
        return
    with tempfile.TemporaryDirectory(dir=PRIVATE) as folder:
        d = Path(folder)
        known = d / "known_hosts"
        known.write_text("".join(n+" "+r["ssh"]+"\n" for n, r in rows.items()))
        inv = d / "inventory.yml"
        inv.write_text(json.dumps(inventory(rows, known, key)))
        with (PRIVATE / "last-play.log").open("wb") as log:
            p = subprocess.run([str(HERE/"venv/bin/ansible-playbook"), "-i", str(inv), "--forks", "8",
                                str(HERE/"power.yml"), "-e", "receipt_dir="+folder], cwd=HERE,
                               stdin=subprocess.DEVNULL, stdout=log, stderr=log, timeout=300,
                               env=dict(HOME=str(PRIVATE), PATH=str(HERE/"venv/bin")+":/usr/bin:/bin",
                                        LANG="C.UTF-8", ANSIBLE_CONFIG=str(HERE / "admin-ansible.cfg"),
                                        ANSIBLE_HOST_KEY_CHECKING="True", ANSIBLE_NOCOLOR="1"))
        done = 0
        for n, r in rows.items():
            receipt = d / (n+".json")
            if not receipt.exists():
                continue
            result = read(receipt)
            require(result["uid"] == 0 and result["verified"] is True)
            require(all(result[x] == r[x] for x in ("boot", "serial", "card")))
            require(result["mode"] in ("flash", "off", "on"))
            require(re.fullmatch(r"throttled=0x[0-9a-fA-F]+", result["flags"]))
            proof = {k: result[k] for k in ("boot", "serial", "card", "uid", "verified", "mode", "flags")}
            proof["power"] = result.get("power")
            proof.update(digest=r["digest"], address=r["address"], utc=time.time())
            pin = PINS / (n+".known_hosts")
            pin.write_text(n+" "+r["ssh"]+"\n")
            save(PINS / receipt.name, r, 0o600)
            save(HOME / "verified" / receipt.name, proof, 0o640)
            done += 1
        print("LED Ansible receipts", done, "of", len(rows), "return", p.returncode, flush=True)


def main():
    os.umask(0o077)
    cfg = read(HERE/"scope.json")
    PINS.mkdir(mode=0o700, exist_ok=True)
    key = Path(os.environ["CREDENTIALS_DIRECTORY"]) / "maintenance"
    require(key.is_file())
    with (PRIVATE/"exclusive").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        while True:
            rows = pending(cfg)
            if rows:
                apply(rows, key)
            time.sleep(10 if rows else 4)


if __name__ == "__main__":
    main()

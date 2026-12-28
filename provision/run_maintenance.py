"""Run the protected Ansible play with one verified worker and approved operation."""
import argparse
import ipaddress
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

import sys
sys.path.insert(0, str(Path(__file__).resolve().parent))
from indicator_controller import HERE, PRIVATE, PINS, HOME, check, inventory, read, require


def run(name, operation, packages):
    require(re.fullmatch(r"gb-[0-9a-f]{12}", name))
    require(operation in ("probe", "refresh", "install", "upgrade", "reboot", "restore-pv", "swap-off", "swap-on",
                          "llama-start", "llama-stop", "llama-purge", "cgroup-memory-on", "cgroup-memory-off",
                          "power-restart"))
    scope = read(HERE/"scope.json")
    llama = {}
    if operation == "llama-start":
        # The pinned server build and the one host that may reach it, which must be on the management LAN.
        require(len(packages) == 2 and re.fullmatch(r"[0-9a-f]{64}", packages[0]))
        require(ipaddress.IPv4Address(packages[1]) in ipaddress.IPv4Network(scope["lan"]))
        llama, packages = dict(llama_sha256=packages[0], llama_coordinator=packages[1]), []
    require(bool(packages) == (operation in ("install", "upgrade")))
    require(all(re.fullmatch(r"[a-z0-9][a-z0-9+.-]+(?:=[A-Za-z0-9:.+~_-]+)?", k) for k in packages))
    r = read(PINS / (name+".json"))
    check(r, name, scope)
    proof = read(HOME/"verified"/(name+".json"))
    # Ending a window must work on a board whose power or heat turned its LED on or flashing meanwhile.
    ending = operation in ("llama-stop", "llama-purge")
    # A power restart is only for a board whose PWR LED flashes for its power hold.
    allowed = ("flash",) if operation == "power-restart" else ("off",)
    require(proof["verified"] and proof["uid"] == 0 and (proof["mode"] in allowed or ending))
    require(all(r[k] == proof[k] for k in ("digest", "boot", "card", "serial", "address")))
    key = Path(os.environ["CREDENTIALS_DIRECTORY"]) / "maintenance"
    with tempfile.TemporaryDirectory(dir=PRIVATE) as folder:
        path = Path(folder)
        inv = path / "inventory.yml"
        inv.write_text(json.dumps(inventory({name:r}, PINS / (name+".known_hosts"), key)))
        options = dict(operation=operation, packages=packages, **llama)
        return subprocess.call([str(HERE/"venv/bin/ansible-playbook"), "-i", str(inv),
                                str(HERE/"maintenance.yml"), "-e", json.dumps(options)], cwd=HERE,
                               env=dict(HOME=str(PRIVATE), PATH=str(HERE/"venv/bin")+":/usr/bin:/bin",
                                        LANG="C.UTF-8", ANSIBLE_CONFIG=str(HERE/"admin-ansible.cfg"),
                                        ANSIBLE_HOST_KEY_CHECKING="True", ANSIBLE_NOCOLOR="1"))


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument("name")
    parser.add_argument("operation")
    parser.add_argument("packages", nargs="*")
    args = parser.parse_args()
    raise SystemExit(run(args.name, args.operation, args.packages))

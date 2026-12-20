"""Open one enrolled system using the operator's dedicated root SSH key."""
import os
from pathlib import Path
import sys

from indicators import STATE, confirmed, read
from inventory import POOL, records


def arguments(target, command):
    matched = [r for r in records(POOL / "enrolled") if target in (r["name"], r["address"])]
    if len(matched) != 1:
        raise SystemExit("Choose exactly one enrolled name or address from the private inventory.")
    rec, = matched
    name = rec["name"]
    row = read(POOL / "snapshots" / (name+".json"))
    if not confirmed(rec, row):
        raise SystemExit("No matching Ansible root receipt for this boot.")
    known = STATE / "private/pins" / (name+".known_hosts")
    return ["/usr/bin/sudo", "-n", "/usr/bin/ssh", "-F", "/dev/null",
            "-i", "/etc/greybeard-admin/operator", "-oBatchMode=yes",
            "-oIdentitiesOnly=yes", "-oForwardAgent=no", "-oClearAllForwardings=yes",
            "-oStrictHostKeyChecking=yes", "-oHostKeyAlgorithms=ssh-ed25519",
            "-oGlobalKnownHostsFile=/dev/null", "-oUpdateHostKeys=no",
            "-oHostKeyAlias="+name, "-oUserKnownHostsFile="+str(known),
            "-oControlMaster=no", "-oControlPath=none", "-oConnectTimeout=7",
            "root@"+rec["address"], *command]


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit("Usage: ./fleet root ENROLLED_NAME_OR_ADDRESS [COMMAND]")
    args = arguments(sys.argv[1], sys.argv[2:])
    os.execv(args[0], args)

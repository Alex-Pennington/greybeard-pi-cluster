"""Construct a noninteractive OpenSSH command with a private, per-board pin."""
from pathlib import Path
import re

from inventory import LOCAL, atomic


def command(rec, folder):
    account, identity, _ = (LOCAL / "station").read_text().splitlines()
    user = account.split("@")[0]
    if not re.fullmatch("[a-z][a-z0-9_-]*", user) or not Path(identity).is_file():
        raise ValueError("Controller identity unavailable")
    name = rec["name"]
    if not re.fullmatch("gb-[0-9a-f]{12}", name):
        raise ValueError("Invalid board name")
    pin = folder / (name + ".pin")
    atomic(pin, name + " " + rec["ssh"] + "\n")
    return [
        "ssh", "-T", "-F", "/dev/null", "-i", identity,
        "-oIdentitiesOnly=yes", "-oBatchMode=yes", "-oForwardAgent=no",
        "-oClearAllForwardings=yes", "-oStrictHostKeyChecking=yes",
        "-oHostKeyAlgorithms=ssh-ed25519", "-oUpdateHostKeys=no",
        "-oHostKeyAlias=" + name, "-oUserKnownHostsFile=" + str(pin),
        "-oGlobalKnownHostsFile=/dev/null", "-oConnectTimeout=8",
        "-oServerAliveInterval=8", "-oServerAliveCountMax=2",
        "-oControlMaster=no", "-oControlPath=none", user + "@" + rec["address"]]

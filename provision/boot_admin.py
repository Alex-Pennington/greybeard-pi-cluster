"""First-boot management check. Runs locally as root before worker enrollment."""
import hashlib
from pathlib import Path
import re
import subprocess


def run(*args):
    return subprocess.check_output(args, text=True, timeout=40)


def main():
    mac = Path("/sys/class/net/eth0/address").read_text().strip().lower()
    if not re.fullmatch(r"(?:[0-9a-f]{2}:){5}[0-9a-f]{2}", mac):
        raise ValueError("Invalid wired identity")
    name = "gb-" + hashlib.sha256(("greybeard-wired:" + mac).encode()).hexdigest()[:12]
    run("/usr/bin/hostnamectl", "set-hostname", name)
    run("/usr/bin/systemctl", "enable", "--now", "ssh.service")
    run("/usr/sbin/sshd", "-t")
    effective = run("/usr/sbin/sshd", "-T", "-C", "user=root,host=localhost,addr=127.0.0.1")
    opts = dict(line.split(" ", 1) for line in effective.splitlines() if " " in line)
    required = dict(authorizedkeysfile="/etc/ssh/greybeard-root", authenticationmethods="publickey",
                    passwordauthentication="no", kbdinteractiveauthentication="no",
                    pubkeyauthentication="yes", disableforwarding="yes")
    if (opts.get("permitrootlogin") not in ("prohibit-password", "without-password")
            or not all(opts.get(k) == v for k, v in required.items())):
        raise RuntimeError("Administration policy mismatch")
    run("/usr/bin/systemctl", "reload", "ssh.service")
    Path("/usr/local/lib/greybeard/ssh-policy").write_text("verified\n")


if __name__ == "__main__":
    main()

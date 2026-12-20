"""One-time image initialization. Runs inside the new board from cloud-init."""
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import subprocess


def board_name(current, mac):
    """Respect an assigned short name and handle DHCP servers with no hostnames."""
    short = current.lower().split(".")[0]
    if (short not in ("localhost", "raspberrypi", "debian", "localhost6")
            and re.fullmatch(r"[a-z][a-z0-9-]{0,61}[a-z0-9]", short)):
        return short
    address = mac.strip().lower()
    if (not re.fullmatch(r"(?:[0-9a-f]{2}:){5}[0-9a-f]{2}", address)
            or int(address[:2], 16) & 1 or not int(address.replace(":", ""), 16)):
        raise ValueError("Missing valid wired Ethernet identity")
    suffix = hashlib.sha256(("greybeard-wired:" + address).encode()).hexdigest()[:12]
    return "gb-" + suffix


def hosts_text(original, name):
    lines = [line for line in original.splitlines()
             if line.split()[:1] != ["127.0.1.1"]]
    return "\n".join(lines + ["127.0.1.1\t" + name, ""])


def install_updates(folder):
    """Install only the local ARM64 set verified against the release indexes."""
    manifest = json.loads((folder / "packages.json").read_text())
    files = []
    if not manifest:
        raise ValueError("Missing package manifest")
    for name, record in sorted(manifest.items()):
        if not re.fullmatch("[a-z][a-z0-9.+-]*", name):
            raise ValueError("Unexpected package name")
        package = folder / (name + ".deb")
        if hashlib.sha256(package.read_bytes()).hexdigest() != record["sha256"]:
            raise ValueError("Package checksum mismatch")
        files.append(str(package))
    subprocess.run(["/usr/bin/dpkg", "--force-confold", "--install", *files],
                   check=True, env=dict(os.environ, DEBIAN_FRONTEND="noninteractive"))
    for name, record in manifest.items():
        status = subprocess.check_output([
            "/usr/bin/dpkg-query", "--show", "--showformat=${Status}|${Architecture}|${Version}",
            name], text=True)
        if status != "install ok installed|arm64|" + record["version"]:
            raise RuntimeError("Unexpected installed package state")
    if subprocess.check_output(["/usr/bin/dpkg", "--audit"]).strip():
        raise RuntimeError("Package audit requires review")
    (folder / "installed").write_text("verified\n")
    for file in files:
        Path(file).unlink()


def main():
    name = board_name(socket.gethostname(), Path("/sys/class/net/eth0/address").read_text())
    if socket.gethostname() != name:
        subprocess.run(["/usr/bin/hostnamectl", "set-hostname", name], check=True)
    hosts = Path("/etc/hosts")
    hosts.write_text(hosts_text(hosts.read_text(), name))
    if not Path("/etc/ssh/ssh_host_ed25519_key.pub").is_file():
        raise RuntimeError("First-boot host key missing")
    subprocess.run(["/usr/bin/systemctl", "enable", "--now", "ssh.service"], check=True)
    install_updates(Path(__file__).parent)


if __name__ == "__main__":
    main()

"""Outbound-only enrollment. No execution or management channel in this client."""
import json
from pathlib import Path
import random
import socket
import ssl
import sys
import time


def announce(config):
    context = ssl.create_default_context(cadata=config["ca"])
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    message = dict(
        mac=Path("/sys/class/net/eth0/address").read_text().strip(),
        boot=Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
        ssh=" ".join(Path("/etc/ssh/ssh_host_ed25519_key.pub").read_text().split()[:2]),
        invitation=config.get("invitation", ""),
    )
    data = json.dumps(message).encode("ascii") + b"\n"
    for server in config["endpoints"]:
        try:
            with socket.create_connection((server, config["port"]), timeout=8) as tcp:
                with context.wrap_socket(tcp, server_hostname="greybeard-controller.internal") as channel:
                    channel.settimeout(45)
                    channel.sendall(data)
                    return channel.makefile("rb").readline(32) == b"accepted\n"
        except OSError:
            continue
    return False


def main():
    path = Path(__file__).with_name("join.json")
    delay = 4
    while True:
        try:
            ok = announce(json.loads(path.read_bytes()))
        except (OSError, ValueError, KeyError):
            ok = False
        if "--once" in sys.argv:
            raise SystemExit(0 if ok else 1)
        delay = 180 if ok else min(60, delay * 2)
        time.sleep(delay + random.random() * 10)


if __name__ == "__main__":
    main()

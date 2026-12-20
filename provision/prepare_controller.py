"""Create controller-local enrollment configuration from a designated worker route."""
import argparse
import ipaddress
import json
import os
import secrets
import socket
import subprocess
import time

from inventory import POOL, atomic, records


def setup(client_ip, slots, hours):
    os.umask(0o077)
    addr = ipaddress.IPv4Address(client_ip)
    if not addr.is_private or addr.is_loopback or addr.is_link_local:
        raise ValueError("Select the authorized Pi LAN")
    route, = json.loads(subprocess.check_output(["ip", "-j", "route", "get", str(addr)]))
    if "gateway" in route or route.get("type") == "local":
        raise ValueError("Workers must be on the controller Ethernet segment")
    links, = json.loads(subprocess.check_output(["ip", "-j", "address", "show", "dev", route["dev"]]))
    lan, = [ipaddress.IPv4Interface(item["local"] + "/" + str(item["prefixlen"]))
            for item in links["addr_info"] if item["local"] == route["prefsrc"]]
    if addr not in lan.network or lan.network.prefixlen < 20:
        raise ValueError("Expected a dedicated local subnet")
    cert, key = POOL / "controller.pem", POOL / "controller.key"
    if not cert.exists() and not key.exists():
        subprocess.run([
            "openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256",
            "-nodes", "-days", "1825", "-sha256", "-subj", "/CN=greybeard-controller.internal",
            "-addext", "subjectAltName=DNS:greybeard-controller.internal",
            "-addext", "basicConstraints=critical,CA:TRUE",
            "-addext", "keyUsage=critical,digitalSignature,keyCertSign",
            "-addext", "extendedKeyUsage=serverAuth",
            "-out", str(cert), "-keyout", str(key)], capture_output=True, check=True)
    if not key.is_file() or key.stat().st_mode & 0o077:
        raise ValueError("Controller private material requires review")
    cfg = POOL / "listener.json"
    if cfg.exists():
        saved = json.loads(cfg.read_bytes())
        if saved["dev"] != route["dev"] or saved["lan"] != str(lan.network):
            raise ValueError("Existing listener has another interface or network")
        return
    if not 1 <= slots <= 80 or not 1 <= hours <= 168:
        raise ValueError("Invalid enrollment window")
    invitation = secrets.token_hex(32)
    port = 45953
    public = dict(ca=cert.read_text(), port=port, endpoints=[
        socket.gethostname().split(".")[0] + ".local", str(lan.ip)])
    for folder in ("enrolled", "seen", "snapshots"):
        (POOL / folder).mkdir(exist_ok=True, mode=0o700)
    atomic(POOL / "known.json", json.dumps(public))
    atomic(POOL / "join.json", json.dumps(dict(public, invitation=invitation)))
    atomic(cfg, json.dumps(dict(dev=route["dev"], lan=str(lan.network), port=port,
                                invitation=invitation, expires=int(time.time() + 3600 * hours),
                                slots=slots)))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--slots", type=int, default=64)
    parser.add_argument("--hours", type=int, default=96)
    args = parser.parse_args()
    first = next(records(POOL / "enrolled"))
    setup(first["address"], args.slots, args.hours)

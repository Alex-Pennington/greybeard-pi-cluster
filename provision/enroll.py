"""Bounded check-in service. Accept device announcements only on the Pi LAN."""
import base64
import hashlib
import hmac
import ipaddress
import json
import os
from pathlib import Path
import re
import socketserver
import ssl
import subprocess
import tempfile
import threading
import time

from observations import observe
from inventory import LOCAL, POOL, atomic, node_name, records

LOCK = threading.Lock()
CAPACITY = threading.BoundedSemaphore(8)
HERE = Path(__file__).resolve().parent


def require(ok):
    if not ok:
        raise ValueError("Enrollment refused")


def command(*args):
    return json.loads(subprocess.check_output(args, timeout=4, stderr=subprocess.DEVNULL))


def controller_ip(cfg):
    iface, = command("ip", "-j", "addr", "show", "dev", cfg["dev"])
    network = ipaddress.IPv4Network(cfg["lan"])
    addr, = [row["local"] for row in iface["addr_info"] if row["family"] == "inet"
             and ipaddress.IPv4Address(row["local"]) in network]
    return addr


def identity(cfg, peer, data):
    ip = ipaddress.IPv4Address(peer)
    lan = ipaddress.IPv4Network(cfg["lan"])
    require(ip in lan and ip not in (lan.network_address, lan.broadcast_address))
    require(type(data) is dict and set(data) == {"mac", "ssh", "invitation", "boot"})
    require(all(type(v) is str and v.isascii() for v in data.values()))
    name = node_name(data["mac"])
    require(re.fullmatch("[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}", data["boot"]))
    require(re.fullmatch("ssh-ed25519 [A-Za-z0-9+/]{68}", data["ssh"]))
    wire = base64.b64decode(data["ssh"].split()[1], validate=True)
    require(wire.startswith(b"\0\0\0\x0bssh-ed25519\0\0\0\x20") and len(wire) == 51)
    return dict(name=name, mac=data["mac"], address=peer, ssh=data["ssh"],
                digest="SHA256:" + base64.b64encode(hashlib.sha256(wire).digest()).decode().rstrip("="))


def authorize(cfg, device, invitation, fleet):
    old = None
    for row in fleet:
        if row["name"] == device["name"]:
            require(row["mac"] == device["mac"] and row["ssh"] == device["ssh"])
            old = row
        else:
            require(row["address"] != device["address"] and row["digest"] != device["digest"])
    if not old:
        require(time.time() < cfg["expires"] and len(fleet) < 80)
        require(sum(row.get("source") == "image" for row in fleet) < cfg["slots"])
        require(bool(cfg["invitation"]) and hmac.compare_digest(cfg["invitation"], invitation))
    return old


def verify_ssh(device, boot):
    station, key, _ = (LOCAL / "station").read_text().splitlines()
    account = station.split("@")[0]
    require(re.fullmatch("[a-z][a-z0-9_-]*", account))
    with tempfile.NamedTemporaryFile(dir=POOL) as pins:
        pins.write((device["name"] + " " + device["ssh"] + "\n").encode())
        pins.flush()
        cmd = [
            "ssh", "-T", "-F", "/dev/null", "-i", key, "-oIdentitiesOnly=yes",
            "-oBatchMode=yes", "-oStrictHostKeyChecking=yes", "-oHostKeyAlgorithms=ssh-ed25519",
            "-oHostKeyAlias=" + device["name"], "-oUserKnownHostsFile=" + pins.name,
            "-oGlobalKnownHostsFile=/dev/null", "-oUpdateHostKeys=no", "-oConnectTimeout=6",
            "-oForwardAgent=no", "-oClearAllForwardings=yes", "-oControlMaster=no",
            "-oControlPath=none", account + "@" + device["address"], "/usr/bin/python3 -I -B -"]
        probe = b"\n".join((HERE / f).read_bytes() for f in ("power_window.py", "worker_health.py"))
        result = subprocess.run(cmd, input=probe, capture_output=True, timeout=25, check=True)
    require(len(result.stdout) < 16384)
    row = json.loads(result.stdout)
    code = hashlib.sha256(b"".join((HERE.parent / "reference" / p).read_bytes()
                                   for p in ("pilot.py", "audit.py"))).hexdigest()
    require(row["mac"] == device["mac"] and row["boot"] == boot and row["name"] == device["name"])
    require(row["arch"] == "aarch64" and row["model"].startswith("Raspberry Pi 4 Model B")
            and row["ready"] == "verified" and row["gpio"] is True and row["code"] == code
            and row["machine"] and row["serial"] and row["card"])
    if (POOL / "admin.json").exists():
        require(row.get("admin") == "verified")
    return row


def process(cfg, peer, raw):
    data = json.loads(raw)
    dev = identity(cfg, peer, data)
    name = dev["name"]
    path = POOL / "enrolled" / (name + ".json")
    seen = POOL / "seen" / (name + ".json")
    audit = POOL / "snapshots" / (name + ".json")
    neighbors = command("ip", "-j", "neigh", "show", "to", peer, "dev", cfg["dev"])
    require(any(row.get("lladdr") == dev["mac"] for row in neighbors))
    with LOCK:
        old = authorize(cfg, dev, data["invitation"], list(records(POOL / "enrolled")))
    # A heartbeat alone cannot refresh the verified health window.
    if old and old["address"] == peer and audit.exists() and time.time() - audit.stat().st_mtime < 85:
        prior = json.loads(audit.read_bytes())
        if (prior["boot"] == data["boot"] and prior.get("synced") == "yes"
                and prior.get("cloud") in ("done", "degraded-netplan-module")
                and prior.get("checkin") == "active"):
            atomic(seen, json.dumps(dict(checked_in=time.time(), boot=data["boot"])))
            return
    row = verify_ssh(dev, data["boot"])
    with LOCK:
        old = authorize(cfg, dev, data["invitation"], list(records(POOL / "enrolled")))
        for p in (POOL / "snapshots").glob("*.json"):
            other = json.loads(p.read_bytes())
            if p == audit:
                require(all(row[k] == other[k] for k in ("serial", "machine", "card")))
            else:
                require(all(row[k] != other[k] for k in ("serial", "machine", "card", "boot")))
        if not old:
            old = dict(source="image", first=time.time())
        observe(POOL, name, row, "enrollment")
        atomic(path, json.dumps(dict(old, **dev)))
        atomic(seen, json.dumps(dict(checked_in=time.time(), boot=data["boot"])))


class Handler(socketserver.BaseRequestHandler):
    def handle(self):
        self.request.settimeout(8)
        try:
            with self.server.context.wrap_socket(self.request, server_side=True) as channel:
                raw = channel.makefile("rb").readline(1025)
                require(len(raw) <= 1024 and raw.endswith(b"\n"))
                process(self.server.cfg, self.client_address[0], raw)
                channel.sendall(b"accepted\n")
        except Exception as exc:
            print("Check-in refused", type(exc).__name__, flush=True)


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    request_queue_size = 32
    daemon_threads = True

    def process_request(self, request, client_address):
        if not CAPACITY.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            CAPACITY.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            CAPACITY.release()


def serve():
    os.umask(0o077)
    cfg = json.loads((POOL / "listener.json").read_bytes())
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    context.load_cert_chain(POOL / "controller.pem", POOL / "controller.key")
    addr = controller_ip(cfg)
    with Server((addr, cfg["port"]), Handler) as server:
        server.context = context
        server.cfg = cfg
        server.timeout = 5
        check = time.monotonic()
        while True:
            server.handle_request()
            if time.monotonic() - check > 60:
                if controller_ip(cfg) != addr:
                    return
                check = time.monotonic()


if __name__ == "__main__":
    serve()

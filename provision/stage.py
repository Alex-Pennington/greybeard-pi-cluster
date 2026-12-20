"""Install the client as the unprivileged operator on first boot."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import time


def install():
    if os.getuid() == 0:
        raise PermissionError("Run this stage as the cluster operator")
    os.umask(0o077)
    here = Path(__file__).resolve().parent
    cfg = Path.home() / ".config"
    service = "greybeard-checkin.service"
    files = {"checkin.py": cfg / "greybeard", "join.json": cfg / "greybeard",
             service: cfg / "systemd/user"}
    json.loads((here / "join.json").read_bytes())
    for name, parent in files.items():
        parent.mkdir(mode=0o700, exist_ok=True, parents=True)
        shutil.copyfile(here / name, parent / name)
        (parent / name).chmod(0o600)
    wants = files[service] / "default.target.wants"
    wants.mkdir(mode=0o700, exist_ok=True)
    link = wants / service
    if not link.is_symlink():
        link.symlink_to("../" + service)
    if link.resolve(strict=True) != files[service] / service:
        raise ValueError("Unexpected user unit")
    # The first enable-linger may start the user manager before the files exist.
    os.environ["XDG_RUNTIME_DIR"] = f"/run/user/{os.getuid()}"
    os.environ.pop("DBUS_SESSION_BUS_ADDRESS", None)
    for attempt in range(12):
        if subprocess.run(["systemctl", "--user", "daemon-reload"]).returncode == 0:
            subprocess.run(["systemctl", "--user", "restart", service], check=True)
            return
        time.sleep(2)
    raise RuntimeError("Service enabled for next user manager start only")


if __name__ == "__main__":
    install()

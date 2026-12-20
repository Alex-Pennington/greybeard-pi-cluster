"""Select one existing worker for a serialized Ansible maintenance action."""
import argparse
import os
import re
import subprocess
import sys

from inventory import POOL, atomic
from manage import exclusive, new_dir, roster, state


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target")
    parser.add_argument("operation", choices=("probe", "refresh", "install", "upgrade",
                                              "restore-pv", "reboot", "release"))
    parser.add_argument("packages", nargs="*")
    args = parser.parse_args()
    if (bool(args.packages) != (args.operation in ("install", "upgrade")) or
            any(not re.fullmatch(r"[a-z0-9][a-z0-9+.-]+(?:=[A-Za-z0-9:.+~_-]+)?", p)
                for p in args.packages)):
        parser.error("Supply explicit package names only for install or upgrade")
    with exclusive("configure"), exclusive("workload"):
        db = roster()
        candidates = [n for n, r in db.items() if args.target in (n, r["address"])]
        if len(candidates) != 1:
            raise SystemExit("Expected one enrolled name or address.")
        name, = candidates
        hold = POOL/"drain"/name
        st, row = state()[name]
        own = "Ansible maintenance\n"
        if hold.exists() and hold.read_text() != own:
            raise SystemExit("Other hold already in effect")
        if st not in ("ready", "drained") or (POOL/"power-hold"/name).exists():
            raise SystemExit("Worker unavailable or held")
        if args.operation == "release":
            from manage import audit, valid, read, policy, smoke_manifest, smoke_receipt, play
            from indicators import confirmed
            if not hold.exists() or confirmed(db[name], row).get("mode") != "off":
                raise SystemExit("Incomplete administrative proof")
            _, ok = audit([name])
            if ok != [name]:
                raise SystemExit("Health check failed. Drain retained.")
            # Run the ordinary, exactly targeted role before removing this hold.
            import json
            import time
            folder = new_dir("return")
            before = row["boot"]
            manifest = smoke_manifest()
            version = policy()
            changes = play("apply", [name], folder, ("-e", "smoke_digest=" + manifest["digest"]))
            if name not in changes or version != policy():
                raise SystemExit("Configuration failed. Drain retained.")
            smoke = smoke_receipt(folder/(name+".smoke"), name, before, manifest)
            fresh = read(POOL/"snapshots"/(name+".json"))
            if (fresh["boot"] != before or not valid(db[name], fresh, time.time())
                    or confirmed(db[name], fresh).get("mode") != "off" or (POOL/"power-hold"/name).exists()):
                raise SystemExit("Board changed. Drain retained.")
            atomic(POOL/"managed"/(name+".json"), json.dumps(dict(
                boot=before, policy=version, utc=time.time(), changed=changes[name],
                smoke=smoke, evidence=str(folder))))
            hold.unlink()
            print("Validated one board and released its maintenance hold.")
            return
        if not hold.exists():
            atomic(hold, own)
        folder = new_dir("maintenance")
        args_list = ["sudo", "-n", "systemd-run", "--collect", "--quiet", "--wait", "--pipe",
                     "--uid=greybeard-admin", "--gid=greybeard-admin", "-p", "NoNewPrivileges=yes",
                     "-p", "LoadCredential=maintenance:/etc/greybeard-admin/maintenance",
                     "/usr/bin/python3", "-I", "-B", "/opt/greybeard-admin/run_maintenance.py",
                     name, args.operation, *args.packages]
        with (folder/"log").open("wb") as log:
            proc = subprocess.run(args_list, stdout=log, stderr=log, stdin=subprocess.DEVNULL)
        atomic(POOL/"latest-maintenance", str(folder))
        lines = (folder/"log").read_text(errors="replace").splitlines()
        recap = next((v for v in reversed(lines) if v.startswith(name+" ") and "changed=" in v), "")
        if proc.returncode or not recap or not re.search(r"unreachable=0\s+failed=0", recap):
            raise SystemExit("Maintenance failed. Private log saved. Drain retained.")
        print("Ansible", args.operation, "passed.", " ".join(recap.split()[2:]),
              "Worker stays drained until release.")


if __name__ == "__main__":
    os.umask(0o077)
    main()

"""Select one existing worker for a serialized Ansible maintenance action."""
import argparse
import os
import re
import subprocess
import sys

from inventory import POOL, atomic
from manage import exclusive, new_dir, roster, state


def inspected_holds(target, rec, status, row):
    """Accept only a named, physically inspected board on a clean boot."""
    from indicators import confirmed, display_mode, read
    name = rec["name"]
    power, drain = POOL/"power-hold"/name, POOL/"drain"/name
    proof = confirmed(rec, row)
    clean = "throttled=0x0"
    if (target != name or status != "held" or not power.is_file()
            or row.get("flags") != clean or proof.get("flags") != clean or proof.get("mode") != "flash"):
        raise SystemExit("Require a named board with a power hold and a clean, verified boot.")
    reason = power.read_text()
    if reason == "Prior firmware warning retained across reimaging\n":
        old = POOL/"previous-commission"
        past = read(old/"snapshots"/(name+".json"))
        if (display_mode(past, False) != "flash" or past.get("serial") != row["serial"]
                or (old/"drain"/name).exists() or not past.get("boot") or past["boot"] == row["boot"]):
            raise SystemExit("Cannot confirm original power hold.")
        if drain.is_file() and drain.read_text() == "Previous power or maintenance hold. Retest after inspection.\n":
            return [drain, power]
    elif reason != "Power warning requiring inspection\n":
        raise SystemExit("Unrecognized power hold.")
    if drain.exists():
        raise SystemExit("Other hold already in effect")
    return [power]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target")
    parser.add_argument("operation", choices=("probe", "refresh", "install", "upgrade",
                                              "restore-pv", "reboot", "release", "power-inspected"))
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
        inspected = args.operation == "power-inspected"
        if inspected:
            holds = inspected_holds(args.target, db[name], st, row)
        else:
            if hold.exists() and hold.read_text() != own:
                raise SystemExit("Other hold already in effect")
            if st not in ("ready", "drained") or (POOL/"power-hold"/name).exists():
                raise SystemExit("Worker unavailable or held")
        if inspected or args.operation == "release":
            from manage import audit, valid, read, policy, smoke_manifest, smoke_receipt, play
            from indicators import confirmed
            if not inspected and (not hold.exists() or confirmed(db[name], row).get("mode") != "off"):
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
            if inspected and read(POOL/"release").get("policy") != version:
                raise SystemExit("Unreleased worker policy. Hold retained.")
            changes = play("apply", [name], folder, ("-e", "smoke_digest=" + manifest["digest"]))
            if name not in changes or version != policy():
                raise SystemExit("Configuration failed. Drain retained.")
            smoke = smoke_receipt(folder/(name+".smoke"), name, before, manifest)
            if inspected:
                _, ok = audit([name])
                current, fresh = state()[name]
                if (ok != [name] or roster().get(name) != db[name]
                        or inspected_holds(args.target, db[name], current, fresh) != holds
                        or read(POOL/"release").get("policy") != version or policy() != version):
                    raise SystemExit("Power retest failed. Hold retained.")
            else:
                fresh = read(POOL/"snapshots"/(name+".json"))
                if confirmed(db[name], fresh).get("mode") != "off" or (POOL/"power-hold"/name).exists():
                    raise SystemExit("Administrative proof changed. Drain retained.")
            if fresh["boot"] != before or not valid(db[name], fresh, time.time()):
                raise SystemExit("Board changed. Drain retained.")
            atomic(POOL/"managed"/(name+".json"), json.dumps(dict(
                boot=before, policy=version, utc=time.time(), changed=changes[name],
                smoke=smoke, evidence=str(folder))))
            if inspected:
                # The power hold moves last. Admission still requires a fresh PWR-off receipt.
                for marker in holds:
                    marker.rename(folder/marker.parent.name)
                print("Power retest passed. Awaiting Ansible PWR-off confirmation.")
            else:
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

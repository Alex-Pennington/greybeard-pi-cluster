"""Write one authorized tray of cards, sync and eject. No destination readback."""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import time

import duplicate as d
from inventory import POOL, atomic
from seed_master import Image, admin_profile, configured_seed, yaml


def load_release():
    file = d.LEDGER / "commission-release.json"
    meta = file.lstat()
    d.require(stat.S_ISREG(meta.st_mode) and meta.st_uid == os.getuid() and not meta.st_mode & 0o077,
              "Missing owner-only release record")
    settings = d.read(file)
    base, tool = Path(settings["master"]), Path(settings["dcfldd"])
    d.require(base.is_absolute() and tool.is_absolute() and not base.is_symlink(), "Invalid paths")
    sealed = d.release(base, tool, settings["sha256"])
    cfg = d.read(POOL / "listener.json")
    d.require(cfg["slots"] == 80 and cfg["expires"] > time.time()+14400
              and d.available_invitation(5, base), "New enrollment settings required")
    with (base / "master.img").open("rb") as raw, (base.parent / "master.img").open("rb") as physical:
        actual = yaml.safe_load(Image(raw).boot("user-data"))
        expected = configured_seed(yaml.safe_load(Image(physical).boot("user-data")), POOL / "join.json")
        d.require(actual == expected and admin_profile.approved(actual), "Administration policy mismatch")
    return base, tool, sealed


def previous(base, tray, ports, digest):
    d.require(1 <= tray <= 5, "Wrong tray")
    legacy = d.read(d.LEDGER / "managed-release.json")
    old = Path(legacy["master"])
    d.require(old.parent == base.parent and old != base, "Unrelated prior release")
    orig = d.read(old / "release.json")
    oldtray = old / "tray-03"
    d.require(legacy["sha256"] == orig["sha256"]
              and d.read(oldtray / "batch-written.json")["sha256"] == orig["sha256"]
              and d.full_match(d.read(oldtray / "batch-verified.json")["results"],
                               [(p, None) for p in ports], orig)
              and d.all_ejected(d.read(oldtray / "eject.json"), ports), "Unverified predecessor")
    prior = []
    for n in range(1, tray):
        folder = base / f"tray-{n:02}"
        w = d.read(folder / "batch-written.json")
        group = d.read(folder / "intake.json")
        d.require(w["exit"] == 0 and w["sha256"] == digest and w["ports"] == ports
                  and [r["device"]["port"] for r in group] == ports
                  and d.all_ejected(d.read(folder / "eject.json"), ports), "Incomplete preceding tray")
        prior.extend(group)
    return prior


def legacy_seeds(base):
    seeds = set()
    old = Path(d.read(d.LEDGER / "managed-release.json")["master"])
    for folder in (base.parent, old):
        with (folder / "master.img").open("rb") as fp:
            seeds.add(hashlib.sha256(Image(fp).boot("user-data").encode()).hexdigest())
    return seeds


def inspect(disk, bounds, seeds, template):
    if tuple(n for _, n in bounds) == d.BUSTER:
        return d.factory_profile(disk, template)
    d.require(bounds[0] == (8388608, 536870912) and bounds[1][0] == 545259520
              and 2500000000 <= bounds[1][1] <= d.CARD_BYTES - bounds[1][0],
              "Unknown boot or root layout")
    path = "/dev/" + disk["name"]
    seed = d.command("sudo", "-n", "mtype", "-i", path+"1", "::user-data")
    d.require(hashlib.sha256(seed).hexdigest() in seeds, "Not an earlier Greybeard copy")

    def check(pathname):
        return d.command("sudo", "-n", "debugfs", "-R", "cat "+pathname, path+"2")

    d.require(check("/usr/local/lib/greybeard/clone_firstboot.py") ==
              (d.ROOT / "cluster/clone_firstboot.py").read_bytes()
              and b"PermitRootLogin no" in check("/etc/ssh/sshd_config.d/00-greybeard.conf").splitlines(),
              "Unexpected previous installation")
    machine = check("/etc/machine-id").strip()
    if machine == b"uninitialized":
        d.require(not check("/etc/ssh/ssh_host_ed25519_key.pub").strip(), "Ambiguous old card")
        identity = "unbooted-"+str(disk["diskseq"])
    else:
        d.require(re.fullmatch(b"[0-9a-f]{32}", machine), "Expected a prior boot identity")
        identity = "prior-"+hashlib.sha256(machine).hexdigest()
    return dict(device=disk, prior_identity=identity)


def output_ports(ports, tray, reserve):
    d.require(len(ports) == len(set(ports)) == 16, "Incomplete reader bank")
    if reserve is None:
        return ports
    d.require(tray == 5 and reserve in ports and not d.inserted(d.reader(reserve)),
              "Reserve only the released pilot socket on the final tray")
    return [p for p in ports if p != reserve]


def released(outputs, ports):
    return (len(outputs) == len(ports) == len(set(ports)) in (15, 16)
            and sorted(r["port"] for r in outputs) == sorted(ports)
            and all(r["exit"] == 0 for r in outputs))


def check_rows(rows, ports, prior, unused, source, *, final_partial=False):
    count = 15 if final_partial else 16
    d.require(not final_partial or len(prior) == 64, "Incomplete four-tray history")
    d.require(len(rows) == len(set(ports)) == count and [r["device"]["port"] for r in rows] == ports, "Incomplete bank")
    for field in ("name", "major_minor", "diskseq"):
        d.require(len({r["device"][field] for r in rows}) == count, "Duplicate device")
    all_rows = prior + rows
    seq = [r["device"]["diskseq"] for r in all_rows]
    d.require(len(seq) == len(set(seq)) and source not in seq, "Reused media or pilot")
    originals = [r["reported_address"] for r in all_rows if "reported_address" in r]
    copies = [r["prior_identity"] for r in all_rows if "prior_identity" in r]
    d.require(len(originals) + len(copies) == len(all_rows) and len(copies) <= 48
              and len(set(originals)) == len(originals) and set(originals) <= unused
              and len(set(copies)) == len(copies), "Unrecognized or repeated destination")


def targets(rows):
    paths = []
    for row in rows:
        disk = row["device"]
        current, link, _ = d.device(disk["port"])
        d.require(current == disk and not d.mounts(current), "Changed or busy media")
        paths.append(link)
    d.require(len({link.resolve(strict=True) for link in paths}) == len(rows) in (15, 16), "Missing unique outputs")
    return paths


def eject(folder, rows, paths, ports):
    outputs = []
    for row, link in zip(rows, paths):
        device = row["device"]
        port = device["port"]
        disk = link.resolve(strict=True)
        sysdisk = Path("/sys/block") / device["name"]
        d.require(disk.name == sysdisk.name and sysdisk.resolve() in d.inserted(d.reader(port))
                  and int((sysdisk/"diskseq").read_text()) == device["diskseq"]
                  and (sysdisk/"dev").read_text().strip() == device["major_minor"]
                  and not d.mounts(device), "Device changed before ejection")
        result = subprocess.run(["sudo", "-n", "eject", "--scsi", str(disk)],
                                capture_output=True, timeout=35)
        outputs.append(dict(port=port, exit=result.returncode))
        atomic(folder/"eject.json", json.dumps(outputs))
    d.command("udevadm", "settle", "--timeout=15")
    d.require(released(outputs, ports) and all(not d.inserted(d.reader(p)) for p in ports),
              "Ejection incomplete")
    print(len(rows), "written, synced and ejected. No readback.", flush=True)


def run(tray, review=False, reserve=None):
    base, tool, sealed = load_release()
    ports, earlier, unused = d.original_records(4)
    folder = base / f"tray-{tray:02}"
    d.require(not folder.exists(), "Tray already started")
    prior = previous(base, tray, ports, sealed["sha256"])
    seeds = legacy_seeds(base)
    d.command("udevadm", "settle", "--timeout=15")
    bank = ports
    ports = output_ports(bank, tray, reserve)
    current = [d.device(port) for port in ports]
    rows = []
    for device, _, bounds in current:
        d.unmount(device, factory=False)
        rows.append(inspect(device, bounds, seeds, earlier[0]))
    check_rows(rows, ports, prior, unused, d.read(base/"captured.json")["source_diskseq"],
               final_partial=reserve is not None)
    paths = targets(rows)
    print(len(rows), "matched destinations, including", sum("prior_identity" in r for r in rows),
          "previous clones.", flush=True)
    if review:
        return
    d.require(output_ports(bank, tray, reserve) == ports, "Changed reserved socket")
    folder.mkdir(mode=0o700)
    atomic(folder/"intake.json", json.dumps(rows))
    baseline = {p: int((Path("/sys/block")/s.resolve().name/"stat").read_text().split()[6])*512
                for p, s in zip(ports, paths)}
    d.require(paths == targets(rows), "Path changed immediately before writing")
    record = dict(start=time.time(), ports=ports, reserved=reserve, baseline=baseline, size=sealed["bytes"],
                  sha256=sealed["sha256"], verification="write-and-sync-only")
    with (folder/"batch-started.json").open("x") as f:
        json.dump(record, f)
    cmd = ["sudo", "-n", str(tool), "bs=64k", "if="+str(base/"master.img"),
           *["of="+str(s) for s in paths], "status=on", "sizeprobe=if", "statusinterval=512"]
    print(f"Starting one {len(paths)}-output write.", flush=True)
    with (folder/"dcfldd.log").open("xb") as log:
        try:
            result = subprocess.run(cmd, stdout=log, stderr=log)
        finally:
            d.command("sudo", "-n", "sync", timeout=600)
    record.update(exit=result.returncode, finished=time.time())
    atomic(folder/"batch-written.json", json.dumps(record))
    d.require(result.returncode == 0, "Write failed")
    print("All outputs written and synced. Ejecting.", flush=True)
    eject(folder, rows, paths, ports)


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tray", type=int, choices=range(1, 6))
    parser.add_argument("--review", action="store_true")
    parser.add_argument("--reserve-pilot-port", help="Final tray only. Exclude one ejected pilot socket.")
    args = parser.parse_args()
    with (d.LEDGER/"tray.lock").open("a") as guard:
        fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            run(args.tray, args.review, args.reserve_pilot_port)
        except subprocess.CalledProcessError as error:
            raise SystemExit(f"Media command failed with status {error.returncode}") from None

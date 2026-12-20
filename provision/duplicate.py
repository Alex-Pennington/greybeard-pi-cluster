"""Single-tray duplicator for this delivery. The physical slot roster stays private."""
import argparse
import csv
import fcntl
import getpass
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import struct
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

from inventory import LOCAL, POOL, ROOT, atomic
sys.path.insert(0, str(ROOT / "cluster"))
from clone_check import inspect  # noqa: E402

LEDGER = LOCAL / "duplicate-review"
BUSTER = (268435456, 31738298368)
CARD_BYTES = 32010928128
DUPLICATOR = "9f28d69cbaa53733f4cd96c48ecaee0cb2c81d5974f44f27c263473e306bddd9"


def require(value, why):
    if not value:
        raise ValueError(why)


def read(path):
    return json.loads(path.read_bytes())


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def command(*args, timeout=45):
    return subprocess.run(args, check=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          timeout=timeout).stdout


def layout(image):
    with image.open("rb") as stream:
        header = stream.read(512)
    require(header[510:] == b"\x55\xaa", "Missing master partition table")
    return tuple(tuple(n*512 for n in struct.unpack_from("<II", header, start))
                 for start in (454, 470))


def release(master, tool, pin):
    image = master / "master.img"
    src = read(master / "captured.json")
    record = read(master / "release.json")
    seed = read(master / "seeded.json")
    require(src["station_pin_match"] is True and src["size"] == 31914983424
            and all(record[k] is True for k in ("physical_pilot", "pishrink_expand",
                                                "boot_check", "root_check", "checksum")),
            "Incomplete pilot provenance")
    require(stat.S_ISREG(image.lstat().st_mode) and not image.stat().st_mode & 0o077
            and 545259520 < image.stat().st_size == record["bytes"] == seed["bytes"] < src["size"]
            and digest(image) == pin == seed["output"] == record["sha256"]
            and seed["source"] == read(master.parent / "release.json")["sha256"]
            and not inspect(image, release=True), "Managed master verification failed")
    require(stat.S_ISREG(tool.lstat().st_mode) and digest(tool) == DUPLICATOR,
            "Unexpected duplicator executable")
    return record


def original_records(tray):
    require(tray in (3, 4, 5), "Expected one remaining delivery tray")
    previous = []
    for i in range(1, tray):
        folder = LEDGER if i == 1 else LEDGER / f"tray-{i:02}"
        previous.extend(read(p) for p in sorted(folder.glob("reader-*.json")))
    with (LOCAL / "delivery-80.csv").open() as stream:
        members = [row["reported_ipv4"] for row in csv.DictReader(stream)]
    used = {row["reported_address"] for row in previous}
    require(len(previous) == len(used) == 16*(tray-1) and len(set(members)) == len(members) == 80
            and used <= set(members), "Incomplete delivery ledger")
    ports = sorted({row["device"]["port"] for row in previous})
    require(len(ports) == 16 and all(re.fullmatch(r"\d+-\d+\.[1-4]\.[1-4]", p) for p in ports)
            and len({s.split(".")[0] for s in ports}) == 1, "Unexpected reader bank")
    return ports, previous, set(members)-used


def reader(port):
    path = Path("/sys/bus/usb/devices") / port
    require((path / "idVendor").read_text().strip() == "0bda"
            and (path / "idProduct").read_text().strip() == "0306", "Reader model changed")
    return path.resolve(strict=True)


def inserted(path):
    return [d for d in path.glob("*/host*/target*/*/block/sd*") if int((d / "size").read_text())]


def device(port, factory=False):
    """Require the one approved microSD socket, ignoring repeating reader serials."""
    parent = reader(port)
    disks = inserted(parent)
    require(len(disks) == 1, "Missing card or occupied sibling socket")
    sysdisk, = disks
    name = sysdisk.name
    disk = Path("/dev") / name
    st = disk.lstat()
    mm = (sysdisk / "dev").read_text().strip()
    size = int((sysdisk / "size").read_text()) * 512
    lun = sysdisk.parent.parent.name.split(":")[-1]
    require(re.fullmatch("sd[a-z]{1,3}", name) and stat.S_ISBLK(st.st_mode)
            and lun == "1" and mm == f"{os.major(st.st_rdev)}:{os.minor(st.st_rdev)}"
            and size == CARD_BYTES and (sysdisk / "removable").read_text().strip() == "1"
            and " ".join((sysdisk / "device/model").read_text().split()) == "USB3.0 CRW -SD",
            "Unrecognized destination media")
    links = [p for p in Path("/dev/disk/by-path").glob(
        "*-usb-0:" + port.split("-", 1)[1] + ":1.0-scsi-0:0:0:1") if p.resolve() == disk]
    require(len(links) == 1 and links[0].is_symlink(), "Unstable destination path")
    partitions = sorted(d for d in sysdisk.glob(name+"*") if (d / "partition").is_file())
    bounds = tuple((int((p / "start").read_text())*512, int((p / "size").read_text())*512)
                   for p in partitions)
    require(len(bounds) == 2, "Unknown partition table")
    if factory:
        require(tuple(v[1] for v in bounds) == BUSTER, "Expected untouched factory media")
    for part in [sysdisk, *partitions]:
        require((part / "ro").read_text().strip() == "0" and not list((part / "holders").iterdir()),
                "Read-only media or active holder")
    descriptor = dict(name=name, port=port, size=size, diskseq=int((sysdisk / "diskseq").read_text()),
                      slot=lun, major_minor=mm)
    return descriptor, links[0], bounds


def mounts(d):
    data = json.loads(command("lsblk", "-bJ", "-o", "NAME,MAJ:MIN,SIZE,TYPE,RO,RM,TRAN,MOUNTPOINTS",
                              "/dev/" + d["name"]))["blockdevices"]
    disk, = data
    require(disk["type"] == "disk" and disk["rm"] and disk["tran"] == "usb"
            and disk["size"] == d["size"] and disk["maj:min"] == d["major_minor"],
            "Storage identity changed")
    swaps = {Path(line.split()[0]).resolve() for line in Path("/proc/swaps").read_text().splitlines()[1:]}
    protected = {os.stat(p).st_dev for p in ("/", "/boot", LOCAL, LEDGER)}
    result = {}
    children = disk.get("children", [])
    require(len(children) == 2 and all(c["type"] == "part" and not c.get("children") for c in children),
            "Unexpected partition users")
    for part in [disk, *children]:
        dev = Path("/dev") / part["name"]
        require(not part["ro"] and dev not in swaps and dev.stat().st_rdev not in protected,
                "Protected system storage")
        destinations = [v for v in part["mountpoints"] if v]
        if destinations:
            require(part["type"] == "part", "Whole device is mounted")
            result[str(dev)] = destinations
    return result


def unmount(d, factory=True):
    for partition, paths in mounts(d).items():
        user = getpass.getuser()
        require(all(p.startswith((f"/media/{user}/", f"/run/media/{user}/")) for p in paths),
                "Unexpected mount outside operator media directory")
        require(device(d["port"], factory=factory)[0] == d, "Media changed before release")
        command("udisksctl", "unmount", "--no-user-interaction", "--block-device", partition)
    require(not mounts(d), "Media in use")


def factory_profile(d, reference):
    disk = "/dev/" + d["name"]

    def linux(path):
        return command("sudo", "-n", "debugfs", "-R", "cat " + path, disk+"2").decode(errors="replace")

    cfg = command("sudo", "-n", "mtype", "-i", disk+"1", "::config.txt").decode().replace("\r\n", "\n")
    os_release = linux("/usr/lib/os-release")
    net = linux("/etc/dhcpcd.conf")
    public = linux("/etc/ssh/ssh_host_ed25519_key.pub").split()
    require(len(public) >= 2 and public[0] == "ssh-ed25519", "Missing original identity")
    addresses = re.findall(r"(?m)^\s*static\s+ip_address\s*=\s*(\d+\.\d+\.\d+\.\d+)", net)
    require(net and len(addresses) <= 1, "Ambiguous original network record")
    result = dict(device=d, buster="VERSION_CODENAME=buster" in os_release.splitlines(),
                  shutdown=any(line.split("#")[0].strip() == "dtoverlay=gpio-shutdown,gpio_pin=21"
                               for line in cfg.splitlines()),
                  boot_config_sha256=hashlib.sha256(cfg.encode()).hexdigest(),
                  reported_address=addresses[0] if addresses else "",
                  public_identity=hashlib.sha256(public[1].encode()).hexdigest())
    require(result["buster"] and result["shutdown"]
            and all(result[k] == reference[k] for k in ("public_identity", "boot_config_sha256")),
            "Factory image differs from approved delivery")
    return result


def check_set(rows, ports, earlier, remaining):
    require(len(rows) == len(ports) == 16 and sorted(r["device"]["port"] for r in rows) == ports,
            "Missing or repeated USB slot")
    for key in ("diskseq", "name", "major_minor"):
        require(len({r["device"][key] for r in rows}) == 16, "Destination identity reused")
    previous = {r["device"]["diskseq"] for r in earlier}
    labels = {r["reported_address"] for r in rows}
    require(len(labels) == 16 and labels <= remaining
            and all(r["device"]["diskseq"] not in previous for r in rows),
            "Unrecognized or repeated delivery card")


def intake(tray):
    ports, earlier, remaining = original_records(tray)
    command("udevadm", "settle", "--timeout=15")
    disks = [device(port, factory=True)[0] for port in ports]
    rows = []
    for d in disks:
        unmount(d)
        rows.append(factory_profile(d, earlier[0]))
    check_set(rows, ports, earlier, remaining)
    review = LEDGER / f"tray-{tray:02}"
    review.mkdir(mode=0o700, exist_ok=True)
    for row in rows:
        d = row["device"]
        require(device(d["port"], factory=True)[0] == d and not mounts(d), "Card changed during review")
        file = review / ("reader-" + d["port"] + ".json")
        require(not file.exists() or read(file) == row, "Tray has conflicting prior review")
        atomic(file, json.dumps(row))
    print("Verified 16 original delivery cards. No destination backups.", flush=True)


def targets(tray, factory, expected=None):
    command("udevadm", "settle", "--timeout=15")
    ports, earlier, remaining = original_records(tray)
    folder = LEDGER / f"tray-{tray:02}"
    rows = [read(folder / ("reader-" + p + ".json")) for p in ports]
    check_set(rows, ports, earlier, remaining)
    out = []
    for port, row in zip(ports, rows):
        d, link, bounds = device(port, factory)
        require(d == row["device"] and not mounts(d), "Card identity changed or device in use")
        require(expected is None or bounds == expected, "Partition boundaries differ from master")
        out.append((port, link))
    require(len({v.resolve() for _, v in out}) == 16, "Repeated physical device")
    return out


def write_batch(tray, base, tool, pin):
    folder = base / f"tray-{tray:02}"
    folder.mkdir(mode=0o700, exist_ok=True)
    require(not (folder / "batch-started.json").exists(), "Previous write exists for this tray")
    prior = base / f"tray-{tray-1:02}"
    require(all_ejected(read(prior / "eject.json"), original_records(tray)[0]),
            "Previous batch ejection not confirmed")
    sealed = release(base, tool, pin)
    require(available_invitation(tray, base), "Controller enrollment window unavailable")
    intake(tray)
    disks = targets(tray, True)
    source = read(base / "captured.json")
    require(all(int((Path("/sys/block") / d.resolve().name / "diskseq").read_text())
                != source["source_diskseq"] for _, d in disks), "Source card included")
    initial = {port: int((Path("/sys/block") / path.resolve().name / "stat").read_text().split()[6])*512
               for port, path in disks}
    record = dict(start=time.time(), ports=[p for p, _ in disks], baseline=initial,
                  size=sealed["bytes"], sha256=sealed["sha256"])
    with (folder / "batch-started.json").open("x") as receipt:
        json.dump(record, receipt)
    cmd = ["sudo", "-n", str(tool), "bs=64k", "if="+str(base / "master.img"),
           *["of="+str(disk) for _, disk in disks], "status=on", "sizeprobe=if", "statusinterval=512"]
    print("Starting one dcfldd operation across the 16 verified hub positions.", flush=True)
    with (folder / "dcfldd.log").open("xb") as log:
        try:
            result = subprocess.run(cmd, stdout=log, stderr=log)
        finally:
            command("sudo", "-n", "sync", timeout=600)
    record.update(exit=result.returncode, finished=time.time())
    atomic(folder / "batch-written.json", json.dumps(record))
    require(result.returncode == 0, "Tray write failed")
    print("16 outputs written and synced.", flush=True)


def available_invitation(tray, base):
    """This campaign expects the enrollment seed verified against the running controller."""
    from clone_check import Image
    from seed_master import BOOTSTRAP
    import yaml
    with (base / "master.img").open("rb") as stream:
        cfg = yaml.safe_load(Image(stream).boot("user-data"))
    seed, = (json.loads(r["content"]) for r in cfg["write_files"]
             if r["path"] == BOOTSTRAP + "join.json")
    live = read(POOL / "listener.json")
    return (seed == read(POOL / "join.json") and live["invitation"] == seed["invitation"]
            and time.time() < live["expires"] and live["slots"] >= 16*(tray-1))


def read_card(pair, sealed):
    port, disk = pair
    command("sudo", "-n", "blockdev", "--flushbufs", str(disk), timeout=180)
    h = hashlib.sha256()
    count = 0
    with subprocess.Popen(["sudo", "-n", "/usr/bin/head", "-c", str(sealed["bytes"]), str(disk)],
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as process:
        for block in iter(lambda: process.stdout.read(1024*1024), b""):
            count += len(block)
            h.update(block)
        code = process.wait()
    ok = code == 0 and count == sealed["bytes"] and h.hexdigest() == sealed["sha256"]
    return dict(port=port, bytes=count, sha256=h.hexdigest(), match=ok, finished=time.time())


def full_match(receipts, disks, sealed):
    expected = {port for port, _ in disks}
    return (len(receipts) == len(expected) == 16 and {r["port"] for r in receipts} == expected
            and all(r.get("match") is True and r["bytes"] == sealed["bytes"]
                    and r["sha256"] == sealed["sha256"] for r in receipts))


def verify_batch(tray, base, tool, pin):
    folder = base / f"tray-{tray:02}"
    sealed = release(base, tool, pin)
    record = read(folder / "batch-written.json")
    require(record["exit"] == 0 and record["sha256"] == pin and record["size"] == sealed["bytes"],
            "Need a matching completed write and sync")
    disks = targets(tray, False, layout(base / "master.img"))
    require([port for port, _ in disks] == record["ports"], "Destinations changed")
    start = time.time()
    with (folder / "read-started.json").open("x") as receipt:
        json.dump(dict(start=start, sha256=pin, bytes=sealed["bytes"]), receipt)
    results = []
    print("Beginning exact-length readback on all 16 cards.", flush=True)
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = {pool.submit(read_card, d, sealed): d[0] for d in disks}
        for future in as_completed(futures):
            try:
                data = future.result()
            except (OSError, subprocess.SubprocessError) as exc:
                data = dict(port=futures[future], match=False, error=type(exc).__name__)
            atomic(folder / ("verify-" + data["port"] + ".json"), json.dumps(data))
            results.append(data)
            print("Readback", len(results), "of 16", "OK" if data["match"] else "FAIL", flush=True)
    require(disks == targets(tray, False, layout(base / "master.img")), "Reader changed during readback")
    atomic(folder / "batch-verified.json",
           json.dumps(dict(start=start, end=time.time(), results=results, sha256=pin)))
    require(full_match(results, disks, sealed), "Tray readback incomplete or mismatched")


def all_ejected(rows, ports):
    return (len(rows) == len(ports) == 16 and sorted(r["port"] for r in rows) == sorted(ports)
            and all(r["exit"] == 0 for r in rows))


def eject(tray, base, pin):
    folder = base / f"tray-{tray:02}"
    sealed = read(base / "release.json")
    written = read(folder / "batch-written.json")
    record = read(folder / "batch-verified.json")
    disks = targets(tray, False, layout(base / "master.img"))
    require(sealed["sha256"] == written["sha256"] == record["sha256"] == pin
            and written["exit"] == 0 and full_match(record["results"], disks, sealed),
            "Unverified tray")
    command("sudo", "-n", "sync", timeout=600)
    outputs = []
    for port, link in disks:
        expected = read(LEDGER / f"tray-{tray:02}" / ("reader-" + port + ".json"))["device"]
        d, path, _ = device(port)
        require(expected == d and link == path and not mounts(d), "Card changed before eject")
        process = subprocess.run(["sudo", "-n", "eject", "--scsi", str(link.resolve())],
                                 capture_output=True, timeout=35)
        outputs.append(dict(port=port, exit=process.returncode))
        atomic(folder / "eject.json", json.dumps(outputs))
    command("udevadm", "settle", "--timeout=15")
    require(all_ejected(outputs, written["ports"]) and all(not inserted(reader(p)) for p, _ in disks),
            "Some readers still report live media")
    print("All 16 full hashes and layouts matched. All 16 safely ejected.", flush=True)


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("review", "run", "verify", "eject"))
    parser.add_argument("tray", type=int, choices=(3, 4, 5))
    args = parser.parse_args()
    with (LEDGER / "tray.lock").open("a") as guard:
        fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.mode == "review":
            intake(args.tray)
            return
        config = LEDGER / "managed-release.json"
        require(stat.S_ISREG(config.lstat().st_mode) and not config.stat().st_mode & 0o077
                and config.stat().st_uid == os.geteuid(), "Expected private release settings")
        private = read(config)
        base, tool, pin = Path(private["master"]), Path(private["dcfldd"]), private["sha256"]
        require(base.is_absolute() and tool.is_absolute() and not base.is_symlink(),
                "Expected absolute release paths")
        if args.mode == "run":
            write_batch(args.tray, base, tool, pin)
        if args.mode in ("run", "verify"):
            verify_batch(args.tray, base, tool, pin)
        eject(args.tray, base, pin)


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as error:
        raise SystemExit(f"Media tool returned status {error.returncode}. Keep the tray in place.") from None

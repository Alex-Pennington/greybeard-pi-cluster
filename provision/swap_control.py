"""Turn swap off on one Pi worker and keep it off, undo that, or report it.

Fixed operations: status, swap-off, swap-on. No caller-supplied paths or commands. maintenance.yml
streams this file to root; swap_check.yml streams it to the unprivileged worker account for status.

Supported: Raspberry Pi's rpi-swap (zram, zram+file or a swap file) and dphys-swapfile. Anything else
that provides swap is refused before any change.
"""
import json
import os
from pathlib import Path
import re
import subprocess
import sys

SPARE_KIB = 131072   # MemAvailable must exceed the swap in use by the worker health floor.
GENERATOR = "usr/lib/systemd/system-generators/rpi-swap-generator"
DROPIN = "etc/rpi/swap.conf.d/90-greybeard-no-swap.conf"
TEXT = ("# Greybeard: workers never swap. Remove with: ./fleet maintain BOARD swap-on\n"
        "[Main]\nMechanism=none\n")
# rpi-zram-writeback.service requires dev-zram0.swap, so its timer would turn swap on again.
WRITEBACK = ("rpi-zram-writeback.timer", "rpi-zram-writeback.service")
UNITS = ("dev-zram0.swap", "var-swap.swap") + WRITEBACK
DPHYS = "dphys-swapfile.service"
SYSTEMCTL, SWAPOFF = "/usr/bin/systemctl", "/usr/sbin/swapoff"


class Refused(Exception):
    """Nothing was changed."""


def run(argv, check=True):
    subprocess.run(argv, check=check, timeout=120, stdout=subprocess.DEVNULL)


def text(root, name):
    try:
        return (root / name).read_text()
    except FileNotFoundError:
        return ""


def active(root):
    return [line.split()[0] for line in text(root, "proc/swaps").splitlines()[1:]]


def meminfo(root):
    return {line.split(":")[0]: int(line.split()[1])
            for line in text(root, "proc/meminfo").splitlines() if line.endswith("kB")}


def masked(root, unit):
    link = root / "etc/systemd/system" / unit
    return link.is_symlink() and os.readlink(link) == "/dev/null"


def mechanisms(root):
    return ((root / GENERATOR).exists(),
            any((root / name).exists() for name in ("usr/sbin/dphys-swapfile", "sbin/dphys-swapfile")))


def status(root):
    rpi, dphys = mechanisms(root)
    info = meminfo(root)
    kept = (all(masked(root, unit) for unit in UNITS) and (not dphys or masked(root, DPHYS))
            and (not rpi or text(root, DROPIN) == TEXT))
    ours = text(root, DROPIN) == TEXT or any(masked(root, unit) for unit in UNITS + (DPHYS,))
    return dict(active=active(root), total_kib=info["SwapTotal"], kept_off=kept, ours=ours,
                used_kib=info["SwapTotal"] - info["SwapFree"])


def precheck(root):
    rpi, dphys = mechanisms(root)
    for line in text(root, "etc/fstab").splitlines():
        fields = line.split()
        if fields and not fields[0].startswith("#") and len(fields) > 2 and fields[2] == "swap":
            raise Refused("unsupported swap setup: fstab has a swap entry")
    devices = active(root)
    for device in devices:
        if not ((rpi and re.fullmatch(r"/dev/zram\d", device)) or ((rpi or dphys) and device == "/var/swap")):
            raise Refused("unsupported swap setup: active swap that rpi-swap or dphys-swapfile does not own")
    info = meminfo(root)
    used, available = info["SwapTotal"] - info["SwapFree"], info["MemAvailable"]
    if devices and available < used + SPARE_KIB:
        raise Refused("not enough memory: %d KiB available for %d KiB of swap in use" % (available, used))
    return rpi, dphys, devices


def off(root, run=run):
    rpi, dphys, devices = precheck(root)
    before = status(root)
    if before["kept_off"] and not devices:
        return dict(before, changed=False)
    run([SYSTEMCTL, "stop", *WRITEBACK], check=False)   # Absent units make stop fail.
    if rpi:
        path = root / DROPIN
        path.parent.mkdir(parents=True, exist_ok=True)
        path.parent.chmod(0o755)
        path.write_text(TEXT)
        path.chmod(0o644)
    units = list(UNITS)
    units += ["dev-%s.swap" % d[5:] for d in devices if d.startswith("/dev/zram") and d != "/dev/zram0"]
    run([SYSTEMCTL, "mask", *units])
    for device in devices:
        run([SWAPOFF, device])
    if dphys:
        run([SYSTEMCTL, "disable", DPHYS], check=False)
        run([SYSTEMCTL, "mask", DPHYS])
    after = status(root)
    if after["active"] or after["total_kib"] or not after["kept_off"]:
        raise RuntimeError("swap is still active or would return after a reboot")
    return dict(after, changed=True)


def on(root, run=run):
    """Remove only what off() adds. Swap comes back at the next reboot."""
    dphys = mechanisms(root)[1]
    held = [unit for unit in UNITS + (DPHYS,) if masked(root, unit)]
    ours = text(root, DROPIN) == TEXT
    if ours:
        (root / DROPIN).unlink()
    if held:
        run([SYSTEMCTL, "unmask", *held])
    if dphys and DPHYS in held:
        run([SYSTEMCTL, "enable", DPHYS])
    if ours or held:
        run([SYSTEMCTL, "daemon-reload"])
    return dict(status(root), changed=bool(ours or held), reboot_needed=bool(ours or held))


def main(operation, root=Path("/")):
    if operation == "status":
        return status(root)
    if operation not in ("swap-off", "swap-on") or os.geteuid() != 0:
        raise SystemExit("SWAP-FAILED: unknown operation or not root")
    try:
        return off(root) if operation == "swap-off" else on(root)
    except Refused as error:
        raise SystemExit("SWAP-REFUSED: %s" % error)
    except (RuntimeError, OSError, subprocess.SubprocessError) as error:
        raise SystemExit("SWAP-FAILED: %s" % str(error)[:200])


if __name__ == "__main__":
    print(json.dumps(main(sys.argv[1])))

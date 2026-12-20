"""Ansible's first remote action. Control only the Pi 4 PWR LED."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys

# Streamed scripts receive the identical helper as a preamble.
if "power_sample" not in globals():
    from power_window import power_ok, power_sample


def read(path):
    return Path(path).read_text().strip("\0\n ")


def display(led, mode):
    trigger = led / "trigger"
    light = led / "brightness"
    if mode == "flash":
        if "[timer]" not in read(trigger).split():
            light.write_text("1\n")
            trigger.write_text("timer\n")
        for name, number in (("delay_on", "400"), ("delay_off", "600")):
            control = led / name
            if read(control) != number:
                control.write_text(number + "\n")
            if read(control) != number:
                raise RuntimeError("LED duty cycle failed")
        if "[timer]" not in read(trigger).split():
            raise RuntimeError("LED timer failed")
    elif mode in ("off", "on"):
        if "[none]" not in read(trigger).split():
            trigger.write_text("none\n")
        want = mode == "on"
        if bool(int(read(light))) != want:
            light.write_text("1\n" if want else "0\n")
        if "[none]" not in read(trigger).split() or bool(int(read(light))) != want:
            raise RuntimeError("LED state failed")
    else:
        raise ValueError("Unknown display state")


def main(boot, serial, card, wanted):
    if (os.geteuid() != 0 or read("/proc/sys/kernel/random/boot_id") != boot or
            read("/proc/device-tree/serial-number") != serial or
            read("/sys/block/mmcblk0/device/cid") != card or
            read("/usr/local/lib/greybeard/ssh-policy") != "verified"):
        raise RuntimeError("Unexpected boot or administrative identity")
    flags = subprocess.check_output(["/usr/bin/vcgencmd", "get_throttled"],
                                    text=True, timeout=5).strip()
    if not re.fullmatch(r"throttled=0x[0-9a-fA-F]+", flags):
        raise RuntimeError("Invalid firmware response")
    mask = int(flags.split("=")[1], 16)
    sample = dict(flags=flags, power=power_sample(flags))
    mode = wanted
    if not power_ok(sample):
        mode = "flash" if mask & 0x50005 or wanted == "flash" else "on"
    led = Path("/sys/class/leds/PWR")
    try:
        display(led, mode)
    except Exception:
        (led / "trigger").write_text("default-on\n")
        raise
    print(json.dumps(dict(uid=os.geteuid(), boot=boot, mode=mode, **sample,
                          serial=serial, card=card, verified=True)))


if __name__ == "__main__":
    main(*sys.argv[1:])

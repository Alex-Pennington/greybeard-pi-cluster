"""Local administrator tool for the OptiPlex 5070 BIOS fan override."""

import argparse
import fcntl
import os
from pathlib import Path
import sys

ATTR = Path("class/firmware-attributes/dell-wmi-sysman/attributes")
FAN = Path("FanCtrlOvrd/current_value")
VALUES = {"Disabled", "Enabled"}


def read(path):
    try:
        return path.read_text().strip()
    except OSError:
        return "unknown"


def status(root):
    attrs = root / ATTR
    for field in (FAN, "TurboMode/current_value", "pending_reboot"):
        print(field, read(attrs / field))
    for pattern, scale, unit in (("hwmon/hwmon*/temp*_input", 1000, "C"),
                                 ("thermal/thermal_zone*/temp", 1000, "C"),
                                 ("hwmon/hwmon*/fan*_input", 1, "RPM")):
        found = False
        for path in sorted((root / "class").glob(pattern)):
            raw = read(path)
            if raw.isdecimal() and len(raw) <= 9:
                label = path.with_name(path.name.replace("_input", "_label"))
                if path.name == "temp":
                    label = path.parent / "type"
                print(path, read(label), int(raw) / scale, unit)
                found = True
        if not found:
            print(pattern, "unavailable")


def change(action, root, directory):
    dmi = root / "class/dmi/id"
    if (read(dmi / "product_name"), read(dmi / "board_name")) != ("OptiPlex 5070", "0YJMC0"):
        raise ValueError("unexpected model or board")
    directory.mkdir(mode=0o700, exist_ok=True)
    fd = os.open(directory, os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        saved = directory / "previous"
        attrs = root / ATTR
        fan = attrs / FAN
        current = read(fan)
        options = read(fan.parent / "possible_values").strip(";").split(";")
        if current not in VALUES or set(options) != VALUES:
            raise ValueError("missing or unexpected FanCtrlOvrd attributes")
        try:
            previous = saved.read_text().strip()
        except FileNotFoundError:
            if action == "revert":
                print("No saved change")
                return
            previous = current
            with saved.open("x") as stream:
                stream.write(previous + "\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.fsync(fd)
        if previous not in VALUES:
            raise ValueError("invalid saved state")
        target = "Enabled" if action == "apply" else previous
        # An unchanged read with a pending write may hide a staged override.
        if current != target or (action == "revert" and read(attrs / "pending_reboot") != "0"):
            fan.write_text(target + "\n")
            if read(fan) != target:
                raise ValueError("unconfirmed BIOS write, saved state retained. Check after reboot")
        if action == "revert":
            saved.unlink()
            os.fsync(fd)
        print("FanCtrlOvrd", target, "pending_reboot", read(attrs / "pending_reboot"))
    finally:
        os.close(fd)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("status", "apply", "revert"))
    action = parser.parse_args().action
    try:
        if action == "status":
            status(Path("/sys"))
        else:
            change(action, Path("/sys"), Path("/var/lib/gangleri-cooling"))
    except (OSError, ValueError) as error:
        sys.exit(str(error))

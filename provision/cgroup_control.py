"""Enable the memory cgroup controller on one Pi worker at its next boot, undo that, or report it.

Fixed operations: status, memory-on, memory-off. No caller-supplied paths or commands. maintenance.yml
streams this file to root. The only file changed is the firmware's kernel command line, by two words:
Raspberry Pi OS boots with the memory controller disabled, and K3s documents `cgroup_memory=1
cgroup_enable=memory` as what turns it on. Nothing changes until the board reboots (./fleet maintain
BOARD reboot, then release). Not yet proven on a Pi 4 with Trixie: read status after the reboot.
"""
import json
import os
from pathlib import Path
import sys

CMDLINE = "boot/firmware/cmdline.txt"
WORDS = ("cgroup_memory=1", "cgroup_enable=memory")


class Refused(Exception):
    """Nothing was changed."""


def text(root, name):
    try:
        return (root / name).read_text()
    except OSError:
        return ""


def words(root):
    """The one line of the command line file, as words. Anything else is refused."""
    try:
        raw = (root / CMDLINE).read_bytes().decode("ascii")
    except (OSError, UnicodeDecodeError):
        raw = ""
    line = raw.removesuffix("\n")
    if not line.strip() or not line.isprintable():      # isprintable refuses a newline, a CR and a tab.
        raise Refused("unsupported kernel command line file: not one line of ASCII")
    found = line.split(" ")
    if "" in found or not any(word.startswith("root=") for word in found):
        raise Refused("unsupported kernel command line file: no root= or repeated spaces")
    return found


def status(root):
    try:
        configured = set(WORDS) <= set(words(root))
    except Refused:
        configured = None
    return dict(active="memory" in text(root, "sys/fs/cgroup/cgroup.controllers").split(),
                configured=configured, running=set(WORDS) <= set(text(root, "proc/cmdline").split()))


def write(root, found):
    """Replace the file in one rename and flush it: a board that loses power mid-write must still boot."""
    path = root / CMDLINE
    temp = path.with_name("cmdline.greybeard-new")
    end = b"\n" if path.read_bytes().endswith(b"\n") else b""      # memory-off gives back the same bytes.
    with temp.open("wb") as out:
        out.write(" ".join(found).encode("ascii") + end)
        out.flush()
        os.fsync(out.fileno())
    os.replace(temp, path)
    folder = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(folder)
    finally:
        os.close(folder)
    os.sync()       # FAT: fsync leaves the renamed entry's new start cluster dirty for up to 30 s. This writes it.


def change(root, on):
    found = words(root)
    if any(word.startswith("cgroup_disable=") for word in found):
        raise Refused("the command line file itself disables a controller: review it by hand")
    if on and len(set(WORDS) & set(found)) == 1:
        raise Refused("the file already holds one of the two words: memory-off could not give it back")
    after = [word for word in found if word not in WORDS] + (list(WORDS) if on else [])
    if after == found:
        return dict(status(root), changed=False, reboot_needed=status(root)["active"] != on)
    write(root, after)
    if words(root) != after:
        raise RuntimeError("the command line file does not read back as written")
    return dict(status(root), changed=True, reboot_needed=True)


def main(operation, root=Path("/")):
    if operation == "status":
        return status(root)
    if operation not in ("memory-on", "memory-off") or os.geteuid() != 0:
        raise SystemExit("CGROUP-FAILED: unknown operation or not root")
    try:
        return change(root, operation == "memory-on")
    except Refused as error:
        raise SystemExit("CGROUP-REFUSED: %s" % error)
    except (RuntimeError, OSError) as error:
        raise SystemExit("CGROUP-FAILED: %s" % str(error)[:200])


if __name__ == "__main__":
    print(json.dumps(main(sys.argv[1])))

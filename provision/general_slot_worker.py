"""Board slots for the general runner (canary): several one-CPU tasks of one request on one Pi at once.

Streamed by general_slots.yml after the reviewed worker, which arrives as text in BASE (power_window.py
and general_worker.py, unchanged) and is loaded here without running its main(). A task is checked, bounded,
run and packed by that code; this file only decides where it runs and whether the board has room:

  - a task holds the board lock shared and its own slot lock exclusive, so a task of the one-task worker
    (which takes the board lock exclusive) and a slot task never share a board, and no slot runs two;
  - slot K runs on the K-th CPU the worker may use, in its own folder beside the request's shared bundle
    (a hard link, so the bundle is in RAM once), and leaves receipt-K.zip;
  - reserve admits a task only when the memory available now, less what the board's other slot tasks may
    still grow by, clears the task's own floor (min_available_mib). A neighbour's growth is its cost
    (peak_ram_mib + scratch_mib + the unpacked bundle, from the controller) less what it holds now: the
    resident memory of its task and the files in its folder. A slot reserved but not yet running holds
    nothing and is owed its whole cost;
  - the slots file may state a smaller resident size than the manifest declares (measured_peak_mib), and
    the controller then also sends expect_mib, the cost by that figure. The floor is then cleared by what
    the neighbours are expected to grow by. Where that asks for less than their declared growth, a second
    rule keeps the declared figures in force: the memory available, less every neighbour's growth to its
    declared cost, this task's own declared cost and the shared bundle if it is not in RAM yet, must not
    fall below zero. A board admitted this way can reach the 128 MiB stop if every task grows to its
    declared size, but the declared figures alone do not use it up;
  - a reserve that turns the task away exits with the reason (REFUSED), which general_slots.yml names in
    the wave's log.

Nothing here enforces a task's memory: as in general_worker.py, the limit is a sampled resident size and
the board has no memory cgroup. One task that overruns between two samples can take its neighbours with
it, and every task on the board stops when 128 MiB or less is available.
"""
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time

if "BASE" in globals():     # general_slots.yml: the reviewed worker as text, loaded under its own name.
    import types
    base = types.ModuleType("general_worker")
    exec(compile(BASE, "general_worker.py", "exec"), base.__dict__)     # noqa: F821
else:                       # Offline, beside it on the controller.
    import general_worker as base

MAX_SLOTS = 4               # A Pi 4 has four cores; general_job.MAX_SLOTS (a test keeps them equal).
STATE = "greybeard-slots"   # Under /run/user/UID: K.lock and K.json for slot K.
RESERVE_SECONDS = 900       # A reservation whose task never started is owed nothing after this.
# Why reserve turned a task away, as its exit status. general_slots.yml has the same names.
REFUSED = {3: "memory", 4: "health", 5: "slot in use", 6: "board in use"}


def refuse(why):
    sys.exit(next(code for code, name in REFUSED.items() if name == why))


def cached(path):
    """Bytes of RAM the request's shared bundle holds, to credit against the floor as general_worker.held
    does. Only that file: a neighbour's folder is the neighbour's cost, not this task's cache."""
    try:
        info = (path / "bundle.zip").lstat()
    except FileNotFoundError:
        return 0
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
        return 0
    kind = subprocess.check_output(["findmnt", "-no", "FSTYPE", "-T", str(path)], text=True)
    return info.st_blocks * 512 if kind.strip() == "tmpfs" else 0


def task_rss(pid):
    """KiB resident in the task a worker started: the worker's children, as general_worker.rss counts them."""
    total = 0
    try:
        for thread in (Path("/proc") / str(pid) / "task").iterdir():
            try:
                total += sum(base.rss(int(child)) for child in (thread / "children").read_text().split())
            except (FileNotFoundError, ProcessLookupError):
                pass
    except (FileNotFoundError, ProcessLookupError):
        pass
    return total


def files_kib(home):
    """KiB of files a neighbour's task holds in its folder: its unpacked bundle and scratch, as its cost counts
    them. Not its link to the shared bundle, which is no part of that cost. The task is alive, so a file or a
    folder may go while it is read: what is gone holds nothing."""
    total = 0
    for root, _, files in os.walk(home):
        for name in files:
            if name == "bundle.zip" and Path(root) == home:
                continue
            try:
                info = os.lstat(os.path.join(root, name))
            except OSError:
                continue
            if stat.S_ISREG(info.st_mode):
                total += info.st_size
    return total // 1024


def running(folder, index):
    """True while a worker holds slot index's lock."""
    try:
        with (folder / ("%d.lock" % index)).open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    return False


def neighbours(folder, mine, now):
    """(slots in use besides mine, KiB they are expected to grow by, KiB they may grow by at their
    declared cost). The two differ only for a task sent with expect_mib."""
    count = owed = most = 0
    for index in range(MAX_SLOTS):
        if index == mine:
            continue
        try:
            rec = json.loads((folder / ("%d.json" % index)).read_bytes())
            cost, pid, home = int(rec["cost_kib"]), rec["pid"], rec["folder"]
            expect = min(cost, int(rec.get("expect_kib", cost)))
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if running(folder, index):
            held = 0
            if type(pid) is int and type(home) is str and Path(home).is_dir():
                held = task_rss(pid) + files_kib(Path(home))
        elif pid is None and now - rec.get("utc", 0) < RESERVE_SECONDS:
            held = 0        # Reserved: its bundle is being staged and its task starts next.
        else:
            continue        # Ended, or a reservation that was never used.
        count += 1
        owed += max(0, expect - held)
        most += max(0, cost - held)
    return count, owed, most


def request_folder(token):
    try:
        return base.slot(token, False)
    except FileExistsError:     # Another slot's reserve made it between the look and the mkdir.
        return base.slot(token, False)


def run(path, home, index, spec, row):
    """One task in slot index, by the reviewed worker's execute() and pack(). True when it failed."""
    cpus = sorted(os.sched_getaffinity(0))
    base.check(index < len(cpus), "No CPU for the slot")
    os.sched_setaffinity(0, {cpus[index]})      # execute() pins to the lowest CPU it may use: this one.
    receipt = path / ("receipt-%d.zip" % index)
    receipt.unlink(missing_ok=True)             # One an earlier task left unfetched is not this task's.
    if home.exists():
        shutil.rmtree(home)
    home.mkdir(mode=0o700)
    try:
        os.link(path / "bundle.zip", home / "bundle.zip")
        with tempfile.TemporaryDirectory(dir=home) as tmp:
            work = Path(tmp)
            try:
                base.execute(work, spec, row)
            except Exception as error:
                row.update(failure=type(error).__name__, reason=str(error)[:250])
            base.pack(work, row, spec["limits"]["output_mib"] * base.MIB)
        os.replace(home / "receipt.zip", receipt)
    finally:
        shutil.rmtree(home, ignore_errors=True)
    return "failure" in row


def main():
    os.umask(0o077)
    action, token, name, boot, digest, raw = sys.argv[1:]
    check = base.check
    check(os.getuid() != 0 and base.platform.machine() == "aarch64" and base.platform.node() == name,
          "Worker identity")
    check(action in ("reserve", "run"), "Action")
    top = base.RUN / str(os.getuid())
    with (top / "greybeard-batch.lock").open("a") as guard:
        try:
            fcntl.flock(guard, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:     # A task of the one-task worker holds the board.
            if action != "reserve":
                raise
            refuse("board in use")
        check(Path("/proc/sys/kernel/random/boot_id").read_text().strip() == boot, "Boot changed")
        check(re.fullmatch("[a-f0-9]{64}", digest), "Assignment")
        spec = json.loads(raw)
        check(spec["name"] == name and spec["boot"] == boot and set(base.KEYS) <= set(spec["limits"]), "Assignment")
        place, limits = spec["slot"], spec["limits"]
        index, cost = place["index"], place["cost_mib"]
        expect, bundle = place.get("expect_mib", cost), place["bundle_mib"]
        check(type(index) is int and 0 <= index < MAX_SLOTS and type(cost) is int
              and cost >= limits["peak_ram_mib"] + limits["scratch_mib"]
              and type(expect) is int and 0 < expect <= cost and type(bundle) is int and bundle >= 0, "Slot")
        folder = top / STATE
        folder.mkdir(mode=0o700, exist_ok=True)
        note = folder / ("%d.json" % index)
        with (folder / ("%d.lock" % index)).open("a") as mine:
            try:
                fcntl.flock(mine, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                if action != "reserve":
                    raise
                refuse("slot in use")
            path = request_folder(token)
            home = path / ("slot-%d" % index)
            record = dict(token=token, cost_kib=cost * 1024, expect_kib=expect * 1024, folder=str(home),
                          utc=time.time(), pid=None)
            if action == "reserve":
                # One reservation at a time, from the reading to the note: two waves may reserve at once, and
                # neither may be admitted into memory the other is about to be owed.
                with (folder / "reserve.lock").open("a") as turn:
                    fcntl.flock(turn, fcntl.LOCK_EX)
                    point = base.health()
                    count, owed, most = neighbours(folder, index, time.time())
                    shared = cached(path) // 1024
                    credited = point["available"] + shared
                    if not base.healthy(point, spec.get("tolerate_power")):
                        refuse("health")
                    # The credit is for the floor, which counts the bundle. The second rule is about what is
                    # really left, so there the bundle is no credit, and is still to come when it is not staged.
                    left = point["available"] - max(0, bundle * 1024 - shared) - most - cost * 1024
                    if credited - owed < limits["min_available_mib"] * 1024 or (most > owed and left < 0):
                        refuse("memory")
                    note.write_text(json.dumps(record))
                print(path)
                return
            check((path / "bundle.zip").is_file(), "Unstaged")
            count = neighbours(folder, index, record["utc"])[0]
            note.write_text(json.dumps(dict(record, pid=os.getpid())))
            row = dict(name=name, boot=boot, task=spec["task"], key=spec["key"], argv=spec["argv"], bundle=digest,
                       arch=base.platform.machine(), python=base.platform.python_version(),
                       kernel=base.platform.release(), samples=[], tolerate_power=bool(spec.get("tolerate_power")),
                       slot=dict(index=index, neighbours=count))
            try:
                failed = run(path, home, index, spec, row)
            finally:
                note.unlink(missing_ok=True)
        if failed:
            sys.exit(2)


if __name__ == "__main__":
    main()

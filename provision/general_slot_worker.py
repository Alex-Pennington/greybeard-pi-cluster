"""Board slots for the general runner: several one-CPU tasks of one request on one Pi at once.

Streamed by general_slots.yml after the reviewed worker, which arrives as text in BASE (power_window.py
and general_worker.py, unchanged) and is loaded here without running its main(). A task is checked, bounded,
run and packed by that code; this file only decides where it runs and whether the board has room:

  - a task holds the board lock shared and its own slot lock exclusive, so a task of the one-task worker
    (which takes the board lock exclusive) and a slot task never share a board, and no slot runs two;
  - slot K runs on the K-th CPU the worker may use, in its own folder beside the request's shared bundle
    (a hard link, so the bundle is in RAM once), and leaves receipt-K.zip;
  - the first task on a board is judged as the one-task worker judges it: by its floor (min_available_mib);
  - one more task has to leave RESERVE MiB of the memory available now, after its own cost, the shared bundle
    if it is not staged yet, OVERHEAD for its worker, and what the board's other tasks may still grow by. A
    neighbour's growth is its cost less what it holds now: the resident memory of its task and the files in
    its folder. A slot reserved but not yet running is owed its whole cost;
  - a task's cost is expect_mib when the controller has it measured (measured.py) and cost_mib, by the
    declared limits, when not. A neighbour that already holds more than was expected is owed its declared
    cost: its figure was wrong;
  - a board whose firmware shows any power or heat flag of this boot, or that is at SHARE_TEMP or above, takes
    no second task, and neither does one with a task that must be alone;
  - a measured task that grows past stop_mib while others are on its board is stopped, so that a wrong figure
    costs that task a new start and not its neighbours their memory;
  - any task that fails on a shared board is marked crowded: its neighbours may have cost it memory, time or
    room for files. The controller counts no attempt and gives the task a board of its own, where a fault of
    its own counts;
  - a reserve that turns the task away exits with the reason (REFUSED), which general_slots.yml names in
    the wave's log.

The board has no memory cgroup. As in general_worker.py a limit is a resident size sampled every 150 ms, so
a task that grows by more than the reserve between two samples can still take its neighbours with it, and
every task on the board stops when 128 MiB or less is available.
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
REFUSED = {3: "memory", 4: "health", 5: "slot in use", 6: "board in use", 7: "full"}
RESERVE = 192               # MiB a shared board keeps free: the 128 at which every task stops, and 64.
OVERHEAD = 24               # MiB of a task's worker and session, beside the task (four measured 2026-12-26).
SHARE_TEMP = 70000          # Millidegrees at which a board takes no second task; every task stops at 75000.
CLEAN = "throttled=0x0"     # No under-voltage, throttling or heat limit, now or earlier in this boot.
LOOK = 5                    # Seconds between two looks at the neighbours and at the task's own files.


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
    """(slots in use besides mine, KiB they may still grow by, True if one of them must be alone)."""
    count, owed, alone = 0, 0, False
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
            if held > expect:
                expect = cost
            owed += max(0, expect - held)
        elif pid is None and now - rec.get("utc", 0) < RESERVE_SECONDS:
            owed += expect + OVERHEAD * 1024    # Reserved: its bundle is being staged and its task starts next.
        else:
            continue        # Ended, or a reservation that was never used.
        count += 1
        alone = alone or bool(rec.get("alone"))
    return count, owed, alone


def beside(folder, mine):
    """True while another slot's worker is alive. By its note and not its lock: to try a lock is to hold it for
    a moment, and that slot's own worker may want it just then."""
    for index in range(MAX_SLOTS):
        if index == mine:
            continue
        try:
            pid = json.loads((folder / ("%d.json" % index)).read_bytes())["pid"]
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if type(pid) is int and (Path("/proc") / str(pid)).exists():
            return True
    return False


def take(lock):
    """The slot's lock, exclusive. A reserve that looks at this slot holds it for a moment (running), so a
    refusal counts only when it lasts."""
    for left in range(20, -1, -1):
        try:
            return fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            if not left:
                raise
            time.sleep(.05)


def request_folder(token):
    try:
        return base.slot(token, False)
    except FileExistsError:     # Another slot's reserve made it between the look and the mkdir.
        return base.slot(token, False)


class Watch:
    """In place of the reviewed worker's rss() while a task runs: the same figure, and beside it the files the
    task holds, whether others were on the board, and the stop for a task past its measured size."""

    def __init__(self, folder, index, home, stop_mib, shared):
        self.folder, self.index, self.home, self.shared = folder, index, home, shared
        self.stop = None if stop_mib is None else stop_mib * 1024
        self.files, self.next, self.real = 0, 0.0, base.rss

    def look(self):
        self.files = max(self.files, files_kib(self.home))
        self.shared = self.shared or beside(self.folder, self.index)

    def rss(self, pid):
        kib = self.real(pid)
        if time.monotonic() >= self.next:
            self.look()
            self.next = time.monotonic() + LOOK
        if self.stop is not None and kib > self.stop and beside(self.folder, self.index):
            self.shared = True
            raise ValueError("Past its measured memory on a shared board")
        return kib


def run(path, home, index, spec, row, folder, shared):
    """One task in slot index, by the reviewed worker's execute() and pack(). True when it failed."""
    cpus = sorted(os.sched_getaffinity(0))
    base.check(index < len(cpus), "No CPU for the slot")
    os.sched_setaffinity(0, {cpus[index]})      # execute() pins to the lowest CPU it may use: this one.
    receipt = path / ("receipt-%d.zip" % index)
    receipt.unlink(missing_ok=True)             # One an earlier task left unfetched is not this task's.
    if home.exists():
        shutil.rmtree(home)
    home.mkdir(mode=0o700)
    watch = Watch(folder, index, home, spec["slot"].get("stop_mib"), shared)
    try:
        os.link(path / "bundle.zip", home / "bundle.zip")
        with tempfile.TemporaryDirectory(dir=home) as tmp:
            work = Path(tmp)
            base.rss = watch.rss
            try:
                base.execute(work, spec, row)
            except Exception as error:
                row.update(failure=type(error).__name__, reason=str(error)[:250])
            finally:
                base.rss = watch.real
            watch.look()
            row["slot"].update(files_kib=watch.files)
            if watch.shared and "failure" in row:
                row["slot"]["crowded"] = True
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
        expect, bundle, stop = place.get("expect_mib", cost), place["bundle_mib"], place.get("stop_mib")
        check(type(index) is int and 0 <= index < MAX_SLOTS and type(cost) is int
              and cost >= limits["peak_ram_mib"] + limits["scratch_mib"]
              and type(expect) is int and 0 < expect <= cost and type(bundle) is int and bundle >= 0
              and (stop is None or type(stop) is int and 0 < stop <= limits["peak_ram_mib"]), "Slot")
        folder = top / STATE
        folder.mkdir(mode=0o700, exist_ok=True)
        note = folder / ("%d.json" % index)
        with (folder / ("%d.lock" % index)).open("a") as mine:
            try:
                take(mine)
            except BlockingIOError:
                if action != "reserve":
                    raise
                refuse("slot in use")
            path = request_folder(token)
            home = path / ("slot-%d" % index)
            record = dict(token=token, cost_kib=cost * 1024, expect_kib=expect * 1024, folder=str(home),
                          utc=time.time(), pid=None, alone=bool(place.get("alone")))
            if action == "reserve":
                # One reservation at a time, from the reading to the note: two waves may reserve at once, and
                # neither may be admitted into memory the other is about to be owed.
                with (folder / "reserve.lock").open("a") as turn:
                    fcntl.flock(turn, fcntl.LOCK_EX)
                    point = base.health()
                    count, owed, alone = neighbours(folder, index, time.time())
                    if not base.healthy(point, spec.get("tolerate_power")):
                        refuse("full" if count else "health")
                    shared = cached(path) // 1024
                    if not count:
                        if point["available"] + shared < limits["min_available_mib"] * 1024:
                            refuse("memory")
                    elif (alone or record["alone"] or point["flags"] != CLEAN or point["temp"] >= SHARE_TEMP
                          or point["available"] - max(0, bundle * 1024 - shared) - owed
                          < (expect + OVERHEAD + RESERVE) * 1024):
                        refuse("full")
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
                failed = run(path, home, index, spec, row, folder, count > 0)
            finally:
                note.unlink(missing_ok=True)
        if failed:
            sys.exit(2)


if __name__ == "__main__":
    main()

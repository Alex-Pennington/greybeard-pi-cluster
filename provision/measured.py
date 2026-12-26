"""What one task of a Pi workload takes in memory, from the receipts the controller already holds.

A board in the general runner holds several tasks at once (general_flow.py, general_slot_worker.py). How many
is decided from one figure per task, in this order:

  - the task's own receipts, from any earlier request of the same job file and bundle: the largest it took,
    with SAME's margin. A task is one pinned build with one seed, so it takes the same again but for the
    spread of its allocator (up to 29 MiB in 15 passes of modem-110-short, 2026-12-26);
  - the receipts of GROUP_MIN other tasks of its group: the largest of them, with GROUP's margin. In 47,000
    receipts of 14 workloads, 3 tasks would have passed that figure (2026-12-26);
  - otherwise the limits its job file declares.

A figure is two parts. `peak` is resident memory (rss_kib, sampled every 150 ms). `files` is what the task
keeps in its folder, which is RAM on a Pi: the unpacked bundle, scratch and results. The slot worker records
it (slot.files_kib). For an older receipt it is the unpacked bundle and what the board's free memory fell by
beyond that and the resident peak, at most the declared scratch: other work on the board can take 100 MiB
and more for a moment, and that is not the task's.

The largest figures of ended requests are kept in POOL/measured/PIN.json, so each folder is read once. The
file is a cache: remove it and it is made again.
"""
import json
import zipfile
import zlib

import general_job as job
import inventory

SAME = (1.10, 16)       # factor and MiB on top of what this very task took before
GROUP = (1.25, 16)      # the same on the largest of its group
GROUP_MIN = 40          # distinct tasks of a group measured before they speak for the others
ENDED = ("completed", "interrupted", "failed")


def taken(row, unpacked, scratch):
    """(resident KiB, KiB of files) one receipt shows, or None when it does not say."""
    rss = row.get("rss_kib")
    if type(rss) is not int or rss <= 0:
        return None
    files = (row.get("slot") or {}).get("files_kib")
    if type(files) is not int or files < 0:
        free = [s["available"] for s in row.get("samples", ()) if type(s.get("available")) is int]
        extra = free[0] - min(free) - rss - unpacked * 1024 if free else scratch * 1024
        files = min(max(0, extra), scratch * 1024)
    return rss, max(files, unpacked * 1024)


def receipts(root):
    """(task key, metrics) of every accepted receipt in one request folder that can be read."""
    for file in sorted((root / "accepted").glob("*.zip")):
        try:
            with zipfile.ZipFile(file) as z:
                yield file.stem, json.loads(z.read("metrics.json"))
        except (OSError, ValueError, KeyError, RuntimeError, zipfile.BadZipFile, zlib.error):
            continue


def earlier(name, pin, bundle, root):
    """(folder, status, worker digest) of every other request of this very build, oldest first. "clean": it
    completed with no failed task and no receipt carried in from another request."""
    folder = job.POOL / "requests"
    for path in sorted(folder.glob("*/job")) if folder.is_dir() else ():
        try:
            row = job.read(path)
            if row.get("runner") != "general" or row.get("workload") != name:
                continue
            for attempt in sorted((job.POOL / "jobs").glob(path.parent.name + "-*")):
                if attempt.name == root.name or not (attempt / "context").is_file():
                    continue
                context = job.read(attempt / "context")
                if (context.get("manifest"), context.get("bundle")) == (pin, bundle):
                    carried = job.read(attempt / "carried")["tasks"] if (attempt / "carried").is_file() else {}
                    done = row.get("status") == "completed" and not row.get("failed_tasks") and not carried
                    yield attempt, "clean" if done else row.get("status"), context.get("worker")
        except (OSError, ValueError, KeyError, AttributeError, TypeError):
            continue        # One unreadable request says nothing; the others still do.


class Memory:
    """The figures of one request's tasks. proven: this build has completed before, with no failed task,
    under the worker code this request runs."""

    def __init__(self, name, pin, spec, root, unpacked, worker=None):
        self.spec, self.unpacked = spec, unpacked
        self.group = {job.key(t["id"]): t["group"] for t in spec["tasks"]}
        self.scratch = spec["resources"]["scratch_mib"]
        self.tasks, self.groups, self.proven = {}, {}, False
        try:
            self.load(name, pin, spec["bundle"]["sha256"], root, worker)
        except Exception as error:      # noqa: BLE001  without a figure the declared limits hold
            print("Measured memory not read", root.name, type(error).__name__, str(error)[:200], flush=True)

    def add(self, key, row):
        found = taken(row, self.unpacked, self.scratch)
        if found is not None and key in self.group:
            self.note(key, found)

    def note(self, key, found):
        """Keep the larger of each part, for the task and for its group."""
        new = key not in self.tasks
        old = self.tasks.get(key, (0, 0))
        self.tasks[key] = (max(old[0], found[0]), max(old[1], found[1]))
        count, peak, files = self.groups.get(self.group[key], (0, 0, 0))
        self.groups[self.group[key]] = (count + new, max(peak, found[0]), max(files, found[1]))

    def load(self, name, pin, bundle, root, worker):
        cache = job.POOL / "measured" / (pin + ".json")
        try:
            held = job.read(cache)
            read = set(held["read"])
            for key, (peak, files) in held["tasks"].items():
                if key in self.group:
                    self.note(key, (int(peak), int(files)))
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            read = set()
        before = len(read)
        for folder, status, code in earlier(name, pin, bundle, root):
            if status == "clean" and worker is not None and code == worker:
                self.proven = True
            if folder.name in read or status not in ENDED + ("clean",):
                continue
            for key, row in receipts(folder):
                self.add(key, row)
            read.add(folder.name)
        if len(read) != before:
            cache.parent.mkdir(mode=0o700, exist_ok=True)
            inventory.atomic(cache, json.dumps(dict(read=sorted(read), tasks=self.tasks), sort_keys=True))
        for key, row in receipts(root):     # This request's own: not in the file, it goes on.
            self.add(key, row)

    def figure(self, task):
        """(resident MiB, MiB of files) to expect of this task, margins included, or None: not measured."""
        key, (factor, more) = job.key(task["id"]), SAME
        found = self.tasks.get(key)
        if found is None:
            factor, more = GROUP
            count, *found = self.groups.get(task["group"], (0, 0, 0))
            if count < GROUP_MIN:
                return None
        limits = job.task_limits(self.spec, task)
        beyond = max(0, found[1] - self.unpacked * 1024)    # The unpacked bundle itself does not vary.
        return (min(int(found[0] * factor / 1024) + 1 + more, limits["peak_ram_mib"]),
                self.unpacked + min(-(-int(beyond * factor) // 1024) + 1, limits["scratch_mib"]))

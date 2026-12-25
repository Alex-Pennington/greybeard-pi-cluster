"""Stop, stow and resume for general-runner requests.

A general request that ends without completing keeps its verified receipts where they are. Its
attempt folder gets a "stowed" index naming each receipt its own waves accepted, under its
workload, manifest pin, bundle hash and receipt architecture. Nothing is deleted.

A later primary request for the same workload, manifest pin, bundle hash, worker code and
architecture credits
those receipts before its first wave, only after re-checking each one under the code running now:
the receipt shape and metrics, the arch and class, and the project verifier again through the
verify sandbox. Only receipts that pass count. The smoke task is never carried: it runs fresh on
its boards, and the request completes only after it qualifies the current build. A soak pass never
credits, and a primary never credits from a soak pass.

A runner that dispatches while crediting (x86 continuous dispatch, the Pi flow) does not wait for it:
the tasks that had a stowed receipt when crediting began are its candidates, listed in root/credit, and
none of them is planned until its receipt is judged (awaiting). Every other task runs meanwhile. A
candidate whose receipts are all refused runs after all. Such a runner credits through beside(): the
slices run in a thread of their own, so a free board or slot never waits for one (2026-12-23).

The index is a convenience for the operator. Crediting never trusts it: every candidate is derived
again from the origin's own wave plans and hard links, then verified again.
"""
import contextlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import threading
import time
import weakref
import zipfile

from inventory import POOL, atomic
import general_job

REQUEST = re.compile(r"\d{19}-[a-f0-9]{12}")
WAVE = re.compile(r"wave-[0-9]{4}")
BOARD = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
# Failures that judged the evidence itself. Every other stop (a changed build, the restart limit, an
# operator stop, a timeout, an Ansible or audit fault, low storage, a whole failed wave) still credits,
# because each receipt is verified again before it counts.
REFUSED = frozenset({general_job.InvalidEvidence.__name__})     # Not Unplaceable: that is about the hosts, not the receipts.
# A request that ended without completing: "interrupted" since 2026-12-21, "failed" in older records.
STOPPED = ("interrupted", "failed")
MACHINE = general_job.MACHINE  # job file architecture -> receipt platform.machine(), one source
BUDGET = 240.0  # Seconds of re-verification per manager call; the request yields and continues after.
SLICE = 10.0    # The same, for a runner that dispatches between slices: units are not looked at meanwhile.
SOURCES = {}    # str(attempt folder) -> its sources() while crediting is unfinished: one read, not one a slice.
RETRY = 2.0     # Seconds before a slice that raised is started again (beside); its error is raised meanwhile.
CHECKS = (ValueError, OSError, KeyError, TypeError, StopIteration, zipfile.BadZipFile,
          subprocess.SubprocessError)  # As reconcile_wave: VerifierUnreachable is not among them.
# Failures that judged no evidence: a task's own time limit, or no receipt at all (a play that timed out).
UNJUDGED = frozenset({general_job.TimedOut.__name__, FileNotFoundError.__name__})


def read(path):
    return json.loads(Path(path).read_bytes())


def request(identifier):
    if type(identifier) is not str or not REQUEST.fullmatch(identifier):
        raise ValueError("Invalid request ID")
    return POOL / "requests" / identifier


def machine(spec):
    """The receipt architecture a manifest may credit: its target's platform.machine()."""
    return MACHINE[general_job.arch(spec)]


def own_receipts(root):
    """{task key: [wave, board]} for receipts this attempt folder's own waves accepted.

    A receipt counts only when the accepted file is the same inode as the wave's receipt from the
    board the wave plan assigned that task. Receipts carried in from another request are not
    listed here: they are found again under the request that produced them.
    """
    out = {}
    for plan in sorted(root.glob("wave-*/plan")):
        wave = plan.parent
        if not WAVE.fullmatch(wave.name) or wave.is_symlink():
            continue
        for board, row in read(plan)["assignments"].items():
            task = row.get("key")
            if not (type(task) is str and re.fullmatch(r"[0-9a-f]{32}", task) and BOARD.fullmatch(board)):
                continue
            receipt, accepted = wave / (board + ".zip"), root / "accepted" / (task + ".zip")
            if task in out or not (receipt.is_file() and accepted.is_file()):
                continue
            if receipt.is_symlink() or accepted.is_symlink() or not os.path.samefile(receipt, accepted):
                continue
            out[task] = [wave.name, board]
    return out


def receipt_arch(file):
    with zipfile.ZipFile(file) as z:
        return json.loads(z.read("metrics.json")).get("arch")


def index(job, root):
    """The stowed-work index of one attempt folder. Built from the ledger alone, no approved spec."""
    context = read(root / "context")
    tasks = own_receipts(root)
    arches = set()
    for wave, board in tasks.values():
        try:
            arches.add(receipt_arch(root / wave / (board + ".zip")))
        except CHECKS:
            arches.add(None)
    return dict(request=job["id"], folder=root.name, workload=context["workload"],
                manifest=context["manifest"], bundle=context["bundle"], worker=context.get("worker"),
                arch=arches.pop() if len(arches) == 1 else None if not arches else "mixed",
                failure=job.get("failure"), tasks=tasks)


def attempts(job):
    """The attempt numbers of a request, bounded like the controller's own restart limit."""
    count = job.get("attempts")
    if type(count) is not int:
        return range(0)
    return range(1, min(count, general_job.ATTEMPTS) + 1)


def stow(job):
    """Index a general primary that ended without completing. Returns the stowed receipt count.

    Called on every terminal failure path. Never moves or deletes a receipt.
    """
    if job.get("runner") != "general" or job.get("soak") or (job.get("status") not in STOPPED and not partial(job)):
        return 0
    count = 0
    for attempt in attempts(job):
        root = POOL / "jobs" / (job["id"] + "-" + str(attempt))
        if not (root / "context").is_file():
            continue
        record = dict(index(job, root), utc=time.time())
        atomic(root / "stowed", json.dumps(record, sort_keys=True))
        count += len(record["tasks"])
    return count


def partial(job):
    """A request that completed with failed tasks (general_job.exhausted): its accepted receipts stay
    creditable, like a stopped request's, so a resubmission runs only the tasks that failed."""
    return job.get("status") == "completed" and type(job.get("failed_tasks")) is int and job["failed_tasks"] > 0


def eligible(job, current, name):
    """A failed general primary of the same workload whose failure did not judge its evidence invalid, or a
    primary that completed with failed tasks."""
    return (job.get("id") != current and job.get("runner") == "general" and job.get("workload") == name
            and not job.get("soak") and ((job.get("status") in STOPPED and type(job.get("failure")) is str
                                          and job["failure"] not in REFUSED) or partial(job)))


def sources(current, name, manifest, bundle, arch, worker):
    """Earlier attempt folders that may hold stowed work for this pin, oldest request first.

    Never another manifest pin, bundle, worker code or architecture, never a soak pass, never a
    completed request and never one whose failure was invalid evidence. An origin that cannot be
    read is skipped and logged: one malformed ledger never blocks a new request.
    """
    out = []
    folder = POOL / "requests"
    names = sorted(p.name for p in folder.glob("*") if REQUEST.fullmatch(p.name)) if folder.is_dir() else []
    for identifier in names:
        try:
            job = read(folder / identifier / "job")
            if not isinstance(job, dict) or job.get("id") != identifier or not eligible(job, current, name):
                continue
            for attempt in attempts(job):
                root = POOL / "jobs" / (identifier + "-" + str(attempt))
                if root.is_symlink() or not (root / "context").is_file():
                    continue
                record = index(job, root)
                if (record["workload"], record["manifest"], record["bundle"]) != (name, manifest, bundle):
                    continue
                if record["worker"] is None or record["worker"] != worker:
                    continue  # Receipts from other worker code, or from before the digest was recorded.
                if not record["tasks"] or record["arch"] != arch:
                    continue  # Nothing stowed, or receipts from another machine (or a mix): never crossed.
                out.append((identifier, root, record["tasks"]))
        except Exception as exc:  # A malformed origin is skipped, never fatal to the new request.
            print("Stow skipped origin", identifier, type(exc).__name__, file=sys.stderr, flush=True)
            continue
    return out


def failures(found, spec):
    """Sorted IDs of the tasks with a judged failure in found, the sources() of a request.

    A source with nothing stowed never passed its smoke task, so it judged no other task: leaving it out
    loses none. The smoke task qualifies the build and is never listed. A wave that cannot be read lists
    nothing, and the others still count.
    """
    x86 = general_job.arch(spec) == general_job.X86
    lane = general_job.x86_class(lane=True) if x86 else None
    out = set()
    for identifier, origin, _ in found:
        for plan in sorted(origin.glob("wave-*/plan")):
            try:
                # On x86 a failure on a host the source dropped as unsuited says nothing about the task.
                judged = (lane.judged([plan.parent], lane.without_unsuited(lane.unsuited_hosts(origin))) if x86
                          else general_job.judged([plan.parent]))
                out.update({task for task, why in judged if why is not None and why[0] not in UNJUDGED})
            except Exception as exc:  # As in sources: a malformed origin is never fatal to the new request.
                print("Stow skipped failures", identifier, plan.parent.name, type(exc).__name__,
                      file=sys.stderr, flush=True)
    return sorted(out & {t["id"] for t in spec["tasks"]} - {spec["smoke"]["task"]})


def known(root):
    """The tasks that had already failed when this attempt began (credit). Their failures say nothing new
    about the build. Empty for a soak pass, which takes nothing from earlier requests."""
    path = root / "known"
    return frozenset(read(path)) if path.is_file() else frozenset()


class CarriedConflict(RuntimeError):
    """The new request already holds a different receipt for a task. Stops the request for review."""


def link_verified(fd, target):
    """Hard-link the open inode itself: linkat(/proc/self/fd, "N", ..., AT_SYMLINK_FOLLOW).

    os.link calls link(2), which does not follow the /proc link, unless a dir_fd is given.
    """
    proc = os.open("/proc/self/fd", os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.link(str(fd), target, src_dir_fd=proc, follow_symlinks=True)
    except FileExistsError:
        pass  # Compared by the caller: the same inode is a repeat, another is a conflict.
    finally:
        os.close(proc)


def recheck(origin, where, task, spec, bundle, arch, tolerated=frozenset(), link_to=None):
    """Re-verify one stowed receipt under the current code. Returns (True, None) or (False, reason).

    The accepted file is opened once. Those bytes are verified, and with link_to that same inode is
    linked into the new request and compared again after linking, so a file swapped in between is
    never credited. VerifierUnreachable and CarriedConflict propagate.
    """
    wave, board = where
    fd = None
    try:
        require = general_job.require
        require(WAVE.fullmatch(wave) and BOARD.fullmatch(board), "Stowed receipt path")
        folder = origin / wave
        row = read(folder / "plan")["assignments"][board]
        task_key = general_job.key(task["id"])
        require(row["key"] == task_key and row["task"] == task["id"], "Stowed receipt names another task")
        receipt, accepted = folder / (board + ".zip"), origin / "accepted" / (task_key + ".zip")
        fd = os.open(accepted, os.O_RDONLY | os.O_NOFOLLOW)
        held, made = os.fstat(fd), os.stat(receipt, follow_symlinks=False)
        require(stat.S_ISREG(held.st_mode) and stat.S_ISREG(made.st_mode)
                and (held.st_dev, held.st_ino) == (made.st_dev, made.st_ino),
                "Stowed receipt is not the accepted one")
        # Power tolerance is today's decision for that board, not the one the origin's plan made.
        spec_row = general_job.assignment(board, task, spec, dict(boot=row["boot"]), board in tolerated)
        out = general_job.verify(Path("/proc/self/fd/%d" % fd), spec_row, spec, bundle)
        require(out["arch"] == arch, "Receipt architecture differs from the manifest")
        if link_to is not None:
            link_verified(fd, link_to)
            now = os.stat(link_to, follow_symlinks=False)
            if (now.st_dev, now.st_ino) != (held.st_dev, held.st_ino):
                raise CarriedConflict("The new request holds another receipt for a carried task")
    except CHECKS as exc:
        return False, [type(exc).__name__, str(exc)[:140]]
    finally:
        if fd is not None:
            os.close(fd)
    return True, None


def credited(root):
    """{task key: origin request} carried into this attempt folder, empty when none."""
    path = root / "carried"
    return read(path)["tasks"] if path.is_file() else {}


_RECORDS = weakref.WeakValueDictionary()   # str(attempt folder) -> its lock, kept only while someone uses it
_RECORDING = threading.Lock()               # guards _RECORDS


def recording(root):
    """The lock of one attempt folder's `carried` and `progress`. A crediting slice (credit, in its own
    thread) and the lane's thread both read, merge and write these files: each holds this lock from its read
    to its write, or the later write would drop what the other had just added. Held for file reads and writes
    only. It is always the last lock taken: no code that holds it takes or waits for another."""
    with _RECORDING:
        return _RECORDS.setdefault(str(root), threading.Lock())


def ledger(root):
    """root/credit: the candidates and the verdicts reached so far, empty before crediting began."""
    path = root / "credit"
    return read(path) if path.is_file() else {}


def awaiting(root):
    """Task keys with a stowed receipt that is not judged yet. Such a task is neither planned nor
    linked from anywhere else until it is."""
    record = ledger(root)
    return set(record.get("candidates", ())) - set(record.get("decided", ()))


def rejected(root):
    """{task key: {(device, inode)}} of the receipt files refused for this attempt. A refused file is
    never linked into it by another route."""
    return {k: {tuple(i) for i in v.get("bad", ())} for k, v in ledger(root).get("decided", {}).items()}


def credit(job, root, clock=time.monotonic, tolerated=frozenset(), budget=None, pause=None):
    """Carry stowed receipts into a new primary. True when crediting is done.

    False means the time budget (BUDGET unless given) ran out, or pause() returned True before a receipt:
    the next call goes on. Each task's
    verdict is kept in root/credit, so no receipt is verified twice. The candidates are fixed at the
    first call: a receipt that arrives later is judged by the controller that collects it.
    """
    record = ledger(root)
    if (root / "carried").is_file() and not awaiting(root):
        return True
    name = job["workload"]
    spec, pin = general_job.approved(name)
    bundle_sha = spec["bundle"]["sha256"]
    bundle = general_job.bundle_path(name, spec)
    general_job.require(general_job.digest(bundle) == bundle_sha, "Staged bundle changed")
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    (root / "accepted").mkdir(exist_ok=True)
    total = len(spec["tasks"])
    if "candidates" not in record and any(root.glob("wave-*/plan")):
        # This attempt dispatched before it had a credit record: never mix carried work into it.
        atomic(root / "carried", json.dumps(dict(tasks={}, sources=[], refused={}, fresh_only=True)))
        return True
    general_job.preflight()  # An unreachable verifier stops the request before any receipt is judged.
    arch = machine(spec)
    smoke = general_job.key(spec["smoke"]["task"])
    decided = record.get("decided", {})
    found = SOURCES.get(str(root))
    if found is None:
        found = SOURCES[str(root)] = sources(job["id"], name, pin, bundle_sha, arch,
                                             general_job.request_worker(name, spec))
    keys = {general_job.key(t["id"]): t for t in spec["tasks"]}
    candidates = record.get("candidates")
    if candidates is None:      # The smoke task always runs fresh.
        candidates = [k for k in keys if k != smoke and (k in decided or any(k in tasks for _, _, tasks in found))]
        # Fixed here, before the first dispatch: hundreds of waves are read once, and a restart that resumes
        # this attempt has the same set. Before the candidates, whose presence says this step is done.
        atomic(root / "known", json.dumps(failures(found, spec)))
        # Publish the pending set before any link or partial carried file can survive a crash.
        atomic(root / "credit", json.dumps(dict(candidates=candidates, decided=decided)))
    deadline = clock() + (BUDGET if budget is None else budget)

    def save(finished):
        with recording(root):       # The lane's thread writes carried (x86_lane.inherit) and progress too.
            held = read(root / "carried") if (root / "carried").is_file() else {}
            carried = dict(held.get("tasks", {}), **{k: v["from"] for k, v in decided.items() if v["from"]})
            # The receipts first: a kill between the two writes re-verifies, never loses one.
            atomic(root / "carried", json.dumps(dict(
                tasks=carried, sources=sorted(set(carried.values())),
                considered=sorted({identifier for identifier, _, _ in found}),
                refused={k: v["refused"] for k, v in decided.items() if v["refused"]}), sort_keys=True))
            atomic(root / "credit", json.dumps(dict(candidates=candidates, decided=decided)))
            progress = read(root / "progress") if (root / "progress").is_file() else dict(wave=0, assigned=0)
            # "crediting" is for a request that is only re-checking: with work out it reads as running.
            atomic(root / "progress", json.dumps(dict(
                progress, completed=sum(1 for _ in (root / "accepted").glob("*.zip")), total=total,
                carried=len(carried), crediting=not finished and not progress.get("assigned"))))
        if finished:
            SOURCES.pop(str(root), None)

    for task_key in candidates:
        if task_key in decided:
            continue
        if clock() > deadline or (pause is not None and pause()):
            save(False)
            return False
        task = keys[task_key]
        verdict = dict(refused=[])
        for identifier, origin, tasks in found:
            if task_key not in tasks:
                continue
            ok, why = recheck(origin, tasks[task_key], task, spec, bundle, arch, tolerated,
                              link_to=root / "accepted" / (task_key + ".zip"))
            if not ok:
                verdict["refused"].append([identifier, why])
                with contextlib.suppress(OSError):
                    seen = os.stat(origin / "accepted" / (task_key + ".zip"), follow_symlinks=False)
                    verdict.setdefault("bad", []).append([seen.st_dev, seen.st_ino])
                continue
            verdict["from"] = identifier
            break
        verdict.setdefault("from", None)
        decided[task_key] = verdict
    save(True)
    return True


BESIDE = {}                     # str(attempt folder) -> its Slices, while it credits beside dispatch
_BESIDE = threading.Lock()      # guards BESIDE
_ONE = threading.Lock()         # One slice at a time in this process, whatever the lane: one crediting verifier.
_LANDED = threading.Condition()
_LANDING = [0]                  # Runners judging receipts that landed just now (landing()).


@contextlib.contextmanager
def landing():
    """Around a runner's own judging of receipts that landed. Landing comes before crediting, always: no
    crediting receipt is started while one is under way, in either lane."""
    with _LANDED:
        _LANDING[0] += 1
    try:
        yield
    finally:
        with _LANDED:
            _LANDING[0] -= 1
            _LANDED.notify_all()


class Slices:
    """One request's crediting beside its dispatch. Each slice is one credit() call with budget SLICE, in a
    thread that ends with it, so nothing outlives a slice unless the runner looks again. The runner never
    waits for a slice: it reads the verdicts from root/credit and root/carried, which credit() writes in the
    same crash-safe order as before."""

    def __init__(self, job, root, tolerated, still):
        self.job, self.root, self.tolerated, self.still = job, root, tolerated, still
        self.halt = threading.Event()
        self.thread = self.error = self.raised = self.wake = None
        self.failed_at, self.done = 0.0, False

    def stopped(self):
        return self.halt.is_set() or not self.still()

    def pause(self):
        """Before each receipt: wait while a runner lands receipts. True ends the slice now (halt, a stop)."""
        with _LANDED:
            while _LANDING[0] and not self.stopped():
                _LANDED.wait(.5)
        return self.stopped()

    def run(self):
        try:
            while not _ONE.acquire(timeout=.5):
                if self.stopped():
                    return
            try:
                if not self.stopped():
                    self.done = credit(self.job, self.root, tolerated=self.tolerated(), budget=SLICE,
                                       pause=self.pause)
            finally:
                _ONE.release()
        except BaseException as error:      # noqa: BLE001  raised to the runner by its next beside()
            self.error = error
        finally:
            if self.wake is not None:
                self.wake()


def beside(job, root, tolerated=frozenset, wake=None, still=lambda: True, clock=time.monotonic):
    """Credit stowed receipts beside dispatch. True when crediting is done; False while it goes on.

    The first call in a process runs credit() itself with no time for receipts: the candidates are fixed,
    and `known` written, before the runner reads awaiting(). Every later call starts the next slice in its
    own thread when the last one has ended, and returns at once. tolerated: called for each slice (today's
    marks). wake: called when a slice ends. still: False ends a slice before its next receipt (a stop).

    The error a slice raised (VerifierUnreachable, CarriedConflict, any other) is raised by every call until
    a slice ends without one, and the slice is tried again RETRY seconds on: the runner handles it as when
    credit() raised in its own thread, a fault that persists included."""
    with _BESIDE:
        slot = BESIDE.get(str(root))
    if slot is None:
        if credit(job, root, tolerated=tolerated(), budget=0):
            return True
        # Extracted here, once: a slice and a landing that both found it missing would race to rename it.
        spec, _ = general_job.approved(job["workload"])
        general_job.staged_bundle(str(general_job.bundle_path(job["workload"], spec)), spec["bundle"]["sha256"])
        with _BESIDE:
            slot = BESIDE.setdefault(str(root), Slices(job, root, tolerated, still))
    slot.wake = wake
    if slot.thread is not None and not slot.thread.is_alive():
        slot.thread.join()
        slot.thread = None
        if slot.done:
            with _BESIDE:
                if BESIDE.get(str(root)) is slot:
                    del BESIDE[str(root)]
            return True
        slot.raised, slot.error = slot.error, None
        if slot.raised is not None:
            slot.failed_at = clock()
    if slot.thread is None and not slot.stopped() and (slot.raised is None or clock() - slot.failed_at >= RETRY):
        slot.thread = threading.Thread(target=slot.run, name="credit-" + root.name, daemon=True)
        slot.thread.start()
    if slot.raised is not None:
        raise slot.raised
    return False


def halt(root):
    """End the crediting beside this attempt folder and wait for it: at most the receipt being judged. No
    thread or verifier of it runs after this returns. A later beside() resumes from the ledger."""
    with _BESIDE:
        slot = BESIDE.pop(str(root), None)
    if slot is None:
        return
    slot.halt.set()
    with _LANDED:
        _LANDED.notify_all()
    if slot.thread is not None:
        slot.thread.join()


def summary(root, tasks):
    """The result fields of a resumed request: carried, carried_from and fresh."""
    carried = credited(root)
    return dict(carried=len(carried), carried_from=sorted(set(carried.values())), fresh=tasks - len(carried))


def request_stop(identifier):
    """Operator stop: the manager ends the request at its next wave boundary and stows its receipts."""
    folder = request(identifier)
    job = read(folder / "job")
    general_job.require(job.get("id") == identifier, "Request identity changed")
    general_job.require(job.get("runner") == "general", "Only general-runner requests can be stopped")
    general_job.require(job["status"] not in ("completed", "failed", "interrupted"), "Request already finished")
    if not (folder / "stop").is_file():
        atomic(folder / "stop", json.dumps(dict(utc=time.time())))
    return dict(id=identifier, stop_requested=True, status=job["status"])


def stop_requested(identifier):
    return (request(identifier) / "stop").is_file()

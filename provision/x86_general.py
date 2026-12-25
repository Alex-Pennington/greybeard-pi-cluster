"""The general runner on x86 slots: the controller side of the PR #19 bundle interface.

general_job.py loads this module only for a manifest whose target is x86_64 (general_job.x86_class),
so the Pi path never imports it. It supplies:

- the canonical bundle manifest (relative path, mode and SHA-256 per file, sorted, canonical JSON)
  computed from the staged, registry-pinned ZIP, and its SHA-256, which the slot argv carries;
- the controller's verified extraction under local/controller/x86/bundles/, which the x86 role
  copies to the slot account's staging directory as untrusted storage (x86.play, x86_role.yml);
- a Route for general_job.submit: the ready slots, the live audit and the gated dispatch.

An x86 manifest's tasks go only to x86 slots and never fall back to a Pi. Every slot runs behind
the x86 gate (x86.remote with a token), the launcher's self-check and its Landlock ruleset.

Memory decides how many tasks share a host. Each task declares its peak_ram_mib (its own or the
manifest's). A host takes tasks while the sum of their declared peaks fits min(its memory budget,
its live free memory less the host floor); its slot names, HOST.0 to HOST.(max_tasks-1), bound the
count. Hosts are filled in order of most free budget first. Each task's unit is sized to its own
limits (x86.confinement), and a task whose timeout exceeds x86.ATTACHED_MAX_SECONDS runs detached
(Route.long): the gate releases the launcher and the controller's session ends, the receipt lands
in a file on the host and the controller polls with short sessions.
"""
import concurrent.futures
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import tempfile
import time
import zipfile

import general_job
import x86
import x86_book
import x86_hosts

# The files an x86 general request's pin reads besides general_job.CODE: this route, the x86
# dispatch and records, the launcher, the gate and the slot-side task runner.
PIN_FILES = ("x86_general.py", "x86.py", "x86_hosts.py", "x86_slot.py", "x86_gate.py", "x86_task.py",
             "x86_book.py", "x86_lane.py")
# The code an x86 slot runs to produce a receipt, for stow.py's worker digest: the launcher it streams,
# the gate, the task runner, and x86.py with the confinement and the limits a slot honours. A change
# to any of them leaves earlier x86 receipts uncredited.
WORKER_FILES = ("x86_slot.py", "x86_gate.py", "x86_task.py", "x86_hosts.py", "x86.py")
PART = re.compile(r"[A-Za-z0-9_+-][A-Za-z0-9._+-]{0,159}")   # x86_slot.PART
EXECUTABLE, DATA = 0o500, 0o400
FILE_MAX, TOTAL_MAX, FILES_MAX = 128 << 20, 512 << 20, 20000   # x86_slot's bundle bounds.
DISK_RESERVE_MIB = 10240      # Free scratch space the host keeps whatever the tasks declare.
LOCK_WAIT = 300              # Seconds a wave waits for the x86 lock before it yields.
SLOT = re.compile(r"(x86-[a-z0-9-]+)\.(\d+)")
SCRATCH_EXCEEDED = 73        # x86_slot.SCRATCH_EXCEEDED: the launcher killed a run over its disk limit.


def canonical(data):
    """x86_slot.canonical(): sorted keys, no spaces, ASCII."""
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()


def path_ok(path):
    return type(path) is str and 0 < len(path) <= 160 and all(PART.fullmatch(p) for p in path.split("/"))


def manifest(archive, binaries):
    """(raw canonical manifest, its SHA-256, {path: bytes}) for a pinned ZIP. Pinned binaries are
    0500, every other file 0400. Refuses what the launcher would refuse."""
    blobs = {}
    with zipfile.ZipFile(archive) as z:
        infos = z.infolist()
        general_job.require(0 < len(infos) <= FILES_MAX, "Bundle file count")
        for info in infos:
            general_job.require(not info.is_dir() and path_ok(info.filename)
                                and info.filename not in blobs, "Bundle path " + info.filename)
            general_job.require(info.file_size <= FILE_MAX, "Bundle file oversize " + info.filename)
            blobs[info.filename] = z.read(info)
    general_job.require(sum(map(len, blobs.values())) <= TOTAL_MAX, "Bundle oversize")
    general_job.require(set(binaries) <= set(blobs), "Pinned binary missing from the bundle")
    names = set(blobs)
    for path in names:
        parts = path.split("/")
        general_job.require(not any("/".join(parts[:i]) in names for i in range(1, len(parts))),
                            "Bundle file inside another file " + path)
    files = [dict(path=p, mode=EXECUTABLE if p in binaries else DATA,
                  sha256=hashlib.sha256(blobs[p]).hexdigest()) for p in sorted(blobs)]
    raw = canonical(dict(files=files))
    return raw, hashlib.sha256(raw).hexdigest(), blobs


_DIGESTS = {}       # (path, stat identity, pins) -> the manifest digest: the lane builds a route every step


def stat_key(path):
    info = Path(path).stat()
    return (str(path), info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def bundle_digest(name, spec):
    """The manifest SHA-256 of a registered x86 workload's staged ZIP. The ZIP is hashed again only when
    its file changed (inode, size, mtime or ctime), not at every step of the lane."""
    path = general_job.bundle_path(name, spec)
    key = stat_key(path) + (spec["bundle"]["sha256"], json.dumps(spec["build"]["binaries"], sort_keys=True))
    if key not in _DIGESTS:
        general_job.require(general_job.digest(path) == spec["bundle"]["sha256"], "Staged bundle changed")
        _DIGESTS.clear()
        _DIGESTS[key] = manifest(path, spec["build"]["binaries"])[1]
    return _DIGESTS[key]


def write_whole(path, data):
    """A file that is whole or absent: written beside it, flushed to disk, then renamed into place."""
    part = Path(str(path) + ".part")
    with open(part, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(part, path)


def folder():
    return x86.base() / "bundles"


def extract(name):
    """Write a registered x86 workload's verified files to the controller's bundle folder, which
    the x86 role copies to every host. Idempotent. Returns the manifest SHA-256."""
    spec, _ = general_job.approved(name)
    general_job.require(general_job.arch(spec) == general_job.X86, "Not an x86 workload")
    path = general_job.bundle_path(name, spec)
    general_job.require(general_job.digest(path) == spec["bundle"]["sha256"], "Staged bundle changed")
    raw, digest, blobs = manifest(path, spec["build"]["binaries"])
    base = folder()
    base.mkdir(mode=0o700, parents=True, exist_ok=True)
    dest, record = base / digest, base / (digest + ".json")
    if not dest.is_dir():
        tmp = Path(tempfile.mkdtemp(prefix=".x-", dir=base))
        for rel, blob in blobs.items():
            target = tmp / rel
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            target.write_bytes(blob)
            target.chmod(0o600)
        os.rename(tmp, dest)
    for entry in json.loads(raw)["files"]:
        general_job.require(general_job.digest(dest / entry["path"]) == entry["sha256"],
                            "Controller bundle copy changed")
    if not record.is_file() or record.read_bytes() != raw:
        x86.atomic(record, raw.decode())
    return digest


def staged():
    """[{sha, dir, manifest, zip, zip_sha, binaries}] for every registered x86 workload whose ZIP is
    staged here. The role uploads each ZIP and manifest to a host that lacks a current stage and
    unpacks it there (x86_stage.py), checking it against the same manifest and the binary pins; dir
    is the controller's verified copy of the same files. A workload whose ZIP is not staged is left
    out."""
    out = []
    for name in sorted(general_job.REGISTRY):
        try:
            spec, _ = general_job.approved(name)
            if general_job.arch(spec) != general_job.X86:
                continue
            digest = extract(name)
        except (OSError, ValueError, KeyError, zipfile.BadZipFile):
            continue
        out.append(dict(sha=digest, dir=str(folder() / digest), manifest=str(folder() / (digest + ".json")),
                        zip=str(general_job.bundle_path(name, spec)), zip_sha=spec["bundle"]["sha256"],
                        binaries=json.dumps(spec["build"]["binaries"], sort_keys=True, separators=(",", ":"))))
    return out


def unit_name(folder_path, worker):
    tag = hashlib.sha256(str(folder_path).encode()).hexdigest()[:12]
    host, index = SLOT.fullmatch(worker).groups()
    return f"greybeard-x86-slot-g{tag}-{host[4:]}-{index}-{secrets.token_hex(3)}"


def bundle_argv(unit, gate, digest, slots, assignment, conf=x86.CONFINEMENT):
    """One confined bundle slot. The launcher, the code hash, the bundle manifest hash and the
    assignment all travel in the argv, which the gate compares exactly. conf is the unit's
    properties: x86.confinement(assignment limits)."""
    return [*x86.UNIT, "--unit=" + unit, *("-p" + p for p in conf),
            "--", x86.interpreter(conf), "-I", "-B", "-c", x86.launcher(), "bundle", unit, gate,
            x86.code_hash(), digest, str(slots), json.dumps(assignment, sort_keys=True, separators=(",", ":"))]


def wait_lock(stack, wait=LOCK_WAIT, sleep=time.sleep):
    deadline = time.monotonic() + wait
    while True:
        try:
            stack.enter_context(x86.exclusive())
            return True
        except BlockingIOError:
            if time.monotonic() >= deadline:
                return False
            sleep(5)


class Lost(OSError):
    """A detached slot the controller gave up on without stopping it (contact was lost or it
    vanished): RuntimeMaxSec and the grace bound the unit."""


KNOWN_STATUS = (0, 2, 70, x86.REFUSED, x86.GATED, SCRATCH_EXCEEDED, x86.RELAY_FAILED, 255)


def offer(status, rec, row):
    """(memory budget in MiB, takes a loopback task) of an enabled host, for whether it could ever hold a
    task. A host whose last probe did not answer ("offline": a cable, a restart) has no readings: its record
    speaks for it, and a budget the record does not set is unknown, so any task may fit."""
    if status != "offline":
        return x86.effective(rec, row)[0], bool(x86.loopback_ready(rec, row))
    budget = rec.get("mem_budget_mib")
    if budget is None:
        budget = 0 if rec.get("controller") else x86_hosts.BUDGET_MAX_MIB
    return budget, bool(rec.get("loopback"))


class Route:
    """general_job.submit's view of the x86 class for one request: ready slots, a live audit
    under the x86 lock, and dispatch through the gate. Slots are named HOST.INDEX for INDEX below
    the host's cap; the host's launcher claims whichever slot lock is free."""

    def __init__(self, name, spec, run=None, probe=None, wait=LOCK_WAIT, sleep=time.sleep,
                 clock=time.monotonic):
        import contextlib
        self.name, self.spec = name, spec
        self.digest = bundle_digest(name, spec)
        self.run = run or x86.remote
        self.probe = probe or x86.probe
        self.wait = wait
        self.sleep, self.clock = sleep, clock
        self.stack = contextlib.ExitStack()
        self.hosts = {}
        # Each task's declared limits, by task ID: what packing and the units are sized from.
        self.limits = {t["id"]: general_job.task_limits(spec, t) for t in spec["tasks"]}
        # Each task's network ("loopback" or "none"): a loopback task routes only to a loopback host.
        self.networks = {t["id"]: general_job.network(spec, t) for t in spec["tasks"]}
        self.info = {}      # host -> dict(budget, tasks, free, loopback), from the last ready() or audit().

    def close(self):
        x86_book.unreserve()        # The wave is over: its declared peaks no longer count as running.
        self.stack.close()

    def staged_on(self, name):
        receipt = x86.read(x86.base() / "managed" / (name + ".json"))
        return self.digest in receipt.get("bundles", ())

    def staged_anywhere(self):
        """True when some enabled host's role receipt lists this bundle. Without one no slot can
        ever become ready for it, and the request would wait forever."""
        return any(self.staged_on(rec["name"]) for rec in x86_hosts.enabled())

    @staticmethod
    def free(rec, row):
        """(memory budget, task cap, free budget, free disk) in MiB and tasks: the record's or
        derived values, the budget capped by the host's live free memory less the host floor and
        less every live memory booking on the host (x86_book: an agent job's promise counts like a
        running task's declared peak), and the scratch filesystem's free space less its reserve
        (the larger of 10 GiB and a tenth of the filesystem)."""
        budget, tasks = x86.effective(rec, row)
        total = int(row["scratch_total_kib"]) >> 10
        disk = max(0, (int(row["scratch_kib"]) >> 10) - max(DISK_RESERVE_MIB, total // 10))
        return (budget, tasks, max(0, x86_book.limit(budget, row) - x86_book.booked(rec["name"])), disk)

    def fits(self):
        """Fail the request when a task's peak_ram_mib is above the memory budget of every enabled
        host that has this bundle. Nothing could ever run it, so it never waits. A host that does not
        answer counts by its record (offer): the request waits for it. Returns why, None when every task
        fits a host that answers."""
        top, top_loop, seen, seen_loop, silent, why = 0, 0, 0, 0, [], None
        for name, (status, rec, row, _) in sorted(x86.state().items()):
            if rec["enabled"] and self.staged_on(name):
                budget, loop = offer(status, rec, row)
                top, top_loop = max(top, budget), max(top_loop, budget if loop else 0)
                if status == "offline":
                    silent.append(name)
                else:
                    seen, seen_loop = max(seen, budget), max(seen_loop, budget if loop else 0)
        for task in self.spec["tasks"]:
            peak = self.limits[task["id"]]["peak_ram_mib"]
            loop = getattr(self, "networks", {}).get(task["id"]) == "loopback"
            if why is None and (seen_loop if loop else seen) < peak <= (top_loop if loop else top):
                why = "task %s (%d MiB%s) fits no x86 host that answers; waiting for %s" % (
                    task["id"], peak, ", loopback" if loop else "", ", ".join(silent))
            if loop:
                if peak > top_loop:
                    raise general_job.Unplaceable(
                        "Task %s needs a loopback network and declares peak_ram_mib %d; no enabled "
                        "x86 host with the loopback capability has that budget (the largest is %d MiB; "
                        "./fleet x86 set NAME --loopback)" % (task["id"], peak, top_loop))
                continue
            if peak > top:
                raise general_job.Unplaceable(
                    "Task %s declares peak_ram_mib %d, above the memory budget of every enabled "
                    "x86 host (the largest is %d MiB; ./fleet x86 set NAME --mem-budget MIB)" % (task["id"], peak, top))
        return why

    def ready(self):
        """{slot: facts} for every slot of a ready host whose role receipt lists this bundle. A
        host offers max_tasks slots; its memory budget, not the slot count, limits what they hold."""
        out, self.info = {}, {}
        for name, (status, rec, row, _) in sorted(x86.state().items()):
            if status != "ready" or not self.staged_on(name):
                continue
            budget, tasks, free, disk = self.free(rec, row)
            self.info[name] = dict(budget=budget, tasks=tasks, free=free, disk=disk,
                                   loopback=x86.loopback_ready(rec, row))
            for index in range(tasks):
                out[f"{name}.{index}"] = dict(boot=row["boot"], available=row["available"])
        return out

    def order(self, workers):
        """The slots with the most free budget first (host name breaks a tie), then by index."""
        def rank(worker):
            host, index = SLOT.fullmatch(worker).groups()
            return -self.info[host]["free"], host, int(index)
        return sorted(workers, key=rank)

    @staticmethod
    def ramp(done, available):
        """Wave size after the smoke: every admitted slot. The smoke has already qualified the build
        in a real slot, and an x86 task may run for hours, so a 1, 4, 16 ramp by task count would
        leave the hosts idle behind its first long tasks. Admission (admit) still bounds each host
        by memory and disk."""
        return available

    def rank(self, task):
        """Longest timeout first, so a wave's tasks finish together (the sort is stable)."""
        return -self.limits[task]["timeout_seconds"]

    def admit(self, worker, task, chosen):
        """A task starts on a host only if the declared peak_ram_mib of the tasks already chosen
        for it plus this one fits its free budget."""
        host = SLOT.fullmatch(worker)[1]
        if getattr(self, "networks", {}).get(task) == "loopback" and not self.info[host].get("loopback"):
            return False        # A loopback task never routes to a host without the capability.
        mine = [self.limits[t] for w, t in chosen.items() if SLOT.fullmatch(w)[1] == host] + [self.limits[task]]
        return (sum(l["peak_ram_mib"] for l in mine) <= self.info[host]["free"]
                and sum(l["scratch_mib"] + l["output_mib"] for l in mine) <= self.info[host]["disk"])

    def audit(self, workers, tasks=None):
        """Take the x86 lock and re-probe each chosen host live. ({}, admitted slots). With the
        planned tasks ({slot: task}), a host is admitted only if their declared peaks still fit
        its budget against the memory it has free now."""
        if not wait_lock(self.stack, self.wait):
            return {}, set()
        members, release, now = x86.state(), x86.read(x86.base() / "release"), time.time()
        admitted = set()
        for host in sorted({SLOT.fullmatch(w)[1] for w in workers}):
            status, rec, before, _ = members.get(host, ("missing", None, {}, {}))
            if status != "ready" or not self.staged_on(host):
                continue
            mine = [w for w in workers if SLOT.fullmatch(w)[1] == host]
            try:
                row = self.probe(rec)
                receipt = x86.read(x86.base() / "managed" / (host + ".json"))
                ok = x86.passing(x86.checks(rec, row, receipt, release, now)) and row["boot"] == before["boot"]
                budget, count, free, disk = self.free(rec, row)
                need = sum(self.limits[tasks[w]]["peak_ram_mib"] for w in mine) if tasks else 0
                space = sum(self.limits[tasks[w]]["scratch_mib"] + self.limits[tasks[w]]["output_mib"]
                            for w in mine) if tasks else 0
                ok = ok and need <= free and space <= disk and len(mine) <= count
                # The wave's declared peaks become a running reservation in one step with a last read of
                # the bookings (x86_book.reserve): a booking made meanwhile is seen here or sees these.
                ok = ok and (not need or x86_book.reserve(host, need, x86_book.limit(budget, row)))
            except (OSError, ValueError, KeyError, TypeError):
                ok = False
            if not ok:
                x86_book.unreserve(host)
            if ok:
                fresh = dict(rec, mem_budget_mib=budget, max_tasks=count)
                if not x86.loopback_ready(rec, row):
                    fresh.pop("loopback", None)      # A stale helper: no loopback task starts here.
                self.hosts[host] = (fresh, row)
                admitted |= set(mine)
        return {}, admitted

    def long(self, rec, unit, argv, token, conf, limits, limit, record=None):
        """One detached slot (limits' timeout_seconds above x86.ATTACHED_MAX_SECONDS). The first
        session carries the gate, releases the launcher and ends. Short sessions then poll until
        the launcher's exit status is published, fetch the receipt and remove the files.
        record, when given, is a callable told the unit started (play stores it in the wave
        folder, for a restarted controller: recover). Returns (rc, receipt bytes) like an
        attached slot; see collect for what is lost."""
        began = self.clock()
        rc, out = self.run(rec, argv, timeout=x86.DETACH_START, token=token, conf=conf,
                           detach=(unit, limit + 1))
        if rc != 0 or out.strip() != json.dumps(dict(detached=unit)).encode():
            return rc, out      # Refused, gated or failed before it detached: classify as attached.
        if record:
            record()
        return self.collect(rec, unit, limits, began)

    def collect(self, rec, unit, limits, began):
        """Poll a detached slot started at clock() time began, fetch its receipt and remove the
        files on the host. Returns (rc, receipt bytes). Raises Lost (the unit is left to
        RuntimeMaxSec: contact may be what failed) when polls have failed for x86.contact_budget()
        seconds in a row, or the unit has been inactive with no result for x86.GONE_SECONDS in a
        row; OSError when it is still running x86.DETACH_GRACE s past its RuntimeMaxSec or the
        receipt did not arrive whole. A unit systemd killed at RuntimeMaxSec leaves no receipt: it
        is returned as x86.UNIT_TIMEOUT."""
        run, seconds = self.run, limits["timeout_seconds"]
        ends = x86.runtime_margin(seconds)
        deadline = began + seconds + ends + x86.DETACH_GRACE
        pause = x86.LONG_POLL_SECONDS if seconds > general_job.NO_RETRY_SECONDS else x86.POLL_SECONDS
        budget = x86.contact_budget(seconds)
        blind = gone = None
        while True:
            self.sleep(pause)
            try:
                code, reply = x86.long_call(rec, "poll", unit, unit, timeout=40, run=run)
                state = json.loads(reply) if code == 0 else None
                if state is not None:
                    state = dict(rc=state["rc"], size=state["size"], active=state["active"])
                    general_job.require(type(state["rc"]) in (int, type(None)), "Poll status")
            except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
                state = None
            now = self.clock()
            if state is None:
                blind = now if blind is None else blind
                if now - blind >= budget:
                    raise Lost("Lost contact with a detached slot")
            else:
                blind = None
                if state["rc"] is not None:
                    break
                gone = (None if state["active"] else now if gone is None else gone)
                if gone is not None and now - gone >= x86.GONE_SECONDS:
                    raise Lost("A detached slot ended without a result")
            if state is not None and now > deadline:    # Seen running: stop it. Blind: only the contact budget ends it.
                raise OSError("A detached slot outlived its limits")
        data = b""
        if state["size"]:
            code, data = x86.long_call(rec, "fetch", unit, timeout=120, run=run)
            if code != 0 or len(data) != state["size"]:
                raise OSError("Could not fetch a detached receipt whole")
        x86.long_call(rec, "discard", unit, timeout=40, run=run)
        status = state["rc"]
        if (not data and status not in KNOWN_STATUS and self.clock() - began >= seconds + ends - 5):
            status = x86.UNIT_TIMEOUT       # Killed at RuntimeMaxSec: the task's own limit did not stop it.
        return status, data

    def recover(self, folder_path, plan):
        """A restarted controller: for each detached slot a dead run recorded in this wave folder
        and left no receipt, poll its unit and fetch the receipt it published (waiting for it as
        a live run would). A slot that cannot be recovered stays a lost attempt, as before."""
        root = Path(folder_path)
        limit = (self.spec["resources"]["output_mib"] + 1) * general_job.MIB
        hosts = {rec["name"]: rec for rec in x86_hosts.records()}
        for path in sorted(root.glob("*.detached")):
            worker = path.name[:-len(".detached")]
            if (root / (worker + ".zip")).exists():
                continue
            try:
                row = plan[worker]               # A slot this wave did not plan is no business of ours.
                note = json.loads(path.read_bytes())
                rec = hosts[note["host"]]
                began = self.clock() - max(0, time.time() - float(note["started"]))
                rc, out = self.collect(rec, note["unit"], row["limits"], began)
                self.settle(root, worker, rec, note["unit"], rc, out, limit, row)
            except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
                continue

    def settle(self, root, worker, rec, unit, rc, out, limit, row):
        """Classify one slot's end (its status and stdout) and keep its receipt as
        root/WORKER.zip: "receipt", "refused", "scratch", "oversize" or "lost"."""
        if rc == 255:
            x86.stop(self.run, rec, unit)
        if rc in (x86.REFUSED, x86.GATED):
            x86.hold(rec, unit, root, rc, out if rc == x86.GATED else b"")
            return "refused"
        if rc == SCRATCH_EXCEEDED and not out:
            return "scratch"     # No receipt: reconcile counts it as a failed attempt.
        if rc == x86.UNIT_TIMEOUT and not out:
            # systemd's RuntimeMaxSec killed the unit: a timeout like the task's own, which the
            # no-retry rule treats the same. A receipt that says so, for reconcile to judge.
            metrics = {k: row.get(k) for k in ("name", "boot", "task", "key", "argv", "bundle")}
            metrics.update(arch="x86_64", failure="ValueError", reason="Timeout", samples=[])
            import io
            blob = io.BytesIO()
            with zipfile.ZipFile(blob, "w") as z:
                z.writestr("metrics.json", json.dumps(metrics))
            write_whole(root / (worker + ".zip"), blob.getvalue())
            return "receipt"
        if not out:
            return "refused" if rc == 70 else "lost"
        if len(out) > limit:
            return "oversize"
        write_whole(root / (worker + ".zip"), out)
        return "receipt"

    def play(self, folder_path, plan):
        """Run every planned assignment in its own gated slot, at most the host's cap at once.
        A receipt is the slot's stdout and lands as folder/WORKER.zip. A slot that refused before
        running anything (status 70 with no output, a confinement refusal or a gate refusal) is
        listed in folder/slot-refused and costs no attempt; refusals hold the host as for any slot."""
        refused, limit = [], (self.spec["resources"]["output_mib"] + 1) * general_job.MIB
        root = Path(folder_path)

        def one(worker):
            rec, _ = self.hosts[SLOT.fullmatch(worker)[1]]
            if x86.fault_path(rec["name"]).exists():
                return worker, "refused"
            unit = unit_name(root, worker)
            limits = plan[worker]["limits"]
            loop = plan[worker].get("network") == "loopback"
            if loop and not rec.get("loopback"):
                return worker, "refused"     # No capability on this host: nothing started, no attempt.
            try:
                conf = x86.confinement(limits, rec["mem_budget_mib"], loopback=loop)
            except ValueError:
                return worker, "refused"     # Above the host's budget: nothing started, no attempt.
            for again in (False, True):
                token = secrets.token_hex(16)
                argv = bundle_argv(unit, x86.gate_digest(token), self.digest, rec["max_tasks"], plan[worker], conf)
                try:
                    if limits["timeout_seconds"] > x86.ATTACHED_MAX_SECONDS:
                        rc, out = self.long(rec, unit, argv, token, conf, limits, limit,
                                            lambda: x86.atomic(root / (worker + ".detached"), json.dumps(
                                                dict(host=rec["name"], unit=unit, slot=worker, started=time.time()))))
                    else:
                        rc, out = self.run(rec, argv, timeout=x86.SLOT_TIMEOUT, token=token, conf=conf)
                except Lost:
                    return worker, "lost"        # The unit is left to RuntimeMaxSec: contact may be what failed.
                except (OSError, subprocess.SubprocessError):
                    x86.stop(self.run, rec, unit)
                    return worker, "lost"
                if rc == x86.GATED and not again and x86.maps_only(out):
                    unit += "-r"     # One fresh attempt under a new unit (x86.run_slot says why).
                    continue
                break
            return worker, self.settle(root, worker, rec, unit, rc, out, limit, plan[worker])

        workers = sorted(plan)
        with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, len(workers))) as pool:
            outcomes = dict(pool.map(one, workers))
        refused = sorted(w for w, o in outcomes.items() if o == "refused")
        x86.atomic(root / "slot-refused", json.dumps(refused))
        x86.atomic(root / "slot-outcomes", json.dumps(outcomes, sort_keys=True))
        self.close()
        return sorted(w for w, o in outcomes.items() if o == "receipt")


def submit(*args, **kw):
    """One step of an x86 request (x86_lane.submit): spool.consume runs this for an x86_64 workload.
    Loaded here, not at the top, because x86_lane imports this module."""
    import x86_lane
    return x86_lane.submit(*args, **kw)


def drain(folder_name, name):
    """Units an x86 request still has running, serviced without launching (x86_lane.drain)."""
    import x86_lane
    return x86_lane.drain(folder_name, name)


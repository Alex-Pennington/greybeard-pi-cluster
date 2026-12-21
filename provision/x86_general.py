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
import x86_hosts

# The files an x86 general request's pin reads besides general_job.CODE: this route, the x86
# dispatch and records, the launcher, the gate and the slot-side task runner.
PIN_FILES = ("x86_general.py", "x86.py", "x86_hosts.py", "x86_slot.py", "x86_gate.py", "x86_task.py")
# The code an x86 slot runs to produce a receipt, for stow.py's worker digest: the launcher it streams,
# the gate, the task runner, and x86.py with the confinement and the limits a slot honours. A change
# to any of them leaves earlier x86 receipts uncredited.
WORKER_FILES = ("x86_slot.py", "x86_gate.py", "x86_task.py", "x86.py")
PART = re.compile(r"[A-Za-z0-9_+-][A-Za-z0-9._+-]{0,159}")   # x86_slot.PART
EXECUTABLE, DATA = 0o500, 0o400
FILE_MAX, TOTAL_MAX, FILES_MAX = 128 << 20, 512 << 20, 20000   # x86_slot's bundle bounds.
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


def bundle_digest(name, spec):
    """The manifest SHA-256 of a registered x86 workload's staged ZIP."""
    path = general_job.bundle_path(name, spec)
    general_job.require(general_job.digest(path) == spec["bundle"]["sha256"], "Staged bundle changed")
    return manifest(path, spec["build"]["binaries"])[1]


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
    """[{sha, dir, manifest}] for every registered x86 workload whose ZIP is staged here. The role
    copies each to the hosts; a workload whose ZIP is not staged is left out."""
    out = []
    for name in sorted(general_job.REGISTRY):
        try:
            spec, _ = general_job.approved(name)
            if general_job.arch(spec) != general_job.X86:
                continue
            digest = extract(name)
        except (OSError, ValueError, KeyError, zipfile.BadZipFile):
            continue
        out.append(dict(sha=digest, dir=str(folder() / digest), manifest=str(folder() / (digest + ".json"))))
    return out


def unit_name(folder_path, worker):
    tag = hashlib.sha256(str(folder_path).encode()).hexdigest()[:12]
    host, index = SLOT.fullmatch(worker).groups()
    return f"greybeard-x86-slot-g{tag}-{host[4:]}-{index}-{secrets.token_hex(3)}"


def bundle_argv(unit, gate, digest, slots, assignment):
    """One confined bundle slot. The launcher, the code hash, the bundle manifest hash and the
    assignment all travel in the argv, which the gate compares exactly."""
    return [*x86.UNIT, "--unit=" + unit, *("-p" + p for p in x86.CONFINEMENT),
            "--", "/usr/bin/python3", "-I", "-B", "-c", x86.launcher(), "bundle", unit, gate,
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


class Route:
    """general_job.submit's view of the x86 class for one request: ready slots, a live audit
    under the x86 lock, and dispatch through the gate. Slots are named HOST.INDEX for INDEX below
    the host's cap; the host's launcher claims whichever slot lock is free."""

    def __init__(self, name, spec, run=None, probe=None, wait=LOCK_WAIT):
        import contextlib
        self.name, self.spec = name, spec
        self.digest = bundle_digest(name, spec)
        self.run = run or x86.remote
        self.probe = probe or x86.probe
        self.wait = wait
        self.stack = contextlib.ExitStack()
        self.hosts = {}

    def close(self):
        self.stack.close()

    def staged_on(self, name):
        receipt = x86.read(x86.base() / "managed" / (name + ".json"))
        return self.digest in receipt.get("bundles", ())

    def staged_anywhere(self):
        """True when some enabled host's role receipt lists this bundle. Without one no slot can
        ever become ready for it, and the request would wait forever."""
        return any(self.staged_on(rec["name"]) for rec in x86_hosts.enabled())

    def ready(self):
        """{slot: facts} for every slot of a ready host whose role receipt lists this bundle."""
        out = {}
        for name, (status, rec, row, _) in sorted(x86.state().items()):
            if status != "ready" or not self.staged_on(name):
                continue
            for index in range(rec["slots"]):
                out[f"{name}.{index}"] = dict(boot=row["boot"], available=row["available"])
        return out

    def audit(self, workers):
        """Take the x86 lock and re-probe each chosen host live. ({}, admitted slots)."""
        if not wait_lock(self.stack, self.wait):
            return {}, set()
        members, release, now = x86.state(), x86.read(x86.base() / "release"), time.time()
        admitted = set()
        for host in sorted({SLOT.fullmatch(w)[1] for w in workers}):
            status, rec, before, _ = members.get(host, ("missing", None, {}, {}))
            if status != "ready" or not self.staged_on(host):
                continue
            try:
                row = self.probe(rec)
                receipt = x86.read(x86.base() / "managed" / (host + ".json"))
                ok = x86.passing(x86.checks(rec, row, receipt, release, now)) and row["boot"] == before["boot"]
            except (OSError, ValueError, KeyError, TypeError):
                ok = False
            if ok:
                self.hosts[host] = (rec, row)
                admitted |= {w for w in workers if SLOT.fullmatch(w)[1] == host}
        return {}, admitted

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
            token = secrets.token_hex(16)
            argv = bundle_argv(unit, x86.gate_digest(token), self.digest, rec["slots"], plan[worker])
            try:
                rc, out = self.run(rec, argv, timeout=x86.SLOT_TIMEOUT, token=token)
            except (OSError, subprocess.SubprocessError):
                x86.stop(self.run, rec, unit)
                return worker, "lost"
            if rc == 255:
                x86.stop(self.run, rec, unit)
            if rc in (x86.REFUSED, x86.GATED):
                x86.hold(rec, unit, root, rc, out if rc == x86.GATED else b"")
                return worker, "refused"
            if rc == SCRATCH_EXCEEDED and not out:
                return worker, "scratch"     # No receipt: reconcile counts it as a failed attempt.
            if not out:
                return worker, "refused" if rc == 70 else "lost"
            if len(out) > limit:
                return worker, "oversize"
            (root / (worker + ".zip")).write_bytes(out)
            return worker, "receipt"

        workers = sorted(plan)
        with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, len(workers))) as pool:
            outcomes = dict(pool.map(one, workers))
        refused = sorted(w for w, o in outcomes.items() if o == "refused")
        x86.atomic(root / "slot-refused", json.dumps(refused))
        x86.atomic(root / "slot-outcomes", json.dumps(outcomes, sort_keys=True))
        self.close()
        return sorted(w for w, o in outcomes.items() if o == "receipt")

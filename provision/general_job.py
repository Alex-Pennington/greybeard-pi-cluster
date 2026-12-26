"""Reviewed general runner: one named adapter for registered job files.

A job file declares; only this code executes. A workload runs only when its
job.yaml hashes to the pin in registry.json and its staged bundle and binaries hash
to the pins in that job file.
"""
import copy
import collections
import contextlib
import collections.abc
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import zipfile

import yaml

from inventory import POOL, ROOT, atomic
from power_window import power_ok, power_tolerable

HERE = Path(__file__).resolve().parent
WORKLOADS = ROOT / "workloads"
STORE = POOL / "workloads" / "general"
REGISTRY_FILE = HERE / "registry.json"
WRAPPER = Path("/usr/local/libexec/greybeard-verify")
STAGE = Path("/var/lib/greybeard-verify/stage")
CODE = ("general_job.py", "general_worker.py", "general.yml", "verify_sandbox.py", "manage.py",
        "spool.py", "power_window.py", "tolerance.py", "verify.yml", "worker_health.py", "stow.py",
        "general_stop.py", "general_stop.yml", "general_flow.py", "dispatch.cfg",
        "general_slots.yml", "general_slot_worker.py", "measured.py")
# The code a worker runs to produce a receipt: general.yml, the worker it inlines with power_window.py,
# and the health checks. A request records this digest so stow.py credits a receipt only to a request
# whose worker code is the same. A controller-only change leaves it unchanged.
WORKER = ("general.yml", "general_worker.py", "power_window.py", "worker_health.py")
# Board slots (MANAGEMENT.md, "Board slots"): a Pi holds several tasks of a request at once, as many as their
# measured or declared memory allows. Every Pi request runs through general_slots.yml, which sends the worker
# above unchanged and SLOT_FILES after it, and records slot_worker_digest(). The operator's one switch is the
# marker POOL/one-task: while it is there every board takes one task at a time, and a request that starts then
# runs through general.yml and the plain worker. A task runs by the same execute() either way, so the receipts
# of both are credited to each other (worker_digests).
SLOT_FILES = ("general_slots.yml", "general_slot_worker.py")
ONE_TASK = "one-task"
MAX_SLOTS = 4       # general_slot_worker.MAX_SLOTS: a Pi 4 has four cores.
SLOT_OVERHEAD = 24  # general_slot_worker.OVERHEAD: MiB of the worker and its session beside each task.
SLOT_RESERVE = 192  # general_slot_worker.RESERVE: MiB a shared board keeps free.
# Workloads that measure time, registered before a job file could say `alone: true`.
ALONE = frozenset({"cluster/flops-arm64", "mars-suite/receiver-timing-arm64"})
CROWDED = "Crowded"  # judge_receipt's class for a task its board stopped for the sake of the others on it.
NAME = re.compile(r"[a-z0-9][a-z0-9-]*/[a-z0-9][a-z0-9-]*")
HEX40, HEX64 = re.compile(r"[0-9a-f]{40}"), re.compile(r"[0-9a-f]{64}")
TASK = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+/-]{0,159}")
VALUE = re.compile(r"[A-Za-z0-9._+=:,/-]{0,160}")
REL = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._+/-]{0,159}")
PLACE = re.compile(r"\{([^{}]*)\}")
WORKER_VARS = {"task_id", "seed", "group", "attempt_dir", "work_dir"}
VERIFY_VARS = {"task_id", "seed", "group", "attempt_dir", "exit"}
LIMITS = dict(peak_ram_mib=(16, 640), scratch_mib=(1, 1024), timeout_seconds=(1, 3600),
              output_mib=(1, 16), min_available_mib=(128, 900))
TOP = {"schema_version", "project", "job_name", "source", "bundle", "build", "target", "tasks",
       "commands", "smoke", "verifier", "resources", "outputs", "constraints"}
CONSTRAINTS = dict(offline=True, physical_rf=False, privileged_access=False)
MIB = 1 << 20
ATTEMPTS = 3
REFUSALS = 3 * ATTEMPTS  # Board-side refusals per task before the request ends interrupted (BoardRefusals).
# One task that uses up its ATTEMPTS is closed as failed and the rest of the request runs on (Tyr, 2026-12-22,
# after modem-110-full-x86 ended InvalidEvidence with 61 good receipts over one task's own bad_alloc). The
# request then completes with failed tasks, listed in its summary. The systemic stop: when more than
# FAIL_RATIO of the tasks tried have failed and none of the last FAIL_WINDOW judged attempts verified, the
# build is broken and the request ends InvalidEvidence, not creditable. The smoke task never fails alone:
# its exhausted attempts end the request at once, because it qualifies the build.
FAIL_RATIO = 0.25
FAIL_WINDOW = 8
FAIL_WINDOW_MAX = 128   # fail_limit: the longest run of first failures any request may have.
TASK_LOSSES = 3         # Boards a task may be lost with, outside an outage, before it is closed as failed.
OUTAGE_BOARDS = 5       # This many boards unreachable in waves checked within OUTAGE_SECONDS of each
OUTAGE_SECONDS = 600    # other is an outage, not a task's doing: none of those losses counts.
# Target architectures: the job file's name -> the receipt's platform.machine(). An arm64 manifest
# runs only on the Pi boards and an x86_64 manifest only on the confined x86 slots, never both and
# never one in place of the other.
ARM64, X86 = "arm64", "x86_64"
MACHINE = {ARM64: "aarch64", X86: "x86_64"}
# What an x86 manifest may declare, for its top-level resources (the envelope) and for each task's
# own resources. The slot sizes its transient unit from the task (x86.confinement), so these are
# ceilings on a manifest, not a slot constant. peak_ram_mib: the largest memory budget planned for
# an x86 host (Munin, 24 GiB); a task over the budget of every enabled host fails the request at
# submit, and the gate refuses a unit over its host's budget. scratch_mib: a task's work/ lives on
# the host's one filesystem (Munin 115 GiB free, Saga 124 GiB free, measured 2026-12-21), and at most
# max_tasks (6 on Munin) run at once, so 8 GiB each is at most 48 GiB, under half of it.
# timeout_seconds: 12 h.
X86_LIMITS = dict(peak_ram_mib=(16, 24576), scratch_mib=(1, 8192), timeout_seconds=(1, 43200),
                  output_mib=(1, 16), min_available_mib=(128, 900))
# The three keys a task's own resources may set; every other resource stays global.
TASK_RESOURCES = ("peak_ram_mib", "timeout_seconds", "scratch_mib")
SMOKE_LOST = "The smoke task was lost with %d boards; resume by submitting the workload again" % TASK_LOSSES
NO_RETRY_SECONDS = 3600   # An attempt that times out at a limit above this is not retried.
X86_HOST_RESERVE_KIB = 4 << 20   # The x86 host keeps 4 GiB for its own services.
PI_TEMP_LIMIT = 75000           # The Pi class limit, millidegrees.
X86_TEMP_LIMIT = 90000          # x86_task.TEMP_LIMIT, the x86 class source; a test keeps them equal.
X86_MIN_LANDLOCK = 6             # x86_slot.MIN_ABI: the ABI that carries the signal scope.
X86_SCOPE = "signal"             # x86_task.SCOPE, recorded once the task's scope is in force.
# What a loopback task's receipt must record (x86.NETNS): the namespace its process observed. A task
# that declares `network: loopback` (itself or the manifest) runs only on a loopback host, in a unit
# with a private network namespace holding only lo; a task that does not has no network at all.
X86_NETNS = dict(interfaces=["lo"], lo_up=True, outbound_refused=True, loopback_tcp=True, loopback_udp=True,
                 unix=dict(socket_refused=True, pair=True, pair_connect_refused=True))
# The Pi loopback class (general_worker.NETNS): the same observation, made by the task's own process
# in a user and network namespace it entered before exec. A board takes a loopback task only with a
# passing probe for its current boot and worker code, kept in POOL/loopback/NAME.json; every other
# task, and every board without the proof, is unchanged.
PI_NETNS = copy.deepcopy(X86_NETNS)
PROBE_RETRY_SECONDS = 300   # A probe that returned nothing (a busy or unreachable board) is due again after this.
# This controller process. A wave plan records it, so a wave left unchecked by an earlier
# process (a manager restart or controller reboot) is told apart from a worker failure.
RUN_ID = secrets.token_hex(8)


def require(ok, why):
    if not ok:
        raise ValueError(why)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


class RegistryError(ValueError):
    """The approved-workload file is missing or malformed. Nothing is approved while it is."""


def load_registry(raw):
    """Parse registry.json strictly: an object of "PROJECT/JOB": "64 hex" in canonical form
    (sorted keys, two-space indent, one trailing newline, no duplicate keys). Refuse anything else."""
    def pairs(items):
        keys = [k for k, _ in items]
        if len(set(keys)) != len(keys):
            raise RegistryError("Registry has a duplicate key")
        return dict(items)

    def refuse(_):
        raise RegistryError("Registry has a non-JSON constant")
    if type(raw) is not bytes or len(raw) > 1 << 16:
        raise RegistryError("Registry file is not bytes or is too large")
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=pairs, parse_constant=refuse)
    except RegistryError:
        raise
    except (ValueError, RecursionError) as exc:
        raise RegistryError("Registry is not valid JSON") from exc
    if type(data) is not dict:
        raise RegistryError("Registry is not an object")
    for name, pin in data.items():
        if not (type(name) is str and NAME.fullmatch(name) and type(pin) is str and HEX64.fullmatch(pin)):
            raise RegistryError("Registry entry is not a workload name and a SHA-256 pin")
    if raw != (json.dumps(data, indent=2, sort_keys=True) + "\n").encode():
        raise RegistryError("Registry is not in canonical form")
    return data


class Registry(collections.abc.Mapping):
    """The approved workloads, read from REGISTRY_FILE on every use so a registration takes effect
    without a restart. The file is data outside CODE: editing it changes no request fingerprint. A
    request still carries its own workload name, manifest pin and bundle in its fingerprint, and
    approved() rechecks the pin, so changing or removing that entry fails the request while any other
    entry does not touch it. A bad file raises RegistryError, so nothing is approved until it is fixed."""

    @staticmethod
    def snapshot():
        try:
            raw = Path(REGISTRY_FILE).read_bytes()
        except OSError as exc:
            raise RegistryError("Registry file cannot be read") from exc
        return load_registry(raw)

    def __getitem__(self, name):
        return self.snapshot()[name]

    def __iter__(self):
        return iter(self.snapshot())

    def __len__(self):
        return len(self.snapshot())

    def items(self):
        return self.snapshot().items()


# Approved workloads: "project/job-name" -> SHA-256 of workloads/project/job-name/job.yaml, kept in
# provision/registry.json. An entry is added only by a reviewed change to that file.
REGISTRY = Registry()


def digest(path):
    h = hashlib.sha256()
    with open(path, "rb") as source:
        for block in iter(lambda: source.read(MIB), b""):
            h.update(block)
    return h.hexdigest()


def relative(path):
    return (type(path) is str and REL.fullmatch(path) and ".." not in path.split("/")
            and "//" not in path and not path.endswith("/"))


def limit(value, low, high):
    return type(value) is int and low <= value <= high


def check_template(argv, allowed, binaries, verifier=False):
    require(type(argv) is list and 1 <= len(argv) <= 64, "Command must be an argv list")
    for word in argv:
        require(type(word) is str and len(word) <= 200 and "\x00" not in word, "Command word")
        for name in PLACE.findall(word):
            require(name in allowed or (name.startswith("param.") and re.fullmatch(r"param\.[a-z0-9_]+", name)),
                    "Unknown placeholder " + name)
        require(VALUE.fullmatch(PLACE.sub("x", word)) and ".." not in word.split("/"), "Command text")
    if argv[0] == "/usr/bin/python3":
        require(len(argv) >= 3 and argv[1] == "-I" and relative(argv[2]) and not PLACE.search(argv[2]),
                "Python commands run isolated scripts from the bundle")
    else:
        require(not verifier and argv[0] in binaries, "A command starts with python3 -I or a pinned binary")


def load(raw):
    """Validate a job file against the runner contract. Return the parsed declaration."""
    try:
        spec = yaml.safe_load(raw)
    except yaml.YAMLError as error:
        raise ValueError("Job file is not YAML") from error
    require(isinstance(spec, dict) and set(spec) - {"network", "alone"} == TOP, "Job file sections")
    require("network" not in spec or (spec["network"] == "loopback" and isinstance(spec.get("target"), dict)
                                      and spec["target"].get("architecture") in MACHINE),
            "network is loopback, for arm64 or x86_64 manifests")
    require("alone" not in spec or (spec["alone"] is True and isinstance(spec.get("target"), dict)
                                    and spec["target"].get("architecture") == ARM64),
            "alone is true, for arm64 manifests")
    require(spec["schema_version"] == 2, "Job file schema_version 2 is required")
    for key in ("project", "job_name"):
        require(type(spec[key]) is str and re.fullmatch(r"[a-z0-9][a-z0-9-]*", spec[key]), key)
    src = spec["source"]
    require(isinstance(src, dict) and type(src.get("repository")) is str
            and src["repository"].startswith("https://") and HEX40.fullmatch(str(src.get("git_commit"))),
            "Pinned source commit")
    bundle, build = spec["bundle"], spec["build"]
    require(isinstance(bundle, dict) and HEX64.fullmatch(str(bundle.get("sha256"))), "Bundle hash")
    require(isinstance(build, dict) and build.get("architecture") in MACHINE
            and type(build.get("command")) is str and isinstance(build.get("binaries"), dict)
            and all(relative(k) and HEX64.fullmatch(str(v)) for k, v in build["binaries"].items()),
            "ARM64 or x86_64 build with pinned binaries")
    target = spec["target"]
    require(isinstance(target, dict) and target.get("architecture") == build["architecture"],
            "Target architecture must equal the build architecture")
    # Optional: an x86 bundle whose binaries are all static may drop the slot's EXECUTE right on
    # the ELF interpreter (x86_slot.rules_for). Travels in the assignment, which the gate compares.
    require(type(build.get("static_only", False)) is bool
            and (build["architecture"] == X86 or not build.get("static_only", False)),
            "build.static_only is a boolean, for x86_64 only")
    tasks = spec["tasks"]
    require(type(tasks) is list and 1 <= len(tasks) <= 100000, "Task list")
    seen, groups = set(), set()
    for task in tasks:
        require(not (isinstance(task, dict) and "resources" in task) or target["architecture"] == X86,
                "Per-task resources are for x86_64 manifests")
        require(not (isinstance(task, dict) and "network" in task) or task["network"] == "loopback",
                "A task's network is loopback")
        require(isinstance(task, dict) and set(task) <= {"id", "group", "seed", "params", "network"}
                | ({"resources"} if target["architecture"] == X86 else set())
                and type(task.get("id")) is str and TASK.fullmatch(task["id"])
                and ".." not in task["id"].split("/") and task["id"] not in seen, "Stable unique task ID")
        seed = task.get("seed")
        seeds = seed if type(seed) is list else [seed]
        require(seeds and all(type(s) is int and 0 <= s < 2**63 for s in seeds), "Task seed")
        require(type(task.get("group")) is str and re.fullmatch(r"[a-z0-9][a-z0-9-]*", task["group"]), "Group")
        params = task.get("params", {})
        require(isinstance(params, dict) and all(re.fullmatch(r"[a-z0-9_]+", k) and type(v) in (str, int)
                                                 and VALUE.fullmatch(str(v)) for k, v in params.items()),
                "Task parameters")
        seen.add(task["id"])
        groups.add(task["group"])
    commands = spec["commands"]
    require(isinstance(commands, dict) and set(commands) == groups, "One command per task group")
    for entry in commands.values():
        require(isinstance(entry, dict) and set(entry) == {"argv", "exit_codes"}
                and type(entry["exit_codes"]) is list and entry["exit_codes"]
                and all(limit(c, 0, 125) for c in entry["exit_codes"]), "Command exit codes")
        check_template(entry["argv"], WORKER_VARS, build["binaries"])
    smoke = spec["smoke"]
    require(isinstance(smoke, dict) and set(smoke) == {"task", "boards", "expect_exit"}
            and smoke["task"] in seen and smoke["boards"] in (1, 2) and limit(smoke["expect_exit"], 0, 125),
            "Known-answer smoke task")
    ver = spec["verifier"]
    require(isinstance(ver, dict) and set(ver) == {"argv", "accept_exit", "timeout_seconds", "memory_mib"}
            and type(ver["accept_exit"]) is list and ver["accept_exit"]
            and all(limit(c, 0, 125) for c in ver["accept_exit"])
            and limit(ver["timeout_seconds"], 1, 600) and limit(ver["memory_mib"], 16, 1024), "Verifier")
    check_template(ver["argv"], VERIFY_VARS, {}, verifier=True)
    res = spec["resources"]
    bounds = X86_LIMITS if target["architecture"] == X86 else LIMITS
    require(isinstance(res, dict) and res.get("cpus") == 1
            and all(limit(res.get(k), *bounds[k]) for k in LIMITS), "Resource limits")
    require(spec["constraints"] == CONSTRAINTS, "Offline, no RF, unprivileged")
    require(type(spec["outputs"]) is list, "Outputs")
    for task in tasks:   # x86 only: the key is refused above for an arm64 manifest.
        own = task.get("resources")
        require("resources" not in task or (isinstance(own, dict) and set(own) == set(TASK_RESOURCES)
                                and all(limit(own[k], bounds[k][0], res[k]) for k in TASK_RESOURCES)),
                "Per-task resources: exactly %s, each within the top-level resources" % ", ".join(TASK_RESOURCES))
    return spec


def task_limits(spec, task):
    """The five limits one task runs under: its own peak_ram_mib, timeout_seconds and scratch_mib
    when it declares them, the top-level resources otherwise. Every other limit stays global."""
    own = task.get("resources", {})
    return {k: own.get(k, spec["resources"][k]) for k in LIMITS}


def network(spec, task):
    """"loopback" when this task needs the loopback-only network namespace (its own `network` or the
    manifest's), else "none". An x86 task runs in the x86 loopback class, an arm64 task in the Pi one."""
    return task.get("network", spec.get("network", "none"))


def arch(spec):
    """The manifest's target architecture: ARM64 (the Pi boards) or X86 (the x86 slots)."""
    return spec.get("target", {}).get("architecture", ARM64)


def on_pis(name):
    """True when a registered workload runs on the Pi boards, False when on the x86 slots."""
    return arch(approved(name)[0]) == ARM64


def x86_class(lane=False):
    """The x86 slot route, loaded only for an x86_64 manifest. The Pi path never imports it. lane: the x86
    lane's own module, for a call that has no wrapper in x86_general (part of the x86 role's fingerprint)."""
    if lane:
        import x86_lane
        return x86_lane
    import x86_general
    return x86_general


def approved(name):
    require(type(name) is str and NAME.fullmatch(name), "No reviewed runner for workload")
    registry = dict(REGISTRY.items())  # One read: the pin checked is the pin returned.
    require(name in registry, "No reviewed runner for workload")
    pin = registry[name]
    raw = (WORKLOADS / name / "job.yaml").read_bytes()
    require(sha(raw) == pin, "Job file differs from its reviewed pin")
    if pin not in _SPECS:  # The pin is the job file's sha256, just checked, and load() is a pure function of it.
        _SPECS[pin] = load(raw)
    spec = copy.deepcopy(_SPECS[pin])
    require(spec["project"] + "/" + spec["job_name"] == name, "Job file names another workload")
    return spec, pin


_SPECS = {}  # job file sha256 -> its parsed spec: a 4,752-task manifest takes about a second to parse.


def bundle_path(name, spec):
    return STORE / name / (spec["bundle"]["sha256"] + ".zip")


def stage(name, archive):
    """Accept only the pinned bundle with every pinned binary inside it."""
    spec, _ = approved(name)
    require(digest(archive) == spec["bundle"]["sha256"], "Bundle hash differs from the job file")
    with zipfile.ZipFile(archive) as z:
        check_zip(z, 512 * MIB)
        for path, pin in spec["build"]["binaries"].items():
            require(sha(z.read(path)) == pin, "Unreviewed binary " + path)
    dest = bundle_path(name, spec)
    dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not dest.exists():
        shutil.copyfile(archive, dest)
    require(digest(dest) == spec["bundle"]["sha256"], "Stored bundle changed")
    return spec["bundle"]["sha256"]


def fingerprint(policy, name):
    spec, pin = approved(name)
    bundle = spec["bundle"]["sha256"]
    require(digest(bundle_path(name, spec)) == bundle, "Staged bundle changed")
    h = hashlib.sha256((policy + name + pin + bundle).encode())
    files = CODE + (x86_class().PIN_FILES if arch(spec) == X86 else ())
    for filename in files:
        h.update(hashlib.sha256((HERE / filename).read_bytes()).digest())
    return h.hexdigest()


def worker_digest(target=ARM64):
    """The digest of the code that produces a receipt on this target. The target is part of the digest."""
    h = hashlib.sha256(b"" if target == ARM64 else target.encode() + b"\0")
    for filename in (WORKER if target == ARM64 else x86_class().WORKER_FILES):
        h.update(filename.encode() + b"\0" + hashlib.sha256((HERE / filename).read_bytes()).digest())
    return h.hexdigest()


def sharing():
    """The boards that may hold several tasks: None for all of them, and by the operator's switch (the marker
    local/controller/one-task) the ones it names. An empty marker, or one that cannot be read, names none."""
    try:
        return set((POOL / ONE_TASK).read_text().split())
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return set()


def one_task():
    """True when no board may hold several tasks: a request that starts now uses the plain worker."""
    return sharing() == set()


def alone(name, spec, task):
    """True for a task that never shares its board: its job says so or is known to measure time, or it talks to
    itself over loopback, as a live receiver does that is fed in real time."""
    return spec.get("alone") is True or name in ALONE or network(spec, task) == "loopback"


def slot_worker_digest():
    """worker_digest() for a request that runs in board slots: the same worker files and SLOT_FILES."""
    h = hashlib.sha256(b"slots\0")
    for filename in WORKER + SLOT_FILES:
        h.update(filename.encode() + b"\0" + hashlib.sha256((HERE / filename).read_bytes()).digest())
    return h.hexdigest()


def request_worker(name, spec):
    """The worker digest a request of this workload records when it starts now."""
    return slot_worker_digest() if arch(spec) == ARM64 and not one_task() else worker_digest(arch(spec))


def worker_digests(spec):
    """The worker digests whose receipts a request of this manifest may credit (stow.py). On a Pi both ways of
    running a task: the slot worker runs it by the plain worker's own execute() and pack()."""
    return {worker_digest(ARM64), slot_worker_digest()} if arch(spec) == ARM64 else {worker_digest(arch(spec))}


def unpacked_mib(bundle):
    """MiB the bundle takes unpacked, rounded up: each task unpacks its own copy into the board's RAM."""
    with zipfile.ZipFile(bundle) as z:
        return -(-sum(i.file_size for i in z.infolist()) // MIB)


def slot_cost(limits, unpacked):
    """MiB one more task of these limits may take on a board (general_slot_worker.py): its resident
    ceiling, its scratch and its own unpacked bundle, all of them RAM on a Pi."""
    return limits["peak_ram_mib"] + limits["scratch_mib"] + unpacked


class Unplaceable(ValueError):
    """A task no enabled x86 host can ever hold (its peak_ram_mib is above every host's memory budget).
    A refusal, not an interruption: the request ends failed and is not queued again by itself. Its receipts
    stay creditable (stow.eligible). A host that only does not answer is waited for (x86_general.offer)."""


class InvalidEvidence(ValueError):
    """A request stopped because its evidence failed review. stow.py never credits its receipts."""


class BoardRefusals(ValueError):
    """A task was refused by REFUSALS different workers before any of them staged or ran it. A refusal
    has no receipt, so it is no evidence of any kind: the boards were busy (a wave a restart orphaned
    still holds the worker lock), short of memory, not ready or of another identity. The request ends
    interrupted and resumable (stow.py credits its receipts); it is not an evidence failure and is
    never requeued by itself."""


class NoLoopbackBoard(ValueError):
    """Only loopback tasks are left and every ready Pi board's probe failed for its current boot. Not
    evidence about the workload: the request ends interrupted and resumable (stow.py credits its
    receipts) rather than holding the arm64 lane; resubmit once a board passes the probe."""


def check_zip(z, total):
    files = z.infolist()
    require(len(files) <= 20000, "Unbounded archive")
    seen = set()
    for name in z.namelist():
        require(name not in seen, f"duplicate archive member {name[:200]!r}")
        seen.add(name)
    require(1 <= len(files) <= 20000 and sum(i.file_size for i in files) <= total
            and all(not i.is_dir() and relative(i.filename) for i in files), "Unbounded archive")


def expand(argv, values):
    out = []
    for word in argv:
        text = PLACE.sub(lambda m: str(values[m[1]]), word)
        require(len(text) <= 400 and "\x00" not in text, "Expanded command")
        out.append(text)
    return out


def values(task, **paths):
    seed = task["seed"]
    return {"task_id": task["id"], "group": task["group"],
            "seed": ",".join(map(str, seed)) if type(seed) is list else seed,
            **{"param." + k: v for k, v in task.get("params", {}).items()}, **paths}


def key(task_id):
    return sha(task_id.encode())[:32]


def read(path):
    return json.loads(path.read_bytes())


# The task's working directory is the bundle root. On a Pi the attempt and scratch folders are its
# siblings; in an x86 slot they live in work/, the slot's only writable directory.
PATHS = {ARM64: dict(attempt_dir="../attempt", work_dir="../scratch"),
         X86: dict(attempt_dir="../work/attempt", work_dir="../work/scratch")}


def assignment(name, task, spec, facts, tolerate=False):
    argv = expand(spec["commands"][task["group"]]["argv"], values(task, **PATHS[arch(spec)]))
    out = dict(name=name, boot=facts["boot"], task=task["id"], key=key(task["id"]), argv=argv,
               exit_codes=spec["commands"][task["group"]]["exit_codes"],
               limits=task_limits(spec, task), tolerate_power=bool(tolerate))
    if arch(spec) == X86:   # The slot has no transport digest of its own; it reports this one.
        out.update(bundle=spec["bundle"]["sha256"], tolerate_power=False)
        if spec["build"].get("static_only") is True:
            out["static_only"] = True   # Only when set, so every other x86 argv is unchanged.
        if network(spec, task) == "loopback":
            out["network"] = "loopback"   # Likewise: a task without it has an unchanged assignment.
    elif network(spec, task) == "loopback":
        out["network"] = "loopback"       # The Pi loopback class; a task without it is unchanged.
    return out


def options(root, artifact, assignments, bundle, cleanup=False, target=ARM64):
    token = sha(str(root).encode())[:32]
    out = dict(ticket=token, assignments=assignments, artifact=artifact,
               bundle=str(bundle), action="cleanup" if cleanup else "reserve")
    if target != ARM64:
        out["arch"] = target   # An x86 slot removes its own scratch: nothing to release.
    return out if cleanup else dict(out, run=RUN_ID)


def cleanup(root, artifact, bundle, names, play):
    if not names:
        return 0
    folder = Path(tempfile.mkdtemp(prefix="cleanup-", dir=root))
    atomic(folder / "plan", json.dumps(options(root, artifact, {n: dict(boot="-") for n in names}, bundle, True)))
    ok = play("general", sorted(names), folder, ("-e", "@" + str(folder / "plan")))
    return len(set(names) - set(ok))


def stop_orphans(root, play):
    """Stop the tasks that an earlier controller process left running on boards in unchecked waves. Their
    receipts can never be fetched (the play that would have is gone), and they hold those boards' worker
    locks, so stopping them loses nothing."""
    boards = set()
    for plan in sorted(root.glob("wave-*/plan")):
        folder = plan.parent
        if (folder / "checked").exists():
            continue
        body = read(plan)
        if body.get("run") != RUN_ID:
            boards |= {w for w in body["assignments"] if not (folder / (w + ".zip")).exists()}
    if boards:
        stop_tasks(root, sorted(boards), play)


def salvage(root):
    """Judge the receipts an unchecked wave did fetch, before the request ends, so they are accepted and can
    be credited. Only while the job file still is the one the request ran; a failure leaves them as they were."""
    try:
        ctx = read(root / "context")
        spec, pin = approved(ctx["workload"])
        if pin != ctx["manifest"] or arch(spec) != ARM64:
            return
        bundle = bundle_path(ctx["workload"], spec)
        open_waves = [p.parent for p in sorted(root.glob("wave-*/plan")) if not (p.parent / "checked").exists()]
        if open_waves:
            preflight()
            require(digest(bundle) == spec["bundle"]["sha256"], "Staged bundle changed")
        for folder in open_waves:
            reconcile_wave(root, folder, spec, bundle, interrupted=True)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.SubprocessError) as error:
        print("Salvage deferred", root.name, type(error).__name__, flush=True)


def release(folder_name, orphans=False):
    """Remove one request's RAM cache from every board its waves used.

    Reads only the request's own wave plans, so it works on every terminal path,
    including a job file or bundle that no longer matches its pin. Returns the number
    of boards whose cleanup was not confirmed. A task that an interrupted wave left on a board that did
    not confirm its stop is stopped first (stop_leftovers): it would hold the worker lock and the cache.
    """
    from manage import play
    require(Path(folder_name).name == folder_name and folder_name not in ("", ".", ".."), "Invalid request path")
    root = POOL / "jobs" / folder_name
    plans = sorted(root.glob("wave-*/plan"))
    if not plans:
        return 0
    last = read(plans[-1])
    if last.get("arch", ARM64) != ARM64:
        return 0   # Each x86 slot removed its scratch when it exited; there is no RAM cache.
    used = {w for f in plans for w in read(f)["assignments"]}
    try:
        stop_leftovers(root, play, orphans)
    except (OSError, ValueError, KeyError, TypeError) as error:
        print("Stop deferred", folder_name, type(error).__name__, flush=True)
    if orphans:
        salvage(root)
    return cleanup(root, last["artifact"], last["bundle"], used, play)


def sample_ok(point, tolerate, target=ARM64):
    if target == X86:   # x86_task.healthy(): no swap, carrier or power policy on the x86 class.
        temp = point.get("temp")
        return ((temp is None or (type(temp) is int and 0 < temp < X86_TEMP_LIMIT))
                and point.get("available", 0) > X86_HOST_RESERVE_KIB)
    return (point.get("swap") == 0 and 0 < point.get("temp", 0) < PI_TEMP_LIMIT
            and point.get("available", 0) > 131072 and point.get("carrier") == 1
            and (power_ok(point) or (bool(tolerate) and power_tolerable(point))))


def peak_temp(samples):
    return max((s["temp"] for s in samples if s.get("temp") is not None), default=0) / 1000


class TimedOut(ValueError):
    """An x86 attempt stopped at its own timeout and said so in its receipt (x86_task: "Timeout"),
    or that systemd killed at RuntimeMaxSec (the controller writes that receipt). A limit above
    NO_RETRY_SECONDS is not retried: the task is set aside and the rest of the request runs."""


class TaskTimeout(ValueError):
    """Raised once nothing else is left to run: every task that could run has been accepted and
    the tasks listed (tasks, sorted) timed out under a limit too long to repeat. The class name is
    the stop reason, "task timeout": a runner that resumes stopped requests (stow.py) treats it as
    resumable and not as invalid evidence, and a requeue starts a new request folder, whose waves
    know nothing of the timeouts, so it runs exactly those tasks."""

    def __init__(self, tasks, limits):
        self.tasks = list(tasks)
        super().__init__("task timeout: %s timed out at their limit (%s s, over %d s, not retried; "
                         "the receipts stay in their wave folders)"
                         % (", ".join(self.tasks), ", ".join(str(l) for l in limits), NO_RETRY_SECONDS))


def same(a, b):
    """Equality of two JSON values by exact type: True is not 1, 1 is not 1.0. (x86.same and
    x86_slot.same are the same function; a test keeps them equal.)"""
    if type(a) is not type(b):
        return False
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(same(a[k], b[k]) for k in a)
    if isinstance(a, list):
        return len(a) == len(b) and all(same(x, y) for x, y in zip(a, b))
    return a == b


def network_ok(row, spec_row, expected=X86_NETNS):
    """A loopback task's receipt records the namespace its process observed (X86_NETNS on x86,
    PI_NETNS on a Pi) and says network loopback; any other receipt records neither."""
    if spec_row.get("network") == "loopback":
        return row.get("network") == "loopback" and same(row.get("netns"), expected)
    return "network" not in row and "netns" not in row


def metrics(row, spec_row, spec):
    if (arch(spec) == X86 and row.get("failure") and row.get("reason") == "Timeout"
            and row.get("task") == spec_row["task"] and row.get("key") == spec_row["key"]):
        raise TimedOut("Timeout")
    require(not row.get("failure") and row["bundle"] == spec["bundle"]["sha256"]
            and row["arch"] == MACHINE[arch(spec)] and row["exit"] in spec_row["exit_codes"]
            and all(row[k] == spec_row[k] for k in ("name", "boot", "task", "key", "argv")),
            "Wrong boot, assignment or exit")
    require(row["task"] != spec["smoke"]["task"] or row["exit"] == spec["smoke"]["expect_exit"],
            "Smoke exit differs from expect_exit")
    res = spec_row["limits"]   # This task's own (verify() checks them against the manifest).
    require(len(row["affinity"]) == 1 and 0 < row["rss_kib"] <= res["peak_ram_mib"] * 1024
            and 0 < row["wall"] <= res["timeout_seconds"] and row["polls"] > 0
            and len(row["samples"]) >= 2 and row["output_bytes"] <= res["output_mib"] * MIB,
            "Resource or time limit")
    if arch(spec) == X86:   # A slot below ABI 6, or a task that ran without its signal scope.
        require(type(row.get("landlock_abi")) is int and row["landlock_abi"] >= X86_MIN_LANDLOCK
                and row.get("scope") == X86_SCOPE, "Landlock ABI or signal scope")
    require(network_ok(row, spec_row, X86_NETNS if arch(spec) == X86 else PI_NETNS), "Network namespace")
    for s in row["samples"]:
        require(sample_ok(s, spec_row.get("tolerate_power"), arch(spec)), "Operating limits")


class VerifierUnreachable(RuntimeError):
    """The verifier sandbox cannot be reached. An infrastructure fault, never invalid evidence.

    Deliberately not a ValueError, so reconcile_wave does not turn it into a failed attempt.
    """


WRAPPER_USAGE = 64  # The wrapper's own refusal status; with no arguments it always answers this.


def wrapper_installed():
    if not (WRAPPER.is_file() and digest(WRAPPER) == digest(HERE / "verify_sandbox.py")):
        raise VerifierUnreachable("Verifier sandbox missing or differs from the reviewed wrapper")


def preflight():
    """Prove the controller can reach the root-owned wrapper through sudo, before any evidence is judged.

    With no arguments the wrapper must refuse with its usage status 64. sudo's own failures
    (status 1: a password is required, or the service may not gain privileges) and a missing or
    broken wrapper answer anything else, and stop the request without charging a board or a task.
    """
    wrapper_installed()
    try:
        code = subprocess.run(["/usr/bin/sudo", "-n", str(WRAPPER)], stdin=subprocess.DEVNULL,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30).returncode
    except (OSError, subprocess.SubprocessError):
        raise VerifierUnreachable("Verifier sandbox unreachable (sudo did not run)") from None
    if code != WRAPPER_USAGE:
        raise VerifierUnreachable("Verifier sandbox unreachable (preflight status %d)" % code)


def sandbox(stage_dir, spec):
    """Run the project verifier through the root-owned wrapper. It never runs as this user.

    Only the exit status decides, and only when the wrapper is provably reachable: the
    wrapper's own refusal (64) is a controller fault, and any status the spec does not accept
    is rechecked with the preflight so a sudo failure is not mistaken for a verifier rejection.
    """
    wrapper_installed()
    ver = spec["verifier"]
    cmd = ["/usr/bin/sudo", "-n", str(WRAPPER), stage_dir["bundle"].name, stage_dir["attempt"].name,
           str(ver["timeout_seconds"]), str(ver["memory_mib"])]
    # Only the exit status decides. The verifier's output is never buffered by the controller.
    code = subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                          timeout=ver["timeout_seconds"] + 60).returncode
    if code == WRAPPER_USAGE:
        raise VerifierUnreachable("Verifier sandbox refused the controller's request (status 64)")
    if code not in ver["accept_exit"]:
        preflight()
    return code


def staged_bundle(bundle, sha256):
    """Extract the pinned bundle once into the verifier stage. Read-only by mode. Looked for on every call: a
    clean-up may have removed it, and a verifier without its bundle rejects every attempt (2026-12-24)."""
    dest = STAGE / ("b" + sha256[:31])
    if not dest.is_dir():
        tmp = Path(tempfile.mkdtemp(prefix="t", dir=STAGE))
        with zipfile.ZipFile(bundle) as z:
            z.extractall(tmp)
        for p in sorted(tmp.rglob("*"), reverse=True):
            p.chmod(0o555 if p.is_dir() else 0o444)
        tmp.chmod(0o555)
        os.rename(tmp, dest)
    return dest


def verify(file, spec_row, spec, bundle):
    """Check the receipt, then let the sandboxed project verifier decide."""
    res = spec["resources"]
    require(file.stat().st_size <= (res["output_mib"] + 1) * MIB, "Oversize evidence")
    with zipfile.ZipFile(file) as z:
        check_zip(z, (res["output_mib"] + 1) * MIB)
        row = json.loads(z.read("metrics.json"))
        task = next(t for t in spec["tasks"] if t["id"] == spec_row["task"])
        require(spec_row["limits"] == task_limits(spec, task), "Limits differ from the manifest")
        require(spec_row.get("network", "none") == network(spec, task), "Network differs from the manifest")
        metrics(row, spec_row, spec)
        names = [n for n in z.namelist() if n.startswith("attempt/")]
        require("attempt/exit" in names and z.read("attempt/exit").strip() == str(row["exit"]).encode(),
                "Exit record")
        attempt = Path(tempfile.mkdtemp(prefix="a", dir=STAGE))
        try:
            argv = expand(spec["verifier"]["argv"], values(task, attempt_dir="/verify/attempt", exit=row["exit"]))
            atomic(attempt / "argv.json", json.dumps(argv))
            for n in names:
                dest = attempt / n
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(z.read(n))
            for p in attempt.rglob("*"):
                p.chmod(0o755 if p.is_dir() else 0o644)
            attempt.chmod(0o755)
            code = sandbox(dict(bundle=staged_bundle(str(bundle), spec["bundle"]["sha256"]),
                                attempt=attempt), spec)
        finally:
            shutil.rmtree(attempt, ignore_errors=True)
        require(code in spec["verifier"]["accept_exit"], "Verifier rejected the attempt")
    return row


def accept(root, file, task_key):
    """The first verified receipt for a task is the immutable winner."""
    dest = root / "accepted" / (task_key + ".zip")
    try:
        os.link(file, dest)
    except FileExistsError:
        pass
    return os.path.samefile(file, dest)


def unreachable(folder):
    """Boards Ansible's recap reports as lost mid-play: unreachable after at least one step had answered, so
    the task may be running. One that answered nothing (ok=0) never started it."""
    try:
        text = (folder / "log").read_text(errors="replace")
    except OSError:
        return set()
    return {m[1] for m in re.finditer(r"(?m)^(\S+)\s+:\s+ok=[1-9]\d*.*\bunreachable=[1-9]", text)}


def unstarted(folder):
    """Boards Ansible's recap reports as unreachable before any step answered (ok=0): nothing started there."""
    try:
        text = (folder / "log").read_text(errors="replace")
    except OSError:
        return set()
    return {m[1] for m in re.finditer(r"(?m)^(\S+)\s+:\s+ok=0\b.*\bunreachable=[1-9]", text)}


def refused(folder):
    """Boards whose first task failed: ok=0, failed=1, reachable. Nothing was staged or run there.
    An x86 wave lists the slots that refused before running anything in slot-refused."""
    out = set()
    try:
        out |= set(read(folder / "slot-refused"))
    except (OSError, ValueError, TypeError):
        pass
    try:
        text = (folder / "log").read_text(errors="replace")
    except OSError:
        return out
    for line in text.splitlines():
        m = re.match(r"^(\S+)\s+:\s+ok=", line)
        if m:
            f = {k: int(v) for k, v in re.findall(r"(\w+)=(\d+)", line)}
            if f.get("ok") == 0 and f.get("failed") == 1 and f.get("unreachable") == 0:
                out.add(m[1])
    return out


TURNED = re.compile(r"fatal: \[([^\]\s]+)\]: FAILED! => .*\"msg\": \"Board refused the task: ([a-z ]+)\"")
# Reasons that say something about the board's other tasks and nothing about this one: no attempt, no refusal
# held against the task, and the same board may take it later.
NO_ROOM = ("full", "slot in use")


def turned(log):
    """{board: reason} for the boards general_slots.yml's reserve step turned away, as soon as the log says
    so. The play is through with such a board: nothing was staged or run there."""
    try:
        text = log.read_text(errors="replace")
    except OSError:
        return {}
    return {m[1]: m[2] for m in TURNED.finditer(text)}


def crowded(file, spec_row):
    """Why the board stopped this task for the sake of the others on it (general_slot_worker.run), or None."""
    if "slot" not in spec_row:
        return None
    try:
        with zipfile.ZipFile(file) as z:
            check_zip(z, (spec_row["limits"]["output_mib"] + 1) * MIB)
            row = json.loads(z.read("metrics.json"))
        if (row.get("failure") and all(row.get(k) == spec_row[k] for k in ("name", "boot", "task", "key"))
                and row["slot"].get("crowded") is True):
            return str(row.get("reason"))[:140]
    except (OSError, ValueError, KeyError, TypeError, AttributeError, zipfile.BadZipFile):
        pass
    return None


def judge_receipt(root, file, spec_row, spec, bundle):
    """(row, None) for a verified receipt, now hard-linked as the task's winner unless another came first;
    (None, [exception class, message]) for one that is not."""
    try:
        row = verify(file, spec_row, spec, bundle)
    except (ValueError, OSError, KeyError, TypeError, StopIteration, zipfile.BadZipFile,
            subprocess.SubprocessError) as exc:
        why = crowded(file, spec_row)
        return None, [CROWDED, why] if why else [type(exc).__name__, str(exc)[:140]]
    accept(root, file, spec_row["key"])
    return row, None


def reconcile_wave(root, folder, spec, bundle, interrupted=False, seen=None):
    """Check every receipt of one wave once.

    A wave cut short for a first pass (interruptible: it has a `preempted` file) is interrupted too, and
    a receipt cut off in transit there is lost as well: an interrupted worker writes no whole receipt, so
    a whole one is the task's own and is judged as in any wave.

    interrupted: the wave was planned by an earlier controller process. A missing
    receipt there is lost to the restart, not a worker failure, and costs no attempt.
    A board that refused at the first step (health, identity, boot) never staged or ran the task.
    That is no evidence about the task: it is recorded as refused and costs no attempt.
    A board that had no room for one more task beside its others (NO_ROOM), or that stopped the task for their
    sake (crowded), says nothing about the task either: lost, with the reason under full or crowded.
    A board the play never reached (ok=0, unreachable) is lost and listed as absent: no attempt either.
    seen ({worker: judge_receipt result}): receipts judged as they landed, not verified again.
    """
    plan = read(folder / "plan")["assignments"]
    away, reasons = refused(folder), turned(folder / "log")
    preempted = (folder / "preempted").exists()
    interrupted = interrupted or preempted
    result = {"accepted": [], "verified": [], "failed": {}, "lost": [], "refused": [],
              "peaks": {}, "tolerated": 0}
    silent, absent = (unreachable(folder), unstarted(folder)) if arch(spec) == ARM64 else (set(), set())
    for name, spec_row in plan.items():
        if name in silent and not (folder / (name + ".zip")).exists():
            # The task may still be running: no attempt, and it is stopped before the board is used again.
            result["lost"].append(name)
            result.setdefault("unreachable", []).append(name)
            result["utc"] = time.time()
            continue
        if name in absent and not (folder / (name + ".zip")).exists():
            result["lost"].append(name)
            result.setdefault("absent", []).append(name)
            result["utc"] = time.time()
            continue
        if interrupted and not (folder / (name + ".zip")).exists():
            result["lost"].append(name)
            continue
        if (name in away or reasons.get(name) in NO_ROOM) and not (folder / (name + ".zip")).exists():
            if reasons.get(name) in NO_ROOM:
                result["lost"].append(name)
                result.setdefault("full", []).append(name)
                continue
            result["refused"].append(name)
            continue
        file = folder / (name + ".zip")
        row, why = (seen or {}).get(name) or judge_receipt(root, file, spec_row, spec, bundle)
        if why is not None:
            if preempted and why[0] == zipfile.BadZipFile.__name__:
                result["lost"].append(name)
            elif why[0] == CROWDED:
                result["lost"].append(name)
                result.setdefault("crowded", []).append(name)
            else:
                result["failed"][name] = why
            continue
        result["verified"].append(spec_row["key"])
        if accept(root, file, spec_row["key"]):
            result["accepted"].append(spec_row["key"])
        result["tolerated"] += sum(bool(s.get("power_tolerated")) for s in row["samples"])
        for k, v in (("rss_kib", row["rss_kib"]), ("temperature_c", peak_temp(row["samples"]))):
            result["peaks"][k] = max(v, result["peaks"].get(k, 0))
    atomic(folder / "checked", json.dumps(result))
    return result


def closed_results(folder, plan):
    """{worker: result or None} for a wave from its `checked` file (None everywhere while it has none): the
    shape x86_lane.batch_results gives an open batch, for judged()."""
    if not (folder / "checked").exists():
        return dict.fromkeys(plan["assignments"])
    done = read(folder / "checked")
    return {w: dict(failed={w: done["failed"][w]} if w in done["failed"] else {},
                    lost=[w] if w in done["lost"] else [], refused=[w] if w in done.get("refused", ()) else [],
                    verified=[row["key"]] if row["key"] in done["verified"] else [])
            for w, row in plan["assignments"].items()}


def judged(waves, results=closed_results):
    """[(task id, failure or None)] for every judged attempt, oldest batch first and by worker within one.
    A refusal, a slot lost to a restart and a unit still running are not attempts. None means it verified."""
    out = []
    for folder in waves:
        plan = read(folder / "plan")
        found = results(folder, plan)
        for worker in sorted(plan["assignments"]):
            res = found.get(worker)
            if res is None or worker in res["refused"] or worker in res["lost"]:
                continue
            out.append((plan["assignments"][worker]["task"], res["failed"].get(worker) if not res["verified"] else None))
    return out


def loss_record(plan, checked):
    """(when checked, boards unreachable, [(task, board) lost mid-play]) of one wave, None without any."""
    mid, absent = checked.get("unreachable", ()), checked.get("absent", ())
    if not mid and not absent:
        return None
    return (checked.get("utc", 0), set(mid) | set(absent),
            [(plan["assignments"][n]["task"], n) for n in mid])


def lost_boards(records):
    """Boards lost with each task, counting no loss that is part of an
    outage (OUTAGE_BOARDS). records: the loss_record of each wave that has one."""
    boards = collections.defaultdict(set)
    for when, _, pairs in records:
        near = set().union(*(gone for at, gone, _ in records if abs(at - when) <= OUTAGE_SECONDS))
        if len(near) < OUTAGE_BOARDS:
            for task, board in pairs:
                boards[task].add(board)
    return boards


def lost_tasks(records):
    return {task for task, took in lost_boards(records).items() if len(took) >= TASK_LOSSES}


def exhausted(spec, attempts, accepted, lost=frozenset()):
    """The tasks, other than the smoke task, that used up their attempts, or are in lost (lost_tasks), with
    no accepted receipt: closed as failed, never planned again."""
    smoke = spec["smoke"]["task"]
    return sorted(t["id"] for t in spec["tasks"]
                  if t["id"] != smoke and key(t["id"]) not in accepted
                  and (attempts[t["id"]] >= ATTEMPTS or t["id"] in lost))


def fail_limit(proven):
    """How many tasks in a row may fail on their first try, with nothing verified between, before the build
    counts as broken: FAIL_WINDOW, or FAIL_RATIO of the proven results (verified by this build, carried ones
    too) if that is more, at most FAIL_WINDOW_MAX. A job file can hold a long block of tasks that never pass
    (48 in a row in m110a-study-ref-arm64, 2026-12-22). Tasks that failed in an earlier request (stow.known)
    are not counted."""
    return max(FAIL_WINDOW, min(FAIL_WINDOW_MAX, FAIL_RATIO * proven))


def systemic(outcomes, failed, proven=0, known=frozenset()):
    """True when the failures look like the build, not one task: more than FAIL_RATIO of the tasks tried are
    closed failed and none of the last FAIL_WINDOW judged attempts verified. proven: the request's verified
    results, carried ones too; they and the failed tasks count as tried. known (stow.known): tasks that had
    failed before this request. Their failures are left out, as if not tried; a verified one still counts."""
    outcomes = [(task, why) for task, why in outcomes if why is None or task not in known]
    failed = [task for task in failed if task not in known]
    tried = {task for task, _ in outcomes}
    window = outcomes[-FAIL_WINDOW:]
    return (bool(failed) and len(failed) > FAIL_RATIO * max(len(tried), proven + len(failed))
            and len(window) >= FAIL_WINDOW
            and all(why is not None for _, why in window))


def failure_reasons(outcomes, failed, lost=frozenset()):
    """{task id: [exception class, message]} of each failed task's last attempt, or of its lost boards."""
    out = {}
    for task, why in outcomes:
        if task in failed and why is not None:
            out[task] = list(why)[:2]
    for task in lost:
        out[task] = ["BoardLost", "%d boards were lost while running it" % TASK_LOSSES]
    return {task: out.get(task, ["unknown", ""]) for task in failed}


def summarize(name, pin, spec, root, waves, extra, failed=None):
    receipts = []
    failed = failed or {}
    for task in spec["tasks"]:
        if task["id"] in failed:
            continue
        with zipfile.ZipFile(root / "accepted" / (key(task["id"]) + ".zip")) as z:
            receipts.append(json.loads(z.read("metrics.json")))
    samples = [s for r in receipts for s in r["samples"]]
    return dict(workload=name, manifest=pin, bundle=spec["bundle"]["sha256"], tasks=len(spec["tasks"]),
                accepted=len(receipts), missing=0, invalid=0, waves=len(waves),
                scheduled_workers=len({r["name"] for r in receipts}),
                failed_attempts=sum(len(read(f / "checked")["failed"]) for f in waves),
                power_tolerated_samples=sum(bool(s.get("power_tolerated")) for s in samples),
                peak_rss_kib=max(r["rss_kib"] for r in receipts),
                peak_c=peak_temp(samples),
                min_available_kib=min(s["available"] for s in samples),
                worker_seconds=sum(r["wall"] for r in receipts), **extra,
                **(dict(failed_tasks=dict(sorted(failed.items()))) if failed else {}))


def validate(summary, name):
    spec, pin = approved(name)
    failed = summary.get("failed_tasks", {})
    require(type(failed) is dict and set(failed) <= {t["id"] for t in spec["tasks"]}
            and spec["smoke"]["task"] not in failed and ("failed_tasks" not in summary or failed),
            "Invalid failed tasks")
    require(summary["workload"] == name and summary["manifest"] == pin
            and summary["bundle"] == spec["bundle"]["sha256"]
            and summary["tasks"] == summary["accepted"] + len(failed) == len(spec["tasks"])
            and summary["missing"] == summary["invalid"] == 0 and summary["scheduled_workers"] >= 1,
            "Insufficient general runner evidence")


def ramp_size(done, available, proven=False):
    """The Pi ramp, in tasks at once: 1, 4, 16, then all there is room for. It keeps a build that nobody has seen
    run from reaching every board at once. A build that completed before under the same worker code (measured.py)
    has shown what the ramp asks, so after its smoke task it goes everywhere."""
    if proven:
        return available
    return 1 if done < 2 else 4 if done < 6 else 16 if done < 22 else available


def plan_wave(spec, accepted, attempts, previous, available, smoke_done, pack=None, skip=(), carried=frozenset(),
              admit=None, settled=0, size=None, last=frozenset()):
    """Smoke qualification first, one board per wave; then ramp 1, 4, 16, all. A pack with a ramp
    (the x86 route) sets the wave size itself.

    On the Pi boards the ramp counts every accepted receipt, carried ones included, plus `settled`, the
    tasks with a failed attempt and no accepted receipt. The ramp runs only after the smoke task has
    passed on this build, and a carried receipt is credited only under the same manifest, bundle and worker
    code and after the verifier accepts it again, so both say the build runs. A failed ramp task therefore
    does not hold the request at one board; a broken build is still stopped by the whole-wave and systemic
    rules. `size`, when given, replaces the ramp (continuous dispatch asks for the room left in it).
    On an x86 pack only receipts this request ran count.
    last: tasks planned after all others (stow.known), so a requeue does not begin with those that failed before.
    pack is the x86 route's packing rule (x86_general.Route): available then arrives in its own
    order (the host with the most free budget first), pack.rank orders the pending tasks and
    pack.admit(worker, task_id, chosen) says whether a worker may take a task given the tasks
    already chosen for this wave. The Pi path passes no pack, and plans exactly as before; admit
    (the same signature) is the Pi loopback class's hold, given only when a loopback task is pending."""
    smoke = spec["smoke"]["task"]
    admit = pack.admit if pack else (admit or (lambda worker, task, chosen: True))
    if not smoke_done:
        free = [n for n in (available if pack else sorted(available)) if n not in previous[smoke]]
        free = [n for n in free if admit(n, smoke, {})]
        return {free[0]: smoke} if free else {}
    pending = [t["id"] for t in spec["tasks"] if key(t["id"]) not in accepted and t["id"] not in skip]
    if pack:
        pending.sort(key=pack.rank)   # Stable: equal ranks keep manifest order.
    pending.sort(key=lambda task: task in last)
    ramp = getattr(pack, "ramp", None)
    # Continuous dispatch gives a size, and puts the boards without a task first.
    free = list(available) if pack or size is not None else sorted(available)
    if size is None:
        done = len(set(accepted) - set(carried)) if pack else len(accepted) + settled
        size = ramp(done, len(available)) if ramp else ramp_size(done, len(available))
    tasks = {}
    for task in pending:
        if len(tasks) >= size:
            break
        pick = [n for n in free if n not in previous[task] and admit(n, task, tasks)]
        if pick:
            tasks[pick[0]] = task
            free.remove(pick[0])
    return tasks


TASK_HOUR = 3600       # no task may be projected to run longer (MANAGEMENT.md, "Submission rules")
# A line that reads as a memory measurement: what was measured or observed, with a size or RSS, or the
# heading of a table of peaks.
MEASURED = re.compile(r"(?i)\b(measured|observed|maxrss|gnu time|pilot)\b.*(\d\s*[KMG]i?B\b|\bRSS\b)"
                      r"|(\d\s*[KMG]i?B\b|\bRSS\b).*\b(measured|observed|maxrss|gnu time|pilot)\b"
                      r"|\bpeak RSS \([KMG]iB\)")


def warnings(path, spec):
    """What `check` says about a job file that loads but does not meet the submission rules. Warnings only:
    load() does not apply these, so a workload registered before them still runs."""
    out = []
    long = [t["id"] for t in spec["tasks"] if task_limits(spec, t)["timeout_seconds"] > TASK_HOUR]
    if long:
        out.append("%d of %d tasks have timeout_seconds above %d (first: %s). No task may be projected to run "
                   "longer than one hour: split it, or the cluster hands the job back. Exceptions are Alex's."
                   % (len(long), len(spec["tasks"]), TASK_HOUR, long[0]))
    text = ""
    for name in (path, path.with_name("README.md")):
        try:
            text += name.read_text(errors="replace") + "\n"
        except OSError:
            pass
    if not any(map(MEASURED.search, text.splitlines())):
        out.append("No memory measurement is evident for peak_ram_mib. State the measured peak per task, and how "
                   "it was measured, in the README.md beside the job file.")
    return out


STORAGE_RESERVE = 20 * 2**30
_reserve = threading.Lock()
_held = {}      # token -> bytes: what each running wave may still write to the controller


def reserve_ok(root):
    """Before a request starts: the controller has the reserve free, less what running waves still hold."""
    with _reserve:
        require(shutil.disk_usage(root).free - sum(_held.values()) >= STORAGE_RESERVE, "Controller storage low")


def write_budget(tasks, spec):
    """What a wave may write to the controller: for each task, the receipt it may return (its
    output_mib limit, which the verifier allows one MiB over). Scratch lives on the worker (the Pi's
    scratch folder, the x86 slot's work/), so it is not counted here."""
    by_id = {t["id"]: t for t in spec["tasks"]}
    return sum((task_limits(spec, by_id[t])["output_mib"] + 1) * MIB for t in tasks.values())


@contextlib.contextmanager
def reserved(root, nbytes):
    """Hold nbytes of the controller's free space for one wave, against the free space less the reserve
    and less every other lane's hold. Taken and released under one lock, so two lanes near the
    threshold cannot both be admitted into room only one of them has. Released on every exit."""
    token = object()

    def shrink(left):
        """Give back the part of the hold that is now on disk."""
        with _reserve:
            if token in _held:
                _held[token] = min(_held[token], left)
    with _reserve:
        free = shutil.disk_usage(root).free - sum(_held.values())
        require(free - nbytes >= STORAGE_RESERVE, "Controller storage low")
        _held[token] = nbytes
    try:
        yield shrink
    finally:
        with _reserve:
            _held.pop(token, None)


SILENT_LIMIT = 3


def tally(waves, include_losses=True, board_state=None):
    """(attempts, previous, used, refusals, timed_out) from every checked wave. A wave still unchecked is
    in flight and counts nothing."""
    attempts, previous, used = collections.Counter(), collections.defaultdict(set), set()
    refusals, timed_out = collections.Counter(), set()
    losses, lost_at = [], {}
    for folder in waves:
        if not (folder / "checked").exists():
            continue
        plan, checked = read(folder / "plan"), read(folder / "checked")
        record = loss_record(plan, checked)
        if include_losses and record:
            losses.append(record)
        lost, turned = set(checked.get("lost", ())), set(checked.get("refused", ()))
        for worker, row in plan["assignments"].items():
            used.add(worker)
            if board_state is not None:
                silent, dirty = board_state
                if worker in checked.get("unreachable", ()) or worker in checked.get("absent", ()):
                    # One loss of contact takes every task on the board, each in its own wave: it counts once.
                    if (folder / "plan").stat().st_mtime > lost_at.get(worker, 0):
                        silent[worker] += 1
                        lost_at[worker] = checked.get("utc", 0)
                    if worker in checked.get("unreachable", ()):
                        dirty.add(worker)
                elif worker not in lost:
                    silent[worker] = 0
                    dirty.discard(worker)
            if worker in turned:
                # Refused before staging: not an attempt, but do not hand the same board the task again.
                refusals[row["task"]] += 1
                previous[row["task"]].add(worker)
                continue
            if worker in lost:
                continue
            attempts[row["task"]] += 1
            previous[row["task"]].add(worker)
            # An x86 attempt that ended at its own timeout, under a limit too long to repeat.
            if (checked["failed"].get(worker, [""])[0] == TimedOut.__name__
                    and row["limits"]["timeout_seconds"] > NO_RETRY_SECONDS):
                timed_out.add(row["task"])
    for task, boards in lost_boards(losses).items():
        previous[task].update(boards)
    return attempts, previous, used, refusals, timed_out


def submit(state, audit, folder_name, name, tolerated=frozenset(), route=None, preempt=None, flow=None):
    """Execute one managed wave and yield. None means resume at the next wave.

    An arm64 manifest runs on the Pi boards in state, audited by audit. An x86_64 manifest runs
    only on the x86 slots through x86_general.Route; state, audit and tolerance are not used.
    preempt, given for a soak on the Pi boards, names the first pass waiting for the lane, if any
    (spool.first_pass_waiting): the wave in flight is then cut short (interruptible).
    flow (the manager's live view, spool.PiFlow), on the Pi boards only, dispatches continuously: boards take
    a new task as they finish (general_flow.py) instead of one wave per call.
    """
    from manage import play
    require(Path(folder_name).name == folder_name and folder_name not in ("", ".", ".."), "Invalid request path")
    spec, pin = approved(name)
    bundle = bundle_path(name, spec)
    require(digest(bundle) == spec["bundle"]["sha256"], "Staged bundle changed")
    preflight()  # Before any board or receipt is touched: an unreachable verifier is not evidence.
    root = POOL / "jobs" / folder_name
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    (root / "accepted").mkdir(exist_ok=True)
    reserve_ok(root)
    if not (root / "context").exists():
        revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
        atomic(root / "context", json.dumps(dict(started=time.time(), revision=revision, workload=name,
                                                 manifest=pin, bundle=spec["bundle"]["sha256"],
                                                 worker=request_worker(name, spec) if flow is not None
                                                 else worker_digest(arch(spec)))))
    context = read(root / "context")
    require(context["manifest"] == pin and context["bundle"] == spec["bundle"]["sha256"], "Workload changed")
    # A slot request stays one for its whole life, whatever the switch says later (slotted()).
    require(not slotted(context) or flow is not None, "A request in board slots needs continuous dispatch")
    (root / "paused").unlink(missing_ok=True)
    waves = sorted(q.parent for q in root.glob("wave-*/plan"))
    target = arch(spec)
    if target == X86:
        route = route or x86_class().Route(name, spec)
    elif flow is not None:
        stop_orphans(root, play)
    for folder in waves:
        plan = read(folder / "plan")
        if not (folder / "checked").exists():
            if target == X86:   # Detached slots a dead run left: collect what they published.
                route.recover(folder, plan["assignments"])
            reconcile_wave(root, folder, spec, bundle, interrupted=plan.get("run") != RUN_ID)
    silent, dirty = collections.Counter(), set()
    attempts, previous, used, refusals, timed_out = tally(waves, board_state=(silent, dirty))
    accepted = {p.stem for p in (root / "accepted").glob("*.zip")}
    carried = set(read(root / "carried")["tasks"]) if (root / "carried").is_file() else set()
    stuck = sorted(t for t in timed_out if key(t) not in accepted)
    smoke = spec["smoke"]["task"]
    qualified = sum(key(smoke) in read(f / "checked")["verified"] for f in waves)
    smoke_done = qualified >= spec["smoke"]["boards"]
    lost = lost_tasks([r for r in (loss_record(read(f / "plan"), read(f / "checked")) for f in waves) if r])
    failed = exhausted(spec, attempts, accepted, lost)
    pending = [t["id"] for t in spec["tasks"] if key(t["id"]) not in accepted and t["id"] not in failed]
    runnable = [t for t in pending if t not in stuck]
    if stuck and (not runnable or spec["smoke"]["task"] in stuck):
        # The other tasks are done (or cannot start without the smoke task): stop here, naming
        # the tasks that timed out. Not an invalid-evidence failure.
        by_id = {t["id"]: t for t in spec["tasks"]}
        raise TaskTimeout(stuck, [task_limits(spec, by_id[t])["timeout_seconds"] for t in stuck])
    outcomes = judged(waves)
    import stow  # Imports this module, so not at the top.
    if (smoke in runnable and attempts[smoke] >= ATTEMPTS) or (
            not smoke_done and attempts[smoke] - qualified >= ATTEMPTS) or systemic(
                outcomes, [t for t in failed if attempts[t] >= ATTEMPTS], known=stow.known(root)):
        raise InvalidEvidence("Repeated invalid evidence, retained for review")  # spool releases the cache
    if smoke in lost and not smoke_done:
        raise BoardRefusals(SMOKE_LOST)
    if not pending and smoke_done:
        return complete(name, pin, spec, root, bundle, audit, waves, used, play, target,
                        failed=failure_reasons(outcomes, failed, lost & set(failed)))
    if any(refusals[t] >= REFUSALS for t in pending):
        raise BoardRefusals("Repeated board refusals: boards busy, short of memory or not ready; "
                            "resume by submitting the workload again")
    if target == X86:
        try:
            require(route.staged_anywhere(), "Bundle staged on no enabled x86 host: run the x86 role "
                    "(./fleet x86 apply) after registering the workload, then resubmit")
            route.fits()   # A task over every enabled host's memory budget fails the request here.
            facts = route.ready()
            return wave(spec, root, bundle, waves, accepted, attempts, previous, smoke_done, facts,
                        route.audit, lambda folder, plan: route.play(folder, plan), frozenset(), target,
                        pack=route, skip=frozenset(stuck) | frozenset(failed), carried=carried)
        finally:
            route.close()
    stop_leftovers(root, play)
    if flow is not None:
        import general_flow  # Imports this module, so not at the top.
        return general_flow.Flow(name, pin, spec, root, bundle, waves, flow, audit, play, preempt).run()
    facts = {n: f for n, (s, f) in state.items() if s == "ready"}
    dropped = {n for n in facts if silent[n] >= SILENT_LIMIT}
    if facts and dropped == set(facts):
        raise BoardRefusals("Every ready board was unreachable for %d tasks in a row" % SILENT_LIMIT)
    for n in dropped:
        del facts[n]
    loop = {t["id"] for t in spec["tasks"] if network(spec, t) == "loopback"}
    if no_unused_board(facts, previous, pending if smoke_done else [smoke], loop):
        raise BoardRefusals("No unused ready board for remaining work")
    waiting = dirty & facts.keys()
    if waiting:
        answered = stop_tasks(root, sorted(waiting), play)
        waiting -= set(answered)
        for n in waiting:
            del facts[n]
    admit = loopback_admission(facts, play, loop, pending) if loop & set(pending) else None

    def dispatch(folder, plan):
        extra = ("-e", "@" + str(folder / "plan"))
        if preempt is None:
            return play("general", sorted(plan), folder, extra)
        return interruptible(lambda halt: play("general", sorted(plan), folder, extra, halt=halt),
                             root, folder, sorted(plan), preempt, play)
    return wave(spec, root, bundle, waves, accepted, attempts, previous, smoke_done, facts, audit, dispatch,
                tolerated, target, skip=frozenset(failed), carried=carried, admit=admit)


def slotted(context):
    """True for a request that runs in board slots: every wave of it goes through general_slots.yml."""
    return context.get("worker") == slot_worker_digest()


def no_unused_board(facts, previous, required, loop):
    """Only permanent exclusions count. A due probe, cooldown or pending cleanup may still free a board."""
    for task in required:
        eligible = {n for n in facts if task not in loop or loopback_verdict(n, facts[n]) != "fail"}
        if eligible and eligible <= previous[task]:
            return True
    return False


def loopback_passing(row):
    """A probe row (general_worker.loopback_probe) that shows the Pi loopback class working: the child
    exited 0, observed exactly PI_NETNS, and started a process and a thread under the filter."""
    return (isinstance(row, dict) and same(row.get("exit"), 0) and same(row.get("netns"), PI_NETNS)
            and row.get("spawn") is True and row.get("thread") is True)


def loopback_verdict(name, facts, now=None):
    """A board's standing for loopback tasks: "pass" or "fail" from a probe of its current boot under
    the current worker code, "wait" after a probe that returned nothing (due again after
    PROBE_RETRY_SECONDS), "due" otherwise (never probed, rebooted since, or the worker code changed)."""
    try:
        rec = read(POOL / "loopback" / (name + ".json"))
    except (OSError, ValueError):
        return "due"
    if (not isinstance(rec, dict) or not rec.get("boot") or rec.get("boot") != facts.get("boot")
            or rec.get("worker") != worker_digest(ARM64)):
        return "due"
    if rec.get("missing"):
        recent = (time.time() if now is None else now) - rec.get("utc", 0) < PROBE_RETRY_SECONDS
        return "wait" if recent else "due"
    return "pass" if loopback_passing(rec.get("row")) else "fail"


def probe_loopback(names, facts, play):
    """Run the worker's probe action on these ready boards in one play and record each verdict
    against the board's boot and the worker digest. Sends no task and no bundle."""
    folder = Path(tempfile.mkdtemp(prefix="loopback-", dir=POOL))
    digest_now = worker_digest(ARM64)
    plan = dict(ticket=sha(str(folder).encode())[:32], artifact=digest_now, bundle="", action="probe",
                assignments={n: dict(name=n, boot=facts[n]["boot"]) for n in names})
    atomic(folder / "plan", json.dumps(plan))
    play("general", sorted(names), folder, ("-e", "@" + str(folder / "plan")))
    store = POOL / "loopback"
    store.mkdir(mode=0o700, exist_ok=True)
    for name in names:
        rec = dict(boot=facts[name]["boot"], worker=digest_now, utc=time.time(), evidence=str(folder))
        try:
            rec["row"] = json.loads((folder / (name + ".loopback")).read_bytes())
        except (OSError, ValueError):
            rec["missing"] = True
        atomic(store / (name + ".json"), json.dumps(rec))


def loopback_admission(facts, play, loop, pending, probe=None):
    """The Pi loopback class's hold, for a request with a loopback task pending: probe the ready boards
    whose verdict is due (only one, the canary, while no ready board has a verdict under this worker
    code), then admit a loopback task only to a board that passed. A board that did not
    pass still takes every other task. When every ready board has failed and only loopback tasks are
    left, the request stops interrupted (NoLoopbackBoard) rather than hold the lane."""
    verdict = {n: loopback_verdict(n, f) for n, f in facts.items()}
    due = sorted(n for n, v in verdict.items() if v == "due")
    if not {"pass", "fail"} & set(verdict.values()):
        due = due[:1]   # The canary: one board first, until one board has a verdict under this code.
    if due and probe:
        probe(due)      # Elsewhere (general_flow): admit on the verdicts there are.
    elif due:
        probe_loopback(due, facts, play)
        verdict.update({n: loopback_verdict(n, facts[n]) for n in due})
    able = {n for n, v in verdict.items() if v == "pass"}
    if verdict and set(verdict.values()) == {"fail"} and set(pending) <= loop:
        raise NoLoopbackBoard("No ready Pi board has the loopback class: every probe failed for its current boot "
                          "(local/controller/loopback/NAME.json holds each board's row)")
    return lambda worker, task, chosen: task not in loop or worker in able


def wave(spec, root, bundle, waves, accepted, attempts, previous, smoke_done, facts, audit, dispatch,
         tolerated, target, pack=None, skip=(), carried=frozenset(), admit=None):
    """Plan, audit, dispatch and check one wave on the workers in facts ({worker: facts}).
    pack (the x86 route) orders the workers, ranks the tasks and admits each by memory."""
    if not facts:
        return None
    floor = spec["resources"]["min_available_mib"] * 1024
    ready = [n for n in facts if facts[n].get("available", 0) >= floor]
    ready = pack.order(ready) if pack else sorted(ready)
    settled = 0 if pack else len({t for t, why in judged(waves) if why is not None and key(t) not in accepted})
    tasks = plan_wave(spec, accepted, attempts, previous, ready, smoke_done, pack, skip, carried, admit, settled)
    if not tasks:
        return None
    # Identity and health immediately before dispatch. The x86 route also needs the tasks, to
    # re-check each host's memory budget against its live free memory.
    _, admitted = audit(sorted(tasks), tasks) if pack else audit(sorted(tasks))
    tasks = {n: t for n, t in tasks.items() if n in admitted}
    if not tasks:
        return None
    by_id = {t["id"]: t for t in spec["tasks"]}
    folder = root / f"wave-{len(waves):04d}"
    folder.mkdir(exist_ok=True)
    plan = {n: assignment(n, by_id[t], spec, facts[n], n in tolerated) for n, t in tasks.items()}
    atomic(folder / "plan", json.dumps(options(root, spec["bundle"]["sha256"], plan, bundle, target=target)))
    atomic(root / "progress", json.dumps(dict(completed=len(accepted), wave=len(waves) + 1,
                                             assigned=len(tasks), total=len(spec["tasks"]),
                                             carried=len(carried))))
    with reserved(root, write_budget(tasks, spec)):
        dispatch(folder, plan)
        result = reconcile_wave(root, folder, spec, bundle)
    atomic(root / "progress", json.dumps(dict(completed=len(accepted) + len(result["accepted"]),
                                             wave=len(waves) + 1, assigned=0, total=len(spec["tasks"]),
                                             last_failed=len(result["failed"]), carried=len(carried))))
    if not result["accepted"] and len(result["failed"]) > 1 and not (folder / "preempted").exists():
        raise ValueError("Whole wave failed")  # spool releases the cache on every terminal path
    return None


PREEMPT_POLL = 5        # Seconds between two looks for a waiting first pass while a soak's wave runs.
PREEMPT_SWEEP = 3       # Seconds between two stop plays while the wave's own play is still ending.
PREEMPT_DRAIN = 60      # Seconds with nothing stopped and no receipt landed before the wave's play is ended.


def stop_tasks(root, names, play):
    """Stop this request's task on these boards (general_stop.py). {board: 1 if it stopped something}
    for the boards that answered with nothing of the request left running; the others are missing. A play
    that times out on a hung board keeps the answers already in its log."""
    folder = Path(tempfile.mkdtemp(prefix="stop-", dir=root))
    os.environ["PYTHONUNBUFFERED"] = "1"    # play copies the environment: each line reaches the log at once.
    try:
        return play("general_stop", sorted(names), folder, ("-e", "ticket=" + sha(str(root).encode())[:32]))
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        print("Stop play deferred", root.name, type(error).__name__, flush=True)
        if not isinstance(error, subprocess.TimeoutExpired):
            return {}
    try:    # The play's one task prints a line per board as it answers; a failed or unreachable one is "fatal".
        text = (folder / "log").read_text(errors="replace")
    except OSError:
        return {}
    return {m[2]: int(m[1] == "changed") for m in re.finditer(r"(?m)^(ok|changed): \[([^\]\s]+)\]", text)
            if m[2] in names}


def interruptible(run, root, folder, names, preempt, play):
    """Run a soak's wave, and cut it short when preempt() names a waiting first pass.

    The tasks are stopped on their boards, not here: the wave's own play then ends by itself, fetching the
    receipt of every task that had finished. A board still staging has no task yet, so the stop is
    repeated until that play ends. A board that does not answer would hold it for up to its timeout, so
    after PREEMPT_DRAIN quiet seconds the local ansible is ended (halt). With nothing left here to start
    a task, one last stop covers every board. `preempted` is written before the first stop, naming every
    board as unconfirmed, and again at the end with those that did not answer: a restart in between, or
    an unreachable board, leaves the list for pause() and submit() to retry (stop_leftovers)."""
    halt, done, found = threading.Event(), threading.Event(), []

    def record(left):
        atomic(folder / "preempted", json.dumps(dict(utc=time.time(), by=found[0], unconfirmed=sorted(left))))

    def guard():
        while not done.wait(PREEMPT_POLL):
            try:
                why = preempt()
            except Exception as error:      # noqa: BLE001  no answer is no reason to stop anything
                print("Preemption check deferred", root.name, type(error).__name__, flush=True)
                continue
            if not why:
                continue
            found.append(why)
            record(names)
            print("Soak wave interrupted", root.name, folder.name, "for", why, flush=True)
            quiet, landed = time.monotonic(), -1
            while not done.is_set():
                stopped = any(stop_tasks(root, names, play).values())
                count = sum(1 for _ in folder.glob("*.zip"))
                if stopped or count != landed:
                    quiet, landed = time.monotonic(), count
                elif time.monotonic() - quiet >= PREEMPT_DRAIN:
                    halt.set()
                    return
                done.wait(PREEMPT_SWEEP)
            return

    watcher = threading.Thread(target=guard, name="preempt-" + root.name)
    watcher.start()
    try:
        return run(halt)
    finally:
        done.set()
        watcher.join()
        if found:
            record(set(names) - set(stop_tasks(root, names, play)))


def stop_leftovers(root, play, orphans=False):
    """Stop again what an interrupted wave may have left on a board that did not confirm. orphans: also every
    wave that was never checked, whose tasks a manager restart cut loose. Returns how many boards
    still have not confirmed."""
    plans = sorted(root.glob("wave-*/plan"))
    left = 0
    for plan in plans:
        folder = plan.parent
        try:
            held = read(folder / "preempted")
        except FileNotFoundError:
            if not orphans:
                continue
            names = (read(folder / "checked").get("unreachable") if (folder / "checked").exists()
                     else read(plan)["assignments"])
            if not names:
                continue
            held = dict(utc=time.time(), by=None, unconfirmed=sorted(names))
        if held["unconfirmed"]:
            still = sorted(set(held["unconfirmed"]) - set(stop_tasks(root, held["unconfirmed"], play)))
            left += len(still)
            if held["by"] is not None:
                atomic(folder / "preempted", json.dumps(dict(held, unconfirmed=still)))
    return left


PAUSE_RETRY_SECONDS = 300   # An unconfirmed pause cleanup is tried again after this long, at most.


def pause(folder_name, name, stop=False):
    """A soak yields to a primary request: clear its RAM cache, keep its ledger.

    The marker records how many boards did not confirm the cleanup. A pause that left none is done
    once. A pause that left some (a board busy with a wave a restart orphaned, or unreachable) is
    tried again, at most every PAUSE_RETRY_SECONDS, until every board confirms: a cache that stays in
    a board's RAM starves the primary that the soak yielded to. Before each cleanup, a task an interrupted
    wave left on a board that did not confirm its stop is stopped again; stop (the primary is a first
    pass) also stops the tasks of a wave that a manager restart cut loose."""
    root = POOL / "jobs" / folder_name
    if not (root / "context").is_file():
        return 0
    marker = root / "paused"
    if marker.exists():
        try:
            held = read(marker)
            if not held.get("unconfirmed_cleanup") or time.time() - held["utc"] < PAUSE_RETRY_SECONDS:
                return 0
        except (OSError, ValueError, KeyError, TypeError):
            return 0
    left = release(folder_name, orphans=stop)  # Needs no approved spec: a changed pin must not keep the cache.
    atomic(marker, json.dumps(dict(utc=time.time(), unconfirmed_cleanup=left)))
    return left


def complete(name, pin, spec, root, bundle, audit, waves, used, play, target=ARM64, failed=None):
    """The request's summary. failed ({task id: reason}) lists the tasks closed as failed: they have no
    accepted receipt and the summary says so (failed_tasks); every other task must have one."""
    failed = failed or {}
    if target == X86:   # Each slot removed its own scratch; the next probe re-admits each host.
        unconfirmed, after, healthy = 0, "x86 slots", used
    else:
        unconfirmed = cleanup(root, spec["bundle"]["sha256"], bundle, used, play)
        after, healthy = audit(sorted(used))
    atomic(root / "after", str(after))
    for task in spec["tasks"]:
        require(task["id"] in failed or (root / "accepted" / (key(task["id"]) + ".zip")).is_file(),
                "Missing accepted task")
    ctx = read(root / "context")
    import stow  # Carried, carried_from and fresh; stow imports this module, so not at the top.
    out = summarize(name, pin, spec, root, waves, dict(
        seconds=time.time() - ctx["started"], postflight_workers=len(healthy),
        unconfirmed_cleanup=unconfirmed, **stow.summary(root, len(spec["tasks"]) - len(failed))), failed)
    validate(out, name)
    atomic(root / "summary", json.dumps(out, sort_keys=True, allow_nan=False))
    return out


if __name__ == "__main__":
    os.umask(0o077)
    if len(sys.argv) == 3 and sys.argv[1] == "check":
        spec = load(Path(sys.argv[2]).read_bytes())
        for line in warnings(Path(sys.argv[2]), spec):
            print("WARNING:", line, file=sys.stderr)
        print(json.dumps(dict(sha256=sha(Path(sys.argv[2]).read_bytes()), tasks=len(spec["tasks"]))))
    elif len(sys.argv) == 4 and sys.argv[1] == "stage":
        print(stage(sys.argv[2], Path(sys.argv[3])))
    else:
        sys.exit("usage: general_job.py check JOB.yaml | stage PROJECT/JOB BUNDLE.zip")

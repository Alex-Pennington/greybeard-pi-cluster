"""Persistent, controller-local FIFO for the reviewed campaigns."""
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import threading
import time

from inventory import POOL, atomic
import functools

import general_job
import priorities
import stow
import tolerance
from power_window import power_ok
import kg7hf
import matrix_job

HERE = Path(__file__).resolve().parent
REQUEST = re.compile(r"\d{19}-[a-f0-9]{12}")
DONE = {"completed", "failed", "interrupted"}
INTERRUPTED = "interrupted"
# Stops of a non-general request that a later request can start again from: a changed build and the
# restart limit. Only a general request has other resumable stops (stow.py).
BUILD_STOPS = ("reviewed build changed", "controller restart limit")


def stop_status(job, failure):
    """"interrupted" for a stop the work can resume from, "failed" for a refusal or a genuine fault.

    A general request is interrupted by anything except evidence the controller judged invalid and a task no
    enabled x86 host could ever hold (its receipts count all the same: stow.eligible). As a failure, the
    second halts a soak's entry; interrupted, its next pass would start and end the same way for ever. The other runners are interrupted by a build change or
    the restart limit only; any other error on them stays failed.
    """
    if job.get("runner") == "general":
        return "failed" if failure in stow.REFUSED | {general_job.Unplaceable.__name__} else INTERRUPTED
    return INTERRUPTED if failure in BUILD_STOPS else "failed"
SYNTHETIC = "synthetic-BPSK-AWGN-1024-v1"


def build(policy):
    """The synthetic request pin. The synthetic campaign also runs on x86 slots, so the x86
    dispatch, route and worker join it here. No other pin reads an x86 file."""
    h = hashlib.sha256(policy.encode())
    for name in ("campaign.py", "transport.py", "remote.py", "batch.py",
                 "../reference/pilot.py", "../reference/audit.py",
                 "x86_synthetic.py", "x86.py", "x86_hosts.py", "x86_worker.py"):
        h.update(hashlib.sha256((HERE / name).read_bytes()).digest())
    return h.hexdigest()


def ids():
    return sorted(p.name for p in (POOL / "requests").glob("*")
                  if REQUEST.fullmatch(p.name) and (p / "job").is_file())


def path(identifier):
    if not REQUEST.fullmatch(identifier):
        raise ValueError("Invalid request ID")
    return POOL / "requests" / identifier


def get(identifier):
    item = json.loads((path(identifier) / "job").read_bytes())
    if item["id"] != identifier:
        raise ValueError("Request identity changed")
    return item


def save(job):
    atomic(path(job["id"]) / "job", json.dumps(job, indent=2))


def report(identifier):
    job = get(identifier)
    public = {field: job[field] for field in ("id", "status", "attempts", "created", "workload")}
    if job.get("soak"):
        public.update(soak=True, issue=job["issue"], primary=job["primary"],
                      **{k: job.get(k) for k in ("soak_pass", "stop", "paused")})
    if job.get("runner") == "general" and job["attempts"]:
        progress = POOL / "jobs" / (identifier + "-" + str(job["attempts"])) / "progress"
        if progress.is_file():
            public["progress"] = json.loads(progress.read_bytes())
    if job["workload"] == matrix_job.WORKLOAD and job["attempts"]:
        progress = POOL / "jobs" / (identifier + "-1") / "progress"
        if progress.is_file():
            public["progress"] = json.loads(progress.read_bytes())
    if job.get("failure"):
        public["failure"] = job["failure"]
    if "stowed" in job:
        public["stowed"] = job["stowed"]
    for field in ("requeued_from", "requeued_to", "not_requeued"):
        if job.get(field):
            public[field] = job[field]
    if job["status"] not in DONE and (path(identifier) / "stop").is_file():
        public["stop_requested"] = True
    if job["status"] == "completed":
        summary = json.loads((path(identifier) / "result").read_bytes())
        summary.pop("manifest", None)
        summary.pop("x86_manifest", None)
        public["result"] = summary
    return public


def refuse_unplaceable(workload):
    """At submit: refuse an x86 workload with a task no enabled host that holds its bundle can ever
    take (general_job.Unplaceable). Nothing is checked until some host has the bundle staged, and
    anything else that goes wrong here is left for the manager, which checks again before each wave."""
    if general_job.on_pis(workload):
        return
    spec, _ = general_job.approved(workload)
    try:
        route = general_job.x86_class().Route(workload, spec)
    except (OSError, ValueError, KeyError):
        return
    try:
        if route.staged_anywhere():
            route.fits()
    except general_job.Unplaceable:
        raise
    except (OSError, ValueError, KeyError):
        pass
    finally:
        route.close()


def enqueue(policy, issue=None, workload=None, after=None, **more):
    """Queue a request. `after` (a request ID) puts it right behind that request's place in the FIFO
    instead of at the tail: requeue() uses it. `more` are extra record fields, also requeue()'s."""
    extra = {}
    if workload is not None:
        if issue is not None:
            raise ValueError("Choose an issue or a workload")
        pin = general_job.fingerprint(policy, workload)
        extra = dict(runner="general", manifest=general_job.approved(workload)[1], lane=workload_lane(workload))
        refuse_unplaceable(workload)
    elif issue is None:
        workload, pin = SYNTHETIC, build(policy)
    elif issue == 5:
        workload, pin = kg7hf.WORKLOAD, kg7hf.fingerprint(policy)
    elif issue == 6:
        workload, pin = matrix_job.WORKLOAD, matrix_job.fingerprint(policy)
    else:
        raise ValueError("No reviewed runner for issue")
    parent = POOL / "requests"
    parent.mkdir(mode=0o700, exist_ok=True)
    identifier = str(time.time_ns()) + "-" + secrets.token_hex(6)
    if after is not None:
        # The original's own place: its stamp plus a nanosecond, so only requests queued after it follow.
        stamp = int(path(after).name[:19]) + 1
        while any(p.name.startswith("%019d-" % stamp) for p in parent.glob("*")):
            stamp += 1
        identifier = "%019d-%s" % (stamp, secrets.token_hex(6))
    path(identifier).mkdir(mode=0o700)
    save(dict(id=identifier, status="queued", created=time.time(), build=pin,
              attempts=0, workload=workload, **extra, **more))
    return report(identifier)


# Stops that a restart or a code change caused: the controller queues the work again by itself.
# An operator stop is not among them (the operator meant it), nor a timeout, low storage, a failed
# wave or any other fault, and the other runners are never requeued. A detached x86 slot lost on a
# restart does not end its request at all (the wave is reconciled as lost and the request goes on),
# so it needs no requeue; only the restart limit, which does end it, is here.
REQUEUE = ("reviewed build changed", "controller restart limit")
REQUEUE_IDLE_LIMIT = 3   # consecutive restart stops that carried no new receipt, then the chain stops


def requeue_log(job, outcome, why=None):
    line = dict(utc=time.time(), request=job["id"], workload=job["workload"], outcome=outcome, why=why)
    with (POOL / "requeue-log.jsonl").open("a") as out:
        out.write(json.dumps(line, sort_keys=True) + "\n")
    print("Requeue", job["id"], outcome, why or "", flush=True)


def new_receipts(job):
    """Receipts the last attempt accepted itself: its accepted files less the ones it carried in."""
    if not job.get("attempts"):
        return 0
    root = POOL / "jobs" / (job["id"] + "-" + str(job["attempts"]))
    accepted = {p.stem for p in (root / "accepted").glob("*.zip")}
    carried = stow.credited(root) if (root / "carried").is_file() else {}
    return len(accepted - set(carried))


def requeue(policy, job):
    """Queue an interrupted general primary again, once, in its own place. Returns the new ID or None.

    The new request is an ordinary resume: stow.credit re-verifies every receipt it can take. It runs
    under the registry as it is now, so a workload that was unregistered or re-registered under another
    manifest pin is not requeued. The reason is recorded on the request and in requeue-log.jsonl.
    """
    def skip(why):
        job.update(not_requeued=why)
        save(job)
        requeue_log(job, "not requeued", why)

    if job.get("runner") != "general" or job.get("soak") or job.get("failure") not in REQUEUE:
        return None   # A soak pass is started again by the soak scheduler; the other runners are not requeued.
    name = job["workload"]
    try:
        registered = dict(general_job.REGISTRY.items())
    except general_job.RegistryError:
        skip("the registry file is invalid")
        return None
    if name not in registered:
        skip("the workload is not registered")
        return None
    current = registered[name]
    recorded = job.get("manifest")
    if recorded is None and job.get("attempts"):
        try:
            recorded = json.loads((POOL / "jobs" / (job["id"] + "-1") / "context").read_bytes())["manifest"]
        except (OSError, ValueError, KeyError):
            recorded = None
    if recorded is not None and recorded != current:
        skip("the workload's manifest pin changed")
        return None
    try:
        general_job.approved(name)
    except (general_job.RegistryError, ValueError, KeyError, OSError):
        skip("the workload is not approved: its job file differs from the pin")
        return None
    idle = job.get("idle_restarts", 0) + 1 if not new_receipts(job) else 0
    if idle >= REQUEUE_IDLE_LIMIT:
        skip("%d restart stops in a row carried no new receipt" % idle)
        return None
    try:
        fresh = enqueue(policy, workload=name, after=job["id"], requeued_from=job["id"], idle_restarts=idle)
    except (general_job.RegistryError, ValueError, KeyError, OSError):
        skip("the workload cannot be queued: not approved or its bundle is not staged")
        return None
    job.update(requeued_to=fresh["id"])
    save(job)
    requeue_log(job, "requeued", fresh["id"])
    return fresh["id"]


def recover_requeues(policy, lane=None):
    """Queue again an interrupted primary that a restart cut off between its stop and its requeue.

    consume saves the interrupted status first and queues the new request after, so a controller killed
    in between leaves a primary that stopped for a restart reason with no successor and no recorded
    reason for none. With no unfinished primary left in the lane, a soak would start in its place. The
    same rules as requeue(): a refusal is recorded on the request, so this runs at most once."""
    for item in map(get, ids()):
        if (item["status"] == INTERRUPTED and item.get("runner") == "general" and not item.get("soak")
                and item.get("failure") in REQUEUE and not item.get("requeued_to")
                and not item.get("not_requeued")):
            try:
                if lane is not None and lane_of(item, owner=lane) != lane:
                    continue
            except LaneUnknown:
                continue
            requeue(policy, item)


# One lane per hardware class. The manager runs at most one request per lane at a time, each lane in
# FIFO order within the shared spool. A general request is in the lane of its manifest's target
# (arm64 Pi boards, or x86 slots); synthetic, issue 5 and issue 6 requests are always in the arm64
# lane. lane=None means no lane filter: every request, as one FIFO (tests and the single-lane callers).
ARM64, X86 = general_job.ARM64, general_job.X86
LANES = (ARM64, X86)


class LaneUnknown(ValueError):
    """The lane of a request cannot be worked out now: its workload is not readable, so it is not placed."""


def workload_lane(workload):
    """The lane of a registered general workload, or LaneUnknown. It is never guessed: an error here
    must not move a request to the other class's lane."""
    try:
        return ARM64 if general_job.on_pis(workload) else X86
    except (ValueError, KeyError, OSError) as error:
        raise LaneUnknown("The lane of %s cannot be read: %s" % (workload, type(error).__name__)) from error


_pin = threading.Lock()


def lane_of(item, owner=None):
    """The lane a request runs in. A request queued with a lane keeps it. Any other non-general request
    is arm64. A legacy general request (queued before lanes) is worked out from its manifest, and pinned
    once: only the lane it belongs to saves it, under a lock and after reading the record again, so no
    request is ever written by both lanes and its lane never changes. A manifest that cannot be read is
    LaneUnknown, except that the arm64 lane, which ends a request whose build it cannot pin, pins it
    arm64 (owner=ARM64). Without an owner nothing is written."""
    if item.get("lane") in LANES:
        return item["lane"]
    if item.get("runner") != "general":
        return ARM64
    try:
        lane = workload_lane(item["workload"])
    except LaneUnknown:
        if owner != ARM64:
            raise
        lane = ARM64
    if owner is None or lane != owner:
        return lane
    with _pin:
        current = get(item["id"])
        if current.get("lane") not in LANES:
            save(dict(current, lane=lane))
            return lane
        return current["lane"]


def unfinished(lane=None):
    out = []
    for item in map(get, ids()):
        if item["status"] in DONE:
            continue
        if lane is not None:
            try:
                mine = lane_of(item, owner=lane)
            except LaneUnknown:
                continue    # Not placed: no lane but arm64 may end it, and only by pinning it there.
            if mine != lane:
                continue
            if item.get("lane") not in LANES and item.get("runner") == "general":
                item = get(item["id"])   # pinned just now: read the record that carries the lane
        out.append(item)
    return out


def primaries(items):
    """The primaries among these requests in the order they run: the operator's priority (priorities.py),
    then FIFO."""
    return priorities.order(POOL, [i for i in items if not i.get("soak")])


def next_job(lane=None):
    """The first primary by priority and then FIFO; a soak ticket only when no primary is unfinished.
    With a lane, only that lane's requests count: a primary in the other lane never holds a soak back."""
    items = unfinished(lane)
    return next(iter(primaries(items)), None) or next((i for i in items if i.get("soak")), None)


SOAKS = priorities.SOAKS
STOPS = {"until-removed"}
# The one knob of x86 backfill (Alex, 2026-12-21): a top-level `"x86_backfill": false` in soaks.json turns it
# off, and the x86 lane's soaks wait for its primaries again as the Pi lane's do. Absent, or any other value,
# means on. It lives in the operator's file, not in code, so turning it off or on moves no request's pin.
X86_BACKFILL = "x86_backfill"


def x86_backfill():
    """True unless soaks.json says `"x86_backfill": false` at its top level. A file that is missing or bad
    also approves no soak at all, so it reads as on."""
    source = POOL / SOAKS
    if not source.is_file() or source.is_symlink():
        return True
    try:
        data = json.loads(source.read_bytes())
    except ValueError:
        return True
    return not (isinstance(data, dict) and data.get(X86_BACKFILL) is False)


def nomination(entry):
    """The identity of one approval, which its passes carry. A priority changed by priorities.set_soak
    keeps the approved value in nomination_priority, so the identity does not move."""
    if "nomination_priority" in entry:
        entry = dict(entry, priority=entry["nomination_priority"])
        del entry["nomination_priority"]
    return hashlib.sha256(json.dumps(entry, sort_keys=True).encode()).hexdigest()[:24]


def soak_entries():
    """The operator's approval file. No file means no soak; a bad file means no soak."""
    source = POOL / SOAKS
    if not source.is_file() or source.is_symlink():
        return [], None
    try:
        data = json.loads(source.read_bytes())
        entries = data["soaks"]
        if type(entries) is not list:
            raise TypeError
    except (ValueError, KeyError, TypeError):
        return [], "soaks.json is not a valid approval file"
    return [e for e in entries if isinstance(e, dict)], None


def lineage(identifier, jobs):
    """The request IDs of one requeue chain that contains identifier (itself alone when never requeued).
    Followed both ways over requeued_to and requeued_from, so it does not matter which link a nomination
    names or which one completed."""
    links = {}
    for j in jobs:
        for field in ("requeued_to", "requeued_from"):
            other = j.get(field)
            if isinstance(other, str):
                links.setdefault(j["id"], set()).add(other)
                links.setdefault(other, set()).add(j["id"])
    seen, todo = {identifier}, [identifier]
    while todo:
        for nxt in links.get(todo.pop(), ()):
            if nxt not in seen:
                seen.add(nxt)
                todo.append(nxt)
    return seen


def completed_primaries(name, manifest, jobs):
    """The one definition of a completed pass: the primary requests of this workload that completed under
    this manifest pin with no failed task. A request that completed with failed tasks
    (general_job.exhausted) is not one: resubmit it, and the pass that finishes the rest is. A soak needs
    one to start (soak_decision), and a primary without one interrupts a running soak (first_pass)."""
    return [j for j in jobs if j.get("runner") == "general" and j["workload"] == name and not j.get("soak")
            and j["status"] == "completed" and not j.get("failed_tasks")
            and json.loads((path(j["id"]) / "result").read_bytes()).get("manifest") == manifest]


def first_pass(item, jobs=None):
    """True for a general primary whose workload has no completed pass at its current registry pin (Alex,
    2026-12-22: "workloads without 1 compleeted pass interrupt it"). False when that cannot be told, or
    when the request was queued under another pin (it will be refused, not run)."""
    if item.get("runner") != "general" or item.get("soak"):
        return False
    try:
        pin = general_job.REGISTRY[item["workload"]]
    except (general_job.RegistryError, KeyError):
        return False
    if item.get("manifest") not in (None, pin):
        return False
    return not completed_primaries(item["workload"], pin, [get(k) for k in ids()] if jobs is None else jobs)


def first_pass_waiting(lane):
    """The ID of a first pass waiting in this lane, or None: what cuts a soak's wave short on the Pi lane
    (general_job.interruptible). One the operator has stopped is not waiting."""
    if not any(not i.get("soak") for i in unfinished(lane)):
        return None
    jobs = [get(k) for k in ids()]
    return next((i["id"] for i in unfinished(lane)
                 if first_pass(i, jobs) and not (path(i["id"]) / "stop").is_file()), None)


def soak_decision(policy, entry, jobs):
    """Return (request fields, None) when a new pass may start, else (None, reason)."""
    try:
        name, priority, issue, stop = entry["workload"], entry["priority"], entry["issue"], entry["stop"]
    except KeyError as missing:
        return None, "entry lacks " + str(missing)
    if type(priority) is not int or type(issue) is not int or issue < 1:
        return None, "priority and issue must be integers"
    try:
        registered = dict(general_job.REGISTRY.items())
    except general_job.RegistryError:
        return None, "registry file is invalid"
    if name not in registered:
        return None, "workload is not registered with the general runner"
    if entry.get("manifest") != registered[name]:
        return None, "manifest differs from the reviewed registry pin"
    try:
        pin = general_job.fingerprint(policy, name)
    except (OSError, ValueError, KeyError):
        return None, "workload is not approved or its bundle is not staged"
    mine = [j for j in jobs if j.get("runner") == "general" and j["workload"] == name]
    primary = completed_primaries(name, entry["manifest"], jobs)
    if entry.get("primary") is not None:
        # The entry names a request; a controller requeue of it (requeued_to / requeued_from) is the same
        # request resumed, so the completion of any link of the chain satisfies the entry.
        chain = lineage(entry["primary"], jobs)
        primary = [j for j in primary if j["id"] in chain]
    if not primary:
        return None, "awaiting a completed primary request for this workload and manifest"
    key = nomination(entry)
    passes = [j for j in mine if j.get("soak") and j.get("nomination") == key]
    # An interrupted pass is not a failed pass: it neither halts the entry nor counts as a pass, except
    # that an operator stop of a soak pass halts its entry like the operator's other decisions.
    # A pass that completed with failed tasks halts it as a failed pass does.
    if any((j["status"] == "failed" and j.get("failure") != "reviewed build changed") or j.get("failed_tasks")
           or (j["status"] == INTERRUPTED and j.get("failure") == "operator stop") for j in passes):
        return None, "a pass failed; edit or remove the entry to approve again"
    if isinstance(stop, dict) and set(stop) == {"passes"} and type(stop["passes"]) is int and stop["passes"] > 0:
        if sum(j["status"] == "completed" for j in passes) >= stop["passes"]:
            return None, "stop condition reached: passes"
    elif isinstance(stop, dict) and set(stop) == {"until"} and type(stop["until"]) in (int, float):
        if time.time() >= stop["until"]:
            return None, "stop condition reached: deadline"
    elif stop not in STOPS:
        return None, "stop must be {passes: N}, {until: EPOCH} or until-removed"
    # The soak fields a later public contract can carry: flag, pass number, stop rule,
    # primary request and paused (set by pause_soaks, cleared when the pass resumes).
    return dict(workload=name, build=pin, runner="general", soak=True, nomination=key,
                issue=issue, primary=primary[-1]["id"], priority=priority,
                soak_pass=len(passes) + 1, stop=stop, paused=False), None


def soak_turn(fields, index, jobs):
    """Where an eligible entry stands in its lane's soak order, from the request records alone.

    Priority orders only an entry's first pass in its nomination: an entry with no pass yet ranks
    (0, priority, file order), before every entry that has had one. After that the lane is round robin:
    (1, start of the entry's latest pass, file order), so the entry that has waited longest runs next and a
    tie goes to soaks.json order. A pass of any status counts as the entry's turn, an interrupted one
    included, and the latest pass is the newest request of the nomination. Nothing is held in memory: the
    order survives a controller restart because the records are the state."""
    started = [j["created"] for j in jobs if j.get("soak") and j.get("nomination") == fields["nomination"]]
    if not started:
        return (0, fields["priority"], index)
    return (1, max(started), index)


def soak_rank(rows, jobs):
    """The order of the eligible soak entries in each lane, as the scheduler will take them.

    rows are (file index, lane, fields) with the fields soak_turn reads (nomination, priority). The result
    maps each lane to its rows, first turn first. soak_due picks and numbers its entries from this, and the
    viewer lists the queue from it, so the two cannot drift. Pure: it reads no file."""
    lanes = {}
    for index, lane, fields in rows:
        lanes.setdefault(lane, []).append((soak_turn(fields, index, jobs), index, fields))
    return {lane: [(index, turn, fields) for turn, index, fields in sorted(queue, key=lambda row: row[0])]
            for lane, queue in lanes.items()}


def soak_due(policy, lane=None, beside=False):
    """Pick the soak whose turn it is in a lane. Log every skipped entry's reason on change.

    Within a lane, priority orders each entry's first pass and then the lane goes round robin (soak_turn).
    A soak waits only for a primary in its own lane, and an entry in the other lane never takes its turn.
    The status file reads the same whichever lane writes it: each entry is ranked among its own lane's.
    beside: the x86 backfill asks for the soak to run beside the lane's primary, so a primary does not
    make it wait; the pick is the same round-robin turn.
    """
    if not beside and any(not i.get("soak") for i in unfinished(lane)):
        return None
    entries, problem = soak_entries()
    jobs = [get(k) for k in ids()]
    status, ranked, labels = {}, [], {}
    if problem:
        status["file"] = problem
    for index, entry in enumerate(entries):
        fields, reason = soak_decision(policy, entry, jobs)
        label = f"{index}:{entry.get('workload')}"
        try:
            own = workload_lane(entry.get("workload")) if isinstance(entry.get("workload"), str) else ARM64
        except LaneUnknown:
            own = ARM64     # Only the label of the status line: a soak of an unreadable workload is refused above.
        if reason:
            status[label] = reason
        else:
            ranked.append((index, own, fields))
            labels[index] = label
    chosen = {}
    for own, queue in soak_rank(ranked, jobs).items():
        chosen[own] = dict(queue[0][2], lane=own)
        for place, (index, _, _) in enumerate(queue, 1):
            status[labels[index]] = "eligible" if place == 1 else f"eligible, turn {place}"
    text = json.dumps(status, sort_keys=True)
    log = POOL / "soak-status.json"
    if not log.is_file() or log.read_text() != text:
        atomic(log, text)
        with (POOL / "soak-log.jsonl").open("a") as out:
            out.write(json.dumps(dict(utc=time.time(), status=status), sort_keys=True) + "\n")
    if lane is not None:
        return chosen.get(lane)
    return next(iter(sorted(chosen.values(), key=lambda f: f["priority"])), None)


def start_soak(policy, lane=None, beside=False):
    """Each pass is a new request ID. A completed ticket is never run again."""
    fields = soak_due(policy, lane, beside)
    if not fields:
        return None
    (POOL / "requests").mkdir(mode=0o700, exist_ok=True)
    identifier = str(time.time_ns()) + "-" + secrets.token_hex(6)
    path(identifier).mkdir(mode=0o700)
    save(dict(id=identifier, status="queued", created=time.time(), attempts=0, **fields))
    return get(identifier)


def pause_soaks(current):
    """A primary holds back the soaks of its own lane only: the other lane's boards are not its. A first
    pass also stops the tasks that a manager restart cut loose from the soak's last wave."""
    try:
        mine = lane_of(current)
    except LaneUnknown:
        return
    for item in unfinished(mine):
        if item.get("soak") and item["status"] == "running" and item["id"] != current["id"]:
            if not item.get("paused"):
                item.update(paused=True, paused_at=time.time(), paused_for=current["id"])
                save(item)
            try:
                general_job.pause(item["id"] + "-" + str(item["attempts"]), item["workload"],
                                  **(dict(stop=True) if first_pass(current) else {}))
            except (OSError, ValueError, KeyError, RuntimeError):
                pass  # The cache cleanup is retried at the next primary; the wave ledger is untouched.


def publish(job, folder):
    """A terminal result is the immutable winner for this request."""
    stow.halt(folder)   # The last slice can save the last verdict and the step complete before beside() sees it end.
    result = path(job["id"]) / "result"
    source = folder / "summary"
    summary = json.loads(source.read_bytes())
    if job.get("runner") == "general":
        general_job.validate(summary, job["workload"])
    elif job["workload"] == kg7hf.WORKLOAD:
        kg7hf.validate(summary)
    elif job["workload"] == matrix_job.WORKLOAD:
        matrix_job.validate(summary)
    elif (job["workload"] != SYNTHETIC or summary["accepted"] != 1024
          or summary["streams"] != 2048 or summary["missing"] or summary["scheduled_workers"] < 2):
        raise ValueError("Insufficient acceptance evidence")
    try:
        os.link(source, result)
    except FileExistsError:
        if not os.path.samefile(source, result):
            raise ValueError("Conflicting completed request") from None
    job.update(status="completed", finished=time.time())
    failed = summary.get("failed_tasks") if job.get("runner") == "general" else None
    if failed:
        # Completed with failed tasks: the count on the record (./fleet jobs, the viewer), the tasks and
        # reasons in the result; its receipts are indexed for a resubmission (stow.partial).
        job["failed_tasks"] = len(failed)
    save(job)
    if failed and not job.get("soak"):
        try:
            job["stowed"] = stow.stow(job)
            save(job)
        except Exception as error:      # noqa: BLE001  never masks the verdict; sources rebuild the index
            job["stowed"] = type(error).__name__
            save(job)


def release_general(job):
    """Clear a general request's worker RAM cache on a terminal path. Never masks the verdict."""
    if job.get("runner") != "general" or not job.get("attempts"):
        return
    stow.halt(POOL / "jobs" / (job["id"] + "-" + str(job["attempts"])))   # Crediting beside it ends first.
    try:
        # Every terminal path: any wave still unchecked was cut loose by a restart, so stop its tasks.
        left = general_job.release(job["id"] + "-" + str(job["attempts"]), orphans=True)
    except Exception as error:  # Recorded; the failure verdict stands either way.
        left = type(error).__name__
    job["unconfirmed_cleanup"] = left
    try:
        job["stowed"] = stow.stow(job)  # Receipts stay in place, indexed for a later resume.
    except Exception as error:  # Never masks the verdict; a resume rebuilds the index from the ledger.
        job["stowed"] = type(error).__name__
    save(job)


def draining(item):
    """How many units an x86 request still has running, serviced here without launching. A stop, a
    changed build and the restart limit end such a request only when it is zero, so the tasks that
    finish meanwhile are credited (their receipts are verified and accepted, and stow.py lists them)
    and nothing that was running is thrown away. Zero for every other request."""
    if item.get("runner") != "general" or not item.get("attempts"):
        return 0
    if item.get("lane") != X86:     # The lane the request was placed in; its job file may no longer match.
        return 0
    lane = general_job.x86_class()
    return lane.drain(item["id"] + "-" + str(item["attempts"]), item["workload"])


def hands_over(item):
    """An x86 primary stopped by a changed build or the restart limit does not hold its lane while its
    units run for hours: it is interrupted and requeued at once, and the lane goes on with the successor.
    The units stay in the ledger, are serviced and accepted in this request's own folder, and the
    successor skips those tasks and credits them as they land (x86_lane.inherit). A soak is not requeued,
    so it drains as before, and an operator stop drains in every case."""
    return item.get("runner") == "general" and not item.get("soak") and item.get("lane") == X86


def apply_stops(lane=None, but=None, untouched=False):
    """End every request the operator stopped. Runs at the start of each pass, under the lane's lock.
    Returns the IDs of x86 requests that are stopped but still draining: no new task starts for them,
    and they end at the pass that finds nothing of theirs running. but: a request that is dispatching now
    (PiSession): it ends once its waves in flight are in. untouched: end only the requests that never
    reached a board; the others need a cleanup play, which must not run beside a dispatch."""
    held = set()
    for item in unfinished(lane):
        if item["id"] == but or (untouched and item.get("attempts")):
            continue
        marker = path(item["id"]) / "stop"
        if not marker.is_file():
            continue
        if item.get("runner") != "general":
            marker.unlink(missing_ok=True)  # ./fleet stop refuses these; a stray marker is not a stop.
            print("Ignored a stop marker on a non-general request", item["id"], flush=True)
            continue
        if item["status"] == "running" and (POOL / "jobs" / (item["id"] + "-" + str(item["attempts"]))
                                            / "summary").is_file():
            continue  # Already complete: consume publishes it.
        if item["status"] == "running" and draining(item):
            held.add(item["id"])
            continue
        item.update(status=INTERRUPTED, failure="operator stop", finished=time.time())
        save(item)
        release_general(item)
    return held


SESSION_CHECK = 60   # Seconds between two checks of the running build while a Pi request dispatches.


class PiSession:
    """The manager's live view of one Pi request while general_flow.Flow dispatches it: what a pass would
    have re-read between two waves, read while the waves overlap. `live` is manage.PiFlow."""

    def __init__(self, live, policy, job, clock=time.monotonic):
        self.live, self.policy, self.job, self.clock = live, policy, job, clock
        self.next_build = clock()

    def state(self):
        state = self.live.state()
        tolerance.note(state, "dispatch")   # The only scheduler path that uses tolerated boards.
        return state

    def facts(self, name):
        return self.live.facts(name)

    def tolerated(self):
        return tolerance.marked()

    def yield_reason(self):
        """Why no new task may start now, or None. What runs finishes; the next pass acts on it."""
        identifier = self.job["id"]
        if (path(identifier) / "stop").is_file():
            return "operator stop"
        if self.job.get("soak"):
            if any(not i.get("soak") for i in unfinished(ARM64)):
                return "a primary is waiting"
        else:
            head = next_job(ARM64)
            if head and head["id"] != identifier:
                return "another primary is now first"
        if self.live.held():
            return "the operator holds Pi dispatch"
        if self.live.lock_wanted():
            return "a command wants the controller lock"
        if self.clock() >= self.next_build:
            return self.stale()
        return None

    def credit(self, root, wake=None):
        """Crediting stowed receipts beside the flow, in its own thread (stow.beside). True when done."""
        return stow.beside(self.job, root, tolerance.marked, wake=wake)

    def fault_drain(self):
        """Count a drain for a fault that persists on the request record; how many in a row."""
        self.job["fault_drains"] = self.job.get("fault_drains", 0) + 1
        save(self.job)
        return self.job["fault_drains"]

    def progressed(self):
        """A receipt was accepted: the fault drains are not in a row."""
        if self.job.pop("fault_drains", None) is not None:
            save(self.job)

    def stale(self):
        """Why this build may start nothing more, or None. Read before every wave."""
        self.next_build = self.clock() + SESSION_CHECK
        try:
            changed = general_job.fingerprint(self.policy, self.job["workload"]) != self.job["build"]
        except general_job.RegistryError:
            return "the registry file is invalid"
        except (OSError, ValueError, KeyError):
            changed = True
        if changed or not self.live.released(self.policy):
            return "reviewed build changed"
        return None

    def chores(self, busy, claim, unclaim):
        """What may run beside the dispatch: stops of requests that never reached a board, the Pi
        reconciliation and swap recovery. A stop or a pause that cleans boards waits for the pass between
        dispatches, when no board is running a task. A fault waits for the next round."""
        for work in (lambda: apply_stops(ARM64, but=self.job["id"], untouched=True),
                     lambda: self.live.chores(busy, claim, unclaim)):
            try:
                work()
            except Exception as error:      # noqa: BLE001  never stops the dispatch
                print("Chore deferred", type(error).__name__, str(error)[:200], flush=True)


def consume(policy, state, audit, run, lane=None, live=None):
    """Called under the lane's lock (the workload lock for arm64). No request can choose code or a target.
    With a lane, only that lane's requests are considered.

    On the x86 lane the primaries run side by side (side_by_side). On the Pi lane one primary runs at a
    time, the first by priority; it pauses its soaks, and a first pass cuts a soak's wave short. live
    (manage.PiFlow) makes a Pi general request dispatch continuously."""
    held = apply_stops(lane)
    recover_requeues(policy, lane)
    job = next_job(lane) or start_soak(policy, lane)
    if not job:
        return
    if lane == X86 and not job.get("soak"):
        side_by_side(policy, held)
        return
    if lane == ARM64 and not job.get("soak"):
        stand_down(job)
    beside = backfills(job, lane)
    first = (lane in (None, X86) and job["id"] not in held and job.get("lane") == X86
             and first_pass(job))
    wants = [] if beside or first else None
    # A head that is stopped and draining launches nothing of its own, so the room it leaves is backfilled.
    stepped = job["id"] in held or advance(policy, state, audit, run, job, wants=wants, pause=not beside,
                                           live=live)
    if first and stepped and wants:
        preempt_x86(job["id"], wants)
    if beside and stepped:
        backfill(policy, held, wants)


def side_by_side(policy, held):
    """One pass over the x86 lane's primaries, in priority and then FIFO order, then one soak.

    The first has all the free capacity. Each later one plans only into what those ahead of it left and
    could not use: its step gets their unplaced tasks (claims) and starts nothing on a host where one of
    them would fit if the lower-ranked units there were gone (x86_lane.LaneRoute.holds_back), shortest
    task first. So a large task of an earlier request waits at most for the units already running on a
    host, never for new ones. A later request that is still queued starts only when its smoke task has
    room; until then it keeps its place and claims that room from those behind it.

    A first pass, wherever it stands, stops the soak units whose room its unplaced tasks need
    (preempt_x86), except on a host claimed by a request ahead. Primaries never stop each other. Each
    request fails, stops, drains and is requeued by itself: an error in one is raised after the others
    have had their step. A request still crediting stowed receipts steps like any other: the tasks not
    judged yet are not planned and claim no room, so those behind it step too."""
    queue = primaries(unfinished(X86))
    claims, above, failure = [], [], None
    stepped_any = beside_any = False
    for place, job in enumerate(queue):
        key = job["id"]
        try:
            beside = backfills(job, X86)
            beside_any = beside_any or beside
            first = key not in held and job.get("lane") == X86 and first_pass(job)
            wants = [] if beside or first or len(queue) > 1 else None
            waiting = False
            if key in held:
                stepped = True
            elif place and job["status"] == "queued" and not startable(job, claims, wants):
                stepped, waiting = None, True
            else:
                stepped = advance(policy, {}, None, None, job, wants=wants,
                                  beside=list(claims) if place else None, pause=not beside)
            stepped_any = stepped_any or bool(stepped)
            if first and wants and (stepped or waiting):
                preempt_x86(key, wants, **(dict(ahead=list(claims)) if place else {}))
            above.append(key + "-" + str(get(key)["attempts"] + (1 if waiting else 0)))
            for want in wants or ():
                claims.append(dict(want, ahead=list(above)))
        except Exception as error:      # noqa: BLE001  the request's own record says what ended it
            if failure is not None:
                print("Primary deferred", key, type(error).__name__, flush=True)
            failure = failure or error
    if beside_any and stepped_any:
        backfill(policy, held, claims)
    if failure is not None:
        raise failure


def startable(job, claims, wants):
    """True when a queued primary that is not first in line may start now. When it may not, `wants` gets
    the room it claims from the requests behind it. A request that cannot be judged here (a changed
    registry pin, a task no host can hold) starts, and advance says what is wrong with it."""
    try:
        ready, claim = general_job.x86_class(lane=True).room_for(
            job["workload"], job["id"] + "-" + str(job["attempts"] + 1), list(claims))
    except Exception as exc:    # noqa: BLE001
        print("Start check deferred", job["id"], type(exc).__name__, flush=True)
        return True
    if not ready:
        wants[:] = claim
    return ready


def stand_down(head):
    """A priority change put another Pi primary ahead of a running one, between two waves: the one left
    behind clears its workers' RAM cache, as a paused soak does. It stays running with its ledger and
    attempt, and goes on when it is first again."""
    for item in unfinished(ARM64):
        if (item["id"] != head["id"] and not item.get("soak") and item.get("runner") == "general"
                and item["status"] == "running" and item["attempts"]):
            try:
                general_job.pause(item["id"] + "-" + str(item["attempts"]), item["workload"])
            except (OSError, ValueError, KeyError, RuntimeError):
                pass    # Tried again at the next pass of the one ahead.


def preempt_x86(identifier, wants, ahead=None):
    """Stop the soak units that hold room this first pass's unplaced tasks can really use
    (x86_lane.preempt). ahead: the claims of the primaries before it, whose hosts are not its to clear. A
    fault here is logged and costs neither request its pass: the units stay in the ledger and the next
    pass looks again."""
    job = get(identifier)
    soaks = {j["id"] + "-" + str(j["attempts"]) for j in map(get, ids()) if j.get("soak")}
    try:
        general_job.x86_class(lane=True).preempt(identifier + "-" + str(job["attempts"]), job["workload"], wants,
                                                 soaks, **(dict(ahead=ahead) if ahead else {}))
    except Exception as exc:    # noqa: BLE001
        import traceback
        print("Preemption deferred", identifier, type(exc).__name__, flush=True)
        print("".join(traceback.format_exception(exc)), end="", flush=True)


def backfills(job, lane):
    """True when a soak runs beside this head this pass: an x86 general primary, with the knob on."""
    if job.get("soak") or job.get("runner") != "general" or lane not in (None, X86):
        return False
    try:
        if lane_of(job) != X86:
            return False
    except LaneUnknown:
        return False
    return x86_backfill()


def backfill(policy, held, wants):
    """Start or continue one x86 soak beside the head primary, after the primary's step, in the same pass.

    The soak is the lane's unfinished soak request if there is one (a pass already queued, running or
    paused), else the entry whose round-robin turn it is (soak_due, beside the primary). It is the same
    request a soak is today: an operator stop drains it (held: no new task), a pin change drains it, and
    it is never requeued. Its step plans only into the capacity the primary's step left, never a host one
    of the primary's unplaced tasks (wants) could use but for the soak (x86_lane.LaneRoute.holds_back),
    shortest task first. A fault in the soak's step is recorded on the soak by advance and logged here; it
    never costs the primary its pass."""
    soak = (next((i for i in unfinished(X86) if i.get("soak")), None)
            or start_soak(policy, X86, beside=True))
    if not soak or soak["id"] in held:
        return
    try:
        advance(policy, {}, None, None, soak, beside=wants)
    except Exception as exc:    # noqa: BLE001  the soak's own ledger already says what ended it
        import traceback
        print("Backfill deferred", soak["id"], type(exc).__name__, flush=True)
        print("".join(traceback.format_exception(exc)), end="", flush=True)


def advance(policy, state, audit, run, job, wants=None, beside=None, pause=True, live=None):
    """One pass of one request. True when the request took a step and goes on (its step returned None);
    False when it is still crediting stowed receipts and cannot dispatch meanwhile; None when it did not step (published, ended, handed
    over, or too few boards). wants and beside go to an x86 step (x86_lane.submit): wants is filled with
    a primary's unplaced tasks, beside holds those of the requests ahead of this one.
    pause: False for a head whose lane's soaks run beside it."""
    if not job.get("soak"):
        if pause:
            pause_soaks(job)
    elif job.get("paused"):
        job.update(paused=False)  # Resumes at its next wave; general_job.submit drops the marker.
        save(job)
    key = job["id"]
    if job["status"] == "running":
        # A previous controller instance released the lock before returning a verdict.
        prior = POOL / "jobs" / (key + "-" + str(job["attempts"]))
        if (prior / "summary").is_file():
            publish(job, prior)
            return
    general = job.get("runner") == "general"
    matrix = job["workload"] == matrix_job.WORKLOAD and not general
    replay = job["workload"] == kg7hf.WORKLOAD and not general
    try:
        pin = (general_job.fingerprint(policy, job["workload"]) if general else
               matrix_job.fingerprint(policy) if matrix else
               kg7hf.fingerprint(policy) if replay else build(policy))
    except general_job.RegistryError:
        raise  # A bad registry file is not a build change: defer, leave the request as it is.
    except (OSError, ValueError, KeyError):
        pin = None
    known = general or job["workload"] in (SYNTHETIC, kg7hf.WORKLOAD, matrix_job.WORKLOAD)
    if not pin or job["build"] != pin or not known:
        # A workload the controller does not know is a refusal; a known one whose build moved is interrupted.
        if known and job["status"] == "running" and not hands_over(job) and draining(job):
            return  # Tasks of this request are still running: let them finish and be credited first.
        job.update(status=stop_status(job, "reviewed build changed") if known else "failed",
                   failure="reviewed build changed")
        save(job)
        release_general(job)
        if known:
            requeue(policy, job)
        return
    if job["attempts"] >= 3:
        if job["status"] == "running" and not hands_over(job) and draining(job):
            return
        job.update(status=stop_status(job, "controller restart limit"), failure="controller restart limit")
        save(job)
        release_general(job)
        requeue(policy, job)
        return
    if not general:
        # Only the general runner carries power tolerance to its worker and verifier.
        # Other workloads never see a marked board that is admitted only by tolerance.
        state = {n: v for n, v in state.items() if not tolerance.tolerated(n) or power_ok(v[1])}
    ready = sum(s == "ready" for s, _ in state.values())
    # A general workload whose manifest targets another architecture runs only on that class's
    # slots, which its route admits itself; Pi readiness and power tolerance do not apply.
    pis = not general or general_job.on_pis(job["workload"])
    if replay:
        if ready < 8 or ready != len(state):
            return
        run = kg7hf.submit
    elif pis and ready < 2:
        return
    if matrix:
        run = matrix_job.submit
    if general and pis:
        tolerance.note(state, "dispatch")  # The only scheduler path that uses tolerated boards.
        run = functools.partial(general_job.submit, name=job["workload"], tolerated=tolerance.marked(),
                                **(dict(preempt=functools.partial(first_pass_waiting, ARM64))
                                   if job.get("soak") else {}),
                                **(dict(flow=PiSession(live, policy, job)) if live else {}))
    elif general:
        # x86: one step of continuous dispatch (x86_lane), not a wave to the end. The backfill arguments
        # are passed only when set, so the step is called exactly as before without them.
        extra = {k: v for k, v in (("wants", wants), ("beside", beside)) if v is not None}
        run = functools.partial(general_job.x86_class().submit, name=job["workload"], **extra)
    waves = matrix or general
    if not waves or job["status"] != "running":
        job.update(status="running", attempts=job["attempts"]+1, started=time.time())
        save(job)
    folder = POOL / "jobs" / (key + "-" + str(job["attempts"]))
    try:
        # x86 steps and the Pi flow dispatch while crediting goes on in its own thread (stow.beside), leaving
        # out the tasks not judged yet. The Pi flow starts it after its first landing; here budget 0 only fixes
        # the candidates before anything is planned. A Pi wave without a flow cannot, so it waits for all of it.
        beside_credit = general and (not pis or live is not None)
        if general and not job.get("soak"):
            if not pis:
                stow.beside(job, folder, tolerance.marked, still=lambda: not stow.stop_requested(key))
            elif not stow.credit(job, folder, tolerated=tolerance.marked(),
                                 **(dict(budget=0) if beside_credit else {})) and not beside_credit:
                return False  # Still re-verifying stowed receipts; continue at the next call.
        result = run(state, audit, folder_name=folder.name)
        if waves and result is None:
            return True  # Resume at the next wave with the same private ledger.
        publish(job, folder)
    except general_job.RegistryError:
        raise  # A bad registry file refuses work but does not fail the request; it resumes once fixed.
    except Exception as error:
        # The class name tells stow.py an evidence failure (InvalidEvidence) from any other stop.
        job.update(status=stop_status(job, type(error).__name__), failure=type(error).__name__,
                   failure_reason=str(error)[:140], finished=time.time())
        save(job)
        release_general(job)
        raise

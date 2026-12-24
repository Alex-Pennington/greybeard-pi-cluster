"""Continuous dispatch for the x86 lane: free slots fill as tasks finish.

general_job.submit plans one wave, runs it to the end and reconciles it, so a wave waits for its
slowest task and the x86 lock is held for hours. This module replaces that loop for an x86_64
manifest with a step the lane repeats every few seconds (spool.consume, under the lane lock):

1. Service what is running. Every task runs detached (the gate forks, the relay keeps the receipt
   in a file on the host). Each step polls the units that are due, fetches a finished receipt,
   verifies and accepts it at once (general_job.verify, accept) and frees its slot.
2. Plan the free slots with the same rules as a wave (general_job.plan_wave: smoke first, longest
   timeout first, never a board the task used, host memory and disk admission). Running tasks count
   against each host: their declared peaks and scratch come off its budget, and the host's slots they
   hold are not offered again.
3. Take the x86 lock only now, audit the chosen hosts live, launch the new tasks, release the lock.
   Polls and receipt checks hold no x86 lock, so `apply`, `probe` and `refresh` run between steps.

A wave folder is a launch batch: `plan` names what the step launched, each slot leaves WORKER.detached
(its unit), WORKER.zip (its receipt) and WORKER.result (its per-task verdict, the part of reconcile_wave's
`checked` that belongs to it). The batch's `checked` is written when every slot has a result, in the shape
reconcile_wave wrote, so stow.py, the viewer and general_job.summarize read it unchanged. The launched
units are also listed in `inflight/` under the x86 base: the one place that says which units the lane runs,
for memory accounting across requests, apply (which refuses a host with a unit in flight) and the probe
cross-check (vouched).

A host that cannot run a request's workload is dropped from that request only (judge_hosts): its name is kept
in the request's `unsuited` file, and its failures there are read as lost slots (without_unsuited).
"""
import collections
import concurrent.futures
import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import signal
import subprocess
import sys
import time
import traceback
import zipfile

import general_job
import x86
import x86_book
import x86_general
import x86_hosts

SLOT = x86_general.SLOT
STEP_THREADS = 16
BIG = 1 << 40
UNSUITED_FAILURES = 2       # Failed attempts, with no accepted receipt, that drop a host from a request.
# unit -> dict(blind, gone, due): what the polls of one unit remember between steps. One per process: a
# Route is made afresh at every step, and a memo kept on it would forget the contact and inactivity
# clocks each time, so no unit would ever be given up on.
MEMO = {}
# The requests that stepped in this pass, in pass order: folder -> dict(name, beside: the claims ahead of it,
# job: its spool record, flying: its units in flight after the step). The lane tends them between the other requests' steps and after the pass (tend, keep_dispatching): a pass
# over several requests takes tens of seconds, and a finished task's slot must not wait for it.
TEND = {}
TENDING = []        # Not empty while a tending step runs: that step tends nothing itself.
TEND_SECONDS = 30
TEND_GAP = 1.0
# Consecutive steps in which the handling of one unit (or of one batch folder) raised something unexpected.
# Such an error is logged and the step goes on: the unit and its ledger entry stay and the next step tries
# again. After RETRY_LIMIT in a row the unit is given up as lost, without an attempt charged.
FAILS = {}
RETRY_LIMIT = 10
# Poll timing and lane pacing: only when a unit is next looked at, never what is concluded from it (the contact,
# inactivity and overrun clocks are all in seconds). POLL_MIN is the shortest gap between polls of one unit,
# PACE_MIN between lane passes. EXPECT: workload -> the wall seconds of its latest verified receipts.
POLL_MIN = 3.0
PACE_MIN = 2.0
PACE_STALE = 60.0       # A due time this far past belongs to a unit nobody is polling: it paces nothing.
CREDITING = set()       # Requests whose last step left stowed receipts to judge (pace).
# A host held by the hooks check alone is probed again after these many seconds, the last one repeating
# (recheck_held). HELD: host -> (re-probes made, clock time the next is due).
HELD_BACKOFF = (5.0, 10.0, 20.0, 60.0)
HELD = {}
REFRESH_RETRY_SECONDS = 30      # How long a skipped scheduled refresh retries while such a host is held.
REFRESH_RETRY_GAP = 3
EXPECT = {}
EXPECT_KEEP = 16
# (workload, host) -> (cpu seconds, wall seconds) of its latest verified receipts there: what share of a CPU
# one of its tasks uses (cpu_share). Fewer than SHARE_MIN of them say nothing: such a task counts a whole CPU.
SHARES = {}
SHARE_KEEP = 32
SHARE_MIN = 4
SHARE_FLOOR = 0.25      # A receipt's figures come from the slot: they never make a task count less than this.
SHARE_LIGHT = 0.7       # A workload that uses more than this counts a whole CPU and never shares one.
# (workload, host) -> the highest share a full window showed. Tasks that compete for a CPU show less than they
# need, which would let in more of them, so the share in use never falls below it while the manager runs.
SHARE_PEAK = {}
# CLOSED: batch folder -> (identity, plan, results, workers, preempted) of a batch with a `checked` file, which
# is never written again. A large request has thousands, and every step reads them all.
CLOSED = {}
CLOSED_MAX = 100000
# One SSH session that polls, fetches or discards several units of one host: the gate's own long modes, run
# from its own source (argv[1]) once per unit, in place of one session per unit and mode. argv: gate source,
# "poll" or "discard", a byte budget for receipts, units. It prints for each unit one JSON line {unit, rc,
# size, active, n} and then n receipt bytes (n is 0 when there is none, or none left in the budget: the
# controller then fetches it by itself). A unit the gate refuses is left out and polled by itself.
SWEEP = """import io, json, sys
ns = {"__name__": "x86_gate"}
exec(compile(sys.argv[1], "x86_gate", "exec"), ns)
real = sys.stdout

def gate(*argv):
    box = io.TextIOWrapper(io.BytesIO(), encoding="utf-8", write_through=True)
    sys.stdout = box
    try:
        ns["long_main"](list(argv))
        return box.buffer.getvalue()
    finally:
        sys.stdout = real

mode, left = sys.argv[2], int(sys.argv[3])
for unit in sys.argv[4:]:
    try:
        head, data = dict(rc=None, size=None, active=False), b""
        if mode == "discard":
            gate("discard", unit)
        else:
            head = json.loads(gate("poll", unit, unit))
            if head["rc"] is not None and head["size"] and head["size"] <= left:
                data = gate("fetch", unit)
                left -= len(data)
    except (Exception, SystemExit):
        continue
    real.buffer.write(json.dumps(dict(head, unit=unit, n=len(data))).encode() + b"\\n" + data)
    real.buffer.flush()
"""
SWEEP_BYTES = 32 << 20      # Receipt bytes one session carries; above it a receipt has its own session.
SWEEP_UNITS = 64
BLIND = object()            # The session that should have answered for a unit failed.


def poll_gap(age, seconds, expected=None):
    """Seconds until a unit `age` seconds old is looked at again. Early for short tasks, backing off with age up
    to x86.POLL_SECONDS (LONG_POLL_SECONDS for a task over an hour); with an expected run time, one look just
    before it rather than many on the way there."""
    cap = x86.LONG_POLL_SECONDS if seconds > general_job.NO_RETRY_SECONDS else x86.POLL_SECONDS
    early = 0.9 * expected - age if expected else 0
    return min(cap, max(POLL_MIN, early if early > 0 else age / 5))


def expected_seconds(workload):
    """The median wall time of the workload's latest verified receipts, or None. A receipt's figure comes from
    the slot, so it only ever moves a poll within poll_gap's bounds."""
    seen = sorted(EXPECT.get(workload, ()))
    return seen[len(seen) // 2] if seen else None


def observe(workload, wall):
    if type(wall) in (int, float) and 0 <= wall < 1e7:
        EXPECT.setdefault(workload, collections.deque(maxlen=EXPECT_KEEP)).append(wall)


def observe_cpu(workload, host, cpu, wall):
    if not (all(type(v) in (int, float) and 0 <= v < 1e7 for v in (cpu, wall)) and wall > 0):
        return
    key = (workload, host)
    seen = SHARES.setdefault(key, collections.deque(maxlen=SHARE_KEEP))
    seen.append((cpu, wall))
    if len(seen) == SHARE_KEEP or (len(seen) >= SHARE_MIN and measured(seen) > SHARE_LIGHT):
        SHARE_PEAK[key] = max(SHARE_PEAK.get(key, 0.0), measured(seen))


def measured(seen):
    """CPU seconds over wall seconds, so a long task weighs more than a short one."""
    return sum(c for c, _ in seen) / sum(w for _, w in seen)


def cpu_share(workload, host):
    """The part of one CPU a task of the workload counts for on this host: SHARE_FLOOR to SHARE_LIGHT for a
    light one, else 1. 1 until SHARE_MIN receipts have come in."""
    seen = SHARES.get((workload, host), ())
    if len(seen) < SHARE_MIN:
        return 1.0
    share = max(SHARE_FLOOR, measured(seen), SHARE_PEAK.get((workload, host), 0.0))
    return share if share <= SHARE_LIGHT else 1.0


def cpu_fits(shares, share, cpus):
    """True when a task counting `share` may join running tasks that count `shares` on a host with `cpus`.
    Below one task per CPU always. Above it only when every one is light and together they fit the CPUs: slot
    N is pinned to CPU N modulo the CPUs, so a task that needs a whole CPU must not have a neighbour there."""
    if len(shares) < cpus:
        return True
    return max([share, *shares]) < 1 and sum(shares) + share <= cpus + 1e-6


def record(folder_name):
    """The spool record of the request whose attempt this folder is, while that attempt runs: None once it
    is stopped, paused or ended."""
    try:
        import spool
        ident, attempt = folder_name.rsplit("-", 1)
        job = spool.get(ident)
        if (job["status"] != "running" or str(job["attempts"]) != attempt or job.get("paused")
                or (spool.path(ident) / "stop").is_file()):
            return None
        return job
    except (OSError, ValueError, KeyError, TypeError):
        return None


def flying_of(folder_name, units=None):
    return [u for u, e in (inflight() if units is None else units).items() if e["request"] == folder_name]


def next_due(folder_name, units=None):
    """When TEND's request wants its next step: at once (0) when something else collected one of its
    receipts since its last step, else when its first unit is due a poll; None with nothing to wait for."""
    mine = flying_of(folder_name, units)
    if len(mine) < TEND[folder_name]["flying"]:
        return 0.0
    return min((MEMO.get(u, {}).get("due", 0.0) for u in mine), default=None)


def tend(clock=time.monotonic):
    """Step again each request of this pass that has a slot to collect, so a finished task's slot has new
    work without waiting for the rest of the pass. A step is the whole step: poll, judge, plan, live audit,
    launch. A request is tended only while its spool record is the one it stepped under: any change to it
    is for the next pass to judge. An error drops it from TEND; its next pass meets it and records it."""
    if TENDING:
        return
    for folder_name in list(TEND):
        entry = TEND.get(folder_name)
        if entry is None:
            continue
        job = record(folder_name)
        if job is None or job != entry["job"]:
            TEND.pop(folder_name)
            continue
        due = next_due(folder_name)
        if due is None or due > clock():
            continue
        TENDING.append(folder_name)
        try:
            beside = entry["beside"]
            submit(None, None, folder_name, entry["name"], beside=None if beside is None else list(beside))
        except Exception as exc:    # noqa: BLE001
            TEND.pop(folder_name, None)
            deferred("tend " + folder_name, exc)
        finally:
            TENDING.clear()


def keep_dispatching(clock=time.monotonic, sleep=time.sleep):
    """The end of a pass: for TEND_SECONDS, tend as units fall due. It ends sooner when nothing it tends
    is in flight. The bound is how long a new request, or one with nothing running, waits for a pass."""
    end = clock() + TEND_SECONDS
    while TEND:
        units = inflight()
        due = [d for d in (next_due(f, units) for f in TEND) if d is not None]
        now = clock()
        if globals().get("CREDITING"):     # Stowed receipts are judged a slice a pass: pass again at once.
            break
        if not due or max(min(due), now + TEND_GAP) > end:
            break
        sleep(max(TEND_GAP, min(due) - now))
        tend(clock)
    TEND.clear()


def tending(paced):
    """pace, after this pass's requests have been tended (keep_dispatching)."""
    def run(default, clock=time.monotonic, sleep=time.sleep):
        keep_dispatching(clock, sleep)
        return paced(default, clock)
    return run


@tending
def pace(default, clock=time.monotonic):
    """Seconds the lane should wait before its next pass: until the first unit in flight is due a poll or the
    first held host a re-probe (recheck_held), between
    PACE_MIN and `default`. A unit this process has not polled yet, one marked to be looked at at once (a stop
    still under way) and one long overdue pace nothing."""
    if CREDITING:           # A request is re-verifying stowed receipts a slice a pass: come back at once.
        CREDITING.clear()
        return min(PACE_MIN, default)
    now = clock()
    floor = max(0.0, now - PACE_STALE)
    due = [m["due"] for m in (MEMO.get(u) for u in inflight()) if m and m["due"] > floor]
    due += [at for _, at in HELD.values() if at > floor]
    return max(min(PACE_MIN, default), min(default, min(due) - now)) if due else default


def sweep(route, rec, mode, units):
    """{unit: (state, receipt bytes)} from one session (SWEEP). A unit that is missing was not answered for and
    is left to its own session. {unit: BLIND} for all when the session itself failed (ssh, or a timeout)."""
    argv = ["/usr/bin/python3", "-I", "-B", "-c", SWEEP, x86.gate_source(), mode, str(SWEEP_BYTES), *units]
    try:
        rc, out = route.run(rec, argv, timeout=120 if mode == "poll" else 40)
    except (OSError, subprocess.SubprocessError):
        return dict.fromkeys(units, BLIND)
    if rc == 255:
        return dict.fromkeys(units, BLIND)
    found, at = {}, 0
    with contextlib.suppress(ValueError, KeyError, TypeError):
        while at < len(out):
            end = out.index(b"\n", at)
            head = json.loads(out[at:end])
            unit, size = head["unit"], head["n"]
            general_job.require(unit in units and type(size) is int and 0 <= size <= len(out) - end - 1
                                and type(head["rc"]) in (int, type(None)), "Sweep reply")
            at = end + 1 + size
            found[unit] = (dict(rc=head["rc"], size=head["size"], active=head["active"]), out[end + 1:at])
    return found


def by_host(pairs):
    """{host: [units]} of (host, unit) pairs, in chunks no longer than SWEEP_UNITS."""
    hosts = collections.defaultdict(list)
    for host, unit in pairs:
        hosts[host].append(unit)
    return [(h, u[i:i + SWEEP_UNITS]) for h, u in sorted(hosts.items()) for i in range(0, len(u), SWEEP_UNITS)]


def together(fn, items):
    """fn over items side by side: one thread for each, at most STEP_THREADS. Hosts answer together."""
    if not items:
        return []
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(STEP_THREADS, len(items))) as pool:
        return list(pool.map(fn, items))


class Outlived(OSError):
    """A detached slot still running past its limits: stopped and lost, not retried."""


class NeverStarted(OSError):
    """A unit the host never showed running and that left no result: the launch was cut off (the controller
    died between the record and the launch). Lost with no attempt charged."""


def deferred(what, exc):
    print("Lane deferred", what, type(exc).__name__, flush=True)
    print("".join(traceback.format_exception(exc)), end="", flush=True)


def failing(key, exc):
    """Count one more unexpected error on `key`. True when the limit is reached."""
    deferred(key, exc)
    if isinstance(exc, general_job.VerifierUnreachable):
        return False        # An outage of the verifier says nothing about the unit: wait for it, no count.
    FAILS[key] = FAILS.get(key, 0) + 1
    return FAILS[key] >= RETRY_LIMIT


def inflight_dir():
    return x86.base() / "inflight"


def inflight():
    """{unit: entry} for every unit the lane launched and has not settled."""
    out = {}
    for path in sorted(inflight_dir().glob("*.json")):
        try:
            entry = json.loads(path.read_bytes())
            assert type(entry["unit"]) is str and type(entry["host"]) is str and type(entry["worker"]) is str
            assert type(entry["folder"]) is str and type(entry["request"]) is str
            assert all(type(entry[k]) in (int, float) for k in ("peak", "disk", "started"))
            assert type(entry.get("workload", "")) is str
            out[entry["unit"]] = entry
        except (OSError, ValueError, KeyError, TypeError, AssertionError):
            continue
    return out


def running_hosts():
    """{host: [units]}: hosts with a unit in flight. `apply` refuses these."""
    out = collections.defaultdict(list)
    for unit, entry in inflight().items():
        out[entry["host"]].append(unit)
    return dict(out)


def vouched(host, row):
    """True when the units the probe says it vouches for (row["lane"]) are all ones this lane
    launched on `host`. A unit the controller does not know is foreign: the host is not scheduled
    on. The probe already counts a unit it does not vouch for in `running`, which holds the host."""
    known = {u for u, e in inflight().items() if e["host"] == host}
    try:
        return set(row.get("lane", {}).get("units", ())) <= known
    except (AttributeError, TypeError):
        return False


class LaneRoute(x86_general.Route):
    """x86_general.Route for continuous dispatch: admission counts the tasks already running."""

    def __init__(self, name, spec, request, beside=None, **kw):
        super().__init__(name, spec, **kw)
        self.request = request
        self.running = {}
        self.cpus = {}              # host -> its CPUs, from the last row free() read
        self.memo = MEMO
        self.unsuited = set()       # Hosts this request no longer uses (judge_hosts).
        # None: this request is first in line and plans first. A list: a later primary, or a soak
        # backfilling, holding the limits of the tasks that the requests ahead of it could not place this
        # pass (step's `wants`, ranked by spool.side_by_side). See ready() and holds_back().
        self.beside = beside

    def load_running(self):
        self.running = {}
        for entry in inflight().values():
            row = self.running.setdefault(entry["host"], dict(peak=0, disk=0, workers=set(), own_peak=0, own_disk=0,
                                                              by={}, cpu=[]))
            row["cpu"].append(cpu_share(entry.get("workload"), entry["host"]))
            mine = row["by"].setdefault(entry["request"], [0, 0])
            mine[0] += entry["peak"]
            mine[1] += entry["disk"]
            row["peak"] += entry["peak"]
            row["disk"] += entry["disk"]
            row["workers"].add(entry["worker"])
            if entry["request"] == self.request:     # this request's own units: what holds_back gives back
                row["own_peak"] += entry["peak"]
                row["own_disk"] += entry["disk"]

    def admit(self, worker, task, chosen):
        """As Route.admit, and the host's CPUs (cpu_fits). With a task cap no higher than the CPUs it never
        says no."""
        if not super().admit(worker, task, chosen):
            return False
        host = SLOT.fullmatch(worker)[1]
        cpus = self.cpus.get(host)
        if cpus is None:
            return True
        share = cpu_share(self.name, host)
        mine = [share] * sum(SLOT.fullmatch(w)[1] == host for w in chosen)
        return cpu_fits(self.running.get(host, {}).get("cpu", []) + mine, share, cpus)

    def rank(self, task):
        """A request behind another takes its shortest tasks first: what it holds is given back soonest when
        one ahead wants the room. The first in line plans longest first, as a wave does."""
        if self.beside is not None:
            return self.limits[task]["timeout_seconds"]
        return super().rank(task)

    def holds_back(self, host):
        """True when this request must not launch on `host`: a task that a request ahead of it could not
        place would fit there if the units ranked below that request were gone (their declared peaks and
        scratch given back, and their peaks added back to the live free memory too). New units would only
        keep it out, so none start; the ones running end within their own limits. That is the bound: a
        later request delays an earlier one's task by at most one task length (its timeout_seconds plus
        the unit's grace). Slots need no test: this is asked only of a host that offers a free slot,
        which the request ahead, planning first, did not take, and a slot a unit frees goes to it first
        at the next step. A want that names no `ahead` gives back this request's own units."""
        if x86_book.waiting(host):
            return True     # A booking was refused for room here: what runs behind gives way until it fits.
        info, run = self.info[host], self.running.get(host, {})

        def fits(want):
            if host not in want.get("hosts", (host,)) or host in want.get("avoid", ()):
                return False        # Its request cannot run there: not staged, or a host it dropped.
            tried = want.get("tried")
            if tried and all("%s.%d" % (host, i) in tried for i in range(info["tasks"])):
                return False
            peak, disk = run.get("own_peak", 0), run.get("own_disk", 0)
            if "ahead" in want:
                lower = [held for request, held in run.get("by", {}).items() if request not in want["ahead"]]
                peak, disk = sum(h[0] for h in lower), sum(h[1] for h in lower)
            return (want["peak_ram_mib"] <= info["free"] + peak
                    and want["scratch_mib"] + want["output_mib"] <= info["disk"] + disk
                    and (want.get("network") != "loopback" or bool(info.get("loopback"))))
        return any(map(fits, self.beside))

    def free(self, rec, row):
        """As Route.free, less what the running tasks declared: the budget they hold and the scratch
        they may write, and less the host's booking headroom (x86_book.headroom). The live free memory
        still caps it, so a foreign load is seen."""
        budget, tasks = x86.effective(rec, row)
        self.cpus[rec["name"]] = row.get("cpus")
        run = self.running.get(rec["name"], {})
        total = int(row["scratch_total_kib"]) >> 10
        disk = max(0, (int(row["scratch_kib"]) >> 10) - max(x86_general.DISK_RESERVE_MIB, total // 10)
                   - run.get("disk", 0))
        free = (x86_book.limit(max(0, budget - run.get("peak", 0)), row) - x86_book.headroom(rec["name"])
                - x86_book.booked(rec["name"]))     # The booking headroom is never the lane's to fill.
        return budget, tasks, max(0, free), disk

    def usable(self):
        """[(MiB, loopback, slot names)] of each enabled host with this bundle that the request still uses:
        what the lane may fill there (its budget less its booking headroom), whether it takes a loopback
        task, and the slots it has."""
        out = []
        for name, (_, rec, row, _) in x86.state().items():
            if rec["enabled"] and name not in self.unsuited and self.staged_on(name):
                budget, tasks = x86.effective(rec, row)
                out.append((max(0, budget - x86_book.headroom(name)), bool(x86.loopback_ready(rec, row)),
                            {"%s.%d" % (name, i) for i in range(tasks)}))
        return out

    def staged_anywhere(self):
        """As Route.staged_anywhere, but a host this request dropped does not count."""
        return bool(self.usable()) if self.unsuited else super().staged_anywhere()

    def fits(self):
        """Route.fits, then the same test against what the lane may fill: a host's budget less its booking
        headroom. A task no host can hold beside the headroom fails the request at once instead of waiting
        for ever (./fleet x86 set NAME --booking-headroom MIB lowers it). With a host dropped, stranded()
        makes this test instead, over the hosts left and the tasks still to run."""
        super().fits()
        if self.unsuited:
            return
        hosts = self.usable()
        top = max((room for room, _, _ in hosts), default=0)
        top_loop = max((room for room, loop, _ in hosts if loop), default=0)
        for task in self.spec["tasks"]:
            peak = self.limits[task["id"]]["peak_ram_mib"]
            most = top_loop if self.networks.get(task["id"]) == "loopback" else top
            if peak > most:
                raise general_job.Unplaceable(
                    "Task %s declares peak_ram_mib %d, above every enabled x86 host's budget less its booking "
                    "headroom (the largest is %d MiB; ./fleet x86 set NAME --booking-headroom MIB)"
                    % (task["id"], peak, most))

    def stranded(self, waiting, previous):
        """With a host dropped: which of the waiting tasks the hosts left can never run. Raises Unplaceable
        for one whose memory or loopback class none of them has, as fits() does. Returns {task: reason} for
        those that have used every slot name of every host that could hold them (a task never takes a slot
        twice). Nothing is judged while no host left has the bundle: the request waits for one
        (staged_here)."""
        out = {}
        hosts = self.usable() if self.unsuited else []
        if not hosts:
            return out
        dropped = ",".join(sorted(self.unsuited))
        for task in waiting:
            peak, loop = self.limits[task]["peak_ram_mib"], self.networks.get(task) == "loopback"
            able = [(room, slots) for room, has_loop, slots in hosts if has_loop or not loop]
            if not any(room >= peak for room, _ in able):
                raise general_job.Unplaceable("Task %s needs %d MiB%s, other hosts offer %d; unsuited: %s" % (
                    task, peak, " loopback" if loop else "", max((r for r, _ in able), default=0), dropped))
            used = previous.get(task)
            if used and not any(slots - used for room, slots in able if room >= peak):
                out[task] = "Task %s has no unused slot left; unsuited: %s" % (task, dropped)
        return out

    def ready(self):
        """Slots of ready hosts that no unit in flight holds."""
        self.load_running()
        taken = {w for row in self.running.values() for w in row["workers"]}
        out = {w: f for w, f in super().ready().items()
               if w not in taken and SLOT.fullmatch(w)[1] not in self.unsuited}
        if self.beside is not None:     # Behind another: never a host it could use but for these units.
            held = {h for h in self.info if self.holds_back(h)}
            out = {w: f for w, f in out.items() if SLOT.fullmatch(w)[1] not in held}
        return out

    def close(self):
        """Release the x86 lock. The running tasks' reservation stays (sync_reservations)."""
        self.stack.close()

    def sync_reservations(self):
        """Each host's reservation is the declared peaks of the units in flight, rewritten every step
        (a restarted controller has a new pid, so the old files do not count) and dropped at zero."""
        self.load_running()
        for rec in x86_hosts.records():
            peak = self.running.get(rec["name"], {}).get("peak", 0)
            if peak:
                x86_book.reserve(rec["name"], peak, BIG)
            else:
                x86_book.unreserve(rec["name"])

    def audit(self, workers, tasks=None):
        """Route.audit with the running tasks counted: the new tasks must fit the host's free budget
        less what runs, the host's slot cap less the slots held, and the reservation becomes the
        running peaks plus the new ones in one step with a last read of the bookings."""
        if not x86_general.wait_lock(self.stack, self.wait):
            return {}, set()
        self.load_running()
        members, release, now = x86.state(), x86.read(x86.base() / "release"), time.time()
        admitted = set()
        chosen = [h for h in sorted({SLOT.fullmatch(w)[1] for w in workers})
                  if members.get(h, ("missing",))[0] == "ready" and self.staged_on(h)]

        def look(host):
            try:
                return self.probe(members[host][1])
            except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
                return exc      # Judged below: a host that cannot be probed is not admitted.
        with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, len(chosen))) as pool:
            rows = dict(zip(chosen, pool.map(look, chosen)))      # The hosts are probed together.
        for host in chosen:
            status, rec, before, _ = members[host]
            mine = [w for w in workers if SLOT.fullmatch(w)[1] == host]
            run = self.running.get(host, dict(peak=0, disk=0, workers=set()))
            try:
                row = rows[host]
                if isinstance(row, Exception):
                    raise row
                receipt = x86.read(x86.base() / "managed" / (host + ".json"))
                ok = x86.passing(x86.checks(rec, row, receipt, release, now)) and row["boot"] == before["boot"]
                ok = ok and vouched(host, row)
                budget, count, free, disk = self.free(rec, row)
                need = sum(self.limits[tasks[w]]["peak_ram_mib"] for w in mine) if tasks else 0
                space = sum(self.limits[tasks[w]]["scratch_mib"] + self.limits[tasks[w]]["output_mib"]
                            for w in mine) if tasks else 0
                ok = ok and need <= free and space <= disk and len(mine) + len(run["workers"]) <= count
                ok = ok and (not need or x86_book.reserve(host, run["peak"] + need, budget))
            except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
                ok = False
            if not ok:
                x86_book.reserve(host, run["peak"], BIG) if run["peak"] else x86_book.unreserve(host)
            if ok:
                fresh = dict(rec, mem_budget_mib=budget, max_tasks=count)
                if not x86.loopback_ready(rec, row):
                    fresh.pop("loopback", None)
                self.hosts[host] = (fresh, row)
                admitted |= set(mine)
        return {}, admitted

    def note(self, folder, worker, rec, unit, limits, started):
        """Record a unit before it is launched: its note in the batch folder and its entry in inflight/.
        A controller that dies between the launch and this write would leave a unit running that nobody
        knows (the probe would hold the host as foreign until it ended), so the record comes first and
        is removed again when the launch did not detach."""
        x86.atomic(folder / (worker + ".detached"), json.dumps(
            dict(host=rec["name"], unit=unit, slot=worker, started=started)))
        x86.atomic(inflight_dir() / (unit + ".json"), json.dumps(
            dict(unit=unit, host=rec["name"], worker=worker, folder=str(folder), request=self.request,
                 workload=self.name, peak=limits["peak_ram_mib"],
                 disk=limits["scratch_mib"] + limits["output_mib"], started=started)))

    def unnote(self, folder, worker, unit):
        forget(unit)
        (folder / (worker + ".detached")).unlink(missing_ok=True)

    def launch(self, folder, plan):
        """Start every planned slot of one batch together. {worker: outcome}: "started", or what a slot
        that ended before it detached came to (Route.settle's: "receipt", "refused", "lost", ...)."""
        with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, len(plan))) as pool:
            return dict(pool.map(lambda w: (w, self.start(folder, w, plan[w])), sorted(plan)))

    def start(self, folder, worker, row):
        """Launch one planned slot detached. "started", or the outcome of a slot that ended before it
        detached (Route.settle's: "receipt", "refused", "lost", ...)."""
        rec, _ = self.hosts[SLOT.fullmatch(worker)[1]]
        limit = (self.spec["resources"]["output_mib"] + 1) * general_job.MIB
        if x86.fault_path(rec["name"]).exists():
            return "refused"
        unit = x86_general.unit_name(folder, worker)
        limits = row["limits"]
        loop = row.get("network") == "loopback"
        if loop and not rec.get("loopback"):
            return "refused"
        try:
            conf = x86.confinement(limits, rec["mem_budget_mib"], loopback=loop)
        except ValueError:
            return "refused"
        started = time.time()
        for again in (False, True):
            token = secrets.token_hex(16)
            argv = x86_general.bundle_argv(unit, x86.gate_digest(token), self.digest, rec["max_tasks"], row, conf)
            try:
                self.note(folder, worker, rec, unit, limits, started)
            except OSError:         # No room for the record (ENOSPC): nothing was launched, nothing is charged.
                self.unnote(folder, worker, unit)
                return "unlaunched"
            try:
                rc, out = self.run(rec, argv, timeout=x86.DETACH_START, token=token, conf=conf,
                                   detach=(unit, limit + 1))
            except (OSError, subprocess.SubprocessError):
                x86.stop(self.run, rec, unit)
                self.unnote(folder, worker, unit)
                return "lost"
            if rc == x86.GATED and not again and x86.maps_only(out):
                self.unnote(folder, worker, unit)
                unit += "-r"
                continue
            break
        if rc != 0 or out.strip() != json.dumps(dict(detached=unit)).encode():
            self.unnote(folder, worker, unit)
            return self.settle(folder, worker, rec, unit, rc, out, limit, row)
        # fresh: not polled yet. A drain looks at such a unit at once (drain); a step waits for its due time.
        self.memo[unit] = dict(blind=None, gone=None, seen=False, fresh=True, due=self.clock() + poll_gap(
            0, limits["timeout_seconds"], expected_seconds(self.name)))
        return "started"

    def discard(self, rec, unit):
        """Remove a unit's files on the host. Only after its verdict is kept: until then the host holds
        the one copy of the receipt. Best effort (the relay prunes old files itself)."""
        with contextlib.suppress(OSError, subprocess.SubprocessError, ValueError):
            x86.long_call(rec, "discard", unit, timeout=40, run=self.run)

    def due(self, unit):
        return self.clock() >= self.memo.get(unit, {}).get("due", 0.0)

    def poll(self, rec, unit, started, limits, answer=None):
        """One look at a detached unit. None while it runs; (status, receipt bytes) when it ended. It only
        reads: the files stay on the host until `discard`. answer: what a sweep already heard about this unit
        (sweep), taken in place of a session of its own, due or not.
        Route.collect's rules, one poll at a time: Lost after contact failed for x86.contact_budget()
        seconds or the unit was inactive without a result for x86.GONE_SECONDS; OSError when it ran
        x86.DETACH_GRACE s past RuntimeMaxSec or its receipt did not arrive whole."""
        seconds = limits["timeout_seconds"]
        memo = self.memo.setdefault(unit, dict(blind=None, gone=None, due=0.0, seen=False))
        now = self.clock()
        if answer is None and now < memo["due"]:
            return None
        memo.pop("fresh", None)
        memo["due"] = now + poll_gap(max(0, time.time() - started), seconds, expected_seconds(self.name))
        began = now - max(0, time.time() - started)
        ends = x86.runtime_margin(seconds)
        whole = b""
        try:
            if answer is None:
                code, reply = x86.long_call(rec, "poll", unit, unit, timeout=40, run=self.run)
                state = json.loads(reply) if code == 0 else None
            elif answer is BLIND:
                state = None
            else:
                state, whole = answer
            if state is not None:
                state = dict(rc=state["rc"], size=state["size"], active=state["active"])
                general_job.require(type(state["rc"]) in (int, type(None)), "Poll status")
        except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
            state = None
        now = self.clock()
        if state is None:
            memo["blind"] = now if memo["blind"] is None else memo["blind"]
            if now - memo["blind"] >= x86.contact_budget(seconds):
                raise x86_general.Lost("Lost contact with a detached slot")
            return None
        memo["blind"] = None
        if state["rc"] is None:
            memo["seen"] = memo["seen"] or bool(state["active"])
            memo["gone"] = (None if state["active"] else now if memo["gone"] is None else memo["gone"])
            if memo["gone"] is not None and now - memo["gone"] >= x86.GONE_SECONDS:
                if not memo["seen"]:
                    raise NeverStarted("A detached slot never started")
                raise x86_general.Lost("A detached slot ended without a result")
            if now > began + seconds + ends + x86.DETACH_GRACE:
                raise Outlived("A detached slot outlived its limits")
            return None
        data = whole
        if state["size"] and len(data) != state["size"]:
            code, data = x86.long_call(rec, "fetch", unit, timeout=120, run=self.run)
            if code != 0 or len(data) != state["size"]:
                raise OSError("Could not fetch a detached receipt whole")     # Retried: the host still holds the files.
        status = state["rc"]
        if not data and status not in x86_general.KNOWN_STATUS and now - began >= seconds + ends - 5:
            status = x86.UNIT_TIMEOUT
        return status, data


def forget(unit):
    (inflight_dir() / (unit + ".json")).unlink(missing_ok=True)


# ---------------------------------------------------------------- per-slot and per-batch results

def empty():
    return {"accepted": [], "verified": [], "failed": {}, "lost": [], "refused": [], "peaks": {}, "tolerated": 0}


def judge(root, folder, spec, bundle, worker, row, refused, lost=False):
    """reconcile_wave's verdict for one slot, as soon as the slot has ended."""
    result = empty()
    if lost:
        result["lost"].append(worker)
        return result
    if refused and not (folder / (worker + ".zip")).exists():
        result["refused"].append(worker)
        return result
    import stow
    try:
        with stow.landing():    # New receipts first: crediting beside (stow.beside) waits for them.
            got = general_job.verify(folder / (worker + ".zip"), row, spec, bundle)
    except (ValueError, OSError, KeyError, TypeError, StopIteration, zipfile.BadZipFile,
            subprocess.SubprocessError) as exc:
        result["failed"][worker] = [type(exc).__name__, str(exc)[:140]]
        return result
    result["verified"].append(row["key"])
    observe("%s/%s" % (spec.get("project"), spec.get("job_name")), got.get("wall"))
    observe_cpu("%s/%s" % (spec.get("project"), spec.get("job_name")), slot_host(worker),
                got.get("cpu_seconds"), got.get("wall"))
    if general_job.accept(root, folder / (worker + ".zip"), row["key"]):
        result["accepted"].append(row["key"])
    result["tolerated"] += sum(bool(s.get("power_tolerated")) for s in got["samples"])
    for k, v in (("rss_kib", got["rss_kib"]), ("temperature_c", general_job.peak_temp(got["samples"]))):
        result["peaks"][k] = max(v, result["peaks"].get(k, 0))
    return result


def merge(parts):
    out = empty()
    for part in parts:
        out["accepted"] += part["accepted"]
        out["verified"] += part["verified"]
        out["failed"].update(part["failed"])
        out["lost"] += part["lost"]
        out["refused"] += part["refused"]
        out["tolerated"] += part["tolerated"]
        for k, v in part["peaks"].items():
            out["peaks"][k] = max(v, out["peaks"].get(k, 0))
    return out


def close_batch(folder, plan, outcomes):
    """Every slot of the batch has a result: write slot-refused, slot-outcomes and `checked`."""
    parts = [general_job.read(folder / (w + ".result")) for w in sorted(plan["assignments"])]
    x86.atomic(folder / "slot-refused", json.dumps(sorted(w for p in parts for w in p["refused"])))
    x86.atomic(folder / "slot-outcomes", json.dumps(outcomes, sort_keys=True))
    general_job.atomic(folder / "checked", json.dumps(merge(parts)))


def wave_folders(root):
    """The batch folders of a request that have a plan, in name order."""
    try:
        names = sorted(e.name for e in os.scandir(root) if e.name.startswith("wave-"))
    except FileNotFoundError:
        return []
    return [root / n for n in names if os.path.exists(os.path.join(root, n, "plan"))]


def closed_batch(folder):
    """(plan, results, workers, preempted) of a closed batch, read once; None for an open one. The plan keeps only
    what the ledger reads. Kept against the identity of `checked` and the folder's own change time, so a file
    added or replaced reads again."""
    try:
        done = os.stat(folder / "checked")
    except FileNotFoundError:
        return None
    identity = (done.st_ino, done.st_size, done.st_mtime_ns, os.stat(folder).st_mtime_ns)
    name = str(folder)
    kept = CLOSED.get(name)
    if kept is None or kept[0] != identity:
        full = general_job.read(folder / "plan") if (folder / "plan").exists() else dict(assignments={})
        plan = dict(assignments={w: dict(task=r["task"], key=r["key"], **(
            dict(limits=dict(timeout_seconds=r["limits"]["timeout_seconds"])) if "limits" in r else {}))
            for w, r in full["assignments"].items()})
        verdict = general_job.read(folder / "checked")
        results = {w: dict(empty(), failed={w: verdict["failed"][w]} if w in verdict["failed"] else {},
                           lost=[w] if w in verdict["lost"] else [], refused=[w] if w in verdict["refused"] else [],
                           verified=[row["key"]] if row["key"] in verdict["verified"] else [])
                   for w, row in plan["assignments"].items()}
        if len(CLOSED) >= CLOSED_MAX:
            CLOSED.clear()
        kept = CLOSED[name] = (identity, plan, results, sorted(results), any(folder.glob("*.preempted")))
    return kept[1:]


def batch_plan(folder):
    """A batch's plan: the kept one when it is closed."""
    kept = closed_batch(folder)
    return kept[0] if kept else general_job.read(folder / "plan")


def judged(waves, results):
    """general_job.judged over batch_plan."""
    out = []
    for folder in waves:
        kept = closed_batch(folder)
        plan = kept[0] if kept else batch_plan(folder)
        found = results(folder, plan)
        for worker in kept[2] if kept else sorted(plan["assignments"]):
            res = found[worker]
            if res is None or worker in res["refused"] or worker in res["lost"]:
                continue
            out.append((plan["assignments"][worker]["task"],
                        res["failed"].get(worker) if not res["verified"] else None))
    return out


def batch_results(folder, plan):
    """{worker: result dict or None (running)} for one batch, closed or open."""
    kept = closed_batch(folder)
    if kept:
        return dict(kept[1])
    out = {}
    for w in plan["assignments"]:
        path = folder / (w + ".result")
        out[w] = general_job.read(path) if path.is_file() else None
    return out


# ---------------------------------------------------------------- the step

def adopt(route, root, folder, worker, row, note):
    """A unit the blocking wave of an earlier controller detached (its note in the batch folder, no
    entry in inflight/): take it over, so its receipt is fetched and judged like the lane's own. Only a
    slot with no result and no receipt qualifies, and only a note that names its host and start."""
    try:
        limits = row["limits"]
        started = float(note["started"])
        assert type(note["unit"]) is str and type(note["host"]) is str
        entry = dict(unit=note["unit"], host=note["host"], worker=worker, folder=str(folder),
                     request=root.name, workload=general_job.read(root / "context")["workload"], peak=limits["peak_ram_mib"],
                     disk=limits["scratch_mib"] + limits["output_mib"], started=started)
    except (KeyError, TypeError, ValueError, AssertionError):
        return False
    x86.atomic(inflight_dir() / (note["unit"] + ".json"), json.dumps(entry))
    return True


def scratch_reason(rec, folder, worker, unit):
    """A slot ended with the launcher's scratch status (73) and no receipt: read what the launcher logged
    (the bytes used, the limit and the cause) from the host's journal, through the probe's `--scratch-kills`
    mode (x86_probe.py, which runs as the slot account that owns the user journal). Kept beside the batch as
    WORKER.scratch and printed to the controller log. Never raises: a host that cannot answer leaves a record
    that says so."""
    try:
        rc, out = x86.remote(rec, ["/usr/bin/python3", "-I", "-B", "-", "--scratch-kills", unit],
                             (Path(__file__).resolve().parent / "x86_probe.py").read_bytes(), timeout=30)
        found = json.loads(out) if rc == 0 else dict(readable=False, entries=[], error="probe exit %d" % rc)
        assert isinstance(found, dict) and type(found.get("entries")) is list
        entries = [e for e in found["entries"] if isinstance(e, dict) and e.get("unit") == unit]
        record = dict(unit=unit, host=rec["name"], readable=bool(found.get("readable")), entries=entries,
                      error=str(found.get("error", ""))[:200])
    except Exception as exc:    # noqa: BLE001  the reason is evidence, never a reason to stop the step
        record = dict(unit=unit, host=rec["name"], readable=False, entries=[], error=type(exc).__name__)
    try:
        x86.atomic(folder / (worker + ".scratch"), json.dumps(record))
    except OSError as exc:
        deferred("scratch record " + unit, exc)
    why = record["entries"][-1]["message"] if record["entries"] else (
        "journal unreadable: " + record["error"] if not record["readable"] else "no journal entry for the unit")
    print("Scratch kill", unit, "on", rec["name"] + ":", why, flush=True)
    return record


def host_of(name):
    return {r["name"]: r for r in x86_hosts.records()}.get(name)


def settled(route, entry):
    """A unit whose verdict is kept: the host's files go (the receipt is durable here), then its entry."""
    rec = host_of(entry["host"])
    if rec is not None:
        route.discard(rec, entry["unit"])
    forget(entry["unit"])
    route.memo.pop(entry["unit"], None)
    FAILS.pop(entry["unit"], None)


def settle_all(route, entries):
    """settled() for several units, with one discard session for each host. Each verdict is on disk already."""
    records = {r["name"]: r for r in x86_hosts.records()}

    def drop(item):
        host, units = item
        if host not in records:
            return
        heard = sweep(route, records[host], "discard", units)
        for unit in units:
            if unit not in heard:       # The host answered but not for this one: its own session.
                route.discard(records[host], unit)
    try:
        together(drop, by_host((e["host"], e["unit"]) for e in entries))
    except Exception as exc:    # noqa: BLE001  the relay prunes its files itself
        deferred("discard", exc)
    for entry in entries:
        try:
            forget(entry["unit"])
            route.memo.pop(entry["unit"], None)
            FAILS.pop(entry["unit"], None)
        except OSError as exc:
            deferred(entry["unit"], exc)    # The next step's sweep of kept verdicts settles it.


def service(route, root, spec, bundle):
    """Poll every unit in flight for this request, settle and judge the ones that ended, close the
    batches that are whole. Returns the number of units still running.

    Three phases: classify what each open batch has (a receipt on disk is judged at once; a note is a unit
    to poll; nothing means the launch was cut off), poll every unit of every batch in one pool, settle the
    ones that ended. An unexpected error in one folder or one unit is logged and deferred (failing): the
    ledger and the units stay, the next step tries again, and a receipt stays on the host until its
    verdict is kept. A verifier outage is not counted: the receipt is on disk and is judged when it is back."""
    running = 0
    try:
        kept = [e for e in inflight().values()     # A unit whose verdict is kept is settled: a crash left these.
                if e["request"] == root.name and (Path(e["folder"]) / (e["worker"] + ".result")).is_file()]
        if kept:
            settle_all(route, kept)
    except Exception as exc:    # noqa: BLE001
        deferred("sweep", exc)
    open_batches, pending = [], []
    for folder in wave_folders(root):
        if (folder / "checked").exists():
            continue
        try:
            plan = general_job.read(folder / "plan")
            found = classify(route, root, spec, bundle, folder, plan)
            open_batches.append((folder, plan))
            pending += [(folder,) + item for item in found]
        except Exception as exc:    # noqa: BLE001  deferred: the next step tries this folder again
            folder_failed(route, root, spec, bundle, folder, exc)

    # One session for each host that has a unit due, asking about every unit this request has there.
    askable = [(note["host"], note["unit"]) for folder, worker, row, note in pending
               if not interrupted(folder, worker)]
    ready = {host for host, unit in askable if route.due(unit)}
    records = {r["name"]: r for r in x86_hosts.records()}
    heard = {}

    def ask(item):
        host, units = item
        try:
            return sweep(route, records[host], "poll", units)
        except Exception as exc:    # noqa: BLE001  each unit then has a session of its own
            deferred("sweep " + host, exc)
            return {}
    for found in together(ask, by_host((h, u) for h, u in askable if h in ready and h in records)):
        heard.update(found)

    def one(item):
        folder, worker, row, note = item
        rec = host_of(note["host"])
        if rec is None:
            return "lost"       # The host is no longer a record: nothing can be polled.
        try:
            if interrupted(folder, worker):
                return stopped(route, rec, note, row)
            answer = heard.get(note["unit"])
            return route.poll(rec, note["unit"], float(note["started"]), row["limits"],
                              **({} if answer is None else dict(answer=answer)))
        except NeverStarted:
            return "never"
        except x86_general.Lost:
            return "lost"
        except Outlived:
            x86.stop(route.run, rec, note["unit"])
            return "lost"
        except Exception as exc:    # noqa: BLE001  anything else is unexpected: kept, counted, tried again
            return exc
    polled = together(one, pending)
    limit = (spec["resources"]["output_mib"] + 1) * general_job.MIB
    freed, done = set(), []
    for (folder, worker, row, note), got in zip(pending, polled):
        unit = note["unit"]
        entry = dict(unit=unit, host=note["host"])
        try:
            if got is None:
                running += 1
                FAILS.pop(unit, None)
                continue
            if isinstance(got, Exception):
                raise got
            if got in ("lost", "never"):
                finish(root, folder, spec, bundle, worker, row, "lost", False, lost=got == "never")
            else:
                outcome = route.settle(folder, worker, host_of(note["host"]), unit, got[0], got[1] or b"", limit, row)
                if outcome == "scratch" and host_of(note["host"]) is not None:
                    scratch_reason(host_of(note["host"]), folder, worker, unit)
                finish(root, folder, spec, bundle, worker, row, outcome, outcome == "refused")
            done.append(entry)          # Settled after the verdict, and only then: the host held the one copy.
            if interrupted(folder, worker):
                freed.add(note["host"])
        except Exception as exc:    # noqa: BLE001
            if failing(unit, exc):
                rec = host_of(note["host"])
                if rec is not None:
                    x86.stop(route.run, rec, unit)
                try:
                    finish(root, folder, spec, bundle, worker, row, "lost", False, lost=True)
                    settled(route, entry)
                except Exception as again:    # noqa: BLE001
                    deferred("give up " + unit, again)
            else:
                running += 1
    if done:
        settle_all(route, done)
    for folder, plan in open_batches:
        try:
            close_if_whole(folder, plan)
            FAILS.pop(str(folder), None)
        except Exception as exc:    # noqa: BLE001
            folder_failed(route, root, spec, bundle, folder, exc)
    reprobe(route, freed)
    return running


def stopped(route, rec, note, row):
    """Poll a unit that is to be interrupted; stop it if it still runs, and look once more. The poll comes
    first, so a unit that ended by itself is fetched and judged. One that does not answer or does not
    stop is tried again at every step, whichever manager runs it, until it ends or poll() gives it up."""
    def look():
        route.memo.setdefault(note["unit"], dict(blind=None, gone=None, due=0.0, seen=False))["due"] = 0.0
        return route.poll(rec, note["unit"], float(note["started"]), row["limits"])
    got = look()
    if got is None:
        x86.stop(route.run, rec, note["unit"])
        got = look()
        route.memo[note["unit"]]["due"] = 0.0
    return got


def reprobe(route, hosts):
    """A host that just gave room back is probed, so the waiting task is planned on the memory it has
    free now and not on a snapshot from before the stop. When the x86 lock is busy (`apply`, `refresh`)
    or the probe fails, the scheduled refresh does it."""
    for host in sorted(hosts):
        rec = host_of(host)
        try:
            with x86.exclusive():
                if rec is not None and rec["enabled"]:
                    route.probe(rec)
        except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
            print("Probe after a stop deferred", host, type(exc).__name__, flush=True)


def held_for_hooks():
    """{name: record} of the hosts whose stored evidence fails the hooks check and nothing else."""
    return {name: rec for name, (status, rec, _, found) in x86.state().items()
            if status == "held" and found.get("hooks") is False and x86.passing(found, skip=("hooks",))}


def recheck_held(route):
    """Probe again each host held by the hooks check alone, without waiting for the scheduled refresh. A
    session that was ending when one probe looked (a unit's relay) is gone seconds later. Only the new
    probe's own facts change the host's state: it is judged by x86.state like any other, so a foreign
    process that is still there keeps it held, and the delay grows to HELD_BACKOFF's last step. A busy
    x86 lock (`apply`, `refresh`) is not an attempt. Never raises."""
    try:
        held = held_for_hooks()
        for name in set(HELD) - set(held):
            del HELD[name]
        now = route.clock()
        due = [name for name in held if HELD.setdefault(name, (0, now + HELD_BACKOFF[0]))[1] <= now]
        if not due:
            return

        def look(name):
            try:
                route.probe(held[name])
            except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
                print("Probe of a held host deferred", name, type(exc).__name__, flush=True)
        try:
            with x86.exclusive():
                together(look, due)
        except BlockingIOError:
            for name in due:
                HELD[name] = (HELD[name][0], now + HELD_BACKOFF[0])
            return
        still, done = held_for_hooks(), route.clock()
        for name in due:
            tries = HELD[name][0] + 1
            # A host that cleared is due now, so the next pass comes at once and plans on it.
            HELD[name] = (tries, done + HELD_BACKOFF[min(tries, len(HELD_BACKOFF) - 1)] if name in still else done)
    except Exception as exc:    # noqa: BLE001  the step's own work is done; the next one tries again
        deferred("held hosts", exc)


def folder_failed(route, root, spec, bundle, folder, exc):
    """An unexpected error handling a whole batch folder: deferred; RETRY_LIMIT in a row gives it up."""
    if failing(str(folder), exc):
        try:
            give_up(route, root, spec, bundle, folder)
            FAILS.pop(str(folder), None)
        except Exception as again:    # noqa: BLE001
            deferred("give up " + str(folder), again)


def give_up(route, root, spec, bundle, folder):
    """The same folder raised RETRY_LIMIT steps in a row: stop its units and close what has no result as
    lost, with no attempt charged."""
    plan = general_job.read(folder / "plan")
    for unit, entry in inflight().items():
        if entry["folder"] == str(folder):
            rec = host_of(entry["host"])
            if rec is not None:
                x86.stop(route.run, rec, unit)
            forget(unit)
            route.memo.pop(unit, None)
    for worker, row in plan["assignments"].items():
        if not (folder / (worker + ".result")).is_file():
            finish(root, folder, spec, bundle, worker, row, "lost", False, lost=True)
    close_if_whole(folder, plan)


def classify(route, root, spec, bundle, folder, plan):
    """The units of one open batch that need a poll: [(worker, row, note)]. A slot with a receipt on disk
    is judged here, before anything else (the receipt is durable whatever the ledger says); a note with no
    ledger entry is an earlier blocking controller's unit and is adopted; a slot with nothing refused
    before it detached, or its launch was cut off."""
    found = []
    mine = inflight()
    for worker, row in plan["assignments"].items():
        if (folder / (worker + ".result")).is_file():
            continue
        note = general_job.read(folder / (worker + ".detached")) if (folder / (worker + ".detached")).is_file() else None
        if (folder / (worker + ".zip")).exists():
            finish(root, folder, spec, bundle, worker, row, "receipt", False)   # Kept before a crash or an outage.
            if note is not None and note.get("unit") in mine:
                settled(route, mine[note["unit"]])      # The verdict is kept: the host's copy can go.
            continue
        if note is not None and note.get("unit") in mine:
            found.append((worker, row, note))
            continue
        if note is not None and adopt(route, root, folder, worker, row, note):
            found.append((worker, row, note))
            continue
        refused = worker in set(general_job.refused(folder))
        finish(root, folder, spec, bundle, worker, row, "refused" if refused else "lost", refused,
               lost=not refused)
    return found


def interrupted(folder, worker):
    """True for a unit that preempt() chose to stop. The mark is on disk before the stop is sent."""
    return (folder / (worker + ".preempted")).is_file()


def finish(root, folder, spec, bundle, worker, row, outcome, refused, lost=False):
    """Judge one ended slot, keep its verdict and its outcome. An interrupted unit's receipt counts when
    it verifies (it finished before the stop); anything else it came to is lost, never a failure or a
    refusal, so its task keeps its attempts and runs again."""
    if interrupted(folder, worker):
        result = judge(root, folder, spec, bundle, worker, row, False, not (folder / (worker + ".zip")).exists())
        if not result["verified"]:
            result, outcome = dict(empty(), lost=[worker]), "preempted"
        x86.atomic(folder / (worker + ".outcome"), json.dumps(outcome))
        general_job.atomic(folder / (worker + ".result"), json.dumps(result))
        return
    if refused:
        known = set(general_job.refused(folder)) | {worker}
        x86.atomic(folder / "slot-refused", json.dumps(sorted(known)))
    result = judge(root, folder, spec, bundle, worker, row, refused, lost)
    x86.atomic(folder / (worker + ".outcome"), json.dumps(outcome))
    general_job.atomic(folder / (worker + ".result"), json.dumps(result))


def close_if_whole(folder, plan):
    if all((folder / (w + ".result")).is_file() for w in plan["assignments"]):
        outcomes = {w: general_job.read(folder / (w + ".outcome")) for w in plan["assignments"]}
        close_batch(folder, plan, outcomes)


def slot_host(worker):
    """The host of a slot named HOST.INDEX."""
    return worker.rsplit(".", 1)[0]


def host_failure(worker, result):
    """True for a judged attempt that failed for another reason than its own time limit: what can say
    something about the host. A timeout is a property of the task."""
    return (result is not None and not result["verified"]
            and worker not in result["refused"] and worker not in result["lost"]
            and result["failed"].get(worker, [""])[0] != general_job.TimedOut.__name__)


def unsuited_hosts(root):
    """{host: dict(failed, reason, utc)}: the hosts this request no longer uses."""
    return general_job.read(root / "unsuited") if (root / "unsuited").is_file() else {}


def judge_hosts(root, waves, smoke):
    """A host with UNSUITED_FAILURES failed attempts and no accepted receipt from this request, while another
    host has one, cannot run this workload: it is added to the request's `unsuited` file, for the life of the
    request, and logged once. Returns ({host: row} from that file, Counter of failed smoke attempts per
    host). Without another host's receipt nothing is added, so a broken build stops the request as before."""
    failures, good, smoked = collections.defaultdict(list), set(), collections.Counter()
    for folder in waves:
        plan = batch_plan(folder)
        results = batch_results(folder, plan)
        for worker, row in sorted(plan["assignments"].items()):
            host, result = slot_host(worker), results[worker]
            if result is not None and result["verified"]:
                good.add(host)
            elif host_failure(worker, result):
                failures[host].append(result["failed"].get(worker, ["unknown", ""]))
                smoked[host] += row["task"] == smoke
    known = unsuited_hosts(root)
    new = {h: f for h, f in failures.items()
           if h not in known and h not in good and good - {h} and len(f) >= UNSUITED_FAILURES}
    for host, found in sorted(new.items()):
        known[host] = dict(failed=len(found), reason=": ".join(found[-1])[:160], utc=time.time())
    if new:
        general_job.atomic(root / "unsuited", json.dumps(known, sort_keys=True))
        for host in sorted(new):
            print("Host unsuited", root.name, host, "failed", known[host]["failed"], "reason",
                  known[host]["reason"], flush=True)
    return known, smoked


def without_unsuited(unsuited):
    """batch_results, with the host failures of an unsuited host read as lost slots: no attempt charged and
    nothing for general_job.systemic. The files on disk keep the verdicts."""
    def results(folder, plan):
        out = batch_results(folder, plan)
        for worker, result in out.items():
            if slot_host(worker) in unsuited and host_failure(worker, result):
                out[worker] = dict(empty(), lost=[worker])
        return out
    return results


def ledger(waves, unsuited=()):
    """attempts, previous, used, refusals, timed_out, running tasks and their workers over every batch,
    closed or open, as general_job.submit derives them from closed waves alone. The failures of the
    unsuited hosts cost nothing (without_unsuited)."""
    attempts, previous, used = collections.Counter(), collections.defaultdict(set), set()
    refusals, timed_out, running = collections.Counter(), set(), {}
    verified = collections.Counter()
    read = without_unsuited(unsuited)
    for folder in waves:
        plan = batch_plan(folder)
        results = read(folder, plan)
        for worker, row in plan["assignments"].items():
            used.add(worker)
            res = results[worker]
            task = row["task"]
            if res is None:
                running[task] = worker
                previous[task].add(worker)
                continue
            verified[row["key"]] += len(res["verified"])
            if worker in res["refused"]:
                refusals[task] += 1
                previous[task].add(worker)
                continue
            if worker in res["lost"]:
                continue
            attempts[task] += 1
            previous[task].add(worker)
            if (res["failed"].get(worker, [""])[0] == general_job.TimedOut.__name__
                    and row["limits"]["timeout_seconds"] > general_job.NO_RETRY_SECONDS):
                timed_out.add(task)
    return attempts, previous, used, refusals, timed_out, running, verified


BUNDLES = {}        # path, stat identity -> sha256 matched: each ZIP is hashed again only when it changed


def staged_bundle_ok(bundle, spec):
    key = x86_general.stat_key(bundle) + (spec["bundle"]["sha256"],)
    if key not in BUNDLES:
        general_job.require(general_job.digest(bundle) == spec["bundle"]["sha256"], "Staged bundle changed")
        if len(BUNDLES) >= 64:
            BUNDLES.clear()
        BUNDLES[key] = True


def prepare(folder_name, name, judging=False):
    """The preamble of general_job.submit: the reviewed spec, the staged bundle, the request's folder
    and its context. (spec, pin, bundle, root). With judging, the receipts of earlier units are about to be
    judged under this spec, so the request's context must name the same manifest pin and bundle."""
    general_job.require(Path(folder_name).name == folder_name and folder_name not in ("", ".", ".."),
                        "Invalid request path")
    spec, pin = general_job.approved(name)
    bundle = general_job.bundle_path(name, spec)
    staged_bundle_ok(bundle, spec)
    general_job.preflight()
    root = general_job.POOL / "jobs" / folder_name
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    (root / "accepted").mkdir(exist_ok=True)
    if judging and (root / "context").is_file():
        context = general_job.read(root / "context")
        if context.get("manifest") != pin or context.get("bundle") != spec["bundle"]["sha256"]:
            raise general_job.RegistryError("The workload changed since the units were launched")
    return spec, pin, bundle, root


def submit(state, audit, folder_name, name, tolerated=frozenset(), route=None, wants=None, beside=None):
    """One step. None means the request goes on at the next step; a summary means it is complete.

    wants, a list, is filled with the limits of the tasks this step could run but did not place (a
    primary's step, for what runs after it). beside holds those of the requests ahead, handed to a later
    primary's or a soak's step in the same pass: it plans only into what they left and could not use
    (LaneRoute.beside)."""
    spec, pin, bundle, root = prepare(folder_name, name)
    low = None
    try:
        general_job.reserve_ok(root)
    except ValueError as exc:       # Storage low stops new tasks, never the ones already running.
        low = exc
    if not (root / "context").exists():
        revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=general_job.ROOT, text=True).strip()
        general_job.atomic(root / "context", json.dumps(dict(
            started=time.time(), revision=revision, workload=name, manifest=pin, bundle=spec["bundle"]["sha256"],
            worker=general_job.worker_digest(general_job.X86))))
    context = general_job.read(root / "context")
    general_job.require(context["manifest"] == pin and context["bundle"] == spec["bundle"]["sha256"],
                        "Workload changed")
    (root / "paused").unlink(missing_ok=True)
    route = route or LaneRoute(name, spec, folder_name, beside=beside)
    try:
        result = step(route, spec, pin, bundle, root, name, low, wants)
    except BaseException:
        TEND.pop(folder_name, None)
        raise
    finally:
        route.close()
        recheck_held(route)     # Last and without the step's x86 lock: the other hosts' work is already out.
    job = record(folder_name) if result is None else None
    if job is None:
        TEND.pop(folder_name, None)
    else:
        TEND[folder_name] = dict(name=name, beside=None if beside is None else list(beside), job=job,
                                 flying=len(flying_of(folder_name)))
    tend(getattr(route, "clock", time.monotonic))
    return result


def ancestors(request):
    """The request IDs of this request's requeue chain (spool.lineage over the spool's requests), itself
    included: a request that was requeued at a pin change hands its units out to its successors, and an
    earlier attempt of this same request (a controller restart) left units in its own folder. The chain
    says whose they are. Empty when the spool cannot be read."""
    try:
        import spool
        ident = request.rsplit("-", 1)[0]
        return spool.lineage(ident, [spool.get(i) for i in spool.ids()])
    except Exception as exc:    # noqa: BLE001  no chain is read: nothing is skipped or credited this step
        deferred("lineage", exc)
        return set()


def chain_units(root, spec):
    """{task key: request folder} of the units earlier requests of the chain still have out, for the tasks
    of this spec."""
    chain = ancestors(root.name)
    by_key = {general_job.key(t["id"]): t["id"] for t in spec["tasks"]}
    held = {}
    for entry in inflight().values():
        if entry["request"] == root.name or entry["request"].rsplit("-", 1)[0] not in chain:
            continue
        try:
            task = general_job.read(Path(entry["folder"]) / "plan")["assignments"][entry["worker"]]["key"]
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if task in by_key:
            held[task] = entry["request"]
    return held


def chain_folders(root):
    """The attempt folders of this request's requeue chain other than `root`, oldest first: earlier
    requests of the chain and earlier attempts of this one."""
    out = []
    for ident in sorted(ancestors(root.name)):
        out += sorted(p for p in (general_job.POOL / "jobs").glob(ident + "-*")
                      if p.name != root.name and p.is_dir() and not p.is_symlink())
    return out


def inherit(root, spec):
    """Credit this request with the receipts the chain's earlier folders have accepted, and return the
    keys of the tasks the chain still has out (not planned here).

    Every step, before planning: for each task of this spec that this request has neither accepted nor
    carried, a receipt in an earlier folder's `accepted/` is hard-linked here and listed in `carried`,
    once. That covers a unit that landed in the predecessor while this request did not step at all (its
    hosts pending role), as well as one that lands during this step. Only folders judged under this
    request's own workload, manifest pin, bundle and worker code are used, as stow.credit's sources are.
    The smoke task is neither credited nor skipped: it qualifies this build. A task whose unit is still out
    is skipped; one whose unit ended with no receipt is not, and runs here. A task whose stowed receipt
    stow.credit has not judged yet is left to it, and a file it refused is never taken."""
    import stow
    waiting, bad = stow.awaiting(root), stow.rejected(root)
    smoke = general_job.key(spec["smoke"]["task"])
    keys = [general_job.key(t["id"]) for t in spec["tasks"]]
    here = general_job.read(root / "context") if (root / "context").is_file() else None
    if here is not None:
        have = {p.stem for p in (root / "accepted").glob("*.zip")}
        linked = {}     # task -> the request it came from
        for folder in chain_folders(root):
            try:
                origin = general_job.read(folder / "context")
                if not here.get("worker") or any(origin.get(k) != here.get(k) for k in (
                        "workload", "manifest", "bundle", "worker")):
                    continue
                theirs = set(os.listdir(folder / "accepted")) if (folder / "accepted").is_dir() else set()
                for task in keys:
                    file = folder / "accepted" / (task + ".zip")
                    if task == smoke or task in have or task + ".zip" not in theirs or not file.is_file():
                        continue
                    if task in waiting:
                        continue
                    if bad.get(task):
                        seen = os.stat(file, follow_symlinks=False)
                        if (seen.st_dev, seen.st_ino) in bad[task]:
                            continue
                    if general_job.accept(root, file, task):
                        linked[task] = folder.name.rsplit("-", 1)[0]
                        have.add(task)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                deferred("credit " + folder.name, exc)      # Not credited: the task runs here.
        if linked:
            with stow.recording(root):      # A crediting slice merges its verdicts into the same file.
                carried = general_job.read(root / "carried") if (
                    root / "carried").is_file() else dict(tasks={}, sources=[], refused={})
                carried["tasks"].update(linked)
                carried["sources"] = sorted(set(carried["tasks"].values()))
                general_job.atomic(root / "carried", json.dumps(carried, sort_keys=True))
    return {k for k in chain_units(root, spec) if k != smoke}


def wants_of(route, spec, tasks, smoke_done, previous):
    """The claim a request makes on room for these tasks (LaneRoute.holds_back, preempt)."""
    by_id = {t["id"]: t for t in spec["tasks"]}
    smoke = spec["smoke"]["task"]
    dropped = getattr(route, "unsuited", set())
    staged = getattr(route, "staged_on", None)     # A route that cannot say leaves every host claimed.
    hosts = {} if staged is None else dict(hosts=sorted(n for n in x86.state() if staged(n) and n not in dropped))
    # now and tried are for preempt(): whether the task could start at this step, and the slots it may not
    # use again. Only the smoke task can start until the smoke has qualified the build.
    return [dict(general_job.task_limits(spec, by_id[t]), network=general_job.network(spec, by_id[t]),
                 now=smoke_done or t == smoke, tried=sorted(previous.get(t, ())), avoid=sorted(dropped), **hosts)
            for t in tasks]


def room_for(name, folder_name, beside):
    """(True, []) when a queued request behind others may start: its smoke task has room beside what is
    claimed ahead of it, or a ready host still lacks its bundle, which its step stages. Else (False, what
    it claims from the requests behind it). Unplaceable, and a workload that is not approved, raise."""
    spec, _ = general_job.approved(name)
    route = LaneRoute(name, spec, folder_name, beside=beside)
    try:
        members = x86.state()
        if not route.staged_anywhere() or any(
                status == "ready" and not route.staged_on(n) for n, (status, *_) in members.items()):
            return True, []
        route.fits()
        facts = route.ready()
        floor = spec["resources"]["min_available_mib"] * 1024
        smoke = spec["smoke"]["task"]
        if any(route.admit(w, smoke, {}) for w in route.order(
                [n for n in facts if facts[n].get("available", 0) >= floor])):
            return True, []
        return False, wants_of(route, spec, [t["id"] for t in spec["tasks"]], False, {})
    finally:
        route.close()


def step(route, spec, pin, bundle, root, name, low=None, wants=None):
    if wants is not None:
        wants.clear()               # Nothing is wanted unless this step reaches its planning below.
    adopt_all()                     # Before everything: units no ledger knows are taken over first.
    route.sync_reservations()       # First: a restarted manager's bookings must see the units already out.
    others(root.name)               # The predecessors' units land in their own folders.
    import stow
    known = stow.known(root)                # Failed in an earlier request: no evidence about this build.
    crediting = stow.awaiting(root)         # Judged by stow.credit first: not planned until it has.
    awaiting = inherit(root, spec) | crediting
    if crediting:
        CREDITING.add(root.name)
    running = service(route, root, spec, bundle)
    waves = wave_folders(root)
    smoke = spec["smoke"]["task"]
    unsuited, smoked = judge_hosts(root, waves, smoke)
    route.unsuited = set(unsuited)
    attempts, previous, used, refusals, timed_out, flying, verified = ledger(waves, route.unsuited)
    accepted = {p.stem for p in (root / "accepted").glob("*.zip")}
    carried = set(general_job.read(root / "carried")["tasks"]) if (root / "carried").is_file() else set()
    key = general_job.key
    stuck = sorted(t for t in timed_out if key(t) not in accepted)
    smoke_done = verified[key(smoke)] >= spec["smoke"]["boards"]
    failed = general_job.exhausted(spec, attempts, accepted)    # closed as failed: the rest runs on
    pending = [t["id"] for t in spec["tasks"] if key(t["id"]) not in accepted and t["id"] not in failed]
    runnable = [t for t in pending if t not in stuck]
    outcomes = judged(waves, without_unsuited(route.unsuited))
    # Carried receipts too: this build verified them, so they weigh against "the build is broken".
    proven = len(accepted | crediting)

    def want(placed=()):
        """What the requests behind must leave room for: the tasks this one could run and did not place."""
        if wants is not None:
            wants[:] = wants_of(route, spec, [t for t in runnable if t not in flying
                                              and key(t) not in awaiting and t not in placed], smoke_done, previous)
    progress(root, spec, accepted, len(flying), len(waves))
    if stuck and (not runnable or smoke in stuck):
        by_id = {t["id"]: t for t in spec["tasks"]}
        raise general_job.TaskTimeout(stuck, [general_job.task_limits(spec, by_id[t])["timeout_seconds"] for t in stuck])
    broken = whole_failed(waves, route.unsuited, proven, known)
    if (not pending and smoke_done and not running and not crediting and not broken
            and not general_job.systemic(outcomes, failed, proven, known)):
        route.sync_reservations()
        return general_job.complete(name, pin, spec, root, bundle, None, waves, used, None, general_job.X86,
                                    failed=general_job.failure_reasons(outcomes, failed))
    fault, stranded = None, {}
    waiting_for = [t for t in runnable if t not in flying and key(t) not in awaiting]
    try:
        if route.unsuited:
            stranded = route.stranded(waiting_for, previous)
    except general_job.Unplaceable as exc:
        fault = exc
    # A task with no slot left ends the request only once nothing else can run.
    if stranded and not running and (len(stranded) == len(runnable) or (not smoke_done and smoke in stranded)):
        fault = general_job.Unplaceable(stranded[min(stranded)])
    if fault:
        pass
    elif (smoke in runnable and attempts[smoke] >= general_job.ATTEMPTS) or (
            not smoke_done and attempts[smoke] - verified[key(smoke)] >= general_job.ATTEMPTS) or (
            general_job.systemic(outcomes, failed, proven, known)):
        fault = general_job.InvalidEvidence("Repeated invalid evidence, retained for review")
    elif any(refusals[t] >= general_job.REFUSALS for t in pending):
        fault = general_job.BoardRefusals("Repeated board refusals: boards busy, short of memory or not ready; "
                                          "resume by submitting the workload again")
    elif broken:
        fault = ValueError("Whole wave failed")
    if fault:
        # No new task starts. The request ends when nothing of it runs, so no receipt is left behind.
        route.sync_reservations()
        if running:
            return None
        raise fault
    if not smoke_done and flying:
        route.sync_reservations()
        want()          # The tasks the smoke holds back still have the first claim on the room.
        return None     # The smoke task qualifies the build alone, before anything else starts.
    if low is not None:
        route.sync_reservations()
        if flying or running:
            return None
        raise low
    if not staged_here(route, root, name):
        route.sync_reservations()
        return None         # Registered but not yet staged on any host: the request waits for the stage.
    route.fits()
    facts = route.ready()
    floor = spec["resources"]["min_available_mib"] * 1024
    ready = route.order([n for n in facts if facts[n].get("available", 0) >= floor])
    if not smoke_done:      # A smoke attempt that failed is retried on another host first, when there is one.
        ready.sort(key=lambda n: smoked[SLOT.fullmatch(n)[1]])
    tasks = general_job.plan_wave(spec, accepted, attempts, previous, ready, smoke_done, route,
                                  frozenset(stuck) | frozenset(failed) | frozenset(flying) | frozenset(
                                      t["id"] for t in spec["tasks"] if general_job.key(t["id"]) in awaiting),
                                  carried, last=known) if ready else {}
    placed = True
    try:
        if tasks:
            _, admitted = route.audit(sorted(tasks), tasks)
            tasks = {n: t for n, t in tasks.items() if n in admitted}
        placed = launch(route, spec, bundle, root, waves, tasks, facts, flying, accepted) if tasks else True
    except Exception as exc:    # noqa: BLE001  units are out: a launch error defers to the next step
        if not (flying or running):
            raise
        deferred("launch", exc)
    want(set(tasks.values()))
    route.sync_reservations()
    if not placed and not flying and not running:
        raise ValueError("Controller storage low")
    return None


def others(request):
    """Service the units of every other request (a soak that a primary paused, a request that ended
    with units out): their receipts are collected and judged where they belong, and the slots are given
    back. Nothing launches. A request whose reviewed spec can no longer be read is abandoned (drain).
    A receipt collected here for a request in TEND is refilled by the tend that follows this step."""
    seen = {}
    for entry in inflight().values():
        if entry["request"] != request:
            seen[entry["request"]] = entry.get("workload")
    for other, name in sorted(seen.items()):
        try:
            if not name:
                abandon(other, name)
            elif drain(other, name, harvest=True) == 0:
                restow(other)
        except Exception:    # noqa: BLE001  one request's trouble never stops this one; it is tried again
            continue


def restow(request):
    """A request that was requeued with units out has now seen its last one land: its stowed index is
    written again, so a later request of the chain finds the receipts that arrived after the handover."""
    try:
        import spool
        import stow
        job = spool.get(request.rsplit("-", 1)[0])
        if job.get("runner") == "general" and job.get("status") in stow.STOPPED:
            job.update(stowed=stow.stow(job), landed=time.time())
            spool.save(job)
    except Exception as exc:    # noqa: BLE001
        deferred("restow " + request, exc)


def whole_failed(waves, unsuited=(), proven=0, known=frozenset()):
    """True when the last tasks tried for the first time all failed, with nothing verified since: the build is
    broken. general_job.fail_limit says how many it takes.
    A retry that fails says nothing new about the build, so it neither counts nor resets: a few tasks that can
    never pass do not end a request whose other work is done. The same holds for a task that failed in an
    earlier request (known, stow.known). Timeouts, failures on unsuited hosts and batches with an interrupted
    unit are passed over too."""
    failures, tried = 0, set()
    read = without_unsuited(unsuited)
    for folder in waves:
        kept = closed_batch(folder)
        if kept[3] if kept else any(folder.glob("*.preempted")):
            continue
        for task, failure in judged([folder], read):
            if failure is None:
                failures = 0
            elif failure[0] != general_job.TimedOut.__name__ and task not in tried and task not in known:
                tried.add(task)
                failures += 1
    return failures >= general_job.fail_limit(proven)


def progress(root, spec, accepted, flying, count):
    """What ./fleet jobs and result show for the request; `unsuited` only when a host was dropped."""
    import stow
    unsuited = unsuited_hosts(root)
    with stow.recording(root):
        # Read here: a crediting slice may have saved more since this step began.
        carried = set(stow.credited(root))
        out = dict(completed=len(accepted | carried), wave=count, assigned=flying, total=len(spec["tasks"]),
                   carried=len(carried))
        if unsuited:
            out["unsuited"] = unsuited
        if not flying and stow.awaiting(root):
            out["crediting"] = True
        general_job.atomic(root / "progress", json.dumps(out))


def launch(route, spec, bundle, root, waves, tasks, facts, flying, accepted):
    by_id = {t["id"]: t for t in spec["tasks"]}
    folder = root / ("wave-%04d" % len(waves))
    plan = {n: general_job.assignment(n, by_id[t], spec, facts[n], False) for n, t in tasks.items()}
    # What may still arrive at the controller: these receipts and those of every task in flight.
    budget = general_job.write_budget(tasks, spec) + general_job.write_budget(
        {w: t for t, w in flying.items()}, spec)
    with contextlib.ExitStack() as stack:
        try:
            stack.enter_context(general_job.reserved(root, budget))   # Before the plan: no batch is left behind.
        except ValueError:
            return False        # Controller storage low: nothing starts, what runs goes on.
        folder.mkdir(exist_ok=True)
        general_job.atomic(folder / "plan", json.dumps(general_job.options(
            root, spec["bundle"]["sha256"], plan, bundle, target=general_job.X86)))
        outcomes = route.launch(folder, plan)
        route.close()           # The x86 lock is released before anything is verified or written.
    for worker, outcome in sorted(outcomes.items()):
        if outcome == "unlaunched":
            finish(root, folder, spec, bundle, worker, plan[worker], "lost", False, lost=True)
        elif outcome != "started":
            finish(root, folder, spec, bundle, worker, plan[worker], outcome, outcome == "refused")
    progress(root, spec, accepted, len(flying) + sum(o == "started" for o in outcomes.values()), len(waves) + 1)
    close_if_whole(folder, general_job.read(folder / "plan"))
    return True


# ---------------------------------------------------------------- a first pass interrupts a soak

# Run on the host with unit names as arguments: {unit: KiB that ending it gives back}, its anonymous and
# tmpfs memory. Its page cache is left out: MemAvailable counts that as free already.
USAGE = """import json, subprocess, sys
out = {}
for unit in sys.argv[1:]:
    try:
        group = subprocess.run(["/usr/bin/systemctl", "--user", "show", "--property=ControlGroup", "--value", unit],
                               capture_output=True, text=True, timeout=10).stdout.strip()
        with open("/sys/fs/cgroup" + group + "/memory.stat") as fp:
            stat = dict(line.split() for line in fp)
        if group.strip("/"):
            out[unit] = (int(stat["anon"]) + int(stat["shmem"])) >> 10
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        pass
print(json.dumps(out))
"""


def usage(route, rec, units):
    """{unit: MiB} that ending each unit would really free on its host. A unit that cannot be read is
    missing, and then counts as freeing nothing."""
    try:
        rc, out = route.run(rec, ["/usr/bin/python3", "-I", "-B", "-", *sorted(units)], USAGE.encode(), timeout=40)
        found = json.loads(out) if rc == 0 else {}
        return {u: found[u] >> 10 for u in units if type(found.get(u)) is int and found[u] >= 0}
    except (OSError, ValueError, TypeError, AttributeError, subprocess.SubprocessError):
        return {}


def room(host, gone, want):
    """True when `want` fits on `host` once the units in `gone` have ended: the declared budget, the live
    free memory with only what those units really use added back, the scratch, a slot the task has not
    used, the loopback class and the request's own free-memory floor. host is standing()'s row."""
    used = sum(u["used"] for u in gone)
    free = min(host["budget"] + sum(u["peak"] for u in gone), host["live"] + used) - host["held"]
    slots = host["slots"] | {u["worker"] for u in gone}
    return (want["peak_ram_mib"] <= free
            and want["scratch_mib"] + want["output_mib"] <= host["disk"] + sum(u["disk"] for u in gone)
            and bool(slots - set(want["tried"]))
            and ("cpus" not in host or cpu_fits(
                host["others"] + [u["cpu"] for u in host["units"] if u not in gone], host["share"], host["cpus"]))
            and (want["network"] != "loopback" or host["loopback"])
            and host["available"] + used >= want["min_available_mib"])


def cheapest(host, want):
    """The units to end so that `want` fits on `host`, least work lost first and none that is not needed.
    [] when it fits as things are, None when it cannot fit."""
    if room(host, [], want):
        return []
    picked, left = [], sorted(host["units"], key=lambda u: (u["work"], u["unit"]))
    while left:
        picked.append(left.pop(0))
        if room(host, picked, want):
            for unit in sorted(picked, key=lambda u: -u["work"]):
                fewer = [u for u in picked if u is not unit]
                if room(host, fewer, want):
                    picked = fewer
            return picked
    return None


def choose(wants, hosts):
    """[(host, unit)] to end so that waiting tasks can start. Each task is placed in turn, in the order the
    request runs them, on the host where that loses the least work, and takes its room there, so no
    room is counted twice and no unit is ended for a task that still would not fit."""
    ending, hopeless = [], set()
    for want in sorted(wants, key=lambda w: -w["timeout_seconds"]):
        shape = json.dumps(want, sort_keys=True)
        if not want["now"] or shape in hopeless:
            continue
        plans = [(sum(u["work"] for u in picked), len(picked), name, picked)
                 for name, picked in ((n, cheapest(h, want)) for n, h in sorted(hosts.items())
                                      if n not in want.get("avoid", ()) and n in want.get("hosts", (n,)))
                 if picked is not None]
        if not plans:
            hopeless.add(shape)     # Room only shrinks from here: the same task would not fit later either.
            continue
        _, _, name, picked = min(plans, key=lambda p: p[:3])
        host = hosts[name]
        for unit in picked:
            ending.append((name, unit["unit"]))
            host["units"].remove(unit)
            leave(host, unit)
        host["slots"].remove(sorted(host["slots"] - set(want["tried"]))[0])
        host["held"] += want["peak_ram_mib"]
        if "cpus" in host:
            host["others"].append(host["share"])
        host["disk"] -= want["scratch_mib"] + want["output_mib"]
    return ending


def leave(host, unit):
    """Count `unit` as ended on standing()'s row."""
    host["budget"] += unit["peak"]
    host["live"] += unit["used"]
    host["available"] += unit["used"]
    host["disk"] += unit["disk"]
    host["slots"].add(unit["worker"])


def standing(route, rec, row, soaks, used=None):
    """What choose() needs to know of one host: its declared budget less every running peak, its live free
    memory, scratch and free slots, and the soak units on it. A unit already marked to end counts as
    ended, so a stop still under way is not answered with another. used: usage(), or None to take each
    unit's declared peak (the first, optimistic look)."""
    name = rec["name"]
    _, tasks, _, disk = route.free(rec, row)
    info = dict(budget=x86.effective(rec, row)[0], disk=disk, loopback=x86.loopback_ready(rec, row), units=[],
                live=(int(row["available"]) >> 10) - x86_hosts.HOST_FLOOR_MIB, available=int(row["available"]) >> 10,
                held=x86_book.headroom(name) + x86_book.booked(name), slots={"%s.%d" % (name, i) for i in range(tasks)})
    here = [e for e in inflight().values() if e["host"] == name]
    info["slots"] -= {e["worker"] for e in here}
    info["budget"] -= sum(e["peak"] for e in here)
    if row.get("cpus") is not None and all(
            len(SHARES.get((e.get("workload"), name), ())) >= SHARE_MIN for e in here):
        # Known shares only: after a restart every unit counts a whole CPU, and none is ended for that.
        info.update(cpus=row["cpus"], share=cpu_share(route.name, name),
                    others=[cpu_share(e.get("workload"), name) for e in here if e["request"] not in soaks])
    for entry in here:
        if entry["request"] not in soaks:
            continue
        unit = dict(unit=entry["unit"], worker=entry["worker"], peak=entry["peak"], disk=entry["disk"],
                    cpu=cpu_share(entry.get("workload"), name),
                    work=max(0, time.time() - entry["started"]),
                    used=entry["peak"] if used is None else min(entry["peak"], used.get(entry["unit"], 0)))
        if interrupted(Path(entry["folder"]), entry["worker"]):
            leave(info, unit)
        else:
            info["units"].append(unit)
    return info


def preempt(folder_name, name, wants, soaks, ahead=None):
    """A waiting first pass takes the room of running soak units (Alex, 2026-12-22), and only the room it
    can use: his "x86 soak should use capacity the primary can't" leaves every other unit running.

    wants are the tasks the first pass's own step just now could not place, soaks the soak requests'
    folders. The stored snapshots decide first whether any unit is worth ending. If so the hosts are
    probed live under the x86 lock with audit()'s checks, the units' real memory is read, and the choice
    is made again on that. Each chosen unit is marked (WORKER.preempted) before anything is stopped;
    service() does the stopping, here and at every later step until the unit has ended, so a restart or
    a silent host loses nothing. The freed room goes to the first pass at its next step: it plans before
    the soak, and holds_back keeps the soak off the host meanwhile. ahead: the claims of the primaries
    before this one; a host held for them is left alone, as this request could not use it. Returns the
    units marked."""
    spec, _ = general_job.approved(name)
    floor = spec["resources"]["min_available_mib"]
    wants = [dict(w, min_available_mib=floor) for w in wants]
    entries = {u: e for u, e in inflight().items() if e["request"] in soaks}
    if not wants or not entries:
        return []
    route = LaneRoute(name, spec, folder_name)
    try:
        route.load_running()
        members = {n: m for n, m in x86.state().items() if m[0] == "ready" and route.staged_on(n)
                   and not x86.fault_path(n).exists()}
        if ahead:
            behind = LaneRoute(name, spec, folder_name, beside=ahead)
            behind.ready()
            for n in [n for n in behind.info if behind.holds_back(n)]:
                members.pop(n, None)
        guess = choose(wants, {n: standing(route, m[1], m[2], soaks) for n, m in members.items()})
        if not guess or not x86_general.wait_lock(route.stack, 0):
            return []           # Nothing to gain, or the lock is busy: the next step looks again.
        release, hosts = x86.read(x86.base() / "release"), {}
        for host in sorted({h for h, _ in guess}):
            rec, before = members[host][1:3]
            try:
                row = route.probe(rec)
                receipt = x86.read(x86.base() / "managed" / (host + ".json"))
                if (x86.passing(x86.checks(rec, row, receipt, release, time.time()))
                        and row["boot"] == before["boot"] and vouched(host, row)):
                    units = [u for u, e in entries.items() if e["host"] == host]
                    hosts[host] = standing(route, rec, row, soaks, usage(route, rec, units))
            except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
                continue        # A host that cannot be read gives nothing up.
        ending = [unit for _, unit in choose(wants, hosts)]
    finally:
        route.close()
    for unit in ending:
        entry = entries[unit]
        x86.atomic(Path(entry["folder"]) / (entry["worker"] + ".preempted"), json.dumps(
            dict(unit=unit, by=folder_name, utc=time.time())))
        print("Soak unit interrupted", unit, "on", entry["host"], "for", folder_name, flush=True)
    for request, workload in sorted({(entries[u]["request"], entries[u].get("workload")) for u in ending}):
        drain(request, workload)
    return ending


# ---------------------------------------------------------------- stop, build change, restart

def drain(folder_name, name, route=None, harvest=False):
    """Service the units a request has in flight without launching any (an operator stop, a changed
    pin, the restart limit). Receipts of tasks that finish are verified and accepted, so stow.py credits
    them. Returns how many still run: the request ends when it is zero. When the reviewed spec can no
    longer be read, the receipts cannot be judged and the units are stopped (abandon). harvest: a step is
    only collecting another request's receipts (others). Any other caller wants no new task for this one."""
    if not harvest:
        TEND.pop(folder_name, None)
    adopt_all()
    try:
        spec, pin, bundle, root = prepare(folder_name, name, judging=True)
    except RuntimeError as exc:     # The verifier is unreachable: nothing is judged, nothing is stopped.
        deferred("drain " + folder_name, exc)
        return max(1, sum(e["request"] == folder_name for e in inflight().values()))
    except (general_job.RegistryError, ValueError, OSError, KeyError):
        return abandon(folder_name, name)
    route = route or LaneRoute(name, spec, folder_name)
    try:
        for unit, entry in inflight().items():
            if entry["request"] == folder_name and route.memo.get(unit, {}).get("fresh"):
                route.memo[unit]["due"] = 0.0      # A drain launches nothing: no reason to wait to look.
        route.sync_reservations()
        left = service(route, root, spec, bundle)
        route.sync_reservations()
        return left
    finally:
        route.close()


def abandon(folder_name, name=None):
    """Stop the units of a request whose receipts cannot be judged, and give the slots back. Their
    batches close with the tasks lost (no attempt charged). Returns 0."""
    mine = {u: e for u, e in inflight().items() if e["request"] == folder_name}
    hosts = {r["name"]: r for r in x86_hosts.records()}
    for unit, entry in mine.items():
        if entry["host"] in hosts:
            x86.stop(x86.remote, hosts[entry["host"]], unit)
        forget(unit)
    root = general_job.POOL / "jobs" / folder_name
    for folder in sorted(q.parent for q in root.glob("wave-*/plan")):
        if (folder / "checked").exists():
            continue
        plan = general_job.read(folder / "plan")
        for worker in plan["assignments"]:
            if not (folder / (worker + ".result")).is_file():
                general_job.atomic(folder / (worker + ".result"), json.dumps(dict(empty(), lost=[worker])))
                x86.atomic(folder / (worker + ".outcome"), json.dumps("lost"))
        close_if_whole(folder, plan)
    return 0


# ---------------------------------------------------------------- staging bundles on busy hosts

HERE = Path(__file__).resolve().parent
# The stage-only play: the bundle tasks of x86_role.yml and nothing else (no runner, no slot cap, no unit).
# Not in x86.ROLE, so staging moves no role fingerprint. Pinned here instead: this file is a request pin
# input (x86_general.PIN_FILES), and a play that does not hash to this literal is never run.
BUNDLES_PLAY = "x86_bundles.yml"
BUNDLES_PLAY_SHA256 = "3732a9d1c5a56afe25d9209b26ecb67de53647f38636a5fd56cdfdd48fa78757"
STAGE_RETRY = 600       # Seconds between two tries to stage the same bundle on the same host.
STAGE_TRIES = {}        # (host, bundle digest) -> monotonic time of the last try in this process
WAITING = {}            # request folder -> the reason it last waited for, so the log says it once


def bundle_entry(name, spec):
    """x86_general.staged()'s entry for one registered workload: what the stage play needs."""
    digest = x86_general.extract(name)
    return dict(sha=digest, dir=str(x86_general.folder() / digest),
                manifest=str(x86_general.folder() / (digest + ".json")),
                zip=str(general_job.bundle_path(name, spec)), zip_sha=spec["bundle"]["sha256"],
                binaries=json.dumps(spec["build"]["binaries"], sort_keys=True, separators=(",", ":")))


def bundles_play(names, folder, staged):
    """Run x86_bundles.yml on the named hosts with the bundles `staged`. The hosts Ansible reports clean.
    The play's environment, inventory, timeout and recap reading are x86.play's."""
    path = HERE / BUNDLES_PLAY
    general_job.require(hashlib.sha256(path.read_bytes()).hexdigest() == BUNDLES_PLAY_SHA256,
                        "x86_bundles.yml differs from its reviewed pin; nothing was staged")
    selected = folder / "selected"
    selected.write_text("\n".join(sorted(names)) + "\n")
    extra = folder / "bundles.json"
    extra.write_text(json.dumps(dict(x86_bundles=list(staged))))
    pool = x86_hosts.POOL
    env = dict(os.environ, ANSIBLE_CONFIG=str(HERE / "ansible.cfg"), ANSIBLE_HOME=str(pool / "ansible-home"),
               ANSIBLE_LOCAL_TEMP=str(pool / "ansible-home/tmp"), ANSIBLE_NOCOLOR="1", ANSIBLE_FORCE_COLOR="0",
               ANSIBLE_HOST_KEY_CHECKING="True")
    env["PATH"] = str(pool / "venv/bin") + os.pathsep + env["PATH"]
    cmd = [str(pool / "venv/bin/ansible-playbook"), "-i", str(HERE / "x86_inventory.py"), str(path),
           "--limit", "@" + str(selected), "-e", "@" + str(extra), "--forks", str(len(names))]
    with (folder / "log").open("wb") as log, host_sessions(names):
        proc = subprocess.Popen(cmd, cwd=x86.ROOT, env=env, stdout=log, stderr=log, start_new_session=True)
        try:
            proc.wait(timeout=x86.PLAY_SECONDS)
        except subprocess.TimeoutExpired:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
            return []
    clean = []
    for line in (folder / "log").read_text(errors="replace").splitlines():
        m = re.match(r"^(x86-[a-z0-9-]+)\s+:\s+ok=", line)
        if m and m[1] in names:
            fields = {k: int(v) for k, v in re.findall(r"(\w+)=(\d+)", line)}
            if fields.get("ok") and fields.get("unreachable") == fields.get("failed") == 0:
                clean.append(m[1])
    return clean


def stage_missing(entries=None, hosts=None, wait=0, play=None, clock=time.monotonic):
    """Stage registered x86 bundles on ready hosts whose role receipt does not list them, busy or not, and
    add them to the receipt. Only the stage-only play runs (bundles_play): the runner, the slot cap and
    every running unit are left as they are, and an existing stage is never replaced (only missing digests
    are sent, and a stage that checks current is not touched). Under the x86 lock, so it never overlaps
    apply, a probe or a launch; with wait=0 a busy lock defers it to a later step. A host is tried again for
    the same bundle only after STAGE_RETRY seconds. entries: bundle_entry rows (default every registered x86
    bundle, x86.bundles()); hosts: names to consider (default every ready host). {staged, failed} or {}."""
    stack = contextlib.ExitStack()
    with stack:
        if not x86_general.wait_lock(stack, wait):
            return dict(deferred="x86 lock busy")
        entries = x86.bundles() if entries is None else entries
        members, now, todo = x86.state(), clock(), {}
        for name, (status, rec, row, _) in sorted(members.items()):
            if status != "ready" or (hosts is not None and name not in hosts):
                continue
            have = set(x86.read(x86.base() / "managed" / (name + ".json")).get("bundles", ()))
            missing = [e for e in entries if e["sha"] not in have
                       and now - STAGE_TRIES.get((name, e["sha"]), now - STAGE_RETRY) >= STAGE_RETRY]
            if missing:
                todo[name] = missing
        if not todo:
            return {}
        union = list({e["sha"]: e for rows in todo.values() for e in rows}.values())
        for name, rows in todo.items():
            for e in rows:
                STAGE_TRIES[(name, e["sha"])] = now
        folder = x86.new_dir("stage")
        try:
            clean = (play or bundles_play)(sorted(todo), folder, union)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            deferred("stage", exc)
            clean = []
        done = []
        for name in clean:
            path = x86.base() / "managed" / (name + ".json")
            receipt = x86.read(path)
            if not receipt or receipt.get("boot") != members[name][2].get("boot"):
                continue        # Rebooted or re-applied meanwhile: its next apply stages it.
            receipt["bundles"] = sorted(set(receipt.get("bundles", ())) | {e["sha"] for e in todo[name]})
            receipt["staged"] = dict(utc=time.time(), evidence=str(folder))
            x86.atomic(path, json.dumps(receipt))
            done.append(name)
        print("Lane staged", len(union), "bundle(s) on", ",".join(done) or "no host",
              "failed", ",".join(sorted(set(todo) - set(done))) or "none", flush=True)
        return dict(staged=done, failed=sorted(set(todo) - set(done)))


def staged_here(route, root, name):
    """True when the request's bundle is staged on some enabled host. Every ready host that lacks it is
    staged first (stage_missing, rate limited), so a bundle registered while the hosts are busy is staged
    without an apply. False means the request waits: `waiting` in its folder says why."""
    members = x86.state()
    if any(s == "ready" and not route.staged_on(n) for n, (s, *_) in members.items()):
        try:
            stage_missing([bundle_entry(name, route.spec)])
        except Exception as exc:    # noqa: BLE001  the next step tries again
            deferred("stage " + name, exc)
    marker = root / "waiting"
    if route.staged_anywhere():
        marker.unlink(missing_ok=True)
        WAITING.pop(root.name, None)
        return True
    why = "bundle not staged on any enabled x86 host yet; staged automatically on the next ready host"
    if route.unsuited:
        why = "no host left for this request has the bundle (unsuited: %s)" % ",".join(sorted(route.unsuited))
    if WAITING.get(root.name) != why:
        print("Lane waiting", root.name, why, flush=True)
        WAITING[root.name] = why
    general_job.atomic(marker, json.dumps(dict(utc=time.time(), reason=why)))
    return False


# ---------------------------------------------------------------- operator commands

APPLY_WAIT = 300


def unadopted(members, busy):
    """`busy` plus the hosts with a unit the ledger does not list: one the host's last probe vouches for
    (the row's lane units) that is not in inflight/, or one an unsettled `.detached` note names (a blocking
    controller's wave that has not been adopted yet). Applying such a host would replace the runner under
    a running task."""
    out = {host: list(units) for host, units in busy.items()}
    for host, (status, rec, row, found) in members.items():
        try:
            units = list(row.get("lane", {}).get("units", ()))
        except (AttributeError, TypeError):
            units = ["unknown"]
        if units:
            out.setdefault(host, []).extend(units)
    for note in glob_notes():
        out.setdefault(note["host"], []).append(note["unit"])
    return {host: sorted(set(units)) for host, units in out.items()}


def unsettled():
    """(batch folder, worker, note) for every `.detached` note of every request's batches that has no verdict
    yet: no result for its slot and no `checked` file for the batch."""
    for path in sorted((general_job.POOL / "jobs").glob("*/wave-*/*.detached")):
        worker = path.name[:-len(".detached")]
        if (path.parent / (worker + ".result")).is_file() or (path.parent / "checked").is_file():
            continue
        try:
            note = json.loads(path.read_bytes())
            assert type(note["host"]) is str and type(note["unit"]) is str
        except (OSError, ValueError, KeyError, TypeError, AssertionError):
            continue
        yield path.parent, worker, note


def glob_notes():
    """The notes of `unsettled` (listed or not in the ledger: a host is busy either way)."""
    for _, _, note in unsettled():
        yield note


def adopt_all():
    """Take every unsettled `.detached` note that has no ledger entry into inflight/, whatever request it
    belongs to, before anything else in a step. A blocking controller wrote these notes and no ledger; a
    request handed over (or ended) before one of its steps ran leaves them unmanaged, and its units would
    run unseen by admission, the skip and the credit. The limits come from the batch's plan row and the
    workload from the request's context, as `adopt` reads them. Never raises: a note that cannot be read
    stays for the next step."""
    try:
        known = set(inflight())
        for folder, worker, note in unsettled():
            if note["unit"] in known:
                continue
            try:
                row = general_job.read(folder / "plan")["assignments"][worker]
                if adopt(None, folder.parent, folder, worker, row, note):
                    known.add(note["unit"])
            except (OSError, ValueError, KeyError, TypeError) as exc:
                deferred("adopt " + note["unit"], exc)
    except Exception as exc:    # noqa: BLE001
        deferred("adopt", exc)


def apply(run=None, wait=APPLY_WAIT, sleep=time.sleep, clock=time.monotonic):
    """`./fleet x86 apply` for a lane that holds its lock only between steps.

    x86.apply takes the x86 lock without waiting; here it waits up to `wait` seconds for the lane's
    launch step to finish. A host with a unit in flight is left alone (reported under `busy`, with its
    unit count): the role would replace the staged runner and the slot cap under a running task. A host
    with none is applied, while the other host keeps running. The lock decides the race: a launch
    writes its unit to inflight/ under the lock, and this reads inflight/ under the same lock, inside
    x86.apply's first read of the states."""
    real, seen = x86.state, {}

    def state(now=None):
        members = real(now)
        busy = unadopted(members, running_hosts())
        seen.update(busy)
        return {n: (("held" if n in busy and s in ("pending", "ready") else s), rec, row, found)
                for n, (s, rec, row, found) in members.items()}

    deadline = clock() + wait
    x86.state = state
    try:
        while True:
            try:
                result = x86.apply(run)
                break
            except BlockingIOError:
                if clock() >= deadline:
                    raise
                sleep(5)
    finally:
        x86.state = real
    if seen:
        result = dict(result, busy={host: len(units) for host, units in sorted(seen.items())})
        # A busy host keeps its runner and slot cap, but a newly registered bundle is staged on it.
        staged = stage_missing(hosts=set(seen), wait=wait)
        if staged:
            result["staged"] = staged
    return result


def refresh(once, sleep=time.sleep, clock=time.monotonic):
    """once() is x86.refresh, which skips when the x86 lock is held. A lane step holds it for seconds, so
    while a host is held by the hooks check alone, try again for up to REFRESH_RETRY_SECONDS (with x86's
    own 240 s, inside the unit's TimeoutStartSec) instead of leaving it to the next timer run."""
    deadline = clock() + REFRESH_RETRY_SECONDS
    result = once()
    while result.get("skipped") and clock() < deadline and held_for_hooks():
        sleep(REFRESH_RETRY_GAP)
        result = once()
    return result


def scheduled(argv):
    """`x86.py refresh` with that retry."""
    once = x86.refresh
    x86.refresh = lambda: refresh(once)
    try:
        return x86.main(argv)
    finally:
        x86.refresh = once


# ---------------------------------------------------------------- one controller SSH session per host at a time
# x86_probe.scan lists every session scope of the slot account that is not its own, the lane's relay or a
# slot. The controller's own sessions overlap (the refresh probe, the lane's parallel audit probes, its
# polls, fetches and launches, a stage or apply play), so a probe could see another controller session as
# a foreign process and hold the host ("hooks", 2026-12-22, Gangleri and Munin). Every controller session
# to one host is serialized behind a per-host lock instead: x86.remote and x86.play are wrapped here, in
# the controller, so neither the probe nor the role changes. A session that is not the controller's still
# shows and still holds the host. The one call left unwrapped is a gated slot that holds its session to
# the end (no detach): only x86.py's own runs use it, under x86.exclusive, which every probe path takes too.
SESSION_SETTLE = 0.25     # seconds the lock is kept after a session ends, so its scope is gone before the next


def host_lock_folder():
    return x86.base() / "hostlocks"


@contextlib.contextmanager
def host_sessions(names, settle=None):
    """Hold the session lock of every host in names, taken in sorted order so two holders never wait on
    each other. Blocks: every holder is bounded by its own SSH or play timeout, and a dead one releases."""
    folder = host_lock_folder()
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    with contextlib.ExitStack() as stack:
        for name in sorted(set(names)):
            general_job.require(x86_hosts.NAME.fullmatch(name) is not None, "Invalid x86 host name")
            handle = stack.enter_context((folder / (name + ".lock")).open("a"))
            fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            time.sleep(SESSION_SETTLE if settle is None else settle)


def install():
    """Wrap x86.remote and x86.play with the per-host session lock, once per process."""
    if getattr(x86.remote, "host_locked", False):
        return
    remote, play = x86.remote, x86.play

    def locked_remote(rec, argv, stdin=b"", timeout=60, token=None, conf=None, detach=None):
        if token is not None and detach is None:
            return remote(rec, argv, stdin, timeout, token, conf, detach)
        with host_sessions([rec["name"]]):
            return remote(rec, argv, stdin, timeout, token, conf, detach)

    def locked_play(names, folder, staged=(), caps=None):
        with host_sessions(names):
            return play(names, folder, staged, caps)
    locked_remote.host_locked = locked_play.host_locked = True
    locked_remote.unlocked, locked_play.unlocked = remote, play
    x86.remote, x86.play = locked_remote, locked_play


install()


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(prog="fleet x86", description="x86 lane commands that know the units it runs")
    argv = sys.argv[1:] if argv is None else list(argv)
    if argv[:1] != ["apply"]:
        try:                        # every other x86 command, with this process's SSH sessions locked per host
            return (scheduled if argv[:1] == ["refresh"] else x86.main)(argv)
        except (ValueError, BlockingIOError) as error:      # as x86.py's own entry point reports them
            raise SystemExit(str(error)) from None
    parser.add_argument("action", choices=("apply",))
    args = parser.parse_args(argv)
    result = apply()
    print(json.dumps(result, sort_keys=True))
    if result.get("failed") or result.get("policy_update_required"):
        raise SystemExit(1)


if __name__ == "__main__":
    os.umask(0o077)
    sys.exit(main())

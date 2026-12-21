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
"""
import collections
import concurrent.futures
import contextlib
import json
import os
from pathlib import Path
import secrets
import subprocess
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
# unit -> dict(blind, gone, due): what the polls of one unit remember between steps. One per process: a
# Route is made afresh at every step, and a memo kept on it would forget the contact and inactivity
# clocks each time, so no unit would ever be given up on.
MEMO = {}
# Consecutive steps in which the handling of one unit (or of one batch folder) raised something unexpected.
# Such an error is logged and the step goes on: the unit and its ledger entry stay and the next step tries
# again. After RETRY_LIMIT in a row the unit is given up as lost, without an attempt charged.
FAILS = {}
# unit -> (status, receipt bytes): a unit's result the host has already discarded (poll removes its files),
# kept until its verdict is. A step that fails after the fetch finds it here and does not poll again.
HELD = {}
RETRY_LIMIT = 10


class Outlived(OSError):
    """A detached slot still running past its limits: stopped and lost, not retried."""


def deferred(what, exc):
    print("Lane deferred", what, type(exc).__name__, flush=True)
    print("".join(traceback.format_exception(exc)), end="", flush=True)


def failing(key, exc):
    """Count one more unexpected error on `key`. True when the limit is reached."""
    deferred(key, exc)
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

    def __init__(self, name, spec, request, **kw):
        super().__init__(name, spec, **kw)
        self.request = request
        self.running = {}
        self.memo = MEMO

    def load_running(self):
        self.running = {}
        for entry in inflight().values():
            row = self.running.setdefault(entry["host"], dict(peak=0, disk=0, workers=set()))
            row["peak"] += entry["peak"]
            row["disk"] += entry["disk"]
            row["workers"].add(entry["worker"])

    def free(self, rec, row):
        """As Route.free, less what the running tasks declared: the budget they hold and the scratch
        they may write. The live free memory still caps it, so a foreign load is seen."""
        budget, tasks = x86.effective(rec, row)
        run = self.running.get(rec["name"], {})
        total = int(row["scratch_total_kib"]) >> 10
        disk = max(0, (int(row["scratch_kib"]) >> 10) - max(x86_general.DISK_RESERVE_MIB, total // 10)
                   - run.get("disk", 0))
        free = x86_book.limit(max(0, budget - run.get("peak", 0)), row) - x86_book.booked(rec["name"])
        return budget, tasks, max(0, free), disk

    def ready(self):
        """Slots of ready hosts that no unit in flight holds."""
        self.load_running()
        taken = {w for row in self.running.values() for w in row["workers"]}
        return {w: f for w, f in super().ready().items() if w not in taken}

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
        for host in sorted({SLOT.fullmatch(w)[1] for w in workers}):
            status, rec, before, _ = members.get(host, ("missing", None, {}, {}))
            if status != "ready" or not self.staged_on(host):
                continue
            mine = [w for w in workers if SLOT.fullmatch(w)[1] == host]
            run = self.running.get(host, dict(peak=0, disk=0, workers=set()))
            try:
                row = self.probe(rec)
                receipt = x86.read(x86.base() / "managed" / (host + ".json"))
                ok = x86.passing(x86.checks(rec, row, receipt, release, now)) and row["boot"] == before["boot"]
                ok = ok and vouched(host, row)
                budget, count, free, disk = self.free(rec, row)
                need = sum(self.limits[tasks[w]]["peak_ram_mib"] for w in mine) if tasks else 0
                space = sum(self.limits[tasks[w]]["scratch_mib"] + self.limits[tasks[w]]["output_mib"]
                            for w in mine) if tasks else 0
                ok = ok and need <= free and space <= disk and len(mine) + len(run["workers"]) <= count
                ok = ok and (not need or x86_book.reserve(host, run["peak"] + need, budget))
            except (OSError, ValueError, KeyError, TypeError):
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
            self.note(folder, worker, rec, unit, limits, started)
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
        return "started"

    def poll(self, rec, unit, started, limits):
        """One look at a detached unit. None while it runs; (status, receipt bytes) when it ended.
        Route.collect's rules, one poll at a time: Lost after contact failed for x86.contact_budget()
        seconds or the unit was inactive without a result for x86.GONE_SECONDS; OSError when it ran
        x86.DETACH_GRACE s past RuntimeMaxSec or its receipt did not arrive whole."""
        seconds = limits["timeout_seconds"]
        memo = self.memo.setdefault(unit, dict(blind=None, gone=None, due=0.0))
        now = self.clock()
        if now < memo["due"]:
            return None
        memo["due"] = now + (x86.LONG_POLL_SECONDS if seconds > general_job.NO_RETRY_SECONDS else x86.POLL_SECONDS)
        began = now - max(0, time.time() - started)
        ends = x86.runtime_margin(seconds)
        try:
            code, reply = x86.long_call(rec, "poll", unit, unit, timeout=40, run=self.run)
            state = json.loads(reply) if code == 0 else None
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
            memo["gone"] = (None if state["active"] else now if memo["gone"] is None else memo["gone"])
            if memo["gone"] is not None and now - memo["gone"] >= x86.GONE_SECONDS:
                raise x86_general.Lost("A detached slot ended without a result")
            if now > began + seconds + ends + x86.DETACH_GRACE:
                raise Outlived("A detached slot outlived its limits")
            return None
        data = b""
        if state["size"]:
            code, data = x86.long_call(rec, "fetch", unit, timeout=120, run=self.run)
            if code != 0 or len(data) != state["size"]:
                raise OSError("Could not fetch a detached receipt whole")     # Retried: the host still holds the files.
        x86.long_call(rec, "discard", unit, timeout=40, run=self.run)
        status = state["rc"]
        if not data and status not in x86_general.KNOWN_STATUS and now - began >= seconds + ends - 5:
            status = x86.UNIT_TIMEOUT
        return status, data


def forget(unit):
    (inflight_dir() / (unit + ".json")).unlink(missing_ok=True)
    HELD.pop(unit, None)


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
    try:
        got = general_job.verify(folder / (worker + ".zip"), row, spec, bundle)
    except (ValueError, OSError, KeyError, TypeError, StopIteration, zipfile.BadZipFile,
            subprocess.SubprocessError) as exc:
        result["failed"][worker] = [type(exc).__name__, str(exc)[:140]]
        return result
    result["verified"].append(row["key"])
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


def batch_results(folder, plan):
    """{worker: result dict or None (running)} for one batch, closed or open."""
    if (folder / "checked").exists():
        done = general_job.read(folder / "checked")
        return {w: dict(empty(), failed={w: done["failed"][w]} if w in done["failed"] else {},
                        lost=[w] if w in done["lost"] else [], refused=[w] if w in done["refused"] else [],
                        verified=[plan["assignments"][w]["key"]] if plan["assignments"][w]["key"] in done["verified"]
                        else [])
                for w in plan["assignments"]}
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


def service(route, root, spec, bundle):
    """Poll every unit in flight for this request, settle and judge the ones that ended, close the
    batches that are whole. Returns the number of units still running. An unexpected error in one batch
    folder or one unit is logged and deferred to the next step (guard, failing); the ledger and the units
    are left as they are."""
    waves = sorted(q.parent for q in root.glob("wave-*/plan"))
    running = 0
    try:
        for entry in inflight().values():       # A unit whose verdict is kept is settled: a crash left its entry.
            if entry["request"] == root.name and (Path(entry["folder"]) / (entry["worker"] + ".result")).is_file():
                forget(entry["unit"])
    except Exception as exc:    # noqa: BLE001
        deferred("sweep", exc)
    for folder in waves:
        if (folder / "checked").exists():
            continue
        try:
            running += service_folder(route, root, spec, bundle, folder)
            FAILS.pop(str(folder), None)
        except Exception as exc:    # noqa: BLE001  deferred: the next step tries this folder again
            if failing(str(folder), exc):
                try:
                    give_up(route, root, spec, bundle, folder)
                    FAILS.pop(str(folder), None)
                except Exception as again:    # noqa: BLE001
                    deferred("give up " + str(folder), again)
            else:
                running += sum(1 for e in inflight().values() if e["folder"] == str(folder))
    return running


def give_up(route, root, spec, bundle, folder):
    """The same folder raised RETRY_LIMIT steps in a row: stop its units and close what has no result as
    lost, with no attempt charged."""
    plan = general_job.read(folder / "plan")
    hosts = {r["name"]: r for r in x86_hosts.records()}
    for unit, entry in inflight().items():
        if entry["folder"] == str(folder):
            if entry["host"] in hosts:
                x86.stop(route.run, hosts[entry["host"]], unit)
            forget(unit)
            route.memo.pop(unit, None)
            HELD.pop(unit, None)
    for worker, row in plan["assignments"].items():
        if not (folder / (worker + ".result")).is_file():
            finish(root, folder, spec, bundle, worker, row, "lost", False, lost=True)
    close_if_whole(folder, plan)


def service_folder(route, root, spec, bundle, folder):
    plan = general_job.read(folder / "plan")
    rows = plan["assignments"]
    running = 0
    mine = inflight()
    pending = []
    for worker, row in rows.items():
        if (folder / (worker + ".result")).is_file():
            continue
        note = general_job.read(folder / (worker + ".detached")) if (folder / (worker + ".detached")).is_file() else None
        has_zip = (folder / (worker + ".zip")).exists()
        if note is not None and note.get("unit") in mine:
            pending.append((worker, row, note))
            continue
        if note is not None and not has_zip and adopt(route, root, folder, worker, row, note):
            pending.append((worker, row, note))
            continue
        if has_zip:
            finish(root, folder, spec, bundle, worker, row, "receipt", False)   # Collected before a crash.
            continue
        # No unit in flight and no receipt: it refused before it detached, or a launch was cut off.
        refused = worker in set(general_job.refused(folder))
        finish(root, folder, spec, bundle, worker, row, "refused" if refused else "lost", refused,
               lost=not refused)

    def one(item):
        worker, row, note = item
        rec = {r["name"]: r for r in x86_hosts.records()}.get(note["host"])
        if rec is None:
            return worker, ("lost", None)       # The host is no longer a record: nothing can be polled.
        if note["unit"] in HELD:
            return worker, HELD[note["unit"]]
        try:
            got = route.poll(rec, note["unit"], float(note["started"]), row["limits"])
            if got is not None:
                HELD[note["unit"]] = got
            return worker, got
        except x86_general.Lost:
            return worker, ("lost", None)
        except Outlived:
            x86.stop(route.run, rec, note["unit"])
            return worker, ("lost", None)
        except Exception as exc:    # noqa: BLE001  anything else is unexpected: kept, counted, tried again
            return worker, ("error", exc)
    with concurrent.futures.ThreadPoolExecutor(max_workers=STEP_THREADS) as pool:
        polled = dict(pool.map(one, pending))
    limit = (spec["resources"]["output_mib"] + 1) * general_job.MIB
    for worker, row, note in pending:
        unit = note["unit"]
        got = polled[worker]
        try:
            if got is None:
                running += 1
                FAILS.pop(unit, None)
                continue
            if got[0] == "error":
                raise got[1]
            rec = {r["name"]: r for r in x86_hosts.records()}.get(note["host"])
            if got[0] == "lost":
                outcome = "lost"
            else:
                outcome = route.settle(folder, worker, rec, unit, got[0], got[1] or b"", limit, row)
            finish(root, folder, spec, bundle, worker, row, outcome, outcome == "refused")
            forget(unit)        # After the verdict: a crash in between is swept at the next step.
            route.memo.pop(unit, None)
            FAILS.pop(unit, None)
            HELD.pop(unit, None)
        except Exception as exc:    # noqa: BLE001
            if failing(unit, exc):
                rec = {r["name"]: r for r in x86_hosts.records()}.get(note["host"])
                if rec is not None:
                    x86.stop(route.run, rec, unit)
                finish(root, folder, spec, bundle, worker, row, "lost", False, lost=True)
                forget(unit)
                route.memo.pop(unit, None)
                FAILS.pop(unit, None)
                HELD.pop(unit, None)
            else:
                running += 1
    close_if_whole(folder, plan)
    return running


def finish(root, folder, spec, bundle, worker, row, outcome, refused, lost=False):
    """Judge one ended slot, keep its verdict and its outcome."""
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


def ledger(waves):
    """attempts, previous, used, refusals, timed_out, running tasks and their workers over every batch,
    closed or open, as general_job.submit derives them from closed waves alone."""
    attempts, previous, used = collections.Counter(), collections.defaultdict(set), set()
    refusals, timed_out, running = collections.Counter(), set(), {}
    verified = collections.Counter()
    for folder in waves:
        plan = general_job.read(folder / "plan")
        results = batch_results(folder, plan)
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


def prepare(folder_name, name):
    """The preamble of general_job.submit: the reviewed spec, the staged bundle, the request's folder
    and its context. (spec, pin, bundle, root)."""
    general_job.require(Path(folder_name).name == folder_name and folder_name not in ("", ".", ".."),
                        "Invalid request path")
    spec, pin = general_job.approved(name)
    bundle = general_job.bundle_path(name, spec)
    general_job.require(general_job.digest(bundle) == spec["bundle"]["sha256"], "Staged bundle changed")
    general_job.preflight()
    root = general_job.POOL / "jobs" / folder_name
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    (root / "accepted").mkdir(exist_ok=True)
    return spec, pin, bundle, root


def submit(state, audit, folder_name, name, tolerated=frozenset(), route=None):
    """One step. None means the request goes on at the next step; a summary means it is complete."""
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
    route = route or LaneRoute(name, spec, folder_name)
    try:
        return step(route, spec, pin, bundle, root, name, low)
    finally:
        route.close()


def step(route, spec, pin, bundle, root, name, low=None):
    others(root.name)
    running = service(route, root, spec, bundle)
    waves = sorted(q.parent for q in root.glob("wave-*/plan"))
    attempts, previous, used, refusals, timed_out, flying, verified = ledger(waves)
    accepted = {p.stem for p in (root / "accepted").glob("*.zip")}
    carried = set(general_job.read(root / "carried")["tasks"]) if (root / "carried").is_file() else set()
    key = general_job.key
    stuck = sorted(t for t in timed_out if key(t) not in accepted)
    smoke = spec["smoke"]["task"]
    smoke_done = verified[key(smoke)] >= spec["smoke"]["boards"]
    pending = [t["id"] for t in spec["tasks"] if key(t["id"]) not in accepted]
    runnable = [t for t in pending if t not in stuck]
    progress(root, spec, accepted, carried, len(flying), len(waves))
    if stuck and (not runnable or smoke in stuck):
        by_id = {t["id"]: t for t in spec["tasks"]}
        raise general_job.TaskTimeout(stuck, [general_job.task_limits(spec, by_id[t])["timeout_seconds"] for t in stuck])
    if not pending and smoke_done and not running:
        route.sync_reservations()
        return general_job.complete(name, pin, spec, root, bundle, None, waves, used, None, general_job.X86)
    fault = None
    if any(attempts[t] >= general_job.ATTEMPTS for t in runnable) or (
            not smoke_done and attempts[smoke] - verified[key(smoke)] >= general_job.ATTEMPTS):
        fault = general_job.InvalidEvidence("Repeated invalid evidence, retained for review")
    elif any(refusals[t] >= general_job.REFUSALS for t in pending):
        fault = general_job.BoardRefusals("Repeated board refusals: boards busy, short of memory or not ready; "
                                          "resume by submitting the workload again")
    elif whole_failed(waves):
        fault = ValueError("Whole wave failed")
    if fault:
        # No new task starts. The request ends when nothing of it runs, so no receipt is left behind.
        route.sync_reservations()
        if running:
            return None
        raise fault
    if not smoke_done and flying:
        route.sync_reservations()
        return None     # The smoke task qualifies the build alone, before anything else starts.
    if low is not None:
        route.sync_reservations()
        if flying or running:
            return None
        raise low
    general_job.require(route.staged_anywhere(), "Bundle staged on no enabled x86 host: run the x86 role "
                        "(./fleet x86 apply) after registering the workload, then resubmit")
    route.fits()
    facts = route.ready()
    floor = spec["resources"]["min_available_mib"] * 1024
    ready = route.order([n for n in facts if facts[n].get("available", 0) >= floor])
    tasks = general_job.plan_wave(spec, accepted, attempts, previous, ready, smoke_done, route,
                                  frozenset(stuck) | frozenset(flying), carried) if ready else {}
    placed = True
    try:
        if tasks:
            _, admitted = route.audit(sorted(tasks), tasks)
            tasks = {n: t for n, t in tasks.items() if n in admitted}
        placed = launch(route, spec, bundle, root, waves, tasks, facts, flying, accepted, carried) if tasks else True
    except Exception as exc:    # noqa: BLE001  units are out: a launch error defers to the next step
        if not (flying or running):
            raise
        deferred("launch", exc)
    route.sync_reservations()
    if not placed and not flying and not running:
        raise ValueError("Controller storage low")
    return None


def others(request):
    """Service the units of every other request (a soak that a primary paused, a request that ended
    with units out): their receipts are collected and judged where they belong, and the slots are given
    back. Nothing launches. A request whose reviewed spec can no longer be read is abandoned (drain)."""
    seen = {}
    for entry in inflight().values():
        if entry["request"] != request:
            seen[entry["request"]] = entry.get("workload")
    for other, name in sorted(seen.items()):
        try:
            drain(other, name) if name else abandon(other, name)
        except Exception:    # noqa: BLE001  one request's trouble never stops this one; it is tried again
            continue


def whole_failed(waves):
    """A batch that closed with no accepted receipt and more than one failure: general_job.wave's rule."""
    for folder in waves:
        if (folder / "checked").exists():
            done = general_job.read(folder / "checked")
            if not done["accepted"] and len(done["failed"]) > 1:
                return True
    return False


def progress(root, spec, accepted, carried, flying, count):
    general_job.atomic(root / "progress", json.dumps(dict(
        completed=len(accepted), wave=count, assigned=flying, total=len(spec["tasks"]), carried=len(carried))))


def launch(route, spec, bundle, root, waves, tasks, facts, flying, accepted, carried):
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
    for worker, outcome in sorted(outcomes.items()):
        if outcome != "started":
            finish(root, folder, spec, bundle, worker, plan[worker], outcome, outcome == "refused")
    progress(root, spec, accepted, carried, len(flying) + sum(o == "started" for o in outcomes.values()),
             len(waves) + 1)
    close_if_whole(folder, general_job.read(folder / "plan"))
    return True


# ---------------------------------------------------------------- stop, build change, restart

def drain(folder_name, name, route=None):
    """Service the units a request has in flight without launching any (an operator stop, a changed
    pin, the restart limit). Receipts of tasks that finish are verified and accepted, so stow.py credits
    them. Returns how many still run: the request ends when it is zero. When the reviewed spec can no
    longer be read, the receipts cannot be judged and the units are stopped (abandon)."""
    try:
        spec, pin, bundle, root = prepare(folder_name, name)
    except (general_job.RegistryError, ValueError, OSError, KeyError):
        return abandon(folder_name, name)
    route = route or LaneRoute(name, spec, folder_name)
    try:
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


# ---------------------------------------------------------------- operator commands

APPLY_WAIT = 300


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
        members, busy = real(now), running_hosts()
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
    return result


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(prog="fleet x86", description="x86 lane commands that know the units it runs")
    parser.add_argument("action", choices=("apply",))
    args = parser.parse_args(argv)
    result = apply()
    print(json.dumps(result, sort_keys=True))
    if result.get("failed") or result.get("policy_update_required"):
        raise SystemExit(1)


if __name__ == "__main__":
    os.umask(0o077)
    main()

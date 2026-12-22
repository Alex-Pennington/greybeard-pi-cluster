"""Continuous dispatch for a general request on the Pi boards: a board takes a new task when its own
receipt lands, not when the slowest task of its batch ends.

The wave stays the ledger unit and keeps its format (wave-NNNN/plan, the receipts, log, start, finish,
checked), so stow.py, the viewer, the public feed and the summaries read it unchanged. Several waves are
in flight at once, on disjoint sets of boards, each with its own play. A receipt is judged as it lands and
its board is free again, while the rest of its wave's play goes on. `checked` is written when the play
ends. A task in flight is never planned again, and a restart reconciles every unchecked wave.

One Flow runs inside one manager pass, under the workload lock the whole time, so every writer that the
lock holds off today (apply, maintenance, pilot, submit) is still held off. It returns when nothing is in
flight and nothing more may be started: the request ends, or a reason to hand the boards back (a stop, a
priority change, a soak's waiting primary, a command that wants the lock, a changed build) drains it.
"""
import contextlib
import json
import os
from pathlib import Path
import subprocess
import threading
import time
import zipfile

import general_job as job
from inventory import atomic

TICK = 2                # Seconds between two looks at the waves in flight, and at most before a free board is seen.
GRACE = 10              # A receipt counts once this old: the old play has removed the copy on the board by then.
MIN_BATCH = 12          # Free boards that start a wave at once; fewer wait up to COALESCE for others.
COALESCE = 30
AUDIT_COOLDOWN = 60     # A board the preflight turned away is not tried again for this long.
REFUSAL_COOLDOWN = 300  # A board that refused a task (busy, short of memory, not ready).
CHORES_EVERY = 60
RAMP_PATIENCE = 600     # A task running longer than this no longer counts against the ramp.
FAIL_STREAK = job.FAIL_WINDOW   # Failed attempts in a row with no accepted receipt: the build is broken.
WHOLE_WAVE = 4                  # A wave of at least this many with none accepted and two failures: the same.


class Wave:
    def __init__(self, folder, tasks):
        self.folder, self.tasks = folder, tasks     # {board: task id}
        self.plan = None            # {board: assignment}, once written
        self.judged = {}            # board -> judge_receipt result of a landed receipt
        self.done, self.halt = threading.Event(), threading.Event()
        self.error = self.thread = self.hold = None
        self.started = 0.0

    def busy(self):
        """The boards this wave still occupies: every board until its own receipt is judged."""
        names = self.tasks if self.plan is None else self.plan
        return {n for n in names if n not in self.judged}


class Flow:
    """hooks is the manager's live view (spool.PiSession): state(), facts(name), tolerated(),
    yield_reason(), chores(busy, claim, unclaim), released-state checks. See spool.PiSession."""

    def __init__(self, name, pin, spec, root, bundle, waves, hooks, audit, play, preempt=None,
                 clock=time.monotonic):
        self.name, self.pin, self.spec, self.root, self.bundle = name, pin, spec, root, bundle
        self.waves = list(waves)        # every wave folder with a plan
        self.hooks, self.audit, self.play, self.preempt, self.clock = hooks, audit, play, preempt, clock
        self.smoke = spec["smoke"]["task"]
        self.floor = spec["resources"]["min_available_mib"] * 1024
        self.keys = {t["id"]: job.key(t["id"]) for t in spec["tasks"]}
        self.by_id = {t["id"]: t for t in spec["tasks"]}
        self.open = []
        self.lock, self.wake = threading.RLock(), threading.Event()
        self.claimed = set()            # boards a chore (swap recovery) holds; never planned meanwhile
        self.cooldown, self.free_since = {}, {}
        self.aborting = False           # set by preemption: a wave not yet dispatched does not dispatch
        self.error = self.drain = None
        self.streak = 0
        attempts, previous, used, refusals, _ = job.tally(self.waves)
        self.attempts, self.previous, self.used, self.refusals = attempts, previous, used, refusals
        self.accepted = {p.stem for p in (root / "accepted").glob("*.zip")}
        self.carried = (set(job.read(root / "carried")["tasks"]) if (root / "carried").is_file() else set())
        self.outcomes = job.judged(self.waves)
        self.qualified = sum(self.keys[self.smoke] in job.read(f / "checked")["verified"]
                             for f in self.waves if (f / "checked").exists())
        existing = [int(p.name[5:]) for p in root.glob("wave-[0-9][0-9][0-9][0-9]")]
        self.next_index = max(existing, default=-1) + 1
        self.last_failed = 0

    # ---- what the ledger says ----

    def smoke_done(self):
        return self.qualified >= self.spec["smoke"]["boards"]

    def failed_tasks(self):
        return job.exhausted(self.spec, self.attempts, self.accepted)

    def inflight_tasks(self):
        return {t for w in self.open for n, t in w.tasks.items() if n in w.busy()}

    def busy(self):
        with self.lock:
            return set().union(*(w.busy() for w in self.open)) if self.open else set()

    def pending(self, failed):
        return [t for t, k in self.keys.items() if k not in self.accepted and t not in failed]

    def claim(self, name):
        """A chore takes a board: only one with no task of this request on it."""
        with self.lock:
            if name in self.busy() or name in self.claimed:
                return False
            self.claimed.add(name)
            return True

    def unclaim(self, name):
        with self.lock:
            self.claimed.discard(name)

    # ---- judging ----

    def account(self, board, row, why, refused=False):
        task = row["task"]
        self.used.add(board)
        self.previous[task].add(board)
        if refused:
            self.refusals[task] += 1
            self.cooldown[board] = self.clock() + REFUSAL_COOLDOWN
            return
        self.attempts[task] += 1
        self.outcomes.append((task, why))
        if why is None:
            self.accepted.add(row["key"])
            self.streak = 0
            if task == self.smoke:
                self.qualified += 1
        else:
            self.streak += 1
            self.last_failed += 1

    def land(self):
        """Judge each receipt that has settled in a wave whose play still runs. Its board is free after."""
        landed = False
        for wave in self.open:
            if wave.plan is None or wave.done.is_set() or (wave.folder / "preempted").exists():
                continue
            for board in sorted(wave.busy()):
                file = wave.folder / (board + ".zip")
                try:
                    if time.time() - file.stat().st_mtime < GRACE or not zipfile.is_zipfile(file):
                        continue
                except OSError:
                    continue
                verdict = job.judge_receipt(self.root, file, wave.plan[board], self.spec, self.bundle)
                wave.judged[board] = verdict
                self.account(board, wave.plan[board], verdict[1])
                landed = True
        return landed

    def finish(self):
        """Check every wave whose play has ended and write its `checked`."""
        finished = [w for w in self.open if w.done.is_set()]
        for wave in finished:
            wave.thread.join()
            if wave.error is not None:
                self.error = self.error or wave.error
            if wave.plan is None:       # nothing was dispatched: audit turned every board away, or aborted
                self.release(wave)
                continue
            result = job.reconcile_wave(self.root, wave.folder, self.spec, self.bundle, seen=wave.judged)
            for board, row in wave.plan.items():
                if board in wave.judged or board in result["lost"]:
                    continue
                if board in result["refused"]:
                    self.account(board, row, None, refused=True)
                else:
                    self.account(board, row, result["failed"].get(board))
            if (len(wave.plan) >= WHOLE_WAVE and not result["accepted"] and len(result["failed"]) > 1
                    and not (wave.folder / "preempted").exists()):
                self.error = self.error or ValueError("Whole wave failed")
            self.release(wave)
        return bool(finished)

    def release(self, wave):
        if wave.hold is not None:
            wave.hold.__exit__(None, None, None)
            wave.hold = None
        self.open.remove(wave)

    def progress(self):
        atomic(self.root / "progress", json.dumps(dict(
            completed=len(self.accepted), wave=self.next_index, assigned=len(self.busy()),
            total=len(self.spec["tasks"]), last_failed=self.last_failed, carried=len(self.carried))))

    def verdict(self, failed, pending):
        """Why the request must end now, or None. The same tests submit() makes before each wave."""
        smoke, runnable = self.smoke, pending
        if (smoke in runnable and self.attempts[smoke] >= job.ATTEMPTS) or (
                not self.smoke_done() and self.attempts[smoke] - self.qualified >= job.ATTEMPTS) \
                or job.systemic(self.outcomes, failed):
            return job.InvalidEvidence("Repeated invalid evidence, retained for review")
        if self.streak >= FAIL_STREAK:
            return ValueError("Whole wave failed")
        if any(self.refusals[t] >= job.REFUSALS for t in pending):
            return job.BoardRefusals("Repeated board refusals: boards busy, short of memory or not ready; "
                                     "resume by submitting the workload again")
        return None

    # ---- dispatch ----

    def plan(self, failed, pending):
        """Start one wave on the free boards when it is worth it. True when one was started."""
        state = self.hooks.state()
        with self.lock:
            busy, claimed = self.busy(), set(self.claimed)
        now = self.clock()
        ready = {n for n, (s, _) in state.items() if s == "ready"}
        facts = {n: state[n][1] for n in ready - busy - claimed if self.cooldown.get(n, 0) <= now}
        for name in list(self.free_since):
            if name not in facts:
                del self.free_since[name]
        for name in facts:
            self.free_since.setdefault(name, now)
        if not facts:
            return False
        inflight = len(busy)
        if not self.smoke_done():
            if self.open:
                return False
            room = 1
        else:
            settled = len({t for t, why in self.outcomes if why is not None and self.keys[t] not in self.accepted})
            with self.lock:     # A long ramp task holds its board, not the rest of the ramp.
                slow = sum(len(w.busy()) for w in self.open if now - w.started >= RAMP_PATIENCE)
            room = job.ramp_size(len(self.accepted) + settled, len(ready | busy)) - (inflight - slow)
            if room <= 0:
                return False
            if not (len(facts) >= MIN_BATCH or not self.open or len(facts) >= room
                    or now - min(self.free_since.values()) >= COALESCE):
                return False
        skip = set(failed) | self.inflight_tasks()
        admit = None
        loop = {t for t in self.by_id if job.network(self.spec, self.by_id[t]) == "loopback"}
        if loop & set(pending):
            try:
                admit = job.loopback_admission(facts, self.play, loop, pending)
            except job.NoLoopbackBoard as error:
                if not self.open and not busy:
                    self.error = error
                return False
        tasks = job.plan_wave(self.spec, self.accepted, self.attempts, self.previous, sorted(facts),
                              self.smoke_done(), None, skip, admit=admit, size=room)
        if not tasks:
            return False
        self.start(tasks, facts)
        return True

    def start(self, tasks, facts):
        with self.lock:     # A chore may have claimed a board since plan() looked.
            tasks = {n: t for n, t in tasks.items() if n not in self.claimed}
        if not tasks:
            return
        folder = self.root / f"wave-{self.next_index:04d}"
        folder.mkdir()
        self.next_index += 1
        wave = Wave(folder, tasks)
        try:
            hold = job.reserved(self.root, job.write_budget(tasks, self.spec))
            hold.__enter__()
        except ValueError as error:
            self.error = self.error or error
            return
        wave.hold = hold
        wave.started = self.clock()
        tolerated = self.hooks.tolerated()
        wave.thread = threading.Thread(target=self.work, args=(wave, facts, tolerated),
                                       name="wave-" + folder.name, daemon=True)
        self.open.append(wave)
        for name in tasks:
            self.free_since.pop(name, None)
        wave.thread.start()

    def work(self, wave, facts, tolerated):
        """One wave's thread: preflight its boards, write its plan, run its play."""
        try:
            # Identity and health immediately before dispatch.
            _, admitted = self.audit(sorted(wave.tasks))
            live = {n: t for n, t in wave.tasks.items() if n in admitted
                    and self.hooks.facts(n).get("available", self.floor) >= self.floor}
            for name in set(wave.tasks) - set(live):
                self.cooldown[name] = self.clock() + AUDIT_COOLDOWN
            with self.lock:
                if self.aborting or not live:
                    return
                plan = {n: job.assignment(n, self.by_id[t], self.spec, facts[n], n in tolerated)
                        for n, t in live.items()}
                atomic(wave.folder / "plan", json.dumps(job.options(
                    self.root, self.spec["bundle"]["sha256"], plan, self.bundle)))
                wave.tasks, wave.plan = live, plan
                self.waves.append(wave.folder)
            extra = ("-e", "@" + str(wave.folder / "plan"))
            if self.preempt is None:
                self.play("general", sorted(plan), wave.folder, extra)
            else:
                self.play("general", sorted(plan), wave.folder, extra, halt=wave.halt)
        except BaseException as error:  # noqa: BLE001  raised again by run() once nothing is in flight
            wave.error = error
        finally:
            wave.done.set()
            self.wake.set()

    # ---- preemption of a soak by a first pass ----

    def interrupt(self, why):
        """Cut every wave of a soak short: the same steps as general_job.interruptible, over all of them."""
        with self.lock:
            self.aborting = True
            waves = [w for w in self.open if w.plan is not None]
        stopped_at = time.time()

        def unfinished():
            return sorted(set().union(*(
                {n for n in w.plan if not (w.folder / (n + ".zip")).exists()} for w in waves)) if waves else set())

        def record(wave, left):
            atomic(wave.folder / "preempted", json.dumps(dict(utc=stopped_at, by=why, unconfirmed=sorted(left))))

        for wave in waves:
            record(wave, wave.plan)
            print("Soak wave interrupted", self.root.name, wave.folder.name, "for", why, flush=True)
        quiet, landed = self.clock(), -1
        while any(not w.done.is_set() for w in self.open):
            names = unfinished()
            stopped = bool(names) and any(job.stop_tasks(self.root, names, self.play).values())
            count = sum(1 for w in waves for _ in w.folder.glob("*.zip"))
            if stopped or count != landed:
                quiet, landed = self.clock(), count
            elif self.clock() - quiet >= job.PREEMPT_DRAIN:
                for wave in self.open:
                    wave.halt.set()
                break
            time.sleep(job.PREEMPT_SWEEP)
        for wave in self.open:
            wave.done.wait()
        boards = set().union(*(set(w.plan) for w in waves)) if waves else set()
        confirmed = set(job.stop_tasks(self.root, sorted(boards), self.play)) if boards else set()
        for wave in waves:
            record(wave, set(wave.plan) - confirmed)

    # ---- the loop ----

    def run(self):
        """Dispatch until the request is complete (its summary), or until it drains for the manager (None)."""
        chores = None
        next_chores = self.clock()
        next_preempt = self.clock()
        try:
            while True:
                self.wake.clear()
                changed = self.land()
                changed = self.finish() or changed
                if changed:
                    self.progress()
                failed = self.failed_tasks()
                pending = self.pending(failed)
                if self.error is None:
                    self.error = self.verdict(failed, pending)
                if not self.open and self.error is None and not pending and self.smoke_done():
                    if chores is not None:
                        chores.join()
                    return job.complete(self.name, self.pin, self.spec, self.root, self.bundle, self.audit,
                                        sorted(self.waves), self.used, self.play,
                                        failed=job.failure_reasons(self.outcomes, failed))
                if self.drain is None:
                    self.drain = self.hooks.yield_reason()
                    if self.drain:
                        print("Draining", self.root.name, self.drain, flush=True)
                if self.preempt is not None and self.open and self.clock() >= next_preempt:
                    next_preempt = self.clock() + job.PREEMPT_POLL
                    try:
                        why = self.preempt()
                    except Exception as error:  # noqa: BLE001  no answer is no reason to stop anything
                        print("Preemption check deferred", self.root.name, type(error).__name__, flush=True)
                        why = None
                    if why:
                        self.drain = "first pass"
                        self.interrupt(why)
                        continue
                started = False
                if self.error is None and self.drain is None and pending:
                    started = self.plan(failed, pending)
                    if started:
                        self.progress()
                if not self.open and not started:
                    break
                if (chores is None or not chores.is_alive()) and self.drain is None and self.clock() >= next_chores:
                    next_chores = self.clock() + CHORES_EVERY
                    chores = threading.Thread(target=self.hooks.chores, args=(self.busy, self.claim, self.unclaim),
                                              name="chores", daemon=True)
                    chores.start()
                self.wake.wait(TICK)
        finally:
            # Nothing is left running behind the lock: every play is waited for on every way out.
            self.aborting = True
            for wave in self.open:
                wave.thread.join()
            for wave in list(self.open):
                self.release(wave)
            if chores is not None:
                chores.join()
        self.progress()
        if self.error is not None:
            raise self.error
        return None

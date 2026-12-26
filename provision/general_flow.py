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
import collections
import contextlib
import json
import os
from pathlib import Path
import re
import subprocess
import threading
import time
import zipfile

import general_job as job
from inventory import atomic
import measured
import stow

TICK = 2                # Seconds between two looks at the waves in flight, and at most before a free board is seen.
GRACE = 10              # A receipt counts once this old, or once the play is through with its board (ended):
                        # the old play has removed the copy on the board by then.
LAST_STEP = "Require a completed worker process"    # general.yml's last task, after that removal.
MIN_BATCH = 12          # Free boards that start a wave at once; fewer wait up to COALESCE for others.
COALESCE = 30
AUDIT_COOLDOWN = 60     # A board the preflight turned away is not tried again for this long.
REFUSAL_COOLDOWN = 300  # A board that refused a task (busy, short of memory, not ready).
CHORES_EVERY = 60
RAMP_PATIENCE = 600     # A task running longer than this no longer counts against the ramp.
FAIL_STREAK = job.FAIL_WINDOW   # Tasks in a row failed on their first try: the build is broken (job.fail_limit).
WHOLE_WAVE = 4                  # A wave of at least this many with none accepted and two failures: the same,
                                # while the request has too few verified results to raise job.fail_limit.
MAX_OPEN = 16           # Waves in flight at once: each is one ansible-playbook on the controller.
MAX_OPEN_SLOTS = 24     # The same for a request in board slots: a wave gives a board one task.
FULL_WAIT = 300         # A board that had no room for one more task is offered no more than it holds for this long.
CROWD_RECENT, CROWD_LIMIT = 32, 8     # So many of the last tasks crowded: no task beside another for now.
CLEAN = "throttled=0x0"     # general_slot_worker.CLEAN: any other reading, and the board takes one task.
FAULT_PATIENCE = 300    # A fault that persists this long drains; a wave fault that does ends the request.
WAVE_FAULTS = 3         # Preflight errors or play timeouts in a row, with no clean wave between them.
PROBE_TIMEOUT = 600     # A loopback probe still running after this is ended; its boards are probed again later.
SILENT_LIMIT = job.SILENT_LIMIT        # Tasks lost in a row to an unreachable board: this request gives it no more.
FAULT_DRAINS = 3        # Drains in a row for a fault that persists, with nothing accepted between: interrupted.


def ended(log):
    """The boards a general play is through with: its log has the result of the play's last step for them.
    The receipt was fetched and its checksum compared by then, and the copy on the board is gone."""
    try:
        text = log.read_text(errors="replace")
    except OSError:
        return set()
    done, last = set(), False
    for line in text.splitlines():
        if line.startswith("TASK [") or line.startswith("PLAY "):
            last = line.startswith("TASK [" + LAST_STEP + "]")
        elif last and (match := re.match(r"(?:ok|fatal): \[([^\]\s]+)\]", line)):
            done.add(match[1])
    return done


class Wave:
    def __init__(self, folder, tasks):
        self.folder, self.tasks = folder, tasks     # {board: task id}
        self.plan = None            # {board: assignment}, once written
        self.judged = {}            # board -> judge_receipt result of a landed receipt
        self.done, self.halt = threading.Event(), threading.Event()
        self.error = self.thread = self.hold = None
        self.started = 0.0
        self.shrink = None          # gives back the storage hold of receipts already landed
        self.slots = {}             # board -> its slot number, for a request in board slots
        self.first = set()          # boards that had no task of this request when the wave was started
        self.turned = {}            # board -> why its reserve step turned the task away (board slots)

    def busy(self):
        """The boards this wave still occupies: every board until its own receipt is judged, or until it
        is known to have turned the task away."""
        names = self.tasks if self.plan is None else self.plan
        return {n for n in names if n not in self.judged and n not in self.turned}


class Flow:
    """hooks is the manager's live view (spool.PiSession): state(), facts(name), tolerated(),
    yield_reason(), stale(), chores(busy, claim, unclaim), fault_drain(), progressed(). See spool.PiSession."""

    slotted = False     # Board slots: every request but one that began under the operator's one-task switch.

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
        self.streak, self.tried = 0, set()      # tried: tasks whose first failure is counted.
        self.faults, self.reported, self.fault_since = [], set(), None
        self.wave_faults = []           # when each wave fault in a row happened
        self.probe_thread, self.probe_halt = None, threading.Event()
        self.cooling = False
        self.waves_started = 0
        self.silent, self.dirty = collections.Counter(), set()
        self.lost_at = {}               # board -> when its last counted loss was found
        attempts, previous, used, refusals, _ = job.tally(
            self.waves, include_losses=False, board_state=(self.silent, self.dirty))
        self.attempts, self.previous, self.used, self.refusals = attempts, previous, used, refusals
        self.accepted = {p.stem for p in (root / "accepted").glob("*.zip")}
        self.carried = (set(job.read(root / "carried")["tasks"]) if (root / "carried").is_file() else set())
        self.known = stow.known(root)           # Failed in an earlier request: no evidence about this build.
        self.crediting = stow.awaiting(root)    # Stowed receipts not judged yet: their tasks are not planned.
        self.credit_seen = None                 # root/credit as last read: a slice that ended rewrote it.
        self.outcomes = job.judged(self.waves)
        self.qualified = sum(self.keys[self.smoke] in job.read(f / "checked")["verified"]
                             for f in self.waves if (f / "checked").exists())
        # Boards Ansible could not reach: their task may still run, so it is stopped before they are used.
        self.stop_thread, self.losses = None, []
        for folder in self.waves:
            if (folder / "checked").exists():
                checked, plan = job.read(folder / "checked"), job.read(folder / "plan")
                record = job.loss_record(plan, checked)
                if record:
                    self.losses.append(record)
        self.fault_drained = False
        # Board slots (MANAGEMENT.md): several tasks on a board, as many as their memory allows.
        try:
            context = job.read(root / "context")
            self.slotted = job.slotted(context)
        except FileNotFoundError:
            context, self.slotted = {}, False
        self.unpacked = job.unpacked_mib(bundle) if self.slotted else 0
        self.packed = -(-bundle.stat().st_size // job.MIB) if self.slotted else 0
        self.cap = {}       # board -> (the tasks it held when it had no room for one more, until when that counts)
        self.idle = {}      # board -> KiB available when it last had no task of this request
        self.recent = collections.deque(maxlen=CROWD_RECENT)    # True for a crowded task, False for an accepted one.
        self.crowded = set()    # Tasks a board stopped for the sake of its others: each gets a board of its own.
        for folder in self.waves:
            if (folder / "checked").exists():
                plan = job.read(folder / "plan")["assignments"]
                self.crowded |= {plan[n]["task"] for n in job.read(folder / "checked").get("crowded", ())}
        self.memory = (measured.Memory(name, pin, spec, root, self.unpacked, context.get("worker"))
                       if self.slotted else None)
        existing = [int(p.name[5:]) for p in root.glob("wave-[0-9][0-9][0-9][0-9]")]
        self.next_index = max(existing, default=-1) + 1
        self.last_failed = 0

    # ---- what the ledger says ----

    def smoke_done(self):
        return self.qualified >= self.spec["smoke"]["boards"]

    def lost_tasks(self):
        return job.lost_tasks(self.losses)

    def proven(self):
        """Results this build verified: the accepted receipts and the stowed ones still to be judged again."""
        return len(self.accepted | self.crediting)

    def failed_tasks(self):
        return job.exhausted(self.spec, self.attempts, self.accepted, self.lost_tasks())

    def inflight_tasks(self):
        return {t for w in self.open for n, t in w.tasks.items() if n in w.busy()}

    def credit(self):
        """Keep crediting going in its own thread (stow.beside) and take over the verdicts of the slices that
        ended. True: the counts changed. The loop never waits for a receipt to be re-checked."""
        done = self.hooks.credit(self.root, wake=self.wake.set)
        with contextlib.suppress(FileNotFoundError):
            seen = os.stat(self.root / "credit")
            seen = (seen.st_ino, seen.st_mtime_ns, seen.st_size)
            if seen == self.credit_seen and not done:
                return False
            self.credit_seen = seen
        # credit before carried: stow.credit writes carried first, so each verdict read here is in carried.
        self.crediting = stow.awaiting(self.root)
        self.carried = set(job.read(self.root / "carried")["tasks"])
        self.accepted |= self.carried
        return True

    def busy(self):
        """The boards with a task of this request on them."""
        with self.lock:
            return set().union(*(w.busy() for w in self.open)) if self.open else set()

    def load(self):
        """{board: its tasks in flight}. Above one only on a board with slots."""
        with self.lock:
            return collections.Counter(n for w in self.open for n in w.busy())

    def room(self, state):
        """{board: tasks it may hold at once}: job.MAX_SLOTS, or one on a board that the operator's switch holds to
        one, on a board whose firmware shows a power or heat flag of this boot, and on every board of a request without slots.
        Memory is a second question (plan, and then the board itself)."""
        several = job.sharing() if self.slotted else set()
        room = collections.defaultdict(lambda: 1)
        for name, (_, facts) in state.items():
            most = job.MAX_SLOTS if several is None or name in several else 1
            held, until = self.cap.get(name, (most, 0))
            room[name] = (1 if facts.get("flags") != CLEAN else
                          min(most, max(1, held)) if until > self.clock() else most)
        return room

    def cost(self, task):
        return job.slot_cost(job.task_limits(self.spec, self.by_id[task]), self.unpacked)

    def solo(self, task):
        """True for a task that gets a board of its own: by its job (job.alone), or because it was stopped on a
        shared board or failed in this request."""
        return (task in self.crowded or self.attempts[task] > 0 or job.alone(self.name, self.spec, self.by_id[task]))

    def need(self, task):
        """MiB one more task takes on a board that has others, by its measured or declared memory."""
        figure = self.memory.figure(self.by_id[task])
        return job.SLOT_OVERHEAD + (sum(figure) if figure else self.cost(task))

    def spare(self, boards):
        """{board: MiB left for one more task beside those it has}. Nothing beside a task that must be alone, and
        nothing on a board whose free memory without a task is not known yet. Nothing at all while many of the
        last tasks were crowded: a crowded task is not counted as failed, so a build that is broken would go
        through its whole backlog that way. Alone on their boards, its tasks are judged and stop the request."""
        if sum(self.recent) >= CROWD_LIMIT:
            return dict.fromkeys(boards, 0)
        with self.lock:
            on = collections.defaultdict(list)
            for wave in self.open:
                for name in wave.busy():
                    on[name].append(wave.tasks[name])
            idle = dict(self.idle)
        return {n: 0 if n not in idle or any(self.solo(t) for t in on[n]) else
                idle[n] // 1024 - self.packed - job.SLOT_RESERVE - sum(self.need(t) for t in on[n]) for n in boards}

    def turn_away(self, wave):
        """Free the slots of the boards that turned this wave's task away, without waiting for the wave's
        other boards. The board decides whether it has room for one more task (general_slot_worker.py). One
        that has none beside its tasks says nothing about this one: the task stays as it was, and the board is
        offered no more than it holds for FULL_WAIT."""
        for board, why in job.turned(wave.folder / "log").items():
            if board not in wave.plan or board in wave.turned or board in wave.judged:
                continue
            with self.lock:
                wave.turned[board] = why
                held = self.load()[board]
            if why in job.NO_ROOM:
                self.used.add(board)
                self.silent[board] = 0
                self.cap[board] = (held, self.clock() + FULL_WAIT)
                if not held:        # Its other tasks ended meanwhile, or an old one still holds the slot.
                    self.cooldown[board] = max(self.cooldown.get(board, 0), self.clock() + AUDIT_COOLDOWN)
            else:
                self.account(board, wave.plan[board], None, refused=True)
            print("Board refused", self.root.name, board, why, "with", held, "tasks", flush=True)
            wave.shrink(job.write_budget({n: t for n, t in wave.tasks.items() if n in wave.busy()}, self.spec))

    def crowd(self, board, row, why):
        """The board stopped this task for the sake of its others: no attempt, and a board of its own next."""
        self.used.add(board)
        self.silent[board] = 0
        self.crowded.add(row["task"])
        self.recent.append(True)
        if sum(self.recent) == CROWD_LIMIT:
            print("One task per board for now", self.root.name, CROWD_LIMIT, "of the last tasks were crowded", flush=True)
        print("Task stopped on a shared board", self.root.name, board, row["task"], why, flush=True)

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

    def guard(self, what, call, default=None):
        """One step of the loop. A failure is reported, remembered for this tick and retried at the next."""
        try:
            return call()
        except Exception as error:     # noqa: BLE001  one failed read must not end the request
            if what == "crediting" and isinstance(error, (job.VerifierUnreachable, stow.CarriedConflict)):
                self.error = error
                return default
            self.fault(what, error)
            return default

    def fault(self, what, error):
        self.faults.append(what)
        if what not in self.reported:
            self.reported.add(what)
            print("Dispatch fault", self.root.name, what, type(error).__name__, str(error)[:200], flush=True)

    def wave_fault(self, error):
        now = self.clock()
        self.wave_faults.append(now)
        print("Wave fault", self.root.name, type(error).__name__, str(error)[:200], flush=True)
        if len(self.wave_faults) >= WAVE_FAULTS and now - self.wave_faults[0] >= FAULT_PATIENCE:
            self.error = self.error or error

    def account(self, board, row, why, refused=False, streak=True):
        task = row["task"]
        self.used.add(board)
        self.silent[board] = 0
        self.previous[task].add(board)
        if refused:
            self.refusals[task] += 1
            self.cooldown[board] = self.clock() + REFUSAL_COOLDOWN
            return
        self.attempts[task] += 1
        if not streak and why is not None:     # A play that timed out says nothing about the build.
            self.last_failed += 1
            self.cooldown[board] = self.clock() + REFUSAL_COOLDOWN
            return
        self.outcomes.append((task, why))
        if why is None:
            self.accepted.add(row["key"])
            self.streak = 0
            self.recent.append(False)
            self.hooks.progressed()
            if task == self.smoke:
                self.qualified += 1
        else:
            # A retry that fails, or a task that failed in an earlier request, says nothing new about the build.
            if task not in self.tried and task not in self.known:
                self.tried.add(task)
                self.streak += 1
            self.last_failed += 1

    def land(self):
        """Judge each receipt that has settled in a wave whose play still runs. Its board is free after."""
        landed = False
        for wave in self.open:
            if wave.plan is None or wave.done.is_set() or (wave.folder / "preempted").exists():
                continue
            if self.slotted:
                self.turn_away(wave)
            through = ended(wave.folder / "log")
            for board in sorted(wave.busy()):
                file = wave.folder / (board + ".zip")
                try:
                    if (board not in through and time.time() - file.stat().st_mtime < GRACE
                            or not zipfile.is_zipfile(file)):
                        continue
                except OSError:
                    continue
                verdict = job.judge_receipt(self.root, file, wave.plan[board], self.spec, self.bundle)
                wave.judged[board] = verdict
                if verdict[1] is not None and verdict[1][0] == job.CROWDED:
                    self.crowd(board, wave.plan[board], verdict[1][1])
                else:
                    self.account(board, wave.plan[board], verdict[1])
                    if verdict[0] is not None and self.memory is not None:
                        self.memory.add(wave.plan[board]["key"], verdict[0])
                wave.shrink(job.write_budget({n: t for n, t in wave.tasks.items() if n in wave.busy()}, self.spec))
                landed = True
        return landed

    def finish(self):
        """Check every wave whose play has ended and write its `checked`."""
        finished = [w for w in self.open if w.done.is_set()]
        for wave in finished:
            wave.thread.join()
            error = wave.error
            timed_out = isinstance(error, subprocess.TimeoutExpired)
            if wave.plan is None:       # nothing was dispatched: audit turned every board away, or aborted
                if error is not None:
                    for name in wave.tasks:
                        self.cooldown[name] = self.clock() + AUDIT_COOLDOWN
                    if isinstance(error, Exception):
                        self.wave_fault(error)
                    else:
                        self.error = self.error or error
                self.release(wave)
                continue
            if error is not None and not timed_out:
                self.error = self.error or error
            if self.slotted:
                self.turn_away(wave)
            result = job.reconcile_wave(self.root, wave.folder, self.spec, self.bundle, seen=wave.judged)
            for board in result.get("unreachable", ()):
                self.lose(board, wave)
                self.dirty.add(board)
                self.used.add(board)
            for board in result.get("absent", ()):     # Never started: nothing to stop, no attempt.
                self.lose(board, wave)
                self.cooldown[board] = self.clock() + REFUSAL_COOLDOWN
            record = job.loss_record({"assignments": wave.plan}, result)
            if record:
                before = self.lost_tasks()
                self.losses.append(record)
                for task in sorted(self.lost_tasks() - before):
                    print("Task lost with", job.TASK_LOSSES, "boards", self.root.name, task, flush=True)
            for board in result.get("crowded", ()):
                if board not in wave.judged:
                    self.crowd(board, wave.plan[board], "")
            for board, row in wave.plan.items():
                if board in wave.judged or board in result["lost"] or board in wave.turned:
                    continue
                if board in result["refused"]:
                    self.account(board, row, None, refused=True)
                else:
                    self.account(board, row, result["failed"].get(board), streak=not timed_out)
            shared = set(result.get("full", ())) | set(result.get("crowded", ()))   # No evidence about the build.
            fresh = {n for n, row in wave.plan.items() if row["task"] not in self.known and n not in shared}
            if timed_out:
                self.wave_fault(error)
            elif (len(fresh) >= WHOLE_WAVE and not result["accepted"] and len(fresh & set(result["failed"])) > 1
                    and job.fail_limit(self.proven()) == FAIL_STREAK and not (wave.folder / "preempted").exists()):
                self.error = self.error or ValueError("Whole wave failed")
            elif error is None:
                self.wave_faults = []
            self.release(wave)
        return bool(finished)

    def lose(self, board, wave):
        """One loss of contact takes every task on the board, each in its own wave: it counts once."""
        if wave.started <= self.lost_at.get(board, float("-inf")):
            return
        self.lost_at[board] = self.clock()
        self.silent[board] += 1
        if self.silent[board] == SILENT_LIMIT:
            print("Board dropped", self.root.name, board, "after", SILENT_LIMIT, "tasks lost in a row", flush=True)

    def release(self, wave):
        with self.lock:
            if wave.hold is not None:
                wave.hold.__exit__(None, None, None)
                wave.hold = None
            self.open.remove(wave)

    def progress(self):
        assigned = len(self.busy())     # Takes the flow's own lock, so before stow.recording.
        with stow.recording(self.root):
            # A slice may have saved since self.carried was read: what is on disk now counts.
            carried = set(stow.credited(self.root)) if self.crediting else self.carried
            crediting = self.crediting and not assigned and stow.awaiting(self.root)
            atomic(self.root / "progress", json.dumps(dict(
                completed=len(self.accepted | carried), wave=self.next_index, assigned=assigned,
                total=len(self.spec["tasks"]), last_failed=self.last_failed, carried=len(carried),
                **(dict(crediting=True) if crediting else {}))))

    def verdict(self, failed, pending):
        """Why the request must end now, or None. The same tests submit() makes before each wave."""
        smoke, runnable = self.smoke, pending
        if (smoke in runnable and self.attempts[smoke] >= job.ATTEMPTS) or (
                not self.smoke_done() and self.attempts[smoke] - self.qualified >= job.ATTEMPTS) \
                or job.systemic(self.outcomes, [t for t in failed if self.attempts[t] >= job.ATTEMPTS], self.proven(),
                                self.known):
            return job.InvalidEvidence("Repeated invalid evidence, retained for review")
        if not self.smoke_done() and smoke in self.lost_tasks():
            return job.BoardRefusals(job.SMOKE_LOST)
        if self.streak >= job.fail_limit(self.proven()):
            return ValueError("Whole wave failed")
        if any(self.refusals[t] >= job.REFUSALS for t in pending):
            return job.BoardRefusals("Repeated board refusals: boards busy, short of memory or not ready; "
                                     "resume by submitting the workload again")
        return None

    # ---- dispatch ----

    def plan(self, failed, pending):
        """Start one wave on the free boards when it is worth it. True when one was started."""
        if len(self.open) >= (MAX_OPEN_SLOTS if self.slotted else MAX_OPEN):
            return False
        self.cooling = False
        probing = self.probing()        # Read before the claims: a probe that ends now still defers below.
        state = self.hooks.state()
        room = self.room(state)
        with self.lock:
            busy, claimed, load = self.busy(), set(self.claimed), self.load()
        now = self.clock()
        ready = {n for n, (s, _) in state.items() if s == "ready"}
        free = {n for n in ready - claimed if load[n] < room[n] and self.cooldown.get(n, 0) <= now}
        if free & self.dirty:
            self.stop_silent(sorted(free & self.dirty))
        lost = {n for n, count in self.silent.items() if count >= SILENT_LIMIT}
        if ready and ready <= lost and not self.open:
            self.error = job.BoardRefusals("Every ready board was unreachable for %d tasks in a row; resume by "
                                           "submitting the workload again" % SILENT_LIMIT)
            return False
        facts = {n: state[n][1] for n in free - self.dirty - lost}
        shared = {n for n in facts if load[n]}      # They have a task: one more has to fit beside it.
        spare = self.spare(shared) if shared else {}
        if shared:
            flying = self.inflight_tasks()
            fits = {t: self.need(t) for t in pending if t not in flying and not self.solo(t)}
            least = min(fits.values(), default=None)
            for name in shared:     # No room for the smallest there is: it does not count as a free board.
                if least is None or spare[name] < least:
                    del facts[name]
        for name in list(self.free_since):
            if name not in facts:
                del self.free_since[name]
        for name in facts:
            self.free_since.setdefault(name, now)
        if not facts:
            # Boards there are, all waiting out a cooldown: stay, so that a repeating fault is counted.
            self.cooling = bool(ready - busy - claimed - self.dirty - lost) or self.stopping()
            return False
        inflight = sum(load.values())
        seats = sum(room[n] for n in ready | busy)
        if not self.smoke_done():
            if self.open:
                return False
            size = 1
        else:
            settled = len({t for t, why in self.outcomes if why is not None and self.keys[t] not in self.accepted})
            with self.lock:     # A long ramp task holds its board, not the rest of the ramp.
                slow = sum(len(w.busy()) for w in self.open if now - w.started >= RAMP_PATIENCE)
            size = job.ramp_size(len(self.accepted) + settled, seats,
                                 self.memory is not None and self.memory.proven) - (inflight - slow)
            if size <= 0:
                return False
            if not (len(facts) >= MIN_BATCH or not self.open or len(facts) >= size
                    or now - min(self.free_since.values()) >= COALESCE):
                return False
        waiting = {t for t, k in self.keys.items() if k in self.crediting}
        pending = [t for t in pending if t not in waiting]
        skip = set(failed) | self.inflight_tasks() | waiting
        admit = None
        loop = {t for t in self.by_id if job.network(self.spec, self.by_id[t]) == "loopback"}
        if loop & set(pending):
            try:
                admit = job.loopback_admission(facts, self.play, loop, pending,
                                               probe=lambda due: self.probe(due, facts))
            except job.NoLoopbackBoard as error:
                # Boards still to hear from: a probe, or one that is busy, to be stopped or cooling down.
                if probing or self.probing() or any(
                        job.loopback_verdict(n, state[n][1]) != "fail" for n in ready - lost - set(facts)):
                    self.cooling = True
                elif not self.open and not busy:
                    self.error = error
                return False
        if shared:
            other = admit

            def admit(worker, task, chosen):
                return ((other is None or other(worker, task, chosen))
                        and (worker not in shared or task in fits and fits[task] <= spare[worker]))
        # A later checked wave can turn an earlier loss into an outage. Keep attempts and refusals intact.
        previous = self.previous.copy()
        for task, boards in job.lost_boards(self.losses).items():
            previous[task] = previous[task] | boards
        tasks = job.plan_wave(self.spec, self.accepted, self.attempts, previous,
                              sorted(facts, key=lambda n: (load[n], n)),     # Boards without a task first.
                              self.smoke_done(), None, skip, admit=admit, size=size, last=self.known)
        if not tasks:
            required = pending if self.smoke_done() else [self.smoke]
            if not self.open and job.no_unused_board(
                    {n: state[n][1] for n in ready - lost}, previous, required, loop):
                self.error = job.BoardRefusals("No unused ready board for remaining work")
            return False
        stale = self.hooks.stale()      # The build is checked before every wave, not only by the minute.
        if stale:
            self.drain = stale
            print("Draining", self.root.name, stale, flush=True)
            return False
        return self.start(tasks, facts)

    def probe(self, due, facts):
        """The loopback probe in its own thread, so a board that hangs it holds up no landing, drain or
        preemption. The probed boards are claimed until it ends."""
        if self.probe_thread is not None and self.probe_thread.is_alive():
            return
        with self.lock:
            due = [n for n in due if n not in self.claimed and n not in self.busy()]
            self.claimed |= set(due)
        if not due:
            return

        def run():
            timer = threading.Timer(PROBE_TIMEOUT, self.probe_halt.set)
            timer.daemon = True
            try:
                timer.start()
                job.probe_loopback(due, facts, lambda *args: self.play(*args, halt=self.probe_halt))
            except Exception as error:     # noqa: BLE001  unprobed boards are due again
                print("Loopback probe deferred", self.root.name, type(error).__name__, flush=True)
            finally:
                timer.cancel()
                with self.lock:
                    self.claimed -= set(due)
                self.wake.set()
        self.probe_halt = threading.Event()
        self.probe_thread = threading.Thread(target=run, name="loopback-probe", daemon=True)
        try:
            self.probe_thread.start()
        except BaseException:
            self.probe_thread = None
            with self.lock:
                self.claimed -= set(due)
            raise

    def stop_silent(self, names):
        """Stop this request's task on boards that were unreachable, in a thread, before they get another."""
        if self.stopping():
            return
        with self.lock:
            names = [n for n in names if n not in self.claimed and n not in self.busy()]
            self.claimed |= set(names)
        if not names:
            return

        def run():
            answered = {}
            try:
                answered = job.stop_tasks(self.root, names, self.play)
            finally:
                with self.lock:
                    self.dirty -= set(answered)
                    for name in set(names) - set(answered):
                        self.cooldown[name] = self.clock() + REFUSAL_COOLDOWN
                    self.claimed -= set(names)
                self.wake.set()
        self.stop_thread = threading.Thread(target=run, name="stop-unreachable", daemon=True)
        try:
            self.stop_thread.start()
        except BaseException:
            self.stop_thread = None
            with self.lock:
                self.claimed -= set(names)
            raise

    def stopping(self):
        return self.stop_thread is not None and self.stop_thread.is_alive()

    def probing(self):
        return self.probe_thread is not None and self.probe_thread.is_alive()

    def start(self, tasks, facts):
        """Hand these boards to a new wave thread. False when none of them could be taken."""
        tolerated = self.hooks.tolerated()
        with self.lock:     # From the claim filter through the append: a chore cannot take one between.
            tasks = {n: t for n, t in tasks.items() if n not in self.claimed}
            if not tasks:
                return False
            try:
                hold = job.reserved(self.root, job.write_budget(tasks, self.spec))
                shrink = hold.__enter__()
            except ValueError as error:
                if not self.open:       # Nothing will free room: the request cannot go on.
                    self.error = self.error or error
                return False            # Otherwise wait for the waves in flight.
            wave = Wave(None, tasks)
            wave.hold, wave.shrink, wave.started = hold, shrink, self.clock()
            if self.slotted:    # The lowest slot of each board that no task in flight holds.
                held = collections.defaultdict(set)
                for other in self.open:
                    for name in other.busy():
                        held[name].add(other.slots.get(name))
                wave.slots = {n: min(set(range(job.MAX_SLOTS)) - held[n]) for n in tasks}
                wave.first = {n for n in tasks if not held[n]}
            self.waves_started += 1
            wave.thread = threading.Thread(target=self.work, args=(wave, facts, tolerated),
                                           name="wave-%d" % self.waves_started, daemon=True)
            self.open.append(wave)
        try:
            wave.thread.start()
        except BaseException:
            self.release(wave)
            raise
        for name in tasks:
            self.free_since.pop(name, None)
        return True

    def preflight(self, wave, names):
        """The boards of names that pass the audit. An audit that raises is tried again on halves, so that
        one bad board does not hold back the rest; it raises when no board at all can be audited."""
        try:
            return set(self.audit(names)[1])
        except Exception:
            if len(names) == 1 or self.aborting:
                raise
        admitted, failed = set(), None
        for half in (names[:len(names) // 2], names[len(names) // 2:]):
            try:
                admitted |= self.preflight(wave, half)
            except Exception as error:      # noqa: BLE001
                failed = error
        if failed is not None and not admitted:
            raise failed
        return admitted

    def place(self, index, task):
        """What the board has to know of one task to decide on room for it (general_slot_worker.py)."""
        row = dict(index=index, cost_mib=self.cost(task), bundle_mib=self.packed)
        figure = self.memory.figure(self.by_id[task])
        if self.solo(task):
            row["alone"] = True
        elif figure and sum(figure) < row["cost_mib"]:
            row.update(expect_mib=sum(figure), stop_mib=figure[0])
        return row

    def work(self, wave, facts, tolerated):
        """One wave's thread: preflight its boards, write its plan, run its play."""
        try:
            # Identity and health immediately before dispatch.
            admitted = self.preflight(wave, sorted(wave.tasks))
            free = {n: self.hooks.facts(n).get("available", self.floor) for n in admitted}
            # The floor is for a board without a task. On one with tasks the board itself decides on room.
            live = {n: t for n, t in wave.tasks.items() if n in admitted
                    and (free[n] >= self.floor or self.slotted and n not in wave.first)}
            with self.lock:     # A bundle an earlier task left there is out of the reading already.
                self.idle.update({n: free[n] + (self.packed * 1024 if n in self.used else 0)
                                  for n in wave.first if n in live})
            for name in set(wave.tasks) - set(live):
                self.cooldown[name] = self.clock() + AUDIT_COOLDOWN
            with self.lock:
                if self.aborting or not live:
                    return
                plan = {n: job.assignment(n, self.by_id[t], self.spec, facts[n], n in tolerated)
                        for n, t in live.items()}
                for name, row in plan.items() if self.slotted else ():
                    row["slot"] = self.place(wave.slots[name], row["task"])
                body = json.dumps(job.options(self.root, self.spec["bundle"]["sha256"], plan, self.bundle))
                # The folder is made only now: a wave that dispatches nothing uses no number.
                folder = self.root / f"wave-{self.next_index:04d}"
                self.next_index += 1     # First: a write that fails must not leave the next wave this number.
                folder.mkdir()
                atomic(folder / "plan", body)
                wave.folder, wave.tasks, wave.plan = folder, live, plan
                wave.shrink(job.write_budget(live, self.spec))
                self.waves.append(folder)
            extra = ("-e", "@" + str(wave.folder / "plan"))
            what = "general_slots" if self.slotted else "general"
            if self.preempt is None:
                self.play(what, sorted(plan), wave.folder, extra)
            else:
                self.play(what, sorted(plan), wave.folder, extra, halt=wave.halt)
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
                self.faults = []
                with stow.landing():    # New receipts first: crediting waits for them.
                    changed = self.guard("landing", self.land, False)
                    changed = self.guard("checking", self.finish, False) or changed
                if self.crediting and self.error is None and self.drain is None:
                    changed = self.guard("crediting", self.credit, False) or changed
                elif self.crediting:
                    stow.halt(self.root)    # A drain or an error: no receipt more is re-checked.
                if changed:
                    self.guard("progress", self.progress)
                failed = self.failed_tasks()
                pending = self.pending(failed)
                if self.error is None:
                    self.error = self.verdict(failed, pending)
                if not self.open and self.error is None and not pending and self.smoke_done() and not self.faults \
                        and not self.crediting:
                    if chores is not None:
                        chores.join()
                    try:
                        return job.complete(self.name, self.pin, self.spec, self.root, self.bundle, self.audit,
                                            sorted(self.waves), self.used, self.play,
                                            failed=job.failure_reasons(self.outcomes, failed,
                                                                       self.lost_tasks() & set(failed)))
                    except (OSError, subprocess.SubprocessError) as error:
                        self.fault("completion", error)
                if self.drain is None:
                    self.drain = self.guard("stop and priority check", self.hooks.yield_reason)
                    if self.drain:
                        print("Draining", self.root.name, self.drain, flush=True)
                if self.preempt is not None and self.open and self.clock() >= next_preempt:
                    next_preempt = self.clock() + job.PREEMPT_POLL
                    why = self.guard("preemption check", self.preempt)
                    if why:
                        self.drain = "first pass"
                        self.interrupt(why)
                        continue
                started = False
                if self.error is None and self.drain is None and pending and not self.faults:
                    started = self.guard("planning", lambda: self.plan(failed, pending), False)
                    if started:
                        self.guard("progress", self.progress)
                if not self.faults:
                    self.fault_since = None
                    self.reported.clear()
                    if not self.open and not started and (self.drain or self.error or not (
                            self.crediting or self.probing() or self.stopping() or self.cooling)):
                        break
                elif self.fault_since is None:
                    self.fault_since = self.clock()
                elif self.clock() - self.fault_since >= FAULT_PATIENCE:
                    if self.drain is None:
                        self.fault_drained = True
                        self.drain = "a fault that persists"
                        print("Draining", self.root.name, self.drain, ", ".join(self.faults), flush=True)
                    if all(w.done.is_set() for w in self.open):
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
            stow.halt(self.root)
            self.probe_halt.set()
            for thread in (self.probe_thread, self.stop_thread):
                if thread is not None:
                    thread.join()
            for wave in self.open:
                wave.thread.join()
            for wave in list(self.open):
                self.release(wave)
            if chores is not None:
                chores.join()
        self.guard("progress", self.progress)
        if self.error is None and self.fault_drained and self.hooks.fault_drain() >= FAULT_DRAINS:
            self.error = ValueError("A fault persisted through %d drains: %s"
                                    % (FAULT_DRAINS, ", ".join(sorted(self.reported))))
        if self.error is not None:
            raise self.error
        return None

#!/usr/bin/env python3
"""Offline simulation of the Pi lane: boards busy with the wave barrier and with continuous dispatch.

    python3 -B provision/sim_pi_lane.py WALLS.json [--boards 76] [--tasks 3000] [--seed 1]

WALLS.json: {"all": [task seconds, ...], "waves": {name: [task seconds, ...]}}. Keep it outside Git.

The continuous figures drive the engine's own planner (general_flow.Flow.plan with its ramp and coalescing
rules) on a virtual clock. The controller's costs are model constants below, taken from one measured
request; the results are simulated, not measured. No board, service or ledger is touched.
"""
import argparse
import heapq
import json
from pathlib import Path
import random
import tempfile

import general_flow as flow
import general_job as job

GAP = 60.0          # Barrier: verification of the wave, the lane's wait, reconciliation and audit (measured 47-108 s).
AUDIT = 15.0        # Continuous: the preflight play of one wave.
LATENCY = 12.0      # A play's start to its task running, bundle already cached (measured 9-37 s).
TAIL = 3.0          # Task end to receipt fetched (measured 3 s).
VERIFY = 0.5        # Controller seconds to verify one receipt.


def barrier(batches):
    """(boards busy, seconds) when each batch of task times waits for its slowest before the next."""
    work = span = 0.0
    boards = max(map(len, batches))
    for batch in batches:
        work += sum(batch)
        span += GAP + LATENCY + max(batch) + TAIL
    return work / (boards * span), span


class Sim(flow.Flow):
    def __init__(self, root, walls, boards):
        ids = ["smoke"] + ["t%05d" % i for i in range(len(walls))]
        self.wall = dict(zip(ids, [30.0] + walls))
        spec = dict(smoke=dict(task="smoke", boards=1), tasks=[dict(id=i) for i in ids],
                    resources=dict(min_available_mib=640))
        self.now, self.events, self.count = 0.0, [], 0
        names = ["b%02d" % i for i in range(boards)]
        state = {n: ("ready", {}) for n in names}
        hooks = type("Hooks", (), dict(state=lambda _: state, tolerated=lambda _: frozenset(),
                                    stale=lambda _: None, progressed=lambda _: None))()
        (root / "accepted").mkdir()
        super().__init__("sim", "pin", spec, root, None, [], hooks, None, None, clock=lambda: self.now)
        # Start past the ramp, as the measured waves did: the smoke task passed and 22 receipts accepted.
        self.qualified = 1
        self.done_before = {self.keys["smoke"]} | {"carried%d" % i for i in range(22)}
        self.accepted = set(self.done_before)

    def start(self, tasks, facts):
        wave = flow.Wave(None, tasks)
        wave.started = self.now
        self.open.append(wave)
        for board, task in tasks.items():
            self.free_since.pop(board, None)
            self.count += 1
            done = self.now + AUDIT + LATENCY + self.wall[task] + TAIL + flow.GRACE
            heapq.heappush(self.events, (done, self.count, wave, board, task))

    def simulate(self):
        """(boards busy, seconds) for every task."""
        total = len(self.spec["tasks"]) - 1 + len(self.done_before)
        boards = len(self.hooks.state())
        work = sum(self.wall.values()) - self.wall["smoke"]
        while len(self.accepted) < total:
            while self.events and self.events[0][0] <= self.now:
                _, _, wave, board, task = heapq.heappop(self.events)
                wave.judged[board] = True
                self.account(board, dict(task=task, key=self.keys[task]), None)
                self.now += VERIFY
            self.open = [w for w in self.open if w.busy()]
            pending = self.pending(set())
            if pending:
                self.plan(set(), pending)
            self.now += flow.TICK
        return work / (boards * self.now), self.now


def continuous(walls, boards):
    with tempfile.TemporaryDirectory() as tmp:
        return Sim(Path(tmp), walls, boards).simulate()


def report(title, walls, batches, boards):
    before, after = barrier(batches), continuous(walls, boards)
    print("%-34s barrier %3.0f%% busy %7.0f s | continuous %3.0f%% busy %7.0f s (simulated)"
          % (title, 100 * before[0], before[1], 100 * after[0], after[1]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("walls", type=Path)
    parser.add_argument("--boards", type=int, default=76)
    parser.add_argument("--tasks", type=int, default=3000)
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--uniform", type=float, nargs=2, metavar=("LOW", "HIGH"),
                        help="draw task seconds evenly between LOW and HIGH instead of from WALLS.json")
    parser.add_argument("--max-open", type=int, default=flow.MAX_OPEN, help="waves in flight at most")
    args = parser.parse_args()
    data = json.loads(args.walls.read_bytes())
    rng = random.Random(args.seed)
    flow.MAX_OPEN = args.max_open
    if data.get("waves") and not args.uniform:
        batches = list(data["waves"].values())
        walls = [w for batch in batches for w in batch]
        report("the measured waves, %d tasks" % len(walls), walls, batches, args.boards)
    draw = (lambda: rng.uniform(*args.uniform)) if args.uniform else (lambda: rng.choice(data["all"]))
    walls = [draw() for _ in range(args.tasks)]
    batches = [walls[i:i + args.boards] for i in range(0, len(walls), args.boards)]
    source = "%.0f to %.0f s" % tuple(args.uniform) if args.uniform else "%d times" % len(data["all"])
    report("%d tasks drawn from %s" % (len(walls), source), walls, batches, args.boards)


if __name__ == "__main__":
    main()

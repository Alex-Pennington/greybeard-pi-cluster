"""Offline tests for the soak scheduler inside the managed FIFO."""
import hashlib
import json
import time
import unittest
from unittest.mock import patch

import general_job as job
import manage
import spool
from test_general_job import NAME, Staged, Waves, dump, issue1_shaped

OTHER = "rhizomatica/mercury-rung-sweep"


class Soaks(Staged):
    def setUp(self):
        super().setUp()
        spec = issue1_shaped()
        spec["tasks"] = spec["tasks"][:3]
        spec["commands"] = {g: spec["commands"][g] for g in ("smoke", "zero")}
        spec["bundle"]["sha256"] = job.digest(self.bundle)
        raw = dump(spec)
        (self.root / "workloads" / NAME / "job.yaml").write_bytes(raw)
        self.pin = hashlib.sha256(raw).hexdigest()
        job.REGISTRY[NAME] = self.pin
        job.stage(NAME, self.bundle)
        stage = self.root / "stage"
        stage.mkdir()
        self.plays = []
        for p in (patch.object(manage, "play", self.fake_play), patch.object(job, "STAGE", stage),
                  patch.object(job, "sandbox", return_value=0),
                  patch("subprocess.check_output", return_value="rev")):
            p.start()
            self.addCleanup(p.stop)
        self.state = {n: ("ready", dict(boot="boot-" + n, available=800000)) for n in "abcdefgh"}

    fake_play = Waves.fake_play

    def audit(self, names):
        return self.root, sorted(names)

    def consume(self):
        spool.consume("policy", self.state, self.audit, None)

    def approve(self, *entries):
        (self.root / "soaks.json").write_text(json.dumps(dict(soaks=list(entries))))

    def entry(self, **extra):
        return dict(dict(workload=NAME, manifest=self.pin, priority=1, issue=1, stop="until-removed"), **extra)

    def finish_primary(self):
        key = spool.enqueue("policy", workload=NAME)["id"]
        for _ in range(10):
            self.consume()
            if spool.get(key)["status"] == "completed":
                return key
        self.fail("primary did not complete")

    def run_until(self, key, status="completed"):
        for _ in range(10):
            if spool.get(key)["status"] == status:
                return
            self.consume()
        self.assertEqual(spool.get(key)["status"], status)

    def status(self):
        return json.loads((self.root / "soak-status.json").read_text())

    def test_no_file_no_soak(self):
        self.finish_primary()
        count = len(spool.ids())
        self.assertIsNone(spool.soak_due("policy"))
        self.consume()
        self.assertEqual(len(spool.ids()), count)
        (self.root / "soaks.json").write_text("{not json")
        self.assertIsNone(spool.soak_due("policy"))
        self.assertIn("file", self.status())

    def test_soak_waits_for_completed_primary(self):
        self.approve(self.entry())
        self.assertIsNone(spool.soak_due("policy"))
        self.assertIn("awaiting a completed primary", self.status()["0:" + NAME])
        primary = self.finish_primary()
        fields = spool.soak_due("policy")
        self.assertEqual((fields["primary"], fields["soak"], fields["issue"]), (primary, True, 1))

    def close_failed(self, key):
        spool.save(dict(spool.get(key), failed_tasks=1))      # as publish records general_job.exhausted

    def test_a_primary_completed_with_failed_tasks_does_not_start_its_soak(self):
        self.approve(self.entry())
        self.close_failed(self.finish_primary())
        self.assertIsNone(spool.soak_due("policy"))
        self.assertIn("awaiting a completed primary", self.status()["0:" + NAME])
        whole = self.finish_primary()
        self.assertEqual(spool.soak_due("policy")["primary"], whole)

    def test_a_pass_completed_with_failed_tasks_halts_the_entry(self):
        self.finish_primary()
        self.approve(self.entry())
        key = spool.start_soak("policy")["id"]
        self.run_until(key)
        self.assertIsNotNone(spool.soak_due("policy"))
        self.close_failed(key)
        self.assertIsNone(spool.soak_due("policy"))
        self.assertIn("a pass failed", self.status()["0:" + NAME])

    def test_priority_order_and_unregistered_entry_skipped(self):
        self.finish_primary()
        other = dict(workload=OTHER, manifest="f" * 64, priority=1, issue=7, stop="until-removed")
        self.approve(self.entry(priority=2), other)
        self.assertEqual(spool.soak_due("policy")["workload"], NAME)
        self.assertEqual(self.status()["1:" + OTHER], "workload is not registered with the general runner")
        self.approve(self.entry(manifest="e" * 64))
        self.assertIsNone(spool.soak_due("policy"))
        log = (self.root / "soak-log.jsonl").read_text().splitlines()
        self.assertGreaterEqual(len(log), 2)

    def test_soak_rank_is_the_order_soak_due_numbers_its_entries_by(self):
        self.finish_primary()
        entries = [self.entry(priority=3, issue=1), self.entry(priority=1, issue=2), self.entry(priority=2, issue=3)]
        self.approve(*entries)

        def agree():
            fields = spool.soak_due("policy")
            jobs = [spool.get(k) for k in spool.ids()]
            rows = [(i, spool.ARM64, spool.soak_decision("policy", e, jobs)[0]) for i, e in enumerate(entries)]
            ranked = [index for index, _, _ in spool.soak_rank(rows, jobs)[spool.ARM64]]
            said = self.status()
            by_text = sorted(said, key=lambda label: 1 if said[label] == "eligible" else int(said[label].split()[-1]))
            self.assertEqual([int(label.split(":")[0]) for label in by_text], ranked)
            self.assertEqual(fields["priority"], entries[ranked[0]]["priority"])
            return ranked

        self.assertEqual(agree(), [1, 2, 0])      # first passes by priority
        for _ in range(2):
            key = spool.start_soak("policy")["id"]
            self.run_until(key)
            agree()                                # then round robin: the same function both times

    def test_soak_only_when_idle_and_new_ticket_per_pass(self):
        primary = self.finish_primary()
        self.approve(self.entry(stop=dict(passes=2)))
        waiting = spool.enqueue("policy", workload=NAME)["id"]
        self.assertIsNone(spool.soak_due("policy"))
        self.assertEqual(spool.next_job()["id"], waiting)
        self.run_until(waiting)
        self.consume()
        first = [k for k in spool.ids() if spool.get(k).get("soak")]
        self.assertEqual(len(first), 1)
        self.run_until(first[0])
        self.consume()
        passes = [k for k in spool.ids() if spool.get(k).get("soak")]
        self.assertEqual(len(passes), 2)
        self.assertNotIn(primary, passes)
        self.run_until(passes[1])
        self.assertEqual(spool.get(passes[0])["attempts"], 1)
        self.assertIsNone(spool.soak_due("policy"))
        self.assertEqual(self.status()["0:" + NAME], "stop condition reached: passes")
        self.assertTrue(spool.report(passes[0])["soak"])
        # The ledger carries the soak fields a later public contract reads.
        for number, key in enumerate(passes, 1):
            ticket = spool.get(key)
            self.assertEqual((ticket["soak"], ticket["soak_pass"], ticket["stop"], ticket["primary"],
                              ticket["paused"]), (True, number, dict(passes=2), waiting, False))  # latest primary

    def test_primary_preempts_at_wave_boundary(self):
        self.finish_primary()
        self.approve(self.entry())
        self.consume()  # The soak's first wave, then it yields.
        soak = next(k for k in spool.ids() if spool.get(k).get("soak"))
        self.assertEqual(spool.get(soak)["status"], "running")
        primary = spool.enqueue("policy", workload=NAME)["id"]
        self.consume()
        self.assertTrue((self.root / "jobs" / (soak + "-1") / "paused").is_file())
        self.assertEqual(spool.get(primary)["status"], "running")
        self.assertEqual((spool.get(soak)["paused"], spool.get(soak)["paused_for"]), (True, primary))
        self.assertTrue(spool.report(soak)["paused"])
        self.run_until(primary)
        self.consume()
        self.assertFalse(spool.get(soak)["paused"])   # resumed
        self.run_until(soak)
        self.assertEqual(spool.get(soak)["attempts"], 1)

    def test_policy_release_fails_only_the_soak(self):
        primary = self.finish_primary()
        self.approve(self.entry())
        self.consume()
        soak = next(k for k in spool.ids() if spool.get(k).get("soak"))
        with patch.object(job, "CODE", job.CODE + ("test_soak.py",)):
            self.consume()
        self.assertEqual(spool.report(soak)["failure"], "reviewed build changed")
        self.assertEqual(spool.get(primary)["status"], "completed")
        self.assertIsNotNone(spool.soak_due("policy"))

    def test_code_change_mid_pass_fails_the_ticket_and_a_fresh_pass_follows(self):
        """general_job.CODE changing under a running until-removed soak is a policy release:
        the ticket fails, the entry is not halted, and the next idle consume starts pass 2."""
        primary = self.finish_primary()
        self.approve(self.entry())
        self.consume()
        first = next(k for k in spool.ids() if spool.get(k).get("soak"))
        self.assertEqual(spool.get(first)["status"], "running")
        with patch.object(job, "CODE", job.CODE + ("test_soak.py",)):
            self.consume()
            self.assertEqual(spool.get(first)["status"], "interrupted")
            self.assertEqual(spool.get(first)["failure"], "reviewed build changed")
            self.consume()
            second = [k for k in spool.ids() if spool.get(k).get("soak") and k != first]
            self.assertEqual(len(second), 1)
            self.assertEqual((spool.get(second[0])["soak_pass"], spool.get(second[0])["status"]), (2, "running"))
            self.assertEqual(self.status()["0:" + NAME], "eligible")
            self.run_until(second[0])
        self.assertEqual(spool.get(primary)["status"], "completed")

    def test_failed_pass_halts_until_entry_changes_and_deadline(self):
        self.finish_primary()
        self.approve(self.entry())
        ticket = spool.start_soak("policy")
        spool.save(dict(ticket, status="failed", failure="ValueError"))
        self.assertIsNone(spool.soak_due("policy"))
        self.approve(self.entry(issue=2))
        self.assertIsNotNone(spool.soak_due("policy"))
        self.approve(self.entry(stop=dict(until=time.time() - 1)))
        self.assertIsNone(spool.soak_due("policy"))
        self.approve(self.entry(stop="forever"))
        self.assertIsNone(spool.soak_due("policy"))

    def test_a_pass_no_host_could_hold_halts_the_entry(self):
        self.finish_primary()
        self.approve(self.entry())
        ticket = spool.start_soak("policy")
        spool.save(dict(ticket, status=spool.stop_status(ticket, "Unplaceable"), failure="Unplaceable"))
        self.assertIsNone(spool.soak_due("policy"))

    # Round robin (Alex, 2026-12-21): priority orders each entry's first pass only; then the lane rotates.
    clock = 1000.0

    def turn(self, finish="completed", lane=None):
        """Start the lane's next soak pass, stamp a strictly later start and give it a final status.
        Returns the entry's issue number, which names the entry in these tests."""
        ticket = spool.start_soak("policy", lane)
        self.assertIsNotNone(ticket, "no soak was due")
        Soaks.clock += 10
        spool.save(dict(spool.get(ticket["id"]), created=Soaks.clock, status=finish, attempts=1))
        return ticket["issue"]

    def rr(self, priority, issue, stop="until-removed"):
        return self.entry(priority=priority, issue=issue, stop=stop)

    def test_an_until_removed_priority_one_soak_no_longer_starves_the_others(self):
        self.finish_primary()
        self.approve(self.rr(1, 1), self.rr(2, 2), self.rr(100, 3))
        order = [self.turn() for _ in range(9)]
        self.assertEqual(order, [1, 2, 3, 1, 2, 3, 1, 2, 3])
        spool.soak_due("policy")
        self.assertEqual([self.status()[str(i) + ":" + NAME] for i in range(3)],
                         ["eligible", "eligible, turn 2", "eligible, turn 3"])

    def test_a_passes_entry_stops_after_its_passes_and_leaves_its_turn(self):
        self.finish_primary()
        self.approve(self.rr(1, 1, dict(passes=5)), self.rr(2, 2))
        order = [self.turn() for _ in range(14)]
        self.assertEqual(order[:10], [1, 2] * 5)
        self.assertEqual(order[10:], [2] * 4)
        self.assertEqual(self.status()["0:" + NAME], "stop condition reached: passes")

    def test_priority_orders_only_the_first_pass_and_a_tie_goes_to_file_order(self):
        self.finish_primary()
        self.approve(self.rr(5, 1), self.rr(1, 2), self.rr(5, 3), self.rr(3, 4))
        self.assertEqual([self.turn() for _ in range(4)], [2, 4, 1, 3])
        self.assertEqual([self.turn() for _ in range(4)], [2, 4, 1, 3])
        self.approve(self.rr(5, 1), self.rr(1, 2), self.rr(5, 3), self.rr(3, 4), self.rr(5000, 5))
        self.assertEqual(self.turn(), 5)   # a new nomination has never had a pass: it goes first, even at a priority number above any clock value
        self.assertEqual(self.turn(), 2)   # then the rotation continues by oldest last pass

    def test_equal_last_pass_times_go_to_file_order(self):
        self.finish_primary()
        self.approve(self.rr(1, 1), self.rr(2, 2))
        for issue in (1, 2):
            ticket = spool.start_soak("policy")
            self.assertEqual(ticket["issue"], issue)
            spool.save(dict(spool.get(ticket["id"]), created=5.0, status="completed", attempts=1))
        self.assertEqual(spool.soak_due("policy")["issue"], 1)

    def test_an_interrupted_pass_counts_as_the_entrys_turn(self):
        self.finish_primary()
        self.approve(self.rr(1, 1), self.rr(2, 2))
        self.assertEqual(self.turn(finish="interrupted"), 1)
        self.assertEqual(self.turn(), 2)
        self.assertEqual(self.turn(), 1)

    def test_a_halted_entry_and_an_entry_awaiting_a_primary_hold_no_turn(self):
        self.finish_primary()
        other = dict(workload=OTHER, manifest="f" * 64, priority=1, issue=7, stop="until-removed")
        self.approve(self.rr(1, 1), other, self.rr(2, 2))
        self.assertEqual(self.turn(finish="failed"), 1)   # halts entry 1
        self.assertEqual([self.turn() for _ in range(3)], [2, 2, 2])

    def test_the_order_survives_a_restart_because_it_is_read_from_the_records(self):
        import shutil
        import tempfile
        from pathlib import Path
        self.finish_primary()
        self.approve(self.rr(1, 1), self.rr(2, 2), self.rr(3, 3))
        self.assertEqual([self.turn() for _ in range(5)], [1, 2, 3, 1, 2])
        keep = Path(tempfile.mkdtemp(dir=self.root))
        copy = keep / "pool"
        shutil.copytree(self.root, copy, ignore=shutil.ignore_patterns("pool", keep.name))
        with patch.object(spool, "POOL", copy), patch.object(job, "POOL", copy):
            self.assertEqual(spool.soak_due("policy")["issue"], 3)   # a new process sees the same turn
        self.assertEqual(self.turn(), 3)

    def test_a_paused_pass_resumes_before_any_other_entry_starts(self):
        self.finish_primary()
        self.approve(self.rr(1, 1), self.rr(2, 2))
        self.consume()                                   # entry 1's first pass runs one wave
        soak = next(k for k in spool.ids() if spool.get(k).get("soak"))
        primary = spool.enqueue("policy", workload=NAME)["id"]
        self.consume()
        self.assertTrue(spool.get(soak)["paused"])
        self.run_until(primary)
        self.consume()
        self.assertFalse(spool.get(soak)["paused"])      # resumed, not replaced
        self.assertEqual([k for k in spool.ids() if spool.get(k).get("soak")], [soak])
        self.run_until(soak)
        self.consume()
        second = [k for k in spool.ids() if spool.get(k).get("soak") and k != soak]
        self.assertEqual([spool.get(k)["issue"] for k in second], [2])   # then the other entry's first pass


if __name__ == "__main__":
    unittest.main()


class Chains(Soaks):
    """A requeued primary is the same request resumed: the entry and the yielding follow it."""

    def requeued(self, original, successor, **fields):
        spool.save(dict(spool.get(original), requeued_to=successor, **fields))
        spool.save(dict(spool.get(successor), requeued_from=original))

    def test_an_entry_naming_the_original_is_satisfied_by_its_requeue(self):
        original = spool.enqueue("policy", workload=NAME)["id"]
        spool.save(dict(spool.get(original), status="interrupted", failure="reviewed build changed"))
        later = spool.enqueue("policy", workload=NAME, after=original, requeued_from=original)["id"]
        spool.save(dict(spool.get(original), requeued_to=later))
        self.approve(self.entry(primary=original))
        jobs = [spool.get(k) for k in spool.ids()]
        self.assertEqual(spool.soak_decision("policy", self.entry(primary=original), jobs)[1],
                         "awaiting a completed primary request for this workload and manifest")
        self.run_until(later)
        fields = spool.soak_due("policy")
        self.assertEqual(fields["primary"], later)

    def test_an_entry_naming_the_requeue_is_satisfied_by_a_later_link(self):
        first = spool.enqueue("policy", workload=NAME)["id"]
        second = spool.enqueue("policy", workload=NAME, after=first)["id"]
        third = spool.enqueue("policy", workload=NAME, after=second)["id"]
        self.requeued(first, second)
        self.requeued(second, third)
        for ident in (first, second):
            spool.save(dict(spool.get(ident), status="interrupted", failure="controller restart limit"))
        self.run_until(third)
        for named in (first, second, third):
            self.approve(self.entry(primary=named))
            self.assertEqual(spool.soak_due("policy")["primary"], third, named)

    def test_either_side_of_a_link_alone_is_enough(self):
        # A crash can leave only one of the two records written: each field alone joins the chain.
        a = spool.enqueue("policy", workload=NAME)["id"]
        b = spool.enqueue("policy", workload=NAME, after=a)["id"]
        c = spool.enqueue("policy", workload=NAME, after=b)["id"]
        spool.save(dict(spool.get(a), requeued_to=b))        # a -> b recorded on a only
        spool.save(dict(spool.get(c), requeued_from=b))      # b -> c recorded on c only
        jobs = [spool.get(k) for k in (a, b, c)]
        for named in (a, b, c):
            self.assertEqual(spool.lineage(named, jobs), {a, b, c}, named)

    def test_an_unrelated_primary_does_not_satisfy_the_entry(self):
        done = self.finish_primary()
        stranger = spool.enqueue("policy", workload=NAME)["id"]
        spool.save(dict(spool.get(stranger), status="interrupted", failure="operator stop"))
        self.approve(self.entry(primary=stranger))
        self.assertIsNone(spool.soak_due("policy"))
        self.assertNotEqual(stranger, done)
        self.approve(self.entry(primary=done))
        self.assertEqual(spool.soak_due("policy")["primary"], done)

    def test_a_cyclic_chain_terminates(self):
        a = spool.enqueue("policy", workload=NAME)["id"]
        b = spool.enqueue("policy", workload=NAME, after=a)["id"]
        self.requeued(a, b)
        self.requeued(b, a)
        self.assertEqual(spool.lineage(a, [spool.get(a), spool.get(b)]), {a, b})

    def soak_running(self):
        self.finish_primary()
        self.approve(self.entry())
        self.consume()
        soak = next(k for k in spool.ids() if spool.get(k).get("soak"))
        self.assertEqual(spool.get(soak)["status"], "running")
        return soak

    def test_a_queued_primary_pauses_the_running_soak_after_a_restart(self):
        soak = self.soak_running()
        primary = spool.enqueue("policy", workload=NAME)["id"]
        self.consume()
        self.assertEqual((spool.get(soak)["paused"], spool.get(soak)["paused_for"]), (True, primary))
        self.assertEqual(spool.get(soak)["attempts"], 1)
        self.assertEqual(spool.get(primary)["status"], "running")

    def test_a_primary_cut_off_between_its_stop_and_its_requeue_is_queued_again(self):
        # consume saves "interrupted" and queues the successor afterwards; a restart in between must not
        # leave the lane with no primary, or a soak starts in its place.
        soak = self.soak_running()
        cut = spool.enqueue("policy", workload=NAME)["id"]
        spool.save(dict(spool.get(cut), status="interrupted", failure="reviewed build changed"))
        self.assertEqual([i for i in spool.unfinished() if not i.get("soak")], [])   # No primary left: a soak could start.
        self.consume()
        record = spool.get(cut)
        successor = record["requeued_to"]
        self.assertEqual(spool.get(successor)["requeued_from"], cut)
        self.assertEqual(spool.get(successor)["status"], "running")
        self.assertEqual((spool.get(soak)["paused"], spool.get(soak)["paused_for"]), (True, successor))
        self.assertEqual(spool.get(soak)["attempts"], 1)
        self.assertEqual(len([k for k in spool.ids() if spool.get(k).get("soak")]), 1)

    def test_a_stop_with_a_recorded_reason_is_not_queued_again(self):
        self.finish_primary()
        refused = spool.enqueue("policy", workload=NAME)["id"]
        spool.save(dict(spool.get(refused), status="interrupted", failure="reviewed build changed",
                        not_requeued="the workload is not registered"))
        operator = spool.enqueue("policy", workload=NAME)["id"]
        spool.save(dict(spool.get(operator), status="interrupted", failure="operator stop"))
        count = len(spool.ids())
        spool.recover_requeues("policy")
        self.assertEqual(len(spool.ids()), count)
        self.assertNotIn("requeued_to", spool.get(refused))
        self.assertNotIn("requeued_to", spool.get(operator))

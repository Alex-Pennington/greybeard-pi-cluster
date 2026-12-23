"""Offline tests for stop, stow and resume of general-runner requests (stow.py)."""
import copy
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import general_job as job
import spool
import stow
from test_general_job import NAME, Staged, Waves, dump, issue1_shaped


class Resume(Staged):
    """Eight tasks (smoke + seven), eight boards, a fake play and a scriptable verifier."""

    def setUp(self):
        super().setUp()
        pool = patch.object(stow, "POOL", self.root)
        pool.start()
        self.addCleanup(pool.stop)
        self.dispatched, self.cleaned, self.verified, self.plays = [], [], [], []
        self.reject, self.arch, self.receipts = set(), "aarch64", True
        self.stage_dir = self.root / "stage"
        self.stage_dir.mkdir()
        spec = issue1_shaped()
        spec["tasks"] = spec["tasks"][:8]
        spec["commands"] = {g: spec["commands"][g] for g in ("smoke", "zero")}
        spec["bundle"]["sha256"] = job.digest(self.bundle)
        self.install(spec)
        self.state = {n: ("ready", dict(boot="boot-" + n, available=800000)) for n in "abcdefgh"}
        self.audit = lambda names: (self.root, sorted(names))
        import manage
        for p in (patch.object(manage, "play", self.play), patch.object(job, "STAGE", self.stage_dir),
                  patch.object(job, "sandbox", self.sandbox), patch.object(job, "preflight"),
                  patch("subprocess.check_output", return_value="rev")):
            p.start()
            self.addCleanup(p.stop)

    def install(self, spec):
        self.spec = spec
        self.raw = dump(spec)
        (self.root / "workloads" / NAME / "job.yaml").write_bytes(self.raw)
        job.REGISTRY[NAME] = hashlib.sha256(self.raw).hexdigest()
        job.stage(NAME, self.bundle)
        job.staged_bundle.cache_clear()

    def play(self, what, names, folder, extra, halt=None):
        plan = json.loads((folder / "plan").read_bytes())
        if plan["action"] == "cleanup":
            self.cleaned.append((folder.parent.name, sorted(names)))
            return names
        self.dispatched.append((folder.parent.name, sorted(r["task"] for r in plan["assignments"].values())))
        if not self.receipts:
            return {}
        Waves.fake_play(self, what, names, folder, extra)
        if self.arch != "aarch64":
            for name in names:
                rewrite(folder / (name + ".zip"), arch=self.arch)
        return names

    def sandbox(self, stage, spec):
        argv = json.loads((stage["attempt"] / "argv.json").read_bytes())
        row = argv[argv.index("--row") + 1]
        self.verified.append(row)
        return 1 if row in self.reject else 0

    def enqueue(self):
        return spool.enqueue("policy", workload=NAME)["id"]

    def consume(self, policy="policy"):
        spool.consume(policy, self.state, self.audit, None)

    def drive(self, key, policy="policy", limit=20):
        for _ in range(limit):
            if spool.get(key)["status"] in spool.DONE:
                break
            self.consume(policy)
        return spool.get(key)

    def tasks_of(self, key):
        return [t for folder, tasks in self.dispatched if folder.startswith(key) for t in tasks]

    def folder(self, key):
        return self.root / "jobs" / (key + "-1")

    def stopped_after(self, waves):
        """A primary that ran some waves, then an operator stop at the next wave boundary."""
        key = self.enqueue()
        for _ in range(waves):
            self.consume()
        stow.request_stop(key)
        self.consume()
        self.assertEqual(spool.get(key)["failure"], "operator stop")
        return key

    @property
    def smoke(self):
        return self.spec["smoke"]["task"]

    def ids(self):
        return [t["id"] for t in self.spec["tasks"]]


def rewrite(file, **change):
    """Rewrite a receipt's metrics in place (same inode, so both hard links see it)."""
    with zipfile.ZipFile(file) as z:
        items = {n: z.read(n) for n in z.namelist()}
    metrics = json.loads(items["metrics.json"])
    metrics.update(change)
    items["metrics.json"] = json.dumps(metrics).encode()
    with open(file, "r+b") as raw:
        raw.truncate(0)
        with zipfile.ZipFile(raw, "w") as z:
            for n, data in items.items():
                z.writestr(n, data)


class StopAndResume(Resume):
    def test_stop_mid_run_then_requeue_dispatches_only_the_missing_tasks(self):
        first = self.stopped_after(3)            # smoke, then waves of 1 and 4: six accepted
        old = self.folder(first)
        before = sorted(p.name for p in (old / "accepted").iterdir())
        self.assertEqual(len(before), 6)
        self.assertEqual(spool.get(first)["stowed"], 6)
        self.assertEqual(spool.report(first)["stowed"], 6)
        self.assertEqual(len(json.loads((old / "stowed").read_bytes())["tasks"]), 6)
        used = sorted({n for f in old.glob("wave-*/plan") for n in json.loads(f.read_bytes())["assignments"]})
        self.assertEqual(self.cleaned, [(old.name, used)])  # the stop cost only the RAM cache
        done = set(self.tasks_of(first))
        second = self.enqueue()
        result = self.drive(second)
        self.assertEqual(result["status"], "completed", result)
        fresh = self.tasks_of(second)
        self.assertEqual(fresh[0], self.smoke)                       # smoke first, fresh
        self.assertEqual(sorted(fresh), sorted([self.smoke] + [t for t in self.ids() if t not in done]))
        # The five carried receipts count toward the ramp once the smoke task has passed: smoke, then both tasks.
        self.assertEqual([len(t) for f, t in self.dispatched if f.startswith(second)], [1, 2])
        summary = spool.report(second)["result"]
        self.assertEqual((summary["carried"], summary["carried_from"], summary["fresh"]), (5, [first], 3))
        self.assertEqual(summary["accepted"], 8)
        # Nothing was deleted from the stopped request.
        self.assertEqual(sorted(p.name for p in (old / "accepted").iterdir()), before)

    def test_stop_ends_at_the_wave_boundary_and_costs_no_attempt(self):
        key = self.enqueue()
        self.consume()
        stow.request_stop(key)
        self.assertTrue(spool.report(key)["stop_requested"])
        waves = len(list(self.folder(key).glob("wave-*")))
        self.consume()
        self.assertEqual(len(list(self.folder(key).glob("wave-*"))), waves)   # no further wave
        item = spool.get(key)
        self.assertEqual((item["status"], item["failure"], item["attempts"]), ("interrupted", "operator stop", 1))
        self.assertNotIn("stop_requested", spool.report(key))

    def test_stop_of_a_queued_request_dispatches_nothing(self):
        key = self.enqueue()
        stow.request_stop(key)
        self.consume()
        self.assertEqual((spool.get(key)["failure"], self.dispatched), ("operator stop", []))

    def test_stop_refuses_finished_unknown_and_other_runners(self):
        key = self.stopped_after(1)
        self.assertRaises(ValueError, stow.request_stop, key)
        self.assertRaises(ValueError, stow.request_stop, "../x")
        synthetic = f"{1:019d}-000000000000"
        spool.path(synthetic).mkdir(parents=True)
        spool.save(dict(id=synthetic, status="queued", created=0, build="x", attempts=0,
                        workload=spool.SYNTHETIC))
        self.assertRaises(ValueError, stow.request_stop, synthetic)

    def test_a_stop_after_completion_publishes_instead(self):
        key = self.enqueue()
        self.assertEqual(self.drive(key)["status"], "completed")
        self.assertRaises(ValueError, stow.request_stop, key)
        # A manager that wrote the summary, then stopped before publishing, with a stop marker left.
        item = spool.get(key)
        item.update(status="running")
        spool.save(item)
        (spool.path(key) / "result").unlink()
        (spool.path(key) / "stop").write_text("{}")
        self.consume()
        item = spool.get(key)
        self.assertEqual((item["status"], item.get("failure")), ("completed", None))

    def test_code_pin_change_then_requeue_reverifies_and_carries(self):
        first = self.enqueue()
        for _ in range(3):
            self.consume()
        self.consume("policy-2")                    # a policy release or a code change: a new fingerprint
        self.assertEqual(spool.get(first)["failure"], "reviewed build changed")
        self.assertEqual(spool.get(first)["stowed"], 6)
        second = spool.get(first)["requeued_to"]    # the controller queued it again by itself (2026-12-21)
        self.assertEqual(spool.get(second)["requeued_from"], first)
        self.verified.clear()
        result = self.drive(second, policy="policy-2")
        self.assertEqual(result["status"], "completed", result)
        summary = spool.report(second)["result"]
        self.assertEqual((summary["carried"], summary["carried_from"]), (5, [first]))
        # Every carried receipt went through the verifier again, plus the three fresh tasks.
        self.assertEqual(len(self.verified), 5 + 3)

    def test_a_tampered_or_rejected_receipt_is_refused_and_its_task_reruns(self):
        first = self.stopped_after(3)
        old = self.folder(first)
        index = json.loads((old / "stowed").read_bytes())["tasks"]
        by_key = {job.key(t): t for t in self.ids()}
        carried_tasks = sorted(by_key[k] for k in index if by_key[k] != self.smoke)
        tampered, rejected, copied = carried_tasks[:3]
        wave, board = index[job.key(tampered)]
        rewrite(old / wave / (board + ".zip"), rss_kib=10**9)            # over the memory limit
        self.reject.add(next(t["params"]["row"] for t in self.spec["tasks"] if t["id"] == rejected))
        accepted = old / "accepted" / (job.key(copied) + ".zip")         # a copy, not the wave's receipt
        data = accepted.read_bytes()
        accepted.unlink()
        accepted.write_bytes(data)
        second = self.enqueue()
        self.consume()                           # credit, then the fresh smoke
        self.reject.clear()                      # the rerun passes under the same verifier
        self.assertEqual(self.drive(second)["status"], "completed")
        fresh = self.tasks_of(second)
        for task in (tampered, rejected, copied):
            self.assertIn(task, fresh)
        summary = spool.report(second)["result"]
        self.assertEqual(summary["carried"], 2)
        carried = json.loads((self.folder(second) / "carried").read_bytes())
        reasons = {by_key[k]: v[0][1][1] for k, v in carried["refused"].items()}
        self.assertIn("Resource or time limit", reasons[tampered])
        self.assertIn("Verifier rejected", reasons[rejected])
        self.assertNotIn(copied, reasons)   # not stowed at all: not the receipt its wave accepted

    def test_manifest_change_carries_nothing(self):
        self.stopped_after(3)
        spec = copy.deepcopy(self.spec)
        spec["tasks"][1]["params"]["seconds"] = 61
        self.install(spec)
        second = self.enqueue()
        self.assertEqual(self.drive(second)["status"], "completed")
        self.assertEqual(sorted(self.tasks_of(second)), sorted(self.ids()))
        self.assertEqual(spool.report(second)["result"]["carried"], 0)

    def test_bundle_change_carries_nothing(self):
        first = self.stopped_after(3)
        context = self.folder(first) / "context"
        data = json.loads(context.read_bytes())
        data["bundle"] = "f" * 64
        context.write_text(json.dumps(data))
        self.assertEqual(stow.sources("x", NAME, job.REGISTRY[NAME], self.spec["bundle"]["sha256"], "aarch64", job.worker_digest()), [])
        second = self.enqueue()
        self.assertEqual(self.drive(second)["status"], "completed")
        self.assertEqual(spool.report(second)["result"]["carried"], 0)

    def test_architecture_is_never_crossed(self):
        self.assertEqual(stow.machine(dict(target=dict(architecture="x86_64"))), "x86_64")
        self.assertEqual(stow.machine(dict(target=dict(architecture="arm64"))), "aarch64")
        self.arch = "x86_64"   # receipts that report another machine than the manifest's target
        first = self.stopped_after(1)
        self.assertEqual(stow.index(spool.get(first), self.folder(first))["tasks"], {})  # never accepted
        self.arch = "aarch64"
        first = self.stopped_after(3)
        pin, bundle = job.REGISTRY[NAME], self.spec["bundle"]["sha256"]
        self.assertEqual(len(stow.sources("x", NAME, pin, bundle, "aarch64", job.worker_digest())), 1)
        self.assertEqual(stow.sources("x", NAME, pin, bundle, "x86_64", job.worker_digest()), [])     # an x86 manifest takes none
        # A stowed receipt that now reports another machine is refused at re-verification.
        old = self.folder(first)
        index = json.loads((old / "stowed").read_bytes())["tasks"]
        for wave, board in index.values():
            rewrite(old / wave / (board + ".zip"), arch="x86_64")
        self.assertEqual(stow.sources("x", NAME, pin, bundle, "aarch64", job.worker_digest()), [])
        second = self.enqueue()
        self.assertEqual(self.drive(second)["status"], "completed")
        self.assertEqual(spool.report(second)["result"]["carried"], 0)

    def test_a_task_that_uses_up_its_attempts_completes_with_it_failed_and_the_rest_carries(self):
        # 2026-12-22: one task's repeated bad evidence closes that task as failed; it no longer ends the
        # request InvalidEvidence. The request completes with failed tasks and its receipts stay creditable.
        first = self.enqueue()
        for _ in range(2):
            self.consume()                       # smoke and one task accepted
        failing = self.spec["tasks"][2]
        self.reject.add(failing["params"]["row"])   # one task fails review every time
        self.assertEqual(self.drive(first)["status"], "completed")
        item = spool.get(first)
        self.assertEqual((item["failed_tasks"], item.get("failure")), (1, None))
        result = spool.report(first)["result"]
        self.assertEqual(list(result["failed_tasks"]), [failing["id"]])
        self.assertEqual(result["accepted"] + 1, result["tasks"])
        self.assertEqual(self.tasks_of(first).count(failing["id"]), job.ATTEMPTS)   # closed: never a fourth try
        self.reject.clear()
        second = self.enqueue()
        self.assertEqual(self.drive(second)["status"], "completed")
        report = spool.report(second)["result"]
        self.assertEqual((report["carried"], report.get("failed_tasks")), (result["accepted"] - 1, None))  # all but smoke
        self.assertEqual(sorted(self.tasks_of(second)), sorted([self.spec["smoke"]["task"], failing["id"]]))

    def failed_before(self):
        """A request completed with one failed task. (its folder, the task, the wave folders it failed in)"""
        first = self.enqueue()
        for _ in range(2):
            self.consume()
        failing = self.spec["tasks"][2]
        self.reject.add(failing["params"]["row"])
        self.drive(first)
        self.assertEqual(spool.get(first)["failed_tasks"], 1)
        old = self.folder(first)
        return old, failing["id"], [w.parent for w in sorted(old.glob("wave-*/checked"))
                                    if json.loads(w.read_bytes())["failed"]]

    def known_next(self):
        key = self.enqueue()
        root = self.folder(key)
        stow.SOURCES.clear()
        self.assertTrue(stow.credit(spool.get(key), root))
        return stow.known(root)

    def test_a_task_that_failed_before_is_known_and_the_set_stays_for_the_attempt(self):
        old, failing, _ = self.failed_before()
        key = self.enqueue()
        root = self.folder(key)
        self.assertEqual(stow.known(root), frozenset())
        self.assertFalse(stow.credit(spool.get(key), root, clock=iter(range(99)).__next__, budget=0))
        self.assertEqual(stow.known(root), {failing})
        shutil.rmtree(old)                      # A restart does not read the earlier folder again.
        stow.SOURCES.clear()
        stow.credit(spool.get(key), root)
        self.assertEqual(stow.known(root), {failing})

    def test_another_manifest_bundle_or_worker_is_no_source_of_known_failures(self):
        old, failing, _ = self.failed_before()
        context = json.loads((old / "context").read_bytes())
        for name in ("manifest", "bundle", "worker"):
            with self.subTest(name):
                (old / "context").write_text(json.dumps(dict(context, **{name: "f" * 64})))
                self.assertEqual(self.known_next(), frozenset())
        (old / "context").write_text(json.dumps(context))
        self.assertEqual(self.known_next(), {failing})

    def test_a_damaged_wave_or_folder_makes_its_failures_unknown_and_stops_nothing(self):
        old, failing, waves = self.failed_before()
        self.assertEqual(len(waves), job.ATTEMPTS)
        (waves[0] / "checked").write_text("{")
        self.assertEqual(self.known_next(), {failing})          # the other waves still say it
        for wave, text in zip(waves, ("{", "[]", '{"failed": 3}')):
            (wave / "checked").write_text(text)
        self.assertEqual(self.known_next(), frozenset())
        found = [("gone", self.root / "jobs" / "gone-1", {})]
        self.assertEqual(stow.failures(found, self.spec), [])
        (old / "context").write_text("{")
        self.assertEqual(self.known_next(), frozenset())

    def test_an_attempt_that_judged_no_evidence_makes_no_task_known(self):
        _, _, waves = self.failed_before()
        for wave in waves:
            checked = json.loads((wave / "checked").read_bytes())
            for reason in checked["failed"].values():
                reason[0] = "FileNotFoundError"
            (wave / "checked").write_text(json.dumps(checked))
        self.assertEqual(self.known_next(), frozenset())

    def test_invalid_evidence_carries_nothing(self):
        self.assertFalse(stow.eligible(dict(id="a", runner="general", workload=NAME, status="failed",
                                            failure="InvalidEvidence"), "b", NAME))
        self.assertTrue(stow.eligible(dict(id="a", runner="general", workload=NAME, status="completed",
                                           failed_tasks=2), "b", NAME))
        self.assertFalse(stow.eligible(dict(id="a", runner="general", workload=NAME, status="completed"), "b", NAME))
        self.assertFalse(stow.eligible(dict(id="a", runner="general", workload=NAME, status="completed",
                                            failed_tasks=2, soak=True), "b", NAME))

    def test_a_refusal_cap_is_a_resumable_capacity_stop(self):
        # Refusals have no receipt: they say nothing about the evidence. The request is interrupted,
        # a later request may resume it, and the controller does not queue it again by itself.
        self.state = {n: ("ready", dict(boot="boot-" + n, available=800000)) for n in "abcdefghijklmnop"}
        first = self.enqueue()
        self.consume()

        def refuse(what, names, folder, extra):
            plan = json.loads((folder / "plan").read_bytes())
            if plan["action"] == "cleanup":
                return names
            (folder / "log").write_text("".join(
                "%s : ok=0 changed=0 unreachable=0 failed=1 skipped=0 rescued=0 ignored=0\n" % n for n in names))
            return {}
        import manage
        with patch.object(manage, "play", refuse), self.assertRaises(job.BoardRefusals):
            for _ in range(job.REFUSALS + 1):
                self.consume()
        record = spool.get(first)
        self.assertEqual((record["failure"], record["status"]), ("BoardRefusals", "interrupted"))
        self.assertIn("resume", record["failure_reason"])
        self.assertTrue(stow.eligible(record, "x", NAME))
        self.assertNotIn("requeued_to", record)
        self.assertNotIn("not_requeued", record)
        self.assertEqual(spool.ids(), [first])
        self.assertIsNone(spool.requeue("policy", record))

    def test_invalid_evidence_is_still_not_resumable(self):
        record = dict(id="x", runner="general", workload=NAME, status="failed", failure="InvalidEvidence")
        self.assertFalse(stow.eligible(record, "y", NAME))
        self.assertEqual(spool.stop_status(record, "InvalidEvidence"), "failed")
        self.assertEqual(spool.stop_status(record, "BoardRefusals"), "interrupted")

    def test_a_whole_failed_wave_still_carries(self):
        first = self.enqueue()
        for _ in range(2):
            self.consume()                       # smoke and one task accepted
        self.receipts = False
        with self.assertRaises(ValueError):
            for _ in range(5):
                self.consume()                   # the 4-board wave returns nothing
        self.assertEqual(spool.get(first)["failure"], "ValueError")
        self.receipts = True
        second = self.enqueue()
        self.assertEqual(self.drive(second)["status"], "completed")
        self.assertEqual(spool.report(second)["result"]["carried"], 1)   # the non-smoke task, re-verified

    def test_smoke_runs_fresh_and_gates_completion(self):
        self.stopped_after(4)                    # every task but one accepted, smoke included
        second = self.enqueue()
        self.receipts = False                    # the current build fails its smoke
        with self.assertRaises(ValueError):
            for _ in range(job.ATTEMPTS + 1):
                self.consume()
        item = spool.get(second)
        self.assertEqual(item["status"], "failed")
        self.assertEqual(set(self.tasks_of(second)), {self.smoke})    # nothing ran before the smoke
        carried = json.loads((self.folder(second) / "carried").read_bytes())["tasks"]
        self.assertNotIn(job.key(self.smoke), carried)
        self.assertGreater(len(carried), 0)

    def test_carried_receipts_count_as_completed_from_the_start(self):
        self.stopped_after(3)
        second = self.enqueue()
        self.consume()                           # credit, then the fresh smoke wave
        progress = spool.report(second)["progress"]
        self.assertEqual((progress["carried"], progress["completed"]), (5, 6))

    def test_credit_yields_on_its_time_budget_and_never_verifies_twice(self):
        self.stopped_after(3)
        second = self.enqueue()
        ticks = iter(range(0, 10**6, 200))
        self.verified.clear()
        with patch.object(stow, "BUDGET", 250.0):
            stow_clock = lambda: next(ticks)
            real = stow.credit
            with patch.object(stow, "credit", lambda j, r, **kw: real(j, r, clock=stow_clock, **kw)):
                self.consume()
                self.assertTrue(stow.awaiting(self.folder(second)))      # receipts still to judge
                self.assertTrue(spool.report(second)["progress"]["crediting"])
                self.assertFalse(self.tasks_of(second))          # no wave while crediting
                for _ in range(10):
                    self.consume()
        self.assertTrue((self.folder(second) / "carried").is_file())
        self.assertEqual(sorted(self.verified[:5]), sorted(set(self.verified[:5])))  # five distinct receipts
        self.assertEqual(spool.report(second)["result"]["carried"], 5)

    def test_restart_after_each_credit_write_or_link(self):
        class Crash(BaseException):
            pass

        origin = self.stopped_after(3)
        request = spool.get(self.enqueue())
        atomic, link = stow.atomic, stow.link_verified

        def interrupt(call):
            def write(*args):
                nonlocal writes
                call(*args)
                writes += 1
                if writes == stop:
                    raise Crash
            return write

        for stop in range(1, 30):
            root = self.root / str(stop)
            writes = 0
            try:
                with patch.object(stow, "atomic", interrupt(atomic)), patch.object(stow, "link_verified", interrupt(link)):
                    self.assertFalse(stow.credit(request, root, clock=iter(range(10)).__next__, budget=1))
                    self.assertTrue(stow.credit(request, root))
            except Crash:
                stow.SOURCES.clear()
                self.assertTrue(stow.credit(request, root))
            carried = stow.credited(root)
            self.assertEqual(len(carried), 5, (stop, writes))
            self.assertEqual(set(carried.values()), {origin})
            self.assertEqual(set(carried), {p.stem for p in (root / "accepted").glob("*.zip")})
            self.assertFalse(stow.awaiting(root))
            if writes < stop:
                break
        else:
            self.fail("did not reach the last write")
        (root / "credit").unlink()
        with patch.object(job, "approved", side_effect=AssertionError):
            self.assertTrue(stow.credit(request, root))  # Completed legacy attempt.

    def test_a_request_that_dispatched_before_crediting_stays_fresh(self):
        self.stopped_after(3)
        second = self.enqueue()
        root = self.folder(second)
        with patch.object(stow, "credit", return_value=True):
            self.consume()                       # a wave planned with no credit record
        self.assertTrue(stow.credit(spool.get(second), root))
        self.assertEqual(json.loads((root / "carried").read_bytes())["tasks"], {})

    def test_unreachable_verifier_during_credit_judges_nothing(self):
        self.stopped_after(3)
        second = self.enqueue()
        with patch.object(job, "sandbox", side_effect=job.VerifierUnreachable("down")):
            self.assertRaises(job.VerifierUnreachable, self.consume)
        self.assertEqual(spool.get(second)["failure"], "VerifierUnreachable")
        root = self.folder(second)
        self.assertFalse((root / "carried").exists())
        self.assertEqual(list((root / "accepted").iterdir()), [])


class Recheck(Resume):
    """recheck() on its own: it never trusts the index that named the receipt."""

    def stowed(self):
        first = self.stopped_after(3)
        old = self.folder(first)
        index = json.loads((old / "stowed").read_bytes())["tasks"]
        by_key = {job.key(t["id"]): t for t in self.spec["tasks"]}
        task_key = next(k for k in sorted(index) if by_key[k]["id"] != self.smoke)
        return old, index, by_key, task_key

    def recheck(self, old, where, task):
        return stow.recheck(old, where, task, job.load(self.raw), job.bundle_path(NAME, self.spec), "aarch64")

    def test_a_good_receipt_passes(self):
        old, index, by_key, k = self.stowed()
        self.assertEqual(self.recheck(old, index[k], by_key[k]), (True, None))

    def test_a_copy_of_the_wave_receipt_is_refused(self):
        old, index, by_key, k = self.stowed()
        accepted = old / "accepted" / (k + ".zip")
        data = accepted.read_bytes()
        accepted.unlink()
        accepted.write_bytes(data)
        ok, why = self.recheck(old, index[k], by_key[k])
        self.assertFalse(ok)
        self.assertIn("not the accepted one", why[1])

    def test_a_receipt_named_for_another_task_is_refused(self):
        old, index, by_key, k = self.stowed()
        other = next(x for x in sorted(index) if x != k)
        ok, why = self.recheck(old, index[other], by_key[k])
        self.assertFalse(ok)
        self.assertIn("another task", why[1])

    def test_a_receipt_from_another_machine_is_refused_even_if_verify_passes(self):
        old, index, by_key, k = self.stowed()
        with patch.object(job, "verify", return_value=dict(arch="x86_64")):
            ok, why = self.recheck(old, index[k], by_key[k])
        self.assertFalse(ok)
        self.assertIn("architecture", why[1])

    def test_an_unsafe_path_is_refused(self):
        old, index, by_key, k = self.stowed()
        for where in (["../wave-0000", "a"], ["wave-0000", "../a"]):
            with self.subTest(where):
                self.assertFalse(self.recheck(old, where, by_key[k])[0])

    def test_credit_checks_the_verifier_before_judging_any_receipt(self):
        self.stopped_after(3)
        second = self.enqueue()
        self.verified.clear()
        with patch.object(job, "preflight", side_effect=job.VerifierUnreachable("down")):
            self.assertRaises(job.VerifierUnreachable, self.consume)
        self.assertEqual(self.verified, [])
        self.assertFalse((self.folder(second) / "credit").exists())

    def test_a_conflicting_receipt_in_the_new_folder_stops_the_credit(self):
        self.stopped_after(3)
        second = self.enqueue()
        root = self.folder(second)
        (root / "accepted").mkdir(parents=True)
        for t in self.spec["tasks"]:
            (root / "accepted" / (job.key(t["id"]) + ".zip")).write_bytes(b"other")
        item = spool.get(second)
        self.assertRaises(stow.CarriedConflict, stow.credit, item, root)

    def test_two_stopped_requests_credit_each_task_once_from_the_oldest(self):
        first = self.stopped_after(3)
        second = self.enqueue()
        with patch.object(stow, "credit", return_value=True):   # runs its own waves, carries nothing
            for _ in range(3):
                self.consume()
        stow.request_stop(second)
        self.consume()
        self.assertEqual(len(json.loads((self.folder(second) / "stowed").read_bytes())["tasks"]), 6)
        third = self.enqueue()
        self.assertEqual(self.drive(third)["status"], "completed")
        self.assertEqual(spool.report(third)["result"]["carried_from"], [first])

    def test_stow_is_a_pin_input(self):
        self.assertIn("stow.py", job.CODE)


class Soaks(Resume):
    def soak_file(self, **extra):
        entry = dict(workload=NAME, manifest=job.REGISTRY[NAME], priority=1, stop="until-removed", issue=1, **extra)
        (self.root / "soaks.json").write_text(json.dumps({"soaks": [entry]}))

    def test_soak_passes_never_carry(self):
        primary = self.enqueue()
        self.assertEqual(self.drive(primary)["status"], "completed")
        self.soak_file()
        self.consume()                           # starts soak pass 1 and runs its smoke
        soak1 = next(k for k in spool.ids() if spool.get(k).get("soak"))
        for _ in range(2):
            self.consume()
        self.consume("policy-2")                 # build changed: the pass fails, the entry is not halted
        self.assertEqual(spool.get(soak1)["failure"], "reviewed build changed")
        self.assertEqual(spool.get(soak1)["stowed"], 0)      # a soak pass is not stowed
        self.consume("policy-2")
        soak2 = [k for k in spool.ids() if spool.get(k).get("soak")][-1]
        self.assertNotEqual(soak1, soak2)
        self.assertEqual(self.drive(soak2, policy="policy-2")["status"], "completed")
        self.assertEqual(sorted(self.tasks_of(soak2)), sorted(self.ids()))   # a full fresh repeat
        self.assertFalse((self.folder(soak2) / "carried").exists())
        self.assertEqual(json.loads((spool.path(soak2) / "result").read_bytes())["carried"], 0)

    def test_a_primary_never_credits_from_a_soak_pass(self):
        primary = self.enqueue()
        self.drive(primary)
        self.soak_file()
        for _ in range(3):
            self.consume()
        soak = next(k for k in spool.ids() if spool.get(k).get("soak"))
        self.consume("policy-2")
        self.assertEqual(spool.get(soak)["status"], "interrupted")
        (self.root / "soaks.json").unlink()
        second = spool.enqueue("policy-2", workload=NAME)["id"]
        self.assertEqual(self.drive(second, policy="policy-2")["status"], "completed")
        self.assertEqual(spool.report(second)["result"]["carried"], 0)

    def test_a_resumed_primary_satisfies_the_soak_primary_link(self):
        first = self.stopped_after(3)
        second = self.enqueue()
        self.assertEqual(self.drive(second)["status"], "completed")
        self.assertEqual(spool.report(second)["result"]["carried_from"], [first])
        entry = dict(workload=NAME, manifest=job.REGISTRY[NAME], priority=1, stop="until-removed",
                     issue=1, primary=second)
        fields, reason = spool.soak_decision("policy", entry, [spool.get(k) for k in spool.ids()])
        self.assertIsNone(reason)
        self.assertEqual(fields["primary"], second)


class Index(Resume):
    def test_index_lists_only_receipts_the_folder_produced(self):
        first = self.stopped_after(3)
        second = self.enqueue()
        self.consume()
        stow.request_stop(second)
        self.consume()
        own = json.loads((self.folder(second) / "stowed").read_bytes())["tasks"]
        self.assertEqual(list(own), [job.key(self.smoke)])          # carried-in receipts are not its own
        self.assertEqual(len(json.loads((self.folder(first) / "stowed").read_bytes())["tasks"]), 6)
        third = self.enqueue()
        self.assertEqual(self.drive(third)["status"], "completed")
        self.assertEqual(spool.report(third)["result"]["carried_from"], [first])

    def test_stowing_never_masks_the_verdict(self):
        key = self.enqueue()
        self.consume()
        with patch.object(stow, "stow", side_effect=OSError("disk")):
            stow.request_stop(key)
            self.consume()
        item = spool.get(key)
        self.assertEqual((item["failure"], item["stowed"]), ("operator stop", "OSError"))

    def test_eligible_failures(self):
        self.assertEqual(stow.REFUSED, {"InvalidEvidence", "Unplaceable"})
        base = dict(id="b", runner="general", workload=NAME, status="failed")
        for failure in ("operator stop", "reviewed build changed", "controller restart limit", "VerifierUnreachable",
                        "TimeoutExpired", "RuntimeError", "ValueError", "CalledProcessError", "OSError"):
            with self.subTest(failure):
                self.assertTrue(stow.eligible(dict(base, failure=failure), "a", NAME))
        for change in (dict(failure="InvalidEvidence"), dict(failure=None), dict(soak=True, failure="operator stop"),
                       dict(status="completed", failure=None), dict(workload="x/y", failure="operator stop"),
                       dict(runner=None, failure="operator stop"), dict(id="a", failure="operator stop"),
                       dict(status="running", failure="operator stop")):
            with self.subTest(change):
                self.assertFalse(stow.eligible(dict(base, **change), "a", NAME))

    def test_attempts_are_bounded(self):
        for value, expected in ((1, [1]), (3, [1, 2, 3]), (99, [1, 2, 3]), (0, []), (-2, []), ("x", []),
                                (None, []), (2.0, [])):
            with self.subTest(value):
                self.assertEqual(list(stow.attempts(dict(attempts=value))), expected)


class Worker(Resume):
    """F1: a receipt is credited only to a request whose worker code produced it."""

    def changed(self, filename):
        new = Path(tempfile.mkdtemp(dir=self.root))
        for name in job.CODE:
            shutil.copy(job.HERE / name, new / name)
        (new / filename).write_bytes((new / filename).read_bytes() + b"\n# changed\n")
        return patch.object(job, "HERE", new)

    def test_worker_digest_covers_the_worker_files_only(self):
        self.assertEqual(set(job.WORKER), {"general.yml", "general_worker.py", "power_window.py", "worker_health.py"})
        self.assertTrue(set(job.WORKER) <= set(job.CODE))
        base = job.worker_digest()
        for name in job.WORKER:
            with self.subTest(name), self.changed(name):
                self.assertNotEqual(job.worker_digest(), base)
        for name in ("spool.py", "stow.py", "manage.py", "general_job.py"):
            with self.subTest(name), self.changed(name):
                self.assertEqual(job.worker_digest(), base)

    def test_a_controller_only_change_still_resumes(self):
        first = self.enqueue()
        for _ in range(3):
            self.consume()
        with self.changed("spool.py"):
            self.consume()
            self.assertEqual(spool.get(first)["failure"], "reviewed build changed")
            second = self.enqueue()
            self.assertEqual(self.drive(second)["status"], "completed")
            self.assertEqual(spool.report(second)["result"]["carried"], 5)

    def test_an_origin_without_a_worker_digest_is_not_credited(self):
        first = self.stopped_after(3)
        context = self.folder(first) / "context"
        data = json.loads(context.read_bytes())
        self.assertEqual(data["worker"], job.worker_digest())
        del data["worker"]
        context.write_text(json.dumps(data))
        second = self.enqueue()
        self.assertEqual(self.drive(second)["status"], "completed")
        self.assertEqual(spool.report(second)["result"]["carried"], 0)

    def test_tolerance_comes_from_todays_marks_not_the_origin_plan(self):
        first = self.stopped_after(3)
        old = self.folder(first)
        index = json.loads((old / "stowed").read_bytes())["tasks"]
        by_key = {job.key(t["id"]): t for t in self.spec["tasks"]}
        k = next(x for x in sorted(index) if by_key[x]["id"] != self.smoke)
        wave, board = index[k]
        plan = json.loads((old / wave / "plan").read_bytes())
        plan["assignments"][board]["tolerate_power"] = True     # the origin tolerated it; today nobody does
        (old / wave / "plan").write_text(json.dumps(plan))
        args = (old, index[k], by_key[k], job.load(self.raw), job.bundle_path(NAME, self.spec), "aarch64")
        with patch.object(job, "power_ok", return_value=False), patch.object(job, "power_tolerable", return_value=True):
            self.assertFalse(stow.recheck(*args)[0])
            self.assertEqual(stow.recheck(*args, tolerated=frozenset({board}))[0], True)

    def test_the_manager_passes_todays_tolerance_marks_to_credit(self):
        self.stopped_after(3)
        second = self.enqueue()
        boards = frozenset(self.state)
        with patch.object(spool.tolerance, "marked", return_value=boards), \
                patch.object(spool.tolerance, "note"), \
                patch.object(job, "power_ok", return_value=False), \
                patch.object(job, "power_tolerable", return_value=True):
            self.consume()                       # credit under tolerance, then the fresh smoke
        carried = json.loads((self.folder(second) / "carried").read_bytes())["tasks"]
        self.assertEqual(len(carried), 5)

    def test_a_stray_stop_marker_on_another_runner_is_removed(self):
        synthetic = f"{1:019d}-000000000000"
        spool.path(synthetic).mkdir(parents=True)
        spool.save(dict(id=synthetic, status="queued", created=0, build="x", attempts=0, workload=spool.SYNTHETIC))
        (spool.path(synthetic) / "stop").write_text("{}")
        with patch("sys.stdout"):
            spool.apply_stops()
        self.assertEqual(spool.get(synthetic)["status"], "queued")
        self.assertFalse((spool.path(synthetic) / "stop").exists())


class Review(Resume):
    """Tyr's adversarial review tests (local/review-stow/test_review_stow.py), ported."""

    def test_F1_worker_code_change_must_not_credit_receipts_the_old_worker_produced(self):
        first = self.enqueue()
        for _ in range(3):
            self.consume()
        new = Path(tempfile.mkdtemp(dir=self.root))
        for name in job.CODE:
            shutil.copy(job.HERE / name, new / name)
        (new / "general_worker.py").write_bytes((new / "general_worker.py").read_bytes() + b"\n# fixed sampling\n")
        with patch.object(job, "HERE", new):
            self.consume()
            self.assertEqual(spool.get(first)["failure"], "reviewed build changed")
            second = self.enqueue()
            result = self.drive(second)
            self.assertEqual(result["status"], "completed", result)
            summary = spool.report(second)["result"]
        self.assertEqual(summary["carried"], 0, "receipts from the previous worker code were credited")

    def test_F2_a_play_timeout_or_ansible_fault_loses_every_earlier_receipt(self):
        import manage
        first = self.enqueue()
        for _ in range(3):
            self.consume()
        with patch.object(manage, "play", side_effect=subprocess.TimeoutExpired("ansible", 4500)):
            with self.assertRaises(subprocess.TimeoutExpired):
                self.consume()
        self.assertEqual(spool.get(first)["failure"], "TimeoutExpired")
        second = self.enqueue()
        result = self.drive(second)
        self.assertEqual(result["status"], "completed", result)
        self.assertGreater(spool.report(second)["result"]["carried"], 0)

    def test_F3_a_malformed_neighbour_wedges_every_new_primary(self):
        first = self.stopped_after(3)
        plan = next(self.folder(first).glob("wave-*/plan"))
        plan.write_text(json.dumps(dict(assignments=[])))
        second = self.enqueue()
        with patch("sys.stderr"):
            result = self.drive(second)
        self.assertEqual(result["status"], "completed", result)

    def test_F3b_a_non_numeric_attempts_wedges_every_new_primary(self):
        first = self.stopped_after(3)
        item = spool.get(first)
        item["attempts"] = "x"
        spool.save(item)
        second = self.enqueue()
        result = self.drive(second)
        self.assertEqual(result["status"], "completed", result)

    def test_F4_the_receipt_linked_is_the_receipt_verified(self):
        first = self.stopped_after(3)
        second = self.enqueue()
        real, done = job.verify, []

        def swapping(file, spec_row, spec, bundle):
            out = real(file, spec_row, spec, bundle)
            accepted = self.folder(first) / "accepted" / (spec_row["key"] + ".zip")
            if not done and accepted.exists():
                done.append(spec_row["key"])
                bad = accepted.with_suffix(".evil")
                shutil.copyfile(accepted, bad)
                rewrite(bad, rss_kib=10**9)
                os.replace(bad, accepted)
            return out

        with patch.object(job, "verify", swapping):
            result = self.drive(second)
        self.assertEqual(result["status"], "completed", result)
        with zipfile.ZipFile(self.folder(second) / "accepted" / (done[0] + ".zip")) as z:
            rss = json.loads(z.read("metrics.json"))["rss_kib"]
        self.assertLess(rss, 10**9, "an unverified, over-limit receipt was credited")


if __name__ == "__main__":
    unittest.main()

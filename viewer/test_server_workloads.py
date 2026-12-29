"""The Workloads tab (/api/workloads): the union of every source, each disposition rule, the poke rule,
the endpoint's shape, /api/status left byte-identical and the build's cost at 200 workloads.

Scratch pool and scratch workloads/ only. Nothing here touches the live controller."""
import hashlib
import http.client
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import zipfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "provision"))
import public_feed as feed  # noqa: E402
import server  # noqa: E402
import workload_sources as sources  # noqa: E402
import workload_view as view  # noqa: E402
import workload_ledger as ledger  # noqa: E402
import general_job  # noqa: E402

NOW = 1797900000
POWER = view.x86_power        # Scratch replaces it
DAY = 86400
STATUS_KEYS = ["fleet", "general", "generated_at", "job", "queue", "recent", "soak_queue", "stale",
               "throughput", "version", "waves", "x86", "yielded"]
ROW_KEYS = ["blocker", "bundle", "checks", "disposition", "ended", "issue", "kind", "lanes", "last_finished", "latest",
            "notes", "owner", "pin", "poke", "poke_reason", "pr", "primary", "prs", "pull", "reason", "retired", "sent_back", "since",
            "soaks", "stage", "state", "submitted", "submitted_from", "submitter", "workload"]


def put(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value))


def job_yaml(name, arch="arm64", bundle="b" * 64, loopback=False):
    project, job = name.split("/")
    text = ("schema_version: 2\nproject: %s\njob_name: %s\nbundle:\n  sha256: %s\nbuild:\n  architecture: %s\n"
            "  binaries:\n    bin/x: %s\ntarget:\n  architecture: %s\n  os: test\ntasks:\n"
            "  - {id: smoke, group: g, seed: 1%s}\n" % (project, job, bundle, arch, "c" * 64, arch,
                                                       ", network: loopback" if loopback else ""))
    return text.encode()


class Scratch(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.pool = self.root / "pool"
        (self.pool / "enrolled").mkdir(parents=True)
        self.registry = {}
        self.hosts = None   # x86 host -> set of bundle digests; None: no x86 evidence
        self.power = (None, None)       # x86_power()
        self.count = 0
        for target, attribute, value in (
                (server.spool, "POOL", self.pool), (general_job, "WORKLOADS", self.root / "workloads"),
                (general_job, "REGISTRY", self.registry), (general_job, "STORE", self.pool / "workloads" / "general"),
                (ledger, "POOL", self.pool)):
            patcher = patch.object(target, attribute, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        for patcher in (patch.object(server.manage, "state", return_value={}),
                        patch.object(view, "x86_hosts_staged", side_effect=lambda: self.hosts),
                        patch.object(view, "x86_power", side_effect=lambda: self.power),
                        patch.object(view, "list_sessions", return_value="no claude CLI in tests")):
            patcher.start()
            self.addCleanup(patcher.stop)
        for cache in (view._facts, view._shown, view._digests, view._pending):
            cache.clear()
        sources.forget()
        self.addCleanup(sources.forget)
        view._live.update(checked=None, names=None, reason="not checked yet", running=False)
        server._link_cache.clear()

    # ---- fixtures ----
    def workload(self, name, register=True, arch="arm64", stage=True, loopback=False, pin=None):
        raw = job_yaml(name, arch, loopback=loopback)
        folder = self.root / "workloads" / name
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "job.yaml").write_bytes(raw)
        sha = hashlib.sha256(raw).hexdigest()
        if register:
            self.registry[name] = pin or sha
        if stage:
            store = self.pool / "workloads" / "general" / name
            store.mkdir(parents=True, exist_ok=True)
            (store / ("b" * 64 + ".zip")).write_bytes(b"zip")
        return sha

    def request(self, workload, status="completed", soak=False, manifest=None, general=True, **more):
        self.count += 1
        key = "%019d-%012x" % (NOW * 10**9 - 10**12 + self.count, self.count)
        record = dict(id=key, workload=workload, attempts=1, status=status, created=NOW - 3 * DAY + self.count,
                      started=NOW - 3 * DAY + 10 * self.count, build="x")
        if general:
            record.update(runner="general", lane="x86_64" if workload.endswith("-x86") else "arm64")
        if status in ("completed", "failed", "interrupted"):
            record["finished"] = NOW - 2 * DAY + self.count
        if manifest:
            record["manifest"] = manifest
        if soak:
            record.update(soak=True, nomination=more.pop("nomination", "n" * 24), soak_pass=1)
        record.update(more)
        put(self.pool / "requests" / key / "job", record)
        if status == "completed":
            put(self.pool / "requests" / key / "result", dict(workload=workload, tasks=4, accepted=4, missing=0))
        (self.pool / "jobs" / (key + "-1") / "accepted").mkdir(parents=True, exist_ok=True)
        return key

    def note(self, name, now=NOW - 3600, **fields):
        ledger.note(name, fields, pool=self.pool, now=now)

    def build(self):
        return view.snapshot(server, now=NOW, background=False)

    def rows(self):
        return {row["workload"]: row for row in self.build()["rows"]}

    def row(self, name):
        return self.rows()[name]


class Union(Scratch):
    def test_every_source_is_listed_once(self):
        self.workload("p/registered")                                  # registry and workloads/
        self.workload("p/folder-only", register=False)                 # workloads/ only
        self.request("p/registered")                                   # the spool repeats a registered name
        self.request("p/spool-only", status="failed")                  # the spool only
        put(self.pool / "soaks.json", dict(soaks=[dict(workload="p/soak-only", manifest="m" * 64, priority=1,
                                                       stop="until-removed"),
                                                  dict(workload="p/registered", manifest="m" * 64, priority=2,
                                                       stop="until-removed")]))
        self.note("p/ledger-only", owner_agent="a", pr=40)
        names = [row["workload"] for row in self.build()["rows"]]
        self.assertEqual(len(names), len(set(names)))
        expected = {"p/registered", "p/folder-only", "p/spool-only", "p/soak-only", "p/ledger-only",
                    server.spool.SYNTHETIC, server.spool.kg7hf.WORKLOAD, server.spool.matrix_job.WORKLOAD}
        self.assertEqual(set(names), expected)
        self.assertEqual(len(self.row("p/registered")["soaks"]), 1)

    def test_a_special_kind_with_a_folder_is_one_row_of_its_kind(self):
        folder = self.root / "workloads" / server.spool.kg7hf.WORKLOAD
        folder.mkdir(parents=True)
        (folder / "job.yaml").write_bytes(b"name: issue 5\n")
        self.request(server.spool.kg7hf.WORKLOAD, general=False)
        rows = [r for r in self.build()["rows"] if r["workload"] == server.spool.kg7hf.WORKLOAD]
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["kind"], rows[0]["issue"], rows[0]["disposition"]), ("issue-5", 5, "completed"))

    def test_template_and_reviews_folders_are_not_workloads(self):
        for name in ("_template/job", "reviews/job"):
            (self.root / "workloads" / name).mkdir(parents=True)
            (self.root / "workloads" / name / "job.yaml").write_bytes(b"x")
        names = {row["workload"] for row in self.build()["rows"]}
        self.assertFalse({"_template/job", "reviews/job"} & names)


class Dispositions(Scratch):
    def test_running_and_queued_follow_the_latest_primary(self):
        self.workload("p/run")
        self.request("p/run", status="failed", failure="InvalidEvidence")
        self.request("p/run", status="running")
        self.workload("p/wait")
        self.request("p/wait", status="queued")
        rows = self.rows()
        self.assertEqual(rows["p/run"]["disposition"], "running")
        self.assertEqual(rows["p/wait"]["disposition"], "queued")

    def test_completed_names_the_soak(self):
        pin = self.workload("p/done")
        self.request("p/done", manifest=pin)
        entry = dict(workload="p/done", manifest=pin, priority=3, stop="until-removed")
        put(self.pool / "soaks.json", dict(soaks=[entry]))
        self.request("p/done", status="running", soak=True, nomination=server.spool.nomination(entry))
        row = self.row("p/done")
        self.assertEqual(row["disposition"], "completed")
        self.assertIn("soak pass running", row["reason"])
        self.assertEqual(row["latest"]["status"], "running")
        self.assertTrue(row["latest"]["soak"])
        self.assertEqual(row["soaks"][0]["priority"], 3)
        self.assertTrue(row["soaks"][0]["running"])

    def test_completed_and_idle(self):
        self.workload("p/idle")
        self.request("p/idle")
        row = self.row("p/idle")
        self.assertEqual(row["disposition"], "completed")
        self.assertIn("no soak nominated", row["reason"])
        self.assertEqual(row["last_finished"]["status"], "completed")
        self.assertEqual((row["latest"]["completed"], row["latest"]["total"]), (4, 4))

    def test_failed_under_the_current_pin_awaits_a_fix(self):
        pin = self.workload("p/broken")
        self.request("p/broken", status="failed", failure="InvalidEvidence", manifest=pin)
        row = self.row("p/broken")
        self.assertEqual(row["disposition"], "failed-awaiting-fix")
        self.assertIn("InvalidEvidence", row["reason"])
        self.assertEqual(row["since"], NOW - 2 * DAY + 1)

    def test_a_new_pin_after_a_failure_is_not_submitted(self):
        self.workload("p/repinned")
        self.request("p/repinned", status="failed", failure="InvalidEvidence", manifest="0" * 64)
        row = self.row("p/repinned")
        self.assertEqual(row["disposition"], "not-submitted")
        self.assertIn("re-pinned", row["reason"])

    def test_an_operator_blocker_note_blocks(self):
        self.workload("p/noted")
        self.note("p/noted", blocker="bundle staging on busy hosts", blocker_date="2026-12-21")
        row = self.row("p/noted")
        self.assertEqual((row["disposition"], row["reason"]), ("blocked", "bundle staging on busy hosts"))
        self.assertEqual(row["blocker"], dict(text="bundle staging on busy hosts", date="2026-12-21"))

    def test_a_note_does_not_hide_a_running_primary(self):
        self.workload("p/busy")
        self.request("p/busy", status="running")
        self.note("p/busy", blocker="old note")
        self.assertEqual(self.row("p/busy")["disposition"], "running")

    def test_an_interrupted_primary_that_nothing_requeued_is_blocked(self):
        pin = self.workload("p/stopped")
        self.request("p/stopped", status="interrupted", failure="ValueError", manifest=pin)
        put(self.pool / "soaks.json", dict(soaks=[dict(workload="p/stopped", manifest=pin, priority=1,
                                                       stop="until-removed")]))
        row = self.row("p/stopped")
        self.assertEqual(row["disposition"], "blocked")
        self.assertIn("interrupted: ValueError", row["reason"])
        self.assertIn("awaiting a completed primary", row["reason"])

    def test_detected_bundle_not_staged_on_the_controller(self):
        self.workload("p/unstaged", stage=False)
        row = self.row("p/unstaged")
        self.assertEqual((row["disposition"], row["reason"]), ("blocked", "bundle not staged on the controller"))
        self.assertFalse(row["bundle"]["staged"])

    def test_detected_bundle_not_staged_on_any_x86_host(self):
        self.workload("p/far-x86", arch="x86_64")
        self.hosts = {"x86-munin": {"other"}, "x86-gangleri": set()}
        with patch.object(view, "bundle_digest", return_value=("d" * 64, False)):
            row = self.row("p/far-x86")
        self.assertEqual((row["disposition"], row["reason"]), ("blocked", "bundle not staged on any x86 host"))
        self.assertEqual(row["bundle"]["hosts"], {"munin": False, "gangleri": False})
        self.hosts["x86-munin"].add("d" * 64)
        with patch.object(view, "bundle_digest", return_value=("d" * 64, False)):
            row = self.row("p/far-x86")
        self.assertEqual(row["disposition"], "not-submitted")
        self.assertEqual(row["bundle"]["hosts"], {"munin": True, "gangleri": False})

    def test_detected_arm64_loopback(self):
        self.workload("p/pi-loop", loopback=True)
        row = self.row("p/pi-loop")
        self.assertEqual((row["disposition"], row["reason"]), ("blocked", "arm64 needs network: loopback"))

    def test_detected_pin_mismatch(self):
        self.workload("p/drift", pin="e" * 64)
        row = self.row("p/drift")
        self.assertEqual((row["disposition"], row["reason"]), ("blocked", "job.yaml differs from its registered pin"))
        self.assertFalse(row["pin"]["matches"])

    def test_registered_and_never_enqueued_is_not_submitted(self):
        pin = self.workload("p/fresh")
        row = self.row("p/fresh")
        self.assertEqual((row["disposition"], row["reason"]), ("not-submitted", "registered, never enqueued"))
        self.assertEqual(row["pin"], dict(registered=True, short=pin[:12], file_short=pin[:12], matches=True))
        self.assertIsNone(row["latest"])

    def test_unregistered_folder_or_ledger_pr_is_under_review(self):
        self.workload("p/review", register=False)
        self.note("p/elsewhere", pr=32)
        rows = self.rows()
        self.assertEqual(rows["p/review"]["disposition"], "under-review")
        self.assertEqual(rows["p/elsewhere"]["disposition"], "under-review")
        self.assertEqual(rows["p/elsewhere"]["pr"], 32)

    def test_retired_by_note_or_by_leaving_the_registry(self):
        self.workload("p/old")
        self.note("p/old", retired="superseded by p/new", retired_date="2026-12-01")
        self.request("p/gone", status="completed")
        rows = self.rows()
        self.assertEqual((rows["p/old"]["disposition"], rows["p/old"]["reason"]), ("retired", "superseded by p/new"))
        self.assertEqual(rows["p/gone"]["disposition"], "retired")
        self.assertEqual(rows["p/gone"]["reason"], "no longer in the registry")

    def test_the_seed_rows(self):
        """Tyr's 2026-12-22 picture, as fixtures."""
        full = self.workload("mars-suite/modem-110-full-x86", arch="x86_64")
        self.request("mars-suite/modem-110-full-x86", status="failed", failure="InvalidEvidence", manifest=full)
        self.workload("mars-suite/m110a-study-ref-x86", arch="x86_64")
        self.workload("mars-suite/m110a-study-arm64", register=False)
        kg = self.workload("mars-suite/kg7hf-110a-x86", arch="x86_64")
        self.request("mars-suite/kg7hf-110a-x86", manifest=kg)
        self.workload("marscom-modem/wid0-integrity-arm64")
        self.note("mars-suite/modem-110-full-x86", owner_agent="tyr-lead-ale-public-orchestrator-1220-2203",
                  owner_host="Saga", owner_kind="claude", notes="2400L rows hit bad_alloc; re-pin pending")
        self.note("mars-suite/m110a-study-ref-x86", owner_agent="Codex", owner_host="Munin", owner_kind="codex",
                  blocker="bundle staging on busy hosts")
        self.note("mars-suite/m110a-study-arm64", owner_agent="Codex", owner_host="Munin", owner_kind="codex",
                  blocker="Pi loopback class", pr=32)
        rows = self.rows()
        self.assertEqual(rows["mars-suite/modem-110-full-x86"]["disposition"], "failed-awaiting-fix")
        self.assertEqual(rows["mars-suite/modem-110-full-x86"]["owner"]["text"],
                         "tyr-lead-ale-public-orchestrator-1220-2203@Saga")
        self.assertEqual(rows["mars-suite/m110a-study-ref-x86"]["disposition"], "blocked")
        self.assertEqual(rows["mars-suite/m110a-study-arm64"]["disposition"], "blocked")
        self.assertEqual(rows["mars-suite/kg7hf-110a-x86"]["disposition"], "completed")
        self.assertEqual(rows["marscom-modem/wid0-integrity-arm64"]["disposition"], "not-submitted")


A, B, C = "a" * 40, "b" * 40, "c" * 40


class Submissions(Scratch):
    """Pull requests on the submission path, who submitted, when, and what a reader sees first."""
    def setUp(self):
        super().setUp()
        self.entries, self.state, self.tickets, self.queue = {}, dict(open=[], open_at=NOW - 60), {}, dict(held=None)

    def pr(self, number, head=A, phase="new", jobs=("p/new",), since=NOW - 600, **more):
        entry = dict(pr=number, head=head, phase=phase, since=since, said=[], reviewing=False, checked=True, faults=0, again=0,
                     next_try=0, merge=None, faulty=None, served=since + 60, outbox=[])
        if jobs is not None:
            entry["jobs"] = list(jobs)
        entry.update(more)
        self.entries["%d@%s" % (number, head)] = entry
        if phase in ("seen", "new", "approved", "qualified", "refused", "failed"):
            self.state["open"] = sorted({*self.state["open"], number})

    def ticket(self, name, number, status="new", **more):
        self.tickets["%s@%d" % (name, number)] = dict(dict(workload=name, pr=number, head=None, status=status, request=None, said=[]), **more)

    def build(self, now=NOW):
        put(self.pool / "submissions" / "state.json", dict(self.state, entries=self.entries, reviews=[], last_run=None))
        put(self.pool / "autoqueue" / "state.json", dict(self.queue, tickets=self.tickets))
        return view.snapshot(server, now=now, background=False)

    def only(self, name="p/new"):
        rows = [r for r in self.build()["rows"] if r["workload"] == name]
        self.assertEqual(len(rows), 1, rows)
        return rows[0]

    def says(self, stage, state, name="p/new"):
        row = self.only(name)
        self.assertEqual((row["stage"], row["state"]), (stage, state))
        return row

    def test_a_pull_request_in_review_has_a_row(self):
        self.pr(101, reviewing=True, created=NOW - 900)
        row = self.says("review", "Being reviewed now")
        self.assertEqual((row["kind"], row["pull"], row["prs"], row["submitted"], row["submitted_from"], row["disposition"], row["poke"]),
                         ("submission", 101, [101], NOW - 900, "opened", "under-review", False))
        self.assertEqual(sorted(row), ROW_KEYS)
        self.assertEqual(self.build()["stages"], dict(review=1, queued=0, running=0, finished=0, look=3))    # the special kinds

    def test_each_wait_in_plain_words(self):
        frees = NOW // 600 * 600 + 7200
        clock = view.clock(frees, NOW).replace("today", "at")
        self.pr(7, jobs=["p/other"], head=B, reviewing=True)
        for more, state in ((dict(), "Waiting: another review is running"),
                            (dict(phase="seen", checked=False), "Just arrived, checked in a few minutes"),
                            (dict(next_try=NOW + 200, said=["WAITING:pins"], checked=False), "Waiting for its build on GitHub"),
                            (dict(next_try=NOW + 200, said=["WAITING:conflict"]),
                             "Waiting: it conflicts with main, the submitter has to merge main"),
                            (dict(faults=3), "Waiting: a fault of GitHub or the controller, tried again by itself"),
                            (dict(phase="approved"), None)):
            self.pr(101, **more)
            if state:
                self.says("review", state)
        self.says("queued", "Approved, last checks are running")
        del self.entries["7@" + B]
        for more, state in ((dict(said=["RECEIVED:", "WAITING:another"]), "Checked, its review starts in a few minutes"),
                            (dict(checked=False), "Received, being checked"),
                            (dict(said=["WAITING:cap:1", "WAITING:cap:%d" % (frees // 600), "WAITING:another"]),
                             "Waiting: the daily review limit frees " + clock),
                            (dict(said=["WAITING:cap:%d" % (NOW // 600 - 5)]), "Checked, its review starts in a few minutes")):
            self.pr(101, **more)
            self.says("review", state)
        (self.pool / "submissions" / "hold").touch()
        self.says("review", "Waiting: the operator has paused reviews")

    def test_only_the_newest_head_counts_and_the_first_one_dates_it(self):
        self.pr(101, A, "refused", since=NOW - 7200, why="old")
        self.pr(101, B, "new", since=NOW - 600)
        self.pr(101, C, "gone", since=NOW - 60)
        row = self.says("review", "Checked, its review starts in a few minutes")
        self.assertEqual((row["submitted"], row["submitted_from"]), (NOW - 7200, "first seen"))

    def test_sent_back_shows_only_while_it_is_known_to_be_open(self):
        self.pr(101, phase="refused", why="task.py writes <img onerror=x> the home\n")
        row = self.says("look", "Sent back: task.py writes <img onerror=x> the home")
        self.assertTrue(row["sent_back"])
        self.state["open"] = []
        self.assertNotIn("p/new", self.rows())
        del self.state["open"]                  # an entry from before the list was kept: nobody knows
        self.assertNotIn("p/new", self.rows())

    def test_a_long_reason_is_short_in_the_row_and_whole_in_the_details(self):
        self.pr(101, phase="failed", why="x " * 140)
        row = self.only()
        self.assertLessEqual(len(row["state"]), 140)
        self.assertGreater(len(row["reason"]), 250)

    def test_an_entry_without_names_uses_the_verdict_then_the_number(self):
        self.pr(101, phase="refused", jobs=None)
        put(self.pool / "submissions" / "verdicts" / ("101-%s.json" % A),
            dict(pr=101, head=A, verdict="refuse", reasons=["It sleeps."], jobs={"p/new": {}, "../x": {}}))
        self.says("look", "Sent back: It sleeps.")
        self.pr(102, B, jobs=None)
        row = self.only("PR 102")
        self.assertEqual((row["submitter"]["name"], row["pull"], row["stage"]), (None, 102, "review"))

    def test_merged_without_a_ticket(self):
        self.pr(101, phase="done", merge=B, since=NOW - 9000, served=NOW - 300)
        self.says("queued", "Approved, joins the queue in a few minutes")
        self.pr(101, phase="done", merge=B, since=NOW - 9000, served=NOW - 3700)
        self.says("look", "Merged but never queued")
        self.ticket("p/new", 101)               # a held checkout has the ticket and not the job
        self.queue["held"] = "the live checkout has local changes"
        self.says("look", "Merged but never queued: the controller waits for the cluster agent")
        self.pr(101, phase="refused", merge=B, why="main does not hold the reviewed files")
        self.state["open"] = []
        self.tickets.clear()
        self.says("look", "Merged but never queued: main does not hold the reviewed files")

    def test_the_workload_takes_over_without_a_second_row(self):
        self.workload("p/new")
        self.pr(101, phase="done", merge=B, since=NOW - 900, served=NOW - 700, created=NOW - 950)
        self.says("queued", "Approved, joins the queue in a few minutes")
        self.ticket("p/new", 101)
        row = self.says("queued", "Approved, joins the queue in a few minutes")
        self.assertEqual((row["kind"], row["pull"], row["submitted"], row["submitted_from"]), ("general", 101, NOW - 950, "opened"))
        self.ticket("p/new", 101, "refused", why="a pinned binary differs")
        self.says("look", "Not queued: a pinned binary differs")
        self.ticket("p/new", 101, "queued", request="1")
        self.request("p/new", status="queued")
        self.says("queued", "Queued")

    def test_a_folder_nobody_registered_does_not_wait_for_review(self):
        self.workload("p/new", register=False)
        self.says("look", "In the repository, but never registered")
        self.assertEqual(self.only()["disposition"], "under-review")
        self.pr(101, phase="gone", said=["CHANGES NEEDED:merged"])
        self.says("look", "Merged without a review, so it will not be queued")
        self.pr(101, phase="gone", jobs=None, said=["CHANGES NEEDED:merged"])     # merged before anybody looked
        with patch.object(sources, "history", return_value=({"p/new": {101: NOW - 100}}, {}, None)):
            self.says("look", "Merged without a review, so it will not be queued")
        self.pr(101, phase="refused", jobs=["p/new"], said=[], hand=B, why="a case failed")     # approved, merged by hand
        self.state["open"] = []
        self.says("look", "Merged but never queued: a case failed")

    def test_the_cap_cuts_no_row_for_a_pull_request(self):
        for n in range(4):
            self.workload("p/w%d" % n)
        self.pr(101)
        with patch.object(view, "ROWS", 3):
            data = self.build()
        rows = data["rows"]
        every = self.build()
        base = [r["workload"] for r in every["rows"] if r["kind"] != "submission"][:3]
        self.assertEqual([r["workload"] for r in rows if r["kind"] != "submission"], base)
        self.assertEqual([r["workload"] for r in rows if r["kind"] == "submission"], ["p/new"])
        self.assertEqual((data["rows_total"], data["counts"], data["stages"], data["poke"]),
                         (every["rows_total"], every["counts"], every["stages"], every["poke"]))
        self.assertEqual(data["rows_total"], len(every["rows"]))

    def test_a_second_pull_request_leaves_the_registered_job_its_own(self):
        self.workload("p/new")
        self.pr(101, phase="done", merge=B, since=NOW - 900, served=NOW - 700)
        for ticket in (False, True):
            if ticket:
                self.ticket("p/new", 101)
            for more, state in ((dict(phase="new"), "Checked, its review starts in a few minutes"),
                                (dict(phase="refused", why="No."), "Sent back: No.")):
                self.pr(102, C, **more)
                rows = {r["kind"]: r for r in self.build()["rows"] if r["workload"] == "p/new"}
                self.assertEqual((rows["general"]["pull"], rows["general"]["state"], rows["general"]["sent_back"]),
                                 (101, "Approved, joins the queue in a few minutes", False))
                self.assertEqual((rows["submission"]["pull"], rows["submission"]["state"]), (102, state))

    def test_a_newer_head_without_the_job_takes_the_refusal_away(self):
        self.pr(101, phase="refused", since=NOW - 900, why="No.")
        self.says("look", "Sent back: No.")
        self.pr(101, B, "ignored", jobs=[])
        self.assertNotIn("p/new", self.rows())

    def test_a_hold_is_named_for_a_merged_job_without_a_ticket(self):
        self.pr(101, phase="done", merge=B, since=NOW - 9000, served=NOW - 3700)
        for hold in (self.pool / "autoqueue" / "hold", self.pool / "submissions" / "hold"):
            hold.parent.mkdir(exist_ok=True)
            hold.touch()
            self.says("queued", "Approved, waiting: intake is on hold")
            hold.unlink()
        self.says("look", "Merged but never queued")

    def test_an_old_run_and_a_new_pull_request_are_two_rows(self):
        self.workload("p/new")
        self.request("p/new")
        self.pr(101)
        rows = [r for r in self.build()["rows"] if r["workload"] == "p/new"]
        self.assertEqual(sorted((r["stage"], r["kind"], r["pull"]) for r in rows),
                         [("finished", "general", None), ("review", "submission", 101)])

    def test_an_unregistered_folder_with_a_pull_request_is_one_row(self):
        self.workload("p/new", register=False)
        self.pr(101, phase="refused", why="No.")
        row = self.says("look", "Sent back: No.")
        self.assertEqual((row["kind"], row["pull"], row["sent_back"]), ("general", 101, True))

    def test_states_of_runs(self):
        pin = self.workload("p/stop")
        key = self.request("p/stop", status="interrupted", failure="operator stop", manifest=pin)
        put(self.pool / "jobs" / (key + "-1") / "progress", dict(total=2510))
        (self.pool / "jobs" / (key + "-1") / "accepted" / "1.zip").write_bytes(b"")
        self.says("look", "Stopped by the operator at 1 of 2,510", "p/stop")
        self.workload("p/done")
        self.request("p/done")
        row = self.says("finished", "Finished " + view.clock(NOW - 2 * DAY + 2, NOW), "p/done")
        self.assertEqual(row["ended"], NOW - 2 * DAY + 2)
        self.assertEqual((row["submitted"], row["submitted_from"]), (NOW - 3 * DAY + 2, "first request"))
        self.workload("p/fresh")
        self.says("look", "Registered, never queued", "p/fresh")
        self.workload("p/loop", loopback=True)
        self.says("look", "Cannot start: it needs local network access, which a Pi does not give", "p/loop")

    def test_times(self):
        self.assertEqual(view.clock(NOW, NOW), time.strftime("today %H:%M", time.gmtime(NOW)))
        self.assertRegex(view.clock(NOW - 5 * DAY, NOW), r"^\d+ Dec \d\d:\d\d$")
        self.assertRegex(view.clock(NOW - 400 * DAY, NOW), r"^\d+ Nov 2025 \d\d:\d\d$")

    def test_an_x86_run_without_hosts_is_not_running(self):
        self.workload("p/far-x86", arch="x86_64")
        self.request("p/far-x86", status="running")
        with patch.object(server, "activity", return_value=dict(state="waiting", tasks=0, completed=None, total=None)):
            self.assertEqual(self.only("p/far-x86")["stage"], "running")        # no evidence: nothing is claimed
            self.power = ("off", None)
            row = self.says("queued", "Waiting for the x86 cluster, which is off", "p/far-x86")
            self.assertEqual(row["disposition"], "running")
            self.power = ("held", None)
            self.says("queued", "Waiting: no x86 host is ready", "p/far-x86")
            self.power = ("ready", None)
            self.assertEqual(self.only("p/far-x86")["stage"], "running")
        with patch.object(server, "activity", return_value=None):              # its activity cannot be read
            self.assertEqual(self.only("p/far-x86")["stage"], "running")
            self.power = ("off", None)
            self.says("queued", "Waiting for the x86 cluster, which is off", "p/far-x86")
        self.power = ("off", None)
        with patch.object(server, "activity", return_value=dict(state="running", tasks=3, completed=None, total=None)):
            self.assertEqual(self.only("p/far-x86")["stage"], "running")        # a task is out

    def test_who_submitted(self):
        self.assertEqual(view.submitter("p/sindri-a", "tyr-b-1229", dict(owner_agent="x"))["name"], "Tyr")
        self.assertEqual(view.submitter("p/sindri-a", None, dict(owner_agent="codex-pr19")),
                         dict(name="Codex", detail="codex-pr19", source="ledger"))
        self.assertEqual(view.submitter("p/sindri-a", None, {})["source"], "job name")
        self.assertEqual(view.submitter("p/a", "Alex", {})["name"], "Alex")
        self.assertEqual(view.submitter("p/a", "tyrannus", {})["name"], "tyrannus")
        for name in ("p/a-sindri-b", "sindri-x/a", "p/tyre-a", "PR 7"):
            self.assertIsNone(view.submitter(name, None, {})["name"], name)
        self.workload("p/said")
        put(self.root / "workloads" / "p/said" / "submission.json", dict(run="x", submitted_by="ymir-pool"))
        self.assertEqual(self.only("p/said")["submitter"], dict(name="Ymir", detail="ymir-pool", source="declared"))
        put(self.root / "workloads" / "p/said" / "submission.json", dict(run="x", submitted_by="<b>x</b> or so"))
        self.assertIsNone(self.only("p/said")["submitter"]["name"])

    def test_git_gives_the_pull_requests_of_old_jobs_and_the_jobs_of_a_new_one(self):
        def git(*args):
            return subprocess.run(["git", "-C", str(self.root), "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false",
                                   *args], check=True, capture_output=True, text=True).stdout.strip()
        git("init", "-q", "-b", "main")
        git("commit", "-q", "--allow-empty", "-m", "base")
        for number, subject in ((5, "Merge pull request #5 from x/y"), (9, "Merge PR #9: again"), (12, "Merge branch z")):
            git("checkout", "-q", "-b", "b%d" % number)
            self.workload("p/old")
            (self.root / "workloads/p/old/job.yaml").write_bytes(job_yaml("p/old") + b"# %d\n" % number)
            git("add", "workloads")
            git("commit", "-q", "-m", "x")
            git("checkout", "-q", "main")
            git("merge", "-q", "--no-ff", "-m", subject, "b%d" % number)
        merged = int(git("show", "-s", "--format=%ct", "main~1"))
        git("checkout", "-q", "-b", "new")
        self.workload("p/new", register=False)
        put(self.root / "workloads/p/new/submission.json", dict(run="x", submitted_by="tyr"))
        git("add", "-f", "workloads")
        git("commit", "-q", "-m", "x")
        head = git("rev-parse", "HEAD")
        git("checkout", "-q", "main")
        self.pr(101, head, jobs=None)
        row = self.only("p/old")
        self.assertEqual((row["prs"], row["pull"], row["submitted"], row["submitted_from"]), ([9, 5], 9, merged, "merged"))
        self.assertEqual(self.only()["submitter"]["name"], "Tyr")
        self.note("p/old", pr=3)
        self.assertEqual((self.only("p/old")["prs"], self.only("p/old")["pull"]), ([9, 5, 3], 9))

    def test_a_damaged_source_leaves_the_page_and_says_so(self):
        self.workload("p/one")
        good = {r["workload"] for r in self.build()["rows"]}
        for folder, key in (("submissions", "submissions"), ("autoqueue", "tickets")):
            path = self.pool / folder / "state.json"

            def link():
                path.unlink()
                path.symlink_to(self.root / "elsewhere")
            for spoil in (path.unlink, lambda: path.write_text("{"), lambda: path.write_text("[]"), lambda: path.write_text("{}"),
                          lambda: path.write_text('{"entries": 3, "tickets": 3}'), lambda: path.write_text("[" * 100000),
                          lambda: path.write_text('{"entries": {"a": 1, "b": {"pr": "x"}}, "tickets": {"a": 1, "b": {"pr": 1, "workload": 2}}}'),
                          link):
                self.build()
                spoil()
                data = view.snapshot(server, now=NOW, background=False)
                self.assertEqual({r["workload"] for r in data["rows"]}, good)
                self.assertTrue(data["notices"][key])
                if path.is_symlink():
                    path.unlink()
            self.build()
            with patch.object(sources, "STATE_MAX", 5):
                self.assertIn("too large", view.snapshot(server, now=NOW, background=False)["notices"][key])
        self.power = (None, "the x86 hosts' state cannot be read (ValueError)")
        self.assertIn("x86", self.build()["notices"]["x86"])
        self.assertTrue(self.build()["notices"]["history"])            # the scratch folder is no repository
        self.state["open_at"] = NOW - 5 * 3600
        self.assertIn("5 h ago", self.build()["notices"]["submissions"])

    def test_the_x86_hosts_state(self):
        import x86
        for states, want in ((["ready", "offline"], "ready"), (["disabled", "offline"], "off"), (["disabled", "stale"], "held"), ([], "held")):
            with patch.object(x86, "state", return_value={n: (s, {}, {}, {}) for n, s in enumerate(states)}):
                self.assertEqual(POWER(), (want, None))
        with patch.object(x86, "state", side_effect=ValueError):
            self.assertIsNone(POWER()[0])

    def test_the_public_feed_sees_none_of_it(self):
        """feed7_view.py reads this body: what it takes is the same with pull requests, with damaged state and without either."""
        import feed7_view
        pin = self.workload("p/one")
        self.request("p/one", manifest=pin)
        taken = lambda: feed7_view.snapshot(server, NOW)["workloads"]
        view.snapshot(server, now=NOW, background=False)
        before = taken()
        self.assertEqual(before["total"], 1)
        self.pr(100, C, phase="done", jobs=["p/one"], since=NOW - 9 * DAY, merge=B)
        self.pr(101)
        self.pr(102, B, jobs=["p/one"], phase="refused", why="SECRET")
        self.assertEqual(self.build()["stages"]["review"], 1)
        self.assertEqual(taken(), before)
        (self.pool / "submissions" / "state.json").write_text("{")
        self.assertEqual(taken(), before)


class Poke(Scratch):
    def test_age_threshold(self):
        self.workload("p/old-block")
        self.note("p/old-block", blocker="waiting", blocker_date="2026-12-20")    # 2 d before NOW (2026-12-22)
        self.workload("p/new-block")
        ledger.note("p/new-block", dict(blocker="waiting", blocker_date=time.strftime("%Y-%m-%d", time.gmtime(NOW))),
                    pool=self.pool, now=NOW)
        rows = self.rows()
        self.assertTrue(rows["p/old-block"]["poke"])
        self.assertIn("blocked for", rows["p/old-block"]["poke_reason"])
        self.assertFalse(rows["p/new-block"]["poke"])
        self.assertLess(NOW - rows["p/new-block"]["since"], view.POKE_AFTER_S)

    def test_a_failure_older_than_a_day_is_poked_and_a_completed_row_never(self):
        pin = self.workload("p/f")
        self.request("p/f", status="failed", failure="InvalidEvidence", manifest=pin)
        self.workload("p/c")
        self.request("p/c")
        rows = self.rows()
        self.assertTrue(rows["p/f"]["poke"])
        self.assertFalse(rows["p/c"]["poke"])
        self.assertEqual(self.build()["rows"][0]["workload"], "p/f")   # poked rows sort first

    def test_owner_session_not_live(self):
        self.workload("p/ask", register=False)
        ledger.note("p/ask", dict(owner_agent="tyr-gone", owner_host=view.this_host(), owner_kind="claude"),
                    pool=self.pool, now=NOW)
        with patch.object(view, "list_sessions", return_value={"tyr-here": "busy"}):
            row = self.row("p/ask")
        self.assertIs(row["owner"]["live"], False)
        self.assertTrue(row["poke"])
        self.assertEqual(row["poke_reason"], "owner session not live")

    def test_a_live_owner_shows_its_state_and_is_not_poked(self):
        self.workload("p/live", register=False)
        ledger.note("p/live", dict(owner_agent="tyr-here", owner_host=view.this_host().upper(), owner_kind="claude"),
                    pool=self.pool, now=NOW)
        with patch.object(view, "list_sessions", return_value={"tyr-here": "busy"}):
            data = self.build()
        row = {r["workload"]: r for r in data["rows"]}["p/live"]
        self.assertEqual((row["owner"]["live"], row["owner"]["state"], row["poke"]), (True, "busy", False))
        self.assertTrue(data["liveness"]["available"])

    def test_quiet_owner(self):
        self.workload("p/quiet", register=False)
        ledger.note("p/quiet", dict(owner_agent="codex-1", owner_host="Munin", owner_kind="codex"), pool=self.pool,
                    now=NOW - 4 * DAY)
        row = self.row("p/quiet")
        self.assertIsNone(row["owner"]["live"])    # liveness only for a claude owner on this host
        self.assertIn("no word from the owner", row["poke_reason"])

    def test_liveness_is_left_out_without_a_claude_owner_here(self):
        self.workload("p/x", register=False)
        with patch.object(view, "list_sessions") as listing:
            data = self.build()
        listing.assert_not_called()
        self.assertEqual(data["liveness"]["reason"], "no claude owner on this host")


class Digest(unittest.TestCase):
    def test_streamed_digest_equals_the_x86_route(self):
        import x86_general
        with tempfile.TemporaryDirectory() as folder:
            archive = Path(folder) / "b.zip"
            with zipfile.ZipFile(archive, "w") as z:
                z.writestr("bin/tool", b"\x7fELF" + b"x" * 5000)
                z.writestr("data/a.txt", b"a" * 3000000)
                z.writestr("data/b.txt", b"b")
            binaries = {"bin/tool": hashlib.sha256(b"\x7fELF" + b"x" * 5000).hexdigest()}
            self.assertEqual(view.manifest_digest(archive, binaries), x86_general.manifest(archive, binaries)[1])


class Endpoint(Scratch):
    def test_shape_and_route(self):
        self.workload("p/one")
        self.request("p/one", status="running")
        (self.pool / "workloads.js").write_bytes(b"script")
        with patch.object(server, "HERE", self.pool), server.Viewer(port=0) as httpd:
            thread = threading.Thread(target=httpd.serve_forever, args=(0.02,), daemon=True)
            thread.start()
            self.addCleanup(thread.join, 1)
            try:
                def fetch(path, code, **headers):
                    client = http.client.HTTPConnection(*httpd.server_address, timeout=5)
                    try:
                        client.request("GET", path, headers=headers)
                        response = client.getresponse()
                        self.assertEqual(response.status, code)
                        self.assertEqual(response.getheader("Cache-Control"), "no-store")
                        return response.read()
                    finally:
                        client.close()
                data = json.loads(fetch("/api/workloads", 200))
                self.assertEqual(sorted(data), ["counts", "generated_at", "liveness", "notices", "poke", "problems", "rows",
                                                "rows_total", "rules", "stages", "stale", "version"])
                self.assertEqual(data["version"], 1)
                self.assertEqual(sorted(data["counts"]), sorted(view.ORDER))
                for row in data["rows"]:
                    self.assertEqual(sorted(row), ROW_KEYS)
                    self.assertIn(row["disposition"], view.ORDER)
                    self.assertEqual(sorted(row["owner"]), ["agent", "host", "kind", "live", "state", "text"])
                one = {r["workload"]: r for r in data["rows"]}["p/one"]
                self.assertNotIn("id", one["latest"])   # no request ID leaves the endpoint
                fetch("/api/workloads", 403, Host="PRIVATE")
                fetch("/api/workloads?x", 404)
                self.assertNotIn("rows", json.loads(fetch("/api/status", 200)))
                self.assertEqual(fetch("/workloads.js", 200), b"script")
            finally:
                httpd.shutdown()

    def test_the_front_end_parses_in_older_engines(self):
        script = (HERE / "workloads.js").read_text()
        for unsupported in ("?.", "??", "async ", "await ", "fetch(", "replaceChildren", "padStart"):
            self.assertNotIn(unsupported, script)
        page = (HERE / "index.html").read_text()
        self.assertIn('<script src="workloads.js" defer></script>', page)
        self.assertIn('data-view="workloads" aria-pressed="false">Workloads</button>', page)
        self.assertEqual(server.ASSETS["/workloads.js"], ("workloads.js", "text/javascript"))
        runs = (HERE / "runs.js").read_text()  # the run view stops fetching while this tab is shown
        self.assertIn('main.dataset.view === "dispatch" || main.dataset.view === "workloads"', runs)


class StatusUntouched(Scratch):
    def test_api_status_and_the_feed_are_byte_identical(self):
        pin = self.workload("p/one")
        self.request("p/one", manifest=pin)
        self.request("p/one", status="running", soak=True)
        put(self.pool / "soaks.json", dict(soaks=[dict(workload="p/one", manifest=pin, priority=1,
                                                       stop="until-removed")]))
        self.note("p/one", owner_agent="a", owner_host="b", owner_kind="human", blocker="x")
        with patch.object(server.time, "time", return_value=float(NOW)):
            before = json.dumps(server.snapshot(), allow_nan=False).encode()
            body = feed.project_v6(json.loads(before), NOW, lambda: True)
            self.build()
            after = json.dumps(server.snapshot(), allow_nan=False).encode()
            self.assertEqual(after, before)
            self.assertEqual(feed.project_v6(json.loads(after), NOW, lambda: True), body)
        status = json.loads(after)
        self.assertEqual(sorted(status), STATUS_KEYS)
        for word in ("owner", "disposition", "blocker", "poke"):
            self.assertNotIn(word, after.decode())


class Cost(Scratch):
    def test_two_hundred_workloads_parse_nothing_and_build_fast(self):
        for n in range(200):
            name = "p/w%03d" % n
            pin = self.workload(name, arch="x86_64" if n % 4 == 0 else "arm64")
            if n % 2:
                self.request(name, manifest=pin)
            if n % 3 == 0:
                self.request(name, status="running", soak=n % 2 == 1)
            if n % 10 == 0:
                ledger.note(name, dict(owner_agent="agent-%d" % n, owner_host="Munin", owner_kind="codex",
                                       blocker="waiting"), pool=self.pool, now=NOW - DAY)
        put(self.pool / "soaks.json", dict(soaks=[dict(workload="p/w%03d" % n, manifest="m" * 64, priority=n,
                                                       stop="until-removed") for n in range(1, 40, 2)]))
        self.hosts = {"x86-munin": set()}
        parses = []
        with patch.object(general_job, "load", side_effect=lambda raw: parses.append(raw) or {}), \
                patch.object(view, "bundle_digest", return_value=(None, True)), \
                patch.object(view.subprocess, "run", side_effect=AssertionError("no subprocess")):
            started = time.monotonic()
            first = view.snapshot(server, now=NOW)
            cold = time.monotonic() - started
            started = time.monotonic()
            second = view.snapshot(server, now=NOW)
            warm = time.monotonic() - started
        self.assertEqual(parses, [])                 # no job file is parsed on the request path
        self.assertEqual(first["rows_total"], 200 + 3)
        self.assertEqual(second["rows"], first["rows"])
        self.assertLess(cold, 5.0)
        self.assertLess(warm, 2.0)
        self.assertLess(len(json.dumps(first)), 1 << 20)


if __name__ == "__main__":
    unittest.main()

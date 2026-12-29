"""Offline tests for the unattended intake. Git runs on temporary repositories; gh, the sandbox and the
CI download are replaced, so nothing reaches GitHub, sudo or the cluster."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import zipfile

import yaml

import autoqueue as aq
import ci_bundle
import general_job
import intake
import manage
from test_general_job import issue1_shaped

NAME = "mars-suite/modem-110-short"
OTHER = "mars-suite/other"
RUN = "https://github.com/example/modem/actions/runs/123"
SERVER = '"""viewer"""\nPORT = 1\n# map\nGENERAL_ISSUES = {\n    "%s": 7,\n}\n\n\ndef f():\n    return {}\n' % OTHER
ENV = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.com", GIT_COMMITTER_NAME="t",
           GIT_COMMITTER_EMAIL="t@example.com", GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1")


class Ledger:
    DONE = {"completed", "failed", "interrupted"}
    REQUEUE = ("reviewed build changed", "controller restart limit")
    LaneUnknown = ValueError

    def unfinished(self):
        return [self.jobs[i] for i in self.ids() if self.jobs[i]["status"] not in self.DONE]

    def primaries(self, items):
        return [i for i in items if not i.get("soak")]

    def lane_of(self, item):
        return item.get("lane", general_job.ARM64)

    def __init__(self):
        self.jobs, self.enqueued = {}, []

    def ids(self):
        return sorted(self.jobs)

    def get(self, identifier):
        return self.jobs[identifier]

    def add(self, name, status="running", **more):
        identifier = "%019d-%012x" % (len(self.jobs) + 1, 1)
        self.jobs[identifier] = dict(id=identifier, workload=name, status=status, runner="general", **more)
        return identifier

    def enqueue(self, policy, issue, name):
        assert policy == "policy" and issue is None
        self.enqueued.append(name)
        return dict(id=self.add(name, "queued", manifest=general_job.approved(name)[1]))


class Autoqueue(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.hub, self.live, pool = base / "hub", base / "live", base / "pool"
        pool.mkdir()
        with zipfile.ZipFile(base / "bundle.zip", "w") as z:
            z.writestr("tools/verify.py", "x")
        self.hub.mkdir()
        self.git("init", "-q", "-b", "main")
        self.write("provision/registry.json", "{}\n")
        self.write("provision/tickets.json", "{}\n")
        self.write("provision/code.py", "1\n")
        self.write("viewer/server.py", SERVER)
        self.commit("base")
        subprocess.run(["git", "clone", "-q", str(self.hub), str(self.live)], check=True, env=ENV)
        self.ledger, self.posted, self.comments = Ledger(), [], []
        self.pr = dict(user=dict(login="Alex-Pennington"), merged=True, base=dict(ref="main"), head=dict(sha=None))
        self.fetched, self.codes, self.seen, self.now = [], {}, [], 1000000
        for obj, name, value in (
                (aq, "ROOT", self.live), (aq, "POOL", pool), (aq, "SOURCE", str(self.hub)),
                (general_job, "WORKLOADS", self.live / "workloads"), (general_job, "STAGE", pool),
                (general_job, "REGISTRY_FILE", self.live / "provision/registry.json"),
                (general_job, "preflight", lambda: None), (general_job, "bundle_path", lambda *a: base / "bundle.zip"),
                (general_job, "sandbox", self.sandbox), (aq, "lane_hold", lambda lane: False),
                (ci_bundle, "fetch", lambda name, run: self.fetched.append((name, run)))):
            p = patch.object(obj, name, value)
            p.start()
            self.addCleanup(p.stop)

    # helpers
    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.hub), *args], check=True, capture_output=True,
                              env=ENV).stdout.decode().strip()

    def write(self, rel, text):
        path = self.hub / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def commit(self, message):
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)
        return self.git("rev-parse", "HEAD")

    def sandbox(self, stage, spec):
        attempt = stage["attempt"]
        argv = json.loads((attempt / "argv.json").read_text())
        self.assertIn("/verify/attempt", argv)
        self.assertTrue((attempt / "attempt/exit").is_file())
        self.seen.append(sorted(p.name for p in (attempt / "attempt").iterdir()))
        return 0 if (attempt / "attempt/good").exists() else 1

    def submit(self, register=True, review=True, qualify=True):
        """The workload's pull request, its merge and its registration, as the cloud makes them."""
        self.git("checkout", "-q", "-b", "work")
        self.write("workloads/%s/job.yaml" % NAME, yaml.safe_dump(issue1_shaped(), sort_keys=False))
        if qualify:
            task = issue1_shaped()["tasks"][0]["id"]
            self.write("workloads/%s/qualify/cases.json" % NAME, json.dumps(
                [dict(name="pass", task=task, exit=0, expect="accept"),
                 dict(name="bad", task=task, exit=0, expect="reject")]))
            self.write("workloads/%s/qualify/pass/good" % NAME, "x")
            self.write("workloads/%s/qualify/bad/wrong" % NAME, "x")
        self.pr["head"]["sha"] = head = self.commit("submission")
        self.git("checkout", "-q", "main")
        self.git("merge", "-q", "--no-ff", "-m", "merge", "work")
        self.pr["merge_commit_sha"] = self.git("rev-parse", "HEAD")
        if review:
            self.review(head)
        if register:
            aq.register(NAME, 60, RUN, root=self.hub)
            self.commit("register")

    def review(self, head, name=NAME, pin=None, **changes):
        """The controller's own verdict, as reviewer.py stores it."""
        pin = pin or general_job.sha((self.hub / "workloads" / NAME / "job.yaml").read_bytes())
        folder = "workloads/" + NAME
        rows = [line.split(None, 3) for line in self.git("ls-tree", "-r", head, "--", folder + "/").splitlines()]
        files = {path: "%s %s" % (mode, general_job.sha(subprocess.run(["git", "-C", str(self.hub), "cat-file", "blob", blob], check=True,
                                                                      capture_output=True).stdout)) for mode, _, blob, path in rows}
        path = aq.verdict_file(60, head)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(dict(dict(pr=60, head=head, verdict="approve", jobs={name: dict(
            manifest=pin, run=RUN, folders=[folder], files=files)}), **changes)))

    def comment(self, body, login="Alex-Pennington"):
        self.comments.append(dict(user=dict(login=login), body=body))

    def get(self, path):
        return [self.pr] if "/pulls/" in path else self.comments

    def run_once(self, send=None):
        self.now += aq.RETRY_MAX        # every retry is due again
        return aq.run(self.get, send or (lambda n, body: self.posted.append((n, body))), self.ledger,
                      lambda: "policy", lambda: self.now)

    def live_head(self):
        return subprocess.run(["git", "-C", str(self.live), "rev-parse", "HEAD"], check=True,
                              capture_output=True).stdout.decode().strip()

    def refused(self, fragment):
        self.run_once()
        self.assertEqual(self.ledger.enqueued, [])
        self.assertTrue(self.posted and "JOB: REFUSED" in self.posted[-1][1], self.posted)
        self.assertIn(fragment, self.posted[-1][1])
        entry = [e for e in aq.load()["tickets"].values() if e["status"] == "refused"][-1]
        self.assertTrue(entry["why"] and entry["why"].rstrip(".") in self.posted[-1][1], entry)

    # the whole path
    def test_a_registered_workload_is_queued_once_and_its_end_reported(self):
        self.submit()
        self.assertEqual(self.run_once(), 0)
        self.assertEqual(self.live_head(), self.git("rev-parse", "HEAD"))
        self.assertEqual(self.fetched, [(NAME, RUN)])
        self.assertEqual(self.seen, [["exit", "good", "runner.log"], ["exit", "runner.log", "wrong"],
                                     ["exit", "good", "runner.log"]])     # the last is the control
        self.assertEqual(self.ledger.enqueued, [NAME])
        self.assertEqual([n for n, _ in self.posted], [60])
        self.assertIn("JOB: QUEUED", self.posted[0][1])
        self.assertIn(intake.AUTOQUEUE, self.posted[0][1])
        self.assertEqual(sorted(p.name for p in aq.POOL.iterdir()), ["autoqueue", "submissions"])     # nothing left on the stage
        self.run_once()
        self.assertEqual((self.ledger.enqueued, len(self.posted)), ([NAME], 1))
        job = self.ledger.jobs[self.ledger.ids()[0]]
        job.update(status="completed", failed_tasks=2)
        self.run_once()
        self.run_once()
        self.assertEqual(len(self.posted), 2)
        self.assertIn("`completed`, with 2 failed tasks", self.posted[1][1])

    def test_a_lost_state_file_does_not_queue_again(self):
        self.submit()
        self.run_once()
        (aq.folder() / "state.json").unlink()
        self.run_once()
        self.assertEqual(self.ledger.enqueued, [NAME])

    def test_an_automatic_requeue_is_followed(self):
        self.submit()
        self.run_once()
        first = self.ledger.jobs[self.ledger.ids()[0]]
        first.update(status="interrupted", failure="reviewed build changed")
        self.run_once()
        self.assertEqual(len(self.posted), 1)       # not an end: the controller requeues it
        first["requeued_to"] = self.ledger.add(NAME, "completed", manifest=first["manifest"])
        self.run_once()
        self.assertIn("with no failed tasks", self.posted[-1][1])

    def test_a_report_that_cannot_be_posted_is_kept(self):
        self.submit()

        def down(*_):
            raise intake.Unavailable("outage")
        self.run_once(down)
        self.assertEqual(self.ledger.enqueued, [NAME])
        self.run_once()
        self.assertEqual(len(self.posted), 1)

    def test_hold_stops_intake_and_leaves_the_checkout(self):
        self.submit()
        aq.folder().mkdir()
        (aq.folder() / "hold").touch()
        before = self.live_head()
        self.assertEqual(self.run_once(), 0)
        self.assertEqual((self.ledger.enqueued, self.live_head()), ([], before))

    # review gates: only the controller's own stored verdict
    def test_no_review(self):
        self.submit(review=False)
        self.refused("has not reviewed the final head")

    def test_a_comment_is_no_review(self):
        self.submit(review=False)
        pin = general_job.sha((self.hub / "workloads" / NAME / "job.yaml").read_bytes())
        self.comment("CLOUD REVIEW: READY\n\nHead: %s\nWorkload: %s %s" % (self.pr["head"]["sha"], NAME, pin))
        self.refused("has not reviewed the final head")

    def test_a_comment_is_no_veto(self):
        self.submit()
        self.comment("CLOUD REVIEW: CHANGES NEEDED")
        self.run_once()
        self.assertEqual(self.ledger.enqueued, [NAME])

    def test_a_verdict_that_refuses(self):
        self.submit()
        self.review(self.pr["head"]["sha"], verdict="refuse")
        self.refused("asks for changes")

    def test_a_verdict_on_an_earlier_head(self):
        self.submit(review=False)
        self.review(self.git("rev-parse", "main~2"))
        self.refused("has not reviewed the final head")

    def test_a_verdict_on_another_workload_pin_or_run(self):
        self.submit(review=False)
        head = self.pr["head"]["sha"]
        self.review(head, name=OTHER)
        self.refused("does not cover this workload")
        self.review(head, pin="d" * 64)
        aq.retry(NAME)
        self.refused("does not cover this workload")
        self.review(head)
        path = aq.verdict_file(60, head)
        path.write_text(path.read_text().replace("runs/123", "runs/124"))
        self.assertTrue(aq.retry(NAME))
        self.assertNotIn("why", [e for e in aq.load()["tickets"].values() if e["workload"] == NAME][-1])
        self.refused("another build run")

    def test_a_damaged_verdict_is_a_fault_and_approves_nothing(self):
        self.submit()
        head = self.pr["head"]["sha"]
        for damage in ("{", "[]", "{}", json.dumps(dict(pr=61, head=head, verdict="approve", jobs={}))):
            aq.verdict_file(60, head).write_text(damage)
            self.run_once()
            self.assertEqual(self.ledger.enqueued, [])
        self.assertIn("JOB: RETRYING", self.posted[0][1])
        self.review(head)
        self.run_once()
        self.assertEqual(self.ledger.enqueued, [NAME])

    def test_where_a_queued_job_stands(self):
        self.ledger.add("a/b", "running")
        self.ledger.add("a/c", "queued")
        self.ledger.add("a/d", "queued", lane=general_job.X86)
        self.ledger.add("a/e", "running", soak="x")
        self.ledger.add("a/f", "completed")
        self.submit()
        with patch.object(aq, "lane_hold", lambda lane: lane == general_job.ARM64):
            self.run_once()
        body = self.posted[0][1]
        self.assertTrue(body.startswith("JOB: QUEUED\nCommit: " + self.pr["head"]["sha"]), body)
        self.assertIn("in the Pi lane, with 2 requests ahead of it. That lane is held by the operator", body)
        self.assertIn("What ends this:", body)

    def test_a_reviewed_pull_request_that_did_not_change_the_workload(self):
        self.submit()
        self.git("checkout", "-q", "-b", "docs")
        self.write("docs/a.md", "a")
        head = self.pr["head"]["sha"] = self.commit("docs")
        self.git("checkout", "-q", "main")
        self.git("merge", "-q", "--no-ff", "-m", "docs", "docs")
        self.pr["merge_commit_sha"] = self.git("rev-parse", "HEAD")
        self.review(head)
        self.refused("does not change this workload")

    def test_a_squash_merge(self):
        self.submit(register=False)
        self.write("docs/a.md", "a")
        self.pr["merge_commit_sha"] = self.commit("squash")
        aq.register(NAME, 60, RUN, root=self.hub)
        self.commit("register")
        self.refused("not merged with a merge commit")

    def test_a_submission_by_another_account(self):
        for user in (dict(login="someone"), None):
            self.pr["user"] = user
            with self.assertRaisesRegex(aq.Refused, "not by the repository owner"):
                aq.reviewed(NAME, dict(pr=60), self.get, "HEAD")
        self.submit()
        self.refused("not by the repository owner")

    def test_an_unmerged_pull_request(self):
        self.submit()
        self.pr["merged"] = False
        self.refused("not merged")

    def test_a_workload_changed_after_its_review(self):
        self.submit()
        self.write("workloads/%s/README.md" % NAME, "later")
        self.commit("later")
        self.refused("changed after the reviewed commit")

    # verifier cases
    def test_cases_are_required(self):
        self.submit(register=False, qualify=False)
        with self.assertRaisesRegex(ValueError, "no qualify/cases.json"):
            aq.register(NAME, 60, RUN, root=self.hub)

    def test_a_verifier_that_accepts_a_bad_case(self):
        self.submit()
        with patch.object(general_job, "sandbox", lambda *a: 0):
            self.refused("the verifier gave accept for case bad")

    def test_a_verifier_that_rejects_everything(self):
        self.submit()
        with patch.object(general_job, "sandbox", lambda stage, spec: 0 if (stage["bundle"] / "control.py").exists() else 1):
            self.refused("the verifier gave reject for case pass, expected accept")

    def test_a_sandbox_that_does_not_start_is_no_verdict(self):
        self.submit()
        with patch.object(general_job, "sandbox", lambda *a: 1):
            for _ in range(aq.NOTICE):
                self.run_once()
        self.assertIn("JOB: RETRYING", self.posted[0][1])
        self.assertIn("sandbox does not start", self.posted[0][1])

    def test_a_verifier_that_changes_its_mind(self):
        codes = iter([0, 0, 1, 1, 0])       # both good cases, the bad one, the first good one again, and the controller's own
        with self.three_cases(), patch.object(general_job, "sandbox", lambda *a: next(codes)), \
                self.assertRaisesRegex(aq.Refused, "accepted case a and then rejected it"):
            aq.qualify(NAME, issue1_shaped(), "HEAD")

    def three_cases(self):
        """Good, good, bad: the second good case is one the verifier wrongly rejects unless told otherwise."""
        task = issue1_shaped()["tasks"][0]["id"]
        files = {"cases.json": json.dumps([dict(name=n, task=task, exit=0, expect=e) for n, e in (
            ("bad", "reject"), ("a", "accept"), ("b", "accept"))]).encode(), "a/good": b"x", "b/other": b"x"}
        return patch.object(aq, "tracked", lambda *a: files)

    def test_a_wrong_rejection_refuses_while_the_control_is_accepted(self):
        with self.three_cases(), self.assertRaisesRegex(aq.Refused, "gave reject for case b"):
            aq.qualify(NAME, issue1_shaped(), "HEAD")

    def test_a_sandbox_that_breaks_during_the_cases_is_a_fault(self):
        for good in (1, 2):
            codes = iter([0] * good + [1] * 9)
            with self.three_cases(), patch.object(general_job, "sandbox", lambda *a: next(codes)), \
                    self.assertRaises(aq.Unsure):
                aq.qualify(NAME, issue1_shaped(), "HEAD")

    # faults
    def test_a_fault_is_never_final_and_is_told_once_without_detail(self):
        self.submit()
        for error in (OSError("/home/user/secret"), general_job.VerifierUnreachable("x"),
                      ci_bundle.Refused("gh api repos/a/b failed: 502")):
            with patch.object(ci_bundle, "fetch", side_effect=error):
                for _ in range(aq.NOTICE):
                    self.run_once()
        self.assertEqual(len(self.posted), 1)
        self.assertIn("JOB: RETRYING", self.posted[0][1])
        self.assertNotIn("secret", self.posted[0][1])
        self.run_once()
        self.assertEqual(self.ledger.enqueued, [NAME])

    def test_which_errors_are_findings(self):
        for text, want in (("bundle hash differs", True),
                           ("gh attestation verify failed: Error: no attestations found", True),
                           ("gh attestation verify failed: verifying with issuer failed", True),
                           ("gh attestation verify failed: HTTP 503", False),
                           ("gh attestation verify failed: dial tcp: i/o timeout", False),
                           ("gh attestation verify failed: exit 1", False), ("gh run download failed: x", False)):
            self.assertEqual(aq.final(ci_bundle.Refused(text)), want, text)
        self.assertFalse(aq.final(aq.Unsure("x")))

    def test_a_pull_request_that_takes_no_comments_silences_no_other(self):
        state = dict(tickets={n: dict(pr=n, said=[], outbox=[]) for n in (1, 2)})
        for entry in state["tickets"].values():
            aq.say(entry, "ended", "x")

        def send(number, body):
            if number == 1:
                raise intake.Unavailable("404")
            self.posted.append(number)
        aq.folder().mkdir()
        aq.flush(state, send, lambda path: [])
        self.assertEqual((self.posted, len(state["tickets"][1]["outbox"])), ([2], 1))

    def test_an_unreadable_ledger_record_refuses_nothing(self):
        self.submit()
        self.ledger.jobs["0"] = {}
        with patch.object(self.ledger, "get", side_effect=ValueError("bad record")):
            for _ in range(aq.NOTICE + 1):
                self.run_once()
        self.assertFalse([b for _, b in self.posted if "REFUSED" in b])
        del self.ledger.jobs["0"]
        self.run_once()
        self.assertEqual(self.ledger.enqueued, [NAME])

    def test_retries_wait_longer_each_time(self):
        entry = dict(tries=0, next_try=0, said=[], outbox=[])
        waits = []
        for _ in range(10):
            aq.fault(NAME, entry, "x", 0)
            waits.append(entry["next_try"])
        self.assertEqual(entry["why"], "x")
        self.assertEqual((waits[:3], waits[-1]), ([300, 600, 1200], aq.RETRY_MAX))

    def test_a_killed_pass_counts_and_lets_the_next_ticket_go_first(self):
        self.submit()
        with patch.object(aq, "admit", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.run_once()
        entry, = aq.load()["tickets"].values()
        self.assertTrue(entry["begun"])
        rows = {NAME: json.loads((self.live / aq.TICKETS).read_text())[NAME]}
        rows["mars-suite/zz"] = dict(rows[NAME])
        order = []
        with patch.object(aq, "load_tickets", lambda raw: rows), \
                patch.object(aq, "admit", lambda name, *a: order.append(name) or ("1", True)):
            aq.take_tickets(aq.load(), self.get, self.ledger, lambda: "policy", lambda: self.now)
            self.assertEqual(order, ["mars-suite/zz"])      # the killed one waits its turn
            aq.take_tickets(aq.load(), self.get, self.ledger, lambda: "policy", lambda: self.now + aq.RETRY)
        self.assertEqual(order, ["mars-suite/zz", NAME])

    def test_the_cases_of_a_ticket_have_one_time_limit(self):
        self.submit()
        with patch.object(aq, "CASES_SECONDS", 0):
            self.refused("take over 0 minutes")

    def test_a_case_uses_a_declared_exit(self):
        files = {"cases.json": json.dumps([dict(name=n, task=issue1_shaped()["tasks"][0]["id"], exit=250, expect=e)
                                           for n, e in (("a", "accept"), ("b", "reject"))]).encode()}
        with self.assertRaisesRegex(ValueError, "does not declare"):
            aq.cases(files, issue1_shaped())

    def test_only_committed_case_files_are_read(self):
        self.submit()
        aq.take_main(aq.load(), self.ledger)
        (self.live / "workloads" / NAME / "qualify/bad/stray").write_text("x")
        self.assertNotIn("bad/stray", aq.tracked(NAME, "HEAD"))
        self.run_once()
        self.assertEqual(self.ledger.enqueued, [NAME])

    def test_a_comment_posted_before_a_crash_is_not_posted_twice(self):
        self.submit()

        def crash(number, body):
            self.comment(body)
            raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            self.run_once(crash)
        self.run_once()
        self.assertEqual(self.posted, [])
        self.assertEqual(self.ledger.enqueued, [NAME])

    def test_public_text_has_no_path_and_keeps_urls(self):
        text = aq.public(ValueError("bad /home/user/x/y.zip from https://github.com/a/b"))
        self.assertEqual(text, "bad [path] from https://github.com/a/b")

    def test_registering_again_with_another_run_repairs_a_refused_ticket(self):
        self.submit()
        with patch.object(ci_bundle, "fetch", side_effect=aq.Refused("wrong run")):
            self.refused("wrong run")
        aq.register(NAME, 60, RUN, root=self.hub)       # the same run is enough, once the review is corrected
        self.commit("register again")
        self.run_once()
        self.assertEqual((self.ledger.enqueued, self.fetched), ([NAME], [(NAME, RUN)]))

    # what may be deployed
    def held(self, fragment):
        before = self.live_head()
        self.assertEqual(self.run_once(), 1)
        self.assertEqual(self.live_head(), before)
        self.assertIn(fragment, aq.load()["held"])
        self.assertEqual(self.ledger.enqueued, [])

    def test_controller_code_is_held_and_the_ticket_is_told_once(self):
        self.submit()
        self.write("provision/code.py", "2\n")
        self.commit("code")
        self.held("provision/code.py is not workload data")
        self.held("provision/code.py")
        self.assertEqual(len(self.posted), 1)
        self.assertIn("JOB: WAITING", self.posted[0][1])

    def test_agent_instructions_are_held(self):
        self.write("AGENTS.md", "do this\n")
        self.commit("rules")
        self.held("AGENTS.md")

    def test_a_viewer_change_beyond_the_map_is_held(self):
        for text in (SERVER.replace("PORT = 1", "PORT = 2"), SERVER.replace(": 7", ": 8"),
                     SERVER.replace(": 7", ": print(1)")):
            self.write("viewer/server.py", text)
            self.commit("viewer")
            self.held("more than GENERAL_ISSUES")

    def test_links_and_deletions_are_held(self):
        (self.hub / "workloads").mkdir()
        (self.hub / "workloads/x").symlink_to("/etc/passwd")
        self.commit("link")
        self.held("workloads/x is deleted or is not a regular file")

    def test_an_unfinished_workload_keeps_its_job_file(self):
        self.submit()
        self.run_once()
        self.write("workloads/%s/job.yaml" % NAME, "x: 1\n")
        self.commit("edit")
        self.assertEqual(self.run_once(), 1)
        self.assertIn("while its workload is unfinished", aq.load()["held"])

    def test_a_dropped_registration_is_held(self):
        self.submit()
        self.run_once()
        self.write("provision/registry.json", "{}\n")
        self.commit("drop")
        self.assertEqual(self.run_once(), 1)
        self.assertIn("drops", aq.load()["held"])

    def test_local_changes_and_divergence_are_held(self):
        (self.live / "provision/code.py").write_text("local\n")
        self.held("local changes")
        subprocess.run(["git", "-C", str(self.live), "commit", "-qam", "local"], check=True, env=ENV)
        self.assertEqual(self.run_once(), 0)        # ahead of GitHub: nothing to take
        self.write("docs/a.md", "a")
        self.commit("remote")
        self.held("diverged")

    def bare(self):
        path = self.hub.parent / "bare"
        subprocess.run(["git", "clone", "-q", "--bare", str(self.hub), str(path)], check=True, env=ENV)
        subprocess.run(["git", "-C", str(self.live), "remote", "add", "saga", str(path)], check=True, env=ENV)
        return lambda: subprocess.run(["git", "-C", str(path), "rev-parse", "main"], check=True,
                                      capture_output=True).stdout.decode().strip()

    def test_a_github_merge_is_given_back_to_the_saga_remote(self):
        head = self.bare()
        self.submit()
        hook = self.hub.parent / "bare/hooks/pre-receive"
        hook.write_text("#!/bin/sh\nexit 1\n")
        hook.chmod(0o755)
        for _ in range(aq.NOTICE + 1):
            self.assertEqual(self.run_once(), 1)    # the checkout moved, the push failed
        self.assertEqual((aq.load()["held"], aq.load()["push_refused"]), (None, True))
        self.assertFalse([b for _, b in self.posted if "WAITING" in b])
        hook.unlink()
        self.assertNotEqual(head(), self.live_head())
        self.assertEqual(self.run_once(), 0)
        self.assertEqual(head(), self.live_head())
        self.assertEqual(self.ledger.enqueued, [NAME])

    def test_a_check_moves_nothing(self):
        head = self.bare()
        self.submit()
        before = (head(), self.live_head())
        self.assertEqual(aq.update(aq.fetch_main(aq.SOURCE, aq.GITHUB_REF), set, dry=True)[0], "updated")
        self.assertEqual((head(), self.live_head()), before)

    def test_a_saga_remote_that_diverged_holds_the_update(self):
        head = self.bare()
        other = self.hub.parent / "other"
        subprocess.run(["git", "clone", "-q", str(self.hub.parent / "bare"), str(other)], check=True, env=ENV)
        subprocess.run(["git", "-C", str(other), "commit", "-q", "--allow-empty", "-m", "x"], check=True, env=ENV)
        subprocess.run(["git", "-C", str(other), "push", "-q"], check=True, env=ENV, capture_output=True)
        before = head()
        self.write("docs/a.md", "a")
        self.commit("remote")
        self.held("the saga remote and GitHub main have diverged")
        self.assertEqual(head(), before)

    def test_a_deploy_during_the_pass_stops_the_update(self):
        self.submit()
        real = aq.unsafe

        def deploy(*args):
            subprocess.run(["git", "-C", str(self.live), "commit", "-q", "--allow-empty", "-m", "deploy"],
                           check=True, env=ENV)
            return real(*args)
        with patch.object(aq, "unsafe", deploy):
            self.assertEqual(self.run_once(), 1)
        self.assertIn("moved during the pass", aq.load()["held"])
        self.assertEqual(self.ledger.enqueued, [])

    def test_an_index_lock_is_tried_again_next_pass(self):
        self.submit()
        lock = self.live / ".git/index.lock"
        lock.touch()
        self.assertEqual(self.run_once(), 0)
        self.assertEqual((self.ledger.enqueued, self.posted), ([], []))
        lock.unlink()
        self.run_once()
        self.assertEqual(self.ledger.enqueued, [NAME])

    def live_git(self, *args):
        return subprocess.run(["git", "-C", str(self.live), *args], check=True, capture_output=True,
                              env=ENV).stdout.decode().strip()

    def test_another_fetch_in_the_checkout_changes_nothing(self):
        self.submit()
        self.git("checkout", "-q", "-b", "evil")
        self.write("docs/evil.md", "x")
        evil = self.commit("evil")
        self.git("checkout", "-q", "main")
        real = aq.clean_head

        def fetch_other():
            self.live_git("fetch", "-q", "origin", "evil")
            return real()
        with patch.object(aq, "clean_head", fetch_other):
            self.run_once()
        self.assertEqual(self.live_git("rev-parse", "FETCH_HEAD"), evil)
        self.assertEqual(self.live_head(), self.git("rev-parse", "main"))

    def test_a_reader_of_the_registry_never_sees_it_missing_or_partial(self):
        aq.folder().mkdir()
        # Near the 64 KiB limit, where a plain checkout shows missing and partial reads.
        rows = {"mars-suite/w%d" % i: "a" * 64 for i in range(700)}
        self.write(aq.REGISTRY, aq.canonical(rows).decode())
        self.commit("big")
        aq.take_main(aq.load(), self.ledger)
        bad, reads, stop = [], [], threading.Event()

        def read():
            while not stop.is_set():
                try:
                    whole = (self.live / aq.REGISTRY).read_bytes().endswith(b"}\n")
                except OSError:
                    whole = False
                (reads if whole else bad).append(1)
                time.sleep(0.0001)
        thread = threading.Thread(target=read)
        thread.start()
        try:
            for i in range(20):
                rows["mars-suite/n%d" % i] = "b" * 64
                self.write(aq.REGISTRY, aq.canonical(rows).decode())
                self.write("docs/n.md", str(i))
                head = self.commit("n")
                aq.take_main(aq.load(), self.ledger)
                self.assertEqual(self.live_head(), head)
        finally:
            stop.set()
            thread.join()
        self.assertEqual(len(bad), 0)
        self.assertGreater(len(reads), 200)
        self.assertEqual(self.live_git("status", "--porcelain"), "")

    def test_an_update_killed_between_its_steps_recovers(self):
        self.submit()
        real = aq.git
        for verb in ("add", "merge"):
            def killed(*args, verb=verb):
                if args[0] == verb:
                    raise KeyboardInterrupt
                return real(*args)
            with patch.object(aq, "git", killed), self.assertRaises(KeyboardInterrupt):
                self.run_once()
            self.assertNotEqual(self.live_git("status", "--porcelain"), "")
        self.assertEqual(self.run_once(), 0)
        self.assertEqual(self.live_git("status", "--porcelain"), "")
        self.assertEqual(self.ledger.enqueued, [NAME])

    def test_a_killed_update_is_undone_during_a_hold_and_an_outage(self):
        self.submit()
        real = aq.git

        def killed(*args):
            if args[0] == "merge":
                raise KeyboardInterrupt
            return real(*args)
        for way in ("hold", "outage", "verb"):
            with patch.object(aq, "git", killed), self.assertRaises(KeyboardInterrupt):
                self.run_once()
            self.assertNotEqual(self.live_git("status", "--porcelain"), "")
            if way == "verb":
                aq.main(["hold"])
            elif way == "hold":
                (aq.folder() / "hold").touch()
                self.run_once()
                (aq.folder() / "hold").unlink()
            else:
                with patch.object(aq, "SOURCE", "/nowhere"):
                    self.run_once()
            self.assertEqual(self.live_git("status", "--porcelain"), "", way)

    def test_only_its_own_leftovers_are_swept(self):
        for name in ("aautoqueue_x1", "bautoqueue_x2", "a12345678", "b" + "0" * 31):
            (general_job.STAGE / name / "d").mkdir(parents=True)
            (general_job.STAGE / name).chmod(0o555)
        aq.sweep()
        self.assertEqual(sorted(p.name for p in general_job.STAGE.iterdir()), ["a12345678", "b" + "0" * 31])
        for name in ("a12345678", "b" + "0" * 31):
            (general_job.STAGE / name).chmod(0o755)

    def test_the_stage_names_pass_the_wrapper(self):
        import verify_sandbox
        for kind in "ab":
            self.assertTrue(verify_sandbox.TOKEN.fullmatch(kind + aq.OURS + "abcd1234"))

    def test_a_package_outside_the_registry_is_whole_while_it_runs(self):
        self.ledger.add("mars-suite/old", "running")
        self.write("workloads/mars-suite/old/input.txt", "x")
        self.commit("edit")
        self.held("while its workload is unfinished")

    def test_recovery_leaves_a_persons_edit(self):
        aq.folder().mkdir()
        aq.marker().write_text(self.live_head())
        (self.live / aq.REGISTRY).write_text("mine")
        self.held("local changes")
        self.assertEqual((self.live / aq.REGISTRY).read_text(), "mine")

    def test_git_control_files_and_odd_names_are_held(self):
        for rel, why in (("workloads/.gitattributes", "git control file"), ("docs/a/.gitmodules", "git control file"),
                         ("docs/caf\u00e9.md", "outside plain ASCII"), (os.fsdecode(b"docs/\xff.md"), "outside plain")):
            self.write(rel, "x")
            self.commit("add")
            self.held(why)
            self.git("reset", "-q", "--hard", "HEAD~1")

    def test_a_job_file_that_differs_from_its_pin_is_held(self):
        self.submit()
        self.run_once()
        self.ledger.jobs[self.ledger.ids()[0]]["status"] = "completed"
        self.write("workloads/%s/job.yaml" % NAME, "x: 1\n")
        self.commit("edit")
        self.assertEqual(self.run_once(), 1)
        self.assertIn("differs from its pin", aq.load()["held"])

    def test_a_request_awaiting_its_requeue_is_unfinished(self):
        identifier = self.ledger.add(NAME, "interrupted", failure="reviewed build changed")
        self.assertEqual(aq.busy_names(self.ledger), {NAME})
        self.ledger.jobs[identifier]["not_requeued"] = "why"
        self.assertEqual(aq.busy_names(self.ledger), set())

    def test_hold_waits_for_a_running_pass(self):
        child = None
        with aq.locked():
            child = threading.Thread(target=aq.main, args=(["hold"],))
            child.start()
            child.join(0.3)
            self.assertTrue(child.is_alive())
        child.join(10)
        self.assertFalse(child.is_alive())
        self.assertTrue((aq.folder() / "hold").exists())

    # tracked data and pins
    def test_the_tracked_files_are_valid(self):
        root = Path(aq.HERE).parent
        aq.load_tickets((root / aq.TICKETS).read_bytes())
        self.assertIn(NAME, aq.split_map((root / aq.MAP).read_bytes())[1])

    def test_git_does_not_ignore_what_intake_needs(self):
        if not (Path(aq.HERE).parent / ".git").exists():
            self.skipTest("not a git checkout")
        for rel in (aq.TICKETS, "workloads/a/b/qualify/cases.json", "workloads/a/b/qualify/good/records/x.json",
                    "workloads/a/b/qualify/good/run.log"):
            done = subprocess.run(["git", "-C", str(Path(aq.HERE).parent), "check-ignore", "-q", "--no-index", rel])
            self.assertEqual(done.returncode, 1, rel)

    def test_malformed_tickets(self):
        good = {NAME: dict({"try": 1}, manifest="a" * 64, pr=1, run=RUN)}
        aq.load_tickets(aq.canonical(good))
        for change in (dict(manifest="a"), dict(pr=True), dict(pr="1"), dict(run="1"), {"try": 0}, dict(extra=1)):
            with self.assertRaises(ValueError):
                aq.load_tickets(aq.canonical({NAME: {**good[NAME], **change}}))

    def test_it_is_outside_every_pin(self):
        import x86_general
        for files in (general_job.CODE, general_job.WORKER, manage.POLICY, x86_general.PIN_FILES,
                      x86_general.WORKER_FILES):
            self.assertFalse({"autoqueue.py", "tickets.json"} & {Path(f).name for f in files})


class Installed(unittest.TestCase):
    @unittest.skipUnless(os.environ.get("GITHUB_ACTIONS"), "starts the installed verifier sandbox")
    def test_the_installed_sandbox_accepts_the_controllers_own_verifier(self):
        self.assertTrue(aq.sandbox_works())


if __name__ == "__main__":
    unittest.main()

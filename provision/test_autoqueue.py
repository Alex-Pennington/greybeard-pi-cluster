"""Offline tests for the unattended intake. Git runs on temporary repositories; gh, the sandbox and the
CI download are replaced, so nothing reaches GitHub, sudo or the cluster."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch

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
    BUILD_STOPS = ("reviewed build changed", "controller restart limit")

    def __init__(self):
        self.jobs, self.enqueued = {}, []

    def ids(self):
        return sorted(self.jobs)

    def get(self, identifier):
        return self.jobs[identifier]

    def add(self, name, status="running", **more):
        identifier = "%019d-%012x" % (len(self.jobs) + 1, 1)
        self.jobs[identifier] = dict(id=identifier, workload=name, status=status, **more)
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
        self.hub.mkdir()
        self.git("init", "-q", "-b", "main")
        self.write("provision/registry.json", "{}\n")
        self.write("provision/tickets.json", "{}\n")
        self.write("provision/code.py", "1\n")
        self.write("viewer/server.py", SERVER)
        self.commit("base")
        subprocess.run(["git", "clone", "-q", str(self.hub), str(self.live)], check=True, env=ENV)
        self.ledger, self.posted, self.comments = Ledger(), [], []
        self.pr = dict(merged=True, base=dict(ref="main"), head=dict(sha=None))
        self.fetched, self.codes, self.seen = [], {}, []
        for obj, name, value in (
                (aq, "ROOT", self.live), (aq, "POOL", pool), (aq, "SOURCE", str(self.hub)),
                (general_job, "WORKLOADS", self.live / "workloads"), (general_job, "STAGE", pool),
                (general_job, "REGISTRY_FILE", self.live / "provision/registry.json"),
                (general_job, "preflight", lambda: None), (general_job, "staged_bundle", lambda *a: Path("b")),
                (general_job, "sandbox", self.sandbox),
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
                 dict(name="bad", task=task, exit=1, expect="reject")]))
            self.write("workloads/%s/qualify/pass/good" % NAME, "x")
            self.write("workloads/%s/qualify/bad/wrong" % NAME, "x")
        self.pr["head"]["sha"] = head = self.commit("submission")
        self.git("checkout", "-q", "main")
        self.git("merge", "-q", "--no-ff", "-m", "merge", "work")
        if review:
            self.comment("CLOUD REVIEW: READY\n\n%s\n" % head)
        if register:
            aq.register(NAME, 60, RUN, root=self.hub)
            self.commit("register")

    def comment(self, body, login="Alex-Pennington"):
        self.comments.append(dict(user=dict(login=login), body=body))

    def get(self, path):
        return [self.pr] if "/pulls/" in path else self.comments

    def run_once(self, send=None):
        return aq.run(self.get, send or (lambda n, body: self.posted.append((n, body))), self.ledger,
                      lambda: "policy")

    def live_head(self):
        return subprocess.run(["git", "-C", str(self.live), "rev-parse", "HEAD"], check=True,
                              capture_output=True).stdout.decode().strip()

    def refused(self, fragment):
        self.run_once()
        self.assertEqual(self.ledger.enqueued, [])
        self.assertTrue(self.posted and "AUTOQUEUE: REFUSED" in self.posted[-1][1], self.posted)
        self.assertIn(fragment, self.posted[-1][1])

    # the whole path
    def test_a_registered_workload_is_queued_once_and_its_end_reported(self):
        self.submit()
        self.assertEqual(self.run_once(), 0)
        self.assertEqual(self.live_head(), self.git("rev-parse", "HEAD"))
        self.assertEqual(self.fetched, [(NAME, RUN)])
        self.assertEqual(self.seen, [["exit", "good"], ["exit", "wrong"]])
        self.assertEqual(self.ledger.enqueued, [NAME])
        self.assertEqual([n for n, _ in self.posted], [60])
        self.assertIn("AUTOQUEUE: QUEUED", self.posted[0][1])
        self.assertTrue(self.posted[0][1].endswith(intake.AUTOQUEUE))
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

    # review gates
    def test_no_review(self):
        self.submit(review=False)
        self.refused("no cloud review")

    def test_a_review_by_another_account_does_not_count(self):
        self.submit(review=False)
        self.comment("CLOUD REVIEW: READY %s" % self.pr["head"]["sha"], "someone")
        self.refused("no cloud review")

    def test_the_last_review_decides(self):
        self.submit()
        self.comment("CLOUD REVIEW: CHANGES NEEDED %s" % self.pr["head"]["sha"])
        self.refused("asks for changes")

    def test_a_review_of_an_earlier_head(self):
        self.submit(review=False)
        self.comment("CLOUD REVIEW: READY %s" % ("a" * 40))
        self.refused("not of the final head")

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
        with patch.object(general_job, "sandbox", lambda *a: 1):
            self.refused("the verifier gave reject for case pass")

    # faults
    def test_a_passing_fault_is_tried_again_and_then_refused_without_detail(self):
        self.submit()
        with patch.object(ci_bundle, "fetch", side_effect=OSError("/home/user/secret")):
            for _ in range(aq.TRIES - 1):
                self.run_once()
                self.assertEqual(self.posted, [])
            self.run_once()
        self.assertIn("OSError", self.posted[0][1])
        self.assertNotIn("secret", self.posted[0][1])
        self.assertEqual(aq.retry(NAME), 1)
        self.run_once()
        self.assertEqual(self.ledger.enqueued, [NAME])

    def test_public_text_has_no_path_and_keeps_urls(self):
        text = aq.public(ValueError("bad /home/user/x/y.zip from https://github.com/a/b"))
        self.assertEqual(text, "bad [path] from https://github.com/a/b")

    def test_registering_again_with_another_run_repairs_a_refused_ticket(self):
        self.submit()
        with patch.object(ci_bundle, "fetch", side_effect=aq.Refused("wrong run")):
            self.refused("wrong run")
        aq.register(NAME, 60, RUN + "4", root=self.hub)
        self.commit("register again")
        self.run_once()
        self.assertEqual((self.ledger.enqueued, self.fetched), ([NAME], [(NAME, RUN + "4")]))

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
        self.assertIn("AUTOQUEUE: WAITING", self.posted[0][1])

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
        with patch.object(aq, "give_back", side_effect=OSError):
            self.run_once()                         # the checkout moved, the push failed
        self.assertNotEqual(head(), self.live_head())
        self.assertEqual(self.run_once(), 0)
        self.assertEqual(head(), self.live_head())
        self.assertEqual(self.ledger.enqueued, [NAME])

    def test_a_check_moves_nothing(self):
        head = self.bare()
        self.submit()
        before = (head(), self.live_head())
        self.assertEqual(aq.update(set(), dry=True)[0], "updated")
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
        good = {NAME: dict(manifest="a" * 64, pr=1, run=RUN)}
        aq.load_tickets(aq.canonical(good))
        for change in (dict(manifest="a"), dict(pr=True), dict(pr="1"), dict(run="1"), dict(extra=1)):
            with self.assertRaises(ValueError):
                aq.load_tickets(aq.canonical({NAME: {**good[NAME], **change}}))

    def test_it_is_outside_every_pin(self):
        import x86_general
        for files in (general_job.CODE, general_job.WORKER, manage.POLICY, x86_general.PIN_FILES,
                      x86_general.WORKER_FILES):
            self.assertFalse({"autoqueue.py", "tickets.json"} & {Path(f).name for f in files})


if __name__ == "__main__":
    unittest.main()

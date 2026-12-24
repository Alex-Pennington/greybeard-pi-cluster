"""Intake watch: a mocked gh, a fake ledger, a scratch state file. No network, no real ledger."""
import io
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import intake

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
REPO = "repos/" + intake.REPO
T0 = 1797900000
OWN_FOOTER = "\n\n\U0001F916 Generated with [Claude Code](https://claude.com/claude-code)"


def pr(number, sha, title="A workload", login="submitter"):
    return dict(number=number, title=title, html_url="https://github.com/%s/pull/%d" % (intake.REPO, number),
                head=dict(sha=sha), user=dict(login=login))


def issue(number, title="A request", is_pr=False):
    row = dict(number=number, title=title, html_url="https://github.com/%s/issues/%d" % (intake.REPO, number),
               user=dict(login="asker"))
    if is_pr:
        row["pull_request"] = {}
    return row


def comment(ident, number, created, body="Looks right?", review=False, login="reviewer"):
    parent = "https://api.github.com/%s/%s/%d" % (REPO, "pulls" if review else "issues", number)
    row = dict(id=ident, body=body, created_at=intake.iso(created), user=dict(login=login),
               html_url="https://github.com/%s/issues/%d#issuecomment-%d" % (intake.REPO, number, ident))
    row["pull_request_url" if review else "issue_url"] = parent
    return row


class FakeGitHub:
    """Answers the paths intake.fetch asks for from a small model of the repository."""
    def __init__(self):
        self.pulls, self.issues, self.files = [], [], {}
        self.comments, self.review_comments = [], []
        self.calls = []
        self.down = None

    def __call__(self, path):
        self.calls.append(path)
        if self.down:
            raise intake.Unavailable(self.down)
        if path.startswith(REPO + "/pulls?"):
            return list(self.pulls)
        if path.startswith(REPO + "/issues?"):
            return list(self.issues) + [issue(p["number"], is_pr=True) for p in self.pulls]
        match = re.fullmatch(re.escape(REPO) + r"/pulls/(\d+)/files\?per_page=100", path)
        if match:
            return [dict(filename=name) for name in self.files[int(match[1])]]
        since = intake.epoch(path.split("since=")[1].split("&")[0]) if "since=" in path else None
        if path.startswith(REPO + "/issues/comments?"):
            return [c for c in self.comments if intake.epoch(c["created_at"]) >= since]
        if path.startswith(REPO + "/pulls/comments?"):
            return [c for c in self.review_comments if intake.epoch(c["created_at"]) >= since]
        raise AssertionError("unexpected path " + path)


class Ledger:
    def __init__(self):
        self.jobs = {}

    def add(self, number, status, failure=None, workload="mars-suite/modem-110-short", **more):
        ident = "%019d-%012x" % (number, number)
        self.jobs[ident] = dict(id=ident, status=status, workload=workload, failure=failure, **more)
        return ident

    def ids(self):
        return sorted(self.jobs)

    def get(self, ident):
        if self.jobs[ident] is None:
            raise ValueError("unreadable")
        return self.jobs[ident]


class Scratch(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.path = Path(scratch.name) / "state" / "intake.json"
        self.hub, self.ledger = FakeGitHub(), Ledger()
        self.out = io.StringIO()
        quiet = patch("sys.stdout", self.out)
        quiet.start()
        self.addCleanup(quiet.stop)

    def poll(self, at):
        return intake.poll(self.path, get=self.hub, spool=self.ledger, now=at)

    def state(self):
        return json.loads(self.path.read_text())

    def pending(self):
        return [(p["kind"], p["number"]) for p in self.state()["pending"]]

    def baseline(self):
        self.hub.pulls = [pr(32, "a" * 40)]
        self.hub.files = {32: ["workloads/m110a/job.yaml"]}
        self.hub.issues = [issue(31), issue(13)]
        self.ledger.add(1, "failed", "old fault")
        self.assertEqual(self.poll(T0), 0)
        self.out.truncate(0)
        self.out.seek(0)


class Polling(Scratch):
    def test_first_run_is_a_baseline_with_open_workload_prs_pending(self):
        self.baseline()
        state = self.state()
        self.assertEqual(self.pending(), [("pr", 32)])
        self.assertEqual(state["pending"][0]["head_sha"], "a" * 40)
        self.assertEqual(state["pending"][0]["status"], "new")
        self.assertEqual(sorted(state["seen"]["issues"]), [13, 31])
        self.assertEqual([f["status"] for f in state["failures"]], ["baseline"])
        self.assertEqual(state["baseline_at"], intake.iso(T0))
        for field in ("number", "kind", "title", "url", "first_seen", "head_sha", "status"):
            self.assertIn(field, state["pending"][0])

    def test_new_issue_and_new_workload_pr_are_pending_once(self):
        self.baseline()
        self.hub.issues.append(issue(34, "WID 0 integrity replay"))
        self.hub.pulls.append(pr(33, "b" * 40))
        self.hub.files[33] = ["workloads/wid0/job.yaml", "README.md"]
        self.poll(T0 + 300)
        self.poll(T0 + 600)
        self.assertEqual(self.pending(), [("pr", 32), ("pr", 33), ("issue", 34)])
        log = self.out.getvalue()
        self.assertIn("intake: new issue #34", log)
        self.assertIn("intake: new pull request #33 head bbbbbbbbbbbb", log)
        self.assertEqual(log.count("new issue #34"), 1)
        self.assertIn("intake: ok: 2 new, 0 new failed, 3 pending", log)
        self.assertIn("intake: ok: 0 new, 0 new failed, 3 pending", log)

    def test_a_pr_that_does_not_touch_workloads_is_ignored(self):
        self.baseline()
        self.hub.pulls.append(pr(40, "c" * 40))
        self.hub.files[40] = ["viewer/server.py", "docs/workloads.md"]
        self.poll(T0 + 300)
        self.assertEqual(self.pending(), [("pr", 32)])
        self.assertEqual(self.state()["seen"]["prs"]["40"], dict(sha="c" * 40, workloads=False))

    def test_files_are_read_once_per_head(self):
        self.baseline()
        self.hub.calls.clear()
        self.poll(T0 + 300)
        self.assertFalse([c for c in self.hub.calls if "/files" in c])
        self.hub.pulls[0] = pr(32, "d" * 40)
        self.poll(T0 + 600)
        self.assertEqual(len([c for c in self.hub.calls if "/pulls/32/files" in c]), 1)

    def test_an_updated_pr_after_handling_is_pending_again(self):
        self.baseline()
        self.assertEqual(intake.done("32", self.path, now=T0 + 10), 1)
        self.hub.pulls[0] = pr(32, "e" * 40)
        self.poll(T0 + 300)
        self.assertEqual(self.pending(), [("pr", 32)])
        self.assertEqual(self.state()["pending"][0]["head_sha"], "e" * 40)
        self.assertIn("(updated)", self.out.getvalue())

    def test_an_update_while_pending_carries_the_head_and_keeps_first_seen(self):
        self.baseline()
        self.hub.pulls[0] = pr(32, "f" * 40, title="Renamed")
        self.poll(T0 + 300)
        [entry] = self.state()["pending"]
        self.assertEqual((entry["head_sha"], entry["title"]), ("f" * 40, "Renamed"))
        self.assertEqual(entry["first_seen"], intake.iso(T0))
        self.assertEqual(entry["updated"], intake.iso(T0 + 300))

    def test_remote_text_is_one_printable_line(self):
        self.baseline()
        self.hub.issues.append(issue(35, "Title\x1b[31m\nwith\tcontrol" + "x" * 300))
        self.poll(T0 + 300)
        title = self.state()["pending"][-1]["title"]
        self.assertNotRegex(title, r"[\x00-\x1f]")
        self.assertLessEqual(len(title), intake.TITLE_MAX)


class Comments(Scratch):
    def test_comments_are_filtered_and_deduplicated(self):
        self.baseline()
        at = T0 + 100
        self.hub.pulls.append(pr(50, "9" * 40))
        self.hub.files[50] = ["provision/x.py"]   # not a workload PR: its comments are ignored
        self.hub.comments = [
            comment(1, 31, at),                                   # open issue: counts
            comment(2, 32, at, body="Verified." + OWN_FOOTER, login="Alex-Pennington"),    # own: excluded
            comment(7, 31, at, body="Quoted." + OWN_FOOTER),      # anyone else with the footer: counts
            comment(3, 50, at),                                   # non-workload PR: excluded
            comment(4, 99, at),                                   # closed or unknown: excluded
            comment(5, 31, T0 - 3600),                            # older than the window: excluded
        ]
        self.hub.review_comments = [comment(6, 32, at, review=True)]  # review comment on a workload PR
        self.poll(T0 + 300)
        self.poll(T0 + 600)  # the overlap re-reads id 1 and 6; they are not new again
        got = [(p["kind"], p["number"], p.get("comment_id")) for p in self.state()["pending"]]
        self.assertEqual(got, [("pr", 32, None), ("comment", 31, 1), ("comment", 31, 7), ("comment", 32, 6)])
        self.assertIn("by reviewer", self.out.getvalue())

    def test_an_edited_old_comment_is_not_new(self):
        """GitHub's since= filters by update time, so an edit returns an old comment: its creation decides."""
        self.baseline()
        old = comment(8, 31, T0 - 7200)
        real = self.hub.__call__
        self.assertEqual(intake.poll(self.path, get=lambda path: [old] if "issues/comments" in path else real(path),
                                     spool=self.ledger, now=T0 + 300), 0)
        self.assertEqual(self.pending(), [("pr", 32)])

    def test_the_baseline_reads_no_comment_history(self):
        self.hub.comments = [comment(1, 31, T0 - 60)]
        self.hub.issues = [issue(31)]
        self.poll(T0)
        self.assertFalse([c for c in self.hub.calls if "comments" in c])
        self.assertEqual(self.state()["comments_since"], T0)

    def test_done_clears_a_comment_with_its_issue(self):
        self.baseline()
        self.hub.comments = [comment(7, 31, T0 + 100)]
        self.poll(T0 + 300)
        self.assertEqual(intake.done("31", self.path, now=T0 + 400), 1)
        self.assertEqual(self.pending(), [("pr", 32)])
        self.assertEqual(self.state()["handled"][-1]["comment_id"], 7)


class Failures(Scratch):
    def test_a_closed_thread_clears_its_items(self):
        self.baseline()
        self.hub.comments = [comment(7, 32, T0 + 200), comment(8, 31, T0 + 200)]
        self.poll(T0 + 300)
        self.assertEqual(self.pending(), [("pr", 32), ("comment", 32), ("comment", 31)])
        self.hub.pulls = []     # merged or closed
        self.poll(T0 + 600)
        self.assertEqual(self.pending(), [("comment", 31)])
        self.assertEqual([h["status"] for h in self.state()["handled"]], ["closed", "closed"])
        self.assertIn("closed on GitHub, no longer pending: #32", self.out.getvalue())

    def test_an_outage_clears_nothing(self):
        self.baseline()
        self.hub.down = "gh exit 1"
        self.poll(T0 + 300)
        self.assertEqual(self.pending(), [("pr", 32)])

    def test_the_timers_own_comments_are_not_news(self):
        self.baseline()
        owner = intake.REPO.split("/")[0]
        self.hub.comments = [comment(7 + n, 31, T0 + 200, body="End of job\n\n" + mark, login=owner)
                             for n, mark in enumerate(intake.TIMERS)]
        self.hub.comments.append(comment(20, 31, T0 + 200, body=intake.TIMERS[0]))  # quoted by someone else
        self.poll(T0 + 300)
        self.assertEqual([p.get("comment_id") for p in self.state()["pending"]], [None, 20])

    def test_the_timer_footers_are_the_timers_own(self):
        import desk
        import endreport
        self.assertTrue(endreport.FOOTER.startswith(intake.TIMERS[0]))
        self.assertTrue(desk.RELAY_FOOTER.startswith(intake.TIMERS[1]))

    def test_a_later_completed_request_settles_a_failure(self):
        self.baseline()
        failed = self.ledger.add(5, "failed", "InvalidEvidence")
        other = self.ledger.add(6, "failed", "InvalidEvidence", workload="mars-suite/other")
        self.ledger.add(4, "completed")     # an earlier success settles nothing
        self.poll(T0 + 300)
        self.assertEqual([f["status"] for f in self.state()["failures"]], ["baseline", "new", "new"])
        self.ledger.jobs["%019d-%012x" % (7, 7)] = None     # an unreadable record is passed over
        later = self.ledger.add(8, "completed")
        self.poll(T0 + 600)
        status = {f["id"]: f for f in self.state()["failures"]}
        self.assertEqual((status[failed]["status"], status[failed]["completed_by"]), ("superseded", later))
        self.assertEqual(status[other]["status"], "new")

    def test_a_failed_request_is_recorded_once(self):
        self.baseline()
        self.ledger.add(2, "interrupted", "operator stop")
        third = self.ledger.add(3, "failed", "InvalidEvidence", issue=31)
        self.ledger.jobs["%019d-%012x" % (4, 4)] = None   # unreadable: skipped, not fatal
        self.ledger.add(5, "running")
        self.poll(T0 + 300)
        self.poll(T0 + 600)
        failures = self.state()["failures"]
        self.assertEqual([(f["id"][-1], f["status"]) for f in failures], [("1", "baseline"), ("3", "new")])
        self.assertEqual(failures[1]["issue"], 31)
        self.assertEqual(self.out.getvalue().count("new failed request " + third), 1)
        self.assertIn("ok: 0 new, 1 new failed, 2 pending", self.out.getvalue())
        # A request that fails later is recorded then.
        self.ledger.jobs["%019d-%012x" % (5, 5)]["status"] = "failed"
        self.poll(T0 + 900)
        self.assertEqual(len(self.state()["failures"]), 3)

    def test_done_marks_a_failure_handled(self):
        self.baseline()
        third = self.ledger.add(3, "failed", "x")
        self.poll(T0 + 300)
        self.assertEqual(intake.done(third, self.path, now=T0 + 400), 1)
        self.assertEqual(intake.done(third, self.path, now=T0 + 500), 0)
        self.assertEqual(intake.listing(self.path)["failures"], [])
        self.poll(T0 + 600)
        self.assertEqual(self.state()["failures"][-1]["status"], "handled")

    def test_failures_are_read_while_github_is_down(self):
        self.baseline()
        self.hub.down = "gh exit 1: HTTP 403: API rate limit exceeded"
        self.ledger.add(3, "failed", "x")
        self.assertEqual(self.poll(T0 + 300), 0)
        self.assertEqual(self.state()["failures"][-1]["status"], "new")


class Robust(Scratch):
    def test_an_outage_keeps_state_and_exits_0(self):
        self.baseline()
        before = self.state()
        self.hub.down = "gh exit 1: HTTP 503"
        self.hub.issues.append(issue(36))
        self.assertEqual(self.poll(T0 + 300), 0)
        after = self.state()
        self.assertEqual(after["seen"], before["seen"])
        self.assertEqual(after["pending"], before["pending"])
        self.assertEqual(after["comments_since"], T0)
        self.assertEqual(after["last_ok"], intake.iso(T0))
        self.assertIn("HTTP 503", after["last_error"]["reason"])
        self.assertIn("GitHub unavailable, state kept", self.out.getvalue())
        self.hub.down = None
        self.poll(T0 + 600)
        self.assertIn(("issue", 36), self.pending())
        self.assertIsNone(self.state()["last_error"])

    def test_a_half_answered_poll_changes_nothing(self):
        self.baseline()
        before = self.state()
        self.hub.issues.append(issue(37))
        real = self.hub.__call__

        def flaky(path):
            if "comments" in path:
                raise intake.Unavailable("timeout")
            return real(path)
        self.assertEqual(intake.poll(self.path, get=flaky, spool=self.ledger, now=T0 + 300), 0)
        self.assertEqual(self.state()["seen"], before["seen"])

    def test_an_odd_reply_is_an_outage_not_a_crash(self):
        self.baseline()
        self.assertEqual(intake.poll(self.path, get=lambda path: [{"no": "fields"}], spool=self.ledger,
                                     now=T0 + 300), 0)
        self.assertIn("unexpected reply", self.state()["last_error"]["reason"])

    def test_no_baseline_is_written_without_github(self):
        self.hub.down = "network"
        self.ledger.add(1, "failed", "old")
        self.assertEqual(self.poll(T0), 0)
        self.assertFalse(self.path.exists())

    def test_no_baseline_is_written_without_the_ledger(self):
        class Broken:
            def ids(self):
                raise OSError("pool")
        self.hub.issues = [issue(31)]
        self.assertEqual(intake.poll(self.path, get=self.hub, spool=Broken(), now=T0), 0)
        self.assertFalse(self.path.exists())
        self.assertIn("ledger unreadable: OSError", self.out.getvalue())

    def test_a_damaged_state_file_is_left_alone(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_text("{not json")
        self.assertEqual(self.poll(T0), 1)
        self.assertEqual(self.path.read_text(), "{not json")

    def test_state_round_trip_and_atomic_write(self):
        self.baseline()
        state = intake.load(self.path)
        intake.save(state, self.path)
        self.assertEqual(intake.load(self.path), state)
        self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o600)
        with patch.object(intake.os, "replace", side_effect=OSError("disk")):
            with self.assertRaises(OSError):
                intake.save(dict(state, pending=[]), self.path)
        self.assertEqual(intake.load(self.path), state)  # the old file is whole
        self.assertEqual(sorted(p.name for p in self.path.parent.iterdir()), ["intake.json", "intake.json.lock"])

    def test_gh_reports_a_failure_without_its_output(self):
        done = subprocess.CompletedProcess([], 1, b"", b"HTTP 403: API rate limit exceeded\n")
        with patch.object(intake.subprocess, "run", return_value=done) as run:
            with self.assertRaises(intake.Unavailable) as caught:
                intake.gh(REPO + "/pulls?state=open")
        self.assertIn("rate limit", str(caught.exception))
        argv = run.call_args[0][0]
        self.assertEqual(argv[:4], ["gh", "api", "--method", "GET"])
        self.assertNotIn("-X", argv)
        pages = subprocess.CompletedProcess([], 0, b"[[{\"a\":1}],[{\"a\":2}]]", b"")
        with patch.object(intake.subprocess, "run", return_value=pages):
            self.assertEqual(intake.gh("x"), [{"a": 1}, {"a": 2}])
        with patch.object(intake.subprocess, "run", side_effect=subprocess.TimeoutExpired("gh", 60)):
            with self.assertRaises(intake.Unavailable):
                intake.gh("x")


class Cli(Scratch):
    def test_list_and_done(self):
        self.baseline()
        with patch.object(intake, "STATE", self.path), \
                patch.object(intake.poll, "__defaults__", (self.path, self.hub, self.ledger, None)), \
                patch.object(intake.done, "__defaults__", (self.path, None)), \
                patch.object(intake.listing, "__defaults__", (self.path,)):
            self.out.truncate(0)
            self.out.seek(0)
            self.assertEqual(intake.main(["list"]), 0)
            listed = json.loads(self.out.getvalue())
            self.assertEqual([p["number"] for p in listed["pending"]], [32])
            self.assertEqual(intake.main(["done", "32"]), 0)
            self.assertEqual(intake.main(["done", "32"]), 1)   # nothing left to mark
            with self.assertRaises(SystemExit), patch("sys.stderr", io.StringIO()):
                intake.main(["done", "not-a-number"])
        self.assertEqual(self.pending(), [])

    def test_fleet_routes_intake_to_this_module(self):
        fleet = (ROOT / "fleet").read_text()
        self.assertIn('if [ "${1-}" = intake ]', fleet)
        self.assertIn("provision/intake.py", fleet)
        self.assertLess(fleet.index("provision/intake.py"), fleet.index("provision/manage.py"))


class Boundaries(unittest.TestCase):
    def test_no_pin_reads_the_watcher(self):
        import general_job
        import manage
        import x86_general
        for files in (general_job.CODE, general_job.WORKER, manage.POLICY, x86_general.PIN_FILES,
                      x86_general.WORKER_FILES):
            self.assertFalse([name for name in files if "intake" in name], files)

    def test_detection_only(self):
        """The only process it starts is `gh api --method GET`; it reads the ledger with ids() and get()."""
        text = (HERE / "intake.py").read_text()
        self.assertEqual(text.count("subprocess.run("), 1)
        self.assertEqual(set(re.findall(r"ledger\.(\w+)\(", text)), {"ids", "get"})  # reads only
        for forbidden in ("enqueue(", "spool.save", "import general_job", "\"git\"", "POST", "PATCH", "PUT",
                          "DELETE", "GH_TOKEN", "auth token"):
            self.assertFalse(forbidden in text, forbidden)

    def test_unit_templates(self):
        unit = (HERE / "systemd" / "greybeard-intake.service.in").read_text()
        timer = (HERE / "systemd" / "greybeard-intake.timer").read_text()
        self.assertIn("Type=oneshot", unit)
        self.assertIn("ExecStart=/usr/bin/python3 -B @ROOT@/provision/intake.py poll", unit)
        timeout = int(re.search(r"TimeoutStartSec=(\d+)", unit)[1])
        self.assertLess(timeout, 300)   # a run ends before the next is due
        for line in ("OnBootSec=", "OnUnitActiveSec=5min", "Persistent=true", "WantedBy=timers.target"):
            self.assertIn(line, timer)


if __name__ == "__main__":
    unittest.main()

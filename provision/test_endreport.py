"""Offline tests for the end reports: a scratch ledger read through the real spool module; gh is replaced."""
import contextlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import zipfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import autoqueue  # noqa: E402
import desk  # noqa: E402
import endreport as er  # noqa: E402
import general_job  # noqa: E402
import intake  # noqa: E402
import spool  # noqa: E402

T0 = 1_800_000_000
NAME = "mars-suite/hf-phase4-x86"
PRIVATE = "gb-0123456789ab"     # a board name in every receipt
HOME = 60


def rid(number):
    return "%019d-%012x" % (number, number)


class Base(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        base = Path(scratch.name)
        self.pool = base / "pool"
        (self.pool / "requests").mkdir(parents=True)
        self.path, self.desk_path = base / "state" / "endreport.json", base / "state" / "desk.json"
        patch = mock.patch.object(spool, "POOL", self.pool)
        patch.start()
        self.addCleanup(patch.stop)
        self.issues = {NAME: 7, "a/b": 8}
        self.threads = {}               # thread -> comments that are there
        self.posts, self.tried, self.gets = [], [], []
        self.home = dict(state="open", pull_request={}, user=dict(login=desk.OWNER))
        self.broken = set()             # threads that refuse posts
        self.lands = False              # a refused post lands anyway
        self.down = False
        self.now = T0
        self.ident = 1000

    # -- the ledger
    def job(self, number, status="running", name=NAME, **more):
        row = dict(id=rid(number), status=status, workload=name, runner="general", attempts=1,
                   created=T0 - 100, started=T0 + 0.5)
        if status in spool.DONE:
            row["finished"] = T0 + 7200
        row.update(more)
        folder = self.pool / "requests" / rid(number)
        folder.mkdir(exist_ok=True)
        (folder / "job").write_text(json.dumps(row))
        return rid(number)

    def receipt(self, number, task, code=0, wall=1800, attempt=1, raw=None, **more):
        folder = self.pool / "jobs" / ("%s-%d" % (rid(number), attempt)) / "accepted"
        folder.mkdir(parents=True, exist_ok=True)
        file = folder / (more.pop("stem", None) or general_job.key(task))
        file = file.with_suffix(".zip")
        if raw is not None:
            file.write_bytes(raw)
            return file
        with zipfile.ZipFile(file, "w") as z:
            z.writestr("attempt/exit", "%s\n" % code)
            z.writestr("attempt/result.json", "RAW-RESULT")
            z.writestr("metrics.json", json.dumps(dict(dict(task=task, wall=wall, exit=0, name=PRIVATE), **more)))
        return file

    # -- GitHub
    def get(self, path):
        self.gets.append(path)
        if self.down:
            raise intake.Unavailable("gh exit 1")
        single = re.fullmatch(r"repos/%s/issues/(\d+)" % re.escape(er.REPO), path)
        if single:
            return [self.home]
        listed = re.fullmatch(r"repos/%s/issues/(\d+)/comments\?per_page=100" % re.escape(er.REPO), path)
        return list(self.threads.get(int(listed[1]), []))

    def say(self, number, body, login=desk.OWNER):
        """A comment as GitHub lists it; the timer's own go through gh's login, which is the owner's."""
        self.ident += 1
        row = dict(id=self.ident, body=body, user=dict(login=login), created_at=intake.iso(self.now),
                   html_url="https://github.com/%s/issues/%d#issuecomment-%d" % (er.REPO, number, self.ident),
                   issue_url="https://api.github.com/repos/%s/issues/%d" % (er.REPO, number))
        self.threads.setdefault(number, []).append(row)
        return row["html_url"]

    def send(self, number, body):
        self.tried.append(number)
        refused = self.down or number in self.broken
        if not refused or self.lands:
            self.say(number, body)
            self.posts.append((number, body))
        if refused:
            raise intake.Unavailable("gh exit 1")

    def open_questions(self):
        """URLs of the questions the real desk sees as open now."""
        every = [row for rows in self.threads.values() for row in rows]
        rows = desk.collect(lambda path: [] if "/pulls/" in path else every, self.now)
        return [row["url"] for row in desk.open_questions(rows, self.now, T0)]

    def poll(self, after=300, code=0, **more):
        self.now += after
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            got = er.poll(self.path, **dict(dict(get=self.get, send=self.send, ledger=spool, pool=self.pool,
                                                 issues=lambda: self.issues, desk_path=self.desk_path,
                                                 now=self.now), **more))
        self.assertEqual(got, code, out.getvalue())
        return out.getvalue()

    def state(self):
        return json.loads(self.path.read_text())

    def on(self, number):
        """End comments on a thread."""
        return [body for thread, body in self.posts if thread == number and body.startswith("End of job")]

    def asked(self, number):
        """Questions on a thread."""
        return [body for thread, body in self.posts if thread == number and body.startswith("Question for Tyr:")]


class Owed(Base):
    def test_baseline_is_never_reported(self):
        self.job(1, "completed")
        self.job(2, "failed", failure="InvalidEvidence")
        for _ in range(3):
            self.poll()
        self.assertEqual(self.posts, [])
        self.assertEqual(self.state()["baseline"], [rid(1), rid(2)])

    def test_unfinished_on_the_first_run_is_reported_once(self):
        for number, state in enumerate(("completed", "failed", "interrupted"), 1):
            self.job(number)
        self.poll()
        self.assertEqual(self.posts, [])
        for number, state in enumerate(("completed", "failed", "interrupted"), 1):
            self.job(number, state, failure="operator stop")
        for _ in range(30):
            self.poll()
        self.assertEqual(len(self.on(7)), 3)
        for body, state in zip(self.on(7), ("completed", "failed", "interrupted")):
            self.assertIn("- Final state: %s\n" % state, body)
        self.assertEqual((len(self.asked(7)), self.posts[-1][1]), (1, self.asked(7)[0]))
        self.assertEqual([thread for thread, _ in self.posts], [7] * 4)

    def test_appeared_and_ended_between_two_polls(self):
        self.poll()
        self.job(5, "completed")
        self.poll()
        self.assertEqual(len(self.on(7)), 1)

    def test_soaks_and_other_runners_are_not_owed(self):
        self.poll()
        self.job(1, "completed", soak=True)
        self.job(2, "completed", runner=None)
        self.poll()
        self.assertEqual(self.posts, [])

    def test_a_requeue_is_not_an_end(self):
        self.job(1)
        self.poll()
        self.job(1, "interrupted", failure="reviewed build changed")    # stopped, about to be requeued
        self.poll()
        self.job(1, "interrupted", failure="reviewed build changed", requeued_to=rid(2))
        self.job(2, requeued_from=rid(1))
        self.poll()
        self.assertEqual(self.posts, [])
        self.job(2, "completed", requeued_from=rid(1))
        self.poll()
        self.assertEqual(len(self.on(7)), 1)
        self.assertIn(rid(2), self.on(7)[0])
        self.assertNotIn(rid(1), self.on(7)[0] + self.asked(7)[0])

    def test_a_requeue_pending_on_the_first_run_is_no_baseline(self):
        self.job(1, "interrupted", failure="controller restart limit")
        self.poll()
        self.job(1, "interrupted", failure="controller restart limit", not_requeued="the workload is not registered")
        self.poll()
        self.assertEqual(len(self.on(7)), 1)

    def test_end_time_not_recorded(self):
        self.poll()
        self.job(1, "interrupted", failure="reviewed build changed", not_requeued="x", finished=None)
        self.poll()
        self.assertIn("- End (UTC): not recorded; noticed " + intake.iso(self.now), self.on(7)[0])

    def test_unreadable_record_stops_nobody(self):
        bad = self.job(1)
        (self.pool / "requests" / bad / "job").write_text("{")
        old = self.job(2)
        (self.pool / "requests" / old / "job").write_text("{")
        self.poll()
        self.job(2, "completed", finished=T0 - 50)      # it had ended before the first run
        self.job(3, "completed")
        self.poll()
        self.assertEqual(len(self.on(7)), 1)
        self.job(1, "completed")
        self.poll()
        self.assertEqual(len(self.on(7)), 2)
        self.assertIn(rid(2), self.state()["baseline"])


class Counts(Base):
    def count(self, number=1, **more):
        with contextlib.redirect_stdout(io.StringIO()):
            return er.count(spool.get(rid(number)), self.pool, **more)

    def test_counts_exit_codes_and_hours(self):
        self.job(1, "completed")
        self.receipt(1, "t1", 0, 1800)
        self.receipt(1, "t2", 1, 3600)
        self.receipt(1, "t3", 0, 1800.0)
        got = self.count()
        self.assertEqual((got["tasks"], dict(got["exits"]), got["seconds"], got["unreadable"], got["carried"]),
                         (3, {0: 2, 1: 1}, 7200, 0, 0))

    def test_only_the_last_attempt_and_unique_tasks(self):
        self.job(1, "completed", attempts=2)
        self.receipt(1, "old", 1, attempt=1)
        self.receipt(1, "t1", 0, attempt=2)
        self.receipt(1, "t1", 0, attempt=2, stem="f" * 32)
        got = self.count()
        self.assertEqual((got["tasks"], dict(got["exits"]), got["seconds"]), (1, {0: 1}, 1800))

    def test_carried_results_are_counted_once_and_named(self):
        self.job(1, "interrupted", failure="operator stop")
        self.job(2, "completed")
        source = self.receipt(1, "t1")
        self.receipt(2, "t2")
        root = self.pool / "jobs" / (rid(2) + "-1")
        os.link(source, root / "accepted" / source.name)
        (root / "carried").write_text(json.dumps(dict(tasks={source.stem: rid(1)}, sources=[rid(1)], refused={})))
        got = self.count(2)
        self.assertEqual((got["tasks"], got["carried"]), (2, 1))
        body = er.end_body(dict(workload=NAME, state="completed", noticed=T0, comment=er.comment("x")),
                           spool.get(rid(2)), got)
        self.assertIn("- Accepted tasks: 2, of which 1 carried over from earlier requests", body)

    def test_unreadable_receipts_are_counted_as_such(self):
        self.job(1, "completed")
        self.receipt(1, "good")
        self.receipt(1, "not a zip", raw=b"x")
        self.receipt(1, "no exit code", code="abc")
        self.receipt(1, "nan", wall=float("nan"))
        self.receipt(1, "bool", wall=True)
        self.receipt(1, "long exit", code="1" * 200)
        link = self.receipt(1, "good").with_name("e" * 32 + ".zip")
        link.symlink_to(self.receipt(1, "good"))
        os.mkfifo(link.with_name("d" * 32 + ".zip"))
        with mock.patch.object(er, "METRICS_BYTES", 5000):
            self.receipt(1, "big", pad="x" * 6000)
            got = self.count()
        self.assertEqual((got["tasks"], got["unreadable"]), (1, 8))

    def test_only_two_members_are_read(self):
        self.job(1, "completed")
        self.receipt(1, "t1")
        real, names = er.member, []
        with mock.patch.object(er, "member", lambda a, n, limit: names.append(n) or real(a, n, limit)):
            self.count()
        self.assertEqual(names, ["attempt/exit", "metrics.json"])

    def test_unavailable(self):
        self.job(1, "completed")
        self.assertIsNone(self.count())             # no folder
        self.receipt(1, "t", raw=b"x")
        self.assertIsNone(self.count())             # nothing in it can be read
        self.receipt(1, "t2")
        ticks = iter((0, 10_000, 10_000, 10_000))
        self.assertIsNone(self.count(clock=lambda: next(ticks)))
        self.job(2, "interrupted", attempts=0)
        self.assertEqual(self.count(2)["tasks"], 0)

    def test_unavailable_counts_still_report(self):
        self.poll()
        self.job(1, "completed")
        self.poll()
        self.assertIn("Counts are unavailable", self.on(7)[0])
        self.assertIn("- Start (UTC): 2027-01-15T08:00:00Z\n- End (UTC): 2027-01-15T10:00:00Z", self.on(7)[0])


class Text(Base):
    def both(self, name=NAME):
        self.issues[name] = 7
        self.poll()
        self.job(1, "completed", name=name, failure_reason=PRIVATE)
        self.receipt(1, "t1")
        self.receipt(1, "t2", 1)
        self.poll()
        return self.on(7)[0], self.asked(7)[0]

    def test_exact_texts(self):
        end, question = self.both()
        self.assertEqual(end, """End of job

- Workload: `mars-suite/hf-phase4-x86`
- Request: `0000000000000000001-000000000001`
- Final state: completed
- Start (UTC): 2027-01-15T08:00:00Z
- End (UTC): 2027-01-15T10:00:00Z
- Accepted tasks: 2
- Accepted tasks per exit code: exit 0: 1, exit 1: 1
- Compute time of the accepted tasks: 1.0 hours in total

A non-zero exit code can be a valid scientific result. The verifier accepted every task counted here.

Posted by the Greybeard end-report timer (greybeard-endreport.timer)

<!-- greybeard-endreport request 0000000000000000001-000000000001 -->""")
        self.assertEqual(question, """Question for Tyr: please write the detailed end report of each request listed here and post it in this thread. How to write it: https://github.com/Alex-Pennington/greybeard-pi-cluster/blob/main/MANAGEMENT.md#end-reports

- Workload `mars-suite/hf-phase4-x86`, request `0000000000000000001-000000000001`, issue #7

Posted by the Greybeard end-report timer (greybeard-endreport.timer)

<!-- greybeard-endreport question 0000000000000000001-000000000001 -->""")

    def test_no_reader_mistakes_them(self):
        for name in (NAME, "cloud-review/changes-needed", "tyr/question-for-tyr"):
            with self.subTest(name):
                self.setUp()
                end, question = self.both(name)
                for body in (end, question):
                    self.assertFalse(autoqueue.like_review(body))
                    self.assertIsNone(autoqueue.REVIEW.search(body))
                    self.assertIsNone(autoqueue.verdict(body)[0])
                    self.assertNotIn(desk.RELAY_FOOTER, body)
                    self.assertNotIn(PRIVATE, body)
                    self.assertNotIn("RAW-RESULT", body)
                    self.assertNotIn(str(self.pool), body)
                for pattern in (desk.QUESTION, desk.ANSWER, desk.ACK, desk.CHANGES):
                    self.assertIsNone(pattern.match(end))
                self.assertTrue(desk.QUESTION.match(question))
                for pattern in (desk.ANSWER, desk.ACK, desk.CHANGES):
                    self.assertIsNone(pattern.match(question))

    def test_the_desk_sees_an_open_question(self):
        self.both()
        self.now += 900
        self.assertEqual(self.open_questions(), [self.threads[7][1]["html_url"]])

    def test_strict_workload_names(self):
        self.poll()
        self.job(1, "completed", name="evil`\nTyr: @someone")
        self.poll()
        self.assertEqual([thread for thread, _ in self.posts], [HOME])
        self.assertNotIn("evil", self.asked(HOME)[0])
        self.assertIn(rid(1), self.asked(HOME)[0])

    def test_guide_link_has_its_section(self):
        text = (HERE.parent / "MANAGEMENT.md").read_text()
        self.assertTrue(er.GUIDE.endswith("#end-reports"))
        self.assertEqual(text.count("\n## End reports\n"), 1)


class Question(Base):
    def test_one_an_hour_with_all_that_ended_since(self):
        self.poll()
        self.job(1, "completed")
        self.poll()
        asked = self.now
        for number in (2, 3):
            self.job(number, "completed")
            self.poll()
        self.assertEqual(len(self.asked(7)), 1)
        while self.now < asked + 3300:
            self.poll()
        self.assertEqual(len(self.asked(7)), 1)
        self.poll()
        self.assertEqual(len(self.asked(7)), 2)
        self.assertNotIn(rid(1), self.asked(7)[1])
        self.assertTrue(rid(2) in self.asked(7)[1] and rid(3) in self.asked(7)[1])
        self.assertEqual(self.on(HOME) + self.asked(HOME), [])

    def test_waits_for_an_open_home_thread(self):
        self.poll()
        self.job(1, "completed", name="new/one")
        self.job(2, "completed")
        good = self.home
        for bad in (dict(good, state="closed"), dict(state="open", user=good["user"]),
                    dict(good, user=dict(login="other"))):
            self.home = bad
            self.poll()
            self.assertEqual(self.posts and self.asked(HOME), [])
        self.assertEqual(self.state()["home_thread"], "closed")
        self.assertEqual(self.state()["questions"][rid(1)]["tries"], 0)     # waiting is no try
        self.assertEqual((len(self.on(7)), len(self.asked(7))), (1, 1))     # an issue is not held by it
        self.home = good
        self.poll()
        self.assertEqual(len(self.asked(HOME)), 1)
        self.assertNotIn(rid(2), self.asked(HOME)[0])

    def test_home_comes_from_the_desk_state_unchanged(self):
        self.desk_path.parent.mkdir()
        self.desk_path.write_text(json.dumps(dict(version=desk.VERSION, home_pr=77)))
        before = self.desk_path.read_bytes()
        self.poll()
        self.job(1, "completed", name="new/one")
        self.poll()
        self.assertEqual(len(self.asked(77)), 1)
        self.assertEqual(self.desk_path.read_bytes(), before)
        self.desk_path.write_text("{")
        self.job(2, "completed", name="new/one")
        self.poll(after=4000)
        self.assertEqual((len(self.asked(77)), self.asked(HOME)), (1, []))     # damaged: it waits, it does not guess

    def test_no_issue_entry(self):
        self.poll()
        self.job(1, "completed", name="new/one")
        self.poll()
        self.assertEqual([thread for thread, _ in self.posts], [HOME])
        self.assertIn("- Workload `new/one`, request `%s`, no issue number: GENERAL_ISSUES has no entry" % rid(1),
                      self.asked(HOME)[0])

    def test_an_unreadable_map_is_not_a_missing_entry(self):
        self.poll()
        self.job(1, "completed")
        self.poll(issues=mock.Mock(side_effect=ValueError("GENERAL_ISSUES")))
        self.assertEqual(self.posts, [])
        self.poll()
        self.assertEqual([thread for thread, _ in self.posts], [7, 7])

    def test_the_real_map(self):
        known = er.issue_map()
        self.assertEqual(known["mars-suite/modem-110-short"], 1)
        self.assertTrue(set(general_job.REGISTRY) <= set(known))


class Posting(Base):
    def test_sending_is_saved_before_the_post(self):
        self.poll()
        self.job(1, "completed")
        seen = []

        def send(number, body):
            state = self.state()
            question = body.startswith("Question")
            record = state["questions"][rid(1)] if question else state["reports"][rid(1)]["comment"]
            seen.append((question, number, record["status"], record["thread"]))
        self.poll(send=send)
        self.assertEqual(seen, [(False, 7, "sending", 7), (True, 7, "sending", 7)])

    def test_a_killed_poll_posts_nothing_twice(self):
        """Killed between the post and the save of each of the three comments: none is on its thread twice."""
        for victim in ("End", "Question 7", "Question 60"):
            for landed in (True, False):
                with self.subTest(victim=victim, landed=landed):
                    self.setUp()
                    self.poll()
                    self.job(1, "completed")
                    self.job(2, "completed", name="new/one")

                    def send(number, body):
                        hit = body.startswith(victim.split()[0]) and (victim == "End" or str(number) in victim)
                        if not hit or landed:
                            self.send(number, body)
                        if hit:
                            raise KeyboardInterrupt
                    with self.assertRaises(KeyboardInterrupt):
                        self.poll(send=send)
                    for _ in range(15):
                        self.poll()
                    self.assertEqual((len(self.on(7)), len(self.asked(7)), len(self.asked(HOME))), (1, 1, 1))
                    self.assertEqual(self.state()["questions"], {})

    def test_a_request_that_ended_after_a_killed_question_is_still_asked(self):
        self.poll()
        self.job(1, "completed")

        def send(number, body):
            self.send(number, body)
            if body.startswith("Question"):
                raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            self.poll(send=send)
        self.job(2, "completed")
        self.poll()
        self.assertFalse(self.state()["reports"][rid(2)]["asked"])
        self.assertTrue(self.state()["reports"][rid(1)]["asked"])
        self.poll(after=3600)
        self.assertEqual(len(self.asked(7)), 2)
        self.assertIn(rid(2), self.asked(7)[1])
        self.assertNotIn(rid(1), self.asked(7)[1])

    def test_a_post_that_failed_but_landed_is_not_repeated(self):
        self.poll()
        self.job(1, "completed")
        self.job(2, "completed", name="new/one")
        self.broken, self.lands = {7, HOME}, True
        for _ in range(20):
            self.poll()
        self.assertEqual((self.tried.count(7), self.tried.count(HOME)), (2, 1))
        self.assertEqual(self.state()["questions"], {})

    def test_a_marker_quoted_by_others_does_not_count(self):
        self.poll()
        self.job(1, "completed")
        self.broken = {7}
        self.poll()
        marker = self.state()["reports"][rid(1)]["comment"]["marker"]
        self.threads[7] = [dict(body="x\n" + marker, user=dict(login="stranger")),
                           dict(body="Request %s ended" % rid(1), user=dict(login=desk.OWNER))]
        self.broken = set()
        self.poll()
        self.assertEqual(len(self.on(7)), 1)

    def test_five_quick_tries_then_hourly_for_ever(self):
        self.poll()
        self.job(1, "completed")
        self.job(2, "completed", name="new/one")
        self.broken = {7, HOME}
        tried = []

        def send(number, body):
            tried.append((number, body.split()[0]))
            self.send(number, body)
        for _ in range(5):
            self.poll(send=send)
        self.assertEqual((tried.count((7, "End")), tried.count((HOME, "Question"))), (5, 5))
        for _ in range(11):
            self.poll(send=send)
        self.assertEqual((tried.count((7, "End")), tried.count((HOME, "Question"))), (5, 5))
        for _ in range(24):
            self.poll(after=3600, send=send)
        self.assertEqual((tried.count((7, "End")), tried.count((HOME, "Question"))), (29, 29))
        self.broken = set()
        self.poll(after=3600)
        self.assertEqual((len(self.on(7)), len(self.asked(7)), len(self.asked(HOME))), (1, 1, 1))

    def test_an_outage_exits_0_and_loses_nothing(self):
        self.poll()
        self.job(1, "completed")
        self.down = True
        for _ in range(8):
            self.poll()
        self.assertEqual(self.posts, [])
        self.down = False
        self.poll(after=3600)
        self.assertEqual((len(self.on(7)), len(self.asked(7))), (1, 1))

    def test_one_fault_never_stops_another(self):
        self.poll()
        self.issues.update({"bad/w%d" % n: 100 + n for n in range(8)})
        self.broken = set(range(100, 108))
        for number in range(8):
            self.job(number + 1, "completed", name="bad/w%d" % number)
        for _ in range(3):
            self.poll()
        self.job(20, "completed")
        self.poll()
        self.assertEqual(len(self.on(7)), 1)
        real = er.count
        self.job(21, "completed")
        self.job(22, "completed", name="a/b")

        def count(item, pool):
            if item["id"] == rid(21):
                raise RuntimeError("boom")
            return real(item, pool)
        with mock.patch.object(er, "count", count):
            self.poll()
        self.assertEqual((len(self.on(7)), len(self.on(8))), (1, 1))
        self.poll()
        self.assertEqual(len(self.on(7)), 2)

    def test_hold_posts_nothing_and_loses_nothing(self):
        er.set_hold(True, self.path)
        self.job(1)
        self.poll()
        self.job(1, "completed")
        self.job(2, "completed")
        self.poll()
        self.assertEqual((self.tried, self.gets), ([], []))
        self.assertEqual(len(er.status(self.path)["waiting"]), 2)
        er.set_hold(False, self.path)
        self.poll()
        self.assertEqual((len(self.on(7)), len(self.asked(7))), (2, 1))
        self.assertEqual(er.status(self.path)["waiting"], [])
        self.assertEqual(er.status(self.path)["questions"], [])

    def test_state_file(self):
        self.poll()
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.path.write_text("{")
        self.poll(code=1)
        self.assertEqual(self.path.read_text(), "{")


class Threads(Base):
    """Each asker's question is closed only by an answer in its own thread, read by the real desk."""
    def cloud_asks(self):
        return self.say(HOME, "Question for Tyr: is the soak worth extending?")

    def timer_asks(self):
        self.job(1, "completed")
        self.poll()
        return [row["html_url"] for rows in self.threads.values() for row in rows
                if row["body"].startswith("Question for Tyr: please")][-1]

    def test_a_cloud_answer_on_home_leaves_the_timer_open(self):
        self.poll()
        timer = self.timer_asks()
        cloud = self.cloud_asks()
        self.now += 60
        self.say(HOME, "Tyr: yes, extend it.")
        self.now += 900
        self.assertEqual(self.open_questions(), [timer])
        self.assertNotIn(cloud, self.open_questions())
        self.assertEqual(len(self.asked(7)), 1)

    def test_a_timer_answer_leaves_the_cloud_open(self):
        self.poll()
        cloud = self.cloud_asks()
        timer = self.timer_asks()
        self.now += 60
        self.say(7, "Tyr: the detailed end report of request %s is above." % rid(1))
        self.now += 900
        self.assertEqual(self.open_questions(), [cloud])
        self.assertNotIn(timer, self.open_questions())
        self.assertEqual(len(self.asked(7)), 1)

    def test_the_link_notice_on_home_answers_nothing(self):
        self.poll()
        cloud = self.cloud_asks()
        self.now += 60
        elsewhere = self.say(61, "Tyr: answered here.")
        prompt = desk.prompt_for([dict(thread=61, url=elsewhere)], HOME)
        self.assertIn('a comment starting "From Tyr:" with a link to the question', prompt)
        self.say(HOME, "From Tyr: a question was answered at " + elsewhere)
        self.now += 900
        self.assertEqual(self.open_questions(), [cloud])

    def test_two_issues_in_one_round_give_two_comments(self):
        self.poll()
        for number, name in ((1, NAME), (2, "a/b"), (3, NAME)):
            self.job(number, "completed", name=name)
        self.poll()
        self.assertEqual((len(self.asked(7)), len(self.asked(8)), self.asked(HOME)), (1, 1, []))
        self.assertTrue(rid(1) in self.asked(7)[0] and rid(3) in self.asked(7)[0])
        self.assertNotIn(rid(2), self.asked(7)[0])
        self.assertEqual([rid(2) in self.asked(8)[0], rid(1) in self.asked(8)[0]], [True, False])
        for _ in range(11):
            self.poll()
        self.assertEqual(len(self.posts), 5)

    def test_the_question_follows_the_end_comment(self):
        self.poll()
        self.job(1, "completed")
        self.poll()
        self.assertEqual([body.split()[0] for _, body in self.posts], ["End", "Question"])

    def test_a_failing_end_comment_holds_its_question_five_tries_only(self):
        self.poll()
        self.job(1, "completed")
        self.broken = {7}
        tried = []

        def send(number, body):
            tried.append(body.split()[0])
            self.send(number, body)
        for _ in range(5):
            self.poll(send=send)
        self.assertEqual(tried, ["End"] * 5 + ["Question"])     # the 5th failure lets it go in the same poll

    def test_a_failing_thread_delays_no_other(self):
        self.poll()
        self.job(1, "completed")
        self.job(2, "completed", name="a/b")
        self.job(3, "completed", name="new/one")
        self.broken = {8}
        self.poll()
        self.assertEqual((len(self.asked(7)), len(self.asked(HOME))), (1, 1))
        for _ in range(11):
            self.poll()
        self.assertEqual(self.asked(8), [])
        self.job(4, "completed")
        self.poll(after=3600)               # the next round: #8's question is tried and fails, #7's is posted
        self.assertIn(8, self.tried[-3:])
        self.assertEqual(len(self.asked(7)), 2)
        self.assertIn(rid(4), self.asked(7)[1])
        waiting = er.status(self.path)["questions"]
        self.assertEqual([(row["thread"], row["requests"]) for row in waiting], [(8, [rid(2)])])
        self.broken = set()
        self.poll()
        self.assertEqual(len(self.asked(8)), 1)

    def test_a_request_without_an_issue_goes_home_alone(self):
        self.poll()
        self.job(1, "completed")
        self.job(2, "completed", name="new/one")
        self.poll()
        self.assertEqual((len(self.asked(7)), len(self.asked(HOME))), (1, 1))
        self.assertEqual((rid(1) in self.asked(HOME)[0], rid(2) in self.asked(7)[0]), (False, False))

    def test_the_round_is_hourly_over_all_threads(self):
        self.poll()
        self.job(1, "completed")
        self.poll()
        self.job(2, "completed", name="a/b")
        self.job(3, "completed", name="new/one")
        while self.now < T0 + 600 + 3300:     # the first round was at T0 + 600
            self.poll()
        self.assertEqual((len(self.asked(7)), self.asked(8), self.asked(HOME)), (1, [], []))
        self.poll()
        self.assertEqual((len(self.asked(8)), len(self.asked(HOME))), (1, 1))


class Private(Base):
    """The repository is public: a workload that holds recordings is never named there."""
    SEGMENTS, RESTRICTED = "mars-suite/recording-segments-arm64-1", "mars-suite/m110a-study-ref-x86"

    def ends(self, number, name):
        self.job(number, name=name)
        self.poll()
        self.job(number, "completed", name=name)

    def test_packed_recordings_are_never_posted_even_with_an_issue(self):
        for number, issues in ((1, {}), (2, {self.SEGMENTS: 9})):
            self.issues = issues
            self.ends(number, self.SEGMENTS)
            for _ in range(3):
                self.poll(3600)
        self.assertEqual((self.posts, self.tried), ([], []))
        with mock.patch.object(er, "STATE", self.path):
            got = er.status(self.path)
        self.assertEqual((got["private"], got["waiting"], got["questions"]), (2, [], []))

    def test_a_restricted_workload_is_private_only_without_an_issue(self):
        self.ends(1, self.RESTRICTED)
        self.poll(3600)
        self.assertEqual(self.posts, [])
        self.issues = {self.RESTRICTED: 9}
        self.ends(2, self.RESTRICTED)
        self.poll(3600)
        self.assertEqual((len(self.on(9)), len(self.asked(9))), (1, 1))
        self.assertNotIn(rid(1), "".join(body for _, body in self.posts))

    def test_an_entry_from_before_the_rule_is_withheld(self):
        self.ends(1, self.SEGMENTS)
        with mock.patch.object(er, "withhold"), mock.patch.object(er, "ask"):
            self.poll()
        self.assertFalse(self.state()["reports"][rid(1)]["asked"])
        self.poll(3600)
        self.assertEqual(self.posts, [])

    def test_other_requests_are_still_asked_about(self):
        self.job(2)
        self.ends(1, self.SEGMENTS)
        self.job(2, "completed")
        self.poll(3600)
        self.assertEqual((len(self.on(7)), len(self.asked(7)), len(self.posts)), (1, 1, 2))


class Boundaries(Base):
    def test_ledger_and_job_folders_are_never_written(self):
        def tree():
            return {str(p.relative_to(self.pool)): (p.stat().st_mtime_ns, p.stat().st_ctime_ns, p.stat().st_ino)
                    for p in [self.pool, *self.pool.rglob("*")]}
        self.poll()
        self.job(1, "completed")
        self.receipt(1, "t1")
        self.job(2, "interrupted", failure="reviewed build changed")
        before = tree()
        for _ in range(3):
            self.poll()
        self.assertEqual(len(self.posts), 2)
        self.assertEqual(tree(), before)

    def test_no_pin_reads_endreport(self):
        import manage
        import x86_general
        for files in (general_job.CODE, general_job.WORKER, manage.POLICY, x86_general.PIN_FILES,
                      x86_general.WORKER_FILES):
            self.assertFalse([name for name in files if "endreport" in name], files)

    def test_unit_templates(self):
        unit = (HERE / "systemd" / "greybeard-endreport.service.in").read_text()
        timer = (HERE / "systemd" / "greybeard-endreport.timer").read_text()
        self.assertIn("Type=oneshot", unit)
        self.assertIn("ExecStart=/usr/bin/python3 -B @ROOT@/provision/endreport.py poll", unit)
        self.assertGreater(int(re.search(r"TimeoutStartSec=(\d+)", unit)[1]),
                           er.POSTS_PER_POLL * er.COUNT_SECONDS
                           + (2 * er.POSTS_PER_POLL + 1 + 2 * er.QUESTIONS_PER_POLL)
                           * max(intake.GH_TIMEOUT, desk.POST_TIMEOUT))
        for line in ("OnBootSec=", "OnUnitActiveSec=5min", "WantedBy=timers.target"):
            self.assertIn(line, timer)

    def test_fleet_verb(self):
        done = subprocess.run([str(HERE.parent / "fleet"), "reports", "--help"], capture_output=True, text=True,
                              timeout=60, check=False)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("{status,poll,hold,resume}", done.stdout)


if __name__ == "__main__":
    unittest.main()

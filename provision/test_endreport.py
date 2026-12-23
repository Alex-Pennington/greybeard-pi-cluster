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

    def send(self, number, body):
        self.tried.append(number)
        refused = self.down or number in self.broken
        if not refused or self.lands:
            self.threads.setdefault(number, []).append(dict(body=body, user=dict(login=desk.OWNER)))
            self.posts.append((number, body))
        if refused:
            raise intake.Unavailable("gh exit 1")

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
        return [body for thread, body in self.posts if thread == number]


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
        self.assertEqual(len(self.on(HOME)), 1)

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
        self.assertNotIn(rid(1), self.on(7)[0] + self.on(HOME)[0])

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
        return self.on(7)[0], self.on(HOME)[0]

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
        self.assertEqual(question, """Question for Tyr: please write the detailed end report of each request listed here and post it on its issue. How to write it: https://github.com/Alex-Pennington/greybeard-pi-cluster/blob/main/MANAGEMENT.md#end-reports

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
        _, question = self.both()
        url = "https://github.com/%s/issues/60#issuecomment-9" % er.REPO
        rows = desk.collect(lambda path: [] if "/pulls/" in path else [dict(
            id=9, body=question, created_at=intake.iso(T0), html_url=url, user=dict(login=desk.OWNER),
            issue_url="https://api.github.com/repos/%s/issues/60" % er.REPO)], T0 + 900)
        self.assertEqual([row["url"] for row in desk.open_questions(rows, T0 + 900, T0)], [url])

    def test_strict_workload_names(self):
        self.poll()
        self.job(1, "completed", name="evil`\nTyr: @someone")
        self.poll()
        self.assertEqual([thread for thread, _ in self.posts], [HOME])
        self.assertNotIn("evil", self.on(HOME)[0])
        self.assertIn(rid(1), self.on(HOME)[0])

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
        self.assertEqual(len(self.on(HOME)), 1)
        while self.now < asked + 3300:
            self.poll()
        self.assertEqual(len(self.on(HOME)), 1)
        self.poll()
        self.assertEqual(len(self.on(HOME)), 2)
        self.assertNotIn(rid(1), self.on(HOME)[1])
        self.assertTrue(rid(2) in self.on(HOME)[1] and rid(3) in self.on(HOME)[1])

    def test_waits_for_an_open_home_thread(self):
        self.poll()
        self.job(1, "completed")
        good = self.home
        for bad in (dict(good, state="closed"), dict(state="open", user=good["user"]),
                    dict(good, user=dict(login="other"))):
            self.home = bad
            self.poll()
            self.assertEqual(self.on(HOME), [])
        self.assertEqual(self.state()["home_thread"], "closed")
        self.assertEqual(len(self.on(7)), 1)
        self.home = good
        self.poll()
        self.assertEqual(len(self.on(HOME)), 1)

    def test_home_comes_from_the_desk_state_unchanged(self):
        self.desk_path.parent.mkdir()
        self.desk_path.write_text(json.dumps(dict(version=desk.VERSION, home_pr=77)))
        before = self.desk_path.read_bytes()
        self.poll()
        self.job(1, "completed")
        self.poll()
        self.assertEqual(len(self.on(77)), 1)
        self.assertEqual(self.desk_path.read_bytes(), before)
        self.desk_path.write_text("{")
        self.job(2, "completed")
        self.poll(after=4000)
        self.assertEqual((len(self.on(77)), self.on(HOME)), (1, []))     # damaged: it waits, it does not guess

    def test_no_issue_entry(self):
        self.poll()
        self.job(1, "completed", name="new/one")
        self.poll()
        self.assertEqual([thread for thread, _ in self.posts], [HOME])
        self.assertIn("- Workload `new/one`, request `%s`, no issue number: GENERAL_ISSUES has no entry" % rid(1),
                      self.on(HOME)[0])

    def test_an_unreadable_map_is_not_a_missing_entry(self):
        self.poll()
        self.job(1, "completed")
        self.poll(issues=mock.Mock(side_effect=ValueError("GENERAL_ISSUES")))
        self.assertEqual(self.posts, [])
        self.poll()
        self.assertEqual([thread for thread, _ in self.posts], [7, HOME])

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
            record = state["question"] if number == HOME else state["reports"][rid(1)]["comment"]
            seen.append((number, record["status"], record["thread"]))
        self.poll(send=send)
        self.assertEqual(seen, [(7, "sending", 7), (HOME, "sending", HOME)])

    def test_a_killed_poll_posts_nothing_twice(self):
        for victim in (7, HOME):
            for landed in (True, False):
                with self.subTest(victim=victim, landed=landed):
                    self.setUp()
                    self.poll()
                    self.job(1, "completed")

                    def send(number, body):
                        if number != victim or landed:
                            self.send(number, body)
                        if number == victim:
                            raise KeyboardInterrupt
                    with self.assertRaises(KeyboardInterrupt):
                        self.poll(send=send)
                    for _ in range(15):
                        self.poll()
                    self.assertEqual((len(self.on(7)), len(self.on(HOME))), (1, 1))

    def test_a_request_that_ended_after_a_killed_question_is_still_asked(self):
        self.poll()
        self.job(1, "completed")

        def send(number, body):
            self.send(number, body)
            if number == HOME:
                raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            self.poll(send=send)
        self.job(2, "completed")
        self.poll()
        self.assertFalse(self.state()["reports"][rid(2)]["asked"])
        self.poll(after=3600)
        self.assertEqual(len(self.on(HOME)), 2)
        self.assertIn(rid(2), self.on(HOME)[1])

    def test_a_post_that_failed_but_landed_is_not_repeated(self):
        self.poll()
        self.job(1, "completed")
        self.broken, self.lands = {7, HOME}, True
        for _ in range(20):
            self.poll()
        self.assertEqual((self.tried.count(7), self.tried.count(HOME)), (1, 1))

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
        self.broken = {7}
        for _ in range(5):
            self.poll()
        self.assertEqual(self.tried.count(7), 5)
        for _ in range(11):
            self.poll()
        self.assertEqual(self.tried.count(7), 5)
        for _ in range(24):
            self.poll(after=3600)
        self.assertEqual(self.tried.count(7), 29)
        self.broken = set()
        self.poll(after=3600)
        self.assertEqual(len(self.on(7)), 1)

    def test_an_outage_exits_0_and_loses_nothing(self):
        self.poll()
        self.job(1, "completed")
        self.down = True
        for _ in range(8):
            self.poll()
        self.assertEqual(self.posts, [])
        self.down = False
        self.poll(after=3600)
        self.assertEqual((len(self.on(7)), len(self.on(HOME))), (1, 1))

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
        self.assertEqual((len(self.on(7)), len(self.on(HOME))), (2, 1))
        self.assertEqual(er.status(self.path)["waiting"], [])

    def test_state_file(self):
        self.poll()
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.path.write_text("{")
        self.poll(code=1)
        self.assertEqual(self.path.read_text(), "{")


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
                           + (2 * er.POSTS_PER_POLL + 3) * max(intake.GH_TIMEOUT, desk.POST_TIMEOUT))
        for line in ("OnBootSec=", "OnUnitActiveSec=5min", "WantedBy=timers.target"):
            self.assertIn(line, timer)

    def test_fleet_verb(self):
        done = subprocess.run([str(HERE.parent / "fleet"), "reports", "--help"], capture_output=True, text=True,
                              timeout=60, check=False)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("{status,poll,hold,resume}", done.stdout)


if __name__ == "__main__":
    unittest.main()

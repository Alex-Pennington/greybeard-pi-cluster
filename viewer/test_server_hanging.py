"""What the Dispatch tab calls hanging (server.hanging). Synthetic status files and bookings; no network."""
import json
import sys
import time
import unittest
import unittest.mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import server
from test_server_dispatch import JOB, OWNER, PR, Scratch, done, iso, status_doc

HOUR, DAY = 3600, 86400


def job(now, **over):
    row = {"id": "4d15ebc9", "name": JOB, "host": "munin", "provider": "claude", "mode": "session", "keep": True,
           "booking": "bk-358047c24db03357", "owner": OWNER, "started": iso(now - 2 * HOUR)}
    row.update(over)
    return row


def booking(now, age=HOUR, **over):
    row = dict(id="bk-358047c24db03357", host="x86-munin", mib=3072, owner="someone-1222-aaaa",
               created=int(now - age), expires=int(now + DAY), remaining_s=DAY)
    row.update(over)
    return row


class Hanging(Scratch):
    def rows(self, bookings=(), store=True, **over):
        now = self.now = int(time.time())
        self.write(status_doc(now, **dict(dict(jobs=[], finished=[]), **over)))
        sindri = server.sindri_status(now)
        out = server.hanging(sindri, dict(available=store, bookings=list(bookings)), now)
        json.dumps(out, allow_nan=False)
        return out

    def kinds(self, *args, **over):
        return [(row["kind"], row["name"]) for row in self.rows(*args, **over)]

    def test_nothing_hangs_in_a_quiet_pool(self):
        now = time.time()
        self.assertEqual(self.rows(jobs=[job(now)], finished=[done(now)], bookings=[booking(now)]), [])

    def test_a_reported_problem_hangs_whatever_its_outcome(self):
        now = time.time()
        for state in ("pr", "ready", "merged", "unfinished", None):
            row, = self.rows(finished=[done(now, state=state, problem=True)])
            self.assertEqual((row["kind"], row["url"], row["repo"], row["host"]), ("stuck", PR, "pc-ale-2", "munin"))

    def test_a_pr_or_a_ready_branch_hangs_after_a_day(self):
        now = time.time()
        for state in ("pr", "ready"):
            self.assertEqual(self.rows(finished=[done(now, state=state, age=DAY - 60)]), [])
            row, = self.rows(finished=[done(now, state=state, age=2 * DAY)])
            self.assertEqual((row["kind"], row["since"]), (state, self.now - 2 * DAY))
            self.assertIn(row["age_s"], range(2 * DAY, 2 * DAY + 3))
        for state in ("merged", "closed", "no-changes", "unfinished", None):
            self.assertEqual(self.rows(finished=[done(now, state=state, age=5 * DAY)]), [])

    def test_a_job_that_did_not_land_its_work_hangs_for_a_day(self):
        now = time.time()
        row, = self.rows(finished=[done(now, name=JOB, state="unfinished", age=60, problem=False, url=None)])
        self.assertEqual((row["kind"], row["name"], row["url"]), ("unfinished", JOB, None))
        self.assertEqual(self.rows(finished=[done(now, state="unfinished", age=DAY + 60)]), [])

    def test_a_closed_job_does_not_hang_unless_the_pool_reports_a_problem(self):
        now = time.time()
        self.assertEqual(self.rows(finished=[done(now, state="unfinished", url=None, closed=True)]), [])
        row, = self.rows(finished=[done(now, state="unfinished", closed=True, problem=True)])
        self.assertEqual(row["kind"], "stuck")
        for value in (False, None, "yes", 1):
            row, = self.rows(finished=[done(now, state="unfinished", closed=value)])
            self.assertEqual(row["kind"], "unfinished", value)

    def test_an_old_pr_hangs_past_the_twenty_finished_rows_shown(self):
        now = time.time()
        newer = [done(now, age=60 + i, name="new-%d" % i, state="merged") for i in range(20)]
        self.assertEqual(self.kinds(finished=newer + [done(now, age=9 * DAY, name="old")]), [("pr", "old")])

    def test_a_session_waiting_for_an_answer_hangs_after_fifteen_minutes(self):
        now = time.time()
        self.assertEqual(self.rows(jobs=[job(now, waiting_since=iso(now - 600))]), [])
        row, = self.rows(jobs=[job(now, repo="pc-ale-2", waiting_since=iso(now - 1000))])
        self.assertEqual((row["kind"], row["name"], row["repo"], row["since"]),
                         ("waiting", JOB, "pc-ale-2", int(now) - 1000))
        for value in (None, "", "yesterday", 5, "2026-12-22T14:05:00", True):
            self.assertEqual(self.rows(jobs=[job(now, waiting_since=value)]), [], value)

    def test_a_booking_with_no_matching_job_hangs(self):
        now = time.time()
        row, = self.rows([booking(now)])
        self.assertEqual((row["kind"], row["name"], row["host"], row["mib"], row["booking"]),
                         ("booking", "someone-1222-aaaa", "x86-munin", 3072, "bk-358047c24db03357"))
        self.assertEqual(self.rows([booking(now)], jobs=[job(now)]), [])                    # its id is on a job
        self.assertEqual(self.rows([booking(now, id="bk-0000000000000000", owner=JOB)],
                                   jobs=[job(now, booking=None)]), [])                      # its owner is a job
        self.assertEqual(self.rows([booking(now, age=600)]), [])                            # the job may not be listed yet

    def test_a_booking_is_not_judged_without_the_whole_job_list(self):
        now = time.time()
        for over in (dict(generated=iso(now - 600)), dict(truncated=True), dict(notes=["ledger missing"]),
                     dict(notes=["ledger unreadable: OSError"]), dict(jobs=None), dict(jobs=["bad"])):
            with self.subTest(over=over):
                self.assertEqual(self.rows([booking(now)], **over), [])
        self.assertEqual(self.rows([booking(now)], store=False), [])
        self.assertEqual(len(self.rows([booking(now)], notes=["pool outcomes missing"])), 1)

    def test_a_job_hangs_once_and_the_worst_comes_first(self):
        now = time.time()
        self.assertEqual(self.kinds(
            [booking(now, id="bk-1111111111111111")],
            jobs=[job(now, name="a", waiting_since=iso(now - HOUR)), job(now, name="b", waiting_since=iso(now - 2 * HOUR)),
                  job(now, name="c", waiting_since=iso(now - HOUR))],
            finished=[done(now, name="c", age=2 * DAY), done(now, name="d", age=3 * DAY),
                      done(now, name="e", problem=True)]),
            [("stuck", "e"), ("waiting", "b"), ("waiting", "a"), ("waiting", "c"), ("pr", "d"),
             ("booking", "someone-1222-aaaa")])

    def test_an_unavailable_file_hangs_nothing(self):
        self.write(b"{not json")
        out = server.hanging(server.sindri_status(time.time()), dict(available=True, bookings=[booking(time.time())]),
                             time.time())
        self.assertEqual(out, [])

    def test_the_tab_carries_the_list_and_survives_a_failure_in_it(self):
        now = time.time()
        self.write(status_doc(now, finished=[done(now, problem=True)]))
        self.assertEqual([row["kind"] for row in server.dispatch()["hanging"]], ["stuck"])
        with unittest.mock.patch.object(server, "hanging", side_effect=ValueError):
            data = server.dispatch()
        self.assertEqual((data["hanging"], data["sindri"]["available"]), (None, True))


class Jobs(Scratch):
    def test_the_new_job_fields_are_read_when_present(self):
        now = int(time.time())
        self.write(status_doc(now, jobs=[
            job(now, where="saga", host="saga", booking=None, repo="pc-ale-2", waiting_since=iso(now - 90)),
            job(now, where="elsewhere", repo="<b>", keep="yes"), {"name": "old"}]))
        new, odd, old = server.sindri_status(now)["jobs"]
        self.assertEqual((new["where"], new["booking"], new["repo"], new["keep"], new["waiting_since"]),
                         ("saga", None, "pc-ale-2", True, now - 90))
        self.assertEqual((odd["where"], odd["repo"], odd["keep"], odd["waiting_since"]), (None, None, None, None))
        self.assertEqual((old["where"], old["repo"], old["keep"], old["waiting_since"]), (None, None, None, None))

    def test_a_live_row_whose_job_has_ended_says_so(self):
        now = time.time()
        many = [done(now, age=60 + i, name="n-%d" % i) for i in range(20)]
        self.write(status_doc(now, jobs=[job(now), job(now, name="other"), job(now, name=JOB, host="gangleri")],
                              finished=many + [done(now, age=5000, name=JOB, state="unfinished")]))
        self.assertEqual([j["ended"] for j in server.sindri_status(now)["jobs"]], [True, False, False])


if __name__ == "__main__":
    unittest.main()

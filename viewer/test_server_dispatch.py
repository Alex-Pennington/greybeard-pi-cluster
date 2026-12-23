"""The Dispatch tab (/api/dispatch). Synthetic status files and bookings in a scratch pool; no network."""
import ast
import copy
import datetime
import http.client
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import server
import public_feed as feed
import test_public_feed_v2 as v2
import test_public_feed_v3 as v3
import test_public_feed_v4 as v4
import test_public_feed_v5 as v5
import test_public_feed_v6 as v6
import test_public_feed_v7 as v7
import test_server_x86 as tx

import x86_book
import x86_hosts

OWNER = "tyr-cc-dispatch-work-orchestrator-1221-1244"
JOB = "codex-poole2e-1221-bd45"


def iso(seconds):
    return datetime.datetime.fromtimestamp(seconds, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def status_doc(now=None, **over):
    """A schema 1 status file, after greybeard-dispatch SINDRI-STATUS-SCHEMA.draft.json."""
    now = time.time() if now is None else now
    doc = {
        "schema": 1, "generated": iso(now - 10), "source": "greybeard-dispatch pool.py snapshot",
        "truncated": False,
        "hosts": [
            {"name": "munin", "enabled": True, "eligible": True, "held": False, "cluster_record": "x86-munin",
             "probe_age_s": 12, "checks": {"reach": "ok", "guards": "ok", "runtime": "ok"},
             "providers": {"claude": {"present": True, "logged_in": True},
                           "codex": {"present": True, "logged_in": False}},
             "caps": ["claude", "cluster-x86", "codex"]},
            {"name": "voror", "enabled": True, "eligible": False, "held": True, "cluster_record": None,
             "probe_age_s": 30, "checks": {"reach": "ok", "guards": "fail", "runtime": "missing"},
             "providers": {}, "caps": []},
        ],
        "jobs": [
            {"id": "4d15ebc9", "name": JOB, "host": "munin", "provider": "codex", "mode": "work",
             "booking": "bk-358047c24db03357", "owner": OWNER, "started": iso(now - 600)},
        ],
        "queue": {"host": "saga", "runner": "up", "heartbeat_age_s": 4, "waiting": 1,
                  "tickets": [{"ticket": "q221", "name": "worker-1221-ab12", "state": "waiting", "age_s": 3}]},
    }
    doc.update(over)
    return doc


class Scratch(unittest.TestCase):
    """A scratch controller pool, x86 records and Sindri status path."""
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.pool = self.root / "pool"
        (self.pool / "enrolled").mkdir(parents=True)
        self.path = self.root / "sindri" / "status.json"
        self.path.parent.mkdir()
        for override in (patch.object(x86_hosts, "POOL", self.pool), patch.object(server.spool, "POOL", self.pool),
                         patch.object(server, "SINDRI_STATUS", self.path),
                         patch.object(server.manage, "state", return_value={})):
            override.start()
            self.addCleanup(override.stop)

    def write(self, doc):
        self.path.write_bytes(doc if isinstance(doc, bytes) else json.dumps(doc).encode())

    def sindri(self):
        out = server.sindri_status(time.time())
        json.dumps(out, allow_nan=False)
        return out

    def assertUnavailable(self, reason):
        out = self.sindri()
        self.assertFalse(out["available"], out)
        self.assertIn(reason, out["reason"])
        self.assertNotIn(str(self.root), out["reason"])
        self.assertEqual((out["hosts"], out["jobs"], out["queue"], out["stale"]), ([], [], None, True))
        return out


class SindriFile(Scratch):
    def test_missing_file_is_unavailable_and_the_page_still_serves(self):
        self.assertUnavailable("status file missing")
        data = server.dispatch()
        self.assertEqual(data["version"], 1)
        self.assertFalse(data["sindri"]["available"])
        self.assertEqual(server.Cache(server.dispatch, "dispatch").status()[0], 200)

    def test_bad_files_are_unavailable_with_the_reason(self):
        for raw, reason in ((b"{not json", "not valid JSON"), (b"", "not valid JSON"),
                            (b"\xff\xfe\x00", "not valid JSON"), (b"[" * 60000, "not valid JSON"),
                            (b"[1]", "not a JSON object"), (b'"str"', "not a JSON object"),
                            (json.dumps(status_doc(generated="yesterday")).encode(), "generated time"),
                            (json.dumps(status_doc(generated="2026-12-21T15:00:00")).encode(), "generated time")):
            with self.subTest(raw=raw[:12]):
                self.write(raw)
                self.assertUnavailable(reason)

    def test_a_symlink_directory_or_fifo_is_refused(self):
        real = self.root / "real.json"
        real.write_text(json.dumps(status_doc()))
        self.path.symlink_to(real)
        self.assertUnavailable("unreadable")
        self.path.unlink()
        self.path.mkdir()
        self.assertUnavailable("not a regular file")
        self.path.rmdir()
        os.mkfifo(self.path)
        self.assertUnavailable("not a regular file")  # opened without blocking, then refused

    def test_wrong_schema_is_unavailable(self):
        for schema, reason in ((2, "schema 2 not supported (expects 1)"), (0, "schema 0 not supported"),
                               ("1", "no schema number"), (True, "no schema number"),
                               (1.0, "no schema number"), (None, "no schema number")):
            with self.subTest(schema=schema):
                self.write(status_doc(schema=schema))
                self.assertUnavailable(reason)
        doc = status_doc()
        del doc["schema"]
        self.write(doc)
        self.assertUnavailable("no schema number")

    def test_size_bound_refuses_over_64_kib(self):
        body = json.dumps(status_doc()).encode()
        exact = body + b" " * (server.SINDRI_MAX_BYTES - len(body))
        self.assertEqual(len(exact), 64 * 1024)
        self.write(exact)
        self.assertTrue(self.sindri()["available"])
        self.write(exact + b" ")
        self.assertUnavailable("over 64 KiB, refused")
        self.write(b" " * (10 * 1024 * 1024))  # refused on its size, before it is read
        self.assertUnavailable("over 64 KiB")

    def test_good_file_shows_hosts_jobs_queue_and_ages(self):
        now = time.time()
        self.write(status_doc(now))
        out = server.sindri_status(now)
        self.assertTrue(out["available"])
        self.assertEqual((out["age_s"], out["stale"], out["truncated"], out["dropped"]), (10, False, False, 0))
        munin, voror = out["hosts"]
        self.assertEqual((munin["name"], munin["eligible"], munin["held"], munin["failing"]),
                         ("munin", True, False, []))
        self.assertEqual(munin["probe_age_s"], 22)  # 12 s at generation, carried forward 10 s
        self.assertEqual(munin["providers"], [dict(name="claude", present=True, logged_in=True),
                                              dict(name="codex", present=True, logged_in=False)])
        self.assertEqual(munin["caps"], ["claude", "cluster-x86", "codex"])
        self.assertEqual((voror["held"], voror["failing"], voror["cluster_record"]),
                         (True, ["guards: fail", "runtime: missing"], None))
        job, = out["jobs"]
        self.assertEqual((job["name"], job["host"], job["provider"], job["mode"], job["owner"], job["booking"]),
                         (JOB, "munin", "codex", "work", OWNER, "bk-358047c24db03357"))
        self.assertIn(job["age_s"], range(600, 602))
        queue = out["queue"]
        self.assertEqual((queue["host"], queue["runner"], queue["heartbeat_age_s"], queue["waiting"]),
                         ("saga", "up", 14, 1))
        self.assertEqual(queue["tickets"], [dict(ticket="q221", name="worker-1221-ab12", state="waiting", age_s=13)])

    def test_stale_past_120_seconds(self):
        now = time.time()
        for age, stale in ((60, False), (120, False), (121, True), (-3600, True)):
            with self.subTest(age=age):
                self.write(status_doc(now, generated=iso(now - age)))
                out = server.sindri_status(now)
                self.assertTrue(out["available"])
                self.assertEqual(out["stale"], stale)
        self.assertEqual(out["age_s"], 0)  # a file from the future reads as no age, and stale

    def test_only_names_leave_the_file(self):
        doc = status_doc(token="PRIVATE-TOKEN", prompt="PRIVATE-PROMPT")
        doc["hosts"][0].update(name="10.77.77.2", address="PRIVATE-ADDR", cluster_record="fd00::1")
        doc["hosts"][0]["checks"]["reach"] = "ssh to 10.77.77.2 failed: PRIVATE"
        doc["jobs"][0].update(owner="alex@example.com", name="Fix the PRIVATE thing", prompt="PRIVATE-PROMPT",
                              host="munin.internal")
        doc["queue"]["runner"] = "PRIVATE"
        doc["queue"]["tickets"].append("PRIVATE")
        doc["queue"]["tickets"].append({"ticket": "q9", "cwd": "/home/PRIVATE"})
        self.write(doc)
        out = self.sindri()
        text = json.dumps(out)
        for secret in ("PRIVATE", "10.77.77", "fd00", "example.com", "token", "prompt", "address"):
            self.assertNotIn(secret, text)
        host = out["hosts"][0]
        self.assertEqual((host["name"], host["cluster_record"], host["failing"]), (None, None, ["reach"]))
        job = out["jobs"][0]
        self.assertEqual((job["owner"], job["name"], job["host"]), (None, None, "munin.internal"))
        self.assertIsNone(out["queue"]["runner"])
        self.assertEqual(out["dropped"], 1)  # the string ticket
        self.assertEqual(out["queue"]["tickets"][1], dict(ticket="q9", name=None, state=None, age_s=None))

    def test_rows_are_bounded(self):
        doc = status_doc(jobs=[dict(status_doc()["jobs"][0], id="j%d" % i) for i in range(250)])
        self.write(doc)
        out = self.sindri()
        self.assertEqual((len(out["jobs"]), out["dropped"]), (server.SINDRI_ROWS, 50))

    def test_malformed_sections_do_not_fail_the_tab(self):
        for over in (dict(hosts="x"), dict(jobs={"a": 1}), dict(queue=[1]), dict(hosts=[{"checks": [1],
                     "providers": {"claude": "yes"}, "caps": "codex", "probe_age_s": -1}])):
            with self.subTest(over=over):
                self.write(status_doc(**over))
                self.assertTrue(self.sindri()["available"])


PR = "https://github.com/Alex-Pennington/pc-ale-2/pull/7"


def done(now, age=60, **over):
    entry = {"finished": iso(now - age), "host": "munin", "name": "web-pc-ale-2-main-1222-2389", "owner": "web-alex",
             "problem": False, "provider": "claude", "repo": "pc-ale-2", "state": "pr", "url": PR}
    entry.update(over)
    return entry


class Finished(Scratch):
    def finished(self, *entries, **over):
        now = self.now = int(time.time())
        self.write(status_doc(now, finished=[done(now, **e) if isinstance(e, dict) else e for e in entries], **over))
        out = server.sindri_status(now)
        json.dumps(out, allow_nan=False)
        self.assertTrue(out["available"], out)
        return out

    def test_an_entry_shows_only_the_listed_fields(self):
        out = self.finished({})
        self.assertEqual(out["finished"], [dict(name="web-pc-ale-2-main-1222-2389", host="munin", repo="pc-ale-2",
                                                finished=self.now - 60, age_s=60, state="pr", url=PR, problem=False,
                                                closed=False)])
        self.assertEqual((out["finished_total"], out["dropped"]), (1, 0))

    def test_each_state_and_problem(self):
        for state in ("pr", "ready", "merged", "closed", "no-changes", "unfinished"):
            for problem in (False, True):
                with self.subTest(state=state, problem=problem):
                    job, = self.finished(dict(state=state, problem=problem))["finished"]
                    self.assertEqual((job["state"], job["problem"]), (state, problem))

    def test_null_or_unknown_state_and_null_fields_keep_the_entry(self):
        for state in (None, "reverted", "", 3, ["pr"], {"a": 1}):
            with self.subTest(state=state):
                job, = self.finished(dict(state=state))["finished"]
                self.assertEqual((job["state"], job["url"]), (None, PR))
        out = self.finished(dict(url=None, repo=None, owner=None, provider=None, state=None))
        job, = out["finished"]
        self.assertEqual((job["url"], job["repo"], job["state"], out["dropped"]), (None, None, None, 0))

    def test_a_missing_empty_or_malformed_array_is_nothing(self):
        self.write(status_doc())
        out = self.sindri()
        self.assertEqual((out["finished"], out["finished_total"], out["dropped"]), ([], 0, 0))
        for value in ([], None, "x", {"a": 1}, 7):
            with self.subTest(value=value):
                self.write(status_doc(finished=value))
                out = self.sindri()
                self.assertTrue(out["available"])
                self.assertEqual((out["finished"], out["finished_total"]), ([], 0))

    def test_bad_entries_are_skipped_among_good_ones(self):
        bad = ["PRIVATE", None, 4, [], dict(name=None), dict(name="Fix the PRIVATE thing"), dict(name="x" * 81),
               dict(host=None), dict(host="10.77.77.2"), dict(finished=None), dict(finished="yesterday"),
               dict(finished="2026-12-22T12:00:00"), dict(finished=17), dict(problem=None), dict(problem="yes")]
        out = self.finished(dict(name="first"), *bad, dict(name="last", age=90))
        self.assertEqual([j["name"] for j in out["finished"]], ["first", "last"])
        self.assertEqual((out["finished_total"], out["dropped"]), (2, len(bad)))
        self.assertEqual((len(out["hosts"]), len(out["jobs"])), (2, 1))

    def test_hostile_values_never_become_a_link_or_leave_the_file(self):
        for url in ("javascript:alert(1)", "http://github.com/a/b/pull/1", "https://github.com.evil.test/a/b/pull/1",
                    "https://evil.test/https://github.com/a/b/pull/1", "https://github.com@evil.test/a/b/pull/1",
                    "https://github.com/a/b/pull/1?x=1", "https://github.com/a/b/pull/1#x", PR + "/files", PR + "\n",
                    " " + PR, "https://github.com/a/../pull/1", "https://github.com/a/./pull/1",
                    "https://github.com/a/b/pull/0", "https://github.com/a/b/issues/1", "https://GitHub.com/a/b/pull/1",
                    "https://github.com/a/b/pull/\u0661", "https://github.com/a/" + "b" * 101 + "/pull/1", 5, [PR]):
            with self.subTest(url=url):
                job, = self.finished(dict(url=url))["finished"]
                self.assertIsNone(job["url"])
        for value in ("<img src=x onerror=alert(1)>", "a b", "alex@example.com", "../x"):
            with self.subTest(value=value):
                self.assertEqual(self.finished(dict(name=value))["finished"], [])
                job, = self.finished(dict(repo=value))["finished"]
                self.assertIsNone(job["repo"])
        out = self.finished(dict(owner="PRIVATE-OWNER", provider="PRIVATE", prompt="PRIVATE"))
        self.assertNotIn("PRIVATE", json.dumps(out))

    def test_newest_first_at_most_20_with_the_total(self):
        ages = [(i * 7) % 30 + 1 for i in range(30)]  # unsorted on purpose
        out = self.finished(*[dict(name="job-%d" % age, age=age) for age in ages])
        self.assertEqual([j["name"] for j in out["finished"]], ["job-%d" % age for age in range(1, 21)])
        self.assertEqual((out["finished_total"], out["dropped"]), (30, 0))

    def test_closed_is_a_bool_and_only_true_closes(self):
        for value, want in ((True, True), (False, False), (None, False), ("true", False), (1, False), ([], False)):
            with self.subTest(value=value):
                job, = self.finished(dict(state="unfinished", closed=value))["finished"]
                self.assertIs(job["closed"], want)

    def test_a_job_can_be_live_and_finished(self):
        out = self.finished(dict(name=JOB, state="unfinished", problem=True))
        self.assertEqual(([j["name"] for j in out["jobs"]], [j["name"] for j in out["finished"]]), ([JOB], [JOB]))

    def test_thirty_full_entries_are_inside_the_read_limit(self):
        self.assertGreaterEqual(server.SINDRI_MAX_BYTES, 64 * 1024)
        self.assertEqual(self.finished(*[{}] * 30)["finished_total"], 30)
        self.assertLess(self.path.stat().st_size, 16 * 1024)

    def test_finished_jobs_reach_no_public_feed_or_status(self):
        marker = "PLANTEDFINISHED"
        now = time.time()
        self.write(status_doc(now, finished=[done(now, name=marker, repo=marker, host=marker,
                                                  url="https://github.com/a/%s/pull/1" % marker)]))
        body = server.dispatch()
        self.assertIn(marker, json.dumps(body["sindri"]["finished"]))  # planted and read
        self.assertNotIn(marker, json.dumps(server.snapshot()))
        self.assertNotIn(marker, json.dumps(server.feed7_snapshot()))
        extras = (dict(finished=body["sindri"]["finished"]), dict(sindri=body["sindri"]), dict(dispatch=body))
        cases = (("v1", feed.project, v2.viewer),
                 ("v2", lambda d, n: feed.project_v2(d, n, running=lambda: True), v2.viewer),
                 ("v3", lambda d, n: feed.project_v3(d, n, running=lambda: True), v3.general_viewer),
                 ("v4", lambda d, n: feed.project_v4(d, n, running=lambda: True), lambda: v4.viewer(v4.MUNIN_READY)),
                 ("v5", lambda d, n: feed.project_v5(d, n, running=lambda: True), lambda: v5.viewer(v5.raw())),
                 ("v6", lambda d, n: feed.project_v6(d, n, running=lambda: True), v6.viewer))
        for name, project, fixture in cases:
            for extra in extras:
                with self.subTest(version=name, extra=list(extra)):
                    got = json.dumps(project(dict(fixture(), **copy.deepcopy(extra)), v2.NOW))
                    self.assertNotIn(marker, got)
        for extra in extras:
            with self.subTest(version="v7", extra=list(extra)):
                got = feed.project_v7(dict(v7.source(), **copy.deepcopy(extra)), v7.NOW, lambda: True)
                self.assertNotIn(marker, json.dumps(got))


class Bookings(Scratch):
    def setUp(self):
        super().setUp()
        x86_hosts.add("x86-saga", "saga.internal", "op", "/home/op/.ssh/id_ed25519", 4, False, key=tx.key())
        x86_hosts.add("x86-munin", "munin.internal", "op", "/home/op/.ssh/id_ed25519", 4, True, key=tx.key())
        tx.X86Tests.admit(self)

    def test_bookings_show_beside_cluster_task_memory(self):
        empty = server.dispatch_bookings(time.time())
        self.assertTrue(empty["available"])
        self.assertEqual([h["name"] for h in empty["hosts"]], ["x86-munin", "x86-saga"])
        self.assertEqual(empty["bookings"], [])
        x86_book.book("x86-munin", 3000, 600, OWNER)
        x86_book.book("x86-munin", 1000, 600, "ymir-gleipnir")
        x86_book.reserve("x86-munin", 7000, 1 << 30)
        try:
            out = server.dispatch_bookings(time.time())
        finally:
            x86_book.unreserve()
        json.dumps(out, allow_nan=False)
        munin = {h["name"]: h for h in out["hosts"]}["x86-munin"]
        self.assertEqual((munin["booked_mib"], munin["bookings"], munin["owners"], munin["tasks_mib"]),
                         (4000, 2, [OWNER, "ymir-gleipnir"], 7000))
        self.assertEqual([(b["host"], b["mib"], b["owner"]) for b in out["bookings"]],
                         [("x86-munin", 3000, OWNER), ("x86-munin", 1000, "ymir-gleipnir")])
        self.assertTrue(all(b["id"].startswith("bk-") and 0 < b["remaining_s"] <= 600 for b in out["bookings"]))
        self.assertNotIn("munin.internal", json.dumps(out))  # host addresses stay in the records

    def test_a_broken_booking_store_leaves_the_tab(self):
        self.write(status_doc())
        with patch("x86_book.listing", side_effect=OSError("gone")):
            data = server.dispatch()
        self.assertFalse(data["bookings"]["available"])
        self.assertEqual(data["bookings"]["reason"], "OSError: bookings unreadable")
        self.assertTrue(data["sindri"]["available"])


class FeedIsolation(Scratch):
    def dispatch_body(self):
        self.write(status_doc())
        x86_hosts.add("x86-munin", "munin.internal", "op", "/home/op/.ssh/id_ed25519", 4, True, key=tx.key())
        tx.X86Tests.admit(self)
        x86_book.book("x86-munin", 3000, 600, OWNER)
        body = server.dispatch()
        self.assertTrue(body["sindri"]["available"] and body["bookings"]["bookings"])
        return body

    def test_every_feed_projection_is_byte_identical_with_and_without_dispatch_data(self):
        body = self.dispatch_body()
        cases = (
            ("v1", feed.project, v2.viewer),
            ("v2", lambda d, n: feed.project_v2(d, n, running=lambda: True), v2.viewer),
            ("v3", lambda d, n: feed.project_v3(d, n, running=lambda: True), v3.general_viewer),
            ("v4", lambda d, n: feed.project_v4(d, n, running=lambda: True), lambda: v4.viewer(v4.MUNIN_READY)),
            ("v5", lambda d, n: feed.project_v5(d, n, running=lambda: True), lambda: v5.viewer(v5.raw())),
            ("v6", lambda d, n: feed.project_v6(d, n, running=lambda: True), v6.viewer),
        )
        for name, project, fixture in cases:
            with self.subTest(version=name):
                plain = fixture()
                expected = json.dumps(project(copy.deepcopy(plain), v2.NOW), sort_keys=True)
                # Even if the dispatch body were ever merged into /api/status, under any key, no projection carries it.
                for extra in (dict(dispatch=body), dict(sindri=body["sindri"], bookings=body["bookings"]),
                              dict(dispatch=dict(available=False, reason="X"))):
                    mixed = dict(copy.deepcopy(plain), **copy.deepcopy(extra))
                    got = json.dumps(project(mixed, v2.NOW), sort_keys=True)
                    self.assertEqual(got, expected)
                    for word in (OWNER, JOB, "bk-", "munin", "sindri", "booking"):  # "dispatch" is a feed field (v5+)
                        self.assertNotIn(word, got)

    def test_status_snapshot_is_unchanged_by_the_dispatch_file(self):
        without = server.snapshot()
        self.dispatch_body()
        with_file = server.snapshot()
        for data in (without, with_file):
            data.pop("generated_at")
            data["x86"] = None  # the x86 group legitimately changes with the booking above
        self.assertEqual(without, with_file)
        self.assertNotIn("sindri", json.dumps(with_file))
        self.assertNotIn(JOB, json.dumps(with_file))
        self.assertNotIn("dispatch", server.snapshot())


class Endpoint(Scratch):
    def test_api_dispatch_shape_and_routes(self):
        self.write(status_doc())
        (self.pool / "index.html").write_bytes(b"fixed")
        with patch.object(server, "HERE", self.pool), server.Viewer(port=0) as httpd:
            thread = threading.Thread(target=httpd.serve_forever, args=(0.02,), daemon=True)
            thread.start()
            self.addCleanup(thread.join, 1)
            try:
                def fetch(path, code, method="GET", **headers):
                    client = http.client.HTTPConnection(*httpd.server_address, timeout=3)
                    try:
                        client.request(method, path, headers=headers)
                        response = client.getresponse()
                        self.assertEqual(response.status, code)
                        self.assertEqual(response.getheader("Cache-Control"), "no-store")
                        self.assertIsNone(response.getheader("Access-Control-Allow-Origin"))
                        return response.read()
                    finally:
                        client.close()

                data = json.loads(fetch("/api/dispatch", 200))
                self.assertEqual(sorted(data), ["bookings", "generated_at", "hanging", "sindri", "stale", "version"])
                self.assertEqual((data["version"], data["stale"]), (1, False))
                self.assertEqual(sorted(data["sindri"]), sorted(["available", "reason", "generated", "age_s", "stale",
                                                                 "stale_after_s", "truncated", "dropped", "hosts",
                                                                 "jobs", "queue",
                                                                 "finished", "finished_total"]))
                self.assertEqual(sorted(data["sindri"]["hosts"][0]), sorted(["name", "enabled", "eligible", "held",
                                                                             "cluster_record", "probe_age_s",
                                                                             "failing", "providers", "caps"]))
                self.assertEqual(sorted(data["sindri"]["jobs"][0]), sorted(["id", "name", "host", "provider", "mode",
                                                                            "owner", "booking", "started", "age_s", "where",
                                                                            "repo", "keep", "waiting_since", "ended"]))
                self.assertEqual(sorted(data["sindri"]["queue"]), sorted(["host", "runner", "heartbeat_age_s",
                                                                          "waiting", "tickets"]))
                self.assertEqual(sorted(data["bookings"]), sorted(["available", "reason", "hosts", "bookings",
                                                                   "unreadable", "max_seconds"]))
                self.assertEqual(data["sindri"]["jobs"][0]["owner"], OWNER)
                status = fetch("/api/status", 200)
                self.assertNotIn(b"sindri", status)
                self.assertNotIn(OWNER.encode(), status)
                self.assertEqual(fetch("/api/dispatch", 200, "HEAD"), b"")
                fetch("/api/dispatch", 403, Host="PRIVATE")
                fetch("/api/dispatch", 403, **{"Sec-Fetch-Site": "cross-site"})
                fetch("/api/dispatch?x", 404)
                for method in ("POST", "PUT", "DELETE"):
                    fetch("/api/dispatch", 405, method)
                self.path.unlink()
                httpd.dispatch.until = 0
                self.assertEqual(json.loads(fetch("/api/dispatch", 200))["sindri"]["reason"], "status file missing")
            finally:
                httpd.shutdown()

    def test_dispatch_cache_reuses_for_five_seconds_and_logs_slow_builds(self):
        calls = []
        cache = server.Cache(lambda: calls.append(1) or dict(version=1), "dispatch")
        cache.status()
        cache.status()
        self.assertEqual(len(calls), 1)
        clock = iter([0.0, 0.0, 7.0, 7.0, 7.0])
        with patch.object(server.time, "monotonic", lambda: next(clock)), \
                patch("sys.stderr", new_callable=__import__("io").StringIO) as err:
            cache.until = 0
            cache.status()
        self.assertIn("slow dispatch build 7.0s", err.getvalue())

    def test_dispatch_reads_and_writes_nothing_else(self):
        self.write(status_doc())
        before = sorted(str(p) for p in self.root.rglob("*"))
        server.dispatch()
        self.assertEqual(sorted(str(p) for p in self.root.rglob("*")), before)
        imported = set()
        for node in ast.walk(ast.parse((HERE / "server.py").read_text())):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                imported.add(node.module.split(".")[0])
        self.assertFalse(imported & {"subprocess", "urllib", "socket", "requests", "pool", "core", "app"}, imported)


if __name__ == "__main__":
    unittest.main()

"""The intake watch in "Needs a look" (/api/intake). A scratch state file; no network, no gh."""
import http.client
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

import public_feed as feed
import server
import intake
import test_server_runs as tr

NOW = 1797930000
SHA = "0123456789abcdef0123456789abcdef01234567"
FAILED = "%019d-%012x" % (7, 7)


def state(**over):
    body = intake.empty()
    body.update(last_poll=intake.iso(NOW - 60), last_ok=intake.iso(NOW - 60), baseline_at=intake.iso(NOW - 900))
    body["pending"] = [
        dict(kind="pr", number=32, title="M110A study", url="https://github.com/%s/pull/32" % intake.REPO,
             first_seen="2026-12-22T09:03:00Z", head_sha=SHA, author="submitter", status="new"),
        dict(kind="issue", number=34, title="WID 0 integrity replay",
             url="https://github.com/%s/issues/34" % intake.REPO, first_seen="2026-12-22T09:05:00Z",
             author="asker", status="new"),
        dict(kind="comment", number=31, comment_id=9, title="Four-core M110A study",
             url="javascript:alert(1)", first_seen="2026-12-22T09:10:00Z", author="reviewer", status="new"),
    ]
    body["failures"] = [
        dict(id=FAILED, workload="mars-suite/modem-110-short", failure="InvalidEvidence",
             first_seen="2026-12-22T09:12:00Z", status="new"),
        dict(id="%019d-%012x" % (1, 1), workload="x", failure="old", first_seen="x", status="baseline"),
    ]
    body.update(over)
    return body


class Strip(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.path = Path(scratch.name) / "intake.json"
        setting = patch.object(server, "INTAKE_STATE", self.path)
        setting.start()
        self.addCleanup(setting.stop)

    def view(self, **over):
        intake.save(state(**over), self.path)
        return server.intake_view(NOW)

    def test_pending_items_and_new_failures_become_strip_rows(self):
        body = self.view()
        self.assertEqual((body["available"], body["pending"], body["failures"]), (True, 3, 1))
        rows = body["items"]
        self.assertEqual([r["level"] for r in rows], ["failed", "queued", "queued", "queued"])
        self.assertEqual(rows[0]["text"], "Request %s (mars-suite/modem-110-short) failed: InvalidEvidence "
                                          "(first seen 2026-12-22 09:12Z)." % FAILED)
        self.assertEqual(rows[0]["command"], "./fleet intake done " + FAILED)
        self.assertEqual(rows[1]["text"], "New pull request #32 touching workloads/: M110A study "
                                          "(by submitter, head 0123456789ab, first seen 2026-12-22 09:03Z).")
        self.assertEqual(rows[1]["url"], "https://github.com/%s/pull/32" % intake.REPO)
        self.assertEqual(rows[1]["command"], "./fleet intake done 32")
        self.assertEqual(rows[2]["text"], "New issue #34: WID 0 integrity replay "
                                          "(by asker, first seen 2026-12-22 09:05Z).")
        self.assertEqual(rows[3]["text"], "New comment on #31, Four-core M110A study "
                                          "(by reviewer, first seen 2026-12-22 09:10Z).")
        self.assertIsNone(rows[3]["url"])   # only https://github.com/ links are passed on

    def test_one_row_per_thread(self):
        note = dict(kind="comment", title="T", url=None, first_seen="2026-12-22T09:10:00Z", author="a", status="new")
        first = state()["pending"][0]
        pending = [dict(note, number=60, comment_id=1), first, dict(note, number=60, comment_id=2),
                   dict(note, number=32, comment_id=3), dict(note, number=60, comment_id=4)]
        body = self.view(pending=pending, failures=[])
        self.assertEqual(body["pending"], 5)    # the count is still of items
        self.assertEqual([r["text"] for r in body["items"]],
                         ["3 new comments on #60, T (first seen 2026-12-22 09:10Z).",
                          "New pull request #32 touching workloads/: M110A study (by submitter, "
                          "head 0123456789ab, 1 new comment, first seen 2026-12-22 09:03Z)."])
        self.assertEqual([r["command"] for r in body["items"]], ["./fleet intake done 60", "./fleet intake done 32"])

    def test_nothing_pending_shows_nothing(self):
        body = self.view(pending=[], failures=[])
        self.assertEqual(body["items"], [])

    def test_a_watch_that_stopped_or_cannot_reach_github_says_so(self):
        rows = self.view(pending=[], failures=[], last_poll=intake.iso(NOW - 3600))["items"]
        self.assertEqual([r["level"] for r in rows], ["interrupted"])
        self.assertIn("last ran at", rows[0]["text"])
        rows = self.view(pending=[], failures=[], last_ok=intake.iso(NOW - 3600),
                         last_error=dict(at="x", reason="gh exit 1: HTTP 403: API rate limit exceeded"))["items"]
        self.assertIn("has not reached GitHub since", rows[0]["text"])
        self.assertIn("rate limit", rows[0]["text"])

    def test_missing_damaged_or_oversized_files_do_not_break_the_page(self):
        body = server.intake_view(NOW)
        self.assertFalse(body["available"])
        self.assertEqual(body["reason"], "no state file yet")
        self.path.write_text("{bad")
        self.assertEqual(server.intake_view(NOW)["reason"], "JSONDecodeError")
        self.path.write_bytes(b" " * (server.INTAKE_MAX_BYTES + 1))
        self.assertEqual(server.intake_view(NOW)["reason"], "ValueError")

    def test_long_lists_are_capped(self):
        many = [dict(kind="issue", number=n, title="t", url=None, first_seen="x", status="new")
                for n in range(server.INTAKE_ROWS + 5)]
        rows = self.view(pending=many, failures=[])["items"]
        self.assertEqual(len(rows), server.INTAKE_ROWS + 1)
        self.assertEqual(rows[-1]["text"], "5 more intake items not shown.")

    def test_the_page_renders_the_rows(self):
        script = (Path(server.__file__).parent / "runs.js").read_text()
        self.assertIn('get("api/intake").catch(() => null)', script)
        self.assertIn("state.intake.items", script)
        self.assertIn('indexOf("https://github.com/") === 0', script)
        for unsupported in ("?.", "??", "async ", "await ", "fetch(", "replaceChildren", "padStart"):
            self.assertNotIn(unsupported, script)


class StatusUntouched(tr.Ledger):
    def test_api_status_and_the_feed_are_byte_identical_with_intake_present(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        path = Path(scratch.name) / "intake.json"
        self.request(status="running", accepted=[1], total=10)
        with patch.object(server.time, "time", return_value=float(NOW)), \
                patch.object(server, "INTAKE_STATE", path):
            before = json.dumps(server.snapshot(), allow_nan=False).encode()
            fed = feed.project_v6(json.loads(before), NOW, lambda: True)
            intake.save(state(), path)
            server.intake_view()
            after = json.dumps(server.snapshot(), allow_nan=False).encode()
            self.assertEqual(after, before)
            self.assertEqual(feed.project_v6(json.loads(after), NOW, lambda: True), fed)
        self.assertEqual(sorted(json.loads(after)), tr.STATUS_KEYS)
        self.assertNotIn(b"intake", after)

    def test_api_intake_is_served_on_its_own_route(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        path = Path(scratch.name) / "intake.json"
        intake.save(state(), path)
        with patch.object(server, "INTAKE_STATE", path), server.Viewer(port=0) as httpd:
            thread = threading.Thread(target=httpd.serve_forever, args=(0.02,), daemon=True)
            thread.start()
            self.addCleanup(thread.join, 1)
            try:
                def fetch(route, code, **headers):
                    client = http.client.HTTPConnection(*httpd.server_address, timeout=3)
                    try:
                        client.request("GET", route, headers=headers)
                        response = client.getresponse()
                        self.assertEqual(response.status, code)
                        return response.read()
                    finally:
                        client.close()
                data = json.loads(fetch("/api/intake", 200))
                self.assertEqual(sorted(data), ["available", "failures", "generated_at", "items", "last_ok",
                                                "last_poll", "pending", "reason", "stale", "version"])
                self.assertEqual(data["pending"], 3)
                fetch("/api/intake", 403, Host="PRIVATE")
                fetch("/api/intake", 403, **{"Sec-Fetch-Site": "cross-site"})
                fetch("/api/intake?x", 404)
                self.assertNotIn(b"intake", fetch("/api/status", 200))
            finally:
                httpd.shutdown()


if __name__ == "__main__":
    unittest.main()

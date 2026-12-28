"""Publisher tests. Every request goes to a stub on 127.0.0.1. All data is synthetic."""
import contextlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
import unittest.mock
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import publish_feed as pub

NOW = 1767225600
FIXTURE = HERE / "public-v1.json.example"
SECRET = "SECRETtokenVALUE123"
PATH = "/admin/api/cluster"


def snapshot(step=0):
    doc = json.loads(FIXTURE.read_text())
    doc["seq"] += step
    doc["utc"] = "2026-01-01T00:%02d:%02dZ" % divmod(step, 60)
    return json.dumps(doc, separators=(",", ":"), sort_keys=True).encode() + b"\n"


class Stub:
    """Answers from a script: a list of (status, text) pairs, the last one repeating."""

    def __init__(self, script, hook=None):
        self.script, self.hook, self.seen = list(script), hook, []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                outer.seen.append((self.path, dict(self.headers), body))
                if outer.hook:
                    outer.hook(len(outer.seen))
                status, text = outer.script.pop(0) if len(outer.script) > 1 else outer.script[0]
                if status == "hang":
                    threading.Event().wait(0.4)
                    return
                data = text.encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.url = "http://127.0.0.1:%d%s" % (self.server.server_address[1], PATH)

    def __enter__(self):
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.box = root / "box"
        self.box.mkdir()
        self.file = self.box / "cluster-watch.json"
        self.file.write_bytes(snapshot())
        self.cfg = root / "cfg"
        self.cfg.mkdir(mode=0o700)
        self.cfg.chmod(0o700)
        self.token = self.cfg / "token"
        self.token.write_text(SECRET + "\n")
        self.token.chmod(0o600)
        self.state = root / "state.json"
        self.sleeps = []

    def go(self, url, **kw):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = pub.run(url, self.file, self.token, self.state, sleep=self.sleeps.append,
                           clock=lambda: NOW, **kw)
        self.output = out.getvalue() + err.getvalue()
        self.assertNotIn(SECRET, self.output)
        return code

    def acked(self):
        return json.loads(self.state.read_text())

    def stop_marker(self):
        return self.state.with_name(self.state.name + ".stop")


class Answers(Case):
    def test_200_stored_true_and_false(self):
        for text in ('{"stored": true, "seq": 1767225600}', '{"stored": false, "seq": 1767225600}'):
            self.state.unlink(missing_ok=True)
            with Stub([(200, text)]) as stub:
                self.assertEqual(self.go(stub.url), pub.OK)
            path, headers, body = stub.seen[0]
            self.assertEqual(path, PATH)
            self.assertEqual(body, self.file.read_bytes())
            self.assertEqual(headers["Content-Type"], "application/json")
            self.assertEqual(headers["Authorization"], "Bearer " + SECRET)
            self.assertEqual(self.acked()["acked"], NOW)
            self.assertEqual(self.state.stat().st_mode & 0o777, 0o600)
            self.assertEqual(self.sleeps, [])

    def test_rejections_are_recorded_and_never_resent(self):
        for status, text in ((400, "fleet.holds: must add up to fleet.held"), (413, "body: at most 4096 bytes"),
                             (409, "seq: older than the stored snapshot")):
            self.state.unlink(missing_ok=True)
            with Stub([(status, text)]) as stub:
                self.assertEqual(self.go(stub.url), pub.REJECTED)
                self.assertIn(text, self.output)
                self.assertEqual(len(stub.seen), 1)
                self.assertEqual(self.go(stub.url), pub.OK)  # settled, nothing sent
                self.assertEqual(len(stub.seen), 1)
            self.assertEqual(self.acked()["rejected"], [NOW])
        self.assertEqual(self.sleeps, [])

    def test_long_reason_is_truncated(self):
        with Stub([(400, "x" * 400)]) as stub:
            self.go(stub.url)
        self.assertNotIn("x" * 200, self.output)

    def test_a_403_stops_publishing_at_once(self):
        with Stub([(403, "not the cluster feed")]) as stub:
            self.assertEqual(self.go(stub.url), pub.TOKEN)
            self.assertIn("403", self.stop_marker().read_text())
            self.assertEqual(self.go(stub.url), pub.REFUSED)
            self.assertIn("token", self.output)
            self.assertEqual(len(stub.seen), 1)
        self.stop_marker().unlink()
        with Stub([(200, "{}")]) as stub:
            self.assertEqual(self.go(stub.url), pub.OK)
        self.assertEqual(self.sleeps, [])

    def test_405_is_not_retried_or_recorded(self):
        with Stub([(405, "POST a snapshot")]) as stub:
            self.assertEqual(self.go(stub.url), pub.REJECTED)
            self.assertEqual(len(stub.seen), 1)
        self.assertFalse(self.state.exists())

    def test_retry_classes_then_give_up(self):
        for status in (429, 500, 503):
            self.sleeps.clear()
            with Stub([(status, "busy")]) as stub:
                self.assertEqual(self.go(stub.url), pub.UNDELIVERED)
                self.assertEqual(len(stub.seen), 4)
            self.assertEqual(self.sleeps, [15, 30, 60])
            self.assertEqual({b for _, _, b in stub.seen}, {self.file.read_bytes()})
            self.assertFalse(self.state.exists())

    def test_retry_recovers(self):
        with Stub([(503, ""), (200, '{"stored": true}')]) as stub:
            self.assertEqual(self.go(stub.url), pub.OK)
        self.assertEqual(self.sleeps, [15])
        self.assertEqual(self.acked()["acked"], NOW)

    def test_timeout_is_retried(self):
        with Stub([("hang", "")]) as stub:
            self.assertEqual(self.go(stub.url, timeout=0.1), pub.UNDELIVERED)
            self.assertEqual(len(stub.seen), 4)
        self.assertEqual(self.sleeps, [15, 30, 60])

    def test_no_answer(self):
        with Stub([(200, "")]) as stub:
            url = stub.url
        self.assertEqual(self.go(url), pub.UNDELIVERED)
        self.assertEqual(self.sleeps, [15, 30, 60])

    def test_switches_to_newer_snapshot_during_retry(self):
        newer = snapshot(60)
        with Stub([(503, ""), (200, "{}")]) as stub:
            sleeps_append = lambda s: (self.sleeps.append(s), self.file.write_bytes(newer))
            out = io.StringIO()
            with contextlib.redirect_stderr(out):
                code = pub.run(stub.url, self.file, self.token, self.state, sleep=sleeps_append, clock=lambda: NOW)
        self.assertEqual(code, pub.OK)
        self.assertEqual([b for _, _, b in stub.seen], [snapshot(), newer])
        self.assertEqual(self.acked()["acked"], NOW + 60)

    def test_invalid_newer_snapshot_is_ignored(self):
        with Stub([(503, ""), (200, "{}")]) as stub:
            out = io.StringIO()
            with contextlib.redirect_stderr(out):
                code = pub.run(stub.url, self.file, self.token, self.state, clock=lambda: NOW,
                               sleep=lambda s: self.file.write_bytes(b"{broken"))
        self.assertEqual(code, pub.OK)
        self.assertEqual({b for _, _, b in stub.seen}, {snapshot()})


class Refusal(Case):
    """A 401 is retried by later runs for a limited time, one request a run, then stops the feed."""

    def at(self, url, step):
        self.file.write_bytes(snapshot(step))
        out = io.StringIO()
        with contextlib.redirect_stderr(out):
            code = pub.run(url, self.file, self.token, self.state, sleep=self.sleeps.append,
                           clock=lambda: NOW + step)
        self.output = out.getvalue()
        self.assertNotIn(SECRET, self.output)
        return code

    def refused(self):
        return self.state.with_name(self.state.name + ".refused")

    def test_a_site_reboot_does_not_stop_the_feed(self):
        with Stub([(200, "{}"), (401, "bad token"), (401, "bad token"), (200, "{}")]) as stub:
            codes = [self.at(stub.url, step) for step in (0, 60, 120, 180)]
            self.assertEqual(len(stub.seen), 4)  # one request a run
        self.assertEqual(codes, [pub.OK, pub.UNDELIVERED, pub.UNDELIVERED, pub.OK])
        self.assertFalse(self.stop_marker().exists())
        self.assertFalse(self.refused().exists())
        self.assertEqual(self.sleeps, [])

    def test_a_lasting_401_stops_the_feed(self):
        with Stub([(401, "bad token")]) as stub:
            for step in range(0, pub.REFUSED_FOR, 60):
                self.assertEqual(self.at(stub.url, step), pub.UNDELIVERED, step)
                self.assertFalse(self.stop_marker().exists())
            self.assertIn("STALE", self.output)  # it shows long before it stops
            self.assertEqual(self.at(stub.url, pub.REFUSED_FOR), pub.TOKEN)
            self.assertIn("401", self.stop_marker().read_text())
            sent = len(stub.seen)
            self.assertEqual(sent, pub.REFUSED_FOR // 60 + 1)
            self.assertEqual(self.at(stub.url, pub.REFUSED_FOR + 60), pub.REFUSED)
            self.assertEqual(len(stub.seen), sent)
            self.stop_marker().unlink()  # a person cleared it: the next 401 gets the full time again
            self.assertEqual(self.at(stub.url, pub.REFUSED_FOR + 120), pub.UNDELIVERED)

    def test_an_accepted_token_ends_the_refusal(self):
        for status in (200, 400, 409, 413):
            self.state.unlink(missing_ok=True)
            with Stub([(401, ""), (status, "x"), (401, "")]) as stub:
                self.at(stub.url, 0)
                self.at(stub.url, 60)
                self.assertFalse(self.refused().exists(), status)
                self.at(stub.url, 120)
            self.assertEqual(json.loads(self.refused().read_text()), {"first": NOW + 120, "last": NOW + 120})

    def test_a_server_error_does_not_end_the_refusal(self):
        with Stub([(401, ""), (503, ""), (503, ""), (503, ""), (503, ""), (401, "")]) as stub:
            for step in (0, 60, 240):
                self.assertEqual(self.at(stub.url, step), pub.UNDELIVERED)
        self.assertEqual(json.loads(self.refused().read_text()), {"first": NOW, "last": NOW + 240})

    def test_two_reboots_far_apart_are_two_refusals(self):
        with Stub([(401, "")]) as stub:
            self.assertEqual(self.at(stub.url, 0), pub.UNDELIVERED)
            self.assertEqual(self.at(stub.url, 3000), pub.UNDELIVERED)
        self.assertFalse(self.stop_marker().exists())

    def test_a_damaged_or_future_record_starts_again(self):
        for text in ("{", "[]", '{"first": "x", "last": 1}', json.dumps(dict(first=NOW + 9, last=NOW + 9))):
            self.refused().write_text(text)
            with Stub([(401, "")]) as stub:
                self.assertEqual(self.at(stub.url, 0), pub.UNDELIVERED)
            self.assertEqual(json.loads(self.refused().read_text()), {"first": NOW, "last": NOW})


class Guards(Case):
    def test_skip_when_not_newer(self):
        self.state.write_text(json.dumps({"acked": NOW, "rejected": []}))
        with Stub([(200, "{}")]) as stub:
            self.assertEqual(self.go(stub.url), pub.OK)
            self.assertEqual(stub.seen, [])
            self.file.write_bytes(snapshot(60))
            self.assertEqual(self.go(stub.url), pub.OK)
            self.assertEqual(len(stub.seen), 1)

    def test_token_permissions(self):
        with Stub([(200, "{}")]) as stub:
            self.token.chmod(0o640)
            self.assertEqual(self.go(stub.url), pub.REFUSED)
            self.token.chmod(0o600)
            self.cfg.chmod(0o755)
            self.assertEqual(self.go(stub.url), pub.REFUSED)
            self.cfg.chmod(0o700)
            self.assertEqual(self.go(stub.url), pub.OK)
            self.assertEqual(len(stub.seen), 1)

    def test_token_symlink_and_content(self):
        link = self.cfg / "link"
        link.symlink_to(self.token)
        with self.assertRaises(pub.Refused):
            pub.read_token(link)
        self.token.write_text("two words\n")
        with self.assertRaises(pub.Refused) as caught:
            pub.read_token(self.token)
        self.assertNotIn("two words", str(caught.exception))

    def test_missing_token(self):
        self.token.unlink()
        with Stub([(200, "{}")]) as stub:
            self.assertEqual(self.go(stub.url), pub.REFUSED)
            self.assertEqual(stub.seen, [])

    def test_invalid_or_missing_snapshot(self):
        with Stub([(200, "{}")]) as stub:
            self.file.write_bytes(b'{"untrusted":"PRIVATE"}')
            self.assertEqual(self.go(stub.url), pub.REFUSED)
            self.file.write_bytes(snapshot() + b" " * 16385)
            self.assertEqual(self.go(stub.url), pub.REFUSED)
            self.file.unlink()
            self.assertEqual(self.go(stub.url), pub.REFUSED)
            self.assertEqual(stub.seen, [])

    def test_url_rules(self):
        for url in ("http://marscom.app/x", "ftp://127.0.0.1/x", "http://u:p@127.0.0.1/x", "/x", ""):
            self.assertEqual(self.go(url), pub.REFUSED, url)

    def test_no_default_url(self):
        with self.assertRaises(SystemExit) as caught, contextlib.redirect_stderr(io.StringIO()):
            pub.main([])
        self.assertEqual(caught.exception.code, 2)
        self.assertNotIn("marscom.app", Path(pub.__file__).read_text())

    def test_cli_runs_end_to_end(self):
        with Stub([(200, "{}")]) as stub:
            err = io.StringIO()
            with self.assertRaises(SystemExit) as caught, contextlib.redirect_stderr(err):
                pub.main(["--url", stub.url, "--outbox", str(self.file), "--token-file", str(self.token),
                          "--state", str(self.state)])
        self.assertEqual(caught.exception.code, 0)
        self.assertNotIn(SECRET, err.getvalue())
        self.assertEqual(len(stub.seen), 1)


class Freshness(Case):
    """The last successful send is recorded; a run that finds it older than three intervals says so and fails."""

    def sent(self):
        return json.loads(pub.feed_freshness.path_for(self.state).read_text())

    def at(self, url, now):
        out = io.StringIO()
        with contextlib.redirect_stderr(out):
            code = pub.run(url, self.file, self.token, self.state, sleep=self.sleeps.append, clock=lambda: now)
        self.output = out.getvalue()
        return code

    def test_a_successful_send_records_seq_and_time(self):
        with Stub([(200, "{}")]) as stub:
            self.assertEqual(self.go(stub.url), pub.OK)
        self.assertEqual(self.sent(), {"seq": NOW, "time": NOW, "since": NOW})
        self.assertNotIn("STALE", self.output)
        self.assertEqual(pub.feed_freshness.path_for(self.state).stat().st_mode & 0o777, 0o600)

    def test_a_rejected_or_undelivered_send_records_nothing_as_sent(self):
        with Stub([(400, "bad")]) as stub:
            self.assertEqual(self.go(stub.url), pub.REJECTED)
        self.assertNotIn("time", self.sent())

    def test_nothing_new_past_three_intervals_logs_stale_and_exits_nonzero(self):
        with Stub([(200, "{}")]) as stub:
            self.assertEqual(self.at(stub.url, NOW), pub.OK)
            self.assertEqual(self.at(stub.url, NOW + 180), pub.OK)  # exactly three intervals is not yet stale
            self.assertNotIn("STALE", self.output)
            code = self.at(stub.url, NOW + 181)  # the same seq: the exporter has stopped
        self.assertEqual(code, pub.STALE)
        self.assertNotEqual(code, 0)
        self.assertIn("cluster-publish: STALE last_sent=2026-01-01T00:00:00Z age=181s", self.output)
        self.assertEqual(len(stub.seen), 1)

    def test_a_new_send_clears_the_stale_state(self):
        with Stub([(200, "{}")]) as stub:
            self.at(stub.url, NOW)
            self.assertEqual(self.at(stub.url, NOW + 600), pub.STALE)
            self.file.write_bytes(snapshot(600))
            self.assertEqual(self.at(stub.url, NOW + 600), pub.OK)
        self.assertEqual(self.sent()["time"], NOW + 600)

    def test_a_publisher_that_never_sends_goes_stale_from_its_first_run(self):
        with Stub([(503, "")]) as stub:
            self.assertEqual(self.at(stub.url, NOW), pub.UNDELIVERED)
            self.assertNotIn("STALE", self.output)
            code = self.at(stub.url, NOW + 200)
        self.assertEqual(code, pub.UNDELIVERED)  # an earlier failure keeps its own code
        self.assertIn("STALE last_sent=never age=200s", self.output)

    def test_a_refused_run_leaves_no_state_file_but_still_reports_stale(self):
        self.token.write_text("")
        self.assertEqual(self.at("http://127.0.0.1:9/x", NOW), pub.REFUSED)
        self.assertFalse(self.state.exists())
        self.assertEqual(self.at("http://127.0.0.1:9/x", NOW + 500), pub.REFUSED)
        self.assertIn("STALE", self.output)

    def test_an_unwritable_freshness_file_does_not_stop_a_send(self):
        with Stub([(200, "{}")]) as stub, unittest.mock.patch.object(
                pub.feed_freshness, "write", side_effect=OSError("read-only")):
            self.assertEqual(self.at(stub.url, NOW), pub.OK)
        self.assertEqual(len(stub.seen), 1)


if __name__ == "__main__":
    unittest.main()

"""The run view (/api/runs): logical runs over requeue and resubmission chains, lanes, soak pass strips.

Scratch pool only. /api/status is checked unchanged, so the public feed cannot see the new keys.
"""
import http.client
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import public_feed as feed
import server

FULL = "mars-suite/modem-110-full-x86"   # x86 lane
SHORT = "mars-suite/modem-110-short"     # arm64 lane
SWEEP = "rhizomatica/mercury-rung-sweep"
HERE = Path(__file__).resolve().parent
PIN = dict(workload=FULL, manifest="m" * 64, bundle="b" * 64, worker="w1")
STATUS_KEYS = ["fleet", "general", "generated_at", "job", "queue", "recent", "soak_queue", "stale",
               "throughput", "version", "waves", "x86", "yielded"]


def put(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value))


def task(n):
    return "%032x" % n


class Ledger(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.pool = Path(scratch.name)
        (self.pool / "enrolled").mkdir()
        for setting in (patch.object(server.spool, "POOL", self.pool),
                        patch.object(server.manage, "state", return_value={})):
            setting.start()
            self.addCleanup(setting.stop)
        server._unit_cache.clear()
        server._link_cache.clear()
        self.addCleanup(server._link_cache.clear)
        self.count = 0

    def request(self, workload=FULL, status="interrupted", accepted=(), carried=(), pin=None, total=None,
                **more):
        """A general request, one attempt. accepted are task numbers in its accepted/; carried are among them
        and listed in its carried file. Later calls are later requests."""
        self.count += 1
        key = "%019d-%012x" % (self.count, self.count)
        lane = "x86_64" if workload.endswith("-x86") else "arm64"
        record = dict(id=key, workload=workload, runner="general", lane=lane, attempts=1, status=status,
                      created=1000 + self.count, started=2000 + 10 * self.count, build="x")
        if status in ("completed", "failed", "interrupted"):
            record["finished"] = 2005 + 10 * self.count
        record.update(more)
        put(self.pool / "requests" / key / "job", record)
        if status == "completed":
            put(self.pool / "requests" / key / "result",
                dict(workload=workload, tasks=total or len(accepted), accepted=total or len(accepted), missing=0))
        root = self.pool / "jobs" / (key + "-1")
        put(root / "context", dict(pin or dict(PIN, workload=workload)))
        (root / "accepted").mkdir(parents=True, exist_ok=True)
        for n in accepted:
            (root / "accepted" / (task(n) + ".zip")).write_bytes(b"z")
        if total is not None and status != "completed":
            put(root / "progress", dict(total=total))
        if carried:
            put(root / "carried", dict(tasks={task(n): "x" for n in carried}, sources=["x"], refused={}))
        return key

    def synthetic(self, status="completed"):
        self.count += 1
        key = "%019d-%012x" % (self.count, self.count)
        put(self.pool / "requests" / key / "job",
            dict(id=key, workload=server.spool.SYNTHETIC, attempts=1, status=status, created=1000 + self.count,
                 started=2000 + self.count, finished=2001 + self.count, build="x"))
        put(self.pool / "requests" / key / "result", dict(accepted=1024, missing=0))
        return key

    def runs(self, kind=None):
        data = server.runs_snapshot()
        return data, [r for r in data["runs"] if kind is None or r["kind"] == kind]


class Grouping(Ledger):
    def test_a_requeue_chain_folds_into_one_run(self):
        first = self.request(failure="reviewed build changed", accepted=[1])
        second = self.request(status="running", requeued_from=first, accepted=[1, 2], carried=[1], total=10)
        rows = self.runs("primary")[1]
        self.assertEqual(len(rows), 1)
        run = rows[0]
        self.assertEqual([link["how"] for link in run["links"]], ["submitted", "requeued"])
        self.assertEqual((run["status"], run["restarts"], run["resubmits"], run["links_total"]), ("running", 1, 0, 2))
        self.assertEqual(run["started"], 2010)
        self.assertIsNone(run["finished"])
        self.assertTrue(second)

    def test_a_resubmission_after_an_operator_stop_joins_the_same_run(self):
        self.request(failure="operator stop", accepted=[1])
        self.request(status="running", accepted=[1, 2], carried=[1], total=10)
        run, = self.runs("primary")[1]
        self.assertEqual([link["how"] for link in run["links"]], ["submitted", "resubmitted"])
        self.assertEqual((run["resubmits"], run["restarts"], run["cumulative"]), (1, 0, 2))
        self.assertEqual(run["links"][0]["failure"], "operator stop")

    def test_invalid_evidence_stays_inside_the_run_as_a_failed_attempt(self):
        self.request(status="failed", failure="InvalidEvidence")
        self.request(status="running", accepted=[1], total=10)
        run, = self.runs("primary")[1]
        self.assertEqual([link["status"] for link in run["links"]], ["failed", "running"])
        self.assertEqual(run["failed_attempts"], 1)

    def test_a_completed_run_closes_and_the_next_submission_starts_another(self):
        self.request(status="completed", accepted=[1, 2])
        self.request(status="running", accepted=[], total=2)
        rows = self.runs("primary")[1]
        self.assertEqual([r["status"] for r in rows], ["running", "completed"])
        self.assertTrue(all(r["links_total"] == 1 for r in rows))

    def test_a_requeue_link_always_joins_even_across_workload_runs(self):
        done = self.request(status="completed", accepted=[1])
        self.request(status="running", requeued_from=done, total=2)  # the controller said it continues done
        run, = self.runs("primary")[1]
        self.assertEqual(run["links_total"], 2)

    def test_other_workloads_do_not_join(self):
        self.request(workload=FULL, failure="operator stop")
        self.request(workload=SHORT, status="running", total=3)
        self.assertEqual(len(self.runs("primary")[1]), 2)


class Cumulative(Ledger):
    def test_union_not_sum_a_carried_receipt_counts_once(self):
        first = self.request(failure="reviewed build changed", accepted=[1, 2])
        self.request(status="running", requeued_from=first, accepted=[1, 2, 3], carried=[1, 2], total=10)
        run, = self.runs("primary")[1]
        self.assertEqual(run["cumulative"], 3)
        self.assertEqual(run["current_completed"], 3)
        self.assertEqual([(l["added"], l["held"]) for l in run["links"]], [(2, 2), (1, 3)])

    def test_a_new_worker_digest_resets_cumulative_and_says_so(self):
        first = self.request(failure="reviewed build changed", accepted=[1, 2, 3])
        self.request(status="running", requeued_from=first, accepted=[9], total=10, pin=dict(PIN, worker="w2"))
        run, = self.runs("primary")[1]
        self.assertEqual(run["cumulative"], 1)  # the old link's receipts cannot credit this worker
        self.assertTrue(run["pin_reset"])
        self.assertEqual(run["links"][1]["how"], "requeued, new worker")
        self.assertEqual([(l["added"], l["held"], l["pin_reset"]) for l in run["links"]],
                         [(3, 3, False), (1, 1, True)])

    def test_a_new_manifest_pin_is_named_as_such(self):
        self.request(failure="operator stop", accepted=[1])
        self.request(status="running", accepted=[], total=4, pin=dict(PIN, manifest="n" * 64))
        run, = self.runs("primary")[1]
        self.assertEqual(run["links"][1]["how"], "resubmitted, new pin")
        self.assertEqual(run["cumulative"], 0)

    def test_a_completed_run_shows_its_total(self):
        first = self.request(failure="reviewed build changed", accepted=[1])
        self.request(status="completed", requeued_from=first, accepted=[1, 2, 3], carried=[1])
        run, = self.runs("primary")[1]
        self.assertEqual((run["status"], run["cumulative"], run["total"]), ("completed", 3, 3))


class Statuses(Ledger):
    def test_a_legacy_build_change_failure_shows_as_interrupted_and_is_counted(self):
        self.request(status="failed", failure="reviewed build changed")
        self.request(status="failed", failure="ValueError", workload=SHORT)
        data, rows = self.runs("primary")
        by_title = {r["title"]: r["status"] for r in rows}
        self.assertEqual(by_title, {FULL: "interrupted", SHORT: "failed"})
        self.assertEqual(data["legacy_failed"], 1)
        self.assertEqual(data["run_counts"]["primary"]["interrupted"], 1)
        self.assertEqual(data["run_counts"]["primary"]["failed"], 1)

    def test_the_synthetic_controls_fold_into_one_row(self):
        for _ in range(3):
            self.synthetic()
        data, rows = self.runs()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["kind"], "control")
        self.assertEqual(rows[0]["controls"], dict(count=3, completed=3, failed=0, interrupted=0))
        self.assertEqual(rows[0]["total"], 1024)

    def test_runs_are_capped_at_500_with_the_running_one_first(self):
        for n in range(520):
            self.request(workload=SHORT, status="completed", accepted=[1])
        self.request(status="running", total=3)
        data, rows = self.runs()
        self.assertEqual((len(rows), data["runs_total"]), (500, 521))
        self.assertEqual(rows[0]["status"], "running")
        self.assertEqual(data["run_counts"]["primary"]["completed"], 520)

    def test_a_bad_record_keeps_its_row_and_the_page_stays_up(self):
        self.request(workload=SHORT, status="completed", accepted=[1])
        broken = "%019d-%012x" % (900, 900)
        (self.pool / "requests" / broken).mkdir(parents=True)
        (self.pool / "requests" / broken / "job").write_text("{not json")
        self.request(status="interrupted", failure="operator stop", attempts=9)  # describe() refuses it
        data, rows = self.runs()
        self.assertEqual(data["requests"], 3)
        statuses = sorted(r["status"] for r in rows)
        self.assertIn("unreadable", statuses)
        self.assertIn("completed", statuses)
        odd = [r for r in rows if r["title"] == FULL]
        self.assertEqual(len(odd), 1)
        self.assertEqual(odd[0]["links"][0]["error"], "ValueError")
        json.dumps(data, allow_nan=False)

    def test_a_finished_request_is_read_once_until_it_changes(self):
        key = self.request(status="interrupted", failure="operator stop", accepted=[1])
        with patch.object(server, "describe", wraps=server.describe) as seen:
            server.runs_snapshot()
            server.runs_snapshot()
            self.assertEqual(seen.call_count, 1)
            os.utime(self.pool / "requests" / key / "job", ns=(1, 1))
            server.runs_snapshot()
            self.assertEqual(seen.call_count, 2)


def entry(name, priority, stop="until-removed", issue=1):
    return dict(workload=name, manifest="a" * 64, priority=priority, issue=issue, stop=stop)


class SoakAndLanes(Ledger):
    def soak_pass(self, item, status="completed", **more):
        return self.request(workload=item["workload"], status=status, soak=True,
                            nomination=server.spool.nomination(item), soak_pass=more.pop("n", 1),
                            stop=item["stop"], priority=item["priority"], issue=item["issue"],
                            primary="x", paused=more.pop("paused", False), **more)

    def test_soak_rows_carry_pass_strips_oldest_first(self):
        a = entry(SHORT, 1)
        self.soak_pass(a, status="failed", failure="reviewed build changed", n=1)
        self.soak_pass(a, status="completed", n=2)
        self.soak_pass(a, status="running", n=3, total=274)
        put(self.pool / "soaks.json", dict(soaks=[a]))
        put(self.pool / "soak-status.json", {"0:" + SHORT: "eligible"})
        data = server.runs_snapshot()
        lanes = {lane["lane"]: lane for lane in data["soak_queue"]["lanes"]}
        row, = lanes["arm64"]["rows"]
        self.assertEqual([(p["n"], p["status"]) for p in row["passes"]],
                         [(1, "interrupted"), (2, "completed"), (3, "running")])
        self.assertEqual(row["passes"][0]["failure"], "reviewed build changed")
        self.assertIsNone(row["passes"][1]["failure"])
        self.assertEqual((row["passes_total"], row["issue"]), (3, 1))
        self.assertIsNone(lanes["arm64"]["empty_reason"])
        self.assertEqual(lanes["x86_64"]["empty_reason"], "No soak is nominated for this lane in soaks.json.")
        self.assertEqual(len([r for r in data["runs"] if r["kind"] == "soak"]), 3)

    def test_an_ineligible_lane_gives_its_reason(self):
        b = entry(FULL, 1)
        put(self.pool / "soaks.json", dict(soaks=[b]))
        put(self.pool / "soak-status.json", {"0:" + FULL: "awaiting a completed primary request"})
        lanes = {lane["lane"]: lane for lane in server.runs_snapshot()["soak_queue"]["lanes"]}
        self.assertEqual(lanes["x86_64"]["empty_reason"], "No entry is eligible: awaiting a completed primary request")

    def test_both_lanes_show_their_own_work(self):
        a = entry(SHORT, 1)
        put(self.pool / "soaks.json", dict(soaks=[a]))
        put(self.pool / "soak-status.json", {"0:" + SHORT: "eligible"})
        self.soak_pass(a, status="running", n=4, total=274, accepted=[1])
        first = self.request(failure="reviewed build changed", accepted=[1, 2])
        live = self.request(status="running", requeued_from=first, accepted=[1, 2, 3, 4], carried=[1, 2], total=10)
        self.request(workload="mars-suite/kg7hf-110a-x86", status="queued")
        old = time.time() - 3 * 3600  # one of the live link's own receipts landed before the window
        os.utime(self.pool / "jobs" / (live + "-1") / "accepted" / (task(3) + ".zip"), (old, old))
        lanes = server.runs_snapshot()["lanes"]
        x86, pi = lanes["x86_64"], lanes["arm64"]
        self.assertEqual((x86["primary"]["title"], x86["primary"]["cumulative"]), (FULL, 4))
        self.assertNotIn("links", x86["primary"])
        self.assertIsNone(x86["soak"])
        self.assertEqual(x86["next"], dict(kind="primary", title="mars-suite/kg7hf-110a-x86", issue=19))
        self.assertEqual(x86["pace"]["receipts"], 1)  # carried 1, 2 and the old 3 are not this window's
        self.assertEqual(x86["pace"]["eta_s"], 6 * 7200)
        self.assertEqual(x86["empty_reason"], "No soak is nominated for this lane in soaks.json.")
        self.assertIsNone(pi["primary"])
        self.assertEqual((pi["soak"]["title"], pi["soak"]["soak_pass"]), (SHORT, 4))
        self.assertIsNone(pi["next"])  # the only entry is the one running
        self.assertEqual(pi["pace"]["receipts"], 1)

    def test_a_yielded_soak_is_paused_not_running(self):
        a = entry(SHORT, 1)
        put(self.pool / "soaks.json", dict(soaks=[a]))
        self.soak_pass(a, status="running", paused=True, total=274)
        self.request(workload=SWEEP, status="running", total=251)
        lanes = server.runs_snapshot()["lanes"]["arm64"]
        self.assertIsNone(lanes["soak"])
        self.assertEqual(lanes["paused_soak"]["title"], SHORT)
        self.assertEqual(lanes["primary"]["title"], SWEEP)


class Page(unittest.TestCase):
    def test_the_page_loads_the_run_view_and_keeps_the_old_panels_for_fallback(self):
        page = (HERE / "index.html").read_text()
        self.assertIn('<script src="/runs.js" defer></script>', page)
        for panel in ('id="work" class="panel old-only"', 'id="queue" class="panel old-only"',
                      'id="soak" class="panel old-only"', 'id="runs" class="panel new-only'):
            self.assertIn(panel, page)
        script = (HERE / "runs.js").read_text()
        for unsupported in ("?.", "??", "async ", "await ", "fetch(", "replaceChildren", "padStart"):
            self.assertNotIn(unsupported, script)  # older engines (wkhtmltoimage) must parse it
        self.assertEqual(server.ASSETS["/runs.js"], ("runs.js", "text/javascript"))


class StatusUntouched(Ledger):
    def test_api_status_and_the_feed_are_unchanged_by_the_run_view(self):
        a = entry(SHORT, 1)
        put(self.pool / "soaks.json", dict(soaks=[a]))
        put(self.pool / "soak-status.json", {"0:" + SHORT: "eligible"})
        first = self.request(failure="reviewed build changed", accepted=[1])
        self.request(status="running", requeued_from=first, accepted=[1, 2], carried=[1], total=10)
        with patch.object(server.time, "time", return_value=1797900000.0):
            before = server.snapshot()
            body = feed.project_v6(before, 1797900000, lambda: True)
            server.runs_snapshot()
            after = server.snapshot()
            self.assertEqual(json.dumps(after, sort_keys=True), json.dumps(before, sort_keys=True))
            self.assertEqual(feed.project_v6(after, 1797900000, lambda: True), body)
        self.assertEqual(sorted(after), STATUS_KEYS)
        for lane in after["soak_queue"]["lanes"]:
            self.assertNotIn("empty_reason", lane)
            for row in lane["rows"]:
                self.assertNotIn("passes", row)
        self.assertNotIn("runs", json.dumps(after))

    def test_api_runs_is_served_on_its_own_route(self):
        self.request(status="running", total=3)
        (self.pool / "index.html").write_bytes(b"fixed")
        (self.pool / "runs.js").write_bytes(b"script")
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
                        return response.read()
                    finally:
                        client.close()
                data = json.loads(fetch("/api/runs", 200))
                self.assertEqual(sorted(data), ["generated_at", "lanes", "legacy_failed", "requests", "run_counts",
                                                "runs", "runs_total", "soak_queue", "stale", "version"])
                self.assertEqual(sorted(data["lanes"]), ["arm64", "x86_64"])
                fetch("/api/runs", 403, Host="PRIVATE")
                fetch("/api/runs", 403, **{"Sec-Fetch-Site": "cross-site"})
                fetch("/api/runs?x", 404)
                self.assertNotIn("runs", json.loads(fetch("/api/status", 200)))
                self.assertEqual(fetch("/runs.js", 200), b"script")
            finally:
                httpd.shutdown()


if __name__ == "__main__":
    unittest.main()

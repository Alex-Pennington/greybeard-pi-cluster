"""The Workloads tab (/api/workloads): the union of every source, each disposition rule, the poke rule,
the endpoint's shape, /api/status left byte-identical and the build's cost at 200 workloads.

Scratch pool and scratch workloads/ only. Nothing here touches the live controller."""
import hashlib
import http.client
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import zipfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "provision"))
import public_feed as feed  # noqa: E402
import server  # noqa: E402
import workload_view as view  # noqa: E402
import workload_ledger as ledger  # noqa: E402
import general_job  # noqa: E402

NOW = 1797900000
DAY = 86400
STATUS_KEYS = ["fleet", "general", "generated_at", "job", "queue", "recent", "soak_queue", "stale",
               "throughput", "version", "waves", "x86", "yielded"]
ROW_KEYS = ["blocker", "bundle", "checks", "disposition", "issue", "kind", "lanes", "last_finished", "latest",
            "notes", "owner", "pin", "poke", "poke_reason", "pr", "primary", "reason", "retired", "since", "soaks",
            "workload"]


def put(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value))


def job_yaml(name, arch="arm64", bundle="b" * 64, loopback=False):
    project, job = name.split("/")
    text = ("schema_version: 2\nproject: %s\njob_name: %s\nbundle:\n  sha256: %s\nbuild:\n  architecture: %s\n"
            "  binaries:\n    bin/x: %s\ntarget:\n  architecture: %s\n  os: test\ntasks:\n"
            "  - {id: smoke, group: g, seed: 1%s}\n" % (project, job, bundle, arch, "c" * 64, arch,
                                                       ", network: loopback" if loopback else ""))
    return text.encode()


class Scratch(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.pool = self.root / "pool"
        (self.pool / "enrolled").mkdir(parents=True)
        self.registry = {}
        self.hosts = None   # x86 host -> set of bundle digests; None: no x86 evidence
        self.count = 0
        for target, attribute, value in (
                (server.spool, "POOL", self.pool), (general_job, "WORKLOADS", self.root / "workloads"),
                (general_job, "REGISTRY", self.registry), (general_job, "STORE", self.pool / "workloads" / "general"),
                (ledger, "POOL", self.pool)):
            patcher = patch.object(target, attribute, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        for patcher in (patch.object(server.manage, "state", return_value={}),
                        patch.object(view, "x86_hosts_staged", side_effect=lambda: self.hosts),
                        patch.object(view, "list_sessions", return_value="no claude CLI in tests")):
            patcher.start()
            self.addCleanup(patcher.stop)
        for cache in (view._facts, view._shown, view._digests, view._pending):
            cache.clear()
        view._live.update(checked=None, names=None, reason="not checked yet", running=False)
        server._link_cache.clear()

    # ---- fixtures ----
    def workload(self, name, register=True, arch="arm64", stage=True, loopback=False, pin=None):
        raw = job_yaml(name, arch, loopback=loopback)
        folder = self.root / "workloads" / name
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "job.yaml").write_bytes(raw)
        sha = hashlib.sha256(raw).hexdigest()
        if register:
            self.registry[name] = pin or sha
        if stage:
            store = self.pool / "workloads" / "general" / name
            store.mkdir(parents=True, exist_ok=True)
            (store / ("b" * 64 + ".zip")).write_bytes(b"zip")
        return sha

    def request(self, workload, status="completed", soak=False, manifest=None, general=True, **more):
        self.count += 1
        key = "%019d-%012x" % (NOW * 10**9 - 10**12 + self.count, self.count)
        record = dict(id=key, workload=workload, attempts=1, status=status, created=NOW - 3 * DAY + self.count,
                      started=NOW - 3 * DAY + 10 * self.count, build="x")
        if general:
            record.update(runner="general", lane="x86_64" if workload.endswith("-x86") else "arm64")
        if status in ("completed", "failed", "interrupted"):
            record["finished"] = NOW - 2 * DAY + self.count
        if manifest:
            record["manifest"] = manifest
        if soak:
            record.update(soak=True, nomination=more.pop("nomination", "n" * 24), soak_pass=1)
        record.update(more)
        put(self.pool / "requests" / key / "job", record)
        if status == "completed":
            put(self.pool / "requests" / key / "result", dict(workload=workload, tasks=4, accepted=4, missing=0))
        (self.pool / "jobs" / (key + "-1") / "accepted").mkdir(parents=True, exist_ok=True)
        return key

    def note(self, name, now=NOW - 3600, **fields):
        ledger.note(name, fields, pool=self.pool, now=now)

    def build(self):
        return view.snapshot(server, now=NOW, background=False)

    def rows(self):
        return {row["workload"]: row for row in self.build()["rows"]}

    def row(self, name):
        return self.rows()[name]


class Union(Scratch):
    def test_every_source_is_listed_once(self):
        self.workload("p/registered")                                  # registry and workloads/
        self.workload("p/folder-only", register=False)                 # workloads/ only
        self.request("p/registered")                                   # the spool repeats a registered name
        self.request("p/spool-only", status="failed")                  # the spool only
        put(self.pool / "soaks.json", dict(soaks=[dict(workload="p/soak-only", manifest="m" * 64, priority=1,
                                                       stop="until-removed"),
                                                  dict(workload="p/registered", manifest="m" * 64, priority=2,
                                                       stop="until-removed")]))
        self.note("p/ledger-only", owner_agent="a", pr=40)
        names = [row["workload"] for row in self.build()["rows"]]
        self.assertEqual(len(names), len(set(names)))
        expected = {"p/registered", "p/folder-only", "p/spool-only", "p/soak-only", "p/ledger-only",
                    server.spool.SYNTHETIC, server.spool.kg7hf.WORKLOAD, server.spool.matrix_job.WORKLOAD}
        self.assertEqual(set(names), expected)
        self.assertEqual(len(self.row("p/registered")["soaks"]), 1)

    def test_a_special_kind_with_a_folder_is_one_row_of_its_kind(self):
        folder = self.root / "workloads" / server.spool.kg7hf.WORKLOAD
        folder.mkdir(parents=True)
        (folder / "job.yaml").write_bytes(b"name: issue 5\n")
        self.request(server.spool.kg7hf.WORKLOAD, general=False)
        rows = [r for r in self.build()["rows"] if r["workload"] == server.spool.kg7hf.WORKLOAD]
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["kind"], rows[0]["issue"], rows[0]["disposition"]), ("issue-5", 5, "completed"))

    def test_template_and_reviews_folders_are_not_workloads(self):
        for name in ("_template/job", "reviews/job"):
            (self.root / "workloads" / name).mkdir(parents=True)
            (self.root / "workloads" / name / "job.yaml").write_bytes(b"x")
        names = {row["workload"] for row in self.build()["rows"]}
        self.assertFalse({"_template/job", "reviews/job"} & names)


class Dispositions(Scratch):
    def test_running_and_queued_follow_the_latest_primary(self):
        self.workload("p/run")
        self.request("p/run", status="failed", failure="InvalidEvidence")
        self.request("p/run", status="running")
        self.workload("p/wait")
        self.request("p/wait", status="queued")
        rows = self.rows()
        self.assertEqual(rows["p/run"]["disposition"], "running")
        self.assertEqual(rows["p/wait"]["disposition"], "queued")

    def test_completed_names_the_soak(self):
        pin = self.workload("p/done")
        self.request("p/done", manifest=pin)
        entry = dict(workload="p/done", manifest=pin, priority=3, stop="until-removed")
        put(self.pool / "soaks.json", dict(soaks=[entry]))
        self.request("p/done", status="running", soak=True, nomination=server.spool.nomination(entry))
        row = self.row("p/done")
        self.assertEqual(row["disposition"], "completed")
        self.assertIn("soak pass running", row["reason"])
        self.assertEqual(row["latest"]["status"], "running")
        self.assertTrue(row["latest"]["soak"])
        self.assertEqual(row["soaks"][0]["priority"], 3)
        self.assertTrue(row["soaks"][0]["running"])

    def test_completed_and_idle(self):
        self.workload("p/idle")
        self.request("p/idle")
        row = self.row("p/idle")
        self.assertEqual(row["disposition"], "completed")
        self.assertIn("no soak nominated", row["reason"])
        self.assertEqual(row["last_finished"]["status"], "completed")
        self.assertEqual((row["latest"]["completed"], row["latest"]["total"]), (4, 4))

    def test_failed_under_the_current_pin_awaits_a_fix(self):
        pin = self.workload("p/broken")
        self.request("p/broken", status="failed", failure="InvalidEvidence", manifest=pin)
        row = self.row("p/broken")
        self.assertEqual(row["disposition"], "failed-awaiting-fix")
        self.assertIn("InvalidEvidence", row["reason"])
        self.assertEqual(row["since"], NOW - 2 * DAY + 1)

    def test_a_new_pin_after_a_failure_is_not_submitted(self):
        self.workload("p/repinned")
        self.request("p/repinned", status="failed", failure="InvalidEvidence", manifest="0" * 64)
        row = self.row("p/repinned")
        self.assertEqual(row["disposition"], "not-submitted")
        self.assertIn("re-pinned", row["reason"])

    def test_an_operator_blocker_note_blocks(self):
        self.workload("p/noted")
        self.note("p/noted", blocker="bundle staging on busy hosts", blocker_date="2026-12-21")
        row = self.row("p/noted")
        self.assertEqual((row["disposition"], row["reason"]), ("blocked", "bundle staging on busy hosts"))
        self.assertEqual(row["blocker"], dict(text="bundle staging on busy hosts", date="2026-12-21"))

    def test_a_note_does_not_hide_a_running_primary(self):
        self.workload("p/busy")
        self.request("p/busy", status="running")
        self.note("p/busy", blocker="old note")
        self.assertEqual(self.row("p/busy")["disposition"], "running")

    def test_an_interrupted_primary_that_nothing_requeued_is_blocked(self):
        pin = self.workload("p/stopped")
        self.request("p/stopped", status="interrupted", failure="ValueError", manifest=pin)
        put(self.pool / "soaks.json", dict(soaks=[dict(workload="p/stopped", manifest=pin, priority=1,
                                                       stop="until-removed")]))
        row = self.row("p/stopped")
        self.assertEqual(row["disposition"], "blocked")
        self.assertIn("interrupted: ValueError", row["reason"])
        self.assertIn("awaiting a completed primary", row["reason"])

    def test_detected_bundle_not_staged_on_the_controller(self):
        self.workload("p/unstaged", stage=False)
        row = self.row("p/unstaged")
        self.assertEqual((row["disposition"], row["reason"]), ("blocked", "bundle not staged on the controller"))
        self.assertFalse(row["bundle"]["staged"])

    def test_detected_bundle_not_staged_on_any_x86_host(self):
        self.workload("p/far-x86", arch="x86_64")
        self.hosts = {"x86-munin": {"other"}, "x86-gangleri": set()}
        with patch.object(view, "bundle_digest", return_value=("d" * 64, False)):
            row = self.row("p/far-x86")
        self.assertEqual((row["disposition"], row["reason"]), ("blocked", "bundle not staged on any x86 host"))
        self.assertEqual(row["bundle"]["hosts"], {"munin": False, "gangleri": False})
        self.hosts["x86-munin"].add("d" * 64)
        with patch.object(view, "bundle_digest", return_value=("d" * 64, False)):
            row = self.row("p/far-x86")
        self.assertEqual(row["disposition"], "not-submitted")
        self.assertEqual(row["bundle"]["hosts"], {"munin": True, "gangleri": False})

    def test_detected_arm64_loopback(self):
        self.workload("p/pi-loop", loopback=True)
        row = self.row("p/pi-loop")
        self.assertEqual((row["disposition"], row["reason"]), ("blocked", "arm64 needs network: loopback"))

    def test_detected_pin_mismatch(self):
        self.workload("p/drift", pin="e" * 64)
        row = self.row("p/drift")
        self.assertEqual((row["disposition"], row["reason"]), ("blocked", "job.yaml differs from its registered pin"))
        self.assertFalse(row["pin"]["matches"])

    def test_registered_and_never_enqueued_is_not_submitted(self):
        pin = self.workload("p/fresh")
        row = self.row("p/fresh")
        self.assertEqual((row["disposition"], row["reason"]), ("not-submitted", "registered, never enqueued"))
        self.assertEqual(row["pin"], dict(registered=True, short=pin[:12], file_short=pin[:12], matches=True))
        self.assertIsNone(row["latest"])

    def test_unregistered_folder_or_ledger_pr_is_under_review(self):
        self.workload("p/review", register=False)
        self.note("p/elsewhere", pr=32)
        rows = self.rows()
        self.assertEqual(rows["p/review"]["disposition"], "under-review")
        self.assertEqual(rows["p/elsewhere"]["disposition"], "under-review")
        self.assertEqual(rows["p/elsewhere"]["pr"], 32)

    def test_retired_by_note_or_by_leaving_the_registry(self):
        self.workload("p/old")
        self.note("p/old", retired="superseded by p/new", retired_date="2026-12-01")
        self.request("p/gone", status="completed")
        rows = self.rows()
        self.assertEqual((rows["p/old"]["disposition"], rows["p/old"]["reason"]), ("retired", "superseded by p/new"))
        self.assertEqual(rows["p/gone"]["disposition"], "retired")
        self.assertEqual(rows["p/gone"]["reason"], "no longer in the registry")

    def test_the_seed_rows(self):
        """Tyr's 2026-12-22 picture, as fixtures."""
        full = self.workload("mars-suite/modem-110-full-x86", arch="x86_64")
        self.request("mars-suite/modem-110-full-x86", status="failed", failure="InvalidEvidence", manifest=full)
        self.workload("mars-suite/m110a-study-ref-x86", arch="x86_64")
        self.workload("mars-suite/m110a-study-arm64", register=False)
        kg = self.workload("mars-suite/kg7hf-110a-x86", arch="x86_64")
        self.request("mars-suite/kg7hf-110a-x86", manifest=kg)
        self.workload("marscom-modem/wid0-integrity-arm64")
        self.note("mars-suite/modem-110-full-x86", owner_agent="tyr-lead-ale-public-orchestrator-1220-2203",
                  owner_host="Saga", owner_kind="claude", notes="2400L rows hit bad_alloc; re-pin pending")
        self.note("mars-suite/m110a-study-ref-x86", owner_agent="Codex", owner_host="Munin", owner_kind="codex",
                  blocker="bundle staging on busy hosts")
        self.note("mars-suite/m110a-study-arm64", owner_agent="Codex", owner_host="Munin", owner_kind="codex",
                  blocker="Pi loopback class", pr=32)
        rows = self.rows()
        self.assertEqual(rows["mars-suite/modem-110-full-x86"]["disposition"], "failed-awaiting-fix")
        self.assertEqual(rows["mars-suite/modem-110-full-x86"]["owner"]["text"],
                         "tyr-lead-ale-public-orchestrator-1220-2203@Saga")
        self.assertEqual(rows["mars-suite/m110a-study-ref-x86"]["disposition"], "blocked")
        self.assertEqual(rows["mars-suite/m110a-study-arm64"]["disposition"], "blocked")
        self.assertEqual(rows["mars-suite/kg7hf-110a-x86"]["disposition"], "completed")
        self.assertEqual(rows["marscom-modem/wid0-integrity-arm64"]["disposition"], "not-submitted")


class Poke(Scratch):
    def test_age_threshold(self):
        self.workload("p/old-block")
        self.note("p/old-block", blocker="waiting", blocker_date="2026-12-20")    # 2 d before NOW (2026-12-22)
        self.workload("p/new-block")
        ledger.note("p/new-block", dict(blocker="waiting", blocker_date=time.strftime("%Y-%m-%d", time.gmtime(NOW))),
                    pool=self.pool, now=NOW)
        rows = self.rows()
        self.assertTrue(rows["p/old-block"]["poke"])
        self.assertIn("blocked for", rows["p/old-block"]["poke_reason"])
        self.assertFalse(rows["p/new-block"]["poke"])
        self.assertLess(NOW - rows["p/new-block"]["since"], view.POKE_AFTER_S)

    def test_a_failure_older_than_a_day_is_poked_and_a_completed_row_never(self):
        pin = self.workload("p/f")
        self.request("p/f", status="failed", failure="InvalidEvidence", manifest=pin)
        self.workload("p/c")
        self.request("p/c")
        rows = self.rows()
        self.assertTrue(rows["p/f"]["poke"])
        self.assertFalse(rows["p/c"]["poke"])
        self.assertEqual(self.build()["rows"][0]["workload"], "p/f")   # poked rows sort first

    def test_owner_session_not_live(self):
        self.workload("p/ask", register=False)
        ledger.note("p/ask", dict(owner_agent="tyr-gone", owner_host=view.this_host(), owner_kind="claude"),
                    pool=self.pool, now=NOW)
        with patch.object(view, "list_sessions", return_value={"tyr-here": "busy"}):
            row = self.row("p/ask")
        self.assertIs(row["owner"]["live"], False)
        self.assertTrue(row["poke"])
        self.assertEqual(row["poke_reason"], "owner session not live")

    def test_a_live_owner_shows_its_state_and_is_not_poked(self):
        self.workload("p/live", register=False)
        ledger.note("p/live", dict(owner_agent="tyr-here", owner_host=view.this_host().upper(), owner_kind="claude"),
                    pool=self.pool, now=NOW)
        with patch.object(view, "list_sessions", return_value={"tyr-here": "busy"}):
            data = self.build()
        row = {r["workload"]: r for r in data["rows"]}["p/live"]
        self.assertEqual((row["owner"]["live"], row["owner"]["state"], row["poke"]), (True, "busy", False))
        self.assertTrue(data["liveness"]["available"])

    def test_quiet_owner(self):
        self.workload("p/quiet", register=False)
        ledger.note("p/quiet", dict(owner_agent="codex-1", owner_host="Munin", owner_kind="codex"), pool=self.pool,
                    now=NOW - 4 * DAY)
        row = self.row("p/quiet")
        self.assertIsNone(row["owner"]["live"])    # liveness only for a claude owner on this host
        self.assertIn("no word from the owner", row["poke_reason"])

    def test_liveness_is_left_out_without_a_claude_owner_here(self):
        self.workload("p/x", register=False)
        with patch.object(view, "list_sessions") as listing:
            data = self.build()
        listing.assert_not_called()
        self.assertEqual(data["liveness"]["reason"], "no claude owner on this host")


class Digest(unittest.TestCase):
    def test_streamed_digest_equals_the_x86_route(self):
        import x86_general
        with tempfile.TemporaryDirectory() as folder:
            archive = Path(folder) / "b.zip"
            with zipfile.ZipFile(archive, "w") as z:
                z.writestr("bin/tool", b"\x7fELF" + b"x" * 5000)
                z.writestr("data/a.txt", b"a" * 3000000)
                z.writestr("data/b.txt", b"b")
            binaries = {"bin/tool": hashlib.sha256(b"\x7fELF" + b"x" * 5000).hexdigest()}
            self.assertEqual(view.manifest_digest(archive, binaries), x86_general.manifest(archive, binaries)[1])


class Endpoint(Scratch):
    def test_shape_and_route(self):
        self.workload("p/one")
        self.request("p/one", status="running")
        (self.pool / "workloads.js").write_bytes(b"script")
        with patch.object(server, "HERE", self.pool), server.Viewer(port=0) as httpd:
            thread = threading.Thread(target=httpd.serve_forever, args=(0.02,), daemon=True)
            thread.start()
            self.addCleanup(thread.join, 1)
            try:
                def fetch(path, code, **headers):
                    client = http.client.HTTPConnection(*httpd.server_address, timeout=5)
                    try:
                        client.request("GET", path, headers=headers)
                        response = client.getresponse()
                        self.assertEqual(response.status, code)
                        self.assertEqual(response.getheader("Cache-Control"), "no-store")
                        return response.read()
                    finally:
                        client.close()
                data = json.loads(fetch("/api/workloads", 200))
                self.assertEqual(sorted(data), ["counts", "generated_at", "liveness", "poke", "problems", "rows",
                                                "rows_total", "rules", "stale", "version"])
                self.assertEqual(data["version"], 1)
                self.assertEqual(sorted(data["counts"]), sorted(view.ORDER))
                for row in data["rows"]:
                    self.assertEqual(sorted(row), ROW_KEYS)
                    self.assertIn(row["disposition"], view.ORDER)
                    self.assertEqual(sorted(row["owner"]), ["agent", "host", "kind", "live", "state", "text"])
                one = {r["workload"]: r for r in data["rows"]}["p/one"]
                self.assertNotIn("id", one["latest"])   # no request ID leaves the endpoint
                fetch("/api/workloads", 403, Host="PRIVATE")
                fetch("/api/workloads?x", 404)
                self.assertNotIn("rows", json.loads(fetch("/api/status", 200)))
                self.assertEqual(fetch("/workloads.js", 200), b"script")
            finally:
                httpd.shutdown()

    def test_the_front_end_parses_in_older_engines(self):
        script = (HERE / "workloads.js").read_text()
        for unsupported in ("?.", "??", "async ", "await ", "fetch(", "replaceChildren", "padStart"):
            self.assertNotIn(unsupported, script)
        page = (HERE / "index.html").read_text()
        self.assertIn('<script src="/workloads.js" defer></script>', page)
        self.assertIn('data-view="workloads" aria-pressed="false">Workloads</button>', page)
        self.assertEqual(server.ASSETS["/workloads.js"], ("workloads.js", "text/javascript"))
        runs = (HERE / "runs.js").read_text()  # the run view stops fetching while this tab is shown
        self.assertIn('main.dataset.view === "dispatch" || main.dataset.view === "workloads"', runs)


class StatusUntouched(Scratch):
    def test_api_status_and_the_feed_are_byte_identical(self):
        pin = self.workload("p/one")
        self.request("p/one", manifest=pin)
        self.request("p/one", status="running", soak=True)
        put(self.pool / "soaks.json", dict(soaks=[dict(workload="p/one", manifest=pin, priority=1,
                                                       stop="until-removed")]))
        self.note("p/one", owner_agent="a", owner_host="b", owner_kind="human", blocker="x")
        with patch.object(server.time, "time", return_value=float(NOW)):
            before = json.dumps(server.snapshot(), allow_nan=False).encode()
            body = feed.project_v6(json.loads(before), NOW, lambda: True)
            self.build()
            after = json.dumps(server.snapshot(), allow_nan=False).encode()
            self.assertEqual(after, before)
            self.assertEqual(feed.project_v6(json.loads(after), NOW, lambda: True), body)
        status = json.loads(after)
        self.assertEqual(sorted(status), STATUS_KEYS)
        for word in ("owner", "disposition", "blocker", "poke"):
            self.assertNotIn(word, after.decode())


class Cost(Scratch):
    def test_two_hundred_workloads_parse_nothing_and_build_fast(self):
        for n in range(200):
            name = "p/w%03d" % n
            pin = self.workload(name, arch="x86_64" if n % 4 == 0 else "arm64")
            if n % 2:
                self.request(name, manifest=pin)
            if n % 3 == 0:
                self.request(name, status="running", soak=n % 2 == 1)
            if n % 10 == 0:
                ledger.note(name, dict(owner_agent="agent-%d" % n, owner_host="Munin", owner_kind="codex",
                                       blocker="waiting"), pool=self.pool, now=NOW - DAY)
        put(self.pool / "soaks.json", dict(soaks=[dict(workload="p/w%03d" % n, manifest="m" * 64, priority=n,
                                                       stop="until-removed") for n in range(1, 40, 2)]))
        self.hosts = {"x86-munin": set()}
        parses = []
        with patch.object(general_job, "load", side_effect=lambda raw: parses.append(raw) or {}), \
                patch.object(view, "bundle_digest", return_value=(None, True)), \
                patch.object(view.subprocess, "run", side_effect=AssertionError("no subprocess")):
            started = time.monotonic()
            first = view.snapshot(server, now=NOW)
            cold = time.monotonic() - started
            started = time.monotonic()
            second = view.snapshot(server, now=NOW)
            warm = time.monotonic() - started
        self.assertEqual(parses, [])                 # no job file is parsed on the request path
        self.assertEqual(first["rows_total"], 200 + 3)
        self.assertEqual(second["rows"], first["rows"])
        self.assertLess(cold, 5.0)
        self.assertLess(warm, 2.0)
        self.assertLess(len(json.dumps(first)), 1 << 20)


if __name__ == "__main__":
    unittest.main()

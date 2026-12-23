"""Synthetic controller state and an ephemeral loopback listener only."""
import contextlib
import io
import http.client
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import server


def put(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value))


class ViewerTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.pool = Path(scratch.name)
        (self.pool / "enrolled").mkdir()
        self.members = {}
        for setting in (patch.object(server.spool, "POOL", self.pool),
                        patch.object(server.manage, "state", return_value=self.members),
                        patch.object(server, "HERE", self.pool)):
            setting.start()
            self.addCleanup(setting.stop)

    def request_job(self, workload, status, serial=1):
        key = f"{serial:019d}-000000000000"
        job = dict(id=key, workload=workload, attempts=int(status != "queued"), status=status,
                   title="PRIVATE", failure="PRIVATE", started=123, finished="PRIVATE")
        put(self.pool / "requests" / key / "job", job)
        if status == "completed":
            count = {server.spool.SYNTHETIC: 1024, server.spool.kg7hf.WORKLOAD: 8,
                     server.spool.matrix_job.WORKLOAD: 4752}[workload]
            put(self.pool / "requests" / key / "result", dict(accepted=count, missing=0))
        return self.pool / "jobs" / (key + "-1")

    def test_overview(self):
        self.members.update({
            "PRIVATE": ("ready", dict(temp="51000", available=256 * 1024, swap=0,
                                     flags="throttled=0x50000")),
            "b": ("held", dict(temp="76000", available=128 * 1024, swap=1024)),
            "c": ("awaiting_admin", dict(temp="PRIVATE", available=True, swap=-1)),
            "d": ("drained", dict(temp="999999", available="PRIVATE", swap=float("inf"))),
            "e": ("offline", dict(temp="85000", available=0, swap=1024, flags="throttled=0x10000")),
            "f": ("pending", {}),
        })
        data = server.snapshot()
        self.assertEqual(data["fleet"], dict(expected=80, enrolled=6, ready=1, held=1, pending=2,
                                              offline=1, drained=1, peak_c=76, min_available_mib=128,
                                              swap_mib=1, history_warnings=1, oldest_sample_s=None,
                                              holds=dict(power=0, swap=0, temperature=1, memory=0, other=0)))
        self.assertIsNone(data["job"])
        self.assertEqual(data["recent"], [])
        self.assertNotIn("PRIVATE", json.dumps(data))

    def test_holds_and_sample_age(self):
        put(self.pool / "power-hold" / "PRIVATE", "PRIVATE")
        self.members.update({
            "PRIVATE": ("held", dict(flags="throttled=0x0", swap=32, now=998.5)),
            "a": ("held", dict(flags="throttled=0x50005", temp="77000", now=930)),
            "b": ("held", dict(temp="75000", available=131072, swap=10, now=1001)),
            "c": ("held", dict(swap=1, available=1000, flags="throttled=0x50000",
                               power=dict(uptime=500, lost=100, restored=120))),
            "d": ("held", dict(available=131072, now="PRIVATE")),
            "e": ("held", dict(flags="PRIVATE", temp="PRIVATE", swap=True, available=-1)),
            "f": ("offline", dict(now=10)),
            "g": ("ready", dict(now=990, flags="throttled=0x50000")),
        })
        with patch.object(server.time, "time", return_value=1000):
            fleet = server.fleet()
        self.assertEqual(fleet["holds"], dict(power=2, temperature=1, swap=1, memory=1, other=1))
        self.assertEqual(sum(fleet["holds"].values()), fleet["held"])
        self.assertEqual(fleet["oldest_sample_s"], 70)
        self.assertNotIn("PRIVATE", json.dumps(fleet))

    def test_a_tolerated_board_is_held_for_what_admission_refused(self):
        import tolerance
        active = patch.object(tolerance, "POOL", self.pool)
        active.start()
        self.addCleanup(active.stop)
        names = ["gb-%012x" % n for n in range(4)]
        (self.pool / "power-tolerate").mkdir()
        for name in names[:3]:
            (self.pool / "power-tolerate" / name).touch()
        put(self.pool / "power-hold" / names[2], "PRIVATE")      # ignored while the board is tolerated
        old = dict(flags="throttled=0x50000", power=dict(uptime=9000), temp="50000", available=600 * 1024, swap=0, now=990)
        self.members.update({
            names[0]: ("held", dict(old, swap=13440)),
            names[1]: ("held", dict(old, temp="80000")),
            names[2]: ("held", dict(old, swap=13440)),
            names[3]: ("held", dict(old, swap=13440)),              # not tolerated: power comes first
        })
        with patch.object(server.time, "time", return_value=1000):
            fleet = server.fleet()
        self.assertEqual(fleet["holds"], dict(power=1, temperature=1, swap=2, memory=0, other=0))

    def test_published_matrix_outcome(self):
        matrix = server.spool.matrix_job
        observed = dict(paul_exact=100, alex_whole_exact=200, alex_stream_exact=150)
        result = dict(workload=matrix.WORKLOAD, bundle=matrix.BUNDLE, reference=matrix.REFERENCE,
                      accepted=4752, bases=792, records=9504, invalid=0, missing=0,
                      scheduled_workers=8, stable_workers=7, peak_c=65.2, peak_rss_kib=1536,
                      cpu_seconds=200.5, network_delta=dict(rx_dropped=4, tx_dropped=0,
                      rx_errors=2, tx_errors=1, private="PRIVATE"), private="PRIVATE",
                      exact={key: value * 18 for key, value in observed.items()},
                      groups=[dict(group=[i], count=264, observed=observed) for i in range(18)])
        self.request_job(matrix.WORKLOAD, "running")
        published = next(self.pool.glob("requests/*")) / "result"
        put(published, result)
        self.assertIsNone(server.snapshot()["job"]["outcome"])
        self.request_job(matrix.WORKLOAD, "completed")
        self.assertIsNone(server.snapshot()["job"]["outcome"])  # Insufficient result evidence.
        put(published, result)
        data = server.snapshot()
        self.assertEqual(data["job"]["outcome"], dict(kg7hf=1800, whole=3600, stream=2700,
                         stable_workers=7, peak_c=65.2, peak_mib=1.5, cpu_seconds=200.5,
                         rx_dropped=4, tx_dropped=0, rx_errors=2, tx_errors=1))
        self.assertNotIn("outcome", data["recent"][0])
        self.assertNotIn("PRIVATE", json.dumps(data))
        result.update(network_delta={"rx_errors": True, "tx_errors": "PRIVATE", "rx_dropped": -1},
                      peak_c=999, peak_rss_kib="PRIVATE", cpu_seconds=float("nan"), stable_workers=1000)
        put(published, result)
        safe = server.snapshot()["job"]["outcome"]
        self.assertTrue(all(v is None for k, v in safe.items() if k not in ("kg7hf", "whole", "stream")))
        self.assertNotIn("PRIVATE", json.dumps(safe, allow_nan=False))
        result["exact"]["paul_exact"] += 1
        put(published, result)
        self.assertIsNone(server.snapshot()["job"]["outcome"])
        self.request_job(server.spool.kg7hf.WORKLOAD, "completed")
        self.assertIsNone(server.snapshot()["job"]["outcome"])

    def test_wave_transitions(self):
        root = self.request_job(server.spool.matrix_job.WORKLOAD, "running")
        folder = root / "wave-0000"
        put(folder / "plan", {"assignments": {"PRIVATE": {"base": "a"}, "b": {"base": "b"}}})
        put(folder / "PRIVATE.zip", "PRIVATE")
        put(folder / "unassigned.zip", "PRIVATE")
        put(root / "accepted" / "a.zip", "PRIVATE")
        data = server.snapshot()
        self.assertEqual(data["waves"], [])
        self.assertEqual(data["job"], dict(lane="arm64", issue=6, title="KG7HF 110A full matrix", status="running",
                                         started=123, finished=None, wave=1, assigned=2, received=1,
                                         completed=0, total=792, unit="bases", waveforms=0,
                                         records=0, rejected=0, outcome=None, soak=False,
                                         activity=dict(state="running", tasks=1, completed=None, total=None)))
        put(folder / "start", 100)
        put(folder / "finish", 110.25)
        put(folder / "checked", dict(accepted=["a"], failed={"b": ["PRIVATE"]},
                                     peaks={"temperature_c": 62.25}))
        data = server.snapshot()
        self.assertEqual(data["waves"], [dict(wave=1, assigned=2, accepted=1, failed=1,
                                               peak_c=62.25, seconds=10.25)])
        self.assertEqual(data["job"]["assigned"], 0)
        self.assertEqual(data["job"]["received"], 0)
        self.assertEqual(data["recent"][0]["completed"], 1)
        put(root / "wave-0001" / "plan", {"assignments": {"PRIVATE": {"base": "b"}}})
        put(root / "wave-0001" / "checked", dict(accepted=["b"], failed={}, peaks={}))
        data = server.snapshot()
        self.assertEqual(data["job"]["completed"], 2)
        self.assertEqual(data["job"]["waveforms"], 12)
        self.assertEqual(data["job"]["records"], 24)
        self.assertEqual(data["job"]["rejected"], 1)
        self.assertNotIn("PRIVATE", json.dumps(data))

    def test_general_and_soak_jobs_are_marked(self):
        self.request_job(server.spool.SYNTHETIC, "completed")
        key = f"{2:019d}-000000000000"
        put(self.pool / "requests" / key / "job", dict(
            id=key, workload="mars-suite/modem-110-short", runner="general", soak=True, attempts=1,
            status="running", started=123, issue=1, primary="PRIVATE"))
        put(self.pool / "jobs" / (key + "-1") / "progress", dict(total=274, completed=0, wave=1))
        put(self.pool / "jobs" / (key + "-1") / "accepted" / "x.zip", "")
        data = server.snapshot()
        self.assertTrue(data["job"]["soak"])
        self.assertEqual((data["job"]["completed"], data["job"]["total"], data["job"]["unit"]), (1, 274, "units"))
        self.assertEqual([j["soak"] for j in data["recent"]], [True, False])
        self.assertNotIn("PRIVATE", json.dumps(data))

    def test_primary_preempting_a_soak_is_the_current_job(self):
        soak = f"{1:019d}-000000000000"
        put(self.pool / "requests" / soak / "job", dict(
            id=soak, workload="mars-suite/modem-110-short", runner="general", soak=True, attempts=1,
            status="running", started=100, paused=True, issue=7,
            soak_pass=2, stop={"passes": 5}))
        put(self.pool / "jobs" / (soak + "-1") / "progress", dict(total=274, completed=0, wave=1))
        self.request_job(server.spool.SYNTHETIC, "running", 2)
        data = server.snapshot()
        self.assertEqual((data["job"]["title"], data["job"]["soak"]), ("Synthetic BPSK control", False))
        self.assertEqual(data["queue"], dict(queued=1, running=1, completed=0, failed=0, interrupted=0))
        self.assertEqual(data["general"], dict(queued=1, running=0, completed=0, failed=0, interrupted=0))
        self.assertEqual(data["yielded"], 1)
        row = next(r for r in data["recent"] if r["soak"])
        self.assertEqual((row["status"], row["soak_info"]["yielded"]), ("queued", True))
        self.assertEqual(data["job"]["status"], "running")  # the primary is unaffected
        spool_item = server.spool.get(soak)
        self.assertEqual((spool_item["status"], spool_item["paused"]), ("running", True))  # the spool is untouched
        import public_feed
        doc = public_feed.project_v3(data, data["generated_at"], lambda: True)
        self.assertEqual(doc["queue"]["queued"], 1)
        self.assertEqual([r["status"] for r in doc["recent"]], ["running", "queued"])
        self.assertTrue(doc["recent"][1]["soak"]["yielded"])

    def test_an_unpaused_soak_counts_as_running(self):
        soak = f"{1:019d}-000000000000"
        for paused in (False, None):
            extra = {} if paused is None else dict(paused=paused)
            put(self.pool / "requests" / soak / "job", dict(
                id=soak, workload="mars-suite/modem-110-short", runner="general", soak=True, attempts=1,
                status="running", started=100, **extra))
            put(self.pool / "jobs" / (soak + "-1") / "progress", dict(total=274, completed=0, wave=1))
            data = server.snapshot()
            self.assertEqual(data["queue"], dict(queued=0, running=1, completed=0, failed=0, interrupted=0))
            self.assertEqual((data["yielded"], data["job"]["status"], data["job"]["soak_info"]["yielded"]),
                             (0, "running", False))

    def test_a_paused_soak_that_is_not_running_is_unchanged(self):
        soak = f"{1:019d}-000000000000"
        put(self.pool / "requests" / soak / "job", dict(
            id=soak, workload="mars-suite/modem-110-short", runner="general", soak=True, attempts=0,
            status="queued", started=100, paused=True))
        data = server.snapshot()
        self.assertEqual((data["queue"]["queued"], data["queue"]["running"], data["yielded"]), (1, 0, 0))

    def test_soak_fields_waves_and_yield_count_for_version_3(self):
        first, second = f"{1:019d}-000000000000", f"{2:019d}-000000000000"
        put(self.pool / "requests" / first / "job", dict(
            id=first, workload="mars-suite/modem-110-short", runner="general", attempts=1,
            status="completed", started=100, finished=200, issue=7))
        put(self.pool / "requests" / first / "result", dict(tasks=96, accepted=96, missing=0))
        put(self.pool / "requests" / second / "job", dict(
            id=second, workload="mars-suite/modem-110-short", runner="general", soak=True, attempts=1,
            status="running", started=300, issue=7, primary=first, soak_pass=3, stop={"passes": 5},
            paused=True))
        root = self.pool / "jobs" / (second + "-1")
        put(root / "progress", dict(total=96, completed=40, wave=3, assigned=0))
        for name in ("a", "b"):
            put(root / "accepted" / (name + ".zip"), "")
        put(root / "wave-0000" / "plan", dict(assignments=dict(w1={}, w2={}, w3={})))
        put(root / "wave-0000" / "checked", dict(accepted=["k1", "k2"], failed=dict(w3=["X", ""]), lost=[],
                                                 peaks=dict(temperature_c=53.5)))
        put(root / "wave-0001" / "plan", dict(assignments=dict(w1={}, w2={})))
        put(root / "wave-0001" / "checked", dict(accepted=[], failed={}, lost=["w1", "w2"], peaks={}))
        put(root / "wave-0002" / "plan", dict(assignments=dict(w1={}, w2={})))
        put(root / "wave-0002" / "w1.zip", "")
        data = server.snapshot()
        job = data["job"]
        self.assertEqual((job["issue"], job["unit"], job["declared_unit"]), (7, "units", "tasks"))
        self.assertEqual(job["soak_info"], {"pass": 3, "stop": {"passes": 5}, "repeats": 7, "yielded": True})
        self.assertEqual((job["total"], job["completed"], job["wave"], job["assigned"], job["received"],
                          job["rejected"]), (96, 2, 3, 0, 0, 1))  # a yielded soak holds no board
        self.assertEqual(job["status"], "queued")
        self.assertEqual(data["queue"], dict(queued=1, running=0, completed=1, failed=0, interrupted=0))
        self.assertEqual(data["waves"], [dict(wave=1, assigned=3, accepted=2, failed=1, seconds=None,
                                              peak_c=53.5)])  # the lost wave settled nothing
        self.assertEqual(data["yielded"], 1)
        self.assertEqual(data["recent"][0]["soak_info"], job["soak_info"])
        self.assertEqual(data["recent"][1]["soak_info"], None)
        self.assertEqual(data["recent"][1]["total"], 96)
        import public_feed
        doc = public_feed.project_v3(data, data["generated_at"], lambda: True)  # the real viewer shape
        self.assertEqual((doc["dispatch"], doc["job"]["kind"], doc["job"]["soak"]["repeats"]), ("paused", "general", 7))
        self.assertEqual(doc["job"]["soak"]["stop"], {"rule": "passes", "passes": 5})

    def test_a_hold_on_pi_dispatch_shows_on_this_page_and_not_in_the_public_feed(self):
        self.assertNotIn("pi_hold", server.snapshot())
        put(self.pool / "pi-hold", {})
        data = server.snapshot()
        self.assertEqual(data["pi_hold"]["since"], int((self.pool / "pi-hold").stat().st_mtime))
        import public_feed
        doc = public_feed.project_v3(data, data["generated_at"], lambda: True)
        self.assertNotIn("pi_hold", json.dumps(doc))
        for name, marker in (("index.html", 'id="pi-hold"'), ("app.js", "data.pi_hold")):
            self.assertIn(marker, (Path(server.__file__).parent / name).read_text())

    def test_waves_in_flight_count_each_board_once_by_its_latest_wave(self):
        root = self.pool / "waves"
        put(root / "wave-0000" / "plan", dict(assignments=dict(w1={}, w2={})))
        put(root / "wave-0000" / "w1.zip", "")              # w1 is back and already in the next wave
        put(root / "wave-0000" / "w2.zip", "")
        put(root / "wave-0001" / "plan", dict(assignments=dict(w1={}, w3={})))
        put(root / "wave-0002" / "plan", dict(assignments=dict(w4={})))
        put(root / "wave-0002" / "checked", dict(accepted=["k"], failed={}, lost=[], peaks={}))
        extra = dict(rejected=0, wave=None, assigned=0, received=0)
        history = server.general_waves(root, dict(status="running"), extra)
        self.assertEqual((extra["assigned"], extra["received"], extra["wave"]), (3, 1, 3))
        self.assertEqual([row["wave"] for row in history], [3])
        self.assertEqual(server.general_waves(root, dict(status="running"), dict(extra, rejected=0)), history)

    def test_general_issue_comes_from_the_map_unless_recorded(self):
        def general(n, workload, status, **extra):
            key = f"{n:019d}-000000000000"
            put(self.pool / "requests" / key / "job", dict(
                id=key, workload=workload, runner="general", attempts=1, status=status, started=n, **extra))
            if status == "completed":
                put(self.pool / "requests" / key / "result", dict(tasks=4, accepted=4, missing=0))
            return key
        general(1, "mars-suite/modem-110-peak", "completed")
        general(2, "rhizomatica/mercury-rung-sweep", "completed")
        general(3, "example/unmapped", "completed")
        general(4, "mars-suite/hf-primer", "completed", issue=9)  # a recorded issue wins
        general(5, "mars-suite/hf-primer", "completed", issue=True)  # an invalid record falls to the map
        general(6, "mars-suite/modem-110-short", "running")
        data = server.snapshot()
        self.assertEqual(data["job"]["issue"], 1)  # current row
        self.assertEqual([j["issue"] for j in data["recent"]], [1, 21, 9, None, 7, 1])  # the current row, then the other five, newest first
        self.assertEqual(server.GENERAL_ISSUES["rhizomatica/mercury-rung-peak"], 7)

    def test_recent_is_the_current_job_and_the_nineteen_before_it(self):
        for n in range(1, 26):
            key = f"{n:019d}-000000000000"
            put(self.pool / "requests" / key / "job", dict(
                id=key, workload="mars-suite/modem-110-peak", runner="general", attempts=1,
                status="completed", started=n))
            put(self.pool / "requests" / key / "result", dict(tasks=4, accepted=4, missing=0))
        data = server.snapshot()
        self.assertEqual(server.RECENT_ROWS, 20)
        self.assertEqual(len(data["recent"]), 20)  # the public feed carries 20 rows at most

    def test_soak_repeats_resolves_the_primary_through_the_map(self):
        first, second = f"{1:019d}-000000000000", f"{2:019d}-000000000000"
        put(self.pool / "requests" / first / "job", dict(
            id=first, workload="mars-suite/modem-110-short", runner="general", attempts=1,
            status="completed", started=100, finished=200))
        put(self.pool / "requests" / first / "result", dict(tasks=4, accepted=4, missing=0))
        put(self.pool / "requests" / second / "job", dict(
            id=second, workload="mars-suite/modem-110-short", runner="general", soak=True, attempts=1,
            status="running", started=300, primary=first, soak_pass=1, stop="until-removed"))
        job = server.snapshot()["job"]
        self.assertEqual((job["issue"], job["soak_info"]["repeats"]), (1, 1))
        put(self.pool / "requests" / first / "job", dict(
            id=first, workload="example/unmapped", runner="general", attempts=1,
            status="completed", started=100, finished=200))
        self.assertEqual(server.snapshot()["job"]["soak_info"]["repeats"], None)

    def test_general_total_falls_back_to_the_job_file(self):
        key = f"{1:019d}-000000000000"
        put(self.pool / "requests" / key / "job", dict(
            id=key, workload="example/unregistered-job", runner="general", attempts=0, status="queued"))
        spec = dict(tasks=[{}, {}, {}], unit="fixed_cases")
        with patch.object(server.general_job, "approved", return_value=(spec, "pin")):
            job = server.snapshot()["job"]
        self.assertEqual((job["total"], job["declared_unit"], job["issue"], job["soak_info"]),
                         (3, "fixed_cases", None, None))
        job = server.snapshot()["job"]  # no registered job file
        self.assertEqual((job["total"], job["declared_unit"]), (0, "tasks"))

    def test_a_failed_request_with_no_finished_stamp_shows_when_its_record_last_changed(self):
        import os
        import public_feed
        self.request_job(server.spool.kg7hf.WORKLOAD, "completed")
        key = f"{2:019d}-000000000000"
        record = self.pool / "requests" / key / "job"
        put(record, dict(id=key, workload="example/unregistered-job", runner="general", attempts=0,
                         status="failed", failure="reviewed build changed", started=1_700_000_000))
        os.utime(record, (1_700_000_500, 1_700_000_500))
        data = server.snapshot()  # nothing runs, so the newest request is current
        self.assertEqual((data["job"]["status"], data["job"]["finished"]), ("failed", 1_700_000_500))
        self.assertEqual(data["job"]["total"], 0)  # the registry holds no such job: the incident's row
        os.utime(record, (1_699_999_000, 1_699_999_000))  # a record older than its start reads as the start
        self.assertEqual(server.snapshot()["job"]["finished"], 1_700_000_000)
        os.utime(record, (5_000_000_000, 5_000_000_000))  # out of bounds reads as unknown, never invented
        self.assertIsNone(server.snapshot()["job"]["finished"])
        record.unlink()
        self.assertIsNone(server.describe(dict(id=key, workload="x", runner="general", attempts=0,
                                               status="failed"))[0]["finished"])
        # a finished stamp the ledger recorded is never replaced
        put(record, dict(id=key, workload="example/unregistered-job", runner="general", attempts=0,
                         status="failed", started=1_700_000_000, finished=1_700_000_100))
        self.assertEqual(server.snapshot()["job"]["finished"], 1_700_000_100)

    def test_a_total_zero_failed_general_request_projects_with_that_row_left_out(self):
        import os
        import public_feed
        self.request_job(server.spool.kg7hf.WORKLOAD, "completed")
        key = f"{2:019d}-000000000000"
        record = self.pool / "requests" / key / "job"
        put(record, dict(id=key, workload="example/unregistered-job", runner="general", attempts=0,
                         status="failed", failure="reviewed build changed", started=1_700_000_000))
        os.utime(record, (1_700_000_500, 1_700_000_500))
        data = server.snapshot()
        data.update(generated_at=1_700_001_000, fleet=dict(
            ready=76, held=3, offline=1, drained=0, pending=0, expected=80, enrolled=80, peak_c=54.2,
            min_available_mib=1203.5, swap_mib=12.254, history_warnings=2, oldest_sample_s=84,
            holds=dict(power=1, swap=2, temperature=0, memory=0, other=0)))
        for project in (public_feed.project_v3, public_feed.project_v4):
            dropped = []
            doc = project(data, 1_700_001_000, lambda: True, dropped)
            self.assertEqual(doc["job"]["kind"], "replay")
            self.assertEqual([r["status"] for r in doc["recent"]], ["completed"])
            self.assertEqual(dropped[0]["rule"], "total")

    def test_queue_and_fixed_titles(self):
        self.request_job(server.spool.SYNTHETIC, "completed")
        self.request_job(server.spool.kg7hf.WORKLOAD, "failed", 2)
        self.request_job(server.spool.matrix_job.WORKLOAD, "queued", 3)
        data = server.snapshot()
        self.assertEqual(data["queue"], dict(queued=1, running=0, completed=1, failed=1, interrupted=0))
        self.assertEqual([j["completed"] for j in data["recent"]], [0, 0, 1024])
        self.assertEqual(data["recent"][1]["title"], "KG7HF 110A fixed-file replay")
        self.assertNotIn("PRIVATE", json.dumps(data))
        self.request_job(server.spool.matrix_job.WORKLOAD, "completed", 3)
        self.assertEqual(server.snapshot()["job"]["waveforms"], 4752)
        root = self.request_job(server.spool.SYNTHETIC, "running", 4)
        put(root / "accepted" / "manifest", {})
        put(root / "accepted" / "0.json", {})
        data = server.snapshot()
        self.assertEqual(data["job"]["completed"], 1)
        self.assertIsNone(data["job"]["waveforms"])

    def test_missing_and_partial_evidence(self):
        root = self.request_job(server.spool.matrix_job.WORKLOAD, "running")
        put(root / "progress", dict(completed_bases=4, total=792, wave=3))
        job = server.snapshot()["job"]
        self.assertEqual((job["wave"], job["completed"], job["assigned"]), (3, 4, 0))
        put(root / "progress", dict(completed_bases=793, total=792, wave=3))
        self.assertEqual(server.Cache().status()[0], 503)
        self.request_job(server.spool.kg7hf.WORKLOAD, "completed")
        self.assertEqual(server.snapshot()["job"]["records"], 16)
        next(self.pool.glob("requests/*/result")).unlink()
        self.assertEqual(server.Cache().status()[0], 503)

    def test_cache_and_invalid_input(self):
        cache = server.Cache()
        with patch.object(server.manage, "state", side_effect=OSError("PRIVATE")):
            self.assertEqual(cache.status(), (503, b'{"version":1,"stale":true}'))
        cache.until = 0
        code, body = cache.status()
        self.assertEqual(code, 200)
        self.assertFalse(json.loads(body)["stale"])
        root = self.request_job(server.spool.matrix_job.WORKLOAD, "running")
        put(root / "wave-0000" / "plan", {"assignments": {"PRIVATE": {}}})
        put(root / "wave-0000" / "checked", {})
        self.assertEqual(cache.status(), (code, body))
        cache.until = 0
        stale = json.loads(cache.status()[1])
        self.assertEqual(stale, dict(json.loads(body), stale=True))
        self.assertNotIn("PRIVATE", json.dumps(stale))
        self.request_job(server.spool.SYNTHETIC, "PRIVATE")
        self.assertEqual(server.Cache().status()[0], 503)
        self.request_job(server.spool.SYNTHETIC, "completed")
        cache.until = 0
        self.assertFalse(json.loads(cache.status()[1])["stale"])

    def test_loopback_and_fixed_routes(self):
        with server.Viewer(port=0) as httpd:
            self.assertEqual(httpd.server_address[0], "127.0.0.1")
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
                        self.assertIn("default-src 'self'", response.getheader("Content-Security-Policy"))
                        body = response.read()
                        self.assertNotIn(b"PRIVATE", body)
                        return body
                    finally:
                        client.close()

                for route, (name, _) in server.ASSETS.items():
                    (self.pool / name).write_bytes(b"fixed")
                    self.assertEqual(fetch(route, 200), b"fixed")
                self.assertEqual(json.loads(fetch("/api/status", 200))["version"], 1)
                self.assertEqual(fetch("/api/status", 200, "HEAD"), b"")
                fetch("/api/status", 403, Host="PRIVATE")
                fetch("/api/status", 403, Origin="PRIVATE")
                fetch("/api/status", 403, **{"Sec-Fetch-Site": "cross-site"})
                nav = {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate",
                       "Sec-Fetch-Dest": "document"}
                fetch("/", 200, **nav)
                fetch("/api/status", 403, **nav)
                fetch("/style.css", 403, **nav)
                for path in ("/PRIVATE", "/../PRIVATE", "/api/status?PRIVATE", "//api/status", "/server.py"):
                    fetch(path, 404)
                for method in ("POST", "PUT", "DELETE", "OPTIONS"):
                    fetch("/api/status", 405, method)
            finally:
                httpd.shutdown()


    def test_named_hosts_and_bind_guard(self):
        with server.Viewer(port=0, names=("saga.internal",)) as httpd:
            port = httpd.server_port
            self.assertIn(f"saga.internal:{port}", httpd.hosts)
            self.assertIn(f"127.0.0.1:{port}", httpd.hosts)
            self.assertNotIn(f"other:{port}", httpd.hosts)
        for bad in ("0.0.0.0", "8.8.8.8", "::1"):
            with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
                server.main(["--bind", bad])


if __name__ == "__main__":
    unittest.main()


class RegistryLinks(unittest.TestCase):
    def test_every_registered_general_workload_has_a_link(self):
        # A registered workload without a map entry would publish with no GitHub link.
        missing = set(server.general_job.REGISTRY) - set(server.GENERAL_ISSUES)
        self.assertEqual(missing, set())

"""Schema version 2 producer, validator and publisher tests. No network beyond loopback stubs.

All data is synthetic. The contract is greybeard-marscomap docs/cluster-feed.md at 4704851.
"""
import contextlib
import copy
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import public_feed as feed
import publish_feed as pub
import test_public_feed as v1tests
import test_publish_feed as pubtests

NOW = 1767225600
FIXTURE = HERE / "public-v2.json.example"
START = NOW - 2400  # 2025-12-31T23:20:00Z
OLD = NOW - 7200    # 2025-12-31T22:00:00Z
TITLE6 = "KG7HF 110A full matrix"
TITLE5 = "KG7HF 110A fixed-file replay"


def sample():
    return json.loads(FIXTURE.read_text())


def body_of(doc):
    return json.dumps(doc, separators=(",", ":"), allow_nan=False, sort_keys=True).encode() + b"\n"


def viewer(**job):
    """A synthetic /api/status from the local viewer, with fields the feed must drop."""
    data = dict(
        version=1, generated_at=NOW, stale=False,
        fleet=dict(ready=76, held=3, offline=1, drained=0, pending=0, expected=80, enrolled=80,
                   peak_c=54.2, min_available_mib=1203.5, swap_mib=12.254,
                   history_warnings=2, oldest_sample_s=84, leak="PRIVATE",
                   holds=dict(power=1, swap=2, temperature=0, memory=0, other=0, who="PRIVATE")),
        queue=dict(queued=0, running=1, completed=5, failed=0),
        job=dict(issue=6, title=TITLE6, status="running", started=START, finished=None, unit="bases",
                 total=792, completed=80, wave=3, assigned=60, received=7, rejected=1,
                 outcome=None, waveforms=480, records=960, path="PRIVATE"),
        waves=[dict(wave=1, assigned=40, accepted=40, failed=0, seconds=241.83749842643738,
                    peak_c=54.9, note="PRIVATE"),
               dict(wave=2, assigned=41, accepted=40, failed=1, seconds=238.5, peak_c=55.5)],
        recent=[dict(issue=6, title=TITLE6, status="running", started=START, finished=None,
                     completed=80, total=792, unit="bases"),
                dict(issue=5, title=TITLE5, status="completed", started=OLD, finished=OLD + 190,
                     completed=8, total=8, unit="cases")])
    data["job"].update(job)
    return data


def make(data=None, running=True):
    return feed.project_v2(data or viewer(), NOW, lambda: running)


def completed_matrix():
    data = viewer(status="completed", completed=792, waveforms=4752, records=9504, assigned=0,
                  received=0, finished=NOW - 60, wave=20, rejected=3,
                  outcome=dict(kg7hf=4000, whole=4700, stream=4752, rx_dropped=0, tx_dropped=0,
                               rx_errors=1, tx_errors=0, stable_workers=80, peak_c=61.25,
                               peak_mib=137.126953125, cpu_seconds=88123.456789))
    data["queue"].update(running=0, completed=6)
    data["recent"][0].update(status="completed", completed=792, finished=NOW - 60)
    return data


def worst_doc():
    """The largest realistic version 2 projection: 18 waves, 20 recent rows, every figure at its width."""
    data = completed_matrix()
    data["job"].update(wave=48, rejected=100000)
    data["waves"] = [dict(wave=n, assigned=80, accepted=79, failed=1, seconds=123456.78,
                          peak_c=119.99) for n in range(31, 49)]
    data["queue"].update(completed=99990, failed=19)  # recent rows are real requests
    data["recent"][0].update(title=TITLE6)
    data["recent"] += [dict(issue=5, title=TITLE5, status="failed", started=OLD, finished=OLD + 190,
                            completed=8, total=8, unit="cases") for _ in range(18)]
    data["fleet"].update(min_available_mib=16384, swap_mib=1638400.55)
    return make(data)


class Projection(unittest.TestCase):
    def test_fixture_is_the_projection_and_validates(self):
        doc = make()
        self.assertEqual(doc, sample())
        self.assertEqual(feed.decode_any(FIXTURE.read_bytes(), NOW), doc)
        self.assertEqual(feed.decode_v2(FIXTURE.read_bytes(), NOW), doc)
        self.assertEqual(doc["waves"][0]["seconds"], 241.84)
        self.assertEqual(doc["fleet"]["swap_mib"], 12.25)
        self.assertEqual(doc["utc"], "2026-01-01T00:00:00Z")
        self.assertEqual(doc["job"]["started"], "2025-12-31T23:20:00Z")

    def test_nothing_private_leaves(self):
        self.assertNotIn("PRIVATE", json.dumps(make()))

    def test_dispatch_rule(self):
        self.assertEqual(make(running=True)["dispatch"], "active")
        self.assertEqual(make(running=False)["dispatch"], "paused")
        queued = viewer(status="queued", completed=0, assigned=0, received=0, waveforms=0, records=0,
                        wave=None)
        queued.update(waves=[], queue=dict(queued=1, running=0, completed=5, failed=0))
        queued["recent"][0].update(status="queued", completed=0)
        self.assertEqual(make(queued, True)["dispatch"], "active")
        self.assertEqual(make(queued, False)["dispatch"], "paused")

    def test_idle_never_asks_the_manager(self):
        def refuse():
            raise AssertionError("asked about the manager with nothing open")
        data = completed_matrix()
        doc = feed.project_v2(data, NOW, refuse)
        self.assertEqual(doc["dispatch"], "idle")
        data = viewer(status="failed", assigned=0, received=0)
        data["queue"].update(running=0, failed=1)
        data["recent"][0].update(status="failed")
        self.assertEqual(feed.project_v2(data, NOW, refuse)["dispatch"], "idle")

    def general_running(self, soak=True):
        """A soak (or general primary) is current; the last finished request is a replay."""
        data = viewer()
        soak_row = dict(issue=None, title="mars-suite/modem-110-short", status="running", started=START,
                        finished=None, completed=3, total=274, unit="units", soak=soak)
        data["job"] = dict(soak_row, wave=None, assigned=0, received=0, rejected=0, outcome=None,
                           waveforms=None, records=None)
        data["waves"] = []
        data["recent"] = [soak_row,
                          dict(issue=5, title=TITLE5, status="completed", started=OLD, finished=OLD + 190,
                               completed=8, total=8, unit="cases", soak=False),
                          dict(soak_row, status="completed", completed=274, finished=OLD + 300)]
        data["queue"] = dict(queued=0, running=1, completed=6, failed=0)
        data["general"] = dict(queued=0, running=1, completed=1, failed=0)
        return data

    def test_general_job_never_stops_the_feed(self):
        for soak in (True, False):
            with self.subTest(soak=soak):
                doc = feed.project_v2(self.general_running(soak), NOW, lambda: self.fail("asked"))
                # The most recent supported request, as the viewer listed it.
                self.assertEqual((doc["job"]["kind"], doc["job"]["status"], doc["job"]["verified"],
                                  doc["job"]["waveforms"], doc["job"]["records"]),
                                 ("replay", "completed", 8, 8, 16))
                self.assertEqual([r["kind"] for r in doc["recent"]], ["replay"])
                self.assertEqual(doc["queue"], dict(queued=0, running=1, completed=6, failed=0))  # counts all
                self.assertEqual(doc["dispatch"], "idle")
                self.assertNotIn("mars-suite", json.dumps(doc))
                feed.decode_v2(body_of(doc), NOW)
                doc1 = feed.project(self.general_running(soak), NOW)
                self.assertEqual(doc1["job"]["kind"], "replay")
                feed.decode(json.dumps(doc1).encode(), NOW)

    def test_general_job_with_no_supported_history_exports_null(self):
        data = self.general_running()
        data["recent"] = [data["recent"][0]]
        data["queue"] = dict(queued=0, running=1, completed=0, failed=0)
        data["general"] = dict(data["queue"])
        doc = feed.project_v2(data, NOW, lambda: self.fail("asked"))
        self.assertEqual((doc["job"], doc["recent"], doc["waves"], doc["dispatch"]), (None, [], [], "idle"))
        self.assertEqual(doc["queue"]["running"], 1)
        feed.decode_v2(body_of(doc), NOW)
        self.assertIsNone(feed.project(data, NOW)["job"])

    def test_primary_preempting_a_soak_is_shown(self):
        data = viewer()   # a running matrix primary
        data["recent"].insert(1, dict(issue=None, title="mars-suite/modem-110-short", status="running",
                                      started=OLD, finished=None, completed=3, total=274, unit="units",
                                      soak=True))
        data["queue"].update(running=2)   # the paused soak is still "running"
        data["general"] = dict(queued=0, running=1, completed=0, failed=0)
        doc = make(data)
        self.assertEqual((doc["job"]["kind"], [r["kind"] for r in doc["recent"]]), ("matrix", ["matrix", "replay"]))
        feed.decode_v2(body_of(doc), NOW)

    def test_hidden_counts_must_fit_the_queue(self):
        data = self.general_running()
        data["general"]["running"] = 2
        self.assertRaises(ValueError, make, data)

    def test_public_kind_is_the_one_mapping(self):
        self.assertEqual(feed.public_kind(dict(issue=6, unit="bases")), "matrix")
        self.assertIsNone(feed.public_kind(dict(issue=None, unit="units", soak=True)))

    def test_empty_ledger(self):
        data = viewer()
        data.update(job=None, waves=[], recent=[], queue=dict(queued=0, running=0, completed=0, failed=0))
        doc = feed.project_v2(data, NOW, lambda: self.fail("asked"))
        self.assertEqual((doc["dispatch"], doc["job"], doc["waves"], doc["recent"]), ("idle", None, [], []))

    def test_outcome_panel(self):
        doc = make(completed_matrix())
        out = doc["job"]["outcome"]
        self.assertEqual(out["kg7hf"], 4000)
        self.assertEqual((out["peak_mib"], out["cpu_seconds"], out["peak_c"]), (137.13, 88123.46, 61.25))
        self.assertEqual(doc["dispatch"], "idle")
        self.assertEqual(doc["job"]["wave"], 20)
        # An outcome for a job that is not a completed matrix never leaves.
        data = viewer(outcome=completed_matrix()["job"]["outcome"])
        self.assertIsNone(make(data)["job"]["outcome"])
        # A viewer that could not read the result shows no panel, so neither does the feed.
        data = completed_matrix()
        data["job"]["outcome"] = None
        self.assertIsNone(make(data)["job"]["outcome"])
        data = completed_matrix()
        data["job"]["outcome"]["peak_mib"] = 0.001
        self.assertIsNone(make(data)["job"]["outcome"]["peak_mib"])

    def test_other_workloads(self):
        data = viewer(issue=5, unit="cases", title=TITLE5, total=8, completed=0, assigned=8, received=2,
                      waveforms=0, records=0, wave=None, rejected=0)
        data["waves"] = []
        data["recent"][0].update(issue=5, title=TITLE5, completed=0, total=8, unit="cases")
        doc = make(data)
        self.assertEqual((doc["job"]["kind"], doc["job"]["last_wave"], doc["waves"], doc["job"]["wave"]),
                         ("replay", None, [], None))
        data = viewer(issue=None, unit="tasks", title="Synthetic BPSK control", total=1024, completed=5,
                      assigned=0, received=0, waveforms=None, records=None, wave=None, rejected=0)
        data["waves"] = []
        data["recent"][0].update(issue=None, title="Synthetic BPSK control", completed=5, total=1024,
                                 unit="tasks")
        doc = make(data)
        self.assertEqual((doc["job"]["kind"], doc["job"]["records"], doc["job"]["issue"]),
                         ("synthetic", None, None))

    def test_wave_number_from_a_progress_file(self):
        data = viewer(wave=9.0)
        self.assertEqual(make(data)["job"]["wave"], 9)
        data["job"]["wave"] = 9.5  # not a wave number
        data["waves"] = []
        self.assertIsNone(make(data)["job"]["wave"])
        data["job"]["wave"] = None
        self.assertIsNone(make(data)["job"]["wave"])

    def test_missing_wave_timing(self):
        data = viewer()
        data["waves"][-1].update(seconds=None, peak_c=None)
        doc = make(data)
        self.assertEqual(doc["job"]["last_wave"], {"accepted": 40, "seconds": None, "peak_c": None})
        data["waves"][-1]["seconds"] = 0.001  # rounds to nothing: no throughput shown
        self.assertIsNone(make(data)["waves"][-1]["seconds"])
        data = viewer()
        data["fleet"].update(min_available_mib=None, swap_mib=None, peak_c=None, oldest_sample_s=None)
        doc = make(data)
        self.assertEqual((doc["fleet"]["min_available_mib"], doc["fleet"]["swap_mib"]), (None, None))

    def test_lists_are_cut_to_what_a_page_draws(self):
        data = viewer(wave=60)
        data["waves"] = [dict(wave=n, assigned=40, accepted=40, failed=0, seconds=240.0, peak_c=55.0)
                         for n in range(1, 49)]
        data["queue"].update(completed=9)
        data["recent"] += [dict(data["recent"][1]) for _ in range(3)]  # the viewer sends at most 20
        doc = make(data)
        self.assertEqual([w["wave"] for w in doc["waves"]], list(range(31, 49)))
        self.assertEqual(len(doc["recent"]), 5)
        self.assertEqual(doc["job"]["last_wave"]["accepted"], 40)

    def test_stale_and_old_sources_are_refused(self):
        data = viewer()
        data["stale"] = True
        with self.assertRaises(ValueError):
            make(data)
        with self.assertRaises(ValueError):
            feed.project_v2(viewer(), NOW + 301)
        data = viewer(title="KG7HF: 110A")  # a title outside the contract's character set
        data["recent"][0]["title"] = "KG7HF: 110A"
        with self.assertRaises(ValueError):
            make(data)

    def test_largest_realistic_body_fits_the_cap(self):
        doc = worst_doc()
        self.assertEqual(len(doc["waves"]), 18)
        self.assertEqual(len(doc["recent"]), 20)
        print("largest realistic v2 body, 20 recent rows: %d bytes compact, %d default, %d indented"
              % (len(body_of(doc)), len(json.dumps(doc)), len(json.dumps(doc, indent=2))), file=sys.stderr)
        self.assertLess(len(body_of(doc)), feed.MAX_BYTES_V2)
        self.assertLess(len(json.dumps(doc)), feed.MAX_BYTES_V2)
        self.assertLess(len(json.dumps(doc, indent=2)), feed.MAX_BYTES_V2)
        feed.decode_v2(body_of(doc), NOW)


class V1Unchanged(unittest.TestCase):
    @patch.object(feed.http.client, "HTTPConnection")
    def test_default_export_is_version_one_byte_for_byte(self, connect):
        response = connect.return_value.getresponse.return_value
        response.status = 200
        response.getheader.return_value = "application/json"
        response.read.return_value = json.dumps(v1tests.local()).encode()
        expected = body_of(v1tests.sample())
        self.assertEqual(feed.export(v1tests.NOW), expected)
        self.assertEqual(feed.export(v1tests.NOW, version=1), expected)
        self.assertNotIn(b"dispatch", expected)

    def test_v1_cap_is_16384_and_v1_still_checked(self):
        raw = v1tests.FIXTURE.read_bytes()
        self.assertEqual(feed.decode_any(raw, NOW), json.loads(raw))
        with self.assertRaises(ValueError):
            feed.decode_any(raw.ljust(16385), NOW)
        self.assertEqual(feed.decode_any(raw.ljust(16384), NOW), json.loads(raw))  # 16384 is allowed
        self.assertEqual((feed.MAX_BYTES, feed.MAX_BYTES_V2, feed.MAX_BYTES_V3, feed.MAX_BYTES_V4), (16384,) * 4)
        with self.assertRaises(ValueError):
            feed.decode(FIXTURE.read_bytes(), NOW)  # the v1 validator refuses a v2 body
        with self.assertRaises(ValueError):
            feed.decode_v2(raw, NOW)


def put(doc, path, value):
    row = doc
    *keys, end = path.split(".")
    for key in keys:
        row = row[int(key)] if key.isdigit() else row[key]
    row[end] = value


class Validator(unittest.TestCase):
    def reject(self, mutate, now=NOW):
        doc = sample()
        mutate(doc)
        with self.assertRaises(ValueError):
            feed.decode_v2(json.dumps(doc).encode(), now)

    def test_a_failed_row_may_finish_without_starting_and_no_other_may(self):
        doc = sample()
        doc["queue"]["failed"] += 1
        doc["recent"][1].update(status="failed", verified=3, started=None, finished="2025-12-31T21:59:59Z")
        feed.decode_v2(json.dumps(doc).encode(), NOW)
        for status in ("completed", "running", "queued"):
            with self.subTest(status=status):
                self.reject(lambda d: (d["queue"].update(failed=d["queue"]["failed"] + 1,
                                                         **{status: d["queue"][status] + 1}),
                                       d["recent"][1].update(status=status, verified=8 if status == "completed" else 3,
                                                             started=None, finished="2025-12-31T21:59:59Z")))
        self.reject(lambda d: d["recent"][1].update(status="failed", verified=3, started=None,
                                                    finished="2026-01-01T00:00:01Z"))  # still not after the snapshot

    def test_value_rejections(self):
        cases = [
            ("version", 1), ("version", 3), ("version", True), ("seq", 0), ("seq", True), ("seq", 2**53),
            ("seq", NOW + 601), ("seq", "1"), ("seq", 1.0),
            ("utc", "2026-01-01T00:00:60Z"), ("utc", "2026-02-30T00:00:00Z"), ("utc", "2026-01-01 00:00:00Z"),
            ("utc", "2026-01-01T00:10:01Z"), ("utc", "٢٠٢٦-01-01T00:00:00Z"),
            ("dispatch", "running"), ("dispatch", None), ("dispatch", "idle"),
            ("fleet.ready", 75), ("fleet.holds.power", 2), ("fleet.peak_c", 0), ("fleet.peak_c", 121),
            ("fleet.oldest_sample_s", 604801), ("fleet.min_available_mib", 16385),
            ("fleet.min_available_mib", 1203.555), ("fleet.min_available_mib", -1),
            ("fleet.swap_mib", 16384001), ("fleet.swap_mib", 0.001), ("fleet.swap_mib", "1"),
            ("fleet.history_warnings", 80), ("fleet.history_warnings", 79 + 1),
            ("fleet.history_warnings", -1), ("fleet.history_warnings", True),
            ("queue.running", 100001), ("queue.completed", 5.5),
            ("job.kind", "PRIVATE"), ("job.status", "idle"), ("job.total", 0), ("job.verified", 793),
            ("job.status", "completed"), ("job.assigned", 81), ("job.received", 61),
            ("job.waveforms", 481), ("job.records", 959),
            ("job.last_wave.seconds", 238.51), ("job.last_wave.accepted", 39),
            ("job.last_wave.peak_c", 55.55), ("job.last_wave", None),
            ("job.issue", 0), ("job.issue", 100001), ("job.issue", "6"), ("job.issue", True),
            ("job.started", "2026-01-01T00:00:01Z"), ("job.started", "2025-12-31T23:20:00"),
            ("job.finished", "2025-12-31T23:30:00Z"),
            ("job.wave", 0), ("job.wave", 1), ("job.wave", None), ("job.wave", 10001), ("job.wave", 3.0),
            ("job.rejected", -1), ("job.rejected", 100001), ("job.rejected", None),
            ("job.outcome", {}),
            ("waves.0.wave", 0), ("waves.1.wave", 1), ("waves.0.assigned", 0), ("waves.0.assigned", 81),
            ("waves.0.accepted", 41), ("waves.0.failed", 1), ("waves.1.failed", 0),
            ("waves.0.seconds", 0), ("waves.0.seconds", 604801), ("waves.0.seconds", 241.833),
            ("waves.0.peak_c", 0.5), ("waves.0.peak_c", 120.5), ("waves.0.peak_c", 54.123),
            ("recent.0.status", "completed"), ("recent.0.kind", "replay"), ("recent.0.verified", 79),
            ("recent.0.total", 793), ("recent.1.verified", 7), ("recent.1.total", 0),
            ("recent.1.kind", "other"), ("recent.1.status", "paused"), ("recent.1.issue", 0),
            ("recent.1.title", "Other:"), ("recent.1.started", None),
            ("recent.1.finished", "2025-12-31T21:59:59Z"), ("recent.1.started", "2026-01-01T00:00:01Z"),
            ("recent", []), ("waves", None), ("waves", {}), ("recent", None),
        ]
        for path, value in cases:
            with self.subTest(path=path, value=value):
                self.reject(lambda doc: put(doc, path, value))

    def test_structure_rejections(self):
        def drop(path):
            def inner(doc):
                row = doc
                *keys, end = path.split(".")
                for key in keys:
                    row = row[int(key)] if key.isdigit() else row[key]
                del row[end]
            return inner

        def add(path):
            return lambda doc: put(doc, path + ".extra", "PRIVATE")

        for path in ("dispatch", "waves", "recent", "fleet.history_warnings", "fleet.swap_mib",
                     "fleet.min_available_mib", "fleet.holds.other", "job.issue", "job.title",
                     "job.outcome", "job.rejected", "job.wave", "job.started", "job.finished",
                     "job.last_wave.peak_c", "waves.0.failed", "waves.1.peak_c", "recent.0.finished",
                     "recent.1.kind", "queue.failed"):
            with self.subTest(drop=path):
                self.reject(drop(path))
        for path in ("fleet", "fleet.holds", "queue", "job", "job.last_wave", "waves.0", "recent.1"):
            with self.subTest(extra=path):
                self.reject(add(path))
        self.reject(lambda doc: doc.update(extra=1))
        raw = FIXTURE.read_text()
        for bad in (raw.replace('"dispatch": "active",', '"dispatch": "active", "dispatch": "active",'),
                    raw.replace('"issue": 6', '"issue": 6, "issue": 6', 1),
                    raw.replace("54.2", "NaN"), raw.replace("54.2", "Infinity"),
                    raw.replace("54.2", "1e400"), raw.replace("238.5", "-NaN"), "[]", "null", "", "{"):
            with self.subTest(body=bad[:30]), self.assertRaises(ValueError):
                feed.decode_v2(bad.encode(), NOW)
        with self.assertRaises(ValueError):
            feed.decode_v2(b"\xff", NOW)
        with self.assertRaises(ValueError):
            feed.decode_v2(sample().__repr__().encode(), NOW)

    def test_dispatch_must_agree_with_the_job(self):
        doc = sample()
        for status, active in (("running", True), ("queued", True), ("completed", False), ("failed", False)):
            for word in feed.DISPATCH:
                trial = copy.deepcopy(doc)
                trial["job"]["status"] = status
                trial["recent"][0]["status"] = status
                trial["dispatch"] = word
                if status == "completed":
                    trial["job"].update(verified=792, waveforms=4752, records=9504, assigned=0, received=0,
                                        finished="2025-12-31T23:50:00Z")
                    trial["recent"][0].update(verified=792, finished="2025-12-31T23:50:00Z")
                if status == "queued":
                    trial["job"].update(verified=0, waveforms=0, records=0, assigned=0, received=0, last_wave=None,
                                        wave=None)
                    trial["recent"][0].update(verified=0)
                    trial["waves"] = []
                agrees = (word != "idle") == active
                with self.subTest(status=status, dispatch=word):
                    if agrees:
                        feed.validate_v2(trial, NOW)
                    else:
                        with self.assertRaises(ValueError):
                            feed.validate_v2(trial, NOW)
        empty = copy.deepcopy(doc)
        empty.update(job=None, waves=[], recent=[], dispatch="paused")
        with self.assertRaises(ValueError):
            feed.validate_v2(empty, NOW)
        empty["dispatch"] = "idle"
        feed.validate_v2(empty, NOW)
        empty["recent"] = doc["recent"][:1]
        with self.assertRaises(ValueError):
            feed.validate_v2(empty, NOW)

    def test_titles(self):
        good = ["A", "7", "KG7HF 110A full matrix", "Run (v2), 1/2 + 3-4.", "a." , "x)", "A" * 80]
        bad = ["", " A", "A ", "A  B", "-A", "A-", "A,", "A:B", "A#", "A&B", "A<B", "A>B", 'A"B', "A'B",
               "A\\B", "Ä", "A\nB", "A\tB", "A" * 81, ".A", "(A", "A+", "A/", 5, None, ["A"]]
        for text in good:
            doc = sample()
            doc["job"]["title"] = doc["recent"][0]["title"] = text
            with self.subTest(good=text):
                feed.validate_v2(doc, NOW)
        for text in bad:
            doc = sample()
            doc["job"]["title"] = doc["recent"][0]["title"] = text
            with self.subTest(bad=text), self.assertRaises(ValueError):
                feed.validate_v2(doc, NOW)

    def test_outcome_rules(self):
        base = make(completed_matrix())
        feed.validate_v2(base, NOW)
        for path, value in (("kg7hf", 4753), ("whole", -1), ("stream", 1.5), ("rx_dropped", -1),
                            ("tx_dropped", 2**53), ("rx_errors", True), ("stable_workers", 81),
                            ("peak_c", 0.5), ("peak_c", 121), ("peak_c", 61.255), ("peak_mib", 0),
                            ("peak_mib", 16385), ("peak_mib", 1.005), ("cpu_seconds", -1),
                            ("cpu_seconds", 31536000001), ("cpu_seconds", 0.001)):
            doc = copy.deepcopy(base)
            doc["job"]["outcome"][path] = value
            with self.subTest(path=path), self.assertRaises(ValueError):
                feed.validate_v2(doc, NOW)
        for key in feed.V2_OUTCOME:
            doc = copy.deepcopy(base)
            del doc["job"]["outcome"][key]
            with self.subTest(missing=key), self.assertRaises(ValueError):
                feed.validate_v2(doc, NOW)
        doc = copy.deepcopy(base)
        doc["job"]["outcome"].update({key: None for key in feed.V2_OUTCOME})
        feed.validate_v2(doc, NOW)
        for status in ("running", "failed"):
            doc = copy.deepcopy(base)
            doc["job"]["status"] = status
            with self.subTest(status=status), self.assertRaises(ValueError):
                feed.validate_v2(doc, NOW)
        doc = sample()
        doc["job"]["outcome"] = copy.deepcopy(base["job"]["outcome"])
        with self.assertRaises(ValueError):
            feed.validate_v2(doc, NOW)

    def test_list_and_row_bounds(self):
        doc = sample()
        doc["job"]["wave"] = 30
        doc["waves"] = [dict(wave=n, assigned=40, accepted=40, failed=0, seconds=1, peak_c=50)
                        for n in range(1, 19)]
        doc["job"]["last_wave"] = {"accepted": 40, "seconds": 1, "peak_c": 50}
        feed.validate_v2(doc, NOW)
        doc["waves"].append(dict(wave=19, assigned=40, accepted=40, failed=0, seconds=1, peak_c=50))
        with self.assertRaises(ValueError):
            feed.validate_v2(doc, NOW)
        doc = sample()
        doc["queue"]["completed"] = 30
        doc["recent"] = [dict(doc["recent"][0])] + [dict(doc["recent"][1]) for _ in range(19)]
        feed.validate_v2(doc, NOW)  # 20 rows are the most
        doc["recent"].append(dict(doc["recent"][1]))
        with self.assertRaises(ValueError):
            feed.validate_v2(doc, NOW)
        doc = sample()
        doc["queue"].update(running=1, completed=0)  # 1 job in the ledger, 2 rows
        with self.assertRaises(ValueError):
            feed.validate_v2(doc, NOW)
        doc = sample()
        doc["waves"] = []
        with self.assertRaises(ValueError):  # last_wave must be null with no waves
            feed.validate_v2(doc, NOW)
        doc["job"]["last_wave"] = None
        feed.validate_v2(doc, NOW)
        doc["job"].update(kind="replay", waveforms=80, records=160)
        doc["waves"] = sample()["waves"]
        doc["job"]["last_wave"] = sample()["job"]["last_wave"]
        with self.assertRaises(ValueError):  # waves belong to a matrix only
            feed.validate_v2(doc, NOW)

    def test_cap_and_boundaries(self):
        raw = FIXTURE.read_bytes()
        feed.decode_v2(raw.ljust(feed.MAX_BYTES_V2, b" "), NOW)
        feed.decode_any(raw.ljust(feed.MAX_BYTES_V2, b" "), NOW)
        for call in (feed.decode_v2, feed.decode_any):
            with self.assertRaises(ValueError):
                call(raw.ljust(feed.MAX_BYTES_V2 + 1, b" "), NOW)
        doc = sample()
        doc["seq"] = NOW + 600
        feed.validate_v2(doc, NOW)
        for now in (NOW - 600, NOW, NOW + 301):
            feed.decode_v2(raw, now)
        with self.assertRaises(ValueError):
            feed.decode_v2(raw, NOW - 601)
        doc = sample()
        doc["fleet"].update(expected=1000, enrolled=1000, ready=1000, held=0, offline=0,
                            holds=dict.fromkeys(feed.HOLDS, 0), history_warnings=1000,
                            min_available_mib=16384, swap_mib=16384000, oldest_sample_s=604800)
        doc["job"]["assigned"] = 1000
        doc["job"]["received"] = 1000
        doc["job"]["last_wave"]["accepted"] = 40
        doc["queue"]["completed"] = 100000
        doc["seq"] = 2**53 - 1
        with self.assertRaises(ValueError):  # seq is bounded by the clock too
            feed.validate_v2(doc, NOW)
        feed.validate_v2(doc, 2**53)


class Files(unittest.TestCase):
    @patch.object(feed.time, "time", return_value=NOW)
    def test_v2_outbox_is_separate_and_atomic(self, _):
        with tempfile.TemporaryDirectory() as folder:
            box = Path(folder)
            v1 = v1tests.FIXTURE.read_bytes()
            feed.save(v1, box)
            body = FIXTURE.read_bytes()
            feed.save(body, box, feed.V2_FILE)
            self.assertEqual((box / "cluster-watch-v2.json").read_bytes(), body)
            self.assertEqual((box / "cluster-watch.json").read_bytes(), v1)
            self.assertEqual((box / "cluster-watch-v2.json").stat().st_mode & 0o777, 0o600)
            feed.save(body, box, feed.V2_FILE)  # identical: a no-op
            with self.assertRaises(ValueError):
                feed.save(b'{"untrusted":"PRIVATE"}', box, feed.V2_FILE)
            newer = sample()
            newer["seq"] += 1
            newer["utc"] = "2026-01-01T00:00:01Z"
            new = json.dumps(newer).encode()
            with patch.object(feed.os, "replace", side_effect=OSError), self.assertRaises(OSError):
                feed.save(new, box, feed.V2_FILE)
            self.assertEqual((box / "cluster-watch-v2.json").read_bytes(), body)
            self.assertEqual(sorted(p.name for p in box.iterdir()), ["cluster-watch-v2.json", "cluster-watch.json"])
            feed.save(new, box, feed.V2_FILE)
            with self.assertRaises(ValueError):  # older
                feed.save(body, box, feed.V2_FILE)

    @patch.object(feed.time, "time", return_value=NOW)
    def test_main_versions(self, _):
        with tempfile.TemporaryDirectory() as folder:
            body = FIXTURE.read_bytes()
            with patch.object(feed, "export", return_value=body) as export, \
                    patch.object(sys, "argv", ["public_feed.py", "--version", "2", "--outbox", folder]):
                feed.main()
            export.assert_called_once_with(version=2, dropped=[])
            self.assertEqual(sorted(p.name for p in Path(folder).iterdir()), ["cluster-watch-v2.json"])
            with patch.object(feed, "export", return_value=v1tests.FIXTURE.read_bytes()) as export, \
                    patch.object(sys, "argv", ["public_feed.py", "--outbox", folder]):
                feed.main()
            export.assert_called_once_with(version=1, dropped=[])
            self.assertTrue((Path(folder) / "cluster-watch.json").is_file())
        for fixture, word in ((FIXTURE, "v2"), (v1tests.FIXTURE, "v1")):
            out = io.StringIO()
            with patch.object(sys, "argv", ["public_feed.py", "--check"]), \
                    patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(fixture.read_bytes()))), \
                    contextlib.redirect_stdout(out):
                feed.main()
            self.assertEqual(out.getvalue(), "Valid Cluster watch %s snapshot.\n" % word)

    def test_failed_export_leaves_files_alone(self):
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(feed, "export", side_effect=subprocess.TimeoutExpired("systemctl", 5)), \
                patch.object(sys, "argv", ["public_feed.py", "--version", "2", "--outbox", folder]):
            with self.assertRaises(SystemExit):
                feed.main()
            self.assertEqual(list(Path(folder).iterdir()), [])


class Manager(unittest.TestCase):
    def answer(self, text, code=0):
        return lambda *a, **k: subprocess.CompletedProcess(a, code, stdout=text, stderr="")

    def test_states(self):
        self.assertTrue(feed.manager_running(self.answer("active\n")))
        for word in ("inactive", "failed", "activating", "deactivating"):
            self.assertFalse(feed.manager_running(self.answer(word + "\n", 3)), word)

    def test_undeterminable_is_refused(self):
        for text in ("", "Failed to connect to bus", "unknown", "active extra"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                feed.manager_running(self.answer(text, 1))

        def timeout(*a, **k):
            raise subprocess.TimeoutExpired("systemctl", 5)

        def missing(*a, **k):
            raise FileNotFoundError
        for run in (timeout, missing):
            with self.assertRaises(ValueError):
                feed.manager_running(run)

    def test_command_is_read_only_and_bounded(self):
        calls = []

        def spy(cmd, **kw):
            calls.append((cmd, kw))
            return subprocess.CompletedProcess(cmd, 0, stdout="active\n", stderr="")
        feed.manager_running(spy)
        cmd, kw = calls[0]
        self.assertEqual(cmd, ["systemctl", "--user", "is-active", "greybeard-manage.service"])
        self.assertEqual(kw["timeout"], 5)
        self.assertNotIn("shell", kw)


class Publisher(pubtests.Case):
    def setUp(self):
        super().setUp()
        self.file = self.box / "cluster-watch-v2.json"
        self.file.write_bytes(FIXTURE.read_bytes())

    def test_sends_the_v2_file_unchanged_with_its_own_state(self):
        self.state = None
        with pubtests.Stub([(200, '{"stored": true}')]) as stub:
            self.assertEqual(self.go(stub.url), pub.OK)
        self.assertEqual(stub.seen[0][2], FIXTURE.read_bytes())
        self.assertEqual(stub.seen[0][1]["Authorization"], "Bearer " + pubtests.SECRET)
        self.assertEqual(json.loads((self.box / "publish-state-v2.json").read_text())["acked"], NOW)
        self.assertFalse((self.box / "publish-state.json").exists())

    def test_v1_state_name_is_unchanged(self):
        self.file = self.box / "cluster-watch.json"
        self.file.write_bytes(pubtests.snapshot())
        self.state = None
        with pubtests.Stub([(200, "{}")]) as stub:
            self.assertEqual(self.go(stub.url), pub.OK)
        self.assertTrue((self.box / "publish-state.json").is_file())
        self.assertFalse((self.box / "publish-state-v2.json").exists())

    def test_v2_rejection_is_recorded_and_not_resent(self):
        self.state = None
        with pubtests.Stub([(400, "dispatch: disagrees with the job")]) as stub:
            self.assertEqual(self.go(stub.url), pub.REJECTED)
            self.assertEqual(self.go(stub.url), pub.OK)
            self.assertEqual(len(stub.seen), 1)
        self.assertEqual(json.loads((self.box / "publish-state-v2.json").read_text())["rejected"], [NOW])

    def test_invalid_v2_is_refused_without_sending(self):
        doc = sample()
        doc["dispatch"] = "idle"
        self.file.write_bytes(json.dumps(doc).encode())
        with pubtests.Stub([(200, "{}")]) as stub:
            self.assertEqual(self.go(stub.url), pub.REFUSED)
        self.assertEqual(stub.seen, [])

    def test_oversize_v2_is_refused(self):
        self.file.write_bytes(FIXTURE.read_bytes().ljust(feed.MAX_BYTES_V2 + 1, b" "))
        with pubtests.Stub([(200, "{}")]) as stub:
            self.assertEqual(self.go(stub.url), pub.REFUSED)
        self.assertEqual(stub.seen, [])


if __name__ == "__main__":
    unittest.main()

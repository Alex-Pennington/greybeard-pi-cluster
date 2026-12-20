"""Schema version 3 producer, validator and publisher tests. All data is synthetic.

The contract is greybeard-marscomap docs/cluster-feed.md at d92d263.
"""
import contextlib
import copy
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import public_feed as feed
import publish_feed as pub
import test_public_feed as v1tests
import test_public_feed_v2 as v2
import test_publish_feed as pubtests

NOW = v2.NOW
FIXTURE = HERE / "public-v3.json.example"
body_of = v2.body_of
TITLE = "mars-suite/modem-110-short"
SOAK_START = NOW - 600
COMPACT = body_of(json.loads(FIXTURE.read_text()))


def sample():
    return json.loads(FIXTURE.read_text())


def soak_info(**over):
    return dict({"pass": 3, "stop": "until-removed", "repeats": 7, "yielded": False}, **over)


def general_row(**over):
    row = dict(issue=7, title=TITLE, status="running", started=SOAK_START, finished=None, completed=40,
               total=96, unit="units", soak=True, declared_unit="tasks", soak_info=soak_info())
    row.update(over)
    return row


def general_viewer(soak=True, **over):
    """A running general job is current; the last finished request is a replay."""
    data = v2.viewer()
    row = general_row(**over)
    if not soak:
        row.update(soak=False, soak_info=None, issue=None)
    data["job"] = dict(row, wave=2, assigned=40, received=3, rejected=0, outcome=None,
                       waveforms=None, records=None)
    data["waves"] = [dict(wave=1, assigned=40, accepted=40, failed=0, seconds=None, peak_c=53.5)]
    data["recent"] = [row,
                      dict(issue=5, title=v2.TITLE5, status="completed", started=v2.OLD,
                           finished=v2.OLD + 190, completed=8, total=8, unit="cases", soak=False)]
    data["queue"] = dict(queued=0, running=1, completed=5, failed=0)
    data["general"] = dict(queued=0, running=1, completed=0, failed=0)
    data["yielded"] = 0
    return data


def make(data, running=True):
    return feed.project_v3(data, NOW, lambda: running)


def legacy_viewer():
    data = v2.viewer()
    data["yielded"] = 0
    return data


class Projection(unittest.TestCase):
    def test_fixture_is_the_projection_and_validates(self):
        doc = make(general_viewer())
        self.assertEqual(doc, sample())
        self.assertEqual(feed.decode_any(FIXTURE.read_bytes(), NOW), doc)
        self.assertEqual(feed.decode_v3(FIXTURE.read_bytes(), NOW), doc)
        self.assertEqual(doc["version"], 3)

    def test_general_primary_running(self):
        doc = make(general_viewer(soak=False))
        j = doc["job"]
        self.assertEqual((j["kind"], j["unit"], j["soak"], j["issue"], j["waveforms"], j["records"]),
                         ("general", "tasks", None, None, None, None))
        self.assertEqual(doc["dispatch"], "active")
        self.assertEqual(len(doc["waves"]), 1)
        self.assertEqual(doc["recent"][0], {k: j[k] for k in feed.V3_ROW})
        feed.decode_v3(body_of(doc), NOW)

    def test_mapped_general_primary_issue_is_valid_in_v3_and_v4(self):
        data = general_viewer(soak=False)
        data["job"]["issue"] = data["recent"][0]["issue"] = 1
        doc = make(data)
        self.assertEqual((doc["job"]["kind"], doc["job"]["issue"]), ("general", 1))
        feed.decode_v3(body_of(doc), NOW)
        doc4 = feed.project_v4(data, NOW, lambda: True)
        self.assertEqual(doc4["job"]["issue"], 1)
        feed.decode_v4(json.dumps(doc4).encode(), NOW)
        self.assertNotEqual(feed.project_v2(data, NOW, lambda: True)["job"]["issue"], 1)  # v2 still hides general

    def test_soak_running(self):
        doc = make(general_viewer())
        self.assertEqual(doc["job"]["soak"], {"pass": 3, "stop": {"rule": "until-removed"},
                                              "repeats": 7, "yielded": False})
        self.assertEqual(doc["recent"][1]["unit"], "fixed_cases")
        self.assertIsNone(doc["recent"][1]["soak"])
        self.assertEqual(make(general_viewer(), False)["dispatch"], "paused")  # manager stopped

    def test_stop_rules_map(self):
        for raw, rule in (({"passes": 5}, {"rule": "passes", "passes": 5}),
                          ({"until": NOW + 3600}, {"rule": "deadline", "deadline": "2026-01-01T01:00:00Z"}),
                          ({"until": NOW - 3600}, {"rule": "deadline", "deadline": "2025-12-31T23:00:00Z"})):
            data = general_viewer(soak_info=soak_info(stop=raw))
            self.assertEqual(make(data)["job"]["soak"]["stop"], rule)
        # A stop rule the contract cannot carry leaves that request out. It is never clipped or invented.
        for raw in ("forever", {"passes": 0}, {"passes": True}, {"until": "x"}, {"passes": 1, "until": 2}, None,
                    {"passes": 2}, {"until": NOW + 367 * 86400}):
            dropped = []
            doc = feed.project_v3(general_viewer(soak_info=soak_info(stop=raw)), NOW, lambda: True, dropped)
            self.assertIsNone(doc["job"]["soak"], raw)
            self.assertEqual(doc["job"]["kind"], "replay")
            self.assertTrue(dropped and dropped[0]["index"] == 0 and dropped[0]["kind"] in ("general", "unknown"))

    def test_soak_yielded_while_a_primary_runs(self):
        data = v2.viewer()  # a running matrix primary is current
        data["recent"].insert(1, general_row(yielded=None, status="queued", assigned=0,
                                             soak_info=soak_info(yielded=True)))
        del data["recent"][1]["yielded"]
        data["queue"].update(running=1, queued=1)  # the yielded soak waits, so it counts queued
        data["yielded"] = 1
        doc = make(data)
        self.assertEqual((doc["job"]["kind"], doc["job"]["unit"], doc["job"]["soak"], doc["dispatch"]),
                         ("matrix", "base_cases", None, "active"))
        self.assertEqual([r["kind"] for r in doc["recent"]], ["matrix", "general", "replay"])
        self.assertTrue(doc["recent"][1]["soak"]["yielded"])
        feed.decode_v3(body_of(doc), NOW)
        data["yielded"] = 2  # more yielded soaks than queued tickets is not one FIFO
        with self.assertRaises(ValueError):
            make(data)
        data["yielded"] = 1
        data["queue"].update(running=2, queued=0)  # a second running ticket is never one FIFO
        with self.assertRaises(ValueError):
            make(data)

    def test_yielded_soak_shown_as_the_job_is_paused(self):
        data = general_viewer(status="queued", soak_info=soak_info(yielded=True))
        data["job"].update(assigned=0, received=0)
        data["queue"].update(running=0, queued=2)  # the yielded soak reads queued, with its progress kept
        data["yielded"] = 1
        data["recent"].append(dict(issue=None, title="Synthetic BPSK control", status="queued", started=None,
                                   finished=None, completed=0, total=1024, unit="tasks", soak=False))
        for running in (True, False):
            doc = make(data, running)
            self.assertEqual(doc["dispatch"], "paused")
            self.assertTrue(doc["job"]["soak"]["yielded"])
            self.assertEqual(doc["recent"][0], {k: doc["job"][k] for k in feed.V3_ROW})

    def test_finished_pass_is_never_yielded(self):
        data = general_viewer(status="completed", completed=96, finished=NOW - 60,
                              soak_info=soak_info(yielded=True))
        data["job"].update(assigned=0, received=0)
        data["queue"].update(running=0, completed=6)
        data["yielded"] = 0
        doc = make(data)
        self.assertFalse(doc["job"]["soak"]["yielded"])
        self.assertEqual(doc["dispatch"], "idle")

    def test_legacy_matrix(self):
        doc = make(legacy_viewer())
        j = doc["job"]
        self.assertEqual((j["kind"], j["unit"], j["soak"], j["waveforms"], j["records"]),
                         ("matrix", "base_cases", None, 480, 960))
        self.assertEqual([r["unit"] for r in doc["recent"]], ["base_cases", "fixed_cases"])
        self.assertEqual(len(doc["waves"]), 2)
        feed.decode_v3(body_of(doc), NOW)
        completed = v2.completed_matrix()
        completed["yielded"] = 0
        self.assertIsNotNone(make(completed)["job"]["outcome"])
        self.assertEqual(make(completed)["dispatch"], "idle")

    def test_declared_unit(self):
        for unit, shown in (("base_cases", "base_cases"), ("fixed_cases", "fixed_cases"),
                            ("tasks", "tasks"), ("widgets", "tasks"), (None, "tasks")):
            data = general_viewer(declared_unit=unit)
            self.assertEqual(make(data)["job"]["unit"], shown)

    def test_title_is_fitted_to_the_contract(self):
        data = general_viewer(title="a" * 79 + "-b-")
        data["job"]["title"] = data["recent"][0]["title"]
        self.assertEqual(make(data)["job"]["title"], "a" * 79)
        data = general_viewer(title="x" * 30 + "/" + "y" * 49 + "-z")
        self.assertEqual(len(make(data)["job"]["title"]), 80)

    def test_empty_ledger(self):
        data = v2.viewer()
        data.update(job=None, waves=[], recent=[], queue=dict(queued=0, running=0, completed=0, failed=0),
                    yielded=0)
        doc = make(data)
        self.assertEqual((doc["job"], doc["waves"], doc["recent"], doc["dispatch"]), (None, [], [], "idle"))
        feed.decode_v3(body_of(doc), NOW)

    def test_a_soak_row_without_its_fields_is_left_out(self):
        data = general_viewer()
        data["job"]["soak_info"] = data["recent"][0]["soak_info"] = None
        doc = make(data)
        self.assertEqual(doc["job"]["kind"], "replay")
        self.assertEqual(doc["queue"]["running"], 0)  # the request left out stops counting as running

    def test_nothing_private_leaves(self):
        data = general_viewer()
        data["job"]["path"] = "PRIVATE"
        data["job"]["soak_info"] = dict(data["job"]["soak_info"], who="PRIVATE")
        data["recent"][0]["soak_info"] = data["job"]["soak_info"]
        self.assertNotIn("PRIVATE", json.dumps(make(data)))

    def test_stale_source_is_refused(self):
        with self.assertRaises(ValueError):
            feed.project_v3(general_viewer(), NOW + 301)


class Sizes(unittest.TestCase):
    def worst(self):
        data = general_viewer(soak_info=soak_info(stop={"until": NOW + 300 * 86400}, repeats=100000),
                              issue=100000, title="x" * 79 + "y", completed=99900, total=100000)
        data["job"].update(wave=10000, rejected=100000, assigned=80, received=80)
        data["waves"] = [dict(wave=n, assigned=80, accepted=79, failed=1, seconds=123456.78, peak_c=119.99)
                         for n in range(9983, 10001)]
        data["fleet"].update(min_available_mib=16384, swap_mib=1638400.55)
        data["queue"] = dict(queued=0, running=1, completed=99980, failed=19)
        data["recent"] = [data["recent"][0]] + [
            dict(data["recent"][0], status="failed", finished=NOW - 1, completed=0, soak_info=soak_info(
                stop={"until": NOW + 300 * 86400}, repeats=100000)) for _ in range(19)]
        data["general"] = dict(queued=0, running=1, completed=0, failed=19)
        return make(data)

    def test_largest_realistic_body_fits_the_cap(self):
        doc = self.worst()
        self.assertEqual((len(doc["waves"]), len(doc["recent"])), (18, 20))
        compact = len(body_of(doc))
        print("largest realistic v3 body, 20 recent rows: %d bytes compact, %d default, %d indented"
              % (compact, len(json.dumps(doc)), len(json.dumps(doc, indent=2))), file=sys.stderr)
        self.assertLess(compact, feed.MAX_BYTES_V3)
        self.assertLess(len(json.dumps(doc)), feed.MAX_BYTES_V3)
        self.assertLess(len(json.dumps(doc, indent=2)), feed.MAX_BYTES_V3)
        feed.decode_v3(body_of(doc), NOW)

    def test_cap(self):
        raw = FIXTURE.read_bytes()
        feed.decode_v3(raw.ljust(feed.MAX_BYTES_V3), NOW)
        with self.assertRaises(ValueError):
            feed.decode_v3(raw.ljust(feed.MAX_BYTES_V3 + 1), NOW)
        with self.assertRaises(ValueError):
            feed.decode_any(raw.ljust(feed.MAX_BYTES_V3 + 1), NOW)
        with self.assertRaises(ValueError):
            feed.decode_v3(b"", NOW)


class Unchanged(unittest.TestCase):
    """Versions 1 and 2 are not touched by version 3."""

    def test_v1_and_v2_fixtures_and_projection(self):
        self.assertEqual(feed.project_v2(v2.viewer(), NOW, lambda: True), v2.sample())
        self.assertEqual(feed.decode_any(v2.FIXTURE.read_bytes(), NOW), v2.sample())
        self.assertEqual(feed.decode_any(v1tests.FIXTURE.read_bytes(), NOW), json.loads(v1tests.FIXTURE.read_text()))

    def test_older_validators_refuse_v3_and_general(self):
        raw = FIXTURE.read_bytes()
        for decoder in (feed.decode, feed.decode_v2):
            with self.assertRaises(ValueError):
                decoder(raw, NOW)
        doc = v2.sample()
        doc["job"]["kind"] = "general"
        with self.assertRaises(ValueError):
            feed.decode_v2(json.dumps(doc).encode(), NOW)

    def test_v2_still_hides_general_jobs(self):
        doc = feed.project_v2(general_viewer(), NOW, lambda: self.fail("asked"))
        self.assertEqual(doc["job"]["kind"], "replay")
        self.assertEqual(feed.public_kind(dict(issue=None, unit="units")), None)
        self.assertEqual(feed.public_kind(dict(issue=None, unit="units"), 3), "general")
        self.assertEqual(feed.public_kind(dict(issue=6, unit="bases"), 3), "matrix")

    @patch.object(feed.http.client, "HTTPConnection")
    def test_default_and_v2_export_unchanged(self, connect):
        response = connect.return_value.getresponse.return_value
        response.status = 200
        response.getheader.return_value = "application/json"
        response.read.return_value = json.dumps(v1tests.local()).encode()
        self.assertEqual(feed.export(v1tests.NOW), body_of(v1tests.sample()))
        response.read.return_value = json.dumps(v2.viewer()).encode()
        self.assertEqual(feed.export(NOW, version=2, running=lambda: True), body_of(v2.sample()))
        response.read.return_value = json.dumps(general_viewer()).encode()
        self.assertEqual(feed.export(NOW, version=3, running=lambda: True), body_of(sample()))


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
        with self.assertRaises(ValueError, msg=mutate):
            feed.decode_v3(json.dumps(doc).encode(), now)

    def test_value_rejections(self):
        both = lambda path, value: ("job." + path, "recent.0." + path, value)  # noqa: E731
        cases = [
            ("version", 2), ("version", 4), ("version", True), ("seq", 0), ("seq", NOW + 601), ("seq", "1"),
            ("utc", "2026-01-01T00:00:60Z"), ("dispatch", "soak"), ("dispatch", "idle"), ("dispatch", None),
            ("job.kind", "other"), ("job.kind", 3), ("job.status", "paused"),
            ("job.unit", "widgets"), ("job.unit", None), ("job.unit", 1), ("job.unit", True),
            ("job.waveforms", 0), ("job.records", 0), ("job.outcome", {}),
            ("job.soak", {}), ("job.soak", 1), ("job.soak", False),
            ("job.soak.pass", 0), ("job.soak.pass", 100001), ("job.soak.pass", True), ("job.soak.pass", "3"),
            ("job.soak.pass", 3.0),
            ("job.soak.repeats", 0), ("job.soak.repeats", 100001), ("job.soak.repeats", "7"),
            ("job.soak.repeats", True),
            ("job.soak.yielded", 1), ("job.soak.yielded", "false"), ("job.soak.yielded", None),
            ("job.soak.stop", "until-removed"), ("job.soak.stop", None), ("job.soak.stop", {}),
            ("job.soak.stop", {"rule": "forever"}), ("job.soak.stop", {"rule": 1}),
            ("job.soak.stop", {"rule": "until-removed", "extra": 1}),
            ("job.soak.stop", {"rule": "passes"}), ("job.soak.stop", {"rule": "passes", "passes": 0}),
            ("job.soak.stop", {"rule": "passes", "passes": 100001}),
            ("job.soak.stop", {"rule": "passes", "passes": True}),
            ("job.soak.stop", {"rule": "passes", "passes": 3, "deadline": "2026-01-01T00:00:00Z"}),
            ("job.soak.stop", {"rule": "deadline"}),
            ("job.soak.stop", {"rule": "deadline", "deadline": 1767225600}),
            ("job.soak.stop", {"rule": "deadline", "deadline": "2026-01-01T00:00:60Z"}),
            ("job.soak.stop", {"rule": "deadline", "deadline": "2026-01-01 00:00:00Z"}),
            ("job.soak.stop", {"rule": "until-removed", "passes": 3}),
            ("recent.0.unit", "widgets"), ("recent.0.soak", {}), ("recent.1.unit", "base_cases"),
            ("recent.1.unit", "tasks"), ("recent.1.kind", "other"),
        ]
        for path, value in cases:
            with self.subTest(path=path, value=value):
                self.reject(lambda d, p=path, v=value: put(d, p, v))

    def test_recent_first_row_matches_job_including_unit_and_soak(self):
        for key, value in (("unit", "base_cases"), ("soak", None),
                           ("soak", {"pass": 2, "stop": {"rule": "until-removed"}, "repeats": 7,
                                     "yielded": False}),
                           ("title", "Another job"), ("kind", "replay"), ("issue", 8), ("verified", 41)):
            with self.subTest(key=key):
                self.reject(lambda d, k=key, v=value: put(d, "recent.0." + k, v))

    def test_pass_may_not_exceed_passes(self):
        doc = sample()
        for row in (doc["job"], doc["recent"][0]):
            row["soak"]["stop"] = {"rule": "passes", "passes": 3}
        feed.decode_v3(json.dumps(doc).encode(), NOW)  # equal is allowed
        for row in (doc["job"], doc["recent"][0]):
            row["soak"]["pass"] = 4
        with self.assertRaises(ValueError):
            feed.decode_v3(json.dumps(doc).encode(), NOW)
        other = sample()  # a recent row beyond its own stop rule
        other["recent"][1]["soak"] = {"pass": 2, "stop": {"rule": "passes", "passes": 1},
                                      "repeats": None, "yielded": False}
        with self.assertRaises(ValueError):
            feed.decode_v3(json.dumps(other).encode(), NOW)

    def test_deadline_at_most_366_days_after_utc(self):
        for deadline, ok in (("2027-01-02T00:00:00Z", True), ("2027-01-02T00:00:01Z", False),
                             ("2025-01-01T00:00:00Z", True), ("2026-01-01T00:00:00Z", True)):
            doc = sample()
            for row in (doc["job"], doc["recent"][0]):
                row["soak"]["stop"] = {"rule": "deadline", "deadline": deadline}
            if ok:
                feed.decode_v3(json.dumps(doc).encode(), NOW)
            else:
                with self.assertRaises(ValueError):
                    feed.decode_v3(json.dumps(doc).encode(), NOW)

    def test_yielded_only_while_open(self):
        doc = sample()
        for row in (doc["job"], doc["recent"][0]):
            row.update(status="completed", verified=96, finished="2026-01-01T00:00:00Z")
            row["soak"]["yielded"] = True
        doc["dispatch"] = "idle"
        doc["queue"].update(running=0, completed=6)
        doc["job"].update(assigned=0, received=0)
        with self.assertRaises(ValueError):
            feed.decode_v3(json.dumps(doc).encode(), NOW)
        for row in (doc["job"], doc["recent"][0]):
            row["soak"]["yielded"] = False
        feed.decode_v3(json.dumps(doc).encode(), NOW)
        recent = sample()  # a finished earlier soak row may not be yielded either
        recent["recent"][1]["soak"] = {"pass": 2, "stop": {"rule": "until-removed"}, "repeats": 7,
                                       "yielded": True}
        with self.assertRaises(ValueError):
            feed.decode_v3(json.dumps(recent).encode(), NOW)
        for status in ("running", "queued"):
            recent["recent"][1].update(status=status, verified=0, finished=None)
            recent["queue"].update(queued=int(status == "queued"), running=1 + int(status == "running"))
            feed.decode_v3(json.dumps(recent).encode(), NOW)

    def test_yielded_soak_as_the_job_needs_paused(self):
        doc = sample()
        for row in (doc["job"], doc["recent"][0]):
            row["soak"]["yielded"] = True
        for dispatch in ("active", "idle"):
            doc["dispatch"] = dispatch
            with self.assertRaises(ValueError):
                feed.decode_v3(json.dumps(doc).encode(), NOW)
        doc["dispatch"] = "paused"
        feed.decode_v3(json.dumps(doc).encode(), NOW)
        doc["recent"][0]["soak"]["yielded"] = False  # and still matches nothing else
        with self.assertRaises(ValueError):
            feed.decode_v3(json.dumps(doc).encode(), NOW)

    def test_legacy_kinds_use_their_own_unit(self):
        legacy = v2.viewer()
        legacy["yielded"] = 0
        doc = make(legacy)
        for kind, unit in (("matrix", "base_cases"), ("replay", "fixed_cases"), ("synthetic", "tasks")):
            for bad in set(feed.UNITS) - {unit}:
                row = copy.deepcopy(doc)
                row["recent"][1].update(kind=kind, unit=bad)
                with self.subTest(kind=kind, unit=bad), self.assertRaises(ValueError):
                    feed.decode_v3(json.dumps(row).encode(), NOW)
        for bad in ("fixed_cases", "tasks"):
            row = copy.deepcopy(doc)
            row["job"]["unit"] = row["recent"][0]["unit"] = bad
            with self.assertRaises(ValueError):
                feed.decode_v3(json.dumps(row).encode(), NOW)
        for unit in feed.UNITS:  # a general job may use any
            row = sample()
            row["job"]["unit"] = row["recent"][0]["unit"] = unit
            feed.decode_v3(json.dumps(row).encode(), NOW)

    def test_waves_and_counts(self):
        doc = sample()
        doc["job"].update(kind="replay", unit="fixed_cases", waveforms=40, records=80)
        doc["recent"][0].update(kind="replay", unit="fixed_cases")
        with self.assertRaises(ValueError):  # waves need a matrix or general job
            feed.decode_v3(json.dumps(doc).encode(), NOW)
        doc = sample()
        doc["job"]["last_wave"] = None
        with self.assertRaises(ValueError):
            feed.decode_v3(json.dumps(doc).encode(), NOW)
        doc = sample()
        doc["queue"].update(running=0, completed=6)  # recent running row needs a running count
        with self.assertRaises(ValueError):
            feed.decode_v3(json.dumps(doc).encode(), NOW)
        doc = sample()
        doc["recent"] = doc["recent"] * 3
        with self.assertRaises(ValueError):
            feed.decode_v3(json.dumps(doc).encode(), NOW)

    def test_structure_rejections(self):
        def drop(path):
            def go(doc):
                row = doc
                *keys, end = path.split(".")
                for key in keys:
                    row = row[int(key)] if key.isdigit() else row[key]
                del row[end]
            return go
        for path in ("job.unit", "job.soak", "recent.0.unit", "recent.0.soak", "job.soak.pass",
                     "job.soak.stop", "job.soak.repeats", "job.soak.yielded", "job.soak.stop.rule",
                     "dispatch", "waves"):
            with self.subTest(path=path):
                self.reject(drop(path))
        self.reject(lambda d: d["job"].update(extra=1))
        self.reject(lambda d: d["job"]["soak"].update(extra=1))
        self.reject(lambda d: d["recent"][0].update(extra=1))
        with self.assertRaises(ValueError):  # a repeated key
            feed.decode_v3(COMPACT.replace(b'"pass":3', b'"pass":3,"pass":3'), NOW)
        with self.assertRaises(ValueError):
            feed.decode_v3(COMPACT.replace(b'"seq":1767225600', b'"seq":NaN'), NOW)
        with self.assertRaises(ValueError):
            feed.decode_v3(b"[]", NOW)

    def test_titles_and_times_still_apply(self):
        for bad in ("a:b", "a  b", " a", "a-", "", "x" * 81, "<b>"):
            self.reject(lambda d, v=bad: (put(d, "job.title", v), put(d, "recent.0.title", v)))
        self.reject(lambda d: put(d, "job.started", "2026-01-01T00:00:01Z"))
        self.reject(lambda d: put(d, "job.finished", "2025-12-31T23:00:00Z"))

    def test_decode_any_picks_by_claimed_version(self):
        self.assertEqual(feed.decode_any(FIXTURE.read_bytes(), NOW)["version"], 3)
        self.assertEqual(feed.decode_any(v2.FIXTURE.read_bytes(), NOW)["version"], 2)
        self.assertEqual(feed.decode_any(v1tests.FIXTURE.read_bytes(), NOW)["version"], 1)
        with self.assertRaises(ValueError):
            feed.decode_any(COMPACT.replace(b'"version":3', b'"version":4'), NOW)


class Files(unittest.TestCase):
    @patch.object(feed.time, "time", return_value=NOW)
    def test_v3_outbox_is_separate(self, _):
        with tempfile.TemporaryDirectory() as folder:
            box = Path(folder)
            feed.save(v2.FIXTURE.read_bytes(), box, feed.V2_FILE)
            feed.save(FIXTURE.read_bytes(), box, feed.V3_FILE)
            self.assertEqual((box / "cluster-watch-v3.json").read_bytes(), FIXTURE.read_bytes())
            self.assertEqual((box / "cluster-watch-v3.json").stat().st_mode & 0o777, 0o600)
            self.assertEqual(sorted(p.name for p in box.iterdir()),
                             ["cluster-watch-v2.json", "cluster-watch-v3.json"])
            with self.assertRaises(ValueError):
                feed.save(b'{"untrusted":"PRIVATE"}', box, feed.V3_FILE)

    @patch.object(feed.time, "time", return_value=NOW)
    def test_main_version_3(self, _):
        with tempfile.TemporaryDirectory() as folder:
            with patch.object(feed, "export", return_value=FIXTURE.read_bytes()) as export, \
                    patch.object(sys, "argv", ["public_feed.py", "--version", "3", "--outbox", folder]):
                feed.main()
            export.assert_called_once_with(version=3, dropped=[])
            self.assertEqual([p.name for p in Path(folder).iterdir()], ["cluster-watch-v3.json"])
        out = io.StringIO()
        with patch.object(sys, "argv", ["public_feed.py", "--check"]), \
                patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(FIXTURE.read_bytes()))), \
                contextlib.redirect_stdout(out):
            feed.main()
        self.assertEqual(out.getvalue(), "Valid Cluster watch v3 snapshot.\n")
        with patch.object(sys, "argv", ["public_feed.py", "--version", "5"]), self.assertRaises(SystemExit):
            feed.main()


class Publisher(pubtests.Case):
    def setUp(self):
        super().setUp()
        self.file = self.box / "cluster-watch-v3.json"
        self.file.write_bytes(FIXTURE.read_bytes())

    def test_sends_the_v3_file_unchanged_with_its_own_state(self):
        self.state = None
        with pubtests.Stub([(200, '{"stored": true}')]) as stub:
            self.assertEqual(self.go(stub.url), pub.OK)
        self.assertEqual(stub.seen[0][2], FIXTURE.read_bytes())
        self.assertEqual(json.loads((self.box / "publish-state-v3.json").read_text())["acked"], NOW)
        self.assertFalse((self.box / "publish-state.json").exists())
        self.assertFalse((self.box / "publish-state-v2.json").exists())

    def test_v3_rejection_is_recorded_and_not_resent(self):
        self.state = None
        with pubtests.Stub([(400, "soak: breaks its rules")]) as stub:
            self.assertEqual(self.go(stub.url), pub.REJECTED)
            self.assertEqual(self.go(stub.url), pub.OK)
            self.assertEqual(len(stub.seen), 1)
        self.assertEqual(json.loads((self.box / "publish-state-v3.json").read_text())["rejected"], [NOW])

    def test_invalid_v3_is_refused_without_sending(self):
        doc = sample()
        doc["job"]["soak"]["pass"] = 0
        self.file.write_bytes(json.dumps(doc).encode())
        with pubtests.Stub([(200, "{}")]) as stub:
            self.assertEqual(self.go(stub.url), pub.REFUSED)
        self.assertEqual(stub.seen, [])

    def test_oversize_v3_is_refused(self):
        self.file.write_bytes(FIXTURE.read_bytes().ljust(feed.MAX_BYTES_V3 + 1, b" "))
        with pubtests.Stub([(200, "{}")]) as stub:
            self.assertEqual(self.go(stub.url), pub.REFUSED)
        self.assertEqual(stub.seen, [])


if __name__ == "__main__":
    unittest.main()

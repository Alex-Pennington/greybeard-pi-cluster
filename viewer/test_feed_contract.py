"""Run the producer's output through the site's own validator, when the site's repo is present.

The receiver (alphaapp/cluster.py on the site's cluster-watch branch) is read with git into the
ignored local/contract directory at test time. It is never committed here. Without that repo or
file the tests skip with a reason.
"""
import copy
import importlib
import importlib.util
import io
import json
from pathlib import Path
import sqlite3
import shutil
import subprocess
import sys
import tarfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import public_feed as feed
import test_public_feed as helpers
import test_public_feed_v2 as v2
import test_public_feed_v3 as v3
import test_public_feed_v4 as v4
import test_public_feed_v5 as v5
import test_public_feed_v6 as v6
import test_public_feed_v7 as v7
import test_public_feed_heal as heal

SITE = Path.home() / "greybeard-marscomap"
REFS = ("origin/feat/cluster-watch", "feat/cluster-watch")
CACHE = HERE.parent / "local" / "contract"


def load_receiver(refs=REFS, name="site_cluster.py", marker=None):
    """Import alphaapp.cluster from a git archive of the site's alphaapp package at ref.

    With a marker, a ref whose cluster.py lacks the marker is passed over for the next ref.
    """
    if not (SITE / ".git").exists():
        return None, "the site repository is not present"
    for ref in refs:
        done = subprocess.run(["git", "-C", str(SITE), "archive", ref, "alphaapp"],
                              capture_output=True, timeout=60)
        if done.returncode != 0:
            continue
        root = CACHE / name[:-3]
        if root.exists():
            shutil.rmtree(root)
        root.mkdir(parents=True)
        with tarfile.open(fileobj=io.BytesIO(done.stdout)) as archive:
            try:
                archive.extractall(root, filter="data")
            except TypeError:  # Python before 3.12 has no filter argument
                archive.extractall(root)
        source = (root / "alphaapp" / "cluster.py").read_bytes()
        if marker is not None and marker.encode() not in source:
            continue
        (CACHE / name).write_bytes(source)
        for key in [k for k in sys.modules if k == "alphaapp" or k.startswith("alphaapp.")]:
            del sys.modules[key]
        sys.path.insert(0, str(root))
        try:
            module = importlib.import_module("alphaapp.cluster")
        except Exception as error:  # needs app context or other imports
            return None, "the receiver does not import (%s)" % type(error).__name__
        finally:
            sys.path.remove(str(root))
            for key in [k for k in sys.modules if k == "alphaapp" or k.startswith("alphaapp.")]:
                del sys.modules[key]
        return module, ""
    return None, "alphaapp/cluster.py is on none of %s" % ", ".join(refs)


SITE_MODULE, WHY = load_receiver()
REFS_V2 = ("origin/feat/cluster-watch-v2", "feat/cluster-watch-v2")
SITE_V2, WHY_V2 = load_receiver(REFS_V2, "site_cluster_v2.py")
if SITE_V2 is not None and "dispatch" not in Path(CACHE / "site_cluster_v2.py").read_text():
    SITE_V2, WHY_V2 = None, "the site's cluster.py on %s has no version 2 yet" % " or ".join(REFS_V2)
REFS_V3 = ("origin/feat/cluster-watch-v3", "feat/cluster-watch-v3")
SITE_V3, WHY_V3 = load_receiver(REFS_V3, "site_cluster_v3.py", "soak")
if SITE_V3 is None and not WHY_V3.startswith(("the site repository", "the receiver")):
    WHY_V3 = "the site's cluster.py on %s has no version 3 yet" % " or ".join(REFS_V3)
REFS_V4 = ("origin/feat/cluster-watch-v4", "feat/cluster-watch-v4")
SITE_V4, WHY_V4 = load_receiver(REFS_V4, "site_cluster_v4.py", "x86")
if SITE_V4 is None and not WHY_V4.startswith(("the site repository", "the receiver")):
    WHY_V4 = "the site's cluster.py on %s has no version 4 yet" % " or ".join(REFS_V4)
REFS_V5 = ("origin/feat/cluster-watch-v5", "feat/cluster-watch-v5")
SITE_V5, WHY_V5 = load_receiver(REFS_V5, "site_cluster_v5.py", "throughput")
if SITE_V5 is None and not WHY_V5.startswith(("the site repository", "the receiver")):
    WHY_V5 = "the site's cluster.py on %s has no version 5 yet" % " or ".join(REFS_V5)


# The site's version 6 receiver, pinned: greybeard-marscomap feat/cluster-watch-v6 at 0096151.
REFS_V6 = ("0096151", "origin/feat/cluster-watch-v6", "feat/cluster-watch-v6")
SITE_V6, WHY_V6 = load_receiver(REFS_V6, "site_cluster_v6.py", "interrupted")
if SITE_V6 is None and not WHY_V6.startswith(("the site repository", "the receiver")):
    WHY_V6 = "the site's cluster.py on %s has no version 6 yet" % " or ".join(REFS_V6)


# The site's version 7 receiver, pinned: greybeard-marscomap feat/cluster-watch-v7 at 88b9e57.
REFS_V7 = ("844a3ec", "origin/feat/cluster-watch-v7", "feat/cluster-watch-v7")
SITE_V7, WHY_V7 = load_receiver(REFS_V7, "site_cluster_v7.py", "primaries")
if SITE_V7 is None and not WHY_V7.startswith(("the site repository", "the receiver")):
    WHY_V7 = "the site's cluster.py on %s has no version 7 yet" % " or ".join(REFS_V7)


def needs_twenty(module):
    """Skip a test that sends 20 recent rows to a receiver that still caps recent[] at 5 (a pre-70b4682 ref)."""
    old = module is not None and getattr(module, "RECENT_MAX", 5) < 20
    return unittest.skipIf(old, "the receiver on the configured ref caps recent[] below 20 rows; use origin/main")


def needs_failed_unstarted(module):
    """Skip a test that sends a failed, never-started row to a receiver from before it accepted one (before 321d07f)."""
    old = module is not None and "unless the job failed" not in Path(module.__file__).read_text()
    return unittest.skipIf(old, "the receiver on the configured ref refuses a finish without a start; use origin/main")


@unittest.skipIf(SITE_MODULE is None, WHY)
class ContractTest(unittest.TestCase):
    def accepts(self, body, now):
        site = SITE_MODULE
        site.validate(site.parse(body), now)
        db = sqlite3.connect(":memory:")
        site.ensure(db)
        self.assertEqual(site.ingest(db, body, now), (True, json.loads(body)["seq"]))
        self.assertEqual(site.ingest(db, body, now)[0], False)

    def test_fixture(self):
        self.accepts(helpers.FIXTURE.read_bytes(), helpers.NOW)

    def test_producer_output(self):
        doc = feed.project(helpers.local(), helpers.NOW)
        body = json.dumps(doc, separators=(",", ":"), allow_nan=False, sort_keys=True).encode() + b"\n"
        self.assertEqual(feed.decode(body, helpers.NOW), doc)
        self.accepts(body, helpers.NOW)

    def test_producer_job_states(self):
        for job in (None, "synthetic", "replay"):
            data = helpers.local()
            if job is None:
                data["job"] = None
                data["waves"] = []
                data["queue"].update(running=0, queued=0, completed=0, failed=0)
            elif job == "synthetic":
                data["job"].update(issue=None, unit="tasks", waveforms=None, records=None)
            else:
                data["job"].update(issue=5, unit="cases", waveforms=data["job"]["completed"],
                                   records=data["job"]["completed"] * 2)
                data["waves"] = []
            doc = feed.project(data, helpers.NOW)
            self.accepts(json.dumps(doc, separators=(",", ":"), sort_keys=True).encode(), helpers.NOW)


@unittest.skipIf(SITE_V2 is None, WHY_V2)
class ContractV2Test(unittest.TestCase):
    """Version 2 bodies through the site's own validator, once its branch carries version 2."""

    def accepts(self, body, now):
        site = SITE_V2
        site.validate(site.parse(body), now)
        db = sqlite3.connect(":memory:")
        site.ensure(db)
        self.assertEqual(site.ingest(db, body, now), (True, json.loads(body)["seq"]))

    def rejects(self, body, now):
        with self.assertRaises(Exception):
            SITE_V2.validate(SITE_V2.parse(body), now)

    @needs_twenty(SITE_V2)
    def test_twenty_recent_rows_are_accepted_and_twenty_one_refused(self):
        doc = v2.worst_doc()
        self.assertEqual(len(doc["recent"]), 20)
        self.accepts(v2.body_of(doc), v2.NOW)
        doc["recent"].append(dict(doc["recent"][1]))
        doc["queue"]["failed"] += 1
        with self.assertRaises(ValueError):
            feed.decode_v2(v2.body_of(doc), v2.NOW)
        self.rejects(v2.body_of(doc), v2.NOW)

    def test_fixture(self):
        self.accepts(v2.FIXTURE.read_bytes(), v2.NOW)

    @needs_failed_unstarted(SITE_V2)
    def test_a_failed_row_that_never_started_is_accepted(self):
        doc = v2.sample()
        doc["queue"]["failed"] += 1
        doc["recent"][1].update(status="failed", verified=3, started=None, finished="2025-12-31T21:59:59Z")
        self.accepts(v2.body_of(doc), v2.NOW)

    def test_producer_states(self):
        completed = v2.completed_matrix()
        empty = v2.viewer()
        empty.update(job=None, waves=[], recent=[], queue=dict(queued=0, running=0, completed=0, failed=0))
        for data, running in ((v2.viewer(), True), (v2.viewer(), False), (completed, True), (empty, True)):
            doc = feed.project_v2(data, v2.NOW, lambda: running)
            self.accepts(v2.body_of(doc), v2.NOW)


@unittest.skipIf(SITE_V3 is None, WHY_V3)
class ContractV3Test(unittest.TestCase):
    """Version 3 bodies through the site's own validator, once its branch carries version 3."""

    def accepts(self, body, now):
        site = SITE_V3
        site.validate(site.parse(body), now)
        db = sqlite3.connect(":memory:")
        site.ensure(db)
        self.assertEqual(site.ingest(db, body, now), (True, json.loads(body)["seq"]))

    def rejects(self, body, now):
        with self.assertRaises(Exception):
            SITE_V3.validate(SITE_V3.parse(body), now)

    @needs_twenty(SITE_V3)
    def test_twenty_recent_rows_are_accepted_and_twenty_one_refused(self):
        doc = v3.Sizes().worst()
        self.assertEqual(len(doc["recent"]), 20)
        self.accepts(v3.body_of(doc), v3.NOW)
        doc["recent"].append(dict(doc["recent"][1]))
        doc["queue"]["failed"] += 1
        with self.assertRaises(ValueError):
            feed.decode_v3(v3.body_of(doc), v3.NOW)
        self.rejects(v3.body_of(doc), v3.NOW)

    def test_fixture(self):
        self.accepts(v3.FIXTURE.read_bytes(), v3.NOW)

    @needs_failed_unstarted(SITE_V3)
    def test_a_failed_row_that_never_started_is_accepted_and_other_unstarted_rows_refused(self):
        data = heal.ledger(heal.unstarted_failed(), queue=dict(queued=0, running=1, completed=5, failed=1))
        doc = feed.project_v3(data, v3.NOW, lambda: True, [])
        self.assertIsNone(doc["recent"][1]["started"])
        self.accepts(v3.body_of(doc), v3.NOW)
        for status in ("completed", "running"):
            doc["recent"][1].update(status=status, verified=4 if status == "completed" else 0)
            doc["queue"].update(failed=0, **{status: doc["queue"][status] + 1})
            body = v3.body_of(doc)
            with self.assertRaises(ValueError):
                feed.decode_v3(body, v3.NOW)
            self.rejects(body, v3.NOW)
            doc["queue"][status] -= 1

    def test_unexportable_rows_still_yield_a_snapshot_the_site_accepts(self):
        for data in heal.broken_ledgers():
            dropped = []
            doc = feed.project_v3(data, v3.NOW, lambda: True, dropped)
            self.assertTrue(dropped)
            self.accepts(v3.body_of(doc), v3.NOW)

    def test_producer_states(self):
        yielded = v3.general_viewer(status="queued", soak_info=v3.soak_info(yielded=True))
        yielded["job"].update(assigned=0, received=0)
        yielded["queue"].update(running=0, queued=1)
        yielded["yielded"] = 1
        preempt = v3.legacy_viewer()
        preempt["recent"].insert(1, v3.general_row(status="queued", soak_info=v3.soak_info(yielded=True)))
        preempt["queue"].update(running=1, queued=1)
        preempt["yielded"] = 1
        completed = v2.completed_matrix()
        completed["yielded"] = 0
        empty = v3.legacy_viewer()
        empty.update(job=None, waves=[], recent=[], queue=dict(queued=0, running=0, completed=0, failed=0))
        stops = [v3.general_viewer(soak_info=v3.soak_info(stop=stop))
                 for stop in ({"passes": 3}, {"until": v3.NOW + 86400}, {"until": v3.NOW - 86400})]
        cases = [(v3.general_viewer(), True), (v3.general_viewer(soak=False), True), (yielded, True),
                 (preempt, True), (v3.legacy_viewer(), False), (completed, True), (empty, True)]
        for data, running in cases + [(d, True) for d in stops]:
            doc = feed.project_v3(data, v3.NOW, lambda: running)
            self.accepts(v3.body_of(doc), v3.NOW)

    def test_the_sites_rules_refuse_what_ours_refuses(self):
        def mutate(change):
            doc = v3.sample()
            change(doc)
            return json.dumps(doc).encode()

        def rows(doc):
            return (doc["job"], doc["recent"][0])

        def yielded(doc):
            for row in rows(doc):
                row["soak"]["yielded"] = True

        def over_passes(doc):
            for row in rows(doc):
                row["soak"].update({"pass": 4, "stop": {"rule": "passes", "passes": 3}})

        def far_deadline(doc):
            for row in rows(doc):
                row["soak"]["stop"] = {"rule": "deadline", "deadline": "2027-01-02T00:00:01Z"}

        def finished_yield(doc):
            for row in rows(doc):
                row.update(status="completed", verified=96, finished="2026-01-01T00:00:00Z")
                row["soak"]["yielded"] = True
            doc.update(dispatch="idle")
            doc["queue"].update(running=0, completed=6)
            doc["job"].update(assigned=0, received=0)

        def drift(doc):
            doc["recent"][0]["soak"]["pass"] = 2

        def legacy_unit(doc):
            doc["recent"][1]["unit"] = "tasks"

        for change in (yielded, over_passes, far_deadline, finished_yield, drift, legacy_unit):
            with self.subTest(change=change.__name__):
                body = mutate(change)
                with self.assertRaises(ValueError):
                    feed.decode_v3(body, v3.NOW)
                self.rejects(body, v3.NOW)


@unittest.skipIf(SITE_V4 is None, WHY_V4)
class ContractV4Test(unittest.TestCase):
    """Version 4 bodies through the site's own validator, once its branch carries version 4."""

    def accepts(self, body, now):
        site = SITE_V4
        site.validate(site.parse(body), now)
        db = sqlite3.connect(":memory:")
        site.ensure(db)
        self.assertEqual(site.ingest(db, body, now), (True, json.loads(body)["seq"]))

    def rejects(self, body, now):
        with self.assertRaises(Exception):
            SITE_V4.validate(SITE_V4.parse(body), now)

    @needs_twenty(SITE_V4)
    def test_twenty_recent_rows_are_accepted_and_twenty_one_refused(self):
        doc = v4.Sizes().worst()
        self.assertEqual(len(doc["recent"]), 20)
        self.accepts(v4.body_of(doc), v4.NOW)
        doc["recent"].append(dict(doc["recent"][1]))
        doc["queue"]["failed"] += 1
        with self.assertRaises(ValueError):
            feed.decode_v4(v4.body_of(doc), v4.NOW)
        self.rejects(v4.body_of(doc), v4.NOW)

    def test_fixture(self):
        self.accepts(v4.FIXTURE.read_bytes(), v4.NOW)

    @needs_failed_unstarted(SITE_V4)
    def test_a_failed_row_that_never_started_is_accepted(self):
        data = heal.ledger(heal.unstarted_failed(), queue=dict(queued=0, running=1, completed=5, failed=1))
        doc = feed.project_v4(data, v4.NOW, lambda: True, [])
        self.assertIsNone(doc["recent"][1]["started"])
        self.accepts(v4.body_of(doc), v4.NOW)
        doc["recent"][1].update(status="completed", verified=4)
        doc["queue"].update(failed=0, completed=doc["queue"]["completed"] + 1)
        with self.assertRaises(ValueError):
            feed.decode_v4(v4.body_of(doc), v4.NOW)
        self.rejects(v4.body_of(doc), v4.NOW)

    def test_unexportable_rows_still_yield_a_snapshot_the_site_accepts(self):
        for data in heal.broken_ledgers():
            dropped = []
            doc = feed.project_v4(data, v4.NOW, lambda: True, dropped)
            self.assertTrue(dropped)
            self.accepts(v4.body_of(doc), v4.NOW)

    def test_producer_states(self):
        host, group = v4.host, v4.group
        cases = [v4.MUNIN_READY, group(), group(host("a", "disabled"), host("b", "disabled")),
                 group(host("a", "offline"), host("b", "offline")), group(host("a", "stale", 4, 5000)),
                 group(host("a", "ready", 3, 9), host("b", "held", 2, 7), host("c", "pending", 1, 1)),
                 group(available=False), None]
        for case in cases:
            with self.subTest(case=str(case)[:50]):
                self.accepts(v4.body_of(v4.make(v4.viewer(case))), v4.NOW)

    @needs_twenty(SITE_V4)
    def test_worst_case_is_accepted(self):
        self.accepts(v4.body_of(v4.Sizes().worst()), v4.NOW)

    def test_the_sites_rules_refuse_what_ours_refuses(self):
        def mutate(change):
            doc = v4.sample()
            change(doc)
            return json.dumps(doc).encode()

        changes = [lambda d: d.pop("x86"), lambda d: d["x86"].update(slots_cap=0),
                   lambda d: d["x86"].update(slots_cap=17), lambda d: d["x86"].update(slots_ready=0),
                   lambda d: d["x86"]["hosts"].update(disabled=64),
                   lambda d: d["x86"]["hosts"].update(ready=65), lambda d: d["x86"].update(oldest_probe_s=604801),
                   lambda d: d["x86"].update(extra=1), lambda d: d["x86"]["hosts"].pop("stale"),
                   lambda d: d["x86"].update(hosts=dict(v4.hosts(ready=0, offline=1, disabled=0)),
                                             slots_ready=0, slots_cap=1)]
        for index, change in enumerate(changes):
            with self.subTest(change=index):
                body = mutate(change)
                with self.assertRaises(ValueError):
                    feed.decode_v4(body, v4.NOW)
                self.rejects(body, v4.NOW)


@unittest.skipIf(SITE_V5 is None, WHY_V5)
class ContractV5Test(unittest.TestCase):
    """Version 5 bodies through the site's own validator, once its branch carries version 5."""

    def accepts(self, body, now):
        site = SITE_V5
        site.validate(site.parse(body), now)
        db = sqlite3.connect(":memory:")
        site.ensure(db)
        self.assertEqual(site.ingest(db, body, now), (True, json.loads(body)["seq"]))

    def rejects(self, body, now):
        with self.assertRaises(Exception):
            SITE_V5.validate(SITE_V5.parse(body), now)

    def test_fixture(self):
        self.accepts(v5.FIXTURE.read_bytes(), v5.NOW)

    @needs_twenty(SITE_V5)
    def test_worst_case_is_accepted_compact(self):
        doc = v5.Sizes().worst()
        self.assertLessEqual(len(v5.body_of(doc)), 16384)
        self.accepts(v5.body_of(doc), v5.NOW)

    def test_producer_states(self):
        top = [1000000] * 24
        cases = [v5.raw(), None, v5.raw(checked=[0] * 24, failed=[0] * 24), v5.raw(checked=top, failed=top),
                 v5.raw(hour=v5.NOW - 3600), v5.raw(checked=[2000000] + v5.CHECKED[1:])]  # the last heals to null
        for case in cases:
            with self.subTest(case=str(case)[:50]):
                doc = v5.make(v5.viewer(case))
                self.accepts(v5.body_of(doc), v5.NOW)

    def test_the_hour_on_the_clock_edges(self):
        # The site's rules for the hour, at the producer's own edges: on the hour, an hour back, one second over.
        for utc, hour, ok in ((v5.NOW, v5.NOW, True), (v5.NOW + 3599, v5.NOW, True), (v5.NOW + 3600, v5.NOW, True),
                              (v5.NOW + 3601, v5.NOW, False), (v5.NOW, v5.NOW + 3600, False)):
            with self.subTest(utc=utc, hour=hour):
                doc = v5.sample()
                doc.update(seq=utc, utc=feed.stamp_of(utc))
                doc["throughput"]["hour"] = feed.stamp_of(hour)
                if not ok:
                    self.rejects(json.dumps(doc).encode(), utc)
                    continue
                try:
                    SITE_V5.validate(SITE_V5.parse(json.dumps(doc).encode()), utc)
                except Exception as error:
                    self.fail("the site refused a valid hour: %s" % error)

    def test_unexportable_rows_still_yield_a_snapshot_the_site_accepts(self):
        for data in heal.broken_ledgers():
            dropped = []
            data["throughput"] = v5.raw()
            doc = feed.project_v5(data, v5.NOW, lambda: True, dropped)
            self.assertTrue(dropped)
            self.accepts(v5.body_of(doc), v5.NOW)

    def test_the_sites_rules_refuse_what_ours_refuses(self):
        def mutate(change):
            doc = v5.sample()
            change(doc)
            return json.dumps(doc).encode()

        changes = [lambda d: d.pop("throughput"), lambda d: d["throughput"].update(extra=1),
                   lambda d: d["throughput"].pop("failed"), lambda d: d["throughput"]["checked"].pop(),
                   lambda d: d["throughput"]["failed"].append(0),
                   lambda d: d["throughput"].update(hour="2026-01-01T00:30:00Z"),
                   lambda d: d["throughput"].update(hour="2026-01-01T01:00:00Z"),
                   lambda d: d["throughput"].update(hour="2025-12-31T22:00:00Z"),
                   lambda d: d["throughput"]["checked"].__setitem__(0, 1000001),
                   lambda d: d["throughput"]["checked"].__setitem__(0, -1),
                   lambda d: d["throughput"]["failed"].__setitem__(0, True),
                   lambda d: d["throughput"]["failed"].__setitem__(0, 1.0),
                   lambda d: d.update(version=4)]
        for index, change in enumerate(changes):
            with self.subTest(change=index):
                body = mutate(change)
                with self.assertRaises(ValueError):
                    feed.decode_v5(body, v5.NOW)
                self.rejects(body, v5.NOW)



@unittest.skipIf(SITE_V6 is None, WHY_V6)
class ContractV6Test(unittest.TestCase):
    """Version 6 bodies through the site's own validator at the pinned ref, and the older bodies
    through the older validators."""

    def accepts(self, body, now):
        site = SITE_V6
        site.validate(site.parse(body), now)
        db = sqlite3.connect(":memory:")
        site.ensure(db)
        self.assertEqual(site.ingest(db, body, now), (True, json.loads(body)["seq"]))

    def rejects(self, body, now, module=None):
        site = module or SITE_V6
        with self.assertRaises(Exception):
            site.validate(site.parse(body), now)

    def test_fixture(self):
        self.accepts(v6.FIXTURE.read_bytes(), v6.NOW)

    def test_projection_states(self):
        running = v6.v3.general_viewer(soak=False)
        running["queue"] = dict(queued=0, running=1, completed=5, failed=0, interrupted=1)
        running["recent"].insert(1, v6.stopped())
        running["throughput"], running["x86"] = v5.raw(), v4.MUNIN_READY
        yielded = v6.viewer(rows=[v6.stopped(soak=True, soak_info=v3.soak_info(yielded=True))])
        for name, data in (("interrupted job", v6.viewer()), ("running beside interrupted", running),
                           ("never started", v6.viewer(rows=[v6.stopped(started=None, completed=0)])),
                           ("soak pass", yielded)):
            with self.subTest(name=name):
                self.accepts(v6.body_of(v6.make(data)), v6.NOW)

    def test_two_running_requests_one_per_lane_are_accepted_by_every_receiver_that_shows_jobs(self):
        data = v3.general_viewer(soak=False)
        data["queue"] = dict(queued=0, running=2, completed=5, failed=0, interrupted=0)
        data["recent"].insert(1, v3.general_row(soak=False, soak_info=None, issue=19, started=v6.NOW - 3000,
                                                title="mars-suite/kg7hf-110a-x86", completed=7, total=4752))
        data["throughput"], data["x86"] = v5.raw(), v4.MUNIN_READY
        body6 = v6.body_of(feed.project_v6(data, v6.NOW, lambda: True))
        body5 = v6.body_of(feed.project_v5(data, v6.NOW, lambda: True))
        self.assertEqual(json.loads(body6)["queue"]["running"], 2)
        self.accepts(body6, v6.NOW)
        SITE_V6.validate(SITE_V6.parse(body5), v6.NOW)
        if SITE_V5 is not None:
            SITE_V5.validate(SITE_V5.parse(body5), v6.NOW)

    def test_dispatch_idle_and_paused_both_accepted_active_refused(self):
        for dispatch, ok in (("idle", True), ("paused", True), ("active", False)):
            doc = v6.sample()
            doc["dispatch"] = dispatch
            body = json.dumps(doc).encode()
            with self.subTest(dispatch=dispatch):
                if ok:
                    SITE_V6.validate(SITE_V6.parse(body), v6.NOW)
                    feed.decode_v6(body, v6.NOW)
                else:
                    self.rejects(body, v6.NOW)
                    with self.assertRaises(ValueError):
                        feed.decode_v6(body, v6.NOW)

    def test_worst_case_is_accepted_compact(self):
        doc = v6.sample()
        row = doc["recent"][0]
        doc["recent"] = [dict(row, title="A" * 80) for _ in range(feed.MAX_RECENT)]
        doc["job"]["title"] = "A" * 80
        doc["queue"].update(interrupted=100000, completed=100000, failed=100000)
        body = v6.body_of(doc)
        self.assertLessEqual(len(body), 16384)
        self.accepts(body, v6.NOW)

    def test_the_sites_rules_refuse_what_ours_refuses(self):
        def both(change):
            def apply(doc):
                change(doc)
                for row in (doc["job"], doc["recent"][0]):
                    for key in ("finished", "started"):
                        row[key] = doc["job"][key]
            return apply

        changes = [lambda d: d["queue"].pop("interrupted"),
                   lambda d: d["queue"].update(interrupted=-1),
                   lambda d: d["queue"].update(interrupted=100001),
                   lambda d: d["queue"].update(interrupted=0),
                   both(lambda d: d["job"].update(finished=None)),
                   both(lambda d: d["job"].update(started=None, finished=None)),
                   both(lambda d: d["job"].update(finished=feed.stamp_of(v6.NOW - 7200))),
                   both(lambda d: d["job"].update(finished=feed.stamp_of(v6.NOW + 1))),
                   lambda d: d.update(dispatch="active"),
                   lambda d: d.update(version=5)]
        for index, change in enumerate(changes):
            with self.subTest(change=index):
                doc = v6.sample()
                change(doc)
                body = json.dumps(doc).encode()
                with self.assertRaises(ValueError):
                    feed.decode_v6(body, v6.NOW)
                self.rejects(body, v6.NOW)

    def test_interrupted_is_refused_on_versions_1_to_5(self):
        for number, module, fixture, decode in (
                (5, SITE_V6, v5.sample(), feed.decode_v5), (4, SITE_V6, v4.sample(), feed.decode_v4),
                (3, SITE_V6, v3.sample(), feed.decode_v3), (2, SITE_V6, v2.sample(), feed.decode_v2),
                (1, SITE_V6, json.loads((HERE / "public-v1.json.example").read_text()), feed.decode)):
            for where, change in (("queue key", lambda d: d["queue"].update(interrupted=0)),
                                  ("status", lambda d: (d["recent"][0] if "recent" in d else d["job"]).update(
                                      status="interrupted"))):
                with self.subTest(version=number, where=where):
                    doc = copy.deepcopy(fixture)
                    change(doc)
                    body = json.dumps(doc).encode()
                    self.rejects(body, v6.NOW, module)
                    with self.assertRaises(ValueError):
                        decode(body, v6.NOW)

    def test_our_older_output_still_passes_the_older_validators(self):
        for number, site, fixture in ((3, SITE_V3, v3.FIXTURE), (4, SITE_V4, v4.FIXTURE), (5, SITE_V5, v5.FIXTURE)):
            if site is None:
                continue
            with self.subTest(version=number):
                body = fixture.read_bytes()
                site.validate(site.parse(body), v6.NOW)
                SITE_V6.validate(SITE_V6.parse(body), v6.NOW)    # the new receiver still takes v3 to v5
        data = v6.viewer(rows=[v6.stopped(started=None)])
        data["queue"] = dict(queued=0, running=0, completed=5, failed=0, interrupted=2)
        body = v6.body_of(v6.make5(data))                          # v5 of a ledger holding interrupted work
        self.assertNotIn(b"interrupted", body)
        feed.decode_v5(body, v6.NOW)
        if SITE_V5 is not None:
            SITE_V5.validate(SITE_V5.parse(body), v6.NOW)
        SITE_V6.validate(SITE_V6.parse(body), v6.NOW)


@unittest.skipIf(SITE_V7 is None, WHY_V7)
class ContractV7Test(unittest.TestCase):
    """Version 7 bodies through the site's own receiver at the pinned ref: stored, and drawn on a page its
    public rules do not hold."""

    BLOCKS = ("counts", "soaks", "runs", "workloads", "x86", "throughput")

    def accepts(self, body, now=v7.NOW):
        db = sqlite3.connect(":memory:")
        SITE_V7.ensure(db)
        self.assertEqual(SITE_V7.ingest(db, body, now), (True, json.loads(body)["seq"]))
        self.assertEqual(SITE_V7.latest(db), json.loads(body))
        page = SITE_V7.render(db, now)
        self.assertEqual(SITE_V7.held(page), [])
        if json.loads(body)["version"] == 7:
            # render() hides a page that breaks a public rule behind fixed titles, so hold the plain
            # drawing of the snapshot to the rules as well.
            drawn = SITE_V7._built(SITE_V7._Page7(*SITE_V7.latest_with_received(db), now))
            self.assertEqual(SITE_V7.held(drawn), [])
            self.assertEqual(page.html, drawn.html)
        return page.html

    def rejects(self, body, now=v7.NOW):
        with self.assertRaises(ValueError):
            SITE_V7.validate(SITE_V7.parse(body), now)

    def ours_and_theirs(self, doc):
        feed.validate_v7(doc, v7.NOW)
        return self.accepts(v7.body_of(doc))

    def test_the_contracts_example(self):
        self.accepts(v7.FIXTURE.read_bytes())

    def test_the_hour_window_on_both_sides(self):
        hour = v7.NOW
        self.assertEqual(hour % 3600, 0)
        # utc moves and the hour stays on the clock: (hour - utc in seconds, taken)
        for ahead, ok in ((2, True), (-3605, True), (600, True), (601, False), (-4200, True), (-4201, False)):
            utc = hour - ahead
            with self.subTest(hour_minus_utc=ahead):
                data = v7.source()
                data.update(generated_at=utc, counts=None, lanes=None, soaks=None, runs=None, workloads=None)
                data["throughput"]["hour"] = hour
                made = feed.project_v7(data, utc, lambda: True)
                self.assertEqual(made["throughput"] is not None, ok)
                doc = dict(made, throughput=dict(data["throughput"], hour=feed.stamp_of(hour)))
                if ok:
                    self.assertEqual(made["throughput"], doc["throughput"])
                    feed.validate_v7(made, utc)
                    self.accepts(v7.body_of(made), utc)
                else:
                    with self.assertRaises(ValueError):
                        feed.validate_v7(doc, utc)
                    with self.assertRaisesRegex(ValueError, "throughput.hour"):
                        SITE_V7.validate(SITE_V7.parse(v7.body_of(doc)), utc)

    def test_the_page_tells_unread_x86_from_none_designated(self):
        unread = v7.make(dict(v7.source(), x86=dict(available=False)))
        none = v7.make(dict(v7.source(), x86=dict(available=True, hosts=[])))
        self.assertIsNone(unread["x86"])
        self.assertEqual(sum(none["x86"]["hosts"].values()), 0)
        pages = [self.ours_and_theirs(unread), self.ours_and_theirs(none)]
        self.assertNotEqual(*pages)
        self.assertNotIn("None designated.", pages[0])
        self.assertIn('<p class="cw-hint">None designated.</p>', pages[1])  # the x86 panel

    def test_repaired_titles_in_every_place_are_drawn(self):
        places = (("lanes", "x86", "primaries", "rows", 0), ("lanes", "x86", "soak"), ("lanes", "x86", "next"),
                  ("soaks", "pi", "rows", 0), ("runs", "rows", 0), ("workloads", "rows", 0))
        long = "zq" + " word" * 15 + " -/ and more beyond the cut"  # the cut ends on " -/"
        cases = (("zq_a:b#c", "zq-a-b-c"), ("zq   two    spaces", "zq two spaces"),
                 (long, "zq" + " word" * 15), ("_:_", "General job"))
        self.assertGreater(len(long), 80)

        def page(path, title):
            data = v7.source()
            v7.put(data, (*path, "title"), title)
            doc = v7.make(data)
            return self.ours_and_theirs(doc)

        for path in places:
            base = page(path, "zqmarker")
            self.assertIn("zqmarker", base, path)  # the place is drawn
            for bad, shown in cases:
                with self.subTest(path=path, shown=shown[:20]):
                    self.assertEqual(page(path, bad), base.replace("zqmarker", shown))

    def test_unusual_workload_names_from_the_ledger(self):
        for name in ("p/a_b", "p/__", "p/" + "long" * 25):
            with self.subTest(name=name[:12]):
                case = self.ledger()
                case.registry[name] = v7.MARK
                case.request(name, status="completed", manifest=v7.MARK)
                case.request(name, status="running", soak=True,
                             nomination=v7.server.spool.nomination(case.entry(name)))
                case.soaks(case.entry(name))
                with patch.object(v7.server, "declared", return_value=(4, "tasks")):
                    doc, _ = case.built()
                title = feed.feed_title(name, None)
                self.assertEqual([r["title"] for r in doc["runs"]["rows"]], [title] * 2)
                self.assertIn(title, self.accepts(v7.body_of(doc), case.now))
                case.doCleanups()

    def test_each_nullable_block_null(self):
        for path in (*((b,) for b in self.BLOCKS), ("lanes", "pi"), ("lanes", "x86")):
            with self.subTest(block=path):
                self.ours_and_theirs(v7.put(v7.sample(), path, None))
        doc = v7.sample()
        doc.update(dict.fromkeys(self.BLOCKS), lanes=dict(pi=None, x86=None))
        self.ours_and_theirs(doc)

    def test_an_empty_lane_and_empty_lists(self):
        doc = v7.sample()
        empty = dict(total=0, rows=[])
        lane = dict(primaries=empty, soak=None, next=None)
        doc.update(dispatch="idle", lanes=dict(pi=lane, x86=lane), soaks=dict(pi=empty, x86=empty), runs=empty,
                   workloads=dict(total=0, rows=[], counts=dict.fromkeys(feed.V7_WORKLOAD_WORDS, 0)))
        self.ours_and_theirs(doc)

    def ledger(self):
        """The real builder over a scratch ledger (v7.FromTheLedger's harness)."""
        case = v7.FromTheLedger("test_history_counts_every_numbering")
        case.setUp()
        self.addCleanup(case.doCleanups)
        return case

    def test_several_x86_primaries_and_more_than_six_from_the_ledger(self):
        for count in (1, 3, 6, 9):
            with self.subTest(count=count):
                case = self.ledger()
                for n in range(count):
                    case.request("p/w%d-x86" % n, status="running", started=case.now - 1000 - n)
                doc, _ = case.built()
                block = doc["lanes"]["x86"]["primaries"]
                self.assertEqual((len(block["rows"]), block["total"]), (min(count, 6), count))
                self.accepts(v7.body_of(doc), case.now)
                case.doCleanups()

    def test_a_completed_run_with_checked_below_total_from_the_ledger(self):
        case = self.ledger()
        pin = case.workload("p/done")
        key = case.request("p/done", manifest=pin, failed_tasks=1)
        v7.w.put(case.pool / "requests" / key / "result",
                 dict(workload="p/done", tasks=4, accepted=3, missing=0, failed_tasks={"a": "x"}))
        with patch.object(v7.server, "declared", return_value=(4, "tasks")):
            doc, _ = case.built()
        run, = doc["runs"]["rows"]
        self.assertEqual((run["status"], run["checked"], run["total"]), ("completed", 3, 4))
        self.accepts(v7.body_of(doc), case.now)

    def full(self):
        data = v7.source()
        data["runs"] = dict(total=55, rows=data["runs"]["rows"] * 10)
        data["workloads"].update(total=60, rows=data["workloads"]["rows"] * 20)
        soak = dict(data["soaks"]["pi"]["rows"][0], history=["completed"] * 25, history_total=25)
        data["soaks"] = {g: dict(total=30, rows=[soak] * 25) for g in ("pi", "x86")}
        row = data["lanes"]["x86"]["primaries"]["rows"][0]
        for lane in data["lanes"].values():
            lane["primaries"] = dict(total=9, rows=[row] * 9)
        return v7.make(data)

    def test_every_list_at_its_limit_and_cut_with_the_full_total(self):
        doc = self.full()
        self.assertEqual([(len(b["rows"]), b["total"]) for b in
                          (doc["runs"], doc["workloads"], doc["soaks"]["pi"], doc["soaks"]["x86"],
                           doc["lanes"]["pi"]["primaries"], doc["lanes"]["x86"]["primaries"])],
                         [(20, 55), (40, 60), (20, 30), (20, 30), (6, 9), (6, 9)])
        self.assertEqual(len(doc["soaks"]["pi"]["rows"][0]["history"]), 20)
        self.ours_and_theirs(doc)

    def test_one_over_a_limit_is_refused_by_both(self):
        for path, limit in ((("runs",), 20), (("soaks", "x86"), 20), (("workloads",), 40),
                            (("lanes", "x86", "primaries"), 6)):
            doc = v7.sample()
            block = doc
            for key in path:
                block = block[key]
            block.update(rows=[block["rows"][0]] * (limit + 1), total=100)
            with self.subTest(path=path):
                with self.assertRaises(ValueError):
                    feed.validate_v7(doc, v7.NOW)
                self.rejects(v7.body_of(doc))

    def test_the_widest_valid_body(self):
        body = v7.body_of(v7.widest())
        self.assertLessEqual(len(body), SITE_V7.MAX_BYTES7)
        self.accepts(body)

    def test_the_sites_rules_refuse_what_ours_refuses(self):
        for path, value in ((("runs", "rows", 0, "checked"), 6), (("runs", "rows", 0, "pass"), None),
                            (("runs", "total"), 0), (("soaks", "pi", "rows", 0, "history_total"), 2),
                            (("lanes", "x86", "primaries", "total"), 0), (("lanes", "x86", "primaries"), None),
                            (("lanes", "x86", "soak", "per_hour"), 1.234), (("workloads", "rows", 0, "on"), []),
                            (("dispatch",), "off"), (("counts", "soak", "failed"), -1)):
            doc = v7.put(v7.sample(), path, value)
            with self.subTest(path=path):
                with self.assertRaises(ValueError):
                    feed.validate_v7(doc, v7.NOW)
                self.rejects(v7.body_of(doc))

    def test_version_6_is_still_accepted_across_the_switch_and_back(self):
        body = v6.FIXTURE.read_bytes()
        SITE_V7.validate(SITE_V7.parse(body), v6.NOW)
        db = sqlite3.connect(":memory:")
        SITE_V7.ensure(db)
        for step, sample in enumerate((v6.sample(), v7.sample(), v6.sample())):
            at = v7.NOW + 60 * step
            sample.update(seq=at, utc=feed.stamp_of(at))
            if "throughput" in sample:
                sample["throughput"] = None
            self.assertEqual(SITE_V7.ingest(db, v7.body_of(sample), at), (True, at))
            self.assertEqual(SITE_V7.held(SITE_V7.render(db, at)), [])
        for fixture in (v3.FIXTURE, v4.FIXTURE, v5.FIXTURE):
            SITE_V7.validate(SITE_V7.parse(fixture.read_bytes()), v7.NOW)

if __name__ == "__main__":
    unittest.main()

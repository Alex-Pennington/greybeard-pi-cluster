"""Schema version 7 producer, validator and viewer-source tests. All data is synthetic.

The contract is greybeard-marscomap docs/cluster-feed.md at a77e743. public-v7.json.example is its version 7
JSON example, verbatim. The site's receiver for version 7 is not written yet, so nothing here depends on it.
Scratch pool only. Nothing here touches the live controller or the network.
"""
import base64
import calendar
import http.client
import json
import os
from pathlib import Path
import random
import re
import shutil
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "provision"))
import feed7_view
import x86_hosts  # noqa: E402
import fleet_status  # noqa: E402
import public_feed as feed  # noqa: E402
import publish_feed  # noqa: E402
import server  # noqa: E402
import test_server_workloads as w  # noqa: E402
import workload_view  # noqa: E402

FIXTURE = HERE / "public-v7.json.example"
NOW = calendar.timegm((2026, 1, 1, 0, 0, 0))  # the example's utc
body_of = __import__("test_public_feed_v2").body_of
MARK = "PLANTEDMARKER"
BLOCKS = ("counts", "soaks", "runs", "workloads")


def sample():
    return json.loads(FIXTURE.read_text())


def epoch(value):
    return None if value is None else feed.moment(value)


def source():
    """An /api/feed7 body that projects to the contract's example: times as Unix seconds."""
    doc = sample()

    def times(value):
        if isinstance(value, dict):
            return {k: epoch(v) if k in ("started", "finished") else times(v) for k, v in value.items()}
        return [times(v) for v in value] if isinstance(value, list) else value

    hosts = []
    for state, slots in (("ready", 3), ("ready", 2), ("held", 3), ("disabled", 8)):
        hosts.append(dict(name=MARK + "-host", state=state, enabled=state != "disabled", slots=slots,
                          probe_age_s=23, arch=MARK, booking_owners=[MARK]))
    data = times({k: doc[k] for k in ("counts", "lanes", "soaks", "runs", "workloads")})
    data.update(version=1, generated_at=NOW, stale=False, fleet=doc["fleet"], open=3,
                x86=dict(available=True, hosts=hosts),
                throughput=dict(doc["throughput"], hour=epoch(doc["throughput"]["hour"])))
    return data


def make(data=None, dropped=None, running=True):
    return feed.project_v7(data or source(), NOW, lambda: running, dropped)


def put(doc, path, value):
    target = doc
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    return doc


class Projection(unittest.TestCase):
    def test_the_contracts_own_example_validates(self):
        feed.validate_v7(sample(), NOW)
        self.assertEqual(feed.decode_v7(FIXTURE.read_bytes(), NOW), sample())
        self.assertEqual(feed.decode_any(FIXTURE.read_bytes(), NOW), sample())

    def test_the_matching_source_projects_to_the_example(self):
        dropped = []
        self.assertEqual(make(dropped=dropped), sample())
        self.assertEqual(dropped, [])

    def test_dispatch_follows_open_requests_and_the_manager(self):
        self.assertEqual(make(running=False)["dispatch"], "paused")
        self.assertEqual(feed.project_v7(dict(source(), open=0), NOW, lambda: self.fail("asked"))["dispatch"],
                         "idle")

    def test_each_block_is_null_on_its_own(self):
        for path in (*((b,) for b in BLOCKS), ("lanes", "pi"), ("lanes", "x86")):
            for bad in (None, "unreadable", {}):
                doc = make(put(source(), path, bad))
                expected = put(sample(), path, None)
                self.assertEqual(doc, expected, (path, bad))

    def test_every_block_at_once(self):
        data = dict(source(), counts=None, lanes=None, soaks=None, runs=None, workloads=None)
        doc = make(data)
        self.assertEqual([doc[b] for b in BLOCKS], [None] * 4)
        self.assertEqual(doc["lanes"], dict(pi=None, x86=None))
        self.assertEqual(doc["fleet"], sample()["fleet"])

    def test_a_bad_row_is_left_out_and_still_counted(self):
        for path in (("runs", "rows", 1, "checked"), ("workloads", "rows", 1, "status"),
                     ("soaks", "pi", "rows", 1, "history_total")):
            dropped = []
            doc = make(put(source(), path, "bad:value"), dropped)
            block = doc["soaks"]["pi"] if path[0] == "soaks" else doc[path[0]]
            self.assertEqual(len(block["rows"]), 2, path)
            self.assertEqual(block["total"], sample_total(path))
            self.assertEqual(len(dropped), 1)

    def test_a_list_with_no_usable_row_is_null_not_empty(self):
        data = source()
        for row in data["runs"]["rows"]:
            row["status"] = "unknown"
        self.assertIsNone(make(data)["runs"])
        self.assertEqual(make(dict(source(), runs=dict(total=0, rows=[])))["runs"], dict(total=0, rows=[]))

    def test_long_lists_are_cut_and_the_total_kept(self):
        data = source()
        data["runs"] = dict(total=55, rows=data["runs"]["rows"] * 10)
        data["workloads"]["rows"] *= 20
        data["workloads"]["total"] = 60
        row = data["soaks"]["pi"]["rows"][0]
        row.update(history=["failed"] * 5 + ["completed"] * 20, history_total=25)
        data["soaks"]["pi"] = dict(total=30, rows=[row] * 30)
        doc = make(data)
        self.assertEqual((len(doc["runs"]["rows"]), doc["runs"]["total"]), (20, 55))
        self.assertEqual((len(doc["workloads"]["rows"]), doc["workloads"]["total"]), (40, 60))
        self.assertEqual((len(doc["soaks"]["pi"]["rows"]), doc["soaks"]["pi"]["total"]), (20, 30))
        first = doc["soaks"]["pi"]["rows"][0]
        self.assertEqual((first["history"], first["history_total"]), (["completed"] * 20, 25))

    def test_unlisted_keys_never_reach_the_output(self):
        def plant(value):
            if isinstance(value, dict):
                return dict({k: plant(v) for k, v in value.items()}, owner=MARK, notes=MARK, pin=MARK)
            return [plant(v) for v in value] if isinstance(value, list) else value

        data = source()
        for key in ("fleet", "counts", "lanes", "soaks", "runs", "workloads"):
            data[key] = plant(data[key])
        data["fleet"]["holds"] = dict(data["fleet"]["holds"])
        self.assertEqual(make(data), sample())

    def test_throughput_and_x86_are_null_only_when_unread(self):
        self.assertIsNone(make(dict(source(), throughput=None))["throughput"])
        for group in (None, dict(available=False, reason=MARK), dict(available=True),
                      dict(available=True, hosts=None), dict(available=True, hosts=[dict(state="ready")])):
            self.assertIsNone(make(dict(source(), x86=group))["x86"], group)

    def test_no_designated_host_is_an_object_of_zeros_in_version_7_only(self):
        group = dict(available=True, hosts=[])
        self.assertEqual(make(dict(source(), x86=group))["x86"],
                         dict(hosts=dict.fromkeys(feed.X86_STATES, 0), slots_ready=0, slots_cap=0,
                              oldest_probe_s=None))
        self.assertIsNone(feed.x86_totals(group))  # versions 4 to 6, as before

    def test_the_hour_is_sent_as_read_within_the_version_7_window(self):
        # The contract's two cases: the hour turned just after utc was stamped, and just before.
        for utc, hour, ok in ((NOW - 2, NOW, True), (NOW + 5, NOW - 3600, True), (NOW - 3600, NOW, False),
                              (NOW + 3600, NOW - 3600, False)):
            with self.subTest(utc=utc - NOW, hour=hour - NOW):
                data = dict(source(), generated_at=utc, throughput=dict(source()["throughput"], hour=hour),
                            counts=None, lanes=None, soaks=None, runs=None, workloads=None)
                doc = feed.project_v7(data, utc, lambda: True)
                if ok:
                    self.assertEqual(doc["throughput"]["hour"], feed.stamp_of(hour))
                else:
                    self.assertIsNone(doc["throughput"])

    def test_the_hour_window_edges(self):
        for utc, ok in ((NOW - 601, False), (NOW - 600, True), (NOW + 4200, True), (NOW + 4201, False)):
            block = dict(hour=feed.stamp_of(NOW), checked=[0] * 24, failed=[0] * 24)
            with self.subTest(utc=utc - NOW):
                if ok:
                    feed.check_throughput_v7(block, utc)
                else:
                    with self.assertRaises(ValueError):
                        feed.check_throughput_v7(block, utc)
                if utc < NOW or utc > NOW + 3600:  # versions 5 and 6 keep their window
                    with self.assertRaises(ValueError):
                        feed.check_throughput(block, utc)

    def test_no_title_costs_a_row_a_lane_or_the_snapshot(self):
        data = source()
        places = (("lanes", "x86", "primaries", "rows", 0), ("lanes", "x86", "soak"), ("lanes", "x86", "next"),
                  ("soaks", "pi", "rows", 0), ("runs", "rows", 0), ("workloads", "rows", 0))
        for bad in (None, 7, "", "  ", "_a_b_", "a" * 200, "x:\ny", "\u00e9\u00e9"):
            for path in places:
                put(data, (*path, "title"), bad)
            dropped = []
            doc = make(data, dropped)
            self.assertEqual(dropped, [])
            for path in places:
                target = doc
                for key in path:
                    target = target[key]
                self.assertTrue(feed.valid_title(target["title"]), (bad, path))
            self.assertEqual(len(doc["runs"]["rows"]), 3)

    def test_a_stale_source_is_refused(self):
        for change in (dict(stale=True), dict(generated_at=NOW - 400), dict(version=2)):
            with self.assertRaises(ValueError):
                make(dict(source(), **change))


def sample_total(path):
    doc = sample()
    return (doc["soaks"]["pi"] if path[0] == "soaks" else doc[path[0]])["total"]


class Validator(unittest.TestCase):
    def reject(self, doc):
        with self.assertRaises(ValueError):
            feed.validate_v7(doc, NOW)

    def test_every_object_has_exactly_its_keys(self):
        def paths(value, at=()):
            if isinstance(value, dict):
                yield at
                for key, child in value.items():
                    yield from paths(child, (*at, key))
            elif isinstance(value, list):
                for index, child in enumerate(value):
                    yield from paths(child, (*at, index))

        for path in paths(sample()):
            doc = sample()
            target = doc
            for key in path:
                target = target[key]
            target["extra"] = 1
            self.reject(doc)
            del target["extra"]
            target.pop(next(iter(target)))
            self.reject(doc)

    def test_the_rules_between_fields(self):
        for path, value in (
                (("runs", "rows", 0, "checked"), 6), (("runs", "rows", 0, "pass"), None),
                (("runs", "rows", 1, "pass"), 1), (("runs", "total"), 2),
                (("soaks", "pi", "rows", 0, "history_total"), 2),
                (("runs", "rows", 0, "started"), "2026-01-01T00:10:01Z"),
                (("lanes", "x86", "primaries", "rows", 0, "per_hour"), 1.234),
                (("lanes", "x86", "soak", "pass"), None),
                (("lanes", "x86", "primaries", "total"), 0), (("lanes", "pi", "primaries"), None),
                (("lanes", "x86", "primaries", "rows", 0, "checked"), 13147),
                (("workloads", "rows", 0, "on"), ["pi", "pi"]), (("workloads", "rows", 0, "on"), []),
                (("workloads", "rows", 0, "status"), "interrupted"),
                (("soaks", "pi", "rows", 0, "progress"), dict(checked=0, total=5)),
                (("runs", "rows", 0, "title"), "a_b"), (("counts", "soak", "failed"), 100001),
                (("dispatch",), "off")):
            self.reject(put(sample(), path, value))

    def test_what_the_contract_leaves_alone_is_taken(self):
        for path, value in (
                (("runs", "rows", 0, "total"), None), (("runs", "rows", 0, "started"), "2026-01-01T00:10:00Z"),
                (("workloads", "rows", 2, "latest", "checked"), 3), (("runs", "rows", 2, "finished"), None),
                (("counts", "primary", "completed"), 0), (("dispatch",), "idle")):
            feed.validate_v7(put(sample(), path, value), NOW)

    def test_list_limits(self):
        for path, limit in ((("runs",), 20), (("soaks", "pi"), 20), (("workloads",), 40)):
            doc = sample()
            block = doc
            for key in path:
                block = block[key]
            block.update(rows=[block["rows"][0]] * (limit + 1), total=100)
            self.reject(doc)
        self.reject(put(sample(), ("soaks", "pi", "rows", 0, "history"), ["failed"] * 21))
        row = sample()["lanes"]["x86"]["primaries"]["rows"][0]
        for count in (0, 6):
            feed.validate_v7(put(sample(), ("lanes", "x86", "primaries"), dict(total=9, rows=[row] * count)), NOW)
        self.reject(put(sample(), ("lanes", "x86", "primaries"), dict(total=9, rows=[row] * 7)))


def contract_titles():
    """The contract's own Python for "Titles, version 7", verbatim (greybeard-marscomap a77e743)."""
    TITLE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9 .,()/+-]*[A-Za-z0-9.)])?")

    def valid(text):
        return (isinstance(text, str) and len(text) <= 80 and "  " not in text
                and TITLE.fullmatch(text) is not None)

    def feed_title(name, job_title):
        for text in (name, job_title):
            if valid(text):
                return text
        text = re.sub(r"[^A-Za-z0-9 .,()/+-]", "-", name or "")
        text = re.sub(r" {2,}", " ", text)[:80]
        text = re.sub(r"^[^A-Za-z0-9]+|[^A-Za-z0-9.)]+$", "", text)
        return text or "General job"

    return valid, feed_title


class X86Records(unittest.TestCase):
    """x86 is zeros only for a host folder that can be listed and holds no record; else null."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.pool = Path(folder.name)
        self.hosts = self.pool / "x86" / "hosts"
        patcher = patch.object(x86_hosts, "POOL", self.pool)
        patcher.start()
        self.addCleanup(patcher.stop)

    def record(self, name):
        key = b"\0\0\0\x0bssh-ed25519\0\0\0\x20" + name.encode().ljust(32, b"k")
        line = "ssh-ed25519 " + base64.b64encode(key).decode()
        x86_hosts.save(dict(name=name, hw_class=x86_hosts.HW_CLASS, host=name + ".invalid", user="worker",
                            identity="/nonexistent/key", ssh=line, digest=x86_hosts.fingerprint(line),
                            slots=2, enabled=True), self.pool)

    def built(self):
        group = feed7_view.x86_source(server)
        return make(dict(source(), x86=group))["x86"]

    def both(self):
        """(version 7's block, the block of versions 4 to 6)."""
        return self.built(), feed.x86_totals(server.x86_group())

    def locked(self, path, mode):
        if os.geteuid() == 0:
            self.skipTest("root reads any mode")
        path.chmod(mode)
        self.addCleanup(path.chmod, 0o700)

    def test_an_empty_folder_is_zeros(self):
        self.hosts.mkdir(parents=True)
        for stray in ("tmpleftover", "note.txt"):  # not host records
            self.assertEqual(self.built()["hosts"], dict.fromkeys(feed.X86_STATES, 0))
            (self.hosts / stray).write_text("x")

    def test_good_records_are_counted(self):
        self.record("x86-alpha")
        self.record("x86-beta")
        block, older = self.both()
        self.assertEqual(sum(block["hosts"].values()), 2)
        self.assertEqual(block, older)

    def test_a_missing_folder_is_null(self):
        self.assertEqual(self.both(), (None, None))
        (self.pool / "x86").mkdir()
        self.assertEqual(self.built(), None)

    def test_a_file_in_place_of_the_folder_is_null(self):
        (self.pool / "x86").mkdir()
        self.hosts.write_text("")
        self.assertIsNone(self.built())

    def test_a_folder_that_may_not_be_read_is_null(self):
        # No read permission with and without a record; readable but not searchable with one.
        for mode, names in ((0o000, ()), (0o000, ("x86-alpha",)), (0o300, ()), (0o300, ("x86-alpha",)),
                            (0o600, ("x86-alpha",))):
            with self.subTest(mode=oct(mode), records=len(names)):
                shutil.rmtree(self.hosts, ignore_errors=True)
                self.hosts.mkdir(parents=True)
                for name in names:
                    self.record(name)
                self.locked(self.hosts, mode)
                try:
                    self.assertIsNone(self.built())
                finally:
                    self.hosts.chmod(0o700)

    def test_a_parent_that_may_not_be_read_is_null(self):
        self.record("x86-alpha")
        self.locked(self.pool / "x86", 0o000)
        self.assertIsNone(self.built())

    def test_one_bad_record_among_good_ones_is_null_never_a_lower_count(self):
        self.record("x86-alpha")
        bad = self.hosts / "x86-beta.json"
        for text in ("", "{", "[]", "null", '{"name": "x86-beta"}', (self.hosts / "x86-alpha.json").read_text()):
            with self.subTest(text=text[:16]):
                bad.write_text(text)
                bad.chmod(0o600)
                self.assertEqual(self.both(), (None, None))
        self.record("x86-beta")
        for mode in (0o000, 0o644):
            with self.subTest(mode=oct(mode)):
                self.locked(bad, mode)
                self.assertEqual(self.both(), (None, None))
        bad.unlink()
        bad.symlink_to(self.pool / "gone")
        self.assertEqual(self.both(), (None, None))
        bad.unlink()
        bad.mkdir()
        self.assertEqual(self.both(), (None, None))


class Titles(unittest.TestCase):
    def test_ours_matches_the_contracts_over_many_names(self):
        valid, theirs = contract_titles()
        alphabet = "aZ09 .,()/+-_:#&<>'\"\\\t\n\r\u00e9\u0660\u2014\x00"
        random.seed(7)

        def name():
            pick = random.random()
            if pick < 0.03:
                return None
            if pick < 0.2:  # around the cut
                return "".join(random.choice("ab -/_.") for _ in range(random.randint(76, 90)))
            weights = alphabet if pick < 0.7 else "a   -/._)("
            return "".join(random.choice(weights) for _ in range(random.randint(0, 100)))

        fallbacks = 0
        for _ in range(60000):
            first, second = name(), name()
            got = feed.feed_title(first, second)
            self.assertEqual(got, theirs(first, second), (first, second))
            self.assertTrue(valid(got), (first, second, got))
            feed.title(got)  # the rule our validator applies
            fallbacks += got not in (first, second)
        self.assertGreater(fallbacks, 1000)

    def test_the_fallback_order(self):
        self.assertEqual(feed.feed_title("p/name", "Job title"), "p/name")
        self.assertEqual(feed.feed_title("p/a_b", "Job title"), "Job title")
        self.assertEqual(feed.feed_title("p/a_b", "p/a_b"), "p/a-b")
        self.assertEqual(feed.feed_title("_" + "a" * 78 + "_b", None), "a" * 78)
        for nothing in (None, "", "___", " - "):
            self.assertEqual(feed.feed_title(nothing, None), "General job")


def widest():
    """The largest valid version 7 body: every list full, every title 80 long, every number widest."""
    doc = sample()
    name, big, stamp = "a" * 80, 1000000, "2025-12-31T23:59:59Z"
    fields = dict(kind="soak", status="interrupted", checked=big, total=big, unit="fixed_cases", started=stamp,
                  finished=stamp)
    fields["pass"] = 100000
    lane_run = dict(issue=100000, title=name, checked=big, total=big, unit="fixed_cases", started=stamp,
                    per_hour=999999.99)
    lane = dict(primaries=dict(total=100000, rows=[lane_run] * 6), soak=dict(lane_run, **{"pass": 100000}),
                next=dict(kind="primary", issue=100000, title=name))
    soak = dict(issue=100000, title=name, turn=1000, needs_primary=False, completed=100000,
                history=["interrupted"] * 20, history_total=100000,
                progress=dict(checked=big, total=big, unit="fixed_cases"))
    state = dict.fromkeys(feed.QUEUE_V6, 100000)
    doc.update(counts=dict(primary=state, soak=state), lanes=dict(pi=lane, x86=lane),
               soaks={g: dict(total=100000, rows=[soak] * 20) for g in ("pi", "x86")},
               runs=dict(total=100000, rows=[dict(fields, on="x86", issue=100000, title=name)] * 20),
               workloads=dict(total=100000, counts=dict.fromkeys(feed.V7_WORKLOAD_WORDS, 100000),
                              rows=[dict(issue=100000, pr=100000, title=name, on=["pi", "x86"],
                                         status="completed", latest=fields,
                                         soak=dict(completed=100000, turn=1000, needs_primary=False))] * 40))
    return doc


class Wire(unittest.TestCase):
    def test_the_widest_body_fits_the_version_7_cap(self):
        body = body_of(widest())
        self.assertGreater(len(body), feed.MAX_BYTES_V6)
        self.assertLessEqual(len(body), feed.MAX_BYTES_V7)
        self.assertEqual(feed.decode_any(body, NOW), widest())

    def test_the_cap_is_65536_for_version_7_only(self):
        body = body_of(sample())
        feed.decode_any(body + b" " * (65536 - len(body)), NOW)
        with self.assertRaises(ValueError):
            feed.decode_any(body + b" " * (65537 - len(body)), NOW)
        old = (HERE / "public-v6.json.example").read_bytes()
        now = __import__("test_public_feed_v2").NOW
        feed.decode_any(old + b" " * (16384 - len(old)), now)
        with self.assertRaises(ValueError):
            feed.decode_any(old + b" " * (16385 - len(old)), now)

    def test_duplicate_keys_are_refused(self):
        body = body_of(sample()).replace(b'"version":7', b'"version":7,"version":7')
        with self.assertRaises(ValueError):
            feed.decode_any(body, NOW)

    @patch.object(feed.http.client, "HTTPConnection")
    def test_export_reads_feed7_with_its_own_limit(self, connect):
        response = connect.return_value.getresponse.return_value
        response.status = 200
        response.getheader.return_value = "application/json"
        response.read.return_value = json.dumps(dict(source(), padding="x" * 100000)).encode()
        self.assertEqual(feed.export(NOW, version=7, running=lambda: True), body_of(sample()))
        connect.return_value.request.assert_called_with("GET", "/api/feed7")
        response.read.assert_called_with(feed.MAX_LOCAL_V7 + 1)
        with self.assertRaises(ValueError):
            feed.export(NOW, version=6, running=lambda: True)  # 64 KiB, as before
        connect.return_value.request.assert_called_with("GET", "/api/status")
        response.read.assert_called_with(65537)

    def test_the_publisher_reads_and_replaces_a_long_version_7_file(self):
        doc = widest()
        with tempfile.TemporaryDirectory() as folder, patch.object(feed.time, "time", return_value=NOW):
            feed.save(body_of(doc), folder, feed.FILES[7])
            feed.save(body_of(dict(doc, seq=NOW + 1, utc="2026-01-01T00:00:01Z")), folder, feed.FILES[7])
            path = Path(folder) / "cluster-watch-v7.json"
            self.assertEqual(publish_feed.read_snapshot(path, NOW)[1]["seq"], NOW + 1)
            self.assertEqual(publish_feed.claimed_version(path), 7)
        self.assertEqual(publish_feed.STATES[7], "publish-state-v7.json")

    def test_version_6_is_published_until_the_one_setting_changes(self):
        text = (HERE / "systemd" / "cluster-watch-publish.service.in").read_text()
        self.assertEqual(text.count("CLUSTER_FEED_VERSION="), 1)
        self.assertIn("\nEnvironment=CLUSTER_FEED_VERSION=6\n", text)

    def test_fleet_status_follows_the_record_sent_last(self):
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(fleet_status, "VIEWER", Path(folder) / "viewer"):
            box = Path(folder) / "local" / "cluster-watch"
            box.mkdir(parents=True)
            for version, sent in ((6, 100), (7, 200)):
                (box / ("publish-state-v%d.json.sent" % version)).write_text(json.dumps(dict(seq=sent, time=sent)))
            self.assertEqual(fleet_status.feed(now=210)["last_seq"], 200)
            (box / "publish-state-v6.json.sent").write_text(json.dumps(dict(seq=300, time=300)))
            self.assertEqual(fleet_status.feed(now=310)["last_seq"], 300)


class Switch(unittest.TestCase):
    """The export and the send must name one version, or nothing is sent."""

    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.box = Path(scratch.name) / "cluster-watch"
        self.box.mkdir()
        token = Path(scratch.name) / "secret" / "token"
        token.parent.mkdir(mode=0o700)
        token.write_text("t0ken")
        token.chmod(0o600)
        self.token = token
        self.posted = []
        self.lines = []
        for patcher in (patch.object(publish_feed, "post",
                                     side_effect=lambda url, token, body, timeout: (self.posted.append(body), (200, ""))[1]),
                        patch.object(publish_feed, "log", side_effect=self.lines.append),
                        patch.dict(os.environ)):
            patcher.start()
            self.addCleanup(patcher.stop)
        os.environ.pop("CLUSTER_FEED_VERSION", None)

    def write(self, version, age=0, name=None):
        """A valid snapshot of one version, `age` seconds older than NOW."""
        doc = sample() if version == 7 else json.loads((HERE / "public-v6.json.example").read_text())
        doc.update(seq=NOW - age, utc=feed.stamp_of(NOW - age))
        if version == 6:
            for row in [doc["job"], *doc["recent"]]:
                row.update(started=None, finished=feed.stamp_of(NOW - 86400), status="failed")
            doc["queue"].update(failed=100, interrupted=0)
        doc["throughput"] = None  # its hour belongs to the unshifted utc
        path = self.box / (name or feed.FILES[version])
        path.write_bytes(body_of(doc))
        return path

    def send(self, path):
        return publish_feed.run("http://127.0.0.1:1/", path, self.token, clock=lambda: NOW)

    def refused(self, path, words):
        self.assertEqual(self.send(path), publish_feed.REFUSED)
        self.assertEqual(self.posted, [])
        self.assertTrue(any("version mismatch" in line and words in line for line in self.lines), self.lines)

    def test_both_sides_on_one_version_send(self):
        for setting, version in (("6", 6), ("7", 7)):
            os.environ["CLUSTER_FEED_VERSION"] = setting
            self.posted.clear()
            path = self.write(version)
            self.assertEqual(publish_feed.mismatch(path, json.loads(path.read_bytes()), NOW, setting), None)
            self.assertEqual(self.send(path), publish_feed.OK)
            self.assertEqual(self.posted, [path.read_bytes()])
            path.unlink()

    def test_a_leftover_older_file_of_another_version_does_not_stop_a_send(self):
        for version, other in ((7, 6), (6, 7)):  # after the switch, and after the rollback
            self.posted.clear()
            self.write(other, age=3600)
            self.assertEqual(self.send(self.write(version)), publish_feed.OK)
            self.assertEqual(len(self.posted), 1)
            for path in self.box.iterdir():
                path.unlink()

    def test_the_setting_and_the_file_sent_disagree(self):
        os.environ["CLUSTER_FEED_VERSION"] = "7"      # a drop-in over a unit that names v6 literally
        self.refused(self.write(6), "CLUSTER_FEED_VERSION is '7'")

    def test_the_export_moved_and_the_send_did_not(self):
        sent = self.write(6, age=600)                 # the v5 freeze: an old file offered for ever
        self.write(7)
        self.refused(sent, "version 7 is being exported and version 6 sent")

    def test_the_send_moved_and_the_export_did_not(self):
        sent = self.write(7, age=600)
        self.write(6)
        self.refused(sent, "version 6 is being exported and version 7 sent")

    def test_an_already_sent_file_is_still_refused(self):
        sent = self.write(6, age=600)
        self.assertEqual(self.send(sent), publish_feed.OK)
        self.posted.clear()
        self.write(7)
        self.refused(sent, "version 7 is being exported")

    def test_a_file_named_for_another_version_is_refused(self):
        self.refused(self.write(6, name="cluster-watch-v7.json"), "holds a version 6 snapshot")

    def test_a_missing_new_file_sends_nothing_and_not_the_old_one(self):
        self.write(6)
        self.assertEqual(self.send(self.box / "cluster-watch-v7.json"), publish_feed.REFUSED)
        self.assertEqual(self.posted, [])

    def test_the_unit_names_the_version_only_through_the_setting(self):
        text = (HERE / "systemd" / "cluster-watch-publish.service.in").read_text()
        commands = [line for line in text.splitlines() if line.startswith("Exec")]
        self.assertFalse([line for line in commands if "cluster-watch-v6" in line or "--version 6" in line])
        self.assertEqual(sum("${CLUSTER_FEED_VERSION}" in line for line in commands), 2)


class FromTheLedger(w.Scratch):
    """feed7_view over a scratch ledger, through the projector: what the page would get."""

    def setUp(self):
        super().setUp()
        self.now = w.NOW
        boards = {MARK + "-board": ("held", dict(now=self.now, temp="41000", flags=MARK))}
        for patcher in (patch.object(server.manage, "state", return_value=boards),
                        patch.object(server.manage, "alerts", return_value=[]),
                        patch.object(server, "x86_group", return_value=source()["x86"]),
                        patch.object(server, "hourly_throughput", return_value=None),
                        patch.object(time, "time", return_value=self.now)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def soaks(self, *entries, **said):
        w.put(self.pool / "soaks.json", dict(soaks=list(entries)))
        w.put(self.pool / "soak-status.json", {"%d:%s" % (i, e["workload"]): said.get(e["workload"].split("/")[1],
                                                                                   "eligible")
                                              for i, e in enumerate(entries)})

    def entry(self, name, **over):
        out = dict(workload=name, manifest=MARK, priority=1, issue=7, stop="until-removed", note=MARK)
        out.update(over)
        return out

    def passes(self, entry, *statuses, **more):
        keys = []
        for number, status in enumerate(statuses, 1):
            keys.append(self.request(entry["workload"], status=status, soak=True,
                                     nomination=server.spool.nomination(entry), soak_pass=number, **more))
        return keys

    def built(self, dropped=None):
        data = json.loads(json.dumps(feed7_view.snapshot(server, now=self.now), allow_nan=False))
        doc = feed.project_v7(data, self.now, lambda: True, dropped)
        return doc, feed.stamp_of(self.now)

    def test_no_private_field_reaches_the_output(self):
        pin = self.workload("p/done", pin=None)
        self.workload("p/stuck")
        self.request("p/done", manifest=pin, host=MARK, owner=MARK)
        self.request("p/stuck", status="failed", failure=MARK, failure_reason=MARK, manifest=MARK, revision=MARK,
                     bundle=MARK, worker=MARK, unconfirmed_cleanup=MARK, stowed=MARK)
        entry = self.entry("p/done", owner=MARK, owner_agent=MARK)
        self.soaks(entry, done=MARK + " reason")
        self.passes(entry, "interrupted", "failed", "completed", failure=MARK, paused_for=MARK)
        for name in ("p/done", "p/stuck"):
            w.ledger.note(name, dict(owner_agent=MARK, owner_host=MARK, owner_kind="claude", notes=MARK,
                                     blocker=MARK, pr=12), pool=self.pool, now=self.now - 100)
        dropped = []
        doc, _ = self.built(dropped)
        body = json.dumps(doc)
        self.assertNotIn(MARK.lower(), body.lower())
        self.assertNotIn(pin[:12], body)
        self.assertEqual(dropped, [])
        self.assertEqual({r["title"] for r in doc["workloads"]["rows"]} - {server.spool.SYNTHETIC},
                         {"p/done", "p/stuck"})
        self.assertEqual(doc["fleet"]["held"], 1)

    def test_history_counts_every_numbering(self):
        pin = self.workload("p/done")
        self.request("p/done", manifest=pin)
        before = self.entry("p/done", priority=9)
        now = self.entry("p/done")
        self.passes(before, "completed", "completed", "interrupted", "completed")
        self.passes(now, "completed")
        self.soaks(now)
        doc, _ = self.built()
        row, = doc["soaks"]["pi"]["rows"]
        self.assertEqual((row["completed"], row["history_total"]), (4, 5))
        self.assertEqual(row["history"], ["completed", "completed", "interrupted", "completed", "completed"])
        self.assertEqual((row["turn"], row["needs_primary"], row["progress"]), (1, False, None))
        self.assertEqual(doc["counts"]["soak"]["completed"], 4)
        workload, = [r for r in doc["workloads"]["rows"] if r["title"] == "p/done"]
        self.assertEqual(workload["soak"], dict(completed=4, turn=1, needs_primary=False))
        self.assertEqual(workload["latest"]["pass"], 1)

    def test_a_soak_without_its_primary_says_so(self):
        self.workload("p/wait")
        self.request("p/wait", status="interrupted")
        entry = self.entry("p/wait")
        self.soaks(entry, wait="awaiting a completed primary request for this workload and manifest")
        doc, _ = self.built()
        row, = doc["soaks"]["pi"]["rows"]
        self.assertEqual((row["turn"], row["needs_primary"]), (None, True))

    def test_the_soak_queue_lists_only_public_workloads(self):
        self.workload("p/retired")
        self.request("p/retired")
        w.ledger.note("p/retired", dict(retired="gone"), pool=self.pool, now=self.now)
        self.workload("p/never-submitted")
        self.workload("p/unregistered", register=False)
        self.request("p/unregistered")
        self.soaks(*(self.entry(n) for n in ("p/retired", "p/never-submitted", "p/unregistered")))
        doc, _ = self.built()
        self.assertEqual(doc["soaks"]["pi"], dict(total=0, rows=[]))
        (self.pool / "workloads.json").write_text("{")
        doc, _ = self.built()
        self.assertEqual((doc["soaks"], doc["workloads"]), (None, None))

    def test_the_viewer_serves_the_source_on_its_own_endpoint(self):
        viewer = server.Viewer(0)
        thread = threading.Thread(target=viewer.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(viewer.server_close)
        self.addCleanup(viewer.shutdown)
        client = http.client.HTTPConnection("127.0.0.1", viewer.server_port, timeout=10)
        self.addCleanup(client.close)
        client.request("GET", "/api/feed7")
        response = client.getresponse()
        data = json.loads(response.read())
        self.assertEqual((response.status, data["stale"], data["open"]), (200, False, 0))
        self.assertEqual(feed.project_v7(data, data["generated_at"], lambda: True)["version"], 7)

    def test_an_unusual_name_keeps_every_row(self):
        for name in ("p/a_b", "p/" + "long" * 30, "p/__"):
            with self.subTest(name=name[:12]):
                self.registry.clear()
                for folder in ("requests", "jobs"):
                    shutil.rmtree(self.pool / folder, ignore_errors=True)
                server._link_cache.clear()
                self.registry[name] = MARK
                self.request(name, status="completed", manifest=MARK)
                self.request(name, status="running", soak=True, nomination=server.spool.nomination(self.entry(name)))
                self.soaks(self.entry(name))
                dropped = []
                with patch.object(server, "declared", return_value=(4, "tasks")):
                    doc, _ = self.built(dropped)
                self.assertEqual(dropped, [])
                title = feed.feed_title(name, name[:80])
                self.assertEqual([r["title"] for r in doc["runs"]["rows"]], [title] * 2)
                soak, = doc["soaks"]["pi"]["rows"]
                self.assertEqual((soak["title"], soak["turn"], soak["history"]), (title, 0, ["running"]))
                self.assertEqual(doc["lanes"]["pi"]["soak"]["title"], title)
                listed = [r["latest"]["status"] for r in doc["workloads"]["rows"] if r["title"] == title]
                # The Workloads tab itself lists no name over 120 characters (workload_view).
                self.assertEqual(listed, ["running"] if len(name) <= 120 else [])

    def test_the_workload_status_mapping(self):
        self.assertEqual(feed7_view.WORKLOAD_STATUS,
                         {"running": "running", "queued": "queued", "completed": "completed",
                          "failed-awaiting-fix": "failed", "blocked": "blocked"})
        self.assertEqual(set(workload_view.ORDER) - set(feed7_view.WORKLOAD_STATUS),
                         {"not-submitted", "under-review", "retired"})

    def test_interrupted_and_not_requeued_is_blocked_with_an_interrupted_latest_run(self):
        pin = self.workload("p/stopped")
        self.request("p/stopped", status="interrupted", manifest=pin, failure="operator stop")
        for note in (None, "waiting"):
            if note:
                w.ledger.note("p/stopped", dict(blocker=note), pool=self.pool, now=self.now)
            doc, _ = self.built()
            row, = [r for r in doc["workloads"]["rows"] if r["title"] == "p/stopped"]
            self.assertEqual((row["status"], row["latest"]["status"]), ("blocked", "interrupted"))
        self.request("p/stopped", status="queued", manifest=pin)
        w.ledger.note("p/stopped", {}, clear=("blocker",), pool=self.pool, now=self.now)
        doc, _ = self.built()
        row, = [r for r in doc["workloads"]["rows"] if r["title"] == "p/stopped"]
        self.assertEqual(row["status"], "queued")

    def test_the_synthetic_control_is_in_no_count_or_run(self):
        key = self.request(server.spool.SYNTHETIC, general=False)
        w.put(self.pool / "requests" / key / "result", dict(accepted=1024, missing=0))
        doc, _ = self.built()
        self.assertEqual(doc["counts"]["primary"], dict.fromkeys(feed.QUEUE_V6, 0))
        self.assertEqual(doc["runs"], dict(total=0, rows=[]))
        row, = doc["workloads"]["rows"]
        self.assertEqual((row["title"], row["latest"]["kind"], row["latest"]["pass"]),
                         (server.spool.SYNTHETIC, "primary", None))

    def test_failed_tasks_leave_a_completed_run_below_its_total(self):
        pin = self.workload("p/done")
        key = self.request("p/done", manifest=pin, failed_tasks=1)
        w.put(self.pool / "requests" / key / "result",
              dict(workload="p/done", tasks=4, accepted=3, missing=0, failed_tasks={"a": MARK}))
        with patch.object(server, "declared", return_value=(4, "tasks")):
            doc, _ = self.built()
        run, = doc["runs"]["rows"]
        self.assertEqual((run["status"], run["checked"], run["total"]), ("completed", 3, 4))

    def test_retired_unsubmitted_and_unreviewed_workloads_are_left_out(self):
        self.workload("p/retired")
        self.request("p/retired")
        w.ledger.note("p/retired", dict(retired="gone"), pool=self.pool, now=self.now)
        self.workload("p/registered-only")
        self.workload("p/folder-only", register=False)
        self.workload("p/blocked-never-run")
        w.ledger.note("p/blocked-never-run", dict(blocker="x"), pool=self.pool, now=self.now)
        doc, _ = self.built()
        self.assertEqual(doc["workloads"]["rows"], [])
        self.assertEqual(doc["workloads"]["total"], 0)
        self.assertEqual(sum(doc["workloads"]["counts"].values()), 0)

    def test_lanes_carry_each_running_run_and_what_is_next(self):
        live = self.request("p/a-x86", status="running", started=self.now - 900)
        self.request("p/b-x86", status="running", soak=True, started=self.now - 300)
        self.request("p/c-x86", status="queued")
        for n in range(4):
            (self.pool / "jobs" / (live + "-1") / "accepted" / ("%032x.zip" % n)).write_bytes(b"z")
            os.utime(self.pool / "jobs" / (live + "-1") / "accepted" / ("%032x.zip" % n), (self.now - 10,) * 2)
        doc, _ = self.built()
        lane = doc["lanes"]["x86"]
        primary, = lane["primaries"]["rows"]
        self.assertEqual((primary["title"], primary["checked"], primary["per_hour"], lane["primaries"]["total"]),
                         ("p/a-x86", 4, 16, 1))
        self.assertEqual((lane["soak"]["title"], lane["soak"]["per_hour"]), ("p/b-x86", None))
        self.assertEqual(lane["next"], dict(kind="primary", issue=None, title="p/c-x86"))
        self.assertEqual(doc["lanes"]["pi"], dict(primaries=dict(total=0, rows=[]), soak=None, next=None))
        self.assertEqual(doc["dispatch"], "active")

    def primaries(self, count):
        """count running x86 primaries, the last submitted the oldest start."""
        for n in range(count):
            self.request("p/w%d-x86" % n, status="running", started=self.now - 1000 - n)
        doc, _ = self.built()
        return doc["lanes"]["x86"]["primaries"]

    def test_no_running_primary_is_an_empty_list(self):
        self.assertEqual(self.primaries(0), dict(total=0, rows=[]))

    def test_one_running_primary(self):
        block = self.primaries(1)
        self.assertEqual((block["total"], [r["title"] for r in block["rows"]]), (1, ["p/w0-x86"]))

    def test_several_running_primaries_are_listed_oldest_start_first(self):
        block = self.primaries(3)
        self.assertEqual((block["total"], [r["title"] for r in block["rows"]]),
                         (3, ["p/w2-x86", "p/w1-x86", "p/w0-x86"]))

    def test_more_than_six_are_cut_to_the_six_oldest_and_all_counted(self):
        block = self.primaries(9)
        self.assertEqual((block["total"], [r["title"] for r in block["rows"]]),
                         (9, ["p/w%d-x86" % n for n in (8, 7, 6, 5, 4, 3)]))

    def test_an_unreadable_primary_that_would_be_listed_fails_its_lane_only(self):
        for n in range(8):
            self.request("p/w%d-x86" % n, status="running", started=self.now - 1000 - n)
        real = server.describe
        for name, listed in (("p/w7-x86", True), ("p/w0-x86", False)):  # the oldest, then the newest
            def describe(item, detail=False):
                if item["workload"] == name:
                    raise OSError(MARK)
                return real(item, detail)

            server._link_cache.clear()
            with patch.object(server, "describe", side_effect=describe):
                doc, _ = self.built()
            if listed:
                self.assertIsNone(doc["lanes"]["x86"])
            else:  # beyond the six: the list is whole and the count still has it
                block = doc["lanes"]["x86"]["primaries"]
                self.assertEqual((len(block["rows"]), block["total"]), (6, 8))
            self.assertEqual(doc["lanes"]["pi"]["primaries"], dict(total=0, rows=[]))
            self.assertEqual(doc["counts"]["primary"]["running"], 8)

    def test_one_unreadable_source_leaves_the_others(self):
        self.workload("p/done")
        self.request("p/done")
        (self.pool / "soaks.json").write_text("{")
        doc, _ = self.built()
        self.assertEqual((doc["soaks"], doc["workloads"]), (None, None))
        self.assertEqual((doc["runs"]["total"], doc["counts"]["primary"]["completed"]), (1, 1))
        self.assertIsNotNone(doc["lanes"]["pi"])
        (self.pool / "soaks.json").unlink()
        with patch.object(server, "soak_queue", side_effect=OSError):
            doc, _ = self.built()
        self.assertEqual((doc["soaks"], doc["workloads"], doc["lanes"]), (None, None, dict(pi=None, x86=None)))
        for target, name, nulls in ((feed7_view, "counts_block", ("counts",)), (feed7_view, "runs_block", ("runs",)),
                                    (workload_view, "snapshot", ("workloads",)),
                                    (feed7_view, "soaks_block", ("soaks",)),
                                    (server, "group_runs", BLOCKS)):
            with patch.object(target, name, side_effect=OSError(MARK)):
                doc, _ = self.built()
            self.assertEqual(tuple(b for b in BLOCKS if doc[b] is None), tuple(sorted(nulls, key=BLOCKS.index)))
        with patch.object(feed7_view, "lane_block", side_effect=OSError):
            doc, _ = self.built()
        self.assertEqual(doc["lanes"], dict(pi=None, x86=None))


class Rate(w.Scratch):
    NOW = w.NOW

    def link(self, age, landed, **over):
        root = self.pool / "jobs" / "r-1"
        (root / "accepted").mkdir(parents=True, exist_ok=True)
        for old in (root / "accepted").iterdir():
            old.unlink()
        for n in range(landed):
            path = root / "accepted" / ("%032x.zip" % n)
            path.write_bytes(b"z")
            os.utime(path, (self.NOW - 1,) * 2)
        out = dict(root=root, started=self.NOW - age, soak=True, paused_at=None, paused_for=None,
                   lane=server.spool.ARM64, total=100, completed=landed)
        out.update(over)
        return out

    def per_hour(self, link, records=()):
        return server.rate(link, list(records), self.NOW)[2]

    def test_the_divisor_is_the_time_run_up_to_two_hours(self):
        self.assertEqual(self.per_hour(self.link(900, 4)), 16)
        self.assertEqual(self.per_hour(self.link(5 * 3600, 4)), 2)
        self.assertEqual(self.per_hour(self.link(600, 1)), 6)

    def test_too_little_to_judge(self):
        self.assertIsNone(self.per_hour(self.link(599, 4)))
        self.assertIsNone(self.per_hour(self.link(7199, 0)))
        self.assertEqual(self.per_hour(self.link(7200, 0)), 0)
        self.assertIsNone(self.per_hour(self.link(900, 4, started=None)))

    def test_time_paused_for_primaries_is_left_out(self):
        primary = dict(id="p", status="completed", lane=server.spool.ARM64, started=self.NOW - 3000,
                       finished=self.NOW - 1200)
        link = self.link(3600, 3, paused_at=self.NOW - 3000, paused_for="p")
        self.assertEqual(self.per_hour(link, [primary]), 6)
        self.assertEqual(self.per_hour(dict(link, paused_at=None), [primary]), 3)
        other = dict(primary, id="q", started=self.NOW - 1100, finished=self.NOW - 500)
        self.assertEqual(self.per_hour(link, [primary, other]), 9)                       # Pi: every primary pauses
        x86 = dict(link, lane=server.spool.X86)
        self.assertEqual(self.per_hour(x86, [primary, other]), 6)                        # x86: only the one named


if __name__ == "__main__":
    unittest.main()

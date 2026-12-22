"""Schema version 5 (cluster throughput) producer, validator and publisher tests. All data is synthetic.

The contract is greybeard-marscomap docs/cluster-feed.md at 95684af.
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
import test_public_feed_v3 as v3
import test_public_feed_v4 as v4
import test_publish_feed as pubtests

NOW = v2.NOW  # 2026-01-01T00:00:00Z, exactly on the hour
FIXTURE = HERE / "public-v5.json.example"
body_of = v2.body_of
CHECKED = [0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 40, 120, 96, 0, 0, 8, 240, 37]
FAILED = [0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 2, 0]


def raw(hour=NOW, checked=CHECKED, failed=FAILED):
    """The viewer's /api/status throughput block: the hour as Unix seconds."""
    return dict(hour=hour, checked=list(checked), failed=list(failed))


def viewer(throughput="absent", x86=v4.MUNIN_READY):
    data = v4.viewer(x86)
    if throughput != "absent":
        data["throughput"] = throughput
    return data


def make(data=None, dropped=None, running=True):
    return feed.project_v5(data or viewer(raw()), NOW, lambda: running, dropped)


def sample():
    return json.loads(FIXTURE.read_text())


class Projection(unittest.TestCase):
    def test_fixture_is_the_projection_and_validates(self):
        doc = make()
        self.assertEqual(doc, sample())
        self.assertEqual(feed.decode_any(FIXTURE.read_bytes(), NOW), doc)
        self.assertEqual(feed.decode_v5(FIXTURE.read_bytes(), NOW), doc)
        self.assertEqual(doc["version"], 5)
        self.assertEqual(doc["throughput"], {"hour": "2026-01-01T00:00:00Z", "checked": CHECKED, "failed": FAILED})

    def test_everything_but_version_and_throughput_is_the_version_4_body(self):
        data = viewer(raw())
        v4doc = feed.project_v4(data, NOW, lambda: True)
        doc = make(data)
        self.assertEqual({k: v for k, v in doc.items() if k not in ("version", "throughput")},
                         {k: v for k, v in v4doc.items() if k != "version"})
        self.assertEqual(doc["waves"], v4doc["waves"])  # the wave rows stay; only the page's panel changes

    def test_no_throughput_is_null_and_the_key_is_present(self):
        for data in (viewer(), viewer(None)):
            doc = make(data)
            self.assertIn("throughput", doc)
            self.assertIsNone(doc["throughput"])

    def test_the_hour_is_stamped_as_utc(self):
        doc = make(viewer(raw(hour=NOW - 3600)))
        self.assertEqual(doc["throughput"]["hour"], "2025-12-31T23:00:00Z")

    def test_a_block_that_fails_the_contract_is_null_with_a_logged_reason(self):
        v4doc = feed.project_v4(viewer(), NOW, lambda: True)
        bad = {
            "short list": raw(checked=CHECKED[:23]),
            "long list": raw(failed=FAILED + [0]),
            "negative": raw(checked=[-1] + CHECKED[1:]),
            "over the bound": raw(failed=[1000001] + FAILED[1:]),
            "a bool": raw(checked=[True] + CHECKED[1:]),
            "a float": raw(checked=[1.0] + CHECKED[1:]),
            "a string": raw(checked=["1"] + CHECKED[1:]),
            "off the hour": raw(hour=NOW - 1),
            "in the future": raw(hour=NOW + 3600),
            "too old": raw(hour=NOW - 7200),
            "bool hour": raw(hour=True),
            "string hour": raw(hour="2026-01-01T00:00:00Z"),
            "extra key": dict(raw(), more=[]),
            "missing key": {k: v for k, v in raw().items() if k != "failed"},
            "not a dict": [1, 2],
            "lists not lists": raw(checked=tuple(CHECKED)[:23]),
        }
        for name, block in bad.items():
            with self.subTest(case=name):
                dropped = []
                doc = make(viewer(block), dropped)
                self.assertIsNone(doc["throughput"])
                self.assertEqual({k: v for k, v in doc.items() if k not in ("version", "throughput")},
                                 {k: v for k, v in v4doc.items() if k != "version"})
                self.assertEqual([d["kind"] for d in dropped], ["throughput"])
                self.assertTrue(dropped[0]["rule"])
                self.assertNotIn("PRIVATE", json.dumps(dropped))

    def test_a_bad_block_leaves_the_rest_of_a_busy_snapshot_whole(self):
        data = viewer(raw(checked=[2000000] + CHECKED[1:]))
        doc = make(data)
        feed.validate_v5(doc, NOW)
        self.assertIsNone(doc["throughput"])
        self.assertEqual(doc["fleet"], feed.project_v4(data, NOW, lambda: True)["fleet"])

    def test_the_hour_may_be_the_one_before_utc(self):
        # A snapshot stamped on the hour itself may carry the hour that just ended.
        doc = make(viewer(raw(hour=NOW - 3600)))
        self.assertEqual(doc["throughput"]["hour"], "2025-12-31T23:00:00Z")

    def test_the_hour_an_hour_and_a_second_back_is_refused(self):
        dropped = []
        self.assertIsNone(make(viewer(raw(hour=NOW - 3601)), dropped)["throughput"])

    def test_every_count_at_the_bound_is_valid(self):
        top = [feed.PER_HOUR] * 24
        doc = make(viewer(raw(checked=top, failed=top)))
        self.assertEqual(doc["throughput"]["checked"], top)

    def test_only_the_three_keys_leave(self):
        data = viewer(raw())
        data["throughput"]["boards"] = ["PRIVATE"]
        self.assertIsNone(make(data)["throughput"])  # an extra key is a block the contract refuses
        self.assertNotIn("PRIVATE", body_of(make(data)).decode())

    def test_stale_source_is_still_refused(self):
        data = viewer(raw())
        data["stale"] = True
        with self.assertRaises(feed.Refused):
            make(data)


class Sizes(unittest.TestCase):
    def worst(self):
        """The version 4 worst case plus a throughput block with all 48 counts at 1000000."""
        doc = v4.Sizes.worst(v4.Sizes())
        top = [1000000] * 24
        doc.update(version=5, throughput=dict(hour="2026-01-01T00:00:00Z", checked=top, failed=list(top)))
        return doc

    def test_largest_valid_body_fits_the_cap_compact(self):
        doc = self.worst()
        feed.validate_v5(doc, NOW)
        compact, spaced, indented = len(body_of(doc)), len(json.dumps(doc)), len(json.dumps(doc, indent=2))
        print("largest v5 body: %d compact, %d default separators, %d indented (cap %d)"
              % (compact, spaced, indented, feed.MAX_BYTES_V5), file=sys.stderr)
        self.assertLessEqual(compact, 16384)
        self.assertLessEqual(spaced, 16384)
        feed.decode_v5(body_of(doc), NOW)
        # The site's own worst case is larger when indented (16605 bytes); only compact is sent.
        padded = body_of(doc) + b" " * (16385 - compact)
        with self.assertRaises(ValueError):
            feed.decode_v5(padded, NOW)

    def test_the_publisher_writes_compact_bodies(self):
        for body in (body_of(make()), body_of(make(viewer(raw(checked=[feed.PER_HOUR] * 24))))):
            self.assertNotIn(b"\n ", body)
            self.assertNotIn(b": ", body)
            self.assertEqual(body.count(b"\n"), 1)

    def test_cap(self):
        raw_body = FIXTURE.read_bytes()
        feed.decode_v5(raw_body.ljust(feed.MAX_BYTES_V5), NOW)
        with self.assertRaises(ValueError):
            feed.decode_v5(raw_body.ljust(feed.MAX_BYTES_V5 + 1), NOW)
        with self.assertRaises(ValueError):
            feed.decode_any(raw_body.ljust(feed.MAX_BYTES_V5 + 1), NOW)
        with self.assertRaises(ValueError):
            feed.decode_v5(b"", NOW)


class Unchanged(unittest.TestCase):
    def test_older_output_and_validators(self):
        self.assertEqual(feed.project_v4(v4.viewer(v4.MUNIN_READY), NOW, lambda: True), v4.sample())
        self.assertEqual(feed.project_v3(v4.viewer(v4.MUNIN_READY), NOW, lambda: True), v3.sample())
        self.assertEqual(feed.project_v2(v2.viewer(), NOW, lambda: True), v2.sample())
        self.assertEqual(feed.project(v1tests.local(), NOW), json.loads(v1tests.FIXTURE.read_text()))
        for decoder in (feed.decode, feed.decode_v2, feed.decode_v3, feed.decode_v4):
            with self.assertRaises(ValueError):
                decoder(FIXTURE.read_bytes(), NOW)
        with self.assertRaises(ValueError):
            feed.decode_v5(v4.FIXTURE.read_bytes(), NOW)

    @patch.object(feed.http.client, "HTTPConnection")
    def test_exports_v1_to_v4_ignore_the_throughput_key(self, connect):
        response = connect.return_value.getresponse.return_value
        response.status = 200
        response.getheader.return_value = "application/json"
        data = viewer(raw())
        response.read.return_value = json.dumps(data).encode()
        self.assertEqual(feed.export(NOW, version=3, running=lambda: True), body_of(v3.sample()))
        self.assertEqual(feed.export(NOW, version=4, running=lambda: True), body_of(v4.sample()))
        self.assertEqual(feed.export(NOW, version=5, running=lambda: True), body_of(sample()))
        response.read.return_value = json.dumps(v2.viewer()).encode()
        self.assertEqual(feed.export(NOW, version=2, running=lambda: True), body_of(v2.sample()))
        response.read.return_value = json.dumps(dict(v1tests.local(), throughput=raw())).encode()
        self.assertEqual(feed.export(v1tests.NOW), body_of(v1tests.sample()))

    @patch.object(feed.http.client, "HTTPConnection")
    def test_export_of_an_older_viewer_without_the_key_is_null(self, connect):
        response = connect.return_value.getresponse.return_value
        response.status = 200
        response.getheader.return_value = "application/json"
        response.read.return_value = json.dumps(viewer()).encode()
        doc = json.loads(feed.export(NOW, version=5, running=lambda: True))
        self.assertIsNone(doc["throughput"])

    def test_publisher_template_sends_version_6(self):
        # The site deployed the v6 receiver on 2026-12-21 (greybeard-marscomap 66d0d19).
        text = (HERE / "systemd" / "cluster-watch-publish.service.in").read_text()
        self.assertIn("\nEnvironment=CLUSTER_FEED_VERSION=6\n", text)
        self.assertIn("public_feed.py --version ${CLUSTER_FEED_VERSION} ", text)
        self.assertIn("cluster-watch-v${CLUSTER_FEED_VERSION}.json", text)

def put(doc, path, value):
    row = doc
    *keys, end = path.split(".")
    for key in keys:
        row = row[int(key)] if key.isdigit() else row[key]
    row[int(end) if end.isdigit() else end] = value


class Validator(unittest.TestCase):
    def reject(self, mutate):
        doc = sample()
        mutate(doc)
        with self.assertRaises(ValueError):
            feed.validate_v5(doc, NOW)
        with self.assertRaises(ValueError):
            feed.decode_v5(json.dumps(doc).encode(), NOW)

    def test_fixture_and_null_are_valid(self):
        feed.validate_v5(sample(), NOW)
        doc = sample()
        doc["throughput"] = None
        feed.validate_v5(doc, NOW)

    def test_version_and_keys(self):
        self.reject(lambda d: d.update(version=4))
        self.reject(lambda d: d.update(version=6))
        self.reject(lambda d: d.update(version=True))
        self.reject(lambda d: d.pop("throughput"))
        self.reject(lambda d: d.update(extra=1))
        self.reject(lambda d: d["throughput"].pop("hour"))
        self.reject(lambda d: d["throughput"].pop("checked"))
        self.reject(lambda d: d["throughput"].pop("failed"))
        self.reject(lambda d: d["throughput"].update(extra=[]))
        for value in ([], "x", 5, True):
            self.reject(lambda d, v=value: d.update(throughput=v))

    def test_hour_rules(self):
        for hour in ("2026-01-01T00:00:01Z", "2026-01-01T00:01:00Z", "2025-12-31T23:30:00Z",
                     "2026-01-01T01:00:00Z",  # later than utc
                     "2025-12-31T22:00:00Z",  # more than 3600 s before utc
                     "2026-01-01 00:00:00", "2026-01-01T00:00:00+00:00", "2026-01-01T00:00:00.5Z", "", None, 0, True,
                     "2026-1-1T00:00:00Z"):
            with self.subTest(hour=hour):
                self.reject(lambda d, h=hour: put(d, "throughput.hour", h))
        for hour in ("2026-01-01T00:00:00Z", "2025-12-31T23:00:00Z"):
            doc = sample()
            doc["throughput"]["hour"] = hour
            feed.validate_v5(doc, NOW)

    def test_hour_is_checked_against_utc_not_the_clock(self):
        block = sample()["throughput"]  # hour 2026-01-01T00:00:00Z
        for utc in (NOW, NOW + 1, NOW + 3599, NOW + 3600):
            feed.check_throughput(block, utc)
        for utc in (NOW - 1, NOW + 3601, NOW + 86400):
            with self.assertRaises(ValueError):
                feed.check_throughput(block, utc)

    def test_list_lengths(self):
        for key in ("checked", "failed"):
            for length in (0, 1, 23, 25, 48):
                with self.subTest(key=key, length=length):
                    self.reject(lambda d, k=key, n=length: put(d, "throughput." + k, [0] * n))
            self.reject(lambda d, k=key: put(d, "throughput." + k, None))
            self.reject(lambda d, k=key: put(d, "throughput." + k, {"0": 0}))

    def test_counts_are_integers_from_0_to_1000000(self):
        for key in ("checked", "failed"):
            for bad in (-1, 1000001, 1.0, 0.5, "1", None, True, False, [0], {"a": 1}, float("inf")):
                with self.subTest(key=key, bad=bad):
                    self.reject(lambda d, k=key, b=bad: put(d, "throughput.%s.5" % k, b))
            for good in (0, 1000000):
                doc = sample()
                put(doc, "throughput.%s.23" % key, good)
                feed.validate_v5(doc, NOW)

    def test_version_4_rules_still_apply(self):
        self.reject(lambda d: put(d, "fleet.holds.power", 99))
        self.reject(lambda d: put(d, "x86.slots_cap", 0))
        self.reject(lambda d: d["job"].update(title="<b>"))

    def test_duplicate_keys_and_nan_refused(self):
        text = FIXTURE.read_text()
        with self.assertRaises(ValueError):
            feed.decode_v5(text.replace('"hour"', '"hour": "2026-01-01T00:00:00Z", "hour"', 1).encode(), NOW)
        with self.assertRaises(ValueError):
            feed.decode_v5(text.replace('"failed": [', '"failed": [NaN,', 1).encode(), NOW)

    def test_decode_any_picks_by_claimed_version(self):
        self.assertEqual(feed.decode_any(FIXTURE.read_bytes(), NOW)["version"], 5)
        self.assertEqual(feed.decode_any(v4.FIXTURE.read_bytes(), NOW)["version"], 4)
        self.assertEqual(feed.decode_any(v3.FIXTURE.read_bytes(), NOW)["version"], 3)
        doc = sample()
        doc["version"] = 4  # a version 4 claim with a throughput key is a version 4 refusal
        with self.assertRaises(ValueError):
            feed.decode_any(json.dumps(doc).encode(), NOW)


class Files(unittest.TestCase):
    @patch.object(feed.time, "time", return_value=NOW)
    def test_v5_outbox_is_separate(self, _):
        with tempfile.TemporaryDirectory() as folder:
            box = Path(folder)
            feed.save(v4.FIXTURE.read_bytes(), box, feed.V4_FILE)
            feed.save(FIXTURE.read_bytes(), box, feed.V5_FILE)
            self.assertEqual((box / "cluster-watch-v5.json").read_bytes(), FIXTURE.read_bytes())
            self.assertEqual((box / "cluster-watch-v5.json").stat().st_mode & 0o777, 0o600)
            self.assertEqual(sorted(p.name for p in box.iterdir()),
                             ["cluster-watch-v4.json", "cluster-watch-v5.json"])
            with self.assertRaises(ValueError):
                feed.save(b'{"untrusted":"PRIVATE"}', box, feed.V5_FILE)

    @patch.object(feed.time, "time", return_value=NOW)
    def test_main_version_5(self, _):
        with tempfile.TemporaryDirectory() as folder:
            with patch.object(feed, "export", return_value=FIXTURE.read_bytes()) as export, \
                    patch.object(sys, "argv", ["public_feed.py", "--version", "5", "--outbox", folder]):
                feed.main()
            export.assert_called_once_with(version=5, dropped=[])
            self.assertEqual([p.name for p in Path(folder).iterdir()], ["cluster-watch-v5.json"])
        out = io.StringIO()
        with patch.object(sys, "argv", ["public_feed.py", "--check"]), \
                patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(FIXTURE.read_bytes()))), \
                contextlib.redirect_stdout(out):
            feed.main()
        self.assertEqual(out.getvalue(), "Valid Cluster watch v5 snapshot.\n")
        with patch.object(sys, "argv", ["public_feed.py", "--version", "6"]), self.assertRaises(SystemExit):
            feed.main()

    def test_a_healed_throughput_is_logged_once_an_hour_without_data(self):
        dropped = []
        make(viewer(raw(checked=[2000000] + CHECKED[1:])), dropped)
        with tempfile.TemporaryDirectory() as folder, patch.object(feed, "log") as log:
            feed.log_dropped(dropped, folder, 5, NOW)
            feed.log_dropped(dropped, folder, 5, NOW + 60)
            self.assertEqual(log.call_count, 1)
            self.assertIn("throughput sent as null rule=", log.call_args[0][0])
            self.assertNotIn("2000000", log.call_args[0][0])
            feed.log_dropped(dropped, folder, 5, NOW + 3600)
            self.assertEqual(log.call_count, 2)


class Publisher(pubtests.Case):
    def setUp(self):
        super().setUp()
        self.file = self.box / "cluster-watch-v5.json"
        self.file.write_bytes(FIXTURE.read_bytes())

    def test_sends_the_v5_file_unchanged_with_its_own_state(self):
        self.state = None
        with pubtests.Stub([(200, '{"stored": true}')]) as stub:
            self.assertEqual(self.go(stub.url), pub.OK)
        self.assertEqual(stub.seen[0][2], FIXTURE.read_bytes())
        self.assertEqual(json.loads((self.box / "publish-state-v5.json").read_text())["acked"], NOW)
        for other in ("publish-state.json", "publish-state-v2.json", "publish-state-v3.json",
                      "publish-state-v4.json"):
            self.assertFalse((self.box / other).exists())

    def test_v5_rejection_is_recorded_and_not_resent(self):
        self.state = None
        with pubtests.Stub([(400, "throughput: breaks its rules")]) as stub:
            self.assertEqual(self.go(stub.url), pub.REJECTED)
            self.assertEqual(self.go(stub.url), pub.OK)
            self.assertEqual(len(stub.seen), 1)
        self.assertEqual(json.loads((self.box / "publish-state-v5.json").read_text())["rejected"], [NOW])

    def test_invalid_v5_is_refused_without_sending(self):
        doc = sample()
        doc["throughput"]["checked"][0] = True
        self.file.write_bytes(json.dumps(doc).encode())
        with pubtests.Stub([(200, "{}")]) as stub:
            self.assertEqual(self.go(stub.url), pub.REFUSED)
        self.assertEqual(stub.seen, [])

    def test_oversize_v5_is_refused(self):
        self.file.write_bytes(FIXTURE.read_bytes().ljust(feed.MAX_BYTES_V5 + 1, b" "))
        with pubtests.Stub([(200, "{}")]) as stub:
            self.assertEqual(self.go(stub.url), pub.REFUSED)
        self.assertEqual(stub.seen, [])


class FromTheLedger(unittest.TestCase):
    """The viewer's own throughput block runs through the producer and the validator."""

    def test_a_ledger_block_projects_and_validates(self):
        import test_server_throughput as ledger
        import server
        with tempfile.TemporaryDirectory() as pool, patch.object(server.spool, "POOL", Path(pool)):
            folder = Path(pool) / "jobs" / "x-1" / "wave-0000"
            ledger.put(folder / "plan", dict(assignments={"a": {}}))
            ledger.put(folder / "finish", ledger.START + 1)
            ledger.put(folder / "checked", dict(accepted=[1, 2], verified=[1, 2], failed={"f": []}, lost=[],
                                                refused=["r"], peaks={}, tolerated=0))
            block = server.hourly_throughput(ledger.GENERATED)
        dropped = []
        built = feed.throughput_block(block, ledger.GENERATED, dropped)
        self.assertEqual(dropped, [])
        self.assertEqual((built["checked"][23], built["failed"][23]), (2, 1))
        feed.check_throughput(built, ledger.GENERATED)


if __name__ == "__main__":
    unittest.main()

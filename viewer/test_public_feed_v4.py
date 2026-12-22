"""Schema version 4 (x86 totals) producer, validator and publisher tests. All data is synthetic.

The contract is greybeard-marscomap docs/cluster-feed.md at 2016b6a.
"""
import contextlib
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
import test_publish_feed as pubtests

NOW = v2.NOW
FIXTURE = HERE / "public-v4.json.example"
body_of = v2.body_of
HOST_NAMES = ("x86-munin", "x86-saga", "munin.internal", "saga.internal", "x86_64")


def sample():
    return json.loads(FIXTURE.read_text())


def host(name, state, slots=4, age=None, enabled=None):
    enabled = state != "disabled" if enabled is None else enabled
    return dict(name=name, state=state, enabled=enabled, slots=slots, arch="x86_64", probe_age_s=age,
                slots_ready=slots if state == "ready" else 0, not_applicable=["gpio"])


def group(*hosts, available=True):
    if not available:
        return dict(available=False, reason="OSError: evidence unreadable")
    return dict(available=True, hw_class="x86", hosts=list(hosts))


MUNIN_READY = group(host("x86-munin", "ready", 4, 37), host("x86-saga", "disabled", 4))


def viewer(x86="absent"):
    data = v3.general_viewer()
    if x86 != "absent":
        data["x86"] = x86
    return data


def make(data=None, running=True):
    return feed.project_v4(data or viewer(MUNIN_READY), NOW, lambda: running)


def totals(*hosts):
    return feed.x86_totals(group(*hosts))


class Projection(unittest.TestCase):
    def test_fixture_is_the_projection_and_validates(self):
        doc = make()
        self.assertEqual(doc, sample())
        self.assertEqual(feed.decode_any(FIXTURE.read_bytes(), NOW), doc)
        self.assertEqual(feed.decode_v4(FIXTURE.read_bytes(), NOW), doc)
        self.assertEqual(doc["version"], 4)
        self.assertEqual(doc["x86"], {"hosts": dict(ready=1, pending=0, held=0, offline=0, stale=0, disabled=1),
                                      "slots_ready": 4, "slots_cap": 4, "oldest_probe_s": 37})

    def test_everything_but_version_and_x86_is_the_version_3_body(self):
        data = viewer(MUNIN_READY)
        v3doc = feed.project_v3(data, NOW, lambda: True)
        doc = make(data)
        self.assertEqual({k: v for k, v in doc.items() if k not in ("version", "x86")},
                         {k: v for k, v in v3doc.items() if k != "version"})
        self.assertEqual(doc["fleet"], v3doc["fleet"])  # x86 is never counted in fleet

    def test_munin_ready_and_saga_disabled(self):
        self.assertEqual(totals(host("m", "ready", 4, 37), host("s", "disabled", 2)),
                         {"hosts": dict(ready=1, pending=0, held=0, offline=0, stale=0, disabled=1),
                          "slots_ready": 4, "slots_cap": 4, "oldest_probe_s": 37})

    def test_no_hosts_is_null(self):
        self.assertIsNone(feed.x86_totals(group()))
        self.assertIsNone(make(viewer(group()))["x86"])

    def test_all_disabled_has_zero_cap_and_no_age(self):
        out = totals(host("a", "disabled"), host("b", "disabled"))
        self.assertEqual((out["slots_cap"], out["slots_ready"], out["oldest_probe_s"]), (0, 0, None))
        feed.check_x86(out)

    def test_all_enabled_offline_has_null_age(self):
        out = totals(host("a", "offline", 4), host("b", "offline", 2), host("c", "disabled"))
        self.assertEqual((out["hosts"]["offline"], out["slots_cap"], out["slots_ready"], out["oldest_probe_s"]),
                         (2, 6, 0, None))
        self.assertIn("oldest_probe_s", out)

    def test_stale_pending_held(self):
        out = totals(host("a", "stale", 4, 5000), host("b", "pending", 2, 100), host("c", "held", 1, 7),
                     host("d", "ready", 3, 9))
        self.assertEqual(out, {"hosts": dict(ready=1, pending=1, held=1, offline=0, stale=1, disabled=0),
                               "slots_ready": 3, "slots_cap": 10, "oldest_probe_s": 5000})

    def test_age_of_disabled_and_offline_hosts_is_never_used(self):
        out = totals(host("a", "ready", 4, 10), host("b", "disabled", 4, 99999), host("c", "offline", 4, 88888))
        self.assertEqual(out["oldest_probe_s"], 10)

    def test_probed_host_without_a_readable_age_gives_null(self):
        self.assertIsNone(totals(host("a", "ready", 4, None))["oldest_probe_s"])

    def test_age_older_than_a_week_reads_as_a_week(self):
        self.assertEqual(totals(host("a", "stale", 4, 10**7))["oldest_probe_s"], 604800)

    def test_unavailable_or_malformed_x86_is_null_and_pi_export_survives(self):
        v3doc = feed.project_v3(viewer(), NOW, lambda: True)
        bad = [group(available=False), None, "x", [], dict(available=True), dict(available=True, hosts=None),
               group(host("a", "ready", 4, 1, enabled=False)), group(host("a", "weird")),
               group(host("a", "ready", 0, 1)), group(host("a", "ready", 17, 1)),
               group(host("a", "ready", True, 1)), group(host("a", "ready", 4, -1)),
               group(host("a", "ready", 4, 1.5)), group({"state": "ready"})] + \
              [group(*[host("h%d" % n, "ready", 1, 1) for n in range(65)])]
        for case in bad:
            with self.subTest(case=str(case)[:60]):
                for data in (viewer(case), viewer("absent")):
                    doc = make(data)
                    self.assertIsNone(doc["x86"])
                    self.assertEqual({k: v for k, v in doc.items() if k not in ("version", "x86")},
                                     {k: v for k, v in v3doc.items() if k != "version"})

    def test_a_missing_key_does_not_fail_the_export(self):
        self.assertIsNone(make(viewer())["x86"])

    def test_no_host_name_or_address_in_the_body(self):
        body = body_of(make()).decode()
        for needle in HOST_NAMES:
            self.assertNotIn(needle, body)
        data = viewer(group(host("PRIVATE-NAME", "ready", 4, 5)))
        data["x86"]["hosts"][0]["address"] = "PRIVATE-ADDRESS"
        self.assertNotIn("PRIVATE", body_of(make(data)).decode())

    def test_stale_source_is_refused(self):
        with self.assertRaises(ValueError):
            feed.project_v4(viewer(MUNIN_READY), NOW + 301)


class Sizes(unittest.TestCase):
    def worst(self):
        """The version 3 worst case plus the widest x86 block: every count two digits, age a week."""
        doc = v3.Sizes.worst(v3.Sizes())
        doc.update(version=4, x86=dict(hosts=dict(ready=10, pending=10, held=10, offline=10, stale=10, disabled=10),
                                       slots_ready=160, slots_cap=800, oldest_probe_s=604800))
        return doc

    def test_largest_valid_body_fits_the_cap(self):
        doc = self.worst()
        feed.validate_v4(doc, NOW)
        compact, indented = len(body_of(doc)), len(json.dumps(doc, indent=2))
        spaced = len(json.dumps(doc))
        print("largest v4 body: %d compact, %d default separators, %d indented (cap %d)"
              % (compact, spaced, indented, feed.MAX_BYTES_V4), file=sys.stderr)
        for size in (compact, spaced, indented):
            self.assertLess(size, feed.MAX_BYTES_V4)
        feed.decode_v4(body_of(doc), NOW)

    def test_widest_digits(self):
        doc = self.worst()
        doc["x86"] = dict(hosts=dict(ready=64, pending=0, held=0, offline=0, stale=0, disabled=0),
                          slots_ready=1024, slots_cap=1024, oldest_probe_s=604800)
        feed.validate_v4(doc, NOW)
        self.assertLess(len(json.dumps(doc, indent=2)), feed.MAX_BYTES_V4)

    def test_cap(self):
        raw = FIXTURE.read_bytes()
        feed.decode_v4(raw.ljust(feed.MAX_BYTES_V4), NOW)
        with self.assertRaises(ValueError):
            feed.decode_v4(raw.ljust(feed.MAX_BYTES_V4 + 1), NOW)
        with self.assertRaises(ValueError):
            feed.decode_any(raw.ljust(feed.MAX_BYTES_V4 + 1), NOW)
        with self.assertRaises(ValueError):
            feed.decode_v4(b"", NOW)


class Unchanged(unittest.TestCase):
    def test_older_output_and_validators(self):
        self.assertEqual(feed.project_v3(viewer(MUNIN_READY), NOW, lambda: True), v3.sample())
        self.assertEqual(feed.project_v2(v2.viewer(), NOW, lambda: True), v2.sample())
        self.assertEqual(feed.project(v1tests.local(), NOW), json.loads(v1tests.FIXTURE.read_text()))
        for decoder in (feed.decode, feed.decode_v2, feed.decode_v3):
            with self.assertRaises(ValueError):
                decoder(FIXTURE.read_bytes(), NOW)
        with self.assertRaises(ValueError):
            feed.decode_v4(v3.FIXTURE.read_bytes(), NOW)

    @patch.object(feed.http.client, "HTTPConnection")
    def test_exports_are_byte_identical_and_v4_has_x86(self, connect):
        response = connect.return_value.getresponse.return_value
        response.status = 200
        response.getheader.return_value = "application/json"
        response.read.return_value = json.dumps(viewer(MUNIN_READY)).encode()
        self.assertEqual(feed.export(NOW, version=3, running=lambda: True), body_of(v3.sample()))
        self.assertEqual(feed.export(NOW, version=4, running=lambda: True), body_of(sample()))
        response.read.return_value = json.dumps(v2.viewer()).encode()
        self.assertEqual(feed.export(NOW, version=2, running=lambda: True), body_of(v2.sample()))
        response.read.return_value = json.dumps(v1tests.local()).encode()
        self.assertEqual(feed.export(v1tests.NOW), body_of(v1tests.sample()))

    def test_publisher_template_export_and_send_agree(self):
        # The export version and the file sent must name the same version, whichever it is.
        # v6 (interrupted status) since 2026-12-21; the v4 switch once left them apart.
        import re
        text = (HERE / "systemd" / "cluster-watch-publish.service.in").read_text()
        exported = re.findall(r"public_feed\.py --version (\S+) ", text)
        sent = re.findall(r"cluster-watch-v(\S+)\.json", text)
        self.assertEqual(exported, ["${CLUSTER_FEED_VERSION}"])
        self.assertEqual(sent, ["${CLUSTER_FEED_VERSION}"])
        self.assertEqual(re.findall(r"(?m)^Environment=CLUSTER_FEED_VERSION=(\d+)$", text), ["6"])

def put(doc, path, value):
    row = doc
    *keys, end = path.split(".")
    for key in keys:
        row = row[int(key)] if key.isdigit() else row[key]
    row[end] = value


def hosts(**counts):
    return dict(dict(ready=1, pending=0, held=0, offline=0, stale=0, disabled=1), **counts)


class Validator(unittest.TestCase):
    def reject(self, mutate):
        doc = sample()
        mutate(doc)
        with self.assertRaises(ValueError, msg=mutate):
            feed.decode_v4(json.dumps(doc).encode(), NOW)

    def accept(self, x86):
        doc = sample()
        doc["x86"] = x86
        feed.decode_v4(json.dumps(doc).encode(), NOW)

    def test_x86_null_is_valid(self):
        self.accept(None)

    def test_version_and_key(self):
        for value in (3, 5, "4", True, None):
            self.reject(lambda d, v=value: put(d, "version", v))

        def drop(doc):
            del doc["x86"]
        self.reject(drop)
        self.reject(lambda d: d.update(extra=1))
        self.reject(lambda d: d["x86"].update(extra=1))
        self.reject(lambda d: d["x86"].pop("oldest_probe_s"))
        self.reject(lambda d: d["x86"]["hosts"].update(extra=0))
        self.reject(lambda d: d["x86"]["hosts"].pop("stale"))
        self.reject(lambda d: d["x86"].update(hosts=None))
        for value in ([], "x", 1, True):
            self.reject(lambda d, v=value: d.update(x86=v))

    def test_types_and_bounds(self):
        for path, values in (("x86.hosts.ready", (-1, 65, 1.0, "1", True, None)),
                             ("x86.hosts.disabled", (-1, 65, 1.0, True)),
                             ("x86.hosts.offline", (-1, 65, 0.5)),
                             ("x86.slots_ready", (-1, 1025, 4.0, "4", True, None)),
                             ("x86.slots_cap", (-1, 1025, 4.0, "4", True, None)),
                             ("x86.oldest_probe_s", (-1, 604801, 37.5, "37", True, float("nan")))):
            for value in values:
                with self.subTest(path=path, value=value):
                    self.reject(lambda d, p=path, v=value: put(d, p, v))

    def test_hosts_add_up_to_at_most_64(self):
        self.accept(dict(hosts=hosts(ready=1, disabled=63), slots_ready=4, slots_cap=4, oldest_probe_s=1))
        self.reject(lambda d: put(d, "x86.hosts.disabled", 64))

    def test_cap_agreement(self):
        none_enabled = dict(hosts=hosts(ready=0, disabled=2), slots_ready=0, slots_cap=0, oldest_probe_s=None)
        self.accept(none_enabled)
        self.accept(dict(hosts=hosts(ready=0, disabled=0), slots_ready=0, slots_cap=0, oldest_probe_s=None))
        self.accept(dict(hosts=hosts(ready=1, disabled=1), slots_ready=16, slots_cap=16, oldest_probe_s=0))
        self.reject(lambda d: d.update(x86=dict(none_enabled, slots_cap=1)))  # nonzero with none enabled
        self.reject(lambda d: put(d, "x86.slots_cap", 0))  # zero with one enabled
        self.reject(lambda d: put(d, "x86.slots_cap", 17))  # over 16 per enabled host
        self.reject(lambda d: d["x86"].update(slots_cap=6, slots_ready=17, hosts=hosts(ready=1, offline=1,
                                                                                        disabled=0)))

    def test_ready_agreement(self):
        self.reject(lambda d: put(d, "x86.slots_ready", 0))  # ready host, no ready slots
        self.reject(lambda d: put(d, "x86.hosts.ready", 0))  # ready slots, no ready host
        self.reject(lambda d: put(d, "x86.slots_ready", 17))
        # slots_ready may not take the slots an enabled non-ready host holds
        self.reject(lambda d: d["x86"].update(hosts=hosts(ready=1, held=1, disabled=0), slots_ready=4,
                                              slots_cap=4))
        self.accept(dict(hosts=hosts(ready=1, held=1, disabled=0), slots_ready=3, slots_cap=4,
                         oldest_probe_s=3))
        self.accept(dict(hosts=hosts(ready=1, held=1, disabled=0), slots_ready=3, slots_cap=5,
                         oldest_probe_s=3))
        # cap must be at least enabled, and slots_ready at most cap
        self.reject(lambda d: d["x86"].update(hosts=hosts(ready=1, held=1, disabled=0), slots_ready=2,
                                              slots_cap=1))

    def test_oldest_probe_agreement(self):
        offline = dict(hosts=hosts(ready=0, offline=2, disabled=0), slots_ready=0, slots_cap=2)
        self.accept(dict(offline, oldest_probe_s=None))
        self.reject(lambda d: d.update(x86=dict(offline, oldest_probe_s=5)))
        none_enabled = dict(hosts=hosts(ready=0, disabled=1), slots_ready=0, slots_cap=0)
        self.accept(dict(none_enabled, oldest_probe_s=None))
        self.reject(lambda d: d.update(x86=dict(none_enabled, oldest_probe_s=0)))
        self.accept(dict(sample()["x86"], oldest_probe_s=None))  # probed, but no readable time

    def test_version_3_rules_still_apply(self):
        self.reject(lambda d: put(d, "job.soak.pass", 0))
        self.reject(lambda d: put(d, "dispatch", "idle"))
        self.reject(lambda d: put(d, "fleet.ready", 99))

    def test_duplicate_keys_and_nan_refused(self):
        raw = FIXTURE.read_bytes().replace(b'"slots_cap": 4', b'"slots_cap": 4, "slots_cap": 4')
        with self.assertRaises(ValueError):
            feed.decode_v4(raw, NOW)
        with self.assertRaises(ValueError):
            feed.decode_v4(FIXTURE.read_bytes().replace(b'"oldest_probe_s": 37', b'"oldest_probe_s": NaN'), NOW)

    def test_decode_any_picks_by_claimed_version(self):
        self.assertEqual(feed.decode_any(FIXTURE.read_bytes(), NOW)["version"], 4)
        self.assertEqual(feed.decode_any(v3.FIXTURE.read_bytes(), NOW)["version"], 3)
        self.assertEqual(feed.decode_any(v2.FIXTURE.read_bytes(), NOW)["version"], 2)
        self.assertEqual(feed.decode_any(v1tests.FIXTURE.read_bytes(), NOW)["version"], 1)
        with self.assertRaises(ValueError):
            feed.decode_any(FIXTURE.read_bytes().replace(b'"version": 4', b'"version": 5'), NOW)


class Files(unittest.TestCase):
    @patch.object(feed.time, "time", return_value=NOW)
    def test_v4_outbox_is_separate(self, _):
        with tempfile.TemporaryDirectory() as folder:
            box = Path(folder)
            feed.save(v3.FIXTURE.read_bytes(), box, feed.V3_FILE)
            feed.save(FIXTURE.read_bytes(), box, feed.V4_FILE)
            self.assertEqual((box / "cluster-watch-v4.json").read_bytes(), FIXTURE.read_bytes())
            self.assertEqual((box / "cluster-watch-v4.json").stat().st_mode & 0o777, 0o600)
            self.assertEqual(sorted(p.name for p in box.iterdir()),
                             ["cluster-watch-v3.json", "cluster-watch-v4.json"])
            with self.assertRaises(ValueError):
                feed.save(b'{"untrusted":"PRIVATE"}', box, feed.V4_FILE)

    @patch.object(feed.time, "time", return_value=NOW)
    def test_main_version_4(self, _):
        with tempfile.TemporaryDirectory() as folder:
            with patch.object(feed, "export", return_value=FIXTURE.read_bytes()) as export, \
                    patch.object(sys, "argv", ["public_feed.py", "--version", "4", "--outbox", folder]):
                feed.main()
            export.assert_called_once_with(version=4, dropped=[])
            self.assertEqual([p.name for p in Path(folder).iterdir()], ["cluster-watch-v4.json"])
        out = io.StringIO()
        with patch.object(sys, "argv", ["public_feed.py", "--check"]), \
                patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(FIXTURE.read_bytes()))), \
                contextlib.redirect_stdout(out):
            feed.main()
        self.assertEqual(out.getvalue(), "Valid Cluster watch v4 snapshot.\n")
        with patch.object(sys, "argv", ["public_feed.py", "--version", "6"]), self.assertRaises(SystemExit):
            feed.main()


class Publisher(pubtests.Case):
    def setUp(self):
        super().setUp()
        self.file = self.box / "cluster-watch-v4.json"
        self.file.write_bytes(FIXTURE.read_bytes())

    def test_sends_the_v4_file_unchanged_with_its_own_state(self):
        self.state = None
        with pubtests.Stub([(200, '{"stored": true}')]) as stub:
            self.assertEqual(self.go(stub.url), pub.OK)
        self.assertEqual(stub.seen[0][2], FIXTURE.read_bytes())
        self.assertEqual(json.loads((self.box / "publish-state-v4.json").read_text())["acked"], NOW)
        for other in ("publish-state.json", "publish-state-v2.json", "publish-state-v3.json"):
            self.assertFalse((self.box / other).exists())

    def test_v4_rejection_is_recorded_and_not_resent(self):
        self.state = None
        with pubtests.Stub([(400, "x86: breaks its rules")]) as stub:
            self.assertEqual(self.go(stub.url), pub.REJECTED)
            self.assertEqual(self.go(stub.url), pub.OK)
            self.assertEqual(len(stub.seen), 1)
        self.assertEqual(json.loads((self.box / "publish-state-v4.json").read_text())["rejected"], [NOW])

    def test_invalid_v4_is_refused_without_sending(self):
        doc = sample()
        doc["x86"]["slots_cap"] = 0
        self.file.write_bytes(json.dumps(doc).encode())
        with pubtests.Stub([(200, "{}")]) as stub:
            self.assertEqual(self.go(stub.url), pub.REFUSED)
        self.assertEqual(stub.seen, [])

    def test_oversize_v4_is_refused(self):
        self.file.write_bytes(FIXTURE.read_bytes().ljust(feed.MAX_BYTES_V4 + 1, b" "))
        with pubtests.Stub([(200, "{}")]) as stub:
            self.assertEqual(self.go(stub.url), pub.REFUSED)
        self.assertEqual(stub.seen, [])


if __name__ == "__main__":
    unittest.main()

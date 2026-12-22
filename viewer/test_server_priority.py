"""The one write the viewer has (POST /api/priority), and the views and public feeds with x86 primaries
side by side. Synthetic controller state and ephemeral loopback listeners only."""
import http.client
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import public_feed as feed
import server

spool, priorities, job = server.spool, server.priorities, server.general_job
NAMES = ["mars-suite/p%d" % n for n in range(1, 7)]
ARM, SOAK_ARM, SOAK_X86 = "mars-suite/arm", "mars-suite/soak-arm", "mars-suite/soak-x86"


class Pool(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.pool = Path(scratch.name)
        (self.pool / "enrolled").mkdir()
        (self.pool / "requests").mkdir()
        registry = {name: "a" * 64 for name in [*NAMES, ARM, SOAK_ARM, SOAK_X86]}
        member = ("ready", dict(temp="51000", available=256 * 1024, swap=0, now=time.time() - 5,
                                flags="throttled=0x0"))
        for setting in (patch.object(spool, "POOL", self.pool),
                        patch.object(job, "POOL", self.pool),
                        patch.object(job, "REGISTRY", registry),
                        patch.object(server.manage, "state", return_value={"a": member}),
                        patch.object(server, "declared", return_value=(10, "tasks"))):
            setting.start()
            self.addCleanup(setting.stop)
        self.serial = 0

    def put(self, path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value))

    def request(self, workload, lane=spool.X86, status="running", **more):
        self.serial += 1
        ident = "%019d-000000000000" % self.serial
        item = dict(id=ident, status=status, workload=workload, runner="general", lane=lane, build="b",
                    manifest="a" * 64, created=time.time() - 3600 + self.serial,
                    attempts=int(status != "queued"))
        if status != "queued":
            item["started"] = item["created"]
            self.put(self.pool / "jobs" / (ident + "-1") / "progress", dict(total=10, completed=0, assigned=1, wave=1))
        item.update(more)
        self.put(self.pool / "requests" / ident / "job", item)
        return ident

    def soak(self, workload, lane, **more):
        fields = dict(soak=True, issue=4, soak_pass=1, stop="until-removed", primary="0" * 19 + "-000000000000",
                      paused=False, nomination="n-" + workload, priority=1)
        return self.request(workload, lane, **dict(fields, **more))

    def soaks(self):
        self.put(self.pool / "soaks.json", dict(soaks=[
            dict(workload=SOAK_X86, manifest="a" * 64, priority=1, issue=4, stop="until-removed")]))


class Endpoint(Pool):
    def setUp(self):
        super().setUp()
        self.soaks()
        self.viewer = server.Viewer(0, names=["saga.internal"])
        self.addCleanup(self.viewer.server_close)
        thread = threading.Thread(target=self.viewer.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.viewer.shutdown)
        self.port = self.viewer.server_port
        self.host = "127.0.0.1:%d" % self.port

    def send(self, body=None, path="/api/priority", method="POST", **headers):
        """(status, reply). The headers of a good request from the page; None removes one."""
        data = body if isinstance(body, bytes) else json.dumps(
            dict(kind="primary", workload=ARM, priority=5) if body is None else body).encode()
        merged = {"Host": self.host, "Origin": "http://" + self.host, "Content-Type": "application/json",
                  "Content-Length": str(len(data))}
        merged.update({key.replace("_", "-"): value for key, value in headers.items()})
        client = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        self.addCleanup(client.close)
        client.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
        for key, value in merged.items():
            if value is not None:
                client.putheader(key, value)
        client.endheaders(data)
        response = client.getresponse()
        self.assertIsNone(response.getheader("Access-Control-Allow-Origin"))
        return response.status, json.loads(response.read())

    def untouched(self):
        self.assertFalse((self.pool / priorities.FILE).exists())
        self.assertFalse((self.pool / priorities.LOG).exists())

    def test_a_change_from_the_page_is_saved_and_logged(self):
        for name in (None, "saga.internal:%d" % self.port):
            headers = {} if name is None else dict(Host=name, Origin="http://" + name, Sec_Fetch_Site="same-origin")
            status, reply = self.send(**headers)
            self.assertEqual((status, reply["ok"], reply["priority"]), (200, True, 5))
        self.assertEqual(priorities.table(self.pool), {ARM: 5})
        lines = [json.loads(l) for l in (self.pool / priorities.LOG).read_text().splitlines()]
        self.assertEqual([(l["old"], l["new"], l["via"]) for l in lines], [(100, 5, "web")])
        status, reply = self.send(dict(kind="soak", workload=SOAK_X86, priority=9))
        self.assertEqual((status, reply["previous"]), (200, 1))
        entry = json.loads((self.pool / "soaks.json").read_text())["soaks"][0]
        self.assertEqual((entry["priority"], entry["nomination_priority"]), (9, 1))

    def test_another_origin_or_host_cannot_write(self):
        for headers in (dict(Origin="http://evil.example"), dict(Origin=None), dict(Origin="null"),
                        dict(Origin="https://" + self.host), dict(Origin="http://localhost:%d" % self.port),
                        dict(Host="evil.example", Origin="http://evil.example"), dict(Host=None),
                        dict(Sec_Fetch_Site="cross-site"), dict(Sec_Fetch_Site="same-site")):
            self.assertEqual(self.send(**headers)[0], 403, headers)
        self.untouched()

    def test_the_content_type_must_be_json(self):
        for kind in (None, "text/plain", "application/x-www-form-urlencoded", "multipart/form-data",
                     "application/jsonx"):
            self.assertEqual(self.send(Content_Type=kind)[0], 415, kind)
        self.assertEqual(self.send(Content_Type="application/json; charset=UTF-8")[0], 200)

    def test_an_oversize_or_unmeasured_body_is_refused(self):
        big = json.dumps(dict(kind="primary", workload=ARM, priority=5, pad="x" * 600)).encode()
        self.assertEqual(self.send(big)[0], 413)
        self.assertEqual(self.send(b"", Content_Length=None)[0], 411)
        self.assertEqual(self.send(Content_Length="-1")[0], 411)
        self.untouched()

    def test_only_a_registered_workload_and_a_bounded_integer_are_written(self):
        good = dict(kind="primary", workload=ARM, priority=5)
        for body, words in ((dict(good, workload="mars-suite/none"), "not registered"),
                            (dict(good, workload=["x"]), "not registered"),
                            (dict(good, priority=1000), "whole number"), (dict(good, priority=-1), "whole number"),
                            (dict(good, priority="5"), "whole number"), (dict(good, priority=True), "whole number"),
                            (dict(good, priority=2.5), "whole number"), (dict(good, kind="other"), "kind"),
                            (dict(good, kind=["primary"]), "kind"), (dict(good, extra=1), "exactly"),
                            (dict(kind="soak", workload=ARM, priority=1), "no soak entry"),
                            (b"{", "exactly"), (b"[1]", "exactly"), (b"[" * 500, "exactly")):
            status, reply = self.send(body)
            self.assertEqual(status, 400, body)
            self.assertIn(words, reply["error"])
        self.untouched()

    def test_every_other_route_and_method_stays_read_only(self):
        for path in ("/api/status", "/api/runs", "/", "/api/priority?x=1", "/api/priority/"):
            self.assertEqual(self.send(path=path)[0], 405, path)
        for method in ("PUT", "DELETE", "OPTIONS", "PATCH"):
            self.assertEqual(self.send(method=method)[0], 405, method)
        client = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        self.addCleanup(client.close)
        client.request("GET", "/api/priority")
        self.assertEqual(client.getresponse().status, 404)
        self.untouched()

    def test_the_next_poll_shows_the_change(self):
        self.request(ARM, spool.ARM64, "queued")
        row = lambda: server.json.loads(self.viewer.runs.status()[1])["runs"][0]
        self.assertEqual(row()["priority"], 100)
        self.send()
        self.assertEqual(row()["priority"], 5)


class Lanes(Pool):
    def test_every_running_primary_is_listed_in_the_order_it_runs(self):
        for name in NAMES[:3]:
            self.request(name)
        self.request(NAMES[3], status="queued")
        self.request(NAMES[4], status="queued")
        priorities.set_primary(self.pool, NAMES[2], 1, "cli")
        priorities.set_primary(self.pool, NAMES[4], 2, "cli")
        lane = server.runs_snapshot()["lanes"][spool.X86]
        self.assertEqual([p["workload"] for p in lane["primaries"]], [NAMES[2], NAMES[0], NAMES[1]])
        self.assertEqual(lane["primary"]["workload"], NAMES[2])
        self.assertEqual([p["priority"] for p in lane["primaries"]], [1, 100, 100])
        self.assertEqual(lane["next"]["title"], NAMES[4])
        self.assertTrue(all("pace" in p and not p["waiting"] for p in lane["primaries"]))
        self.assertEqual(server.feed7_snapshot()["lanes"]["x86"]["next"]["title"], NAMES[4])

    def test_the_pi_lane_marks_all_but_its_first_running_primary_as_waiting(self):
        self.request(NAMES[0], spool.ARM64)
        self.request(NAMES[1], spool.ARM64)
        priorities.set_primary(self.pool, NAMES[1], 1, "cli")
        lane = server.runs_snapshot()["lanes"][spool.ARM64]
        self.assertEqual([(p["workload"], p["waiting"]) for p in lane["primaries"]],
                         [(NAMES[1], False), (NAMES[0], True)])


class PublicFeeds(Pool):
    """Version 6 counts at most three running requests (public_feed.RUNNING). With 1 to 6 x86 primaries and
    a soak on each lane, every export must still be a body the validator takes."""

    def state(self, primaries, arm_primary):
        if arm_primary:
            self.request(ARM, spool.ARM64)
        self.soak(SOAK_ARM, spool.ARM64, **(dict(paused=True) if arm_primary else {}))
        for name in NAMES[:primaries]:
            self.request(name)
        self.soak(SOAK_X86, spool.X86)
        for name in NAMES[:primaries]:
            priorities.set_primary(self.pool, name, 100 - NAMES.index(name), "cli")     # the newest first
        return primaries + 1 + 1        # running: the x86 primaries, its soak, one on the Pi lane

    def check(self, primaries, arm_primary):
        running = self.state(primaries, arm_primary)
        self.soaks()
        data = server.snapshot()
        now = data["generated_at"]
        self.assertEqual(data["queue"]["running"], running)
        x86_head = NAMES[primaries - 1]
        for project, version in ((feed.project_v3, 3), (feed.project_v4, 4), (feed.project_v5, 5),
                                 (feed.project_v6, 6)):
            dropped = []
            doc = project(data, now, lambda: True, dropped)
            body = json.dumps(doc).encode()
            self.assertEqual(feed.decode_any(body, now), doc)
            self.assertEqual(dropped, [], version)
            self.assertEqual(doc["queue"]["running"], min(running, 3))
            self.assertEqual(doc["queue"]["running"] + doc["queue"]["queued"], running + int(arm_primary))
            self.assertEqual(doc["job"]["title"], ARM if arm_primary else x86_head)
            titles = [row["title"] for row in doc["recent"] if row["status"] == "running"]
            self.assertEqual(len(titles), min(running, 3))
            self.assertIn(x86_head, titles)                 # the x86 lane's first is always listed
            if arm_primary and primaries > 1:
                self.assertIn(NAMES[primaries - 2], titles)     # then the next primary, before a soak
            self.assertNotIn(b"priority", body)
        source = server.feed7_snapshot()
        doc = feed.project_v7(source, source["generated_at"], lambda: True)
        self.assertEqual(feed.decode_any(json.dumps(doc).encode(), source["generated_at"]), doc)
        self.assertEqual(doc["lanes"]["x86"]["primaries"]["total"], primaries)
        self.assertNotIn("priority", json.dumps(doc))


def case(primaries, arm_primary):
    return lambda self: self.check(primaries, arm_primary)


for count in range(1, 7):
    for arm in (False, True):
        setattr(PublicFeeds, "test_%d_x86_primaries%s" % (count, "_and_a_pi_primary" if arm else ""),
                case(count, arm))


if __name__ == "__main__":
    unittest.main()

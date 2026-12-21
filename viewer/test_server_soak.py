"""The viewer's soak queue: scheduler order per lane, from the request records and soak-status.json alone."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import public_feed as feed
import server

PI_A = "mars-suite/modem-110-short"
PI_B = "rhizomatica/mercury-rung-sweep"
PI_C = "mars-suite/hf-primer"
X86 = "mars-suite/kg7hf-110a-x86"
HERE = Path(__file__).resolve().parent


def put(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value))


def entry(name, priority, stop="until-removed"):
    return dict(workload=name, manifest="a" * 64, priority=priority, issue=1, stop=stop)


class SoakQueue(unittest.TestCase):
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
        self.count = 0

    def approve(self, *entries, status=None):
        put(self.pool / "soaks.json", dict(soaks=list(entries)))
        if status is not None:
            put(self.pool / "soak-status.json", status)

    def make_pass(self, item, status="completed", **more):
        """A soak pass of an entry; later calls are later passes."""
        self.count += 1
        key = f"{self.count:019d}-000000000000"
        lane = "x86_64" if item["workload"] == X86 else "arm64"
        record = dict(id=key, workload=item["workload"], runner="general", lane=lane, soak=True,
                      nomination=server.spool.nomination(item), attempts=1, status=status,
                      created=1000 + self.count, started=2000 + self.count, finished=2100 + self.count,
                      soak_pass=1, stop=item["stop"], **more)
        put(self.pool / "requests" / key / "job", record)
        if status == "completed":
            put(self.pool / "requests" / key / "result",
                dict(workload=item["workload"], tasks=3, accepted=3, missing=0))
        return key

    def queue(self):
        data = server.snapshot()
        return data, {lane["lane"]: lane["rows"] for lane in data["soak_queue"]["lanes"]}

    def test_three_entries_in_rotation_run_in_scheduler_order(self):
        a, b, c = entry(PI_A, 1), entry(PI_B, 2), entry(PI_C, 100)
        self.make_pass(a)       # A ran first, B second, C never: C's first pass is next, then A, then B
        self.make_pass(b)
        self.approve(a, b, c, status={"0:" + PI_A: "eligible, turn 2", "1:" + PI_B: "eligible, turn 3",
                                      "2:" + PI_C: "eligible"})
        _, rows = self.queue()
        self.assertEqual([(r["position"], r["workload"]) for r in rows["arm64"]],
                         [("next", PI_C), ("2", PI_A), ("3", PI_B)])
        self.assertEqual(rows["x86_64"], [])
        self.assertEqual(rows["arm64"][0]["state"], "eligible")
        self.assertEqual(rows["arm64"][1]["state"], "eligible, turn 2")
        self.assertIsNone(rows["arm64"][0]["last_outcome"])
        self.assertEqual(rows["arm64"][1]["last_outcome"], "completed")
        self.assertEqual(rows["arm64"][1]["last_started"], 2001)

    def test_round_robin_follows_the_oldest_pass_not_the_priority(self):
        a, b = entry(PI_A, 1), entry(PI_B, 2)
        self.make_pass(a)
        self.make_pass(b)
        self.make_pass(a)       # A went again after B: B has waited longest
        self.approve(a, b, status={"0:" + PI_A: "eligible", "1:" + PI_B: "eligible"})
        _, rows = self.queue()
        self.assertEqual([r["workload"] for r in rows["arm64"]], [PI_B, PI_A])

    def test_the_running_pass_is_first_with_its_progress(self):
        a, b, c = entry(PI_A, 1), entry(PI_B, 2), entry(PI_C, 100)
        self.make_pass(a)
        self.make_pass(b)
        key = self.make_pass(c, status="running")
        root = self.pool / "jobs" / (key + "-1")
        put(root / "progress", dict(completed=1, wave=1, assigned=0, total=7))
        (root / "accepted").mkdir(parents=True, exist_ok=True)
        for n in range(2):
            (root / "accepted" / f"t{n}.zip").write_bytes(b"x")
        self.approve(a, b, c, status={"0:" + PI_A: "eligible, turn 2", "1:" + PI_B: "eligible, turn 3",
                                      "2:" + PI_C: "eligible"})
        _, rows = self.queue()
        arm = rows["arm64"]
        self.assertEqual([(r["position"], r["workload"]) for r in arm],
                         [("running", PI_C), ("next", PI_A), ("2", PI_B)])
        self.assertEqual(arm[0]["progress"], dict(completed=2, total=7))
        self.assertEqual(arm[0]["last_outcome"], "running")
        self.assertIsNone(arm[1]["progress"])

    def test_a_halted_entry_goes_last_with_its_reason(self):
        a, b, c = entry(PI_A, 1), entry(PI_B, 2), entry(PI_C, 100)
        self.make_pass(a, status="failed", failure="verifier refused")
        self.approve(a, b, c, status={"0:" + PI_A: "a pass failed; edit or remove the entry to approve again",
                                      "1:" + PI_B: "eligible", "2:" + PI_C: "eligible, turn 2"})
        _, rows = self.queue()
        self.assertEqual([(r["position"], r["workload"]) for r in rows["arm64"]],
                         [("next", PI_B), ("2", PI_C), (None, PI_A)])
        last = rows["arm64"][2]
        self.assertEqual(last["state"], "a pass failed; edit or remove the entry to approve again")
        self.assertEqual(last["last_outcome"], "failed: verifier refused")

    def test_an_entry_the_status_file_does_not_know_goes_last(self):
        self.approve(entry(PI_A, 1), status={})
        _, rows = self.queue()
        self.assertEqual((rows["arm64"][0]["position"], rows["arm64"][0]["state"]), (None, "not yet evaluated"))

    def test_a_passes_entry_shows_k_of_n_and_the_others_their_stop(self):
        a = entry(PI_A, 1, {"passes": 5})
        b = entry(PI_B, 2)
        c = entry(PI_C, 3, {"until": 1798675200})
        for _ in range(2):
            self.make_pass(a)
        self.make_pass(a, status="interrupted", failure="idle restart")   # not a completed pass
        for _ in range(3):
            self.make_pass(b)
        self.approve(a, b, c, status={"0:" + PI_A: "eligible", "1:" + PI_B: "eligible, turn 2",
                                      "2:" + PI_C: "eligible, turn 3"})
        _, rows = self.queue()
        by = {r["workload"]: r for r in rows["arm64"]}
        self.assertEqual(by[PI_A]["stop"], "2 of 5")
        self.assertEqual(by[PI_B]["stop"], "3, until removed")
        self.assertEqual(by[PI_C]["stop"], "0, until 2026-12-31")
        self.assertEqual(by[PI_A]["last_outcome"], "interrupted: idle restart")
        self.assertEqual(by[PI_A]["passes_done"], 2)

    def test_entries_split_by_lane_and_each_lane_numbers_itself(self):
        a, x = entry(PI_A, 1), entry(X86, 1)
        self.make_pass(a)
        self.approve(a, x, status={"0:" + PI_A: "eligible", "1:" + X86: "eligible"})
        _, rows = self.queue()
        self.assertEqual([(r["position"], r["workload"]) for r in rows["arm64"]], [("next", PI_A)])
        self.assertEqual([(r["position"], r["workload"]) for r in rows["x86_64"]], [("next", X86)])

    def test_no_soaks_file_is_an_empty_queue(self):
        data, rows = self.queue()
        self.assertEqual((data["soak_queue"]["available"], rows), (True, {"arm64": [], "x86_64": []}))

    def test_a_bad_soaks_file_never_fails_the_page(self):
        (self.pool / "soaks.json").write_text("{not json")
        data = server.snapshot()
        self.assertTrue(data["soak_queue"]["available"])
        self.assertTrue(data["soak_queue"]["problem"])
        with patch.object(server.spool, "soak_entries", side_effect=RuntimeError):
            self.assertFalse(server.snapshot()["soak_queue"]["available"])

    def test_the_viewer_ranks_with_the_scheduler_function(self):
        a, b = entry(PI_A, 1), entry(PI_B, 2)
        self.approve(a, b, status={"0:" + PI_A: "eligible", "1:" + PI_B: "eligible, turn 2"})
        with patch.object(server.spool, "soak_rank", wraps=server.spool.soak_rank) as ranked:
            self.queue()
        self.assertTrue(ranked.called)

    def test_the_public_feed_does_not_carry_the_queue(self):
        a = entry(PI_A, 1)
        self.make_pass(a)
        self.approve(a, status={"0:" + PI_A: "eligible"})
        data = server.snapshot()
        self.assertTrue(data["soak_queue"]["lanes"][0]["rows"])
        bare = {k: v for k, v in data.items() if k != "soak_queue"}
        now = data["generated_at"]
        for name in ("project", "project_v2", "project_v3", "project_v4", "project_v5", "project_v6"):
            with self.subTest(version=name):
                call = getattr(feed, name)
                extra = () if name in ("project", "project_v2") else (lambda: True,)
                full = call(data, now, *extra)
                self.assertEqual(full, call(bare, now, *extra))
                self.assertNotIn("soak_queue", full)

    def test_the_page_places_the_soak_section_after_recent_jobs(self):
        html = (HERE / "index.html").read_text()
        self.assertLess(html.index('id="queue"'), html.index('id="soak"'))
        self.assertLess(html.index('id="recent"'), html.index('id="soak-lanes"'))
        script = (HERE / "app.js").read_text()
        self.assertLess(script.index("renderJobs();\n    try { renderSoak"), script.index("if (newWaves) renderChart"))


if __name__ == "__main__":
    unittest.main()

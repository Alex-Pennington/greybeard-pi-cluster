"""Guards against the 2026-12-21 feed freeze: /api/status took 9 to 22 s against the exporter's timeout.

Counts parses instead of timing them, so it cannot flake: each pinned job file may be parsed once.
"""
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import contextlib

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "provision"))
import server
import public_feed as feed
import general_job as job

MANIFESTS, TASKS = 30, 5000


def fake_load(raw):
    """Stands in for the YAML parser, which takes about two seconds on a 5,000-task file: the test counts calls."""
    name = raw.split(b"\n", 1)[0].decode()
    project, job_name = name.split("/")
    return dict(project=project, job_name=job_name,
                tasks=[dict(id="t%05d" % i, group="short", seed=[1, 1], params=dict(row="r%05d" % i)) for i in range(TASKS)])


class SnapshotCost(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        (self.root / "enrolled").mkdir()
        registry, self.names = {}, []
        for index in range(MANIFESTS):
            name = "mars-suite/big-%02d" % index
            raw = name.encode() + b"\n" + b"# padding\n" * 20000  # a large registered job file
            folder = self.root / "workloads" / name
            folder.mkdir(parents=True)
            (folder / "job.yaml").write_bytes(raw)
            registry[name] = hashlib.sha256(raw).hexdigest()
            self.names.append(name)
            key = "%019d-000000000000" % index
            path = self.root / "requests" / key / "job"
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps(dict(id=key, workload=name, runner="general", lane="arm64", attempts=1,
                                            status="completed", started=10 + index, finished=20 + index)))
            (path.parent / "result").write_text(json.dumps(dict(workload=name, tasks=TASKS, accepted=TASKS, missing=0)))
        for target, attribute, value in ((job, "WORKLOADS", self.root / "workloads"), (job, "REGISTRY", registry),
                                         (server.spool, "POOL", self.root), (server, "HERE", self.root)):
            patcher = patch.object(target, attribute, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = patch.object(server.manage, "state", return_value={})
        patcher.start()
        self.addCleanup(patcher.stop)
        server._unit_cache.clear()
        job._SPECS.clear()

    def test_a_snapshot_parses_each_registered_manifest_at_most_once(self):
        with patch.object(job, "load", side_effect=fake_load) as load:
            first = server.snapshot()
            parses = load.call_count
            server.snapshot()
            server.snapshot()
        self.assertGreater(parses, 0)  # the fixture really reaches the parser
        self.assertLessEqual(parses, MANIFESTS)
        self.assertEqual(load.call_count, parses)  # later snapshots parse nothing
        self.assertEqual(first["recent"][0]["total"], TASKS)

    def test_the_status_response_stays_inside_the_feed_export_limit(self):
        body = json.dumps(server.snapshot(), allow_nan=False).encode()
        self.assertLess(len(body), 65536)  # the exporter reads at most this much
        self.assertGreaterEqual(feed.EXPORT_TIMEOUT_S, 30)  # the incident's 5 s is not coming back


class SlowBuildLog(unittest.TestCase):
    def build(self, took):
        clock = iter([100.0, 100.0, 100.0 + took, 100.0 + took])  # cache check, start, end, next deadline
        errors = io.StringIO()
        with patch.object(server, "snapshot", return_value={"version": 1}), \
                patch.object(server.time, "monotonic", side_effect=lambda: next(clock)), \
                contextlib.redirect_stderr(errors):
            status, _ = server.Cache().status()
        self.assertEqual(status, 200)
        return errors.getvalue()

    def test_a_build_over_five_seconds_logs_one_line_with_its_duration(self):
        lines = self.build(7.3).splitlines()
        self.assertEqual(len(lines), 1)
        self.assertIn("slow snapshot build 7.3s", lines[0])

    def test_a_quick_build_logs_nothing(self):
        self.assertEqual(self.build(0.4), "")
        self.assertEqual(self.build(5.0), "")


class RunViewCost(unittest.TestCase):
    """/api/runs over a 2,000-request ledger: finished requests are read once, so a warm build is quick."""
    REQUESTS = 2000

    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        root = Path(scratch.name)
        (root / "enrolled").mkdir()
        names = ("mars-suite/modem-110-short", "rhizomatica/mercury-rung-sweep", "mars-suite/modem-110-full-x86")
        for index in range(self.REQUESTS):
            key = "%019d-%012x" % (index, index)
            name = names[index % 3]
            status = "running" if index == self.REQUESTS - 1 else ("completed", "interrupted", "failed")[index % 3]
            record = dict(id=key, workload=name, runner="general", attempts=1, status=status, created=index,
                          started=10 + index, finished=20 + index, failure=None if status == "completed"
                          else "reviewed build changed", lane="x86_64" if name.endswith("-x86") else "arm64")
            if index % 7 == 3 and index > 0:
                record["requeued_from"] = "%019d-%012x" % (index - 1, index - 1)
            path = root / "requests" / key / "job"
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps(record))
            if status == "completed":
                (path.parent / "result").write_text(json.dumps(dict(workload=name, tasks=4, accepted=4, missing=0)))
            folder = root / "jobs" / (key + "-1")
            (folder / "accepted").mkdir(parents=True)
            (folder / "context").write_text(json.dumps(dict(workload=name, manifest="m", bundle="b", worker="w")))
            for task in range(4):
                (folder / "accepted" / ("%032x.zip" % (index * 4 + task))).write_bytes(b"z")
        for target, attribute, value in ((server.spool, "POOL", root),):
            patcher = patch.object(target, attribute, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        server._link_cache.clear()
        self.addCleanup(server._link_cache.clear)

    def test_a_warm_run_view_build_stays_inside_its_budget(self):
        started = time.monotonic()
        first = server.runs_snapshot()
        cold = time.monotonic() - started
        started = time.monotonic()
        again = server.runs_snapshot()
        warm = time.monotonic() - started
        self.assertEqual(first["requests"], self.REQUESTS)
        self.assertEqual(len(again["runs"]), server.RUN_ROWS)
        self.assertLess(cold, 30)   # once per viewer start
        self.assertLess(warm, 1.0)  # every 5 s poll (0.18 s measured): far under the exporter's 30 s, which never reads it


if __name__ == "__main__":
    unittest.main()

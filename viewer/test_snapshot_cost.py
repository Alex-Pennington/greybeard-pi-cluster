"""Guards against the 2026-12-21 feed freeze: /api/status took 9 to 22 s against the exporter's timeout.

Counts parses instead of timing them, so it cannot flake: each pinned job file may be parsed once.
"""
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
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


if __name__ == "__main__":
    unittest.main()

"""Offline tests of the transport for the submitted 792-case matrix."""
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import matrix_job as job
import spool


class Dispatch(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.root = Path(scratch.name)
        self.addCleanup(scratch.cleanup)
        for module in (spool, job):
            override = patch.object(module, "POOL", self.root)
            override.start()
            self.addCleanup(override.stop)

    def test_placements(self):
        cases = [f"case-{i}" for i in range(792)]
        names = {f"board-{i}" for i in range(80)}
        placements = []
        while cases:
            assigned = job.wave_plan(cases, names, {}, len(placements))
            self.assertEqual(len(set(assigned.values())), len(assigned))
            self.assertLessEqual(len(assigned), 80)
            placements.append(len(assigned))
            cases = [c for c in cases if c not in assigned.values()]
        self.assertEqual(sum(placements), 792)
        self.assertEqual(placements[:4], [1, 4, 16, 80])
        self.assertEqual(job.wave_plan(["a"], {"x", "y"}, {"a": {"x"}}, 3), {"y": "a"})

    @patch.object(job, "fingerprint", return_value="v1")
    def test_one_ticket_survives_wave_boundaries(self, fingerprint):
        key = spool.enqueue("policy", 6)["id"]
        ready = {"a": ("ready", {}), "b": ("ready", {})}
        with patch.object(job, "submit", return_value=None) as run:
            spool.consume("policy", {"a": ("ready", {}), "b": ("held", {})}, None, self.fail)
            run.assert_not_called()
            for _ in range(6):
                spool.consume("policy", ready, None, self.fail)
            self.assertEqual(run.call_count, 6)
            self.assertTrue(all(args.kwargs["folder_name"] == key + "-1" for args in run.call_args_list))
        self.assertEqual(spool.report(key)["attempts"], 1)
        self.assertEqual(spool.report(key)["status"], "running")
        fingerprint.return_value = "v2"
        spool.consume("policy", ready, None, self.fail)
        self.assertEqual(spool.report(key)["status"], "interrupted")

    def test_private_paths_and_archive_bounds(self):
        with zipfile.ZipFile(io.BytesIO(), "w") as archive:
            archive.writestr("../../bad", b"invalid")
            self.assertRaises(ValueError, job.check_zip, archive)

    def test_changed_inputs_and_expected_misses(self):
        ref = {"render_sha256": "original", "alex_stream_exact": "0", "alex_whole_q": "3.10"}
        row = dict(ref, alex_stream_exact=0)
        self.assertEqual(job.differences(row, ref), {})
        row.update(render_sha256="other", alex_whole_q="3.11")
        self.assertEqual(set(job.differences(row, ref)), {"render_sha256", "alex_whole_q"})

    def test_restart_keeps_winner(self):
        root = self.root
        (root / "accepted").mkdir()
        spec = dict(base="a", name="board")
        info = dict(wall=12, rss_kib=1000, scratch_bytes=100, samples=[dict(temp=50000)])
        with patch.object(job, "verify", return_value=(info, [])):
            for i in range(2):
                wave = root / str(i)
                wave.mkdir()
                (wave / "plan").write_text(json.dumps(dict(assignments={"board": spec})))
                (wave / "board.zip").write_bytes(bytes([i]))
                if i == 0:
                    for _ in range(2):
                        self.assertEqual(job.reconcile_wave(root, wave, {})["accepted"], ["a"])
                else:
                    self.assertRaises(ValueError, job.reconcile_wave, root, wave, {})
        self.assertEqual((root / "accepted/a.zip").read_bytes(), b"\x00")

    def test_missing_evidence_stays_open(self):
        wave = self.root / "wave"
        wave.mkdir()
        (wave / "plan").write_text(json.dumps(dict(assignments={"board": dict(base="case")})))
        result = job.reconcile_wave(self.root, wave, {})
        self.assertEqual(result["accepted"], [])
        self.assertIn("board", result["failed"])

    def test_unhealthy_or_wrong_boot(self):
        spec = dict(boot="a", base="b")
        point = dict(temp=55000, available=400000, swap=0, carrier=1, flags="throttled=0x0")
        net = dict.fromkeys(["rx_errors", "tx_errors", "rx_dropped", "tx_dropped", "collisions"], 0)
        row = dict(spec, bundle=job.BUNDLE, arch="aarch64", exit=0, samples=[point, point],
                   affinity=[0], rss_kib=10000, polls=4, cpu_seconds=2, wall=2.1, before=net, after=net)
        job.metrics(row, spec)
        for changed in (dict(boot="x"), dict(samples=[point, dict(point, swap=1)]),
                        dict(samples=[point, dict(point, flags="throttled=0x50005")]),
                        dict(rss_kib=524288), dict(wall=float("nan")), dict(exit=2)):
            self.assertRaises(ValueError, job.metrics, dict(row, **changed), spec)

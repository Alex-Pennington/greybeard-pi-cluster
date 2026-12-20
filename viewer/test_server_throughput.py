"""Hourly cluster throughput from the controller's job ledger. Synthetic folders in a scratch pool only."""
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import server

HOUR = 3600
GENERATED = int(time.time())
START = GENERATED // HOUR * HOUR  # the current UTC hour
FIRST = START - 23 * HOUR  # the oldest hour shown


def put(path, value, text=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(value if text else json.dumps(value))


class Ledger(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.pool = Path(scratch.name)
        patcher = patch.object(server.spool, "POOL", self.pool)
        patcher.start()
        self.addCleanup(patcher.stop)
        server._unit_cache.clear()
        self.serial = 0

    def root(self, x86=False):
        self.serial += 1
        base = self.pool / ("x86/jobs" if x86 else "jobs")
        return base / ("%019d-000000000000-1" % self.serial)

    def general(self, root, number, finish, verified=0, failed=0, lost=0, refused=0, checked=True):
        folder = root / ("wave-%04d" % number)
        put(folder / "plan", dict(assignments={"w%d" % i: {} for i in range(4)}))
        put(folder / "start", (finish or 0) - 60)
        if finish is not None:
            put(folder / "finish", finish)
        if checked:
            put(folder / "checked", dict(accepted=list(range(verified)), verified=list(range(verified)),
                                         failed={"f%d" % i: ["E", "x"] for i in range(failed)},
                                         lost=["l%d" % i for i in range(lost)],
                                         refused=["r%d" % i for i in range(refused)], peaks={}, tolerated=0))
        return folder

    def matrix(self, root, number, finish, accepted=0, failed=0):
        folder = root / ("wave-%04d" % number)
        put(folder / "plan", dict(assignments={}))
        put(folder / "start", finish - 60)
        put(folder / "finish", finish)
        put(folder / "checked", dict(accepted=list(range(accepted)),
                                     failed={"f%d" % i: ["E", "x"] for i in range(failed)},
                                     peaks={}, wall=[]))
        return folder

    def run_at(self, generated=GENERATED):
        return server.hourly_throughput(generated)

    def slot(self, hour_start):
        return (hour_start - FIRST) // HOUR


class Binning(Ledger):
    def test_empty_ledger_is_24_zero_hours(self):
        out = self.run_at()
        self.assertEqual(out, dict(hour=START, checked=[0] * 24, failed=[0] * 24))

    def test_no_ledger_folder_at_all(self):
        self.assertEqual(self.run_at()["checked"], [0] * 24)

    def test_hour_is_the_start_of_the_newest_utc_hour(self):
        for generated in (START, START + 1, START + HOUR - 1):
            self.assertEqual(self.run_at(generated)["hour"], START)
        self.assertEqual(self.run_at(START + HOUR)["hour"], START + HOUR)

    def test_a_wave_counts_in_the_hour_it_finished(self):
        root = self.root()
        self.general(root, 0, START - 2 * HOUR + 10, verified=3, failed=1)
        out = self.run_at()
        self.assertEqual(out["checked"][21], 3)
        self.assertEqual(out["failed"][21], 1)
        self.assertEqual(sum(out["checked"]), 3)

    def test_on_the_hour_boundary_the_wave_belongs_to_the_new_hour(self):
        root = self.root()
        self.general(root, 0, START - HOUR, verified=5)  # exactly on the hour: the hour that starts there
        self.general(root, 1, START - HOUR - 0.5, verified=7)  # half a second before: the earlier hour
        out = self.run_at()
        self.assertEqual((out["checked"][22], out["checked"][21]), (5, 7))

    def test_the_current_partial_hour_is_the_last_element(self):
        root = self.root()
        self.general(root, 0, START, verified=2)  # the first second of the hour
        self.general(root, 1, GENERATED, verified=4)
        out = self.run_at()
        self.assertEqual(out["checked"][23], 6)

    def test_oldest_hour_is_kept_and_the_one_before_rolls_off(self):
        root = self.root()
        self.general(root, 0, FIRST, verified=9)  # first second of the oldest hour: kept
        self.general(root, 1, FIRST - 1, verified=11)  # one second earlier: rolled off
        out = self.run_at()
        self.assertEqual(out["checked"][0], 9)
        self.assertEqual(sum(out["checked"]), 9)

    def test_the_window_rolls_when_the_hour_changes(self):
        root = self.root()
        self.general(root, 0, FIRST + 5, verified=9)
        self.assertEqual(self.run_at(START + HOUR)["checked"], [0] * 24)  # that hour is now 25 hours back
        later = self.run_at(START)["checked"]
        self.assertEqual(later[0], 9)
        shifted = self.run_at(START + HOUR)["checked"]
        self.assertEqual(shifted, [0] * 24)

    def test_a_finish_beyond_the_current_hour_is_not_counted(self):
        root = self.root()
        self.general(root, 0, START + HOUR + 5, verified=4)
        self.assertEqual(sum(self.run_at()["checked"]), 0)

    def test_an_in_flight_wave_counts_when_it_finishes(self):
        root = self.root()
        self.general(root, 0, None, verified=4, checked=False)  # planned and started, not checked
        self.assertEqual(sum(self.run_at()["checked"]), 0)
        put(root / "wave-0000" / "finish", GENERATED - 5)
        put(root / "wave-0000" / "checked", dict(accepted=[1, 2, 3], verified=[1, 2, 3], failed={}, lost=[],
                                                 refused=[], peaks={}, tolerated=0))
        self.assertEqual(self.run_at()["checked"][23], 3)

    def test_several_waves_in_one_hour_add_up(self):
        root, other = self.root(), self.root()
        for n in range(3):
            self.general(root, n, START - HOUR + 100 * n, verified=10)
        self.general(other, 0, START - HOUR + 7, verified=1, failed=2)
        out = self.run_at()
        self.assertEqual((out["checked"][22], out["failed"][22]), (31, 2))


class Counting(Ledger):
    def test_refusals_are_not_counted_and_lost_receipts_are_failures(self):
        root = self.root()
        self.general(root, 0, START + 1, verified=5, failed=2, lost=3, refused=4)
        out = self.run_at()
        self.assertEqual((out["checked"][23], out["failed"][23]), (5, 5))

    def test_a_wave_of_only_refusals_counts_nothing(self):
        root = self.root()
        self.general(root, 0, START + 1, refused=6)
        out = self.run_at()
        self.assertEqual((sum(out["checked"]), sum(out["failed"])), (0, 0))

    def test_a_matrix_task_with_six_waveforms_counts_one(self):
        root = self.root()
        self.matrix(root, 0, START + 1, accepted=40, failed=3)
        out = self.run_at()
        self.assertEqual((out["checked"][23], out["failed"][23]), (40, 3))

    def test_general_checked_uses_verified_not_accepted(self):
        root = self.root()
        folder = self.general(root, 0, START + 1, verified=2)
        checked = json.loads((folder / "checked").read_text())
        checked["accepted"] = [1]  # a duplicate winner is not a second receipt
        put(folder / "checked", checked)
        self.assertEqual(self.run_at()["checked"][23], 2)

    def test_replay_phases_count_their_boards(self):
        root = self.root()
        for phase, boards in (("qualification-1", 1), ("qualification-2", 1), ("fleet", 80)):
            folder = root / phase
            put(folder / "plan", dict(assignments={"b%d" % i: {} for i in range(boards)}))
            put(folder / "start", START)
            put(folder / "finish", START + 5)
            put(folder / "verified", dict(resources={}))
        out = self.run_at()
        self.assertEqual((out["checked"][23], out["failed"][23]), (82, 0))

    def test_a_replay_phase_not_yet_verified_counts_nothing(self):
        root = self.root()
        put(root / "fleet" / "plan", dict(assignments={"b": {}}))
        put(root / "fleet" / "start", START)
        self.assertEqual(sum(self.run_at()["checked"]), 0)

    def test_pi_campaign_attempt_counts_outcomes_and_unreturned_tasks(self):
        root = self.root()
        folder = root / "attempt-000"
        put(folder / "decisions", [dict(start=0, count=8, host="h", exit=0, signal=0,
                                        outcomes=["accepted"] * 8, failed=False),
                                   dict(start=8, count=8, host="h", exit=1, signal=0,
                                        outcomes=["accepted"] * 3, failed=True),
                                   dict(start=16, count=8, host="h", exit=0, signal=0,
                                        outcomes=["replayed"] * 8, failed=False)])
        out = self.run_at()
        self.assertEqual((out["checked"][23], out["failed"][23]), (19, 5))

    def test_x86_ledger_in_the_x86_folder(self):
        root = self.root(x86=True)
        put(root / "decisions", [[0, "h", True, ["accepted"] * 8], [8, "h", False, ["accepted"] * 2],
                                 [16, "h", False, []]])
        out = self.run_at()
        self.assertEqual((out["checked"][23], out["failed"][23]), (10, 6 + 8))

    def test_x86_share_inside_a_pi_job_leaves_out_rows_moved_to_the_pis(self):
        root = self.root()
        put(root / "x86-decisions", [[0, "h", True, ["accepted"] * 8], [8, "h", True, ["accepted"] * 8]])
        put(root / "x86-dropped.json", [8, 9, 10, 11, 12, 13, 14, 15])
        out = self.run_at()
        self.assertEqual((out["checked"][23], out["failed"][23]), (8, 0))

    def test_x86_slice_matches_the_controller(self):
        sys.path.insert(0, str(HERE.parent / "provision"))
        import x86
        self.assertEqual(server.X86_SLICE, x86.SLICE)

    def test_counts_are_held_at_the_sites_bound(self):
        root = self.root()
        with patch.object(server, "PER_HOUR", 5):
            self.general(root, 0, START + 1, verified=9, failed=7)
            out = self.run_at()
        self.assertEqual((out["checked"][23], out["failed"][23]), (5, 5))


class Skipping(Ledger):
    def test_an_unreadable_wave_is_skipped_and_the_rest_count(self):
        root = self.root()
        self.general(root, 0, START + 1, verified=4)
        bad = self.general(root, 1, START + 2, verified=4)
        (bad / "checked").write_text("{not json")
        worse = self.general(root, 2, START + 3, verified=4)
        put(worse / "checked", dict(verified="x", failed={}, lost=[]))
        typed = self.general(root, 3, START + 4, verified=4)
        put(typed / "checked", dict(verified=[1], failed=[], lost=[]))
        missing = self.general(root, 4, START + 5, verified=4)
        put(missing / "checked", dict(failed={}))
        self.assertEqual(self.run_at()["checked"][23], 4)

    def test_a_symlinked_checked_file_is_skipped(self):
        root = self.root()
        folder = self.general(root, 0, START + 1, verified=4)
        (folder / "checked").unlink()
        outside = self.pool / "outside"
        put(outside, dict(accepted=[1], verified=[1], failed={}, lost=[]))
        (folder / "checked").symlink_to(outside)
        self.assertEqual(sum(self.run_at()["checked"]), 0)

    def test_a_missing_finish_falls_back_to_when_the_wave_was_checked(self):
        root = self.root()
        self.general(root, 0, None, verified=3)  # checked now, no finish stamp
        self.assertEqual(self.run_at()["checked"][23], 3)

    def test_a_nonsense_finish_falls_back_the_same_way(self):
        root = self.root()
        folder = self.general(root, 0, START + 1, verified=3)
        put(folder / "finish", "PRIVATE", text=True)
        self.assertEqual(self.run_at()["checked"][23], 3)

    def test_a_job_folder_symlink_is_not_followed(self):
        outside = self.pool / "elsewhere"
        self.general(outside, 0, START + 1, verified=4)
        (self.pool / "jobs").mkdir()
        (self.pool / "jobs" / "link").symlink_to(outside)
        self.assertEqual(sum(self.run_at()["checked"]), 0)

    def test_a_wave_folder_untouched_before_the_window_is_not_read(self):
        root = self.root()
        folder = self.general(root, 0, START + 1, verified=4)
        old = FIRST - 100
        os.utime(folder, (old, old))
        self.assertEqual(sum(self.run_at()["checked"]), 0)

    def test_other_folders_are_ignored(self):
        root = self.root()
        put(root / "cleanup-abc" / "plan", dict(assignments={}))
        put(root / "accepted" / "0.zip", {}, text=False)
        put(root / "summary", dict(accepted=1024))
        self.assertEqual(self.run_at()["checked"], [0] * 24)


class Bounded(Ledger):
    def test_a_wave_is_read_once_until_its_files_change(self):
        root = self.root()
        folder = self.general(root, 0, START + 1, verified=4)
        real = server.read
        with patch.object(server, "read", side_effect=real) as reads:
            self.run_at()
            first = reads.call_count
            self.assertGreater(first, 0)
            self.run_at()
            self.run_at()
            self.assertEqual(reads.call_count, first)
            put(folder / "checked", dict(accepted=[1], verified=[1], failed={}, lost=[], refused=[]))
            os.utime(folder / "checked", ns=(1, time.time_ns() + 5_000_000_000))
            self.run_at()
            self.assertGreater(reads.call_count, first)
        self.assertEqual(self.run_at()["checked"][23], 1)

    def test_an_unreadable_wave_is_not_read_again_until_it_changes(self):
        root = self.root()
        folder = self.general(root, 0, START + 1, verified=4)
        (folder / "checked").write_text("{")
        real = server.read
        with patch.object(server, "read", side_effect=real) as reads:
            self.run_at()
            first = reads.call_count
            self.run_at()
            self.assertEqual(reads.call_count, first)

    def test_the_cache_forgets_waves_that_are_gone(self):
        root = self.root()
        self.general(root, 0, START + 1, verified=4)
        self.run_at()
        self.assertEqual(len(server._unit_cache), 1)
        import shutil
        shutil.rmtree(root)
        self.run_at()
        self.assertEqual(server._unit_cache, {})

    def test_the_scan_is_capped(self):
        root = self.root()
        for n in range(6):
            self.general(root, n, START + 1, verified=1)
        with patch.object(server, "MAX_UNITS", 3):
            self.assertEqual(self.run_at()["checked"][23], 3)

    def test_a_failure_in_the_ledger_never_fails_the_snapshot(self):
        with patch.object(server, "hourly_throughput", side_effect=RuntimeError):
            (self.pool / "enrolled").mkdir()
            with patch.object(server.manage, "state", return_value={}), patch.object(server, "HERE", self.pool):
                data = server.snapshot()
        self.assertIsNone(data["throughput"])

    def test_snapshot_carries_the_block(self):
        root = self.root()
        self.general(root, 0, START + 1, verified=2)
        (self.pool / "enrolled").mkdir()
        with patch.object(server.manage, "state", return_value={}), patch.object(server, "HERE", self.pool):
            data = server.snapshot()
        self.assertEqual(sorted(data["throughput"]), ["checked", "failed", "hour"])
        self.assertEqual(data["throughput"]["hour"], data["generated_at"] // HOUR * HOUR)


if __name__ == "__main__":
    unittest.main()

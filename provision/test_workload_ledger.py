"""The workload owner ledger (./fleet workload): a CLI round trip, validation and the atomic write.

Scratch pool only. The ledger is not a pin input: no CODE, PIN_FILES or WORKER_FILES list names it."""
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import workload_ledger as ledger  # noqa: E402
import general_job  # noqa: E402

AGENT = "tyr-lead-ale-public-orchestrator-1220-2203"


class Ledger(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.pool = Path(scratch.name)

    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with patch.object(sys, "stderr", err):
            code = ledger.main(list(argv), out=out, pool=self.pool)
        return code, out.getvalue(), err.getvalue()

    def test_round_trip(self):
        code, out, _ = self.run_cli("note", "mars-suite/modem-110-full-x86", "--owner-agent", AGENT,
                                    "--owner-host", "Saga", "--kind", "claude",
                                    "--notes", "2400L rows hit bad_alloc; re-pin pending", "--issue", "29")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["mars-suite/modem-110-full-x86"]["owner_agent"], AGENT)
        code, _, _ = self.run_cli("note", "mars-suite/m110a-study-ref-x86", "--owner-agent", "Codex",
                                  "--owner-host", "Munin", "--kind", "codex", "--blocker",
                                  "bundle staging on busy hosts", "--blocker-date", "2026-12-22")
        self.assertEqual(code, 0)
        code, out, _ = self.run_cli("list", "--json")
        data = json.loads(out)
        self.assertEqual(data["version"], 1)
        entry = data["workloads"]["mars-suite/m110a-study-ref-x86"]
        self.assertEqual((entry["owner_host"], entry["owner_kind"], entry["blocker"], entry["blocker_date"]),
                         ("Munin", "codex", "bundle staging on busy hosts", "2026-12-22"))
        self.assertIsInstance(entry["updated"], int)
        code, out, _ = self.run_cli("list")
        self.assertIn(AGENT + "@Saga", out)
        self.assertIn("blocker 2026-12-22: bundle staging on busy hosts", out)
        # A later note changes only what it names; --clear-blocker drops the note and its date.
        self.assertEqual(self.run_cli("note", "mars-suite/m110a-study-ref-x86", "--clear-blocker")[0], 0)
        entry = ledger.load(self.pool)[0]["mars-suite/m110a-study-ref-x86"]
        self.assertNotIn("blocker", entry)
        self.assertNotIn("blocker_date", entry)
        self.assertEqual(entry["owner_agent"], "Codex")
        self.assertEqual(self.run_cli("note", "mars-suite/m110a-study-ref-x86", "--retired", "superseded")[0], 0)
        self.assertEqual(ledger.load(self.pool)[0]["mars-suite/m110a-study-ref-x86"]["retired"], "superseded")
        self.assertEqual(self.run_cli("forget", "mars-suite/m110a-study-ref-x86")[0], 0)
        self.assertEqual(sorted(ledger.load(self.pool)[0]), ["mars-suite/modem-110-full-x86"])

    def test_a_blocker_without_a_date_is_dated_today(self):
        self.assertEqual(self.run_cli("note", "p/j", "--blocker", "waiting")[0], 0)
        self.assertEqual(ledger.load(self.pool)[0]["p/j"]["blocker_date"], ledger.today())

    def test_refusals_write_nothing(self):
        for argv in (("note", "Not A Name/x", "--kind", "human"),
                     ("note", "p/j", "--owner-agent", "bad\nname"),
                     ("note", "p/j", "--blocker", "x" * 301),
                     ("note", "p/j", "--blocker-date", "2026-02-30"),
                     ("note", "p/j", "--blocker", "x", "--clear-blocker"),
                     ("note", "p/j", "--issue", "0"),
                     ("note", "p/j"),
                     ("forget", "p/none")):
            code, _, err = self.run_cli(*argv)
            self.assertEqual(code, 2, argv)
            self.assertTrue(err.startswith("fleet workload: "), argv)
        with self.assertRaises(SystemExit):
            self.run_cli("note", "p/j", "--kind", "robot")
        self.assertFalse(ledger.path(self.pool).exists())

    def test_the_write_is_atomic_private_and_leaves_nothing_behind(self):
        self.run_cli("note", "p/j", "--owner-agent", "a")
        target = ledger.path(self.pool)
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)
        self.assertEqual(sorted(p.name for p in self.pool.iterdir()), ["workloads.json", "workloads.json.lock"])
        before = target.read_bytes()
        with patch.object(ledger.os, "replace", side_effect=OSError("disk")):
            with self.assertRaises(OSError):
                ledger.note("p/j", dict(notes="lost"), pool=self.pool)
        self.assertEqual(target.read_bytes(), before)          # the old file is whole
        self.assertEqual(sorted(p.name for p in self.pool.iterdir()), ["workloads.json", "workloads.json.lock"])

    def test_a_bad_file_is_reported_and_never_overwritten(self):
        ledger.path(self.pool).write_text('{"version": 1, "workloads": {"p/j": {"colour": "red"}}}')
        entries, problem = ledger.load(self.pool)
        self.assertEqual(entries, {})
        self.assertIn("unknown fields", problem)
        code, _, err = self.run_cli("note", "p/j", "--owner-agent", "a")
        self.assertEqual(code, 2)
        self.assertIn("colour", ledger.path(self.pool).read_text())
        self.assertEqual(self.run_cli("list")[0], 2)

    def test_no_file_is_an_empty_ledger(self):
        self.assertEqual(ledger.load(self.pool), ({}, None))
        self.assertEqual(self.run_cli("list")[1], "No ledger entries.\n")

    def test_the_fleet_wrapper_routes_workload(self):
        text = (HERE.parent / "fleet").read_text()
        self.assertIn('if [ "${1-}" = workload ]; then\n    shift\n    exec /usr/bin/python3 -B provision/workload_ledger.py "$@"',
                      text)
        done = subprocess.run([sys.executable, "-B", str(HERE / "workload_ledger.py"), "--help"],
                              capture_output=True, text=True, check=False)
        self.assertEqual(done.returncode, 0)
        self.assertIn("note", done.stdout)

    def test_not_a_pin_input(self):
        import x86_general
        import manage
        for files in (general_job.CODE, general_job.WORKER, x86_general.PIN_FILES, x86_general.WORKER_FILES,
                      manage.POLICY):
            self.assertNotIn("workload_ledger.py", files)


if __name__ == "__main__":
    unittest.main()

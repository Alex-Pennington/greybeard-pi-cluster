"""Offline controller-move tests. No SSH, Ansible or systemd."""
import base64
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

import enroll
import indicators
import manage
import matrix_job
import move_controller as mc
import spool
from inventory import atomic

LAN = "192.0.2."
HERE_NAME = "controller-b.local"
HERE_ADDR = LAN + "10"
OLD = ["controller-a.local", LAN + "9"]
TICKET = "1797773295817867785-9b9479cf254b"
OLD_ROOT = "/srv/old-checkout/local/controller/jobs/" + TICKET + "-1"
TOKEN = hashlib.sha256(OLD_ROOT.encode()).hexdigest()[:32]
REAL_FINGERPRINT = matrix_job.fingerprint
PROVISION = Path(__file__).resolve().parent
MANAGE_ENABLED = mc.manage_enabled
OFFLINE_PLUS = mc.OFFLINE + 60
PUSHED_KEYS = ("target", "power_hold", "held", "awaiting_admin", "held2", "inherited")


def boot(i):
    return "%08x-abcd-abcd-abcd-%012x" % (i, i)


def fingerprint(policy):
    return hashlib.sha256(("matrix-reviewed" + policy).encode()).hexdigest()


def record(i):
    mac = "02:00:00:00:01:%02x" % i
    raw = b"\0\0\0\x0bssh-ed25519\0\0\0\x20" + bytes([i]) * 32
    msg = dict(ssh="ssh-ed25519 " + base64.b64encode(raw).decode(), mac=mac,
               invitation="", boot=boot(i))
    cfg = dict(lan=LAN + "0/24", expires=0, slots=0, invitation="")
    return dict(enroll.identity(cfg, LAN + str(20 + i), msg), source="image")


class Move(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        base = Path(folder.name)
        self.here = base / "provision"
        self.pool = base / "local" / "controller"
        for path in [self.here / p for p in manage.POLICY]:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("reviewed " + path.name)
        self.pool.mkdir(parents=True)
        for sub in ("enrolled", "seen", "snapshots", "requests", "jobs"):
            (self.pool / sub).mkdir()
        self.known = dict(ca="-----BEGIN CERTIFICATE-----\nreviewed\n", port=45953, endpoints=OLD)
        atomic(self.pool / "known.json", json.dumps(self.known))
        atomic(self.pool / "listener.json", json.dumps(dict(dev="eth9", lan=LAN + "0/24")))
        self.modes = {}
        for target, value in ((manage, "HERE"), (manage, "POOL"), (spool, "POOL"), (indicators, "POOL")):
            p = patch.object(target, value, self.here if value == "HERE" else self.pool)
            p.start()
            self.addCleanup(p.stop)
        for target, name, kwargs in (
                (matrix_job, "fingerprint", dict(side_effect=fingerprint)),
                (mc, "manage_active", dict(return_value=False)),
                (mc, "manage_enabled", dict(return_value=False)),
                (mc, "CANARY_WAIT", dict(new=0)),
                (manage, "play", dict(side_effect=AssertionError("no Ansible in offline tests"))),
                (mc, "this_controller", dict(return_value=[HERE_NAME, HERE_ADDR])),
                (indicators, "confirmed", dict(side_effect=lambda rec, row: {} if self.modes.get(
                    rec["name"], "off") is None else {"mode": self.modes.get(rec["name"], "off")}))):
            p = patch.object(target, name, **kwargs)
            p.start()
            self.addCleanup(p.stop)
        self.old_policy = manage.policy()
        atomic(self.pool / "release", json.dumps(dict(policy=self.old_policy, utc=0)))
        self.ticket()

    def ticket(self):
        """A paused #6 ticket: 9 checked waves and 380 accepted hard links."""
        (self.pool / "requests" / TICKET).mkdir()
        spool.save(dict(id=TICKET, status="running", created=1.0, build=fingerprint(self.old_policy),
                        attempts=1, workload=matrix_job.WORKLOAD, started=2.0))
        self.root = self.pool / "jobs" / (TICKET + "-1")
        (self.root / "accepted").mkdir(parents=True)
        base = 0
        for wave, size in enumerate((1, 4, 16, 80, 80, 80, 80, 39, 0)):
            folder = self.root / ("wave-%04d" % wave)
            folder.mkdir()
            names = ["gb-%012x" % n for n in range(size or 2)]
            accepted = []
            for name in names[:size]:
                case = "B-%04d" % base
                base += 1
                (folder / (name + ".zip")).write_bytes(case.encode())
                os.link(folder / (name + ".zip"), self.root / "accepted" / (case + ".zip"))
                accepted.append(case)
            bases = accepted + ["R-%04d" % i for i in range(len(names) - len(accepted))]
            atomic(folder / "plan", json.dumps(dict(
                ticket=TOKEN, assignments={n: dict(boot="b", base=b) for n, b in zip(names, bases)},
                artifact=matrix_job.BUNDLE, bundle="/srv/old-checkout/matrix.zip", action="reserve")))
            atomic(folder / "checked", json.dumps(dict(accepted=accepted, failed={})))
        atomic(self.root / "progress", json.dumps(dict(completed_bases=380, wave=9, assigned=0, total=792)))
        self.assertEqual(base, 380)

    def receipts(self):
        return {str(p.relative_to(self.root)): (p.stat().st_ino, p.stat().st_nlink, p.read_bytes())
                for p in sorted(self.root.rglob("*")) if p.is_file()}

    def worker(self, i, *, age=1000, facts=None, same_boot=True):
        rec = record(i)
        atomic(self.pool / "enrolled" / (rec["name"] + ".json"), json.dumps(rec))
        now = time.time()
        row = dict(boot=boot(i), flags="throttled=0x0", temp="45000", swap=0, available=500000)
        row.update(facts or {})
        atomic(self.pool / "snapshots" / (rec["name"] + ".json"), json.dumps(row))
        atomic(self.pool / "seen" / (rec["name"] + ".json"), json.dumps(dict(
            checked_in=now - age, boot=boot(i) if same_boot else boot(i + 100))))
        return rec["name"]

    def move(self):
        return mc.move(HERE_NAME, HERE_ADDR)

    # --- endpoint rewrite and continuation -------------------------------------------------

    def test_move_carries_ticket_and_receipts_unchanged(self):
        before = self.receipts()
        job = spool.get(TICKET)
        result = self.move()
        self.assertEqual(result["tickets"], 1)
        known = json.loads((self.pool / "known.json").read_bytes())
        self.assertEqual(known, dict(self.known, endpoints=[HERE_NAME, HERE_ADDR]))
        new_policy = manage.policy()
        self.assertNotEqual(new_policy, self.old_policy)
        after = spool.get(TICKET)
        self.assertEqual({k: v for k, v in after.items() if k not in ("build", "continuations")},
                         {k: v for k, v in job.items() if k != "build"})
        self.assertEqual(after["build"], fingerprint(new_policy))
        step, = after["continuations"]
        self.assertEqual((step["old_build"], step["ram_token"]), (job["build"], TOKEN))
        self.assertEqual(self.receipts(), before)
        self.assertEqual(len(list((self.root / "accepted").glob("*.zip"))), 380)
        self.assertEqual(self.move()["already"], True)
        self.assertEqual(spool.get(TICKET), after)
        # The resumed ticket keeps its attempt directory and verified ledger.
        atomic(self.pool / "release", json.dumps(dict(policy=new_policy)))
        with patch.object(matrix_job, "submit", return_value=None) as submit:
            spool.consume(new_policy, {"a": ("ready", {}), "b": ("ready", {})}, None, None)
        self.assertEqual(submit.call_args.kwargs["folder_name"], TICKET + "-1")
        self.assertEqual(spool.get(TICKET)["status"], "running")
        self.assertEqual(spool.get(TICKET)["attempts"], 1)

    def test_without_continuation_the_endpoint_change_fails_the_ticket(self):
        atomic(self.pool / "known.json", json.dumps(dict(self.known, endpoints=[HERE_NAME, HERE_ADDR])))
        with patch.object(matrix_job, "submit") as submit:
            spool.consume(manage.policy(), {"a": ("ready", {}), "b": ("ready", {})}, None, None)
        self.assertEqual(spool.get(TICKET)["failure"], "reviewed build changed")
        submit.assert_not_called()

    def test_refuses_with_a_wave_in_flight(self):
        folder = self.root / "wave-0009"
        folder.mkdir()
        atomic(folder / "plan", json.dumps(dict(ticket=TOKEN, assignments={})))
        self.assertUnmoved(mc.Refused)
        (folder / "plan").unlink()
        folder.rmdir()
        atomic(self.root / "progress", json.dumps(dict(assigned=4)))
        self.assertUnmoved(mc.Refused)
        atomic(self.root / "progress", json.dumps(dict(assigned=0)))
        with (self.pool / "workload.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertUnmoved(mc.Refused)
        with patch.object(mc, "manage_active", return_value=True):
            self.assertUnmoved(mc.Refused)
        self.move()

    def assertUnmoved(self, error):
        known, job, files = (self.pool / "known.json").read_bytes(), spool.get(TICKET), self.receipts()
        with self.assertRaises(error):
            self.move()
        self.assertEqual((self.pool / "known.json").read_bytes(), known)
        self.assertEqual(spool.get(TICKET), job)
        self.assertEqual(self.receipts(), files)
        self.assertFalse((self.pool / mc.JOURNAL).exists())

    def test_refuses_drift_in_any_other_policy_file(self):
        for name in manage.POLICY:
            path = self.here / name
            original = path.read_bytes()
            path.write_bytes(original + b"\n# changed")
            atomic(self.pool / "release", json.dumps(dict(policy=manage.policy())))
            self.assertUnmoved(mc.Refused)
            path.write_bytes(original)
        atomic(self.pool / "release", json.dumps(dict(policy=self.old_policy)))
        atomic(self.pool / "release", json.dumps(dict(policy="unreviewed")))
        self.assertUnmoved(mc.Refused)

    def test_drift_after_the_move_still_fails_the_ticket(self):
        self.move()
        (self.here / "inventory.py").write_text("changed")
        with patch.object(matrix_job, "submit") as submit:
            spool.consume(manage.policy(), {"a": ("ready", {}), "b": ("ready", {})}, None, None)
        self.assertEqual(spool.get(TICKET)["status"], "interrupted")
        submit.assert_not_called()

    def test_endpoints_must_name_this_controller(self):
        for name, addr in ((OLD[0], HERE_ADDR), (HERE_NAME, OLD[1]), ("controller-b", HERE_ADDR),
                           (HERE_NAME, "203.0.113.5"), (HERE_NAME, "not-an-address")):
            with self.assertRaises(ValueError):
                mc.move(name, addr)
        self.assertEqual(json.loads((self.pool / "known.json").read_bytes()), self.known)

    def test_interrupted_move_resumes(self):
        with patch.object(spool, "save", side_effect=OSError("disk")):
            self.assertRaises(OSError, self.move)
        self.assertEqual(json.loads((self.pool / mc.JOURNAL).read_bytes())["state"], "prepared")
        self.assertEqual(spool.get(TICKET)["build"], fingerprint(self.old_policy))
        apply = self.here / "apply.yml"
        apply.write_text("changed")
        self.assertRaises(mc.Refused, self.move)
        apply.write_text("reviewed apply.yml")
        self.move()
        self.assertEqual(spool.get(TICKET)["build"], fingerprint(manage.policy()))
        self.assertRaises(mc.Refused, mc.move, HERE_NAME, HERE_ADDR + "1")

    def test_rollback_restores_old_policy_and_pin(self):
        known, before = (self.pool / "known.json").read_bytes(), self.receipts()
        self.move()
        self.assertEqual(mc.rollback()["rolled_back"], True)
        self.assertEqual((self.pool / "known.json").read_bytes(), known)
        self.assertEqual(manage.policy(), self.old_policy)
        self.assertEqual(spool.get(TICKET)["build"], fingerprint(self.old_policy))
        self.assertEqual(self.receipts(), before)
        self.assertFalse((self.pool / mc.JOURNAL).exists())

    def test_push_back_after_rollback(self):
        self.move()
        names = self.fleet()
        atomic(self.pool / "release", json.dumps(dict(policy=manage.policy())))
        mc.rollback()
        with patch.object(manage, "play") as play:
            self.assertRaises(mc.Refused, mc.push)  # Restored policy not activated.
        play.assert_not_called()
        atomic(self.pool / "release", json.dumps(dict(policy=manage.policy())))
        with patch.object(manage, "play", side_effect=lambda w, s, f, e=(): {n: 0 for n in s}) as play:
            result = mc.push()
        # The rollback push reaches the same target set as the forward push.
        pushed = [n for call in play.call_args_list for n in call.args[1]]
        self.assertEqual(play.call_args_list[0].args[:2], ("move", [names["target"]]))
        self.assertEqual(sorted(pushed), sorted(names[k] for k in PUSHED_KEYS))
        self.assertEqual((result["direction"], result["checked_in"], result["failed"]),
                         ("back", len(PUSHED_KEYS), 0))
        self.assertRaises(mc.Refused, mc.clean_cache)

    def test_rollback_crash_before_archive_cannot_redo_the_move(self):
        known = (self.pool / "known.json").read_bytes()
        self.move()
        real = os.replace

        def crash(src, dst):
            if "rolled-back" in str(dst):
                raise OSError("power cut")
            return real(src, dst)

        with patch.object(os, "replace", side_effect=crash):
            self.assertRaises(OSError, mc.rollback)
        self.assertEqual(json.loads((self.pool / mc.JOURNAL).read_bytes())["state"], "rolled-back")
        self.assertRaises(mc.Refused, self.move)
        self.assertEqual((self.pool / "known.json").read_bytes(), known)
        self.assertEqual(spool.get(TICKET)["build"], fingerprint(self.old_policy))
        self.assertRaises(mc.Refused, mc.push)
        mc.rollback()  # Finishes the archive.
        self.assertFalse((self.pool / mc.JOURNAL).exists())
        self.assertEqual(len(list(self.pool.glob("controller-move-rolled-back-*.json"))), 1)

    def test_rollback_interrupted_midway_cannot_resume_the_move(self):
        with patch.object(spool, "save", side_effect=OSError("disk")):
            self.assertRaises(OSError, self.move)  # Journal left prepared.
        known = (self.pool / "known.json").read_bytes()
        self.assertNotEqual(json.loads(known)["endpoints"], OLD)
        with patch.object(mc, "pin", side_effect=OSError("disk")):
            self.assertRaises(OSError, mc.rollback)
        self.assertEqual(json.loads((self.pool / mc.JOURNAL).read_bytes())["state"], "rolling-back")
        self.assertRaises(mc.Refused, self.move)
        self.assertEqual(json.loads((self.pool / "known.json").read_bytes())["endpoints"], OLD)
        mc.rollback()
        self.assertEqual(manage.policy(), self.old_policy)
        self.assertEqual(spool.get(TICKET)["build"], fingerprint(self.old_policy))

    def test_rollback_refused_after_a_new_wave(self):
        self.move()
        folder = self.root / "wave-0009"
        folder.mkdir()
        atomic(folder / "plan", json.dumps(dict(ticket="0" * 32, assignments={})))
        atomic(folder / "checked", json.dumps(dict(accepted=[], failed={})))
        self.assertRaises(mc.Refused, mc.rollback)
        self.assertEqual(json.loads((self.pool / "known.json").read_bytes())["endpoints"],
                         [HERE_NAME, HERE_ADDR])

    # --- endpoint push --------------------------------------------------------------------

    def fleet(self):
        (self.pool / "drain").mkdir(exist_ok=True)
        (self.pool / "power-hold").mkdir(exist_ok=True)
        atomic(self.pool / "admin.json", json.dumps({}))
        names = dict(
            target=self.worker(1), checked_in=self.worker(2, age=30),
            drained=self.worker(3), power_hold=self.worker(4),
            held=self.worker(5, facts=dict(temp="80000")),
            awaiting_admin=self.worker(6), unverified_boot=self.worker(7, same_boot=False),
            held2=self.worker(8, facts=dict(flags="throttled=0x50000")),
            unconfirmed=self.worker(9),
            inherited=self.worker(10, facts=dict(serial="s10")),
            operator_drain=self.worker(11))
        (self.pool / "drain" / names["drained"]).touch()
        atomic(self.pool / "power-hold" / names["power_hold"], "Power warning requiring inspection\n")
        self.modes[names["awaiting_admin"]] = "on"
        self.modes[names["unconfirmed"]] = None
        # A firmware hold carried across reimaging, with the drain recovery archives with it.
        atomic(self.pool / "power-hold" / names["inherited"],
               "Prior firmware warning retained across reimaging\n")
        atomic(self.pool / "drain" / names["inherited"],
               "Previous power or maintenance hold. Retest after inspection.\n")
        past = self.pool / "previous-commission" / "snapshots"
        past.mkdir(parents=True)
        atomic(past / (names["inherited"] + ".json"), json.dumps(dict(
            flags="throttled=0x50005", serial="s10", boot="older")))
        # A power hold with an operator's own drain stays out.
        atomic(self.pool / "power-hold" / names["operator_drain"], "Power warning requiring inspection\n")
        atomic(self.pool / "drain" / names["operator_drain"], "maintenance\n")
        return names

    def markers(self):
        return {str(p.relative_to(self.pool)): p.read_bytes()
                for d in ("drain", "power-hold") for p in sorted((self.pool / d).glob("*"))}

    def checkin(self, selected):
        for name in selected:
            atomic(self.pool / "seen" / (name + ".json"), json.dumps(dict(
                checked_in=time.time() + 1, boot=json.loads(
                    (self.pool / "snapshots" / (name + ".json")).read_bytes())["boot"])))

    def test_push_includes_held_workers_and_excludes_drained(self):
        self.assertRaises(mc.Refused, mc.push)  # Not moved yet.
        self.move()
        names = self.fleet()
        self.assertRaises(mc.Refused, mc.push)  # Moved policy not activated.
        atomic(self.pool / "release", json.dumps(dict(policy=manage.policy())))
        markers, calls = self.markers(), []

        def play(what, selected, folder, extra=()):
            calls.append((what, sorted(selected)))
            self.checkin(selected)
            return {n: 1 for n in selected}

        with patch.object(manage, "play", side_effect=play):
            result = mc.push()
        rest = sorted(names[k] for k in PUSHED_KEYS if k != "target")
        self.assertEqual(calls, [("move", [names["target"]]), ("move", rest)])
        self.assertEqual((result["targets"], result["checked_in"], result["failed"]),
                         (len(PUSHED_KEYS), len(PUSHED_KEYS), 0))
        self.assertEqual(result["by_reason"], dict(target=1, power_hold=2, held=2, awaiting_admin=1))
        self.assertEqual(result["skipped"], dict(checked_in=1, drained=2, unverified_boot=1,
                                                 awaiting_admin_unconfirmed=1))
        self.assertEqual(result["awaiting_admin_unconfirmed"], [names["unconfirmed"]])
        # The push readmits nothing: every hold and drain marker is untouched.
        self.assertEqual(self.markers(), markers)
        self.assertEqual(spool.get(TICKET)["status"], "running")

    def test_power_tolerance_never_makes_a_clean_target(self):
        # A marked board admitted by manage.state() only through tolerance stays "held" here.
        import tolerance
        names = self.fleet()
        marked = names["held2"]
        with patch.object(tolerance, "POOL", self.pool):
            (self.pool / "power-tolerate").mkdir()
            (self.pool / "power-tolerate" / marked).touch()
            self.assertTrue(tolerance.tolerated(marked) or not tolerance.LABEL.fullmatch(marked))
            reasons = mc.classify()
        self.assertEqual((reasons[marked], reasons[names["target"]]), ("held", "target"))

    def test_canary_failure_pushes_nothing_else(self):
        self.move()
        names = self.fleet()
        atomic(self.pool / "release", json.dumps(dict(policy=manage.policy())))
        for outcome in ("unrecorded", "unreachable"):
            calls = []

            def play(what, selected, folder, extra=()):
                calls.append(sorted(selected))
                return {} if outcome == "unreachable" else {n: 1 for n in selected}

            with patch.object(manage, "play", side_effect=play):
                result = mc.push()
            self.assertEqual(calls, [[names["target"]]])
            self.assertEqual((result["canary"], result["canary_ok"], result["failed"]),
                             (names["target"], False, 1))

    def test_push_refuses_with_a_wave_in_flight(self):
        self.worker(1)
        self.move()
        atomic(self.pool / "release", json.dumps(dict(policy=manage.policy())))
        atomic(self.root / "progress", json.dumps(dict(assigned=4)))
        with patch.object(manage, "play") as play:
            self.assertRaises(mc.Refused, mc.push)
        play.assert_not_called()

    def test_refuses_while_manage_is_enabled(self):
        self.worker(1)
        with patch.object(mc, "manage_enabled", return_value=True):
            self.assertUnmoved(mc.Refused)
        self.move()
        atomic(self.pool / "release", json.dumps(dict(policy=manage.policy())))
        with patch.object(mc, "manage_enabled", return_value=True), \
                patch.object(manage, "play") as play:
            self.assertRaises(mc.Refused, mc.push)
        play.assert_not_called()
        self.assertEqual(mc.plan()["manage_enabled"], False)

    def test_unit_state_parsing(self):
        for out, enabled in (("enabled", True), ("disabled", False), ("not-found", False),
                             ("masked", False), ("", True), ("enabled-runtime", True)):
            with patch.object(subprocess, "run", return_value=subprocess.CompletedProcess(
                    [], 0, stdout=out + "\n")):
                self.assertEqual(MANAGE_ENABLED(), enabled, out)
        with patch.object(subprocess, "run", side_effect=OSError("no systemctl")):
            self.assertTrue(MANAGE_ENABLED())

    def test_endpoints_refuse_after_a_recent_checkin(self):
        name = self.worker(1, age=30)
        self.assertEqual(mc.plan()["recent_workers"], [name])
        self.assertUnmoved(mc.Refused)
        self.worker(1, age=OFFLINE_PLUS)
        self.assertEqual(mc.plan()["recent_checkins"], 0)
        self.move()

    def test_classification_matches_manage_state(self):
        names = self.fleet()
        fresh = {}
        for name in manage.roster():
            seen = json.loads((self.pool / "seen" / (name + ".json")).read_bytes())
            atomic(self.pool / "seen" / (name + ".json"), json.dumps(dict(seen, checked_in=time.time())))
            fresh[name] = manage.state()[name][0]
            atomic(self.pool / "seen" / (name + ".json"), json.dumps(dict(seen, checked_in=0)))
        stale = mc.classify()
        mapping = dict(pending=("target",), drained=("drained",),
                       awaiting_admin=("awaiting_admin", "awaiting_admin_unconfirmed"),
                       held=("held", "power_hold", "drained"))
        for name, status in fresh.items():
            if name == names["unverified_boot"]:
                self.assertEqual((status, stale[name]), ("offline", "unverified_boot"))
            else:
                self.assertIn(stale[name], mapping[status])
        self.assertEqual(stale[names["operator_drain"]], "drained")
        self.assertEqual(stale[names["inherited"]], "power_hold")

    # --- original RAM cache token ---------------------------------------------------------

    def test_original_token_cleanup(self):
        (self.pool / "drain").mkdir()
        (self.pool / "drain" / ("gb-%012x" % 0)).touch()
        self.move()
        calls = []

        def play(what, selected, folder, extra=()):
            calls.append((what, list(selected), json.loads((folder / "plan").read_bytes()), extra))
            return {n: 0 for n in selected}

        with patch.object(manage, "play", side_effect=play):
            result = mc.clean_cache()
        (what, selected, plan, extra), = calls
        self.assertEqual((what, plan["ticket"], plan["action"]), ("matrix", TOKEN, "cleanup"))
        self.assertEqual(selected, ["gb-%012x" % n for n in range(1, 80)])
        self.assertEqual(set(plan["assignments"]), set(selected))
        self.assertEqual(extra[0], "-e")
        self.assertEqual(result, dict(cleaned=79, already_cleaned=0, unreachable=0, failed=0,
                                      skipped=dict(drained=1, unchanged=0),
                                      remaining=["gb-%012x" % 0]))
        self.assertEqual(spool.get(TICKET)["continuations"][0]["ram_token"], TOKEN)

    def test_cache_cleanup_reports_unreachable_and_reruns_for_the_missed(self):
        self.move()
        everyone = ["gb-%012x" % n for n in range(80)]
        down, broken = everyone[:3], everyone[3:5]
        calls = []

        def play(what, selected, folder, extra=()):
            calls.append(list(selected))
            recap = ["%s : ok=0 changed=0 unreachable=1 failed=0" % n for n in selected if n in down]
            recap += ["%s : ok=1 changed=0 unreachable=0 failed=1" % n for n in selected if n in broken]
            (folder / "log").write_text("\n".join(recap) + "\n")
            return {n: 0 for n in selected if n not in down + broken}

        with patch.object(manage, "play", side_effect=play):
            first = mc.clean_cache()
        self.assertEqual((first["cleaned"], first["unreachable"], first["failed"]), (75, 3, 2))
        self.assertEqual(first["remaining"], sorted(down + broken))
        down, broken = [], []
        with patch.object(manage, "play", side_effect=play):
            second = mc.clean_cache()
        self.assertEqual(calls[1], sorted(everyone[:5]))
        self.assertEqual((second["cleaned"], second["already_cleaned"], second["failed"],
                          second["remaining"]), (5, 75, 0, []))
        with patch.object(manage, "play") as again:
            self.assertEqual(mc.clean_cache()["already_cleaned"], 80)
        again.assert_not_called()

    def test_unchanged_path_leaves_cleanup_to_completion(self):
        token = hashlib.sha256(str(self.root).encode()).hexdigest()[:32]
        for path in self.root.glob("wave-*/plan"):
            atomic(path, json.dumps(dict(json.loads(path.read_bytes()), ticket=token)))
        self.move()
        with patch.object(manage, "play") as play:
            self.assertEqual(mc.clean_cache()["skipped"]["unchanged"], 1)
        play.assert_not_called()

    # --- receipt links, resume over a code change, setup-controller -----------------------

    def test_plan_counts_receipts_still_linked_to_their_wave_files(self):
        self.assertEqual(mc.plan()["tickets"][0]["receipts"],
                         dict(accepted=380, linked=380, unlinked=0, broken=0))
        receipt = self.root / "accepted" / "B-0007.zip"
        data = receipt.read_bytes()
        receipt.unlink()
        receipt.write_bytes(data)  # Same bytes, no longer the wave file.
        self.assertEqual(mc.plan()["tickets"][0]["receipts"],
                         dict(accepted=380, linked=379, unlinked=1, broken=1))

    def test_resume_refuses_after_a_fingerprinted_code_change(self):
        code = self.here.parent / "code"
        code.mkdir()
        for path in list(PROVISION.glob("*.py")) + list(PROVISION.glob("*.yml")):
            shutil.copy2(path, code / path.name)

        def staged(path):
            return {"matrix.zip": matrix_job.BUNDLE, "cases.csv": matrix_job.REFERENCE}[path.name]

        with patch.object(matrix_job, "fingerprint", REAL_FINGERPRINT), \
                patch.object(matrix_job, "HERE", code), patch.object(matrix_job, "digest", staged):
            job = spool.get(TICKET)
            job["build"] = matrix_job.fingerprint(self.old_policy)
            spool.save(job)
            with patch.object(spool, "save", side_effect=OSError("disk")):
                self.assertRaises(OSError, self.move)
            self.assertEqual(json.loads((self.pool / mc.JOURNAL).read_bytes())["state"], "prepared")
            worker = code / "matrix_worker.py"
            original = worker.read_bytes()
            worker.write_bytes(original + b"\n# changed between interruption and resume\n")
            self.assertRaises(mc.Refused, self.move)
            self.assertEqual(spool.get(TICKET)["build"], job["build"])
            worker.write_bytes(original)
            self.move()
            self.assertEqual(spool.get(TICKET)["build"], matrix_job.fingerprint(manage.policy()))

    def setup_controller(self, state):
        root = self.here.parent / "setup"
        (root / "provision").mkdir(parents=True)
        shutil.copy2(PROVISION / "setup-controller", root / "provision" / "setup-controller")
        local = root / "local"
        pool = local / "controller"
        (pool / "venv" / "bin").mkdir(parents=True)
        local.chmod(0o700)
        pool.chmod(0o700)
        (local / "station").write_text("operator@controller\n")
        marker = root / "reached-venv"
        for name, body in (("ansible-playbook", "exit 0"),
                           ("python", "touch '%s'; exit 1" % marker)):
            path = pool / "venv" / "bin" / name
            path.write_text("#!/bin/sh\n" + body + "\n")
            path.chmod(0o700)
        if state:
            atomic(pool / mc.JOURNAL, json.dumps(dict(state=state)))
        env = dict(os.environ, TMPDIR=str(self.here.parent))
        run = subprocess.run(["bash", str(root / "provision" / "setup-controller")],
                             capture_output=True, text=True, timeout=30, env=env)
        return run, marker.exists()

    def test_setup_controller_refuses_an_unfinished_move(self):
        for state in ("prepared", "rolling-back"):
            run, reached = self.setup_controller(state)
            self.assertNotEqual(run.returncode, 0)
            self.assertIn("Controller move journal", run.stderr)
            self.assertFalse(reached)
            shutil.rmtree(self.here.parent / "setup")
        for state in ("done", "rolled-back", None):
            run, reached = self.setup_controller(state)
            self.assertTrue(reached, state)  # Passed the guard, stopped at the stub venv.
            shutil.rmtree(self.here.parent / "setup")


if __name__ == "__main__":
    unittest.main()

"""Offline controller-move tests. No SSH, Ansible or systemd."""
import base64
import fcntl
import hashlib
import json
import os
from pathlib import Path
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
        for target, value in ((manage, "HERE"), (manage, "POOL"), (spool, "POOL")):
            p = patch.object(target, value, self.here if value == "HERE" else self.pool)
            p.start()
            self.addCleanup(p.stop)
        for target, name, kwargs in (
                (matrix_job, "fingerprint", dict(side_effect=fingerprint)),
                (mc, "manage_active", dict(return_value=False)),
                (manage, "play", dict(side_effect=AssertionError("no Ansible in offline tests"))),
                (mc, "this_controller", dict(return_value=[HERE_NAME, HERE_ADDR])),
                (indicators, "confirmed", dict(side_effect=lambda rec, row: {
                    "mode": self.modes.get(rec["name"], "off")}))):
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
            atomic(folder / "plan", json.dumps(dict(
                ticket=TOKEN, assignments={n: dict(boot="b", base="x") for n in names},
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
        self.assertEqual(spool.get(TICKET)["status"], "failed")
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
        names = self.fleet()
        self.move()
        atomic(self.pool / "release", json.dumps(dict(policy=manage.policy())))
        mc.rollback()
        with patch.object(manage, "play") as play:
            self.assertRaises(mc.Refused, mc.push)  # Restored policy not activated.
        play.assert_not_called()
        atomic(self.pool / "release", json.dumps(dict(policy=manage.policy())))
        with patch.object(manage, "play", side_effect=lambda w, s, f, e=(): {n: 0 for n in s}) as play:
            result = mc.push()
        self.assertEqual(play.call_args.args[:2], ("move", [names["target"]]))
        self.assertEqual((result["direction"], result["checked_in"], result["failed"]), ("back", 1, 0))
        self.assertRaises(mc.Refused, mc.clean_cache)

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
        (self.pool / "drain").mkdir()
        (self.pool / "power-hold").mkdir()
        atomic(self.pool / "admin.json", json.dumps({}))
        names = dict(
            target=self.worker(1), checked_in=self.worker(2, age=30),
            drained=self.worker(3), power_hold=self.worker(4),
            held=self.worker(5, facts=dict(temp="80000")),
            awaiting_admin=self.worker(6), unverified_boot=self.worker(7, same_boot=False),
            held2=self.worker(8, facts=dict(flags="throttled=0x50000")))
        (self.pool / "drain" / names["drained"]).touch()
        (self.pool / "power-hold" / names["power_hold"]).touch()
        self.modes[names["awaiting_admin"]] = "on"
        return names

    def test_push_targets_offline_by_checkin_only(self):
        names = self.fleet()
        self.assertRaises(mc.Refused, mc.push)  # Not moved yet.
        self.move()
        self.assertRaises(mc.Refused, mc.push)  # Moved policy not activated.
        atomic(self.pool / "release", json.dumps(dict(policy=manage.policy())))
        calls = []

        def play(what, selected, folder, extra=()):
            calls.append((what, sorted(selected)))
            for name in selected:
                atomic(self.pool / "seen" / (name + ".json"), json.dumps(dict(
                    checked_in=time.time() + 1, boot=json.loads(
                        (self.pool / "snapshots" / (name + ".json")).read_bytes())["boot"])))
            return {n: 1 for n in selected}

        with patch.object(manage, "play", side_effect=play):
            result = mc.push()
        self.assertEqual(calls, [("move", [names["target"]])])
        self.assertEqual((result["targets"], result["checked_in"], result["failed"]), (1, 1, 0))
        self.assertEqual(result["skipped"], dict(checked_in=1, drained=1, power_hold=1, held=2,
                                                 awaiting_admin=1, unverified_boot=1))
        self.assertEqual(spool.get(TICKET)["status"], "running")

    def test_push_refuses_with_a_wave_in_flight(self):
        self.worker(1)
        self.move()
        atomic(self.pool / "release", json.dumps(dict(policy=manage.policy())))
        atomic(self.root / "progress", json.dumps(dict(assigned=4)))
        with patch.object(manage, "play") as play:
            self.assertRaises(mc.Refused, mc.push)
        play.assert_not_called()

    def test_classification_matches_manage_state(self):
        names = self.fleet()
        fresh = {}
        for name in manage.roster():
            seen = json.loads((self.pool / "seen" / (name + ".json")).read_bytes())
            atomic(self.pool / "seen" / (name + ".json"), json.dumps(dict(seen, checked_in=time.time())))
            fresh[name] = manage.state()[name][0]
            atomic(self.pool / "seen" / (name + ".json"), json.dumps(dict(seen, checked_in=0)))
        stale = mc.classify()
        mapping = dict(pending="target", drained="drained", awaiting_admin="awaiting_admin")
        for name, status in fresh.items():
            if name == names["unverified_boot"]:
                self.assertEqual((status, stale[name]), ("offline", "unverified_boot"))
            elif status == "held":
                self.assertIn(stale[name], ("held", "power_hold"))
            else:
                self.assertEqual(stale[name], mapping[status])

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
        self.assertEqual(result, dict(cleaned=79, failed=0, drained=1, unchanged=0))
        self.assertEqual(spool.get(TICKET)["continuations"][0]["ram_token"], TOKEN)

    def test_unchanged_path_leaves_cleanup_to_completion(self):
        token = hashlib.sha256(str(self.root).encode()).hexdigest()[:32]
        for path in self.root.glob("wave-*/plan"):
            atomic(path, json.dumps(dict(json.loads(path.read_bytes()), ticket=token)))
        self.move()
        with patch.object(manage, "play") as play:
            self.assertEqual(mc.clean_cache()["unchanged"], 1)
        play.assert_not_called()


if __name__ == "__main__":
    unittest.main()

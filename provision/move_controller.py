"""One-time controller move with a reviewed continuation of the active queue.

Run each step from the trusted checkout on the new controller, with greybeard-manage disabled
and stopped. None of these steps dispatches a wave.

  --endpoints NAME ADDRESS  Rewrite known.json endpoints and re-pin every unfinished request.
                            No network operation. Refuses after any check-in within 450 s.
  --plan                    Read-only. Show the move journal, pins, receipt links, recent
                            check-ins and endpoint-push targets.
  --push                    Push the endpoints over pinned SSH to enrolled workers that are offline
                            by check-in, held ones included and drained ones excluded. One canary
                            first; the rest only after this controller records its check-in.
                            Copies join.json and restarts the check-in client, nothing else.
  --clean-original-cache    Remove the active ticket's RAM cache under its original token.
                            Rerunnable: a later run cleans the boards an earlier one missed.
  --rollback                Restore the old known.json and pins while no wave has run since.
                            A later --push sends the restored endpoints back.

The re-pin applies only when known.json endpoints are the sole policy difference. Every other
manage.POLICY input must keep its digest, ca and port must stay byte-identical, and each request
must match its pin under the old policy first. Otherwise spool.consume fails the request on
drift, as before.
"""
import argparse
import collections
import contextlib
import hashlib
import ipaddress
import json
import os
import re
import socket
import subprocess
import time

import enroll
import indicators
import kg7hf
import manage
import matrix_job
import spool
from inventory import atomic

JOURNAL = "controller-move.json"
CACHE = "controller-move-cache.json"
OFFLINE = 450  # manage.py:85
CANARY_WAIT = 120  # Seconds to wait for this controller's seen/ record after the play.
# Offline-by-check-in reasons that receive the endpoints. Holds clear only after a check-in
# (manage.py:85-88 reports offline before held), so held workers must be pushed too.
PUSHED = ("target", "power_hold", "held", "awaiting_admin")
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,62}\.local")


class Refused(ValueError):
    pass


def refuse(ok, why):
    if not ok:
        raise Refused(why)


def read(path):
    return manage.read(path)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def inputs():
    """Every manage.policy() input in its order, each with its own digest."""
    files = [(name, manage.HERE / name) for name in manage.POLICY]
    files.append(("known.json", manage.POOL / "known.json"))
    return [[name, sha(path.read_bytes())] for name, path in files]


def combine(digests):
    """Recompute manage.policy() from recorded input digests."""
    h = hashlib.sha256()
    for _, digest in digests:
        h.update(bytes.fromhex(digest))
    return h.hexdigest()


def pin(job, policy):
    """Mirror spool.consume's pin selection (spool.py:125-129)."""
    if job["workload"] == matrix_job.WORKLOAD:
        return matrix_job.fingerprint(policy)
    if job["workload"] == kg7hf.WORKLOAD:
        return kg7hf.fingerprint(policy)
    if job["workload"] == spool.SYNTHETIC:
        return spool.build(policy)
    raise Refused("Unreviewed workload in the queue")


def tickets():
    return [job for job in map(spool.get, spool.ids()) if job["status"] not in spool.DONE]


def root(job):
    return manage.POOL / "jobs" / (job["id"] + "-" + str(job["attempts"]))


def ledger(job):
    folder = root(job)
    plans = sorted(folder.glob("wave-*/plan"))
    tokens = {json.loads(p.read_bytes())["ticket"] for p in plans}
    refuse(len(tokens) <= 1, "Ticket waves disagree on the RAM cache token")
    return dict(waves=len(plans), checked=sum((p.parent / "checked").is_file() for p in plans),
                accepted=len(list((folder / "accepted").glob("*.zip"))),
                token=tokens.pop() if tokens else None)


def unit(query):
    try:
        return subprocess.run(["systemctl", "--user", query, "greybeard-manage.service"],
                              capture_output=True, text=True, timeout=10).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""  # Unknown counts as enabled and running.


def manage_active():
    return unit("is-active") not in ("inactive", "failed")


def manage_enabled():
    """Restart=always plus an enabled unit brings the watch loop back. Unknown counts as enabled."""
    return unit("is-enabled") not in ("disabled", "masked", "not-found")


def quiet():
    refuse(not manage_enabled() and not manage_active(),
           "Run systemctl --user disable --now greybeard-manage.service first. "
           "Its watch loop can start a wave")
    for job in tickets():
        if job["status"] != "running":
            continue
        refuse(job["workload"] == matrix_job.WORKLOAD, "A queued run is in progress")
        book = ledger(job)
        refuse(book["waves"] == book["checked"], "A job wave is in flight or unreconciled")
        refuse(not read(root(job) / "progress").get("assigned"), "A job wave is in flight")


@contextlib.contextmanager
def writer():
    """Hold both controller locks, and refuse while any wave is in flight."""
    with contextlib.ExitStack() as stack:
        try:
            for name in ("configure", "workload", "workload-x86"):
                stack.enter_context(manage.exclusive(name))
        except BlockingIOError:
            raise Refused("Another controller writer holds the lock") from None
        quiet()
        yield


def this_controller():
    """The endpoints prepare_controller.py:302-303 would choose on this host."""
    cfg = read(manage.POOL / "listener.json")
    return [socket.gethostname().split(".")[0] + ".local", enroll.controller_ip(cfg)]


def moved_policy(journal):
    return combine(journal["inputs"][:-1] + [["known.json", sha(journal["new"].encode())]])


def same_except_endpoints(old, new):
    return set(old) == set(new) == {"ca", "port", "endpoints"} and all(
        old[k] == new[k] for k in ("ca", "port"))


def move(name, address):
    refuse(NAME.fullmatch(name) is not None, "NAME must be a .local host name")
    ip = ipaddress.IPv4Address(address)
    cfg = read(manage.POOL / "listener.json")
    refuse(ip.is_private and ip in ipaddress.IPv4Network(cfg["lan"]), "ADDRESS must be on the Pi LAN")
    refuse([name, address] == this_controller(),
           "Endpoints must name this controller and its only Pi-LAN address")
    pool = manage.POOL
    known = pool / "known.json"
    with writer():
        journal = read(pool / JOURNAL)
        current = known.read_bytes()
        if journal:
            refuse(journal["state"] in ("prepared", "done"),
                   "A rollback is recorded. Run --rollback again to finish it, then start afresh")
            refuse(journal["endpoints"] == [name, address], "A different controller move is recorded")
            if journal["state"] == "done":
                refuse(current == journal["new"].encode(), "known.json changed after the move")
                return dict(moved=True, already=True, tickets=len(journal["tickets"]))
        recent = recent_checkins()
        refuse(not recent, "%d workers checked in within %d s. Stop the old controller and wait"
               % (len(recent), OFFLINE))
        if not journal:
            old = json.loads(current)
            refuse(set(old) == {"ca", "port", "endpoints"}, "Unexpected known.json fields")
            refuse(old["endpoints"] != [name, address], "Workers already use these endpoints")
            before = inputs()
            policy = manage.policy()
            refuse(combine(before) == policy, "Policy inputs differ from manage.POLICY")
            refuse(read(pool / "release").get("policy") == policy,
                   "Activate or review the current policy before moving")
            entries = []
            for job in tickets():
                refuse(job["build"] == pin(job, policy), "Request already drifted: " + job["id"])
                entries.append(dict(id=job["id"], workload=job["workload"], old_build=job["build"],
                                    **ledger(job)))
            journal = dict(state="prepared", utc=time.time(), endpoints=[name, address],
                           old=current.decode(), new=json.dumps(dict(old, endpoints=[name, address])),
                           old_policy=policy, inputs=before, tickets=entries)
            atomic(pool / JOURNAL, json.dumps(journal, indent=2))
        # The journal exists before any change, so an interrupted move resumes here.
        new_policy = moved_policy(journal)
        refuse(current in (journal["old"].encode(), journal["new"].encode()),
               "known.json changed during the move")
        refuse(inputs()[:-1] == journal["inputs"][:-1], "A policy file other than known.json changed")
        refuse(same_except_endpoints(json.loads(journal["old"]), json.loads(journal["new"])),
               "Only the endpoints may change")
        for entry in journal["tickets"]:
            # On a resume the code may have changed since the journal was written. The digests
            # above cover manage.POLICY only, not each workload's own fingerprint files.
            job = spool.get(entry["id"])
            if job["build"] == entry["old_build"]:
                refuse(pin(job, journal["old_policy"]) == entry["old_build"],
                       "Request code changed since the move was prepared: " + entry["id"])
        if current != journal["new"].encode():
            atomic(known, journal["new"])
        refuse(manage.policy() == new_policy and inputs()[:-1] == journal["inputs"][:-1],
               "Moved policy differs from the reviewed endpoint change")
        for entry in journal["tickets"]:
            job = spool.get(entry["id"])
            target = pin(job, new_policy)
            if job["build"] == entry["old_build"]:
                job["build"] = target
                job.setdefault("continuations", []).append(dict(
                    reason="controller endpoints moved", utc=time.time(), old_build=entry["old_build"],
                    new_build=target, old_policy=journal["old_policy"], new_policy=new_policy,
                    ram_token=entry["token"], journal=JOURNAL))
                spool.save(job)
            refuse(job["build"] == target, "Request pin does not match the moved policy")
            entry["new_build"] = target
        journal.update(state="done", new_policy=new_policy, finished=time.time())
        atomic(pool / JOURNAL, json.dumps(journal, indent=2))
    return dict(moved=True, tickets=len(journal["tickets"]), changed_inputs=["known.json"],
                next="./fleet activate")


def healthy(facts):
    """The checked-in hold tests of manage.state(), without operator power tolerance.

    A marked board admitted only by tolerance is "held" here, never a clean "target".
    """
    return (manage.power_ok(facts) and facts.get("temp", "").isdigit()
            and 0 < int(facts["temp"]) < 75000 and facts.get("swap") == 0
            and facts.get("available", 0) > 131072)


def recent_checkins(now=None):
    """Workers whose last check-in, on any boot, is within the offline window."""
    now = time.time() if now is None else now
    return sorted(name for name in manage.roster()
                  if now - read(manage.POOL / "seen" / (name + ".json")).get("checked_in", 0) <= OFFLINE)


def releasable_drain(name, facts):
    """A drain that power recovery archives together with the power hold (indicators.py:86-104)."""
    try:
        return manage.POOL / "drain" / name in indicators.release_markers(name, facts)
    except (KeyError, TypeError, ValueError, OSError):
        return False


def classify(now=None):
    """Why each worker would or would not receive the endpoints.

    manage.roster() validates every pinned host key, so a bad pin refuses the whole step.
    A worker is pushed when it is offline by check-in and its last verified boot still
    matches: held, power-held and awaiting-admin workers included, because those gates clear
    only after a check-in. Reasons follow manage.state(): a power hold outranks a drain, but a
    drain power recovery cannot archive still excludes the worker. An awaiting-admin worker is
    pushed only when its admin receipt confirms the current boot; otherwise it is listed.
    """
    now = time.time() if now is None else now
    pool = manage.POOL
    admin = (pool / "admin.json").exists()
    out = {}
    for name, rec in manage.roster().items():
        seen = read(pool / "seen" / (name + ".json"))
        facts = read(pool / "snapshots" / (name + ".json"))
        drain = (pool / "drain" / name).exists()
        if not seen or not facts:
            why = "no_evidence"
        elif seen["boot"] != facts.get("boot"):
            why = "unverified_boot"
        elif now - seen["checked_in"] <= OFFLINE:
            why = "checked_in"
        elif (pool / "power-hold" / name).exists():
            why = "drained" if drain and not releasable_drain(name, facts) else "power_hold"
        elif drain:
            why = "drained"
        elif not healthy(facts):
            why = "held"
        elif admin and indicators.confirmed(rec, facts).get("mode") != "off":
            why = ("awaiting_admin" if indicators.confirmed(rec, facts)
                   else "awaiting_admin_unconfirmed")
        else:
            why = "target"
        out[name] = why
    return out


def moved():
    pool = manage.POOL
    journal = read(pool / JOURNAL)
    refuse(journal.get("state") == "done", "Run --endpoints first")
    refuse((pool / "known.json").read_bytes() == journal["new"].encode(),
           "known.json is not the moved file")
    return journal


def pushed_file():
    """Forward after a completed move. Back after a rollback, to the restored endpoints."""
    pool = manage.POOL
    if (pool / JOURNAL).exists():
        moved()
        return "forward"
    undone = sorted(pool.glob("controller-move-rolled-back-*.json"))
    refuse(bool(undone), "Run --endpoints first")
    journal = read(undone[-1])
    refuse(journal.get("state") == "rolled-back" and
           (pool / "known.json").read_bytes() == journal["old"].encode(),
           "known.json is not the restored file")
    return "back"


def recorded(names, start, direction):
    """Wait for this controller's seen/ to record each check-in after start.

    Going back, the check-in reaches the old controller, which this host cannot observe;
    move.yml's verified check-in against the restored endpoint is then the evidence.
    """
    if direction == "back":
        return sorted(names)
    deadline = time.time() + CANARY_WAIT
    while True:
        done = sorted(n for n in names
                      if read(manage.POOL / "seen" / (n + ".json")).get("checked_in", 0) >= start)
        if len(done) == len(names) or time.time() >= deadline:
            return done
        time.sleep(2)


def push():
    pool = manage.POOL
    direction = pushed_file()
    refuse(read(pool / "release").get("policy") == manage.policy(),
           "Activate the current policy first: ./fleet activate")
    with writer():
        reasons = classify()
        names = sorted(n for n, why in reasons.items() if why in PUSHED)
        skipped = dict(collections.Counter(why for why in reasons.values() if why not in PUSHED))
        result = dict(direction=direction, targets=len(names), skipped=skipped,
                      by_reason=dict(collections.Counter(reasons[n] for n in names)),
                      awaiting_admin_unconfirmed=sorted(
                          n for n, why in reasons.items() if why == "awaiting_admin_unconfirmed"))
        if not names:
            return dict(result, pushed=0, checked_in=0, failed=0)
        folder = manage.new_dir("move-push")
        # A healthy worker makes the cleanest canary.
        canary = min(names, key=lambda n: (reasons[n] != "target", n))
        start = time.time()
        ok = manage.play("move", [canary], canary_dir(folder))
        back = recorded([n for n in ok if n == canary], start, direction)
        if back != [canary]:
            result.update(canary=canary, canary_ok=False, pushed=len(ok), checked_in=0, failed=1)
            atomic(folder / "summary", json.dumps(dict(result, workers=[])))
            return result
        rest = [n for n in names if n != canary]
        if rest:
            start = time.time()
            done = manage.play("move", rest, rest_dir(folder))
            back += recorded([n for n in rest if n in done], start, direction)
            ok = dict(ok, **done)
        back = sorted(back)
        result.update(canary=canary, canary_ok=True, pushed=len(ok), checked_in=len(back),
                      failed=len(names) - len(back))
        atomic(folder / "summary", json.dumps(dict(result, workers=back)))
        return result


def canary_dir(folder):
    path = folder / "canary"
    path.mkdir()
    return path


def rest_dir(folder):
    path = folder / "rest"
    path.mkdir()
    return path


def recap(folder):
    """Unreachable hosts from an Ansible recap (the line manage.play parses)."""
    out = set()
    log = folder / "log"
    if not log.is_file():
        return out
    for line in log.read_text(errors="replace").splitlines():
        m = re.match(r"^(gb-[a-f0-9]{12})\s+:\s+ok=", line)
        if m and int((re.search(r"unreachable=(\d+)", line) or [0, "0"])[1]):
            out.add(m[1])
    return out


def clean_cache():
    """matrix_job.cleanup with each ticket's original RAM cache token (matrix_job.py:324-337).

    Cleaned boards are recorded per token, so a rerun reaches only the boards still missing.
    Success means every reachable, non-drained board that used the token is clean.
    """
    journal = moved()
    pool = manage.POOL
    with writer():
        ledger_file = read(pool / CACHE)
        result = dict(cleaned=0, already_cleaned=0, unreachable=0, failed=0,
                      skipped=dict(drained=0, unchanged=0), remaining=[])
        for entry in journal["tickets"]:
            token = entry.get("token")
            if not token:
                continue
            job = spool.get(entry["id"])
            if matrix_job.sha(str(root(job)).encode())[:32] == token:
                result["skipped"]["unchanged"] += 1  # The path is unchanged, so complete() cleans it.
                continue
            used = set()
            for path in sorted(root(job).glob("wave-*/plan")):
                plan = json.loads(path.read_bytes())
                if plan["ticket"] == token:
                    used.update(plan["assignments"])
            done = set(ledger_file.get(token, [])) & used
            drained = {n for n in used - done if (pool / "drain" / n).exists()}
            names = sorted(used - done - drained)
            result["already_cleaned"] += len(done)
            result["skipped"]["drained"] += len(drained)
            result["remaining"] += sorted(drained)
            if not names:
                continue
            folder = manage.new_dir("move-cache")
            atomic(folder / "plan", json.dumps(dict(
                ticket=token, assignments={n: dict(boot="-", base="-") for n in names},
                artifact=matrix_job.BUNDLE, bundle=str(matrix_job.STORE / "matrix.zip"),
                action="cleanup")))
            ok = manage.play("matrix", names, folder, ("-e", "@" + str(folder / "plan")))
            lost = recap(folder) - set(ok)
            ledger_file[token] = sorted(done | set(ok))
            atomic(pool / CACHE, json.dumps(ledger_file, indent=2))
            result["cleaned"] += len(ok)
            result["unreachable"] += len(lost & set(names))
            result["failed"] += len(set(names) - set(ok) - lost)
            result["remaining"] += sorted(set(names) - set(ok))
        result["remaining"] = sorted(result["remaining"])
        return result


def rollback():
    pool = manage.POOL
    known = pool / "known.json"
    journal = read(pool / JOURNAL)
    refuse(journal.get("state") in ("prepared", "done", "rolling-back", "rolled-back"),
           "No controller move to roll back")
    with writer():
        refuse(inputs()[:-1] == journal["inputs"][:-1], "Policy code changed since the move")
        refuse(sorted(j["id"] for j in tickets()) == sorted(e["id"] for e in journal["tickets"]),
               "The unfinished requests changed after the move")
        for entry in journal["tickets"]:
            book = ledger(spool.get(entry["id"]))
            refuse(book["waves"] == entry["waves"] and book["accepted"] == entry["accepted"],
                   "Waves ran after the move. Copy this controller's state back instead")
        current = known.read_bytes()
        refuse(current in (journal["old"].encode(), journal["new"].encode()),
               "known.json changed after the move")
        # Mark the journal first, so no later --endpoints can resume the move from it.
        if journal["state"] in ("prepared", "done"):
            journal.update(state="rolling-back", rolling_back=time.time())
            atomic(pool / JOURNAL, json.dumps(journal, indent=2))
        if current != journal["old"].encode():
            atomic(known, journal["old"])
        refuse(manage.policy() == journal["old_policy"], "Old policy not restored")
        new_policy = moved_policy(journal)
        for entry in journal["tickets"]:
            job = spool.get(entry["id"])
            if job["build"] != entry["old_build"]:
                refuse(job["build"] == pin(job, new_policy), "Request pin changed after the move")
                job["build"] = entry["old_build"]
                job.setdefault("continuations", []).append(dict(
                    reason="controller move rolled back", utc=time.time(),
                    old_build=pin(job, new_policy), new_build=entry["old_build"]))
                spool.save(job)
            refuse(job["build"] == pin(job, journal["old_policy"]), "Old pin not restored")
        if journal["state"] != "rolled-back":
            journal.update(state="rolled-back", rolled_back=time.time())
            atomic(pool / JOURNAL, json.dumps(journal, indent=2))
        os.replace(pool / JOURNAL, pool / ("controller-move-rolled-back-%d.json" % time.time_ns()))
    return dict(rolled_back=True, tickets=len(journal["tickets"]))


def receipt_links(job):
    """Every accepted receipt must still be the same file as its checked wave file."""
    folder = root(job)
    accepted = {p.stem: p for p in (folder / "accepted").glob("*.zip")}
    linked = set()
    broken = 0
    for path in sorted(folder.glob("wave-*/plan")):
        checked = read(path.parent / "checked")
        for name, spec in json.loads(path.read_bytes())["assignments"].items():
            base = spec.get("base")
            if base not in checked.get("accepted", []):
                continue
            try:
                same = os.path.samefile(folder / "accepted" / (base + ".zip"),
                                        path.parent / (name + ".zip"))
            except OSError:
                same = False
            if same:
                linked.add(base)
            else:
                broken += 1
    return dict(accepted=len(accepted), linked=len(linked & accepted.keys()),
                unlinked=len(accepted.keys() - linked), broken=broken)


def plan():
    pool = manage.POOL
    journal = read(pool / JOURNAL)
    policy = manage.policy()
    rows = []
    for job in tickets():
        try:
            pinned = job["build"] == pin(job, policy)
        except (OSError, ValueError):
            pinned = False
        book = ledger(job)
        rows.append(dict(id=job["id"], status=job["status"], pinned=pinned,
                         waves=book["waves"], checked=book["checked"], accepted=book["accepted"],
                         receipts=receipt_links(job)))
    reasons = classify()
    recent = recent_checkins()
    return dict(journal=journal.get("state", "none"),
                released=read(pool / "release").get("policy") == policy,
                manage_active=manage_active(), manage_enabled=manage_enabled(),
                recent_checkins=len(recent), recent_workers=recent,
                workers=dict(collections.Counter(reasons.values())),
                push_targets=sum(why in PUSHED for why in reasons.values()),
                awaiting_admin_unconfirmed=sorted(
                    n for n, why in reasons.items() if why == "awaiting_admin_unconfirmed"),
                tickets=rows)


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(prog="fleet move-controller", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--endpoints", nargs=2, metavar=("NAME", "ADDRESS"))
    group.add_argument("--plan", action="store_true")
    group.add_argument("--push", action="store_true")
    group.add_argument("--clean-original-cache", action="store_true")
    group.add_argument("--rollback", action="store_true")
    args = parser.parse_args()
    try:
        if args.endpoints:
            result = move(*args.endpoints)
        elif args.plan:
            result = plan()
        elif args.push:
            result = push()
        elif args.clean_original_cache:
            result = clean_cache()
        else:
            result = rollback()
    except (OSError, KeyError, ValueError) as exc:
        print(json.dumps(dict(refused=type(exc).__name__, reason=str(exc)[:200])))
        raise SystemExit(1)
    print(json.dumps(result, sort_keys=True))
    if result.get("failed"):
        raise SystemExit(1)


if __name__ == "__main__":
    main()

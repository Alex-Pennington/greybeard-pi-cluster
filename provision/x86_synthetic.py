"""The x86 share of the Pi synthetic campaign (campaign.py loads this module only when it runs).

The x86 class adds slots to the synthetic campaign and never gates or fails it. Selection, the
slot-weighted share, dispatch with retries, the controller replay and the post-run boot check
all live here. Any x86 fault drops the affected slices back to the Pis, and the run records why.
A disabled, stale, offline, pending, held or busy host is never selected.
"""
import collections
import json
import time

import x86
import x86_book     # noqa: F401  sets how many tasks a CPU may hold (pack_checks)
from x86 import ARCH, HW_CLASS, SLICE, pilot

PROBE_BACKOFF = (2, 5)   # Seconds between the three post-run boot probes.


def select(stack):
    """Return (hosts, before, python, excluded). Take the x86 lock only when a host is ready."""
    excluded = {}
    try:
        members = x86.state()
        if not any(s == "ready" for s, *_ in members.values()):
            return [], {}, None, {name: s for name, (s, *_) in sorted(members.items())}
        stack.enter_context(x86.exclusive())
        members = x86.state()  # Re-read under the lock: an apply may have just finished.
        release, now = x86.read(x86.base() / "release"), time.time()
    except BlockingIOError:
        return [], {}, None, {"*": "x86 class busy"}
    except (OSError, ValueError, KeyError, TypeError) as error:
        return [], {}, None, {"*": "x86 records unreadable: " + type(error).__name__}
    hosts, before = [], {}
    for name, (status, rec, _, _) in sorted(members.items()):
        if status != "ready":
            excluded[name] = status
            continue
        try:
            row = x86.probe(rec)
            receipt = x86.read(x86.base() / "managed" / (name + ".json"))
            ok = x86.passing(x86.checks(rec, row, receipt, release, now)) and type(row["python"]) is str
        except (OSError, ValueError, KeyError, TypeError):
            ok = False
        if not ok:
            excluded[name] = "preflight failed"
            continue
        hosts.append(rec)
        before[name] = row
    pythons = {row["python"] for row in before.values()}
    if len(pythons) > 1:
        excluded.update({rec["name"]: "x86 Python versions differ" for rec in hosts})
        return [], {}, None, excluded
    return hosts, before, (pythons.pop() if pythons else None), excluded


def share(starts, pi_slots, slots):
    """The tail of the slice list, weighted by slot count. The Pis always keep at least one slice."""
    count = min(len(starts) - 1, round(len(starts) * slots / (pi_slots + slots))) if slots else 0
    count = max(count, 0)
    return starts[:len(starts) - count], starts[len(starts) - count:]


def roster(hosts, before):
    return {rec["name"]: dict(host=before[rec["name"]]["name"], boot=before[rec["name"]]["boot"],
                              slots=rec["slots"], digest=rec["digest"]) for rec in hosts}


def spec_for(python):
    return x86.spec_for(python)


def digest(spec):
    return pilot.digest(pilot.canonical(spec))


def run(root, mid, spec, machines, hosts, starts):
    """Dispatch the x86 share with two retries. Never raises: returns the slices to give the Pis."""
    log, reasons, fallback = [], [], []
    try:
        log = x86.dispatch(root, mid, spec, machines, hosts, starts, 0)
        for attempt in (1, 2, 3):
            done = {start for start, _, ok, _ in log if ok}
            failed = [start for start in starts if start not in done]
            if not failed:
                break
            if attempt == 3:
                fallback, reasons = failed, ["x86 retries exhausted"]
                break
            log += x86.dispatch(root, mid, spec, machines, hosts, failed, attempt)
        if not fallback:
            accepted = root / "accepted"
            for i in (starts[0], starts[-1] + SLICE - 1):
                row = json.loads((accepted / f"{i}.json").read_bytes())
                if row["errors"] != pilot.simulate(spec["tasks"][i]):
                    fallback, reasons = list(starts), ["controller replay differs"]
                    break
    except Exception as error:  # An x86 fault never fails the Pi workload.
        fallback, reasons = list(starts), ["x86 dispatch fault: " + type(error).__name__]
    try:
        x86.atomic(root / "x86-decisions", json.dumps(log))
    except Exception as error:  # Without the record the x86 rows cannot be accounted for.
        fallback, reasons = list(starts), ["x86 record fault: " + type(error).__name__]
    return dict(fallback=sorted(set(fallback)), reasons=reasons, replays=0 if reasons else 2)


def post_check(hosts, machines, sleep=time.sleep):
    """{name: ok | probe failed | rebooted}. Only a readable, different boot ID means rebooted."""
    found = {}
    for rec in hosts:
        row = {}
        for attempt in range(3):
            try:
                row = x86.probe(rec)
            except (OSError, ValueError, KeyError, TypeError):
                row = {}
            if row.get("boot"):
                break
            if attempt < 2:
                sleep(PROBE_BACKOFF[attempt])
        boot = row.get("boot")
        found[rec["name"]] = ("probe failed" if not boot else
                              "ok" if boot == machines[rec["name"]]["boot"] else "rebooted")
    return found


def dropped(root):
    path = root / "x86-dropped.json"
    return set(json.loads(path.read_bytes())) if path.is_file() else set()


def drop(root, starts, hostnames=()):
    """Move the x86 rows of these slices, and every row from these hosts, out of accepted/.

    Returns every slice that lost a row, for the Pis to run again. The moved rows are kept.
    """
    accepted, aside = root / "accepted", root / "x86-dropped"
    aside.mkdir(mode=0o700, exist_ok=True)
    rows = {int(path.stem): (path, json.loads(path.read_bytes())) for path in accepted.glob("*.json")}
    ours = {task: (path, row) for task, (path, row) in rows.items() if row.get("hw_class") == HW_CLASS}
    # First every slice that loses a row, then every x86 row in those slices, whichever host
    # published it: a retry on another host may have filled part of a slice the Pis now rerun.
    slices = set(starts) | {task - task % SLICE for task, (_, row) in ours.items() if row["host"] in hostnames}
    moved = dropped(root)
    for task, (path, _) in sorted(ours.items()):
        if task - task % SLICE in slices:
            path.rename(aside / path.name)
            moved.add(task)
    x86.atomic(root / "x86-dropped.json", json.dumps(sorted(moved)))
    return sorted(slices)


def checker(root):
    """(manifest digest, row check) for the job's x86 manifest and roster."""
    machines = json.loads((root / "x86-roster").read_bytes())
    other = json.loads((root / "x86-manifest").read_bytes())
    if other != x86.spec_for(other["python"]):
        raise ValueError("Controller x86 build differs from job")
    mid = digest(other)
    by_host = {v["host"]: v for v in machines.values()}
    return mid, lambda row, task: x86.check_row(row, task, mid, by_host[row["host"]])


def decisions(root):
    """x86 attempt records. Outcomes for rows later moved to the Pis count as "dropped"."""
    gone = dropped(root)
    path = root / "x86-decisions"
    log = json.loads(path.read_bytes()) if path.is_file() else []
    return [dict(start=start, host=name, failed=not ok,
                 outcomes=[d if start + i not in gone else "dropped" for i, d in enumerate(outcomes)])
            for start, name, ok, outcomes in log]


def summary_extra(root, machines, outcome, post):
    return dict(slots=sum(v["slots"] for v in machines.values()),
                controller_replays=outcome["replays"], fallback_slices=len(outcome["fallback_all"]),
                dropped_tasks=len(dropped(root)), dropped_reasons=outcome["reasons"],
                post_check=dict(collections.Counter(post.values())))

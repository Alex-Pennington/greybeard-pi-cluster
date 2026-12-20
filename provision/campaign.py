"""Schedule the expanded synthetic workload and reconcile private attempt records.

The synthetic campaign is the one Pi workload that also uses x86 slots. Ready Pis run their
slices through GNU Parallel as before; enabled, ready x86 hosts that pass a live pinned
preflight run a slot-weighted share of the slices through x86.dispatch at the same time. Each
class keeps its own manifest, row checks and retries, so a slice never moves between classes.
Issues 5 and 6, the general runner, soaks and the 64-task pilot never reach this module's x86 path.
"""
from collections import Counter, defaultdict
import concurrent.futures
import contextlib
import csv
import json
import math

from power_window import power_ok, power_tolerable
from pathlib import Path
import subprocess
import tempfile
import time

from batch import dispatch, pilot, rehearse, spec_for
from inventory import POOL, ROOT, atomic, records
import x86

PI_CLASS, PI_ARCH = "pi4", "aarch64"


def require(ok, why):
    if not ok:
        raise ValueError(why)


def check_row(row, task, digest, name, worker, tolerate=False):
    require(row["manifest"] == digest and pilot.canonical(row["task"]) == pilot.canonical(task),
            "Result input differs from the approved manifest")
    require(row["host"] == name and row["boot"] == worker["boot"], "Result host or boot mismatch")
    require(row.get("hw_class") == PI_CLASS and row.get("arch") == PI_ARCH,
            "Result hardware class mismatch")
    require(type(row["errors"]) is int and 0 <= row["errors"] <= task["bits"]
            and (task["eb_n0_db"] is not None or row["errors"] == 0)
            and 0 < row["seconds"] < 55 and 0 < row["rss_KiB"] <= 192 * 1024
            and type(row["cpu"]) is int and 0 <= row["cpu"] < 4, "Invalid task measurements")
    for point in ("before", "after"):
        sample = row[point]
        require((power_ok(sample) or (tolerate and power_tolerable(sample))) and 0 < sample["temp"] < 75000
                and sample["available"] > 131072 and math.isfinite(sample["utc"]),
                "Worker guard failed")


def collect(root, folder, spec, roster):
    digest = pilot.digest(pilot.canonical(spec))
    params = json.loads((folder / "request").read_bytes())
    starts, size = params["starts"], params["size"]
    workers = set((folder / "workers").read_text().splitlines())
    with (folder / "joblog").open() as log:
        jobs = list(csv.DictReader(log, delimiter="\t"))
    require(len(jobs) == len(starts) and {int(r["Seq"]) for r in jobs} == set(range(1, len(starts)+1)),
            "Missing or duplicate scheduler record")
    groups = defaultdict(list)
    for line in (folder / "out").read_bytes().splitlines():
        tag, payload = line.split(b"\t", 1)
        require(1 <= int(tag) <= len(starts), "Unexpected dispatch sequence")
        groups[int(tag)].append(json.loads(payload))
    log = []
    for item in jobs:
        seq = int(item["Seq"])
        start = starts[seq-1]
        name = item["Host"]
        require(name in roster and "1/" + name in workers, "Outside scheduled roster")
        failed = int(item["Exitval"]) != 0 or int(item["Signal"]) != 0
        returned = groups[seq]
        require(len(returned) <= size and (failed or len(returned) == size), "Incomplete exit-zero batch")
        decisions = []
        for offset, row in enumerate(returned):
            task_id = start + offset
            check_row(row, spec["tasks"][task_id], digest, name, roster[name])
            path = root / "accepted" / f"{task_id}.json"
            old = path.read_bytes() if path.exists() else None
            pilot.publish(path, row)
            if old is not None:
                require(path.read_bytes() == old, "Winner changed")
            decisions.append("replayed" if old is not None else "accepted")
        log.append(dict(start=start, count=size, host=name, exit=int(item["Exitval"]),
                        signal=int(item["Signal"]), outcomes=decisions, failed=failed))
    require(bool(int((folder / "exit").read_text())) == any(r["failed"] for r in log),
            "Scheduler and job exit codes differ")
    atomic(folder / "decisions", json.dumps(log))
    return log


def attempt(root, spec, roster, hosts, starts, size, interrupt=False):
    folder = root / ("attempt-" + str(len(list(root.glob("attempt-*")))).zfill(3))
    digest = pilot.digest(pilot.canonical(spec))
    dispatch(root, folder, hosts, digest, starts, size, interrupt)
    return collect(root, folder, spec, roster)


def recover(root, spec, roster, hosts, failed):
    remaining = failed
    for _ in range(2):
        if not remaining:
            return
        # Exclude the last failed board for each slice. Reissue the exact original input.
        grouped = defaultdict(list)
        for item in remaining:
            grouped[(item["host"], item["count"])].append(item["start"])
        remaining = []
        for (previous, count), starts in grouped.items():
            candidates = [n for n in hosts if n != previous]
            require(candidates, "No alternate worker available")
            log = attempt(root, spec, roster, candidates, starts, count)
            remaining.extend(r for r in log if r["failed"])
    require(not remaining, "Two retries exhausted")


def controls(accepted, specs):
    """rehearse.validate for rows that may carry either class's manifest. specs: {class: (mid, spec)}."""
    first = next(iter(specs.values()))[1]
    require(all(spec["tasks"] == first["tasks"] for _, spec in specs.values()), "Class task tables differ")
    expected = {f"{t['id']}.json" for t in first["tasks"]}
    require({p.name for p in accepted.glob("*.json")} == expected, "missing or unexpected result")
    seeds, totals = set(), [0] * 4
    for t in first["tasks"]:
        row = json.loads((accepted / f"{t['id']}.json").read_bytes())
        require(row.get("hw_class") in specs and row["manifest"] == specs[row["hw_class"]][0]
                and pilot.canonical(row["task"]) == pilot.canonical(t)
                and type(row["errors"]) is int and 0 <= row["errors"] <= t["bits"], "invalid record")
        totals[t["id"] % 4] += row["errors"]
        seeds.update(t["streams"].values())
    require(len(seeds) == 2048, "stream collision")
    for t, e in zip(first["tasks"][:4], totals):
        p, n = pilot.expected(t), t["bits"] * 256
        require(abs(e - n * p) <= 6 * math.sqrt(n * p * (1 - p)), "synthetic control failed")
    return dict(accepted=len(expected), streams=len(seeds), errors=totals)


def class_summary(rows, arch, scheduled, attempts, slots=None):
    used = Counter(r["host"] for r in rows)
    temps = [r[p]["temp"] for r in rows for p in ("before", "after") if r[p]["temp"] is not None]
    summary = dict(arch=arch, tasks=len(rows), workers=len(used), scheduled_workers=scheduled,
                   batches=len(attempts), unsuccessful_batches=sum(a["failed"] for a in attempts),
                   replays=sum(a["outcomes"].count("replayed") for a in attempts),
                   peak_c=max(temps, default=0) / 1000,
                   peak_kib=max((r["rss_KiB"] for r in rows), default=0),
                   summed_task_seconds=round(sum(r["seconds"] for r in rows), 3))
    if slots is not None:
        summary["slots"] = slots
    return summary


def validate(root):
    """Check every accepted row against its own class. Top-level worker counts stay Pi-only."""
    accepted = root / "accepted"
    spec = json.loads((accepted / "manifest").read_bytes())
    require(spec == spec_for(spec["python"])
            and (accepted / "manifest").read_bytes() == pilot.canonical(spec), "Controller build differs from job")
    roster = json.loads((root / "roster").read_bytes())
    machines = json.loads((root / "x86-roster").read_bytes()) if (root / "x86-roster").is_file() else {}
    mid = pilot.digest(pilot.canonical(spec))
    specs = {PI_CLASS: (mid, spec)}
    if machines:
        other = json.loads((root / "x86-manifest").read_bytes())
        require(other == x86.spec_for(other["python"]), "Controller x86 build differs from job")
        specs[x86.HW_CLASS] = (pilot.digest(pilot.canonical(other)), other)
    result = controls(accepted, specs)
    by_host = {v["host"]: v for v in machines.values()}
    rows = {PI_CLASS: [], x86.HW_CLASS: []}
    for task in spec["tasks"]:
        row = json.loads((accepted / f"{task['id']}.json").read_bytes())
        if row["hw_class"] == PI_CLASS:
            check_row(row, task, mid, row["host"], roster[row["host"]])
        else:
            x86.check_row(row, task, specs[x86.HW_CLASS][0], by_host[row["host"]])
        rows[row["hw_class"]].append(row)
    attempts = [entry for folder in sorted(root.glob("attempt-*"))
                for entry in json.loads((folder / "decisions").read_bytes())]
    remote = [dict(start=start, host=name, failed=not ok, outcomes=outcomes)
              for start, name, ok, outcomes in
              (json.loads((root / "x86-decisions").read_bytes()) if machines else [])]
    wins = Counter(r["start"] + i for r in attempts + remote
                   for i, decision in enumerate(r["outcomes"]) if decision == "accepted")
    require(wins == Counter(range(1024)), "Scheduler accounting did not reconcile")
    pi = class_summary(rows[PI_CLASS], PI_ARCH, len(roster), attempts)
    used = Counter(r["host"] for r in rows[PI_CLASS])
    result.update(manifest=mid, workers=pi["workers"], scheduled_workers=len(roster),
                  batches=pi["batches"], unsuccessful_batches=pi["unsuccessful_batches"],
                  replays=pi["replays"], missing=0, bits=102400000, peak_c=pi["peak_c"],
                  peak_kib=pi["peak_kib"], summed_task_seconds=pi["summed_task_seconds"],
                  smallest_share=min(used.values(), default=0), largest_share=max(used.values(), default=0),
                  classes={PI_CLASS: pi})
    if machines:
        result["x86_manifest"] = specs[x86.HW_CLASS][0]
        result["classes"][x86.HW_CLASS] = class_summary(
            rows[x86.HW_CLASS], x86.ARCH, len(machines), remote,
            slots=sum(v["slots"] for v in machines.values()))
    return result


def compare(before, after, names):
    deltas = Counter()
    for name in names:
        a, b = (json.loads((folder / (name + ".json")).read_bytes()) for folder in (before, after))
        require(a["boot"] == b["boot"], "Boot changed during campaign")
        for key in a["counters"]:
            change = int(b["counters"][key])-int(a["counters"][key])
            require(change >= 0, "Network counter reset")
            deltas[key] += change
    return dict(deltas)


def x86_hosts(stack):
    """Enabled x86 hosts in state "ready" that pass a live pinned preflight, and why others are out.

    Never a disabled, stale, offline, pending or held host. Any x86 fault leaves the Pi campaign
    to run on its own: the x86 class adds slots, it never gates the Pi workload.
    """
    excluded = {}
    try:
        stack.enter_context(x86.exclusive())
        members = x86.state()
    except BlockingIOError:
        return [], {}, None, {"*": "x86 class busy"}
    except (OSError, ValueError, KeyError, TypeError) as error:
        return [], {}, None, {"*": "x86 records unreadable: " + type(error).__name__}
    release, now = x86.read(x86.base() / "release"), time.time()
    hosts, before = [], {}
    for name, (status, rec, _, _) in sorted(members.items()):
        if status != "ready":
            excluded[name] = status
            continue
        try:
            row = x86.probe(rec)
            receipt = x86.read(x86.base() / "managed" / (name + ".json"))
            ok = x86.passing(x86.checks(rec, row, receipt, release, now))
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


def x86_share(starts, pi_slots, slots):
    """The tail of the slice list, weighted by slot count. The Pis always keep at least one slice."""
    share = min(len(starts) - 1, round(len(starts) * slots / (pi_slots + slots))) if slots else 0
    return starts[:len(starts) - share], starts[len(starts) - share:]


def x86_run(root, mid, spec, roster, hosts, starts):
    """x86.campaign's dispatch and retry rule, on the x86 share only. Slices stay on x86."""
    log = x86.dispatch(root, mid, spec, roster, hosts, starts, 0)
    for attempt in (1, 2, 3):
        done = {start for start, _, ok, _ in log if ok}
        failed = [start for start in starts if start not in done]
        if not failed:
            break
        require(attempt < 3, "Two x86 retries exhausted")
        log += x86.dispatch(root, mid, spec, roster, hosts, failed, attempt)
    atomic(root / "x86-decisions", json.dumps(log))
    accepted = root / "accepted"
    replay = starts[0], starts[-1] + x86.SLICE - 1
    for i in replay:
        row = json.loads((accepted / f"{i}.json").read_bytes())
        require(row["errors"] == pilot.simulate(spec["tasks"][i]), "Controller replay of an x86 row differs")
    return len(replay)


def submit(state, audit, recovery=False, folder_name=None):
    with contextlib.ExitStack() as stack:
        return campaign(state, audit, stack, recovery, folder_name)


def campaign(state, audit, stack, recovery=False, folder_name=None):
    names = sorted(k for k, (s, _) in state.items() if s == "ready")
    require(len(names) >= 2, "At least two ready Pi workers required")
    before, admitted = audit(names)
    require(names == admitted, "Roster changed during preflight")
    enrollment = {v["name"]: v for v in records(POOL / "enrolled")}
    roster = {k: dict(digest=enrollment[k]["digest"], boot=state[k][1]["boot"]) for k in names}
    versions = {state[k][1]["python"] for k in names}
    require(len(versions) == 1, "Python versions differ")
    spec = spec_for(versions.pop())
    hosts, x86_before, x86_python, excluded = x86_hosts(stack)
    folder = POOL / "jobs"
    folder.mkdir(mode=0o700, exist_ok=True)
    if folder_name is None:
        root = Path(tempfile.mkdtemp(prefix="ber-", dir=folder))
    else:
        if Path(folder_name).name != folder_name or folder_name in ("", ".", ".."):
            raise ValueError("Invalid request path")
        root = folder / folder_name
        root.mkdir(mode=0o700)
    atomic(POOL / "latest-campaign", str(root))
    atomic(root / "roster", json.dumps(roster))
    accepted = root / "accepted"
    accepted.mkdir(mode=0o700)
    (accepted / "manifest").write_bytes(pilot.canonical(spec))
    machines, x86_spec = {}, None
    if hosts:
        x86_spec = x86.spec_for(x86_python)
        machines = {rec["name"]: dict(host=x86_before[rec["name"]]["name"],
                                      boot=x86_before[rec["name"]]["boot"],
                                      slots=rec["slots"], digest=rec["digest"]) for rec in hosts}
        atomic(root / "x86-roster", json.dumps(machines))
        atomic(root / "x86-manifest", pilot.canonical(x86_spec).decode())
    sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    begin = time.time()
    atomic(root / "context", json.dumps(dict(revision=sha, recovery=recovery, before=str(before),
                                             started=begin, controller="GNU Parallel",
                                             x86=dict(hosts=sorted(machines), excluded=excluded))))
    size = 8
    require(x86.SLICE == size, "x86 and Pi slice sizes differ")
    if recovery:
        log = attempt(root, spec, roster, names[:1], [0], size, interrupt=True)
        require(log[0]["failed"] and log[0]["outcomes"] == ["accepted"],
                "Expected isolated interruption after one result")
        recover(root, spec, roster, names, log)
        # Verify a conflicting replay cannot replace the accepted result.
        winner = accepted / "0.json"
        original = winner.read_bytes()
        try:
            pilot.publish(winner, dict(json.loads(original), errors=1))
        except ValueError:
            require(winner.read_bytes() == original, "Conflicting retry changed winner")
            atomic(root / "conflict-test", "rejected")
        else:
            raise ValueError("Contradictory result was not rejected")
    starts, elsewhere = x86_share(list(range(size if recovery else 0, 1024, size)), len(names),
                                  sum(v["slots"] for v in machines.values()))
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as side:
        remote = (side.submit(x86_run, root, pilot.digest(pilot.canonical(x86_spec)), x86_spec,
                              machines, hosts, elsewhere) if elsewhere else None)
        log = attempt(root, spec, roster, names, starts, size)
        recover(root, spec, roster, names, [r for r in log if r["failed"]])
        replayed = remote.result() if remote else 0
    result = validate(root)
    if machines:
        result["classes"][x86.HW_CLASS]["controller_replays"] = replayed
        for rec in hosts:
            row = x86.probe(rec)
            require(row.get("boot") == machines[rec["name"]]["boot"], "x86 host rebooted during campaign")
    result["elapsed_s"] = round(time.time()-begin, 3)
    result["conflict_rejected"] = (root / "conflict-test").is_file()
    after, admitted = audit(names)
    require(admitted == names, "Worker health changed at collection")
    result["network_delta"] = compare(before, after, names)
    result["clean_network"] = not any(result["network_delta"].values())
    atomic(root / "after", str(after))
    atomic(root / "summary", json.dumps(result, indent=2))
    result.pop("manifest")
    return result

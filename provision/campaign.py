"""Schedule the expanded synthetic workload and reconcile private attempt records."""
from collections import Counter, defaultdict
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


def require(ok, why):
    if not ok:
        raise ValueError(why)


def check_row(row, task, digest, name, worker, tolerate=False):
    require(row["manifest"] == digest and pilot.canonical(row["task"]) == pilot.canonical(task),
            "Result input differs from the approved manifest")
    require(row["host"] == name and row["boot"] == worker["boot"], "Result host or boot mismatch")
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


def validate(root):
    accepted = root / "accepted"
    spec = json.loads((accepted / "manifest").read_bytes())
    require(spec == spec_for(spec["python"]), "Controller build differs from job")
    roster = json.loads((root / "roster").read_bytes())
    result = rehearse.validate(accepted, spec)
    used, peak, memory, seconds = Counter(), 0, 0, 0.0
    for task in spec["tasks"]:
        row = json.loads((accepted / f"{task['id']}.json").read_bytes())
        name = row["host"]
        check_row(row, task, result["manifest"], name, roster[name])
        used[name] += 1
        peak = max(peak, row["before"]["temp"], row["after"]["temp"])
        memory = max(memory, row["rss_KiB"])
        seconds += row["seconds"]
    attempts = [entry for folder in sorted(root.glob("attempt-*"))
                for entry in json.loads((folder / "decisions").read_bytes())]
    wins = Counter(r["start"] + i for r in attempts
                   for i, decision in enumerate(r["outcomes"]) if decision == "accepted")
    require(wins == Counter(range(1024)), "Scheduler accounting did not reconcile")
    result.update(workers=len(used), scheduled_workers=len(roster), batches=len(attempts),
                  unsuccessful_batches=sum(r["failed"] for r in attempts),
                  replays=sum(r["outcomes"].count("replayed") for r in attempts),
                  missing=0, bits=102400000, peak_c=peak/1000, peak_kib=memory,
                  summed_task_seconds=round(seconds, 3), smallest_share=min(used.values()),
                  largest_share=max(used.values()))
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


def submit(state, audit, recovery=False, folder_name=None):
    names = sorted(k for k, (s, _) in state.items() if s == "ready")
    require(len(names) >= 2, "At least two ready Pi workers required")
    before, admitted = audit(names)
    require(names == admitted, "Roster changed during preflight")
    enrollment = {v["name"]: v for v in records(POOL / "enrolled")}
    roster = {k: dict(digest=enrollment[k]["digest"], boot=state[k][1]["boot"]) for k in names}
    versions = {state[k][1]["python"] for k in names}
    require(len(versions) == 1, "Python versions differ")
    spec = spec_for(versions.pop())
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
    sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    begin = time.time()
    atomic(root / "context", json.dumps(dict(revision=sha, recovery=recovery, before=str(before),
                                             started=begin, controller="GNU Parallel")))
    size = 8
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
    starts = list(range(size if recovery else 0, 1024, size))
    log = attempt(root, spec, roster, names, starts, size)
    recover(root, spec, roster, names, [r for r in log if r["failed"]])
    result = validate(root)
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

#!/usr/bin/env python3
"""Local dashboard. Only explicit aggregate fields may leave this module.

It reads, with one exception: POST /api/priority changes a workload's priority (provision/priorities.py)."""
import argparse
from collections import Counter
import datetime
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
import os
from pathlib import Path
import re
import socketserver
import stat
import sys
import threading
import time

RECENT_ROWS = 20  # The public feed carries up to 20 recent jobs (site contract at 70b4682).

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "provision"))
import general_job
import intake
import manage
import priorities
import spool

EXPECTED = 80
JOBS = {
    spool.matrix_job.WORKLOAD: (6, "KG7HF 110A full matrix", 792, "bases"),
    spool.kg7hf.WORKLOAD: (5, "KG7HF 110A fixed-file replay", 8, "cases"),
    spool.SYNTHETIC: (None, "Synthetic BPSK control", 1024, "tasks"),
}
ASSETS = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"),
          "/style.css": ("style.css", "text/css"), "/runs.js": ("runs.js", "text/javascript")}
ASSETS["/tyr.js"] = ("tyr.js", "text/javascript")  # loads the Tyr tab's chat panel on the signed-in route only
for name in ("icon.svg", "icon-32.png", "icon-180.png", "icon-ask.svg", "icon-ask-32.png"):  # -ask: a question of Tyr's waits
    ASSETS["/" + name] = (name, "image/svg+xml" if name.endswith(".svg") else "image/png")
ASSETS["/launch.js"] = ("launch.js", "text/javascript")  # the Dispatch tab's form; it works on the signed-in route only
ASSETS["/health.js"] = ("health.js", "text/javascript")  # the top of Host health (board_health.py)
ASSETS["/workloads.js"] = ("workloads.js", "text/javascript")  # the Workloads tab (workload_view.py)


def number(value, maximum, minimum=0):
    if type(value) in (float, int) and minimum <= value <= maximum:
        return value
    return None


def hold_reason(name, marked, row, alerts, temp, swap, available):
    # Follow admission order (manage.state()): a power-hold file counts only on a board that is not tolerated, and
    # power is judged by tolerance.admit(). Missing or malformed telemetry alone is not a power warning.
    import tolerance
    if ((marked and not tolerance.tolerated(name)) or "active_undervoltage" in alerts
            or ("historical_undervoltage" in alerts and not tolerance.admit(name, row))):
        return "power"
    if temp is not None and temp >= 75:
        return "temperature"
    if swap is not None and swap > 0:
        return "swap"
    if available is not None and available <= 131072:
        return "memory"
    return "other"


def fleet():
    counts = Counter()
    holds = dict.fromkeys(("power", "swap", "temperature", "memory", "other"), 0)
    temps, memory, swap, ages = [], [], [], []
    now = time.time()
    warnings = 0
    if not (spool.POOL / "enrolled").is_dir():
        raise FileNotFoundError
    members = manage.state()
    marked = {p.name for p in (spool.POOL / "power-hold").glob("*") if not p.is_symlink() and p.is_file()}
    for name, (state, row) in members.items():
        counts["pending" if state == "awaiting_admin" else state] += 1
        if state == "offline":
            continue
        sample = number(row.get("now"), now + 30, 1)
        if sample is not None:
            ages.append(max(0, int(now - sample)))
        raw = row.get("temp")
        temp = None
        if isinstance(raw, str) and re.fullmatch(r"[0-9]{1,6}", raw) and 0 < int(raw) <= 120000:
            temp = int(raw) / 1000
            temps.append(temp)
        available = number(row.get("available"), 16 * 1024**2)
        used = number(row.get("swap"), 16 * 1024**2)
        if available is not None:
            memory.append(available / 1024)
        if used is not None:
            swap.append(used / 1024)
        alerts = manage.alerts(row.get("flags"))
        warnings += any(a.startswith("historical_") for a in alerts)
        if state == "held":
            holds[hold_reason(name, name in marked, row, alerts, temp, used, available)] += 1
    result = {s: counts[s] for s in ("ready", "held", "offline", "drained", "pending")}
    if sum(result.values()) != len(members):
        raise ValueError
    return dict(result, expected=EXPECTED, enrolled=len(members), peak_c=max(temps, default=None),
                min_available_mib=min(memory, default=None), swap_mib=sum(swap) if swap else None,
                history_warnings=warnings, holds=holds, oldest_sample_s=max(ages, default=None))


def read(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError
    with path.open("rb") as stream:
        data = stream.read(1024**2 + 1)
    if len(data) > 1024**2:
        raise ValueError
    return json.loads(data)


def elapsed(folder):
    try:
        start = number(read(folder / "start"), 4102444800)
        finish = number(read(folder / "finish"), 4102444800)
        return number(finish - start, 7 * 86400)
    except (OSError, TypeError, ValueError):
        return None


def receipts(folder, assignments):
    return sum(p.stem in assignments and not p.is_symlink() and p.is_file()
               for p in folder.glob("*.zip"))


def matrix(root, job, extra):
    """Only checked waves contribute winners. A downloaded receipt is still unverified."""
    history, winners = [], set()
    plans = sorted(p for p in root.glob("wave-????") if re.fullmatch("wave-[0-9]{4}", p.name)
                   and not p.is_symlink() and (p / "plan").is_file())
    for folder in plans:
        wave = int(folder.name[-4:]) + 1
        assignments = read(folder / "plan")["assignments"]
        if not isinstance(assignments, dict) or not 1 <= len(assignments) <= EXPECTED:
            raise ValueError
        extra["wave"] = wave
        if not (folder / "checked").exists():
            if job["status"] == "running" and folder == plans[-1]:
                extra.update(assigned=len(assignments), received=receipts(folder, assignments))
            continue
        checked = read(folder / "checked")
        passed, failed = checked["accepted"], checked["failed"]
        if not isinstance(passed, list) or not isinstance(failed, dict) or not failed.keys() <= assignments.keys():
            raise ValueError
        expected = {spec["base"] for name, spec in assignments.items() if name not in failed}
        if (expected != set(passed) or len(expected) != len(passed)
                or len(expected) + len(failed) != len(assignments)):
            raise ValueError
        winners.update(expected)
        extra["rejected"] += len(failed)
        history.append(dict(wave=wave, assigned=len(assignments), accepted=len(expected),
                            failed=len(failed), seconds=elapsed(folder),
                            peak_c=number(checked["peaks"].get("temperature_c"), 120, 1)))
    if len(winners) > job["total"]:
        raise ValueError
    if job["status"] != "completed":
        job["completed"] = len(winners)
        if not plans and (root / "progress").is_file():
            progress = read(root / "progress")
            count = progress["completed_bases"]
            if type(count) is not int or not 0 <= count <= job["total"] == progress["total"]:
                raise ValueError
            job["completed"] = count
            extra["wave"] = number(progress["wave"], 10000, 1)
    return history[-48:]


def outcome(result):
    """Expose only approved aggregate measures from the published matrix result."""
    try:
        spool.matrix_job.validate(result)
    except (ValueError, KeyError, TypeError):
        return None

    def count(value, limit):
        return value if type(value) is int and 0 <= value <= limit else None

    exact = result["exact"]
    scores = {label: count(exact[key], result["accepted"]) for label, key in (
        ("kg7hf", "paul_exact"), ("whole", "alex_whole_exact"), ("stream", "alex_stream_exact"))}
    network = result.get("network_delta")
    network = network if isinstance(network, dict) else {}
    counters = {key: count(network.get(key), 2**53 - 1)
                for key in ("rx_dropped", "tx_dropped", "rx_errors", "tx_errors")}
    rss = count(result.get("peak_rss_kib"), 16 * 1024**2)
    return dict(**scores, **counters, stable_workers=count(result.get("stable_workers"), EXPECTED),
                peak_c=number(result.get("peak_c"), 120, 1),
                peak_mib=rss / 1024 if rss else None,
                cpu_seconds=number(result.get("cpu_seconds"), 365 * 86400 * EXPECTED))


UNITS = ("base_cases", "fixed_cases", "tasks")


def listed_issue(value):
    return value if type(value) is int and not isinstance(value, bool) and 1 <= value <= 100000 else None


# Registered general workload -> the greybeard-pi-cluster issue or pull request it was submitted
# on. Reviewed by hand and read only here: it feeds no pin input. Registering
# a workload in general_job.REGISTRY adds its entry here. A request's own recorded issue wins.
GENERAL_ISSUES = {
    "mars-suite/modem-110-short": 1,
    "mars-suite/modem-110-peak": 1,
    "mars-suite/hf-primer": 21,
    "mars-suite/hf-phase2-arm64": 45,
    "mars-suite/hf-phase2-x86": 45,
    "mars-suite/hf-phase3-arm64": 54,
    "mars-suite/hf-phase3-x86": 54,
    "mars-suite/hf-phase4-arm64": 59,
    "mars-suite/hf-phase4-x86": 59,
    "mars-suite/modem-turbo-compare-x86": 57,
    "mars-suite/modem-110-full-x86-3": 58,
    "rhizomatica/mercury-rung-sweep": 7,
    "rhizomatica/mercury-rung-peak": 7,
    "mars-suite/kg7hf-110a-x86": 19,
    "mars-suite/modem-110-full-x86": 29,
    "mars-suite/modem-110-full-x86-2": 44,
    "mars-suite/m110a-study-x86": 31,
    "mars-suite/m110a-study-arm64": 31,
    "mars-suite/m110a-study-ref-arm64": 31,
    "mars-suite/m110a-study-ref-x86": 31,
    "mars-suite/m110a-study-ref-fix-arm64": 31,
    "mars-suite/m110a-study-ref-fix-x86": 31,
    "mars-suite/m110a-study-ref-six-arm64": 31,
    "mars-suite/m110a-study-ref-six-x86": 31,
    "marscom-modem/wid0-endpoint-arm64": 37,
    "marscom-modem/wid0-endpoint-x86": 37,
    "marscom-modem/wid0-integrity-arm64": 34,
    "marscom-modem/wid0-integrity-x86": 34,
    "mars-suite/receiver-timing-arm64": 67,
    "mars-suite/receiver-timing-x86": 67,
    "mars-suite/m110a-screen-arm64": 74,
    "cluster/flops-arm64": 75,
    "cluster/flops-x86": 75,
    "mars-suite/m110a-confirm-arm64": 79,
    "mars-suite/m110a-confirm-x86": 79,
    "mars-suite/appc-gate-arm64": 83,
    "cluster/collatz-blocks": 88,
    "marscom-modem/sindri-appc-probe-arm64": 89,
    "marscom-modem/sindri-viterbi-ring-arm64": 89,
    "marscom-modem/sindri-completion-arm64": 90,
    "marscom-modem/tyr-85-main99-arm64": 91,
    "marscom-modem/p1-ring84-hour99-arm64": 92,
    "marscom-modem/p1-ring84-hour99-arm64-v2": 93,
    "marscom-modem/p1-ring84-hour99-arm64-v3": 94,
    "marscom-modem/p1-core1228-hour99-arm64": 96,
    "marscom-modem/sindri-300s-interval-arm64": 95,
    "marscom-modem/candidate-1228-arm64": 97,
    "marscom-modem/candidate-1228-lan-arm64": 97,
    "marscom-modem/sindri-i23-global-arm64": 98,
    "marscom-modem/sindri-300s-terminal-arm64": 99,
    "marscom-modem/sindri-150s-gain-arm64": 100,
    "marscom-modem/sindri-wid0-adjacent-arm64": 101,
    "marscom-modem/sindri-wid0-flat-arm64": 102,
    "marscom-modem/sindri-wid0-guard-arm64": 103,
    "marscom-modem/sindri-wid0-joint-arm64": 104,
    "marscom-modem/sindri-wid0-cw01-arm64": 105,
    "marscom-modem/sindri-wid0-cw02-arm64": 106,
    "marscom-modem/sindri-i28-arm64": 107,
    "marscom-modem/sindri-i07-arm64": 108,
    "marscom-modem/sindri-i28-qpsk-arm64": 109,
    "marscom-modem/sindri-i28-pair-arm64": 110,
    "marscom-modem/sindri-wid0-cw40-arm64": 111,
    "marscom-modem/sindri-wid0-cw49-arm64": 112,
    "marscom-modem/sindri-wid0-cw49-qualification-arm64": 113,
}


def general_issue(item):
    """The public issue of a general-runner request: its recorded issue, else the map, else None."""
    recorded = listed_issue(item.get("issue"))
    if recorded is not None:
        return recorded
    try:
        return listed_issue(GENERAL_ISSUES.get(item["workload"]))
    except (KeyError, TypeError):
        return None


def request_issue(identifier):
    """The public issue of a request, or None when it has none or cannot be read."""
    try:
        item = spool.get(identifier)
        if item.get("runner") == "general":
            return general_issue(item)
        return listed_issue(JOBS[item["workload"]][0])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def declared(workload):
    """(task count, unit) the registered job file declares. (0, "tasks") when it cannot be read.

    The job file schema declares no unit today, so the unit is "tasks" until it does.
    """
    try:
        spec, _ = general_job.approved(workload)
        unit = spec.get("unit")
        return len(spec["tasks"]), unit if unit in UNITS else "tasks"
    except (OSError, ValueError, KeyError, TypeError):
        return 0, "tasks"


_checked_waves = {}     # wave folder -> (checked file's stat, its row): a request can hold thousands of waves.
_checked_lock = threading.Lock()
CHECKED_WAVES = 20000


def checked_wave(folder, wave):
    """(failed count, history row or None) of one checked wave, read once until its `checked` changes."""
    stamp = stat_key(folder / "checked")
    with _checked_lock:
        known = _checked_waves.get(str(folder))
    if known is not None and known[0] == stamp:
        return known[1]
    assignments = read(folder / "plan")["assignments"]
    if not isinstance(assignments, dict) or not 1 <= len(assignments) <= EXPECTED:
        raise ValueError
    checked = read(folder / "checked")
    passed, failed = checked["accepted"], checked["failed"]
    if not isinstance(passed, list) or not isinstance(failed, dict) or not failed.keys() <= assignments.keys():
        raise ValueError
    settled = len(passed) + len(failed)  # a wave lost to a restart settles nothing
    row = None
    if settled:
        row = dict(wave=wave, assigned=settled, accepted=len(passed), failed=len(failed),
                   seconds=elapsed(folder), peak_c=number(checked["peaks"].get("temperature_c"), 120, 1))
    with _checked_lock:
        if len(_checked_waves) >= CHECKED_WAVES:
            _checked_waves.clear()
        _checked_waves[str(folder)] = (stamp, (len(failed), row))
    return len(failed), row


def general_waves(root, job, extra):
    """The checked waves of a general-runner pass. A wave's units are those the check settled. Several
    waves can be in flight on disjoint boards (general_flow.py): assigned and received count the boards
    of every unchecked one, a board once, by its latest wave."""
    history, inflight = [], {}
    plans = sorted(p for p in root.glob("wave-????") if re.fullmatch("wave-[0-9]{4}", p.name)
                   and not p.is_symlink() and (p / "plan").is_file())
    for folder in plans:
        wave = int(folder.name[-4:]) + 1
        extra["wave"] = wave
        if not (folder / "checked").exists():
            assignments = read(folder / "plan")["assignments"]
            if not isinstance(assignments, dict) or not 1 <= len(assignments) <= EXPECTED:
                raise ValueError
            if job["status"] == "running":
                for board in assignments:
                    inflight[board] = receipts(folder, {board: None})
            continue
        failed, row = checked_wave(folder, wave)
        extra["rejected"] += failed
        if row:
            history.append(row)
    if inflight:
        extra.update(assigned=min(len(inflight), EXPECTED), received=min(sum(inflight.values()), EXPECTED))
    return history[-48:]


def yielded_soak(item):
    """A soak that stepped aside for a primary. The spool keeps it "running"; no board is on it."""
    return bool(item.get("soak")) and item.get("paused") is True and item["status"] == "running"


# What a running request is doing now. The ledger calls a request "running" from its first step to its
# verdict, whether or not any task of it is out: x86 primaries run side by side and a later one gets only the
# slots the first cannot use, and a Pi primary put behind another by priority keeps its status. Display only:
# nothing is written, and no status changes.
GAP_S = 60  # no task for less than this reads as between two tasks, not as waiting
_flying = {}  # job folder name -> monotonic time a task of it was last seen in flight


def tasks_in_flight(item, root):
    """How many tasks of this attempt are out now, or None when its files cannot say.

    x86: the lane's inflight/ ledger, one file per unit launched and not settled. Pi: the tasks of every
    unchecked wave that have no receipt yet."""
    if shown_lane(item) == spool.X86:
        units = 0
        for path in (spool.POOL / "x86" / "inflight").glob("*.json"):
            try:
                units += read(path)["request"] == root.name
            except (OSError, ValueError, KeyError, TypeError):
                continue  # settled while we looked
        return units
    if item.get("runner") != "general" and item.get("workload") != spool.matrix_job.WORKLOAD:
        return None
    tasks = 0       # A board may hold several tasks, each in a wave of its own.
    for folder in root.glob("wave-????"):
        if not re.fullmatch("wave-[0-9]{4}", folder.name) or (folder / "checked").exists():
            continue
        if (folder / "plan").is_file():
            tasks += sum(not (folder / (board + ".zip")).is_file() for board in read(folder / "plan")["assignments"])
    return tasks


def saved_waiting(item):
    """How many saved results of a running request are not judged again yet after a restart. They were
    verified before; the page counts them, so its percentage does not fall to zero at a restart."""
    try:
        attempt = item["attempts"]
        if type(attempt) is not int or not 0 < attempt <= 3:
            return 0
        root = spool.POOL / "jobs" / f'{item["id"]}-{attempt}'
        path = root / "credit"
        if root.is_symlink() or not path.is_file():
            return 0
        record = read(path)
        return len(set(record["candidates"]) - set(record["decided"]))
    except (OSError, ValueError, KeyError, TypeError):
        return 0


def saved_before(item):
    """How many results a requeued request that has not started will take over: those of the request it
    replaces, on the same job file. They are checked again when it starts."""
    try:
        if item.get("runner") != "general" or shown_status(item) != "queued" or not item.get("requeued_from"):
            return 0
        before = spool.get(item["requeued_from"])
        if (before["workload"], before.get("manifest")) != (item["workload"], item.get("manifest")):
            return 0
        folders = [folder_facts(root) for root in attempt_roots(before)]
        return len(set().union(*(tasks for key, tasks in folders if key == folders[-1][0]))) if folders else 0
    except (OSError, ValueError, KeyError, TypeError):
        return 0


def activity(item):
    """None unless the request reads "running". Else {state, tasks, completed, total}:
    "running" with the tasks out now (null within GAP_S of the last one), "waiting" with none, or
    "rechecking" while a restart's saved results are verified again (completed of total). None too when its
    files cannot be read: the page then says plain "Running"."""
    try:
        if shown_status(item) != "running":
            return None
        attempt = item["attempts"]
        if type(attempt) is not int or not 0 < attempt <= 3:
            return None
        root = spool.POOL / "jobs" / f'{item["id"]}-{attempt}'
        if root.is_symlink():
            return None
        out = dict(state="running", tasks=None, completed=None, total=None)
        progress = read(root / "progress") if (root / "progress").is_file() else {}
        if progress.get("crediting") is True:
            total = number(progress.get("total"), 100000, 1)
            done = number(progress.get("completed"), total or 0)
            return dict(out, state="rechecking", completed=None if total is None else done,
                        total=None if done is None else total)
        count = tasks_in_flight(item, root)
        if count is None:
            return None
        if count:
            _flying[root.name] = time.monotonic()
            return dict(out, tasks=count)
        # Between two tasks: seen by an earlier build, or (after a viewer restart) a receipt just landed.
        seen = _flying.get(root.name)
        if seen is not None and time.monotonic() - seen < GAP_S:
            return out
        accepted = root / "accepted"
        if accepted.is_dir() and time.time() - accepted.stat().st_mtime < GAP_S:
            return out
        return dict(out, state="waiting", tasks=0)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def shown_lane(item):
    """The lane to show for a request. Display only: nothing is written, and a request whose lane cannot
    be read shows as arm64, the lane that ends it."""
    try:
        return spool.lane_of(item)
    except spool.LaneUnknown:
        return spool.ARM64


def shown_status(item):
    """The status a page shows. A yielded soak waits for the boards, so it reads "queued"."""
    return "queued" if yielded_soak(item) else item["status"]


def last_changed(item):
    """When a request record last changed, or None. A failed request that never ran has no finished stamp.

    spool.save() replaces the record file whole (atomic), so its modification time is the moment of
    the last status change. spool.py is not touched.
    """
    try:
        record = spool.path(item["id"]) / "job"
        if record.is_symlink() or not record.is_file():
            return None
        return number(record.stat().st_mtime, 4102444800)
    except (OSError, ValueError, KeyError, TypeError):
        return None


def describe(item, detail=False):
    general = item.get("runner") == "general"
    shown_unit = "tasks"
    if general:
        # A registered general-runner workload. Its unit "units" has no kind in versions 1 and 2
        # (public_feed.supported); version 3 shows it as kind "general".
        issue, title, total, unit = None, str(item["workload"])[:80], 0, "units"
        total, shown_unit = declared(item["workload"])
    else:
        issue, title, total, unit = JOBS[item["workload"]]
    status = item["status"]
    job = dict(lane=shown_lane(item), issue=issue, title=title, status=status, started=number(item.get("started"), 4102444800),
               finished=number(item.get("finished"), 4102444800), unit=unit, total=total,
               completed=0, soak=bool(item.get("soak")))
    if status in ("failed", "interrupted") and job["finished"] is None:
        # e.g. spool.py marks "reviewed build changed" without a finished stamp.
        changed = last_changed(item)
        started = job["started"]
        job["finished"] = changed if changed is None or started is None else max(changed, started)
    if general:
        job["declared_unit"] = shown_unit  # Only general-runner rows carry the extra fields.
        job["soak_info"] = None
        job["issue"] = general_issue(item)  # a soak records its own issue; else the workload's map entry
    if item.get("soak"):
        job["soak_info"] = {"pass": item.get("soak_pass"), "stop": item.get("stop"),
                            "repeats": request_issue(item.get("primary")),  # null when the primary has no cluster issue (site contract)
                            "yielded": item.get("paused") is True}
    extra = dict(wave=None, assigned=0, received=0, rejected=0, outcome=None)
    waves = []
    attempt = item["attempts"]
    if type(attempt) is not int or not 0 <= attempt <= 3:
        raise ValueError
    if status == "completed" and general:
        result = read(spool.path(item["id"]) / "result")
        total = result["tasks"]
        failed = result.get("failed_tasks", {})     # completed with failed tasks (general_job.exhausted)
        if (type(total) is not int or type(failed) is not dict or result["accepted"] + len(failed) != total
                or result["missing"] != 0):
            raise ValueError
        job.update(total=total, completed=result["accepted"])
        if failed:
            job["failed_tasks"] = len(failed)   # the page says "completed, N failed"; the feed cannot carry it
    elif status == "completed":
        result = read(spool.path(item["id"]) / "result")
        if result["accepted"] != total * (6 if issue == 6 else 1) or result["missing"] != 0:
            raise ValueError
        job["completed"] = total
        if issue == 6 and detail:
            extra["outcome"] = outcome(result)
    if attempt and (detail or status in ("failed", "interrupted", "running")):
        # spool.get() validates the identifier, and attempts are bounded integers.
        root = spool.POOL / "jobs" / f'{item["id"]}-{attempt}'
        if root.is_symlink():
            raise ValueError
        if issue == 6:
            waves = matrix(root, job, extra)
        elif general and status != "completed":
            progress = read(root / "progress") if (root / "progress").is_file() else {}
            job["total"] = number(progress.get("total"), 100000, 0) or job["total"]
            job["completed"] = sum(p.is_file() and not p.is_symlink() for p in (root / "accepted").glob("*.zip"))
            if job["completed"] > 100000:
                raise ValueError
            if detail:
                waves = general_waves(root, job, extra)
        elif general and detail:
            waves = general_waves(root, job, extra)
        elif status != "completed":
            pattern = "*.zip" if issue == 5 else "*.json"
            accepted = root / "accepted"
            count = sum(p.is_file() and not p.is_symlink() for p in accepted.glob(pattern)
                        if issue == 5 or (p.stem.isdecimal() and 0 <= int(p.stem) < total))
            if count > total:
                raise ValueError
            job["completed"] = count
            phase = root / "fleet"
            if issue == 5 and status == "running" and not count and (phase / "plan").is_file():
                tasks = read(phase / "plan")["assignments"]
                if not isinstance(tasks, dict) or len(tasks) > EXPECTED:
                    raise ValueError
                extra.update(assigned=len(tasks), received=receipts(phase, tasks))
    job["status"] = shown_status(item)
    if yielded_soak(item):
        extra.update(assigned=0, received=0)  # A yielded soak holds no board.
    doing = activity(item)
    if doing:
        job["activity"] = doing  # Local page only; the public feed selects its own fields.
        waiting = saved_waiting(item)
        if waiting:
            job["rechecking"] = waiting  # Local page only, as above.
    elif saved_before(item):
        job["rechecking"] = saved_before(item)
    if detail:
        waveforms = job["completed"] * (6 if issue == 6 else 1) if issue else None
        job.update(extra, waveforms=waveforms, records=waveforms * 2 if issue else None)
    return job, waves


# Cluster throughput (public feed version 5): receipts the controller verified, and failed or lost
# receipts, per UTC hour for the last 24 hours, binned by the hour the wave finished. A refusal is
# not an attempt and is not counted. The unit is the task (a receipt), never a waveform.
HOUR_S = 3600
HOURS = 24
PER_HOUR = 1000000  # the site's bound on each hourly count; a larger sum is held at the bound
X86_SLICE = 8  # x86.SLICE: tasks per x86 batch, the size of a batch that came back failed
MAX_ROOTS = 2000  # job folders scanned per pass, newest first
MAX_UNITS = 20000  # wave folders and ledger files examined per pass
PHASES = ("qualification-1", "qualification-2", "fleet")  # the issue 5 replay's waves
_unit_cache = {}  # unit path -> (signature, (finish, checked, failed) or None)
_unit_lock = threading.Lock()


def stat_key(path):
    """The modification time (ns) of a regular file that is not a symlink, else None."""
    try:
        info = path.lstat()
    except OSError:
        return None
    return info.st_mtime_ns if path.is_file() and not path.is_symlink() else None


def finish_of(folder, fallback):
    """The wave's finish time: the controller's own stamp, else the given fallback."""
    try:
        value = number(read(folder / "finish"), 4102444800)
    except (OSError, TypeError, ValueError):
        value = None
    return value if value else fallback


def count_wave(folder):
    """(checked, failed) of a general-runner or matrix wave the controller has checked.

    General runner: receipts verified, failed and lost; not the refused, nor the tasks that a shared Pi
    turned away or stopped for the sake of its others (`full` and `crowded`, listed under lost too). Matrix:
    accepted receipts and failed ones.
    """
    result = read(folder / "checked")
    done = result["verified"] if "verified" in result else result["accepted"]
    lost = result.get("lost", [])
    if isinstance(lost, list):
        lost = [board for board in lost if board not in result.get("full", ()) and board not in result.get("crowded", ())]
    if not (isinstance(done, list) and isinstance(lost, list) and isinstance(result["failed"], dict)):
        raise ValueError
    return len(done), len(result["failed"]) + len(lost)


def count_phase(folder):
    """A replay phase (issue 5): every board's receipt verified, or the job failed."""
    assignments = read(folder / "plan")["assignments"]
    if not isinstance(assignments, dict) or not 1 <= len(assignments) <= EXPECTED:
        raise ValueError
    return len(assignments), 0


def count_attempt(path, entries, slice_size=None, gone=()):
    """(checked, failed) from a campaign's decisions: the outcomes of each batch, less rows moved."""
    if not isinstance(entries, list):
        raise ValueError
    checked = failed = 0
    for entry in entries:
        if slice_size is None:  # a Pi campaign attempt: {start, count, failed, outcomes}
            start, size, bad, outcomes = entry["start"], entry["count"], entry["failed"], entry["outcomes"]
        else:  # an x86 campaign: [start, host, ok, outcomes]
            start, _, ok, outcomes = entry
            size, bad = slice_size, not ok
        if not isinstance(outcomes, list) or type(size) is not int or size < 0 or type(start) is not int:
            raise ValueError
        kept = sum(start + i not in gone for i in range(len(outcomes)))
        checked += kept
        failed += max(0, size - len(outcomes)) if bad else 0
    return checked, failed


def read_unit(kind, path):
    """(signature, reader) for one ledger unit, or None when it has nothing to count yet."""
    if kind == "wave":
        checked, finish = stat_key(path / "checked"), stat_key(path / "finish")
        if checked is None:
            return None  # still in flight: it counts when it finishes
        return (checked, finish), lambda: (finish_of(path, checked / 1e9), *count_wave(path))
    if kind == "phase":
        verified, finish = stat_key(path / "verified"), stat_key(path / "finish")
        if verified is None or finish is None:
            return None
        return (verified, finish), lambda: (finish_of(path, finish / 1e9), *count_phase(path))
    stamp = stat_key(path / "decisions" if kind == "attempt" else path)
    if stamp is None:
        return None
    if kind == "attempt":
        return (stamp,), lambda: (stamp / 1e9, *count_attempt(path, read(path / "decisions")))
    sibling = path.with_name("x86-dropped.json") if path.name == "x86-decisions" else None
    moved = stat_key(sibling) if sibling else None

    def x86_ledger():
        gone = set(read(sibling)) if moved is not None else set()
        return (stamp / 1e9, *count_attempt(path, read(path), X86_SLICE, gone))
    return (stamp, moved), x86_ledger


def ledger_units(roots):
    """Every (kind, path) ledger unit under the controller's job folders. Never follows a symlink."""
    seen = []
    for jobs in roots:
        try:
            entries = [e for e in os.scandir(jobs) if e.is_dir(follow_symlinks=False)]
        except OSError:
            continue
        seen.extend(entries)
    def newest(entry):
        try:
            return entry.stat(follow_symlinks=False).st_mtime_ns
        except OSError:
            return 0
    seen.sort(key=newest, reverse=True)
    for root in seen[:MAX_ROOTS]:
        base = Path(root.path)
        try:
            names = os.listdir(base)
        except OSError:
            continue
        for name in names:
            if re.fullmatch("wave-[0-9]{4}", name):
                yield "wave", base / name
            elif name in PHASES:
                yield "phase", base / name
            elif re.fullmatch("attempt-[0-9]{3}", name):
                yield "attempt", base / name
            elif name in ("decisions", "x86-decisions"):
                yield "file", base / name


def hourly_throughput(generated):
    """{hour, checked[24], failed[24]} for the 24 UTC hours ending with the one `generated` falls in.

    Reads the controller's job ledger, which the viewer never writes. A wave counts in the hour it
    finished; one still in flight counts when it finishes. A wave whose files cannot be read is
    skipped. Each wave is read once and kept until its files change. None when nothing can be read.
    """
    hour = int(generated) // HOUR_S * HOUR_S
    first = hour - (HOURS - 1) * HOUR_S
    checked, failed = [0] * HOURS, [0] * HOURS
    roots = (spool.POOL / "jobs", spool.POOL / "x86" / "jobs")
    keep, examined = {}, 0
    with _unit_lock:
        for kind, path in ledger_units(roots):
            examined += 1
            if examined > MAX_UNITS:
                break
            try:
                if path.stat().st_mtime < first:  # last touched before the window: cannot be in it
                    continue
                unit = read_unit(kind, path)
            except OSError:
                continue
            if unit is None:
                continue
            signature, reader = unit
            known = _unit_cache.get(str(path))
            if known is not None and known[0] == signature:
                row = known[1]
            else:
                try:
                    row = reader()
                    if not (type(row[1]) is int and type(row[2]) is int
                            and number(row[0], 4102444800) is not None):
                        row = None
                except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError, OverflowError):
                    row = None  # skipped, and not read again until it changes
            keep[str(path)] = (signature, row)
            if row is not None:
                slot = int(row[0]) // HOUR_S - first // HOUR_S
                if 0 <= slot < HOURS:
                    checked[slot] += row[1]
                    failed[slot] += row[2]
        _unit_cache.clear()
        _unit_cache.update(keep)
    return dict(hour=hour, checked=[min(n, PER_HOUR) for n in checked],
                failed=[min(n, PER_HOUR) for n in failed])


def x86_group():
    """The separate x86 worker group, from stored evidence only. Never raises, never touches a host.

    x86.py is imported here, not at the top, so a broken x86 module or record cannot stop the Pi
    page. It reads local/controller/x86/ and makes no network call.
    """
    try:
        import x86
        try:
            import x86_book     # Before any state is read: it sets how many tasks a CPU may hold (pack_checks).
        except Exception:  # noqa: BLE001
            x86_book = None
        now = time.time()
        members = x86.state(now)
        report = x86.status()
        hosts = []
        try:
            booked = x86_book.summary(now)      # Aggregate MiB per host; owner names stay on the LAN viewer.
        except Exception:  # noqa: BLE001
            booked = {}
        for name, info in sorted(report["hosts"].items()):
            status, rec, row, found = members[name]
            stamp = row.get("now") if isinstance(row, dict) else None
            known = (isinstance(stamp, (int, float)) and not isinstance(stamp, bool)
                     and abs(stamp) < 2**53 and status != "disabled")
            hosts.append(dict(
                name=name, state=info["state"], enabled=bool(info["enabled"]),
                slots_ready=rec["slots"] if info["state"] == "ready" else 0, slots=rec["slots"],
                arch=info["arch"] if isinstance(info["arch"], str) else None,
                probe_age_s=max(0, int(now - stamp)) if known else None,
                booked_mib=booked.get(name, {}).get("booked_mib", 0),
                booking_owners=booked.get(name, {}).get("owners", []),
                **x86_memory(name, rec, row, info),
                not_applicable=sorted(set(info["not_applicable"]) | set(x86.NOT_APPLICABLE))))
        keys = ("designated", "enabled", "ready", "slots_ready", "pending", "held", "stale",
                "offline", "disabled")
        return dict(available=True, hw_class=report["hw_class"], hosts=hosts,
                    **{key: report[key] for key in keys})
    except Exception as error:  # noqa: BLE001
        # Any failure, including a bad import or a corrupt file, leaves the Pi page whole.
        return dict(available=False, reason=type(error).__name__ + ": evidence unreadable")


SOAK_ENTRIES = 24  # entries shown; soaks.json holds a handful


def soak_stop_text(stop, done):
    """How far an entry is through its stop condition: "2 of 5", "3, until removed", "3, until 2026-12-31"."""
    if stop == "until-removed":
        return f"{done}, until removed"
    if isinstance(stop, dict) and set(stop) == {"passes"} and type(stop["passes"]) is int and stop["passes"] > 0:
        return f"{done} of {stop['passes']}"
    if isinstance(stop, dict) and set(stop) == {"until"} and number(stop["until"], 4102444800) is not None:
        return f"{done}, until " + time.strftime("%Y-%m-%d", time.gmtime(stop["until"]))
    return f"{done}, stop not valid"


def soak_row(index, entry, passes, state, lane, position, detail=False):
    done = sum(p["status"] == "completed" for p in passes)
    last = max(passes, key=lambda p: p["created"], default=None)
    live = next((p for p in passes if p["status"] == "running" and p.get("paused") is not True), None)
    progress = None
    if live is not None:
        try:
            shown = describe(live)[0]
            progress = dict(completed=shown["completed"], total=shown["total"])
        except Exception:  # noqa: BLE001  one unreadable pass leaves the row, not the page
            progress = None
    outcome_text = None
    if last is not None:
        outcome_text = shown_status(last)
        if last["status"] in ("failed", "interrupted") and isinstance(last.get("failure"), str):
            outcome_text += ": " + last["failure"][:80]
    row = dict(position=position, lane=lane, workload=str(entry.get("workload"))[:80],
               priority=entry["priority"] if type(entry.get("priority")) is int else None,
               stop=soak_stop_text(entry.get("stop"), done), passes_done=done, progress=progress,
               last_started=None if last is None else number(last.get("started") or last["created"], 4102444800),
               last_outcome=outcome_text, state=state)
    if detail:  # /api/runs only: /api/status rows keep exactly the fields above
        doing = None if live is None else activity(live)
        if doing:
            row["activity"] = doing
        row.update(issue=listed_issue(entry.get("issue")), **pass_strip(passes))
    return row


def soak_queue(jobs, detail=False, entry_limit=SOAK_ENTRIES):
    """The soak queue per lane, in the order the scheduler will take it. Read-only; never raises.

    Order comes from spool.soak_rank, the function soak_due itself ranks with. The entry with a pass running
    comes first, then the rest in rank (next, 2, 3 ...), then entries that are not eligible, each with the
    reason soak-status.json holds. Eligibility is read from that file, so no manifest is parsed here beyond
    the cached general_job.approved that shown_lane already uses."""
    try:
        entries, problem = spool.soak_entries()
        try:
            status = read(spool.POOL / "soak-status.json")
            status = status if isinstance(status, dict) else {}
        except (OSError, ValueError):
            status = {}
        passes = {}
        for job in jobs:
            if job.get("soak") and isinstance(job.get("nomination"), str):
                passes.setdefault(job["nomination"], []).append(job)
        rows, rest, text = [], {lane: [] for lane in spool.LANES}, {}
        for index, entry in enumerate(entries[:entry_limit]):
            name = entry.get("workload")
            try:
                lane = spool.workload_lane(name) if isinstance(name, str) else spool.ARM64
            except spool.LaneUnknown:
                lane = spool.ARM64
            said = status.get(f"{index}:{name}")
            text[index] = said if isinstance(said, str) else "not yet evaluated"
            if text[index].startswith("eligible") and type(entry.get("priority")) is int:
                rows.append((index, lane, dict(nomination=spool.nomination(entry), priority=entry["priority"])))
            else:
                rest[lane].append(index)
        order = spool.soak_rank(rows, jobs)
        lanes = []
        for lane in spool.LANES:
            queue = [index for index, _, _ in order.get(lane, [])]
            running = next((i for i in queue if any(
                p["status"] == "running" and p.get("paused") is not True
                for p in passes.get(spool.nomination(entries[i]), []))), None)
            if running is not None:
                queue.remove(running)
                queue.insert(0, running)
            out = []
            for place, index in enumerate(queue):
                if index == running:
                    position = "running"
                else:
                    turn = place - (running is not None)
                    position = "next" if turn == 0 else str(turn + 1)
                out.append(soak_row(index, entries[index], passes.get(spool.nomination(entries[index]), []),
                                    text[index], lane, position, detail))
            out += [soak_row(i, entries[i], passes.get(spool.nomination(entries[i]), []), text[i], lane, None,
                             detail) for i in rest[lane]]
            lanes.append(dict(lane=lane, rows=out))
            if detail:
                lanes[-1]["empty_reason"] = empty_reason(out, problem)
        return dict(available=True, problem=problem, lanes=lanes)
    except Exception as error:  # noqa: BLE001
        return dict(available=False, problem=type(error).__name__ + ": soak queue unreadable", lanes=[])


def x86_memory(name, rec, row, info):
    """Memory facts of one x86 host for the LAN page: its memory budget and task cap, the MiB the
    cluster's running tasks have declared (the live wave's reservation, x86_book.reservations), the
    tasks the last probe saw running, and the host's free memory at that probe. None where unknown."""
    def whole(value):
        return value if type(value) is int and 0 <= value < 2 ** 40 else None
    out = dict(mem_budget_mib=None, max_tasks=None, tasks_mib=None, tasks_running=None, available_mib=None)
    try:
        out["mem_budget_mib"] = whole(info.get("mem_budget_mib"))
        out["max_tasks"] = whole(info.get("max_tasks"))
    except AttributeError:
        pass
    try:
        import x86_book
        out["tasks_mib"] = whole(x86_book.reservations(name))
    except Exception:  # noqa: BLE001
        pass
    if isinstance(row, dict):
        out["tasks_running"] = whole(row.get("running"))
        kib = whole(row.get("available"))
        out["available_mib"] = kib >> 10 if kib is not None else None
    return out


# Runs (/api/runs). The LAN page's run view: one row per logical run, the lanes' current work and the soak
# queue with each entry's pass history. Served on its own endpoint, never inside /api/status: the feed
# exporter reads at most 64 KiB of /api/status (public_feed.py), and these rows grow with the ledger.
# Read-only, like the rest of this module.
RUN_ROWS = 500  # runs listed, newest activity first; run_counts still cover the whole ledger
RUN_LINKS = 100  # links listed per run, newest kept
SOAK_PASSES = 60  # passes listed per soak entry, newest kept
PACE_WINDOW_S = 7200  # receipts landed in the live link over this window give the lane's pace
PIN_FIELDS = ("workload", "manifest", "bundle", "worker")  # an attempt's context: what may credit what
PIN_CHANGES = (("manifest", "new pin"), ("bundle", "new bundle"), ("worker", "new worker"))
_link_cache = {}  # request id -> (signature, facts) for finished requests
_link_lock = threading.Lock()


def run_status(item):
    """The status the run view shows. A build-change stop recorded as "failed" before the "interrupted" label
    existed (spool.stop_status, 2026-12-21) shows as interrupted, as the controller records it today."""
    if legacy_failed(item):
        return spool.INTERRUPTED
    return shown_status(item)


def legacy_failed(item):
    return item.get("status") == "failed" and item.get("failure") in spool.BUILD_STOPS


def dir_key(path):
    """The modification time (ns) of a directory that is not a symlink, else None."""
    try:
        info = path.lstat()
    except OSError:
        return None
    return info.st_mtime_ns if stat.S_ISDIR(info.st_mode) else None


def attempt_roots(item):
    count = item.get("attempts")
    if type(count) is not int or not 0 < count <= 3:
        return []
    return [spool.POOL / "jobs" / f'{item["id"]}-{n}' for n in range(1, count + 1)]


def folder_facts(root):
    """(the attempt's pin, or None when its context cannot be read; the task keys its accepted/ holds)."""
    if root.is_symlink():
        return None, set()
    key = None
    try:
        context = read(root / "context")
        if isinstance(context, dict):
            key = tuple(str(context.get(field)) for field in PIN_FIELDS)
    except (OSError, ValueError):
        pass
    accepted = set()
    try:
        with os.scandir(root / "accepted") as entries:
            for entry in entries:
                if entry.name.endswith(".zip") and entry.is_file(follow_symlinks=False):
                    accepted.add(entry.name[:-4])
    except OSError:
        pass
    return key, accepted


def build_link(item):
    """What the run view needs from one request record. Never raises: an unreadable part is marked."""
    error = None
    try:
        shown = describe(item)[0]
    except Exception as exc:  # noqa: BLE001  one bad request leaves its row, never the page
        shown, error = {}, type(exc).__name__
    general = item.get("runner") == "general"
    folders = [folder_facts(root) for root in attempt_roots(item)] if general else []
    key = folders[-1][0] if folders else None
    accepted = set()
    for pin, tasks in folders:
        if pin == key:
            accepted |= tasks
    try:
        lane = shown.get("lane") or shown_lane(item)
    except Exception:  # noqa: BLE001
        lane = spool.ARM64
    started = shown.get("started", number(item.get("started"), 4102444800))
    ended = shown.get("finished", number(item.get("finished"), 4102444800))
    roots = attempt_roots(item)
    failure = item.get("failure")
    if failure is None and type(item.get("failed_tasks")) is int and item["failed_tasks"] > 0:
        failure = "completed with %d failed task%s" % (item["failed_tasks"], "" if item["failed_tasks"] == 1 else "s")
    return dict(
        id=item["id"], workload=str(item.get("workload"))[:80], general=general, soak=bool(item.get("soak")),
        synthetic=item.get("workload") == spool.SYNTHETIC, requeued_from=item.get("requeued_from"),
        created=item.get("created"), soak_pass=item.get("soak_pass") if type(item.get("soak_pass")) is int else None,
        yielded=yielded_soak(item) if "status" in item else False, raw_status=item.get("status"),
        lane=lane, issue=shown.get("issue"), title=shown.get("title") or str(item.get("workload"))[:80],
        unit=shown.get("declared_unit") or shown.get("unit"), total=shown.get("total") or 0,
        completed=shown.get("completed") or 0, status=run_status(item) if error is None or "status" in item
        else "unreadable", failure=failure[:80] if isinstance(failure, str) else None,
        started=started, ended=ended, key=key, accepted=frozenset(accepted), error=error,
        manifest=item.get("manifest"),
        paused_at=number(item.get("paused_at"), 4102444800), paused_for=item.get("paused_for"),
        root=roots[-1] if roots else None)


def link_facts(item):
    """build_link, kept for a finished request until its record or an accepted/ folder changes. A
    finished x86 request can still take receipts its draining units land, so accepted/ is in the key."""
    if item.get("status") not in spool.DONE:
        return build_link(item)
    signature = (stat_key(spool.path(item["id"]) / "job"),
                 tuple(dir_key(root / "accepted") for root in attempt_roots(item)))
    known = _link_cache.get(item["id"])
    if known is not None and known[0] == signature:
        return known[1]
    facts = build_link(item)
    _link_cache[item["id"]] = (signature, facts)
    return facts


def unreadable_link(identifier, error):
    return dict(id=identifier, workload=None, general=False, soak=False, synthetic=False, requeued_from=None,
                created=None, soak_pass=None, yielded=False, raw_status=None, lane=spool.ARM64, issue=None,
                title="Unreadable request record", unit=None, total=0, completed=0, status="unreadable",
                failure=None, started=None, ended=None, key=None, accepted=frozenset(), error=error, root=None,
                manifest=None)


def pin_change(before, after):
    """", new pin" / ", new bundle" / ", new worker" when a link runs under another pin than the one before."""
    if before is None or after is None or before == after:
        return ""
    fields = dict(zip(PIN_FIELDS, zip(before, after)))
    for field, text in PIN_CHANGES:
        old, new = fields[field]
        if old != new:
            return ", " + text
    return ", new pin"


def group_runs(links):
    """Logical runs from link facts in request order (oldest first).

    A primary joins the run its requeued_from names (a requeue always joins). Else a general primary joins
    the open run of its workload: one that has not completed, whatever stopped it, an operator stop
    included (Alex, 2026-12-21). A completed link closes its run. Every soak pass is a run of its own; the
    synthetic controls fold into one row."""
    runs, by_link, open_run, control = [], {}, {}, None
    for link in links:
        if link["soak"]:
            runs.append(dict(kind="soak", links=[dict(link, how="soak pass")]))
            continue
        if link["synthetic"]:
            if control is None:
                control = dict(kind="control", links=[])
                runs.append(control)
            control["links"].append(dict(link, how="control"))
            continue
        run, how = None, "submitted"
        if link["requeued_from"] in by_link:
            run, how = by_link[link["requeued_from"]], "requeued"
        elif link["general"] and link["workload"] in open_run:
            run, how = open_run[link["workload"]], "resubmitted"
        if run is None:
            run = dict(kind="primary", links=[])
            runs.append(run)
        if run["links"]:
            how += pin_change(run["links"][-1]["key"], link["key"])
        run["links"].append(dict(link, how=how))
        by_link[link["id"]] = run
        if link["general"]:
            if link["raw_status"] == "completed":
                if open_run.get(link["workload"]) is run:
                    del open_run[link["workload"]]
            else:
                open_run[link["workload"]] = run
    return runs


def run_row(run):
    """The public shape of one run. Union, never sum: a receipt carried from link to link counts once,
    and only links under the last link's pin count toward the run, since only they can credit it."""
    links, last = run["links"], run["links"][-1]
    shown, seen = [], {}
    for n, link in enumerate(links, 1):
        if link["general"]:
            before = seen.get(link["key"], frozenset())
            held = before | link["accepted"]
            seen[link["key"]] = held
            added, holds = len(held) - len(before), len(held)
        else:
            added = holds = link["completed"]
        shown.append(dict(n=n, how=link["how"], status=link["status"],
                          failure=None if link["status"] in ("running", "queued") or (
                              link["status"] == "completed" and not str(link["failure"]).startswith("completed with"))
                          else link["failure"],
                          started=link["started"], ended=None if link["status"] in ("running", "queued")
                          else link["ended"], added=added, held=holds, pin_reset=bool(pin_change(
                              links[n - 2]["key"], link["key"])) if n > 1 else False,
                          error=link["error"]))
    status = last["status"]
    if last["general"]:
        # A requeued link that has not started has no pin yet: it takes over what the link before it held.
        waiting = (status == "queued" and last["key"] is None and last["how"].startswith("requeued")
                   and len(links) > 1 and links[-2]["manifest"] == last["manifest"])
        cumulative = last["total"] if status == "completed" else len(
            seen.get(links[-2]["key"] if waiting else last["key"], ()))
    else:
        cumulative = last["completed"]
    started = next((link["started"] for link in links if link["started"] is not None), None)
    row = dict(key=hashlib.sha256(links[0]["id"].encode()).hexdigest()[:12], kind=run["kind"],
               lane=last["lane"], issue=last["issue"], title=last["title"], workload=last["workload"],
               unit=last["unit"], status=status, started=started,
               finished=None if status in ("running", "queued") else last["ended"],
               link_started=last["started"], total=last["total"], cumulative=cumulative,
               current_completed=last["completed"],
               restarts=sum(link["how"].startswith("requeued") for link in links[1:]),
               resubmits=sum(link["how"].startswith("resubmitted") for link in links[1:]),
               failed_attempts=sum(link["status"] == "failed" for link in links[:-1]),
               pin_reset=any(item["pin_reset"] for item in shown),
               links_total=len(shown), links=shown[-RUN_LINKS:])
    if run["kind"] == "soak":
        row["soak_pass"] = last["soak_pass"]
        row["yielded"] = last["yielded"]
    if run["kind"] == "control":
        tally = Counter(link["status"] for link in links)
        row["controls"] = dict(count=len(links), completed=tally["completed"], failed=tally["failed"],
                               interrupted=tally["interrupted"])
    return row


def safe_row(run):
    try:
        return run_row(run)
    except Exception as exc:  # noqa: BLE001  a bad run leaves its row, never the page
        first = run["links"][0]
        return dict(key=hashlib.sha256(str(first.get("id")).encode()).hexdigest()[:12], kind=run["kind"],
                    lane=first.get("lane"), issue=None, title=first.get("title"), workload=first.get("workload"),
                    unit=None, status="unreadable", started=None, finished=None, link_started=None, total=0,
                    cumulative=0, current_completed=0, restarts=0, resubmits=0, failed_attempts=0,
                    pin_reset=False, links_total=0, links=[], error=type(exc).__name__)


def run_order(row):
    rank = {"running": 0, "queued": 1}.get(row["status"], 2)
    return rank, -(row["finished"] or row["link_started"] or row["started"] or 0)


def pass_strip(passes):
    """{passes: [{n, status, started, ended, failure}], passes_total}, oldest first, newest SOAK_PASSES kept."""
    out = []
    for item in sorted(passes, key=lambda p: (p.get("created") or 0, p["id"])):
        status = run_status(item)
        ended = number(item.get("finished"), 4102444800)
        if ended is None and item.get("status") in spool.DONE:
            ended = last_changed(item)
        failure = item.get("failure")
        out.append(dict(n=item.get("soak_pass") if type(item.get("soak_pass")) is int else None, status=status,
                        started=number(item.get("started"), 4102444800), ended=ended,
                        failure=failure[:80] if isinstance(failure, str) and status != "completed" else None))
    return dict(passes=out[-SOAK_PASSES:], passes_total=len(out))


def empty_reason(rows, problem):
    """Why a lane's soak queue has nothing to run, or None when an entry is eligible."""
    if problem:
        return problem
    if not rows:
        return "No soak is nominated for this lane in soaks.json."
    if any(row["position"] is not None for row in rows):
        return None
    states = list(dict.fromkeys(str(row["state"]) for row in rows))
    return "No entry is eligible: " + "; ".join(states)


RATE_MIN_S = 600  # an attempt younger than this has no rate yet


def paused_seconds(link, records, now):
    """Seconds of the current attempt that a soak pass spent paused for primary work.

    The ledger keeps only the start of the latest pause (paused_at) and no total, so this is worked out
    from the primaries' own run times. The Pi lane pauses its soaks for every primary that runs, so all of
    them count. The x86 lane normally runs a soak beside its primary, so only the primary that last paused
    the pass counts. A pass with no paused_at was never paused."""
    start = link.get("started")
    if not link.get("soak") or link.get("paused_at") is None or start is None:
        return 0
    spans = []
    for item in records:
        if item.get("soak"):
            continue
        if link["lane"] == spool.ARM64:
            if shown_lane(item) != spool.ARM64:
                continue
            begin = number(item.get("started"), 4102444800)
        elif item.get("id") == link.get("paused_for"):
            begin = link["paused_at"]
        else:
            continue
        if begin is None:
            continue
        end = number(item.get("finished"), 4102444800)
        if end is None:
            end = now if item.get("status") == "running" else last_changed(item) or begin
        spans.append((max(begin, start), min(end, now)))
    total, reached = 0, start
    for begin, end in sorted(spans):
        if end > max(begin, reached):
            total += end - max(begin, reached)
            reached = end
    return total


def landed_receipts(link, now):
    """Receipts the current attempt's own waves landed in the last PACE_WINDOW_S, from the accepted files'
    times, or None when they cannot be read. Carried receipts are left out: they landed earlier."""
    root = link.get("root")
    if root is None or root.is_symlink():
        return None
    carried = set()
    try:
        carried = set(read(root / "carried")["tasks"])
    except (OSError, ValueError, KeyError, TypeError):
        pass
    since = max(now - PACE_WINDOW_S, int(link.get("started") or 0) - 1)
    landed = 0
    try:
        with os.scandir(root / "accepted") as entries:
            for entry in entries:
                name, _, suffix = entry.name.rpartition(".")
                # General and replay receipts are ZIPs; matrix receipts are numbered JSON files.
                if ((suffix == "zip" or (suffix == "json" and name.isdecimal())) and name not in carried
                        and entry.is_file(follow_symlinks=False)
                        and entry.stat(follow_symlinks=False).st_mtime > since):
                    landed += 1
    except OSError:
        return None
    return landed


def rate(link, records, now):
    """(receipts, divisor seconds, per hour) of a running attempt; per hour None while it cannot be judged.

    The divisor is the time the attempt has run since its latest start, less pauses, up to PACE_WINDOW_S.
    None under RATE_MIN_S, or under the whole window with nothing checked."""
    landed = landed_receipts(link, now)
    started = link.get("started")
    if landed is None or started is None:
        return landed, None, None
    ran = max(0, now - started - paused_seconds(link, records, now))
    divisor = min(ran, PACE_WINDOW_S)
    if ran < RATE_MIN_S or (ran < PACE_WINDOW_S and not landed):
        return landed, divisor, None
    return landed, divisor, landed * 3600 / divisor


def pace(link, now, records=()):
    """The LAN page's lane pace, from the live link's own receipts (see rate)."""
    landed, divisor, per_hour = rate(link, records, now)
    if landed is None:
        return None
    remaining = max(0, (link["total"] or 0) - (link["completed"] or 0))
    return dict(window_s=int(divisor) if divisor else PACE_WINDOW_S, receipts=landed, per_hour=per_hour,
                eta_s=int(remaining * 3600 / per_hour) if per_hour and remaining else None)


def compact(row):
    return None if row is None else {key: value for key, value in row.items() if key != "links"}


def lane_views(pairs, soak, now, records=()):
    """Per lane: the running primaries in the order they run (`primary` is the first of them), the running and
    the yielded soak pass, what runs next, the pace of the live link, and why the soak queue is empty. pairs
    are (row, last link facts). The Pi lane holds boards for its first primary only; a later running one
    there is `waiting`."""
    queues = {lane["lane"]: lane for lane in soak.get("lanes", [])}
    out = {}
    for lane in spool.LANES:
        mine = [(row, link) for row, link in pairs if row["lane"] == lane]
        def turn(pair):     # the scheduler's order: priority, then FIFO
            return pair[0].get("priority", priorities.DEFAULT), str(pair[1]["id"])
        running = sorted(((r, l) for r, l in mine if r["kind"] != "soak" and r["status"] == "running"), key=turn)
        primary = running[0] if running else None
        live = next(((r, l) for r, l in mine if r["kind"] == "soak" and l["raw_status"] == "running"
                     and not l["yielded"]), None)
        paused = next(((r, l) for r, l in mine if r["kind"] == "soak" and l["yielded"]), None)
        waiting = sorted(((r, l) for r, l in mine if r["kind"] != "soak" and r["status"] == "queued"), key=turn)
        queue = queues.get(lane, {})
        upcoming = None
        if waiting:
            upcoming = dict(kind="primary", title=waiting[0][0]["title"], issue=waiting[0][0]["issue"])
        else:
            row = next((r for r in queue.get("rows", []) if r["position"] == "next"), None)
            if row is not None:
                upcoming = dict(kind="soak", title=row["workload"], issue=row.get("issue"), priority=row["priority"])
        focus = primary or live
        primaries = [dict(compact(r), pace=pace(l, now, records), waiting=lane == spool.ARM64 and place > 0)
                     for place, (r, l) in enumerate(running)]
        out[lane] = dict(primary=compact(primary and primary[0]), primaries=primaries, soak=compact(live and live[0]),
                         paused_soak=compact(paused and paused[0]), next=upcoming,
                         pace=pace(focus[1], now, records) if focus else None,
                         empty_reason=queue.get("empty_reason"))
    return out


def runs_snapshot():
    """The /api/runs body. Local files only: no subprocess, no network, no write."""
    now = time.time()
    records = []
    for identifier in spool.ids():
        try:
            records.append(spool.get(identifier))
        except Exception as exc:  # noqa: BLE001
            records.append(dict(id=identifier, unreadable=type(exc).__name__))
    with _link_lock:
        links = []
        for item in records:
            if item.get("unreadable"):
                links.append(unreadable_link(item["id"], item["unreadable"]))
                continue
            try:
                links.append(link_facts(item))
            except Exception as exc:  # noqa: BLE001
                links.append(unreadable_link(item["id"], type(exc).__name__))
        present = {item["id"] for item in records}
        for gone in [key for key in _link_cache if key not in present]:
            del _link_cache[gone]
    jobs = [item for item in records if not item.get("unreadable")]
    soak = soak_queue(jobs, detail=True)
    pairs = [(safe_row(run), run["links"][-1]) for run in group_runs(links)]
    counts = {kind: dict.fromkeys(("running", "queued", "completed", "failed", "interrupted"), 0)
              for kind in ("primary", "soak", "control")}
    for row, _ in pairs:
        tally = counts[row["kind"]]
        tally[row["status"]] = tally.get(row["status"], 0) + 1
    by_id = {item["id"]: item for item in jobs}
    for row, link in pairs:     # before lane_views, which copies the rows
        doing = activity(by_id[link["id"]]) if row["status"] == "running" and link["id"] in by_id else None
        if doing:
            row["activity"] = doing
    table = priorities.table(spool.POOL)
    for row, link in pairs:     # what the priority control shows: an open general primary's value in force
        if row["kind"] == "primary" and link["general"] and row["status"] in ("running", "queued"):
            row["priority"] = table.get(row["workload"], priorities.DEFAULT)
    ordered = sorted(pairs, key=lambda pair: run_order(pair[0]))
    return dict(version=1, generated_at=int(now), stale=False,
                runs=[row for row, _ in ordered[:RUN_ROWS]], runs_total=len(ordered),
                run_counts=counts, legacy_failed=sum(legacy_failed(item) for item in jobs),
                requests=len(records), lanes=lane_views(pairs, soak, now, jobs), soak_queue=soak)


# The Dispatch tab (/api/dispatch). It is served on its own endpoint, never inside /api/status, so the
# public feed exporter, which reads only /api/status, cannot carry it. The Sindri pool status is one JSON
# file that greybeard-dispatch writes (`pool.py snapshot`); no greybeard-dispatch module is imported.
SINDRI_STATUS = Path.home() / ".local" / "state" / "sindri" / "status.json"
SINDRI_SCHEMA = 1
SINDRI_MAX_BYTES = 64 * 1024  # a larger file is refused, not truncated
SINDRI_STALE_S = 120  # a status file older than this is flagged stale
SINDRI_ROWS = 200  # hosts, jobs and tickets shown, each
SINDRI_KEYS = 16  # checks, providers and caps per host
SINDRI_FINISHED = 20  # finished jobs shown, newest first
SINDRI_STATES = ("pr", "ready", "merged", "closed", "no-changes", "unfinished")  # any other state reads as unknown
# The only address the Dispatch tab links: one GitHub pull request. app.js checks the same pattern again.
PR_URL = re.compile(r"https://github\.com/[A-Za-z0-9][A-Za-z0-9-]{0,38}/(?!\.{1,2}/)[A-Za-z0-9._-]{1,100}"
                    r"/pull/[1-9][0-9]{0,9}")
SINDRI_WHERE = ("pool", "saga")  # where a job runs; any other value reads as unknown
HANG_PR_S = 24 * 3600  # a pull request, or a branch ready to merge, open this long hangs
HANG_WAIT_S = 15 * 60  # a session that has waited this long for an answer hangs
HANG_BOOKING_S = 15 * 60  # a younger booking may belong to a job the status file does not list yet
HANG_UNFINISHED_S = 24 * 3600  # a job whose work did not land, and that is not closed, hangs this long
HANG_ORDER = ("stuck", "unfinished", "waiting", "pr", "ready", "booking")
SAFE_TEXT = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}")  # names only: no spaces, "@", ":" or "/"


def safe_text(value):
    """A name from the status file, or None. Prose, addresses and e-mail-like values are dropped."""
    if not isinstance(value, str) or not SAFE_TEXT.fullmatch(value):
        return None
    try:
        ipaddress.ip_address(value)
    except ValueError:
        return value
    return None


def whole(value, high=2**31):
    return value if type(value) is int and 0 <= value <= high else None


def flag(value):
    return value if type(value) is bool else None


def iso_time(value):
    """Seconds since the epoch of an ISO 8601 time with a zone, or None."""
    if not isinstance(value, str) or len(value) > 40:
        return None
    try:
        moment = datetime.datetime.fromisoformat(value)
    except ValueError:
        return None
    if moment.tzinfo is None:
        return None
    return number(moment.timestamp(), 4102444800, 1)


def bounded_rows(value, limit=SINDRI_ROWS):
    """(the dict rows of a list, up to limit; how many were dropped as malformed or over the limit)."""
    if not isinstance(value, list):
        return [], 0
    kept = [row for row in value if isinstance(row, dict)]
    return kept[:limit], len(value) - len(kept[:limit])


def later(age, offset):
    """An age the file recorded at `generated`, carried forward to now."""
    return None if age is None or offset is None else age + offset


def sindri_host(row, offset):
    checks = row.get("checks") if isinstance(row.get("checks"), dict) else {}
    failing = []
    for name, value in list(checks.items())[:SINDRI_KEYS]:
        if safe_text(name) and value != "ok":
            failing.append(name + (": " + value if safe_text(value) else ""))
    providers = row.get("providers") if isinstance(row.get("providers"), dict) else {}
    shown = [dict(name=name, present=flag(info.get("present")), logged_in=flag(info.get("logged_in")))
             for name, info in list(providers.items())[:SINDRI_KEYS]
             if safe_text(name) and isinstance(info, dict)]
    caps = row.get("caps") if isinstance(row.get("caps"), list) else []
    return dict(name=safe_text(row.get("name")), enabled=flag(row.get("enabled")),
                eligible=flag(row.get("eligible")), held=flag(row.get("held")),
                cluster_record=safe_text(row.get("cluster_record")),
                probe_age_s=later(whole(row.get("probe_age_s")), offset),
                failing=failing, providers=shown,
                caps=[cap for cap in caps[:SINDRI_KEYS] if safe_text(cap)])


def sindri_job(row, now, ended):
    """One live row. where, repo, keep and waiting_since are null in a file that does not carry them. ended:
    the job has an outcome, and its row is still there because its booking is."""
    started, waiting = iso_time(row.get("started")), iso_time(row.get("waiting_since"))
    where = row.get("where")
    return dict(id=safe_text(row.get("id")), name=safe_text(row.get("name")), host=safe_text(row.get("host")),
                provider=safe_text(row.get("provider")), mode=safe_text(row.get("mode")),
                owner=safe_text(row.get("owner")), booking=safe_text(row.get("booking")),
                where=where if where in SINDRI_WHERE else None, repo=safe_text(row.get("repo")),
                keep=flag(row.get("keep")), waiting_since=None if waiting is None else int(waiting),
                ended=(row.get("name"), row.get("host")) in ended,
                started=None if started is None else int(started),
                age_s=None if started is None else max(0, int(now - started)))


def sindri_finished(rows, now):
    """(every valid finished job, newest first; how many were skipped).

    name, host, finished and problem are required. repo, state and url may be null, and a value that fails
    its check reads as null. closed is false unless the file says true. owner and provider are not shown, so they never leave the file.
    """
    if not isinstance(rows, list):
        return [], 0
    kept = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        name, host, finished = safe_text(row.get("name")), safe_text(row.get("host")), iso_time(row.get("finished"))
        problem = flag(row.get("problem"))
        if None in (name, host, finished, problem):
            continue
        state, url = row.get("state"), row.get("url")
        kept.append(dict(name=name, host=host, repo=safe_text(row.get("repo")), finished=int(finished),
                         age_s=max(0, int(now - finished)), state=state if state in SINDRI_STATES else None,
                         url=url if isinstance(url, str) and PR_URL.fullmatch(url) else None, problem=problem,
                         closed=flag(row.get("closed")) is True))
    kept.sort(key=lambda job: job["finished"], reverse=True)
    return kept, len(rows) - len(kept)


def sindri_queue(queue, offset):
    if not isinstance(queue, dict):
        return None, 0
    tickets, dropped = bounded_rows(queue.get("tickets"))
    runner = queue.get("runner")
    return dict(host=safe_text(queue.get("host")), runner=runner if runner in ("up", "down") else None,
                heartbeat_age_s=later(whole(queue.get("heartbeat_age_s")), offset),
                waiting=whole(queue.get("waiting")),
                tickets=[dict(ticket=safe_text(t.get("ticket")), name=safe_text(t.get("name")),
                              state=safe_text(t.get("state")), age_s=later(whole(t.get("age_s")), offset))
                         for t in tickets]), dropped


def read_sindri(path):
    """The parsed status file, or raise LookupError(reason). Never follows a symlink, never blocks on a FIFO."""
    try:
        handle = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except FileNotFoundError:
        raise LookupError("status file missing") from None
    except OSError as error:
        raise LookupError("status file unreadable (%s)" % type(error).__name__) from None
    try:
        info = os.fstat(handle)
    except OSError:
        os.close(handle)
        raise
    if not stat.S_ISREG(info.st_mode):
        os.close(handle)
        raise LookupError("status file is not a regular file")
    with os.fdopen(handle, "rb") as stream:
        if info.st_size > SINDRI_MAX_BYTES:
            raise LookupError("status file over 64 KiB, refused")
        data = stream.read(SINDRI_MAX_BYTES + 1)
    if len(data) > SINDRI_MAX_BYTES:
        raise LookupError("status file over 64 KiB, refused")
    try:
        doc = json.loads(data)
    except (ValueError, RecursionError):
        raise LookupError("status file is not valid JSON") from None
    if not isinstance(doc, dict):
        raise LookupError("status file is not a JSON object")
    schema = doc.get("schema")
    if type(schema) is not int:
        raise LookupError("status file has no schema number")
    if schema != SINDRI_SCHEMA:
        raise LookupError("schema %d not supported (expects %d)" % (schema, SINDRI_SCHEMA))
    return doc


def sindri_status(now, path=None):
    """The Sindri pool, read from greybeard-dispatch's status file. Read-only; never raises.

    Only named fields leave: names, flags, counts and ages. Any value that is not a plain name
    (prose, an address, an e-mail) is shown as unknown. Ages the file recorded are carried forward by
    the file's own age, so they read as of now.
    """
    out = dict(available=False, reason=None, generated=None, age_s=None, stale=True,
               stale_after_s=SINDRI_STALE_S, truncated=None, dropped=0, hosts=[], jobs=[], queue=None,
               finished=[], finished_total=0, unsettled=[], jobs_known=False)
    try:
        doc = read_sindri(SINDRI_STATUS if path is None else path)
        generated = iso_time(doc.get("generated"))
        if generated is None:
            raise LookupError("status file has no valid generated time")
        offset = max(0, int(now - generated))
        hosts, lost_hosts = bounded_rows(doc.get("hosts"))
        jobs, lost_jobs = bounded_rows(doc.get("jobs"))
        queue, lost_tickets = sindri_queue(doc.get("queue"), offset)
        finished, lost_finished = sindri_finished(doc.get("finished"), now)
        ended = {(job["name"], job["host"]) for job in finished}
        notes = doc.get("notes") if isinstance(doc.get("notes"), list) else []
        out.update(available=True, generated=int(generated), age_s=offset,
                   stale=offset > SINDRI_STALE_S or generated > now + 30,
                   truncated=flag(doc.get("truncated")), dropped=lost_hosts + lost_jobs + lost_tickets + lost_finished,
                   finished=finished[:SINDRI_FINISHED], finished_total=len(finished),
                   # Read by hanging() and not served: over all the finished jobs, not only those shown.
                   unsettled=[job for job in finished if job["problem"] or (
                       job["state"] in ("pr", "ready") and job["age_s"] >= HANG_PR_S) or (
                       job["state"] == "unfinished" and not job["closed"] and job["age_s"] < HANG_UNFINISHED_S)],
                   jobs_known=isinstance(doc.get("jobs"), list) and not lost_jobs and doc.get("truncated") is False
                   and not any(str(note).startswith("ledger") for note in notes),
                   hosts=[sindri_host(row, offset) for row in hosts],
                   jobs=[sindri_job(row, now, ended) for row in jobs], queue=queue)
    except LookupError as error:
        out["reason"] = str(error)
    except Exception as error:  # noqa: BLE001  a bad file never fails the page
        out.update(available=False, reason="status file unreadable (%s)" % type(error).__name__,
                   hosts=[], jobs=[], queue=None, finished=[], finished_total=0, unsettled=[], jobs_known=False)
    return out


def hanging(sindri, bookings, now):
    """What waits for a person, worst first and then oldest first, each job once:

    stuck: the pool reports a problem with it. unfinished: it ended without landing its work, less than
    HANG_UNFINISHED_S ago, and is not closed (clone gone, booking released, no branch left); a job that never
    started ends this way too. waiting: a session that has waited HANG_WAIT_S for an answer
    (the file's waiting_since). pr, ready: a pull request, or a branch ready to merge, HANG_PR_S old.
    booking: x86 memory booked HANG_BOOKING_S ago that no listed job names, by its id or its owner. Agents may
    also book by hand, so it says only that no listed job matches. It is judged only against a fresh file
    whose job list is whole: a missing ledger must not make every booking look abandoned.
    """
    rows = []
    def add(kind, since, **more):
        rows.append(dict(dict(kind=kind, name=None, host=None, repo=None, url=None, booking=None, mib=None),
                         since=int(since), age_s=max(0, int(now - since)), **more))
    if not sindri["available"]:
        return rows
    for job in sindri["unsettled"]:
        add("stuck" if job["problem"] else job["state"], job["finished"],
            **{key: job[key] for key in ("name", "host", "repo", "url")})
    for job in sindri["jobs"]:
        if job["waiting_since"] is not None and now - job["waiting_since"] >= HANG_WAIT_S:
            add("waiting", job["waiting_since"], **{key: job[key] for key in ("name", "host", "repo")})
    if sindri["jobs_known"] and not sindri["stale"] and bookings["available"]:
        known = {job[key] for job in sindri["jobs"] for key in ("booking", "name")}
        for rec in bookings["bookings"]:
            if rec["id"] not in known and rec["owner"] not in known and now - rec["created"] >= HANG_BOOKING_S:
                add("booking", rec["created"], name=rec["owner"], host=rec["host"], booking=rec["id"], mib=rec["mib"])
    rows.sort(key=lambda row: (HANG_ORDER.index(row["kind"]), row["since"]))
    seen, out = set(), []
    for row in rows:
        key = (row["booking"] or row["name"], row["host"])
        if key not in seen:
            seen.add(key)
            out.append(row)
    return out


def dispatch_bookings(now):
    """x86 agent bookings from x86_book (listing and summary), beside the MiB the cluster's live waves have
    declared on each host (x86_book.reservations, the figure the x86 group shows as "Memory in use by
    cluster tasks"). Admission is not recomputed here. Never raises."""
    try:
        import x86_book
        listing = x86_book.listing(now)
        try:
            import x86_hosts
            names = [rec["name"] for rec in x86_hosts.records()]
        except Exception:  # noqa: BLE001  an unsafe host record still leaves the bookings
            names = []
        summary = listing["hosts"]
        hosts = []
        for name in sorted(set(names) | set(summary)):
            info = summary.get(name, {})
            try:
                tasks = whole(x86_book.reservations(name), 2**40)
            except Exception:  # noqa: BLE001
                tasks = None
            hosts.append(dict(name=name, booked_mib=info.get("booked_mib", 0), bookings=info.get("count", 0),
                              owners=list(info.get("owners", [])), tasks_mib=tasks))
        bookings = [dict(id=rec["id"], host=rec["host"], mib=rec["mib"], owner=rec["owner"],
                         created=int(rec["created"]), expires=int(rec["expires"]),
                         remaining_s=max(0, rec["remaining"]))
                    for rec in listing["bookings"][:SINDRI_ROWS]]
        return dict(available=True, reason=None, hosts=hosts, bookings=bookings,
                    unreadable=len(listing["unreadable"]), max_seconds=listing["max_seconds"])
    except Exception as error:  # noqa: BLE001
        return dict(available=False, reason=type(error).__name__ + ": bookings unreadable", hosts=[],
                    bookings=[], unreadable=0, max_seconds=None)


def dispatch():
    """The Dispatch tab's body. Local files only: no subprocess, no network, no write."""
    now = time.time()
    sindri, bookings = sindri_status(now), dispatch_bookings(now)
    try:
        waiting = hanging(sindri, bookings, now)
    except Exception:  # noqa: BLE001  the page says it is unavailable; the rest of the tab stays
        waiting = None
    for key in ("unsettled", "jobs_known"):
        sindri.pop(key, None)
    return dict(version=1, generated_at=int(now), stale=False, sindri=sindri, bookings=bookings, hanging=waiting)


# Intake watch (/api/intake). The pending submissions and failed requests that provision/intake.py records,
# for the "Needs a look" strip. Its own endpoint, never inside /api/status, so the public feed cannot carry
# it. One local file is read; the watcher, not the viewer, talks to GitHub.
INTAKE_STATE = intake.STATE
INTAKE_MAX_BYTES = 1 << 20  # a larger file is refused, not truncated
INTAKE_STALE_S = 1800       # six missed polls
INTAKE_ROWS = 50


def stamp(text):
    """"2026-12-22 09:03Z" from the watcher's ISO time, or the raw text when it does not parse."""
    seconds = intake.epoch(text)
    return time.strftime("%Y-%m-%d %H:%MZ", time.gmtime(seconds)) if seconds is not None else "an unknown time"


def intake_line(entry, comments=0):
    """One strip row for a pending item: what it is, who, when, and the command that clears it. comments
    counts the pending comments the row stands for."""
    number, title = entry.get("number"), intake.clean(entry.get("title"))
    notes = ["by " + intake.clean(entry["author"], 40)] if entry.get("author") else []
    kind = entry.get("kind")
    if kind == "pr":
        if entry.get("head_sha"):
            notes.append("head " + intake.clean(entry["head_sha"], 40)[:12])
        what = "%s pull request #%s touching workloads/: %s" % ("Updated" if entry.get("updated") else "New",
                                                               number, title)
    elif kind == "issue":
        what = "New issue #%s: %s" % (number, title)
    elif comments > 1:
        what, notes = "%d new comments on #%s, %s" % (comments, number, title), []
    else:
        what = "New comment on #%s, %s" % (number, title)
    if kind != "comment" and comments:
        notes.append("%d new comment%s" % (comments, "" if comments == 1 else "s"))
    notes.append("first seen " + stamp(entry.get("first_seen")))
    return dict(level="queued", text="%s (%s)." % (what, ", ".join(notes)), url=intake.link(entry.get("url")),
                command="./fleet intake done %s" % number)


def intake_rows(pending):
    """One row per pull request or issue, in the order first seen: `intake done N` clears all of its items."""
    threads = {}
    for entry in pending:
        threads.setdefault(entry.get("number"), []).append(entry)
    rows = []
    for entries in threads.values():
        comments = [entry for entry in entries if entry.get("kind") == "comment"]
        others = [entry for entry in entries if entry.get("kind") != "comment"]
        rows.append(intake_line((others or comments)[0], len(comments)))
    return rows


def intake_view(now=None):
    """The /api/intake body. One local file only: no subprocess, no network, no write."""
    now = time.time() if now is None else now
    body = dict(version=1, generated_at=int(now), stale=False, available=False, reason=None, last_poll=None,
                last_ok=None, pending=0, failures=0, items=[])
    items = body["items"]
    try:
        if INTAKE_STATE.stat().st_size > INTAKE_MAX_BYTES:
            raise ValueError("state file over %d bytes" % INTAKE_MAX_BYTES)
        state = intake.load(INTAKE_STATE)
    except Exception as error:  # noqa: BLE001  the page never fails on this file
        body["reason"] = "no state file yet" if isinstance(error, FileNotFoundError) else type(error).__name__
        items.append(dict(level="interrupted", url=None, command=None,
                          text="Intake watch has no readable state (%s). Check greybeard-intake.timer." % body["reason"]))
        return body
    body.update(available=True, last_poll=state.get("last_poll"), last_ok=state.get("last_ok"))
    failed = [f for f in state["failures"] if isinstance(f, dict) and f.get("status") == "new"]
    pending = [p for p in state["pending"] if isinstance(p, dict)]
    body.update(pending=len(pending), failures=len(failed))
    for entry in failed[:INTAKE_ROWS]:
        ident = entry.get("id") if intake.REQUEST.fullmatch(str(entry.get("id"))) else "unknown"
        items.append(dict(level="failed", url=None, command="./fleet intake done " + ident,
                          text="Request %s (%s) failed: %s (first seen %s)." % (
                              ident, intake.clean(entry.get("workload"), 80), intake.clean(entry.get("failure")),
                              stamp(entry.get("first_seen")))))
    rows = intake_rows(pending)
    items.extend(rows[:INTAKE_ROWS])
    hidden = max(0, len(failed) - INTAKE_ROWS) + max(0, len(rows) - INTAKE_ROWS)
    if hidden:
        items.append(dict(level="queued", url=None, command="./fleet intake list",
                          text="%d more intake items not shown." % hidden))
    last_poll, last_ok = intake.epoch(state.get("last_poll")), intake.epoch(state.get("last_ok"))
    if last_poll is None or now - last_poll > INTAKE_STALE_S:
        items.append(dict(level="interrupted", url=None, command=None,
                          text="Intake watch last ran %s. Check greybeard-intake.timer." % (
                              "never" if last_poll is None else "at " + stamp(state.get("last_poll")))))
    elif last_ok is None or now - last_ok > INTAKE_STALE_S:
        error = state.get("last_error") or {}
        items.append(dict(level="interrupted", url=None, command=None,
                          text="Intake watch has not reached GitHub since %s: %s." % (
                              stamp(state.get("last_ok")) if last_ok else "it started",
                              intake.clean(error.get("reason") or "no reason recorded", 200))))
    return body


RUNNING_LISTED = 3  # the running rows public feed version 6 can carry (public_feed.RUNNING)


def unlisted(ranked, current):
    """The running requests left out of recent[] when more run than version 6 can carry: with primaries side
    by side on x86 there can be many. Kept, in this order: the job shown, each lane's first primary, the
    next primaries by priority, then the soaks. ranked is by lane and then priority. The queue counts
    still count every one (public_feed clamps them for the export)."""
    live = [j for j in ranked if shown_status(j) == "running"]
    if len(live) <= RUNNING_LISTED:
        return set()
    heads = {}
    for j in live:
        if not j.get("soak"):
            heads.setdefault(shown_lane(j), j["id"])
    first = set(heads.values())
    keep = sorted(live, key=lambda j: (j is not current, j["id"] not in first, bool(j.get("soak"))))
    return {j["id"] for j in keep[RUNNING_LISTED:]}


def snapshot():
    queue = dict.fromkeys(("queued", "running", "completed", "failed", "interrupted"), 0)
    general = dict(queue)
    jobs = [spool.get(key) for key in spool.ids()]
    yielded = 0
    for item in jobs:
        shown = shown_status(item)
        queue[shown] += 1
        if yielded_soak(item):
            yielded += 1  # Counted as queued: only the primary holds the boards. The spool is unchanged.
        if item.get("runner") == "general":
            general[shown] += 1  # The public feed counts these but cannot show them.
    # A primary that preempts a soak runs while the paused soak is still "running".
    # One shown job: the arm64 lane's running primary first, then the x86 lane's first by priority. The other
    # running requests sit in recent[] and the counts.
    table = priorities.table(spool.POOL)
    def urgency(j):
        return priorities.effective(table, j)
    ranked = sorted(jobs, key=lambda j: (spool.LANES.index(shown_lane(j)), urgency(j)))
    current = next((j for j in ranked if j["status"] == "running" and not j.get("soak")), None)
    current = current or next((j for j in ranked if j["status"] == "running"), None)
    current = current or next(iter(sorted((j for j in jobs if j["status"] == "queued"), key=urgency)), None)
    current = current or (jobs[-1] if jobs else None)
    job, waves = describe(current, True) if current else (None, [])
    recent = []
    if current:
        recent.append({key: job[key] for key in ("lane", "issue", "title", "status", "started", "finished",
                                                  "completed", "total", "unit", "soak")})
        recent[0].update({key: job[key] for key in ("declared_unit", "soak_info", "failed_tasks", "activity",
                                                  "rechecking")
                          if key in job})
        crowded = unlisted(ranked, current)
        for item in reversed(jobs):
            if item is not current and item["id"] not in crowded:
                recent.append(describe(item)[0])
            if len(recent) == RECENT_ROWS:
                break
    generated = int(time.time())
    try:
        throughput = hourly_throughput(generated)
    except Exception:  # noqa: BLE001  the ledger never fails the page
        throughput = None
    result = dict(version=1, generated_at=generated, stale=False, fleet=fleet(),
                  queue=queue, general=general, yielded=yielded, job=job, waves=waves, recent=recent,
                  x86=x86_group(), throughput=throughput, soak_queue=soak_queue(jobs))
    try:        # The operator's hold on Pi dispatch (./fleet drain-pi). Local page only; the public feed drops it.
        result["pi_hold"] = dict(since=int((spool.POOL / "pi-hold").stat().st_mtime))
    except OSError:
        pass
    return result


def workloads_snapshot():
    """The /api/workloads body: the Workloads tab. Its rules are in viewer/workload_view.py. Served on its own
    endpoint, never inside /api/status, so the public feed cannot carry it."""
    import workload_view
    return workload_view.snapshot(sys.modules[__name__])


def feed7_snapshot():
    """The /api/feed7 body: the source of public feed version 7. Its rules are in viewer/feed7_view.py.
    Served on its own endpoint, so /api/status, which versions 1 to 6 read, is unchanged."""
    import feed7_view
    return feed7_view.snapshot(sys.modules[__name__])


def hosts_snapshot():
    """The /api/hosts body: usage and health of each x86 host (viewer/host_usage.py). Served on its own
    endpoint, never inside /api/status, so the public feed cannot carry it."""
    import host_usage
    return host_usage.snapshot(sys.modules[__name__])


def boards_snapshot():
    """The /api/boards body: every host's state, reason and day (viewer/board_health.py). Served on its own
    endpoint, never inside /api/status, so the public feed cannot carry it."""
    import board_health
    return board_health.snapshot(sys.modules[__name__])


BOARD_PATH = re.compile(r"/api/boards/([a-z0-9][a-z0-9-]{0,62})")


def board_series(name):
    """(code, body) of /api/boards/NAME: one host's last 24 h, read when its details are open."""
    try:
        import board_health
        found = board_health.series(sys.modules[__name__], name)
        return (404, b'{"error":true}') if found is None else (200, json.dumps(found, allow_nan=False).encode())
    except Exception:  # noqa: BLE001  as Cache: the reason stays off the page
        return 503, b'{"version":1,"stale":true}'


SLOW_BUILD_S = 5  # a snapshot build slower than this is logged


class Cache:
    """Reuse a coherent response between polls. Never publish errors or refresh a stale timestamp.

    `build` makes the body (default: the /api/status snapshot, looked up at each build); `label` names it in
    the slow-build line."""
    def __init__(self, build=None, label="snapshot"):
        self.lock = threading.Lock()
        self.until = 0
        self.good = None
        self.build = build
        self.label = label

    def status(self):
        with self.lock:
            if time.monotonic() >= self.until:
                started = time.monotonic()
                try:
                    data = (self.build or snapshot)()
                    body = json.dumps(data, allow_nan=False).encode()
                    self.good = data
                    self.response = (200, body)
                except Exception:
                    if self.good is None:
                        self.response = (503, b'{"version":1,"stale":true}')
                    else:
                        self.response = (200, json.dumps(dict(self.good, stale=True)).encode())
                took = time.monotonic() - started
                if took > SLOW_BUILD_S:
                    # One line per slow build, so a creeping snapshot shows before it outlasts the feed export's timeout.
                    print("cluster-viewer: slow %s build %.1fs (over %ds)" % (self.label, took, SLOW_BUILD_S),
                          file=sys.stderr, flush=True)
                self.until = time.monotonic() + 5
            return self.response


WRITE_BYTES = 512  # the largest priority change accepted


class Viewer(ThreadingHTTPServer):
    CACHES = ("cache", "dispatch", "runs", "workloads", "intake", "hosts_usage", "boards", "feed7")
    scheme = "http://"  # a page's Origin is this and its Host

    def __init__(self, port=8787, bind="127.0.0.1", names=()):
        self.cache = Cache()
        self.dispatch = Cache(dispatch, "dispatch")  # its own endpoint; never part of /api/status
        self.runs = Cache(runs_snapshot, "runs")  # its own endpoint; never part of /api/status
        self.workloads = Cache(workloads_snapshot, "workloads")  # its own endpoint; never part of /api/status
        self.intake = Cache(intake_view, "intake")  # its own endpoint; never part of /api/status
        self.hosts_usage = Cache(hosts_snapshot, "hosts")  # its own endpoint; never part of /api/status
        self.boards = Cache(boards_snapshot, "boards")  # its own endpoint; never part of /api/status
        self.feed7 = Cache(feed7_snapshot, "feed7")  # read by the version 7 exporter only
        super().__init__((bind, port), Handler)
        port = self.server_port
        self.hosts = {f"127.0.0.1:{port}", f"localhost:{port}", f"{bind}:{port}"}
        self.hosts.update(f"{name}:{port}" for name in names)

    def handle_error(self, request, client_address):
        pass  # Avoid logging client addresses and request data.


SIGNED_IN_ORIGIN = re.compile(r"https://([a-z0-9](?:[a-z0-9.-]*[a-z0-9])?(?::[0-9]{1,5})?)")


class SignedInViewer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    """The same page for nginx, on a Unix socket, behind the sign-in (README.md, Signed-in route).

    A request here needs the one Host of `origin`, and a change its exact Origin. None of the open page's
    names are answered here, and the open page never answers to this one. A Unix socket, not a port: the
    script served on this route can start jobs, and any local account could take a free port and serve its
    own. The directory is what keeps others out, so it must be this account's and writable by no one else.
    The answers are the open page's own (`local`), so nothing is read twice.
    """
    daemon_threads = True
    scheme = "https://"
    handle_error = Viewer.handle_error

    def __init__(self, path, origin, local):
        for name in Viewer.CACHES:
            setattr(self, name, getattr(local, name))
        self.hosts = {SIGNED_IN_ORIGIN.fullmatch(origin).group(1)}
        folder = os.lstat(os.path.dirname(path))
        if not stat.S_ISDIR(folder.st_mode) or folder.st_uid != os.geteuid() or folder.st_mode & 0o022:
            raise PermissionError("its directory must belong to this account, and only this account may write to it")
        try:
            old = os.lstat(path)
        except FileNotFoundError:
            pass
        else:
            if not stat.S_ISSOCK(old.st_mode) or old.st_uid != os.geteuid():
                raise FileExistsError("something else is at that path")
            os.unlink(path)
        # The mode is set at bind, so the socket is never open to others, not even briefly. The group comes
        # from the directory when it is setgid. Process-wide, so only before any server thread runs.
        umask = os.umask(0o117)
        try:
            super().__init__(path, Handler)
        finally:
            os.umask(umask)


def open_signed_in(path, origin, local):
    """The signed-in route's server, or None with the reason logged: the open page serves without it."""
    try:
        return SignedInViewer(path, origin, local)
    except OSError as error:
        print("cluster-viewer: signed-in socket not opened: %s" % error, file=sys.stderr, flush=True)
        return None


class Handler(BaseHTTPRequestHandler):
    timeout = 5

    def log_message(self, *args):
        pass

    def reply(self, code, body, mime="application/json"):
        self.send_response_only(code)
        self.send_header("Content-Type", mime if mime == "image/png" else mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Content-Security-Policy", "default-src 'self'; object-src 'none'; "
                         "frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def send_error(self, code, *args):
        self.reply(405 if code == 501 else code, b'{"error":true}')

    def error(self, code, why):
        self.reply(code, json.dumps(dict(error=why)).encode())

    def do_POST(self):
        """The one write: a priority. Every other path refuses POST. A page on another site cannot make it:
        the Origin must be this page's own, the Host one the server answers to, and the JSON content type
        makes a browser ask first (OPTIONS), which is refused."""
        if self.path != "/api/priority" or self.path != self.requestline.split()[1]:
            return self.send_error(405)
        length = self.headers.get_all("Content-Length", [])
        if (len(length) != 1 or not re.fullmatch("[0-9]{1,7}", length[0])
                or self.headers.get("Transfer-Encoding") is not None):
            return self.error(411, "The request needs one Content-Length")
        size = int(length[0])
        # Read before any refusal, so a small one is answered and not reset. Never more than this.
        body = self.rfile.read(min(size, 4 * WRITE_BYTES))
        hosts, host = self.headers.get_all("Host", []), self.headers.get("Host")
        if len(hosts) != 1 or host not in self.server.hosts:
            return self.error(403, "This server does not answer to that host name")
        if (self.headers.get_all("Origin", []) != [self.server.scheme + host]
                or self.headers.get("Sec-Fetch-Site", "same-origin") != "same-origin"):
            return self.error(403, "A change can only be made from this page")
        kind = self.headers.get_all("Content-Type", [])
        if len(kind) != 1 or kind[0].lower().replace(" ", "") not in (
                "application/json", "application/json;charset=utf-8"):
            return self.error(415, "Send the change as application/json")
        if size > WRITE_BYTES:
            return self.error(413, "The request is too large")
        try:
            data = json.loads(body)
            if type(data) is not dict or set(data) != {"kind", "workload", "priority"}:
                raise ValueError
            change = {"primary": priorities.set_primary, "soak": priorities.set_soak}[data["kind"]]
        except (ValueError, KeyError, TypeError, RecursionError):
            return self.error(400, "Send exactly kind (primary or soak), workload and priority")
        try:
            saved = change(spool.POOL, data["workload"], data["priority"], "web")
        except priorities.Refused as refused:
            return self.error(400, str(refused))
        except OSError as failed:
            print("cluster-viewer: priority not saved: %s" % type(failed).__name__, file=sys.stderr, flush=True)
            return self.error(500, "The change could not be saved on the controller")
        for cache in (self.server.cache, self.server.runs):
            cache.until = 0     # the next poll shows it
        self.reply(200, json.dumps(dict(saved, ok=True)).encode())

    def do_GET(self):
        host = self.headers.get("Host")
        # Let a link in another app open the static page. Data still requires a local request.
        navigation = (self.path == "/" and self.headers.get("Sec-Fetch-Mode") == "navigate"
                      and self.headers.get("Sec-Fetch-Dest") == "document")
        if (host not in self.server.hosts
                or len(self.headers.get_all("Host", [])) != 1
                or self.headers.get_all("Origin", []) not in ([], [self.server.scheme + str(host)])
                or (not navigation and self.headers.get("Sec-Fetch-Site", "none")
                    not in ("none", "same-origin"))):
            return self.send_error(403)
        if self.path != self.requestline.split()[1]:
            return self.send_error(404)
        if self.path == "/api/status":
            return self.reply(*self.server.cache.status())
        if self.path == "/api/hosts":
            return self.reply(*self.server.hosts_usage.status())
        if self.path == "/api/boards":
            return self.reply(*self.server.boards.status())
        if BOARD_PATH.fullmatch(self.path):
            return self.reply(*board_series(BOARD_PATH.fullmatch(self.path).group(1)))
        if self.path == "/api/dispatch":
            return self.reply(*self.server.dispatch.status())
        if self.path == "/api/runs":
            return self.reply(*self.server.runs.status())
        if self.path == "/api/workloads":
            return self.reply(*self.server.workloads.status())
        if self.path == "/api/intake":
            return self.reply(*self.server.intake.status())
        if self.path == "/api/feed7":
            return self.reply(*self.server.feed7.status())
        if self.path not in ASSETS:
            return self.send_error(404)
        name, mime = ASSETS[self.path]
        asset = HERE / name
        try:
            if asset.is_symlink():
                return self.send_error(404)
            body = asset.read_bytes()
        except OSError:
            return self.send_error(404)
        self.reply(200, body, mime)

    do_HEAD = do_GET


def main(argv=None):
    parser = argparse.ArgumentParser(description="Cluster viewer. Read-only but for priorities.")
    parser.add_argument("--bind", action="append", default=[], type=ipaddress.ip_address,
                        help="extra private IPv4 address to listen on, repeatable; loopback always listens")
    parser.add_argument("--port", default=8787, type=int)
    parser.add_argument("--name", action="append", default=[], metavar="HOST",
                        help="extra host name accepted in the Host header, e.g. the server's LAN name")
    parser.add_argument("--proxy-socket", action="append", default=[], metavar="PATH",
                        help="Unix socket for nginx's signed-in route; needs --proxy-origin")
    parser.add_argument("--proxy-origin", action="append", default=[], metavar="ORIGIN",
                        help="the one https origin that route is served on, e.g. https://saga.internal:8444")
    args = parser.parse_args(argv)
    signed_in = args.proxy_socket + args.proxy_origin
    if signed_in and (len(args.proxy_socket) != 1 or len(args.proxy_origin) != 1):
        parser.error("--proxy-socket and --proxy-origin go together, once each")
    if signed_in and not os.path.isabs(args.proxy_socket[0]):
        parser.error("--proxy-socket takes an absolute path")
    if signed_in and not SIGNED_IN_ORIGIN.fullmatch(args.proxy_origin[0]):
        parser.error("--proxy-origin takes one https origin with no path, in lowercase")
    for address in args.bind:
        if address.version != 4 or address.is_unspecified or not address.is_private:
            parser.error("--bind takes private IPv4 addresses only, never 0.0.0.0")
    extra = [str(a) for a in dict.fromkeys(args.bind) if not a.is_loopback]
    # The loopback listener always runs: the snapshot producer reads it.
    with Viewer(args.port, names=args.name) as local:
        servers = [Viewer(args.port, address, args.name) for address in extra]
        # After the ports: a second viewer stops there, before it could take the first one's socket.
        proxy = open_signed_in(*signed_in, local) if signed_in else None
        if proxy:
            servers.append(proxy)
        try:
            for server in servers:
                threading.Thread(target=server.serve_forever, daemon=True).start()
            local.serve_forever()
        finally:
            for server in servers:
                server.server_close()


if __name__ == "__main__":
    main()

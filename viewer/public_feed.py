#!/usr/bin/env python3
"""Build a bounded Cluster watch snapshot from the local, read-only viewer."""
import argparse
import contextlib
import calendar
import datetime as dt
import fcntl
import http.client
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

# The site raised every version's cap to 16384 bytes when recent[] widened to 20 rows
# (greybeard-marscomap docs/cluster-feed.md at 70b4682).
MAX_BYTES = 16384
MAX_BYTES_V2 = 16384
MAX_BYTES_V3 = 16384
MAX_BYTES_V4 = 16384
MAX_BYTES_V6 = 16384
MAX_BYTES_V5 = 16384  # a version 5 body must be compact: indented it is 16605 bytes at the worst
MAX_BYTES_V7 = 65536  # version 7 carries lists; the site's cap for it alone
MAX_LOCAL = 65536     # the most read from /api/status (versions 1 to 6)
MAX_LOCAL_V7 = 1 << 20  # the most read from /api/feed7, whose lists are cut before it is sent
V1_FILE = "cluster-watch.json"
V2_FILE = "cluster-watch-v2.json"
V3_FILE = "cluster-watch-v3.json"
V4_FILE = "cluster-watch-v4.json"
V5_FILE = "cluster-watch-v5.json"
V6_FILE = "cluster-watch-v6.json"
V7_FILE = "cluster-watch-v7.json"
FILES = {1: V1_FILE, 2: V2_FILE, 3: V3_FILE, 4: V4_FILE, 5: V5_FILE, 6: V6_FILE, 7: V7_FILE}
MANAGER = "greybeard-manage.service"
DISPATCH = ("active", "paused", "idle")
MAX_AGE = 300  # Refuse to manufacture a fresh export from a stale local source.
MAX_FUTURE = 600
MAX_BOARDS = 1000
# Running requests: one per hardware class (arm64, x86), plus the x86 soak that backfills beside the x86
# primary (provision/spool.py backfill, 2026-12-21), so up to three. The site sets no limit.
RUNNING = 3
STATES = ("ready", "held", "offline", "pending", "drained")
HOLDS = ("power", "temperature", "swap", "memory", "other")
QUEUE = ("running", "queued", "completed", "failed")
# Version 6 adds the terminal status "interrupted": a request stopped for a reason a later request
# can resume from. The rules that differ are in force only while version 6 is checked or projected.
QUEUE_V6 = (*QUEUE, "interrupted")
_states = [QUEUE]


def states():
    """The statuses in force: QUEUE, or QUEUE_V6 inside v6_rules()."""
    return _states[-1]


@contextlib.contextmanager
def v6_rules():
    _states.append(QUEUE_V6)
    try:
        yield
    finally:
        _states.pop()
KINDS = {(6, "bases"): "matrix", (5, "cases"): "replay", (None, "tasks"): "synthetic"}
WAVS = {"matrix": 6, "replay": 1, "synthetic": None}
STAMP = "%Y-%m-%dT%H:%M:%SZ"


class Refused(ValueError):
    """A refused snapshot. `check` names the rule that refused it (function and line), never data."""
    check = "unknown"


HELPERS = frozenset(("require", "exact", "integer", "numeric", "temperature", "places", "moment",
                     "title", "unique", "<lambda>"))


def require(ok):
    if not ok:
        frame = sys._getframe(1)
        while frame.f_back is not None and frame.f_code.co_name in HELPERS:
            frame = frame.f_back
        error = Refused("Invalid Cluster watch snapshot")
        error.check = "%s:%d" % (frame.f_code.co_name, frame.f_lineno)
        raise error


def exact(row, keys):
    require(type(row) is dict and row.keys() == set(keys))


def integer(value, maximum, minimum=0):
    require(type(value) is int and minimum <= value <= maximum)


def numeric(value, maximum, minimum=0):
    require(type(value) in (int, float) and minimum <= value <= maximum and math.isfinite(value))


def temperature(value, minimum=0):
    if value is not None:
        numeric(value, 120, minimum)
        require(value > 0)


def unique(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs))
    return obj


def check_fleet(f, extra=()):
    exact(f, (*STATES, "expected", "enrolled", "holds", "peak_c", "oldest_sample_s", *extra))
    integer(f["expected"], MAX_BOARDS, 1)
    for key in ("enrolled", *STATES):
        integer(f[key], MAX_BOARDS)
    require(sum(f[k] for k in STATES) == f["enrolled"])
    exact(f["holds"], HOLDS)
    for key in HOLDS:
        integer(f["holds"][key], f["held"])
    require(sum(f["holds"].values()) == f["held"])
    temperature(f["peak_c"])
    if f["oldest_sample_s"] is not None:
        integer(f["oldest_sample_s"], 604800)


def check_queue(q):
    exact(q, states())
    for state in states():
        integer(q[state], 100000)


def check_job(j, expected, extra=(), two_places=False, kinds=WAVS):
    exact(j, ("kind", "status", "verified", "total", "assigned", "received",
              "waveforms", "records", "last_wave", *extra))
    require(type(j["kind"]) is str and j["kind"] in kinds)
    require(type(j["status"]) is str and j["status"] in states())
    multiplier = kinds[j["kind"]]
    integer(j["total"], 100000, 1)
    integer(j["verified"], j["total"])
    integer(j["assigned"], expected)
    integer(j["received"], j["assigned"])
    require(j["status"] != "completed" or j["verified"] == j["total"])
    if multiplier is None:
        require(j["waveforms"] is None and j["records"] is None)
    else:
        wavs = j["verified"] * multiplier
        integer(j["waveforms"], wavs, wavs)
        integer(j["records"], wavs * 2, wavs * 2)
    w = j["last_wave"]
    if w is not None:
        exact(w, ("accepted", "seconds", "peak_c"))
        integer(w["accepted"], expected)
        if w["seconds"] is not None:
            numeric(w["seconds"], 604800)
            require(w["seconds"] > 0)
        temperature(w["peak_c"], 1)
        if two_places:
            for key in ("seconds", "peak_c"):
                require(w[key] is None or round(w[key], 2) == w[key])


def validate(doc, now):
    """Check a v1 snapshot before replacing the last good public copy."""
    exact(doc, ("version", "seq", "utc", "fleet", "queue", "job"))
    integer(doc["seq"], 2**53 - 1, 1)
    integer(doc["version"], 1, 1)
    stamp = doc["utc"]
    require(type(stamp) is str and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", stamp))
    epoch = calendar.timegm(dt.datetime.strptime(stamp, STAMP).timetuple())
    require(epoch <= now + MAX_FUTURE)
    check_fleet(doc["fleet"])
    check_queue(doc["queue"])
    if doc["job"] is not None:
        check_job(doc["job"], doc["fleet"]["expected"])


# ---- Schema version 2 (contract: greybeard-marscomap docs/cluster-feed.md) ----
V2_TOP = ("version", "seq", "utc", "dispatch", "fleet", "queue", "job", "waves", "recent")
V2_FLEET = ("min_available_mib", "swap_mib", "history_warnings")
V2_JOB = ("issue", "title", "started", "finished", "wave", "rejected", "outcome")
V2_WAVE = ("wave", "assigned", "accepted", "failed", "seconds", "peak_c")
V2_ROW = ("issue", "title", "kind", "status", "verified", "total", "started", "finished")
V2_OUTCOME = ("kg7hf", "whole", "stream", "rx_dropped", "tx_dropped", "rx_errors", "tx_errors",
              "stable_workers", "peak_c", "peak_mib", "cpu_seconds")
MAX_WAVES, MAX_RECENT = 18, 20
TIME = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-5][0-9]Z")
TITLE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9 .,()/+-]*[A-Za-z0-9.)])?")


def moment(value):
    """Unix time of a strict UTC stamp. Raises ValueError for anything else."""
    require(type(value) is str and TIME.fullmatch(value))
    return calendar.timegm(dt.datetime.strptime(value, STAMP).timetuple())


def places(value, maximum, minimum=0):
    """A number with at most two decimal places, as version 2 requires of its added numbers."""
    numeric(value, maximum, minimum)
    require(round(value, 2) == value)


def title(value):
    require(type(value) is str and 1 <= len(value) <= 80 and TITLE.fullmatch(value) and "  " not in value)


def check_identity(row, utc):
    """issue, title, started and finished, shared by job and recent[]. A finish needs a start unless the job failed."""
    if row["issue"] is not None:
        integer(row["issue"], 100000, 1)
    title(row["title"])
    start = None if row["started"] is None else moment(row["started"])
    finish = None if row["finished"] is None else moment(row["finished"])
    for stamp in (start, finish):
        require(stamp is None or stamp <= utc)
    # A finish needs a start, except on a job that failed before it started (the site's rule).
    require(finish is None or (start is None and row["status"] in ("failed", "interrupted"))
            or (start is not None and finish >= start))


def check_outcome(o, waveforms, expected):
    exact(o, V2_OUTCOME)
    for key in ("kg7hf", "whole", "stream"):
        if o[key] is not None:
            integer(o[key], waveforms)
    for key in ("rx_dropped", "tx_dropped", "rx_errors", "tx_errors"):
        if o[key] is not None:
            integer(o[key], 2**53 - 1)
    if o["stable_workers"] is not None:
        integer(o["stable_workers"], expected)
    if o["peak_c"] is not None:
        places(o["peak_c"], 120, 1)
    if o["peak_mib"] is not None:
        places(o["peak_mib"], 16384)
        require(o["peak_mib"] > 0)
    if o["cpu_seconds"] is not None:
        places(o["cpu_seconds"], 31536000000)


def validate_v2(doc, now):
    """Check every rule of the version 2 contract before a snapshot is written or sent."""
    exact(doc, V2_TOP)
    integer(doc["version"], 2, 2)
    integer(doc["seq"], 2**53 - 1, 1)
    require(doc["seq"] <= now + MAX_FUTURE)
    utc = moment(doc["utc"])
    require(utc <= now + MAX_FUTURE)
    require(type(doc["dispatch"]) is str and doc["dispatch"] in DISPATCH)
    f, q, j = doc["fleet"], doc["queue"], doc["job"]
    check_fleet(f, V2_FLEET)
    if f["min_available_mib"] is not None:
        places(f["min_available_mib"], 16384)
    if f["swap_mib"] is not None:
        places(f["swap_mib"], 16384000)
    integer(f["history_warnings"], f["enrolled"] - f["offline"])
    check_queue(q)
    waves, recent = doc["waves"], doc["recent"]
    require(type(waves) is list and len(waves) <= MAX_WAVES)
    require(type(recent) is list and len(recent) <= MAX_RECENT)
    # The site never infers dispatch. It only checks that it agrees with the job.
    unfinished = j is not None and type(j) is dict and j.get("status") in ("running", "queued")
    require((doc["dispatch"] != "idle") == unfinished)
    if j is None:
        require(not waves and not recent)
        return
    check_job(j, f["expected"], V2_JOB, two_places=True)
    check_identity(j, utc)
    if j["wave"] is not None:
        integer(j["wave"], 10000, 1)
    integer(j["rejected"], 100000)
    if j["outcome"] is not None:
        require(j["kind"] == "matrix" and j["status"] == "completed")
        check_outcome(j["outcome"], j["waveforms"], f["expected"])
    last = 0
    for row in waves:
        exact(row, V2_WAVE)
        integer(row["wave"], 10000, last + 1)
        last = row["wave"]
        integer(row["assigned"], f["expected"], 1)
        integer(row["accepted"], row["assigned"])
        integer(row["failed"], row["assigned"])
        require(row["accepted"] + row["failed"] == row["assigned"])
        if row["seconds"] is not None:
            places(row["seconds"], 604800)
            require(row["seconds"] > 0)
        if row["peak_c"] is not None:
            places(row["peak_c"], 120, 1)
    if waves:
        require(j["kind"] == "matrix")
        require(j["wave"] is not None and j["wave"] >= last)
    tail = None if not waves else {k: waves[-1][k] for k in ("accepted", "seconds", "peak_c")}
    require(j["last_wave"] == tail)
    require(1 <= len(recent) <= sum(q.values()))
    for row in recent:
        exact(row, V2_ROW)
        require(type(row["kind"]) is str and row["kind"] in WAVS)
        require(type(row["status"]) is str and row["status"] in QUEUE)
        integer(row["total"], 100000, 1)
        integer(row["verified"], row["total"])
        require(row["status"] != "completed" or row["verified"] == row["total"])
        check_identity(row, utc)
    require(all(recent[0][key] == j[key] for key in V2_ROW))


# ---- Schema version 3 (contract: greybeard-marscomap docs/cluster-feed.md at d92d263) ----
# Version 3 is version 2 plus kind "general", a unit on the job and every recent row, and a
# nullable soak block on both. Every version 2 rule holds except where this section says so.
UNITS = ("base_cases", "fixed_cases", "tasks")
KIND_UNIT = {"matrix": "base_cases", "replay": "fixed_cases", "synthetic": "tasks"}
KINDS_V3 = dict(WAVS, general=None)  # kind -> waveforms per verified unit; None counts none
V3_JOB = (*V2_JOB, "unit", "soak")
V3_ROW = (*V2_ROW, "unit", "soak")
V3_SOAK = ("pass", "stop", "repeats", "yielded")
STOP_KEYS = {"until-removed": ("rule",), "passes": ("rule", "passes"), "deadline": ("rule", "deadline")}
DEADLINE_SPAN = 366 * 86400


def check_unit(row):
    require(type(row["unit"]) is str and row["unit"] in UNITS)
    if row["kind"] != "general":
        require(row["unit"] == KIND_UNIT[row["kind"]])


def check_soak(soak, row, utc):
    """The soak block of a job or a recent row. None is a job that is not a soak."""
    if soak is None:
        return
    exact(soak, V3_SOAK)
    integer(soak["pass"], 100000, 1)
    stop = soak["stop"]
    require(type(stop) is dict and type(stop.get("rule")) is str and stop["rule"] in STOP_KEYS)
    exact(stop, STOP_KEYS[stop["rule"]])
    if stop["rule"] == "passes":
        integer(stop["passes"], 100000, 1)
        require(soak["pass"] <= stop["passes"])
    elif stop["rule"] == "deadline":
        require(moment(stop["deadline"]) <= utc + DEADLINE_SPAN)
    if soak["repeats"] is not None:
        integer(soak["repeats"], 100000, 1)
    require(type(soak["yielded"]) is bool)
    require(not soak["yielded"] or row["status"] in ("running", "queued"))


class RowRefused(Refused):
    """A recent row the contract cannot carry. `rule` names the rule, never the row's data."""
    rule = "unknown"


def check_row_v3(row, utc):
    """Every rule version 3 and 4 apply to one recent[] row. Raises RowRefused naming the rule."""
    steps = (
        ("keys", lambda: exact(row, V3_ROW)),
        ("kind", lambda: require(type(row["kind"]) is str and row["kind"] in KINDS_V3)),
        ("status", lambda: require(type(row["status"]) is str and row["status"] in states())),
        ("total", lambda: integer(row["total"], 100000, 1)),
        ("verified", lambda: integer(row["verified"], row["total"])),
        ("completed", lambda: require(row["status"] != "completed" or row["verified"] == row["total"])),
        ("identity", lambda: check_identity(row, utc)),
        ("stopped", lambda: require(row["status"] != "interrupted" or row["finished"] is not None)),
        ("unit", lambda: check_unit(row)),
        ("soak", lambda: check_soak(row["soak"], row, utc)),
    )
    for rule, step in steps:
        try:
            step()
        except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
            error = RowRefused("Invalid Cluster watch snapshot")
            error.rule = error.check = rule
            raise error from None


def validate_v3(doc, now):
    """Check every rule of the version 3 contract before a snapshot is written or sent."""
    exact(doc, V2_TOP)
    integer(doc["version"], 3, 3)
    integer(doc["seq"], 2**53 - 1, 1)
    require(doc["seq"] <= now + MAX_FUTURE)
    utc = moment(doc["utc"])
    require(utc <= now + MAX_FUTURE)
    require(type(doc["dispatch"]) is str and doc["dispatch"] in DISPATCH)
    f, q, j = doc["fleet"], doc["queue"], doc["job"]
    check_fleet(f, V2_FLEET)
    if f["min_available_mib"] is not None:
        places(f["min_available_mib"], 16384)
    if f["swap_mib"] is not None:
        places(f["swap_mib"], 16384000)
    integer(f["history_warnings"], f["enrolled"] - f["offline"])
    check_queue(q)
    waves, recent = doc["waves"], doc["recent"]
    require(type(waves) is list and len(waves) <= MAX_WAVES)
    require(type(recent) is list and len(recent) <= MAX_RECENT)
    unfinished = j is not None and type(j) is dict and j.get("status") in ("running", "queued")
    paused_stop = j is not None and type(j) is dict and j.get("status") == "interrupted"
    # Version 6: an interrupted job is terminal, so dispatch is "idle" or "paused", never "active".
    require((doc["dispatch"] != "idle") == unfinished or (paused_stop and doc["dispatch"] == "paused"))
    if j is None:
        require(not waves and not recent)
        return
    check_job(j, f["expected"], V3_JOB, two_places=True, kinds=KINDS_V3)
    check_identity(j, utc)
    check_unit(j)
    check_soak(j["soak"], j, utc)
    require(j["soak"] is None or not j["soak"]["yielded"] or doc["dispatch"] == "paused")
    if j["wave"] is not None:
        integer(j["wave"], 10000, 1)
    integer(j["rejected"], 100000)
    if j["outcome"] is not None:
        require(j["kind"] == "matrix" and j["status"] == "completed")
        check_outcome(j["outcome"], j["waveforms"], f["expected"])
    last = 0
    for row in waves:
        exact(row, V2_WAVE)
        integer(row["wave"], 10000, last + 1)
        last = row["wave"]
        integer(row["assigned"], f["expected"], 1)
        integer(row["accepted"], row["assigned"])
        integer(row["failed"], row["assigned"])
        require(row["accepted"] + row["failed"] == row["assigned"])
        if row["seconds"] is not None:
            places(row["seconds"], 604800)
            require(row["seconds"] > 0)
        if row["peak_c"] is not None:
            places(row["peak_c"], 120, 1)
    if waves:
        require(j["kind"] in ("matrix", "general"))
        require(j["wave"] is not None and j["wave"] >= last)
    tail = None if not waves else {k: waves[-1][k] for k in ("accepted", "seconds", "peak_c")}
    require(j["last_wave"] == tail)
    require(1 <= len(recent) <= sum(q.values()))
    for row in recent:
        check_row_v3(row, utc)
    require(all(recent[0][key] == j[key] for key in V3_ROW))
    recent_within_counts(doc, q)


X86_STATES = ("ready", "pending", "held", "offline", "stale", "disabled")
X86_KEYS = ("hosts", "slots_ready", "slots_cap", "oldest_probe_s")
V4_TOP = (*V2_TOP, "x86")
MAX_PROBE_S = 604800
SLOTS_PER_HOST = 16


def check_x86(x):
    """The version 4 x86 block: totals only, with the contract's agreement rules."""
    if x is None:
        return
    exact(x, X86_KEYS)
    hosts = x["hosts"]
    exact(hosts, X86_STATES)
    for state in X86_STATES:
        integer(hosts[state], 64)
    require(sum(hosts.values()) <= 64)
    integer(x["slots_ready"], 1024)
    integer(x["slots_cap"], 1024)
    enabled = sum(hosts.values()) - hosts["disabled"]
    probed = enabled - hosts["offline"]
    cap, ready = x["slots_cap"], x["slots_ready"]
    require((cap == 0) == (enabled == 0))
    require(enabled <= cap <= SLOTS_PER_HOST * enabled)
    require((ready == 0) == (hosts["ready"] == 0))
    require(hosts["ready"] <= ready <= SLOTS_PER_HOST * hosts["ready"])
    require(ready <= cap and ready <= cap - (enabled - hosts["ready"]))
    if x["oldest_probe_s"] is None:
        return
    require(probed > 0)
    integer(x["oldest_probe_s"], MAX_PROBE_S)


def validate_v4(doc, now):
    """Version 3 plus the required x86 key. Every version 3 rule holds on the rest."""
    exact(doc, V4_TOP)
    integer(doc["version"], 4, 4)
    check_x86(doc["x86"])
    validate_v3({**{k: v for k, v in doc.items() if k != "x86"}, "version": 3}, now)


THROUGHPUT_KEYS = ("hour", "checked", "failed")
V5_TOP = (*V4_TOP, "throughput")
HOURS = 24
PER_HOUR = 1000000


def check_throughput(t, utc, ahead=0, behind=3600):
    """The version 5 throughput block, or None. utc is the snapshot's time as Unix seconds.

    hour may lie up to `ahead` seconds after utc and `behind` seconds before it."""
    if t is None:
        return
    exact(t, THROUGHPUT_KEYS)
    hour = moment(t["hour"])
    require(hour % 3600 == 0 and hour - utc <= ahead and utc - hour <= behind)
    for key in ("checked", "failed"):
        counts = t[key]
        require(type(counts) is list and len(counts) == HOURS)
        for count in counts:
            integer(count, PER_HOUR)


def validate_v5(doc, now):
    """Version 4 plus the required throughput key. Every version 4 rule holds on the rest."""
    exact(doc, V5_TOP)
    integer(doc["version"], 5, 5)
    check_throughput(doc["throughput"], moment(doc["utc"]))
    validate_v4({**{k: v for k, v in doc.items() if k != "throughput"}, "version": 4}, now)


V6_TOP = V5_TOP


def validate_v6(doc, now):
    """Version 5 plus the terminal status "interrupted" and the queue count of it.

    queue.interrupted is required and counted in every sum. An interrupted job or recent row has a
    finish, the stop time, and may have no start. It never carries soak.yielded, holds no board,
    and the job may be interrupted only while dispatch is "idle" or "paused".
    """
    exact(doc, V6_TOP)
    integer(doc["version"], 6, 6)
    with v6_rules():
        validate_v5({**doc, "version": 5}, now)
        job = doc["job"]
        for row in ([] if job is None else [job]) + doc["recent"]:
            if row["status"] == "interrupted":
                require(row["finished"] is not None)
                require(row["soak"] is None or row["soak"]["yielded"] is False)
        if job is not None and job["status"] == "interrupted":
            require(job["assigned"] == 0 and job["received"] == 0)
            require(doc["dispatch"] in ("idle", "paused"))


# ---- Schema version 7 (contract: greybeard-marscomap docs/cluster-feed.md at a77e743) ----
# A shape of its own: fleet, x86 and throughput as in version 6, then counts, lanes, soaks, runs and
# workloads. job, waves, recent and queue are gone. counts, soaks, runs, workloads and each lane are
# null on their own when the cluster cannot read them.
V7_TOP = ("version", "seq", "utc", "dispatch", "fleet", "x86", "throughput", "counts", "lanes", "soaks",
          "runs", "workloads")
V7_GROUPS = ("pi", "x86")
V7_KINDS = ("primary", "soak")
V7_WORKLOAD_WORDS = ("running", "queued", "completed", "failed", "blocked")
V7_PRIMARY = ("issue", "title", "checked", "total", "unit", "started", "per_hour")
V7_LANE_SOAK = (*V7_PRIMARY, "pass")
V7_NEXT = ("kind", "issue", "title")
V7_LATEST = ("kind", "pass", "status", "checked", "total", "unit", "started", "finished")
V7_RUN = (*V7_LATEST, "on", "issue", "title")
V7_SOAK_ROW = ("issue", "title", "turn", "needs_primary", "completed", "history", "history_total", "progress")
V7_PROGRESS = ("checked", "total", "unit")
V7_WORKLOAD = ("issue", "pr", "title", "on", "status", "latest", "soak")
V7_WORKLOAD_SOAK = ("completed", "turn", "needs_primary")
V7_RUNS, V7_SOAKS, V7_HISTORY, V7_WORKLOADS = 20, 20, 20, 40
V7_LANE_PRIMARIES = 6
V7_UNITS_MAX = 1000000
V7_HOUR_AHEAD, V7_HOUR_BEHIND = 600, 4200  # the hour may turn between the two reads, either way
BAD = (ValueError, TypeError, KeyError, AttributeError, OverflowError, IndexError, OSError)


def word(value, words):
    require(type(value) is str and value in words)


def check_throughput_v7(t, utc):
    check_throughput(t, utc, V7_HOUR_AHEAD, V7_HOUR_BEHIND)


def valid_title(text):
    return (type(text) is str and len(text) <= 80 and "  " not in text
            and TITLE.fullmatch(text) is not None)


def feed_title(name, job_title=None):
    """A version 7 title that the rule always takes (the contract's "Titles, version 7"): the workload
    name, else the job title, else the name made to fit, else "General job"."""
    for text in (name, job_title):
        if valid_title(text):
            return text
    text = re.sub(r"[^A-Za-z0-9 .,()/+-]", "-", name if type(name) is str else "")
    text = re.sub(r" {2,}", " ", text)[:80]
    text = re.sub(r"^[^A-Za-z0-9]+|[^A-Za-z0-9.)]+$", "", text)
    return text or "General job"


def titled(row):
    """The selected row with a title the rule takes, so that no title costs a row, a lane or the snapshot."""
    return dict(row, title=feed_title(row["title"]))


def check_number_link(value):
    """An issue or pull request number, or null."""
    if value is not None:
        integer(value, 100000, 1)


def check_amount(row):
    """checked, total and unit; checked is at most total when the total is known."""
    integer(row["checked"], V7_UNITS_MAX)
    if row["total"] is not None:
        integer(row["total"], V7_UNITS_MAX, 1)
        require(row["checked"] <= row["total"])
    word(row["unit"], UNITS)


def check_time(value, utc):
    if value is not None:
        require(moment(value) <= utc + MAX_FUTURE)


def check_pass(kind, value):
    if kind == "soak":
        integer(value, 100000, 1)
    else:
        require(value is None)


def check_latest(row, utc):
    word(row["kind"], V7_KINDS)
    check_pass(row["kind"], row["pass"])
    word(row["status"], QUEUE_V6)
    check_amount(row)
    check_time(row["started"], utc)
    check_time(row["finished"], utc)


def check_counts_v7(c):
    exact(c, V7_KINDS)
    for kind in V7_KINDS:
        exact(c[kind], QUEUE_V6)
        for state in QUEUE_V6:
            integer(c[kind][state], 100000)


def check_lane_run(row, keys, utc):
    exact(row, keys)
    check_number_link(row["issue"])
    title(row["title"])
    check_amount(row)
    check_time(row["started"], utc)
    if row["per_hour"] is not None:
        places(row["per_hour"], V7_UNITS_MAX)


def check_lane(lane, utc):
    exact(lane, ("primaries", "soak", "next"))
    primaries = lane["primaries"]
    exact(primaries, ("total", "rows"))
    require(type(primaries["rows"]) is list and len(primaries["rows"]) <= V7_LANE_PRIMARIES)
    for row in primaries["rows"]:
        check_lane_run(row, V7_PRIMARY, utc)
    integer(primaries["total"], 100000, len(primaries["rows"]))
    soak = lane["soak"]
    if soak is not None:
        check_lane_run(soak, V7_LANE_SOAK, utc)
        integer(soak["pass"], 100000, 1)
    upcoming = lane["next"]
    if upcoming is not None:
        exact(upcoming, V7_NEXT)
        word(upcoming["kind"], V7_KINDS)
        check_number_link(upcoming["issue"])
        title(upcoming["title"])


def check_turn(row):
    if row["turn"] is not None:
        integer(row["turn"], 1000)
    require(type(row["needs_primary"]) is bool)
    integer(row["completed"], 100000)


def check_soak_row(row, utc):
    exact(row, V7_SOAK_ROW)
    check_number_link(row["issue"])
    title(row["title"])
    check_turn(row)
    require(type(row["history"]) is list and len(row["history"]) <= V7_HISTORY)
    for value in row["history"]:
        word(value, QUEUE_V6)
    integer(row["history_total"], 100000, len(row["history"]))
    if row["progress"] is not None:
        exact(row["progress"], V7_PROGRESS)
        check_amount(row["progress"])


def check_run_row(row, utc):
    exact(row, V7_RUN)
    check_latest(row, utc)
    word(row["on"], V7_GROUPS)
    check_number_link(row["issue"])
    title(row["title"])


def check_workload_row(row, utc):
    exact(row, V7_WORKLOAD)
    check_number_link(row["issue"])
    check_number_link(row["pr"])
    title(row["title"])
    on = row["on"]
    require(type(on) is list and 1 <= len(on) <= 2)
    for value in on:
        word(value, V7_GROUPS)
    require(len(set(on)) == len(on))
    word(row["status"], V7_WORKLOAD_WORDS)
    if row["latest"] is not None:
        exact(row["latest"], V7_LATEST)
        check_latest(row["latest"], utc)
    if row["soak"] is not None:
        exact(row["soak"], V7_WORKLOAD_SOAK)
        check_turn(row["soak"])


def check_list(block, limit, check_row, utc):
    """A {total, rows} list: at most limit rows, and a total at least as long as the list."""
    require(type(block["rows"]) is list and len(block["rows"]) <= limit)
    for row in block["rows"]:
        check_row(row, utc)
    integer(block["total"], 100000, len(block["rows"]))


def check_soaks_v7(soaks, utc):
    exact(soaks, V7_GROUPS)
    for group in V7_GROUPS:
        exact(soaks[group], ("total", "rows"))
        check_list(soaks[group], V7_SOAKS, check_soak_row, utc)


def check_runs_v7(runs, utc):
    exact(runs, ("total", "rows"))
    check_list(runs, V7_RUNS, check_run_row, utc)


def check_workloads_v7(workloads, utc):
    exact(workloads, ("total", "counts", "rows"))
    exact(workloads["counts"], V7_WORKLOAD_WORDS)
    for state in V7_WORKLOAD_WORDS:
        integer(workloads["counts"][state], 100000)
    check_list(workloads, V7_WORKLOADS, check_workload_row, utc)


def check_fleet_v7(f):
    check_fleet(f, V2_FLEET)
    if f["min_available_mib"] is not None:
        places(f["min_available_mib"], 16384)
    if f["swap_mib"] is not None:
        places(f["swap_mib"], 16384000)
    integer(f["history_warnings"], f["enrolled"] - f["offline"])


def validate_v7(doc, now):
    """Check every rule of the version 7 contract. No block is compared with another."""
    exact(doc, V7_TOP)
    integer(doc["version"], 7, 7)
    integer(doc["seq"], 2**53 - 1, 1)
    require(doc["seq"] <= now + MAX_FUTURE)
    utc = moment(doc["utc"])
    require(utc <= now + MAX_FUTURE)
    word(doc["dispatch"], DISPATCH)
    check_fleet_v7(doc["fleet"])
    check_x86(doc["x86"])
    check_throughput_v7(doc["throughput"], utc)
    if doc["counts"] is not None:
        check_counts_v7(doc["counts"])
    exact(doc["lanes"], V7_GROUPS)
    for group in V7_GROUPS:
        if doc["lanes"][group] is not None:
            check_lane(doc["lanes"][group], utc)
    for key, check in (("soaks", check_soaks_v7), ("runs", check_runs_v7), ("workloads", check_workloads_v7)):
        if doc[key] is not None:
            check(doc[key], utc)


def decode(body, now):
    """Validate the wire format, including duplicate keys and the byte limit."""
    require(type(body) is bytes and 0 < len(body) <= MAX_BYTES)
    try:
        doc = json.loads(body.decode("utf-8"), object_pairs_hook=unique)
        validate(doc, now)
        return doc
    except (ValueError, TypeError, OverflowError, RecursionError):
        raise ValueError("Invalid Cluster watch snapshot") from None


def refuse_constant(name):
    raise ValueError(name)


def decode_v2(body, now):
    """Validate a version 2 body: the wire format, duplicate keys and the 16384 byte cap."""
    require(type(body) is bytes and 0 < len(body) <= MAX_BYTES_V2)
    try:
        doc = json.loads(body.decode("utf-8"), object_pairs_hook=unique, parse_constant=refuse_constant)
        validate_v2(doc, now)
        return doc
    except (ValueError, TypeError, OverflowError, RecursionError):
        raise ValueError("Invalid Cluster watch snapshot") from None


def decode_v3(body, now):
    """Validate a version 3 body: the wire format, duplicate keys and the 16384 byte cap."""
    require(type(body) is bytes and 0 < len(body) <= MAX_BYTES_V3)
    try:
        doc = json.loads(body.decode("utf-8"), object_pairs_hook=unique, parse_constant=refuse_constant)
        validate_v3(doc, now)
        return doc
    except (ValueError, TypeError, OverflowError, RecursionError):
        raise ValueError("Invalid Cluster watch snapshot") from None


def decode_v4(body, now):
    """Validate a version 4 body: the wire format, duplicate keys and the 16384 byte cap."""
    require(type(body) is bytes and 0 < len(body) <= MAX_BYTES_V4)
    try:
        doc = json.loads(body.decode("utf-8"), object_pairs_hook=unique, parse_constant=refuse_constant)
        validate_v4(doc, now)
        return doc
    except (ValueError, TypeError, OverflowError, RecursionError):
        raise ValueError("Invalid Cluster watch snapshot") from None


def decode_v5(body, now):
    """Validate a version 5 body: the wire format, duplicate keys and the 16384 byte cap."""
    require(type(body) is bytes and 0 < len(body) <= MAX_BYTES_V5)
    try:
        doc = json.loads(body.decode("utf-8"), object_pairs_hook=unique, parse_constant=refuse_constant)
        validate_v5(doc, now)
        return doc
    except (ValueError, TypeError, OverflowError, RecursionError):
        raise ValueError("Invalid Cluster watch snapshot") from None


def decode_v6(body, now):
    """Validate a version 6 body: the wire format, duplicate keys and the 16384 byte cap."""
    require(type(body) is bytes and 0 < len(body) <= MAX_BYTES_V6)
    try:
        doc = json.loads(body.decode("utf-8"), object_pairs_hook=unique, parse_constant=refuse_constant)
        validate_v6(doc, now)
        return doc
    except (ValueError, TypeError, OverflowError, RecursionError):
        raise ValueError("Invalid Cluster watch snapshot") from None


def decode_v7(body, now):
    """Validate a version 7 body: the wire format, duplicate keys and the 65536 byte cap."""
    require(type(body) is bytes and 0 < len(body) <= MAX_BYTES_V7)
    try:
        doc = json.loads(body.decode("utf-8"), object_pairs_hook=unique, parse_constant=refuse_constant)
        validate_v7(doc, now)
        return doc
    except (ValueError, TypeError, OverflowError, RecursionError):
        raise ValueError("Invalid Cluster watch snapshot") from None


def version_of(body):
    """The schema version a body claims, or None. Only a hint: a validator still checks it."""
    try:
        doc = json.loads(body.decode("utf-8"))
        return doc["version"] if type(doc["version"]) is int else None
    except (ValueError, TypeError, KeyError, UnicodeDecodeError, RecursionError):
        return None


def decode_any(body, now):
    """Validate a v1 to v7 body, by the version it claims. Only version 7 may pass 16384 bytes."""
    require(type(body) is bytes and 0 < len(body) <= MAX_BYTES_V7)
    version = version_of(body)
    if version == 7:
        return decode_v7(body, now)
    require(len(body) <= MAX_BYTES_V6)
    if version == 6:
        return decode_v6(body, now)
    if version == 5:
        return decode_v5(body, now)
    if version == 4:
        return decode_v4(body, now)
    if version == 3:
        return decode_v3(body, now)
    return decode_v2(body, now) if version == 2 else decode(body, now)


def select(row, keys):
    return {key: row[key] for key in keys}


def public_kind(row, version=2):
    """The one mapping from a viewer request row to its public kind, or None.

    Versions 1 and 2 have kinds matrix, replay and synthetic. General-runner requests
    (primary or soak, unit "units") have none there. Version 3 adds kind "general" for
    them, and reads the soak fields the ledger records (see soak_block).
    """
    require(type(row) is dict)
    if version >= 3 and row.get("unit") == "units":
        return "general"
    return KINDS.get((row.get("issue"), row.get("unit")))


def supported(row):
    return public_kind(row) is not None


def shown_counts(data):
    """Queue counts less the general-runner requests the contract cannot show.

    The public queue still counts every request. This is the part the job and recent
    rows can account for, and the coherence and recent-row checks use it.
    """
    q = select(data["queue"], states())
    check_queue(q)
    hidden = data.get("general")
    hidden = dict.fromkeys(states(), 0) if hidden is None else select(hidden, states())
    for state in states():
        integer(hidden[state], q[state])
    return {state: q[state] - hidden[state] for state in states()}


def visible(data, rows=True):
    """The job, waves and recent rows the contract can carry. Never fails on a general job.

    When the current request is a general-runner job (a soak, or a primary run through the
    general runner), the job shown is the most recent request of a supported kind, as the
    viewer listed it, or null if there is none. General rows are left out of recent[].
    """
    job, waves = data["job"], data["waves"]
    general = job is not None and not supported(job)
    # Version 1 never reads recent[] unless it needs the fallback job.
    recent = [row for row in data["recent"] if supported(row)] if rows or general else []
    if general:
        job, waves = None, []
        if recent:
            row = recent[0]
            multiplier = WAVS[public_kind(row)]
            wavs = None if multiplier is None else row["completed"] * multiplier
            job = dict(row, assigned=0, received=0, rejected=0, wave=None, outcome=None,
                       waveforms=wavs, records=None if wavs is None else wavs * 2)
    return job, waves, recent


def recent_within_counts(doc, counts):
    """No status appears in recent[] more often than the queue counts it."""
    for state in states():
        require(sum(row["status"] == state for row in doc.get("recent", ())) <= counts[state])


def coherent(doc, counts=None):
    """The local controller has one FIFO. Refuse mixed snapshots during a transition.

    counts: the queue counts the job can account for (shown_counts), default the queue.
    """
    q, j = (doc["queue"] if counts is None else counts), doc["job"]
    require(q["running"] <= 1)   # Version 1 is the single-FIFO body; versions 3 and later see one running request per lane.
    if j is None:
        require(not any(q.values()))
    else:
        require(q[j["status"]] > 0)
        if q["running"] or q["queued"]:
            require(j["status"] == ("running" if q["running"] else "queued"))
        require(j["status"] == "running" or j["assigned"] == 0)
        require(j["status"] != "queued" or j["verified"] == 0)
        require(j["verified"] + j["assigned"] <= j["total"])


def project(data, now):
    """Project explicitly selected fields only. Discard all source strings except enums."""
    integer(data["version"], 1, 1)
    require(data["stale"] is False)
    epoch = data["generated_at"]
    integer(epoch, int(now) + MAX_FUTURE, int(now) - MAX_AGE)
    fleet = data["fleet"]
    public = select(fleet, ("expected", "enrolled", *STATES, "oldest_sample_s"))
    public["holds"] = select(fleet["holds"], HOLDS)
    public["peak_c"] = fleet["peak_c"]
    doc = dict(version=1, seq=epoch, utc=time.strftime(STAMP, time.gmtime(epoch)),
               fleet=public, queue=select(data["queue"], QUEUE), job=None)
    counts = shown_counts(data)
    job, waves, _ = visible(data, rows=False)
    if job is not None:
        require(job["issue"] is None or type(job["issue"]) is int)
        kind = public_kind(job)
        out = select(job, ("status", "total", "assigned", "received", "waveforms", "records"))
        out.update(kind=kind, verified=job["completed"], last_wave=None)
        if kind == "matrix" and waves:
            out["last_wave"] = select(waves[-1], ("accepted", "seconds", "peak_c"))
        doc["job"] = out
    validate(doc, now)
    coherent(doc, counts)
    return doc


def manager_running(run=subprocess.run):
    """Is the controller's manager service running? Our rule; the viewer has no such signal.

    No file records whether the manager dispatches (a stopped service leaves the FIFO untouched),
    so ask the user service manager, read-only, with a timeout. Anything but a plain answer
    raises, so the last good snapshot stays rather than a guess going out.
    """
    env = dict(os.environ)
    env.setdefault("XDG_RUNTIME_DIR", "/run/user/%d" % os.getuid())
    try:
        done = run(["systemctl", "--user", "is-active", MANAGER], capture_output=True, text=True,
                   timeout=5, env=env, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        raise ValueError("manager state unavailable") from None
    word = done.stdout.strip()
    require(word in ("active", "inactive", "failed", "activating", "deactivating", "reloading"))
    return word == "active"


def places2(value):
    """Round a viewer figure for version 2. Null stays null."""
    if value is None:
        return None
    numeric(value, 2**53)
    return round(value, 2)


def stamp_of(epoch):
    return None if epoch is None else time.strftime(STAMP, time.gmtime(int(epoch)))


def project_v2(data, now, running=manager_running):
    """Version 2 body from the viewer's /api/status. Explicit fields only; titles are checked.

    `running` is called only when a job is open, and says whether the manager service runs.
    """
    integer(data["version"], 1, 1)
    require(data["stale"] is False)
    epoch = data["generated_at"]
    integer(epoch, int(now) + MAX_FUTURE, int(now) - MAX_AGE)
    fleet = data["fleet"]
    public = select(fleet, ("expected", "enrolled", *STATES, "oldest_sample_s", "peak_c", "history_warnings"))
    public["holds"] = select(fleet["holds"], HOLDS)
    public["min_available_mib"] = places2(fleet["min_available_mib"])  # server.py:84-85
    public["swap_mib"] = places2(fleet["swap_mib"])
    doc = dict(version=2, seq=epoch, utc=stamp_of(epoch), dispatch="idle", fleet=public,
               queue=select(data["queue"], QUEUE), job=None, waves=[], recent=[])
    counts = shown_counts(data)
    job, waves, recent = visible(data)
    if job is not None:
        require(job["issue"] is None or type(job["issue"]) is int)
        kind = public_kind(job)
        out = select(job, ("status", "total", "assigned", "received", "waveforms", "records",
                           "issue", "title", "rejected"))
        out.update(kind=kind, verified=job["completed"], last_wave=None,
                   started=stamp_of(job["started"]), finished=stamp_of(job["finished"]),
                   wave=None, outcome=None)
        wave = job["wave"]  # server.py:123, 151: an int, or a float from a progress file
        if type(wave) is float and wave.is_integer():
            wave = int(wave)
        out["wave"] = wave if type(wave) is int else None
        if kind == "matrix":
            rows = []
            for row in waves[-MAX_WAVES:]:  # the viewer keeps 48, a page draws 18
                seconds = places2(row["seconds"])
                rows.append(dict(select(row, ("wave", "assigned", "accepted", "failed")),
                                 seconds=seconds if seconds is not None and seconds > 0 else None,
                                 peak_c=places2(row["peak_c"])))
            doc["waves"] = rows
            if rows:
                out["last_wave"] = select(rows[-1], ("accepted", "seconds", "peak_c"))
            raw = job["outcome"]
            if raw is not None and job["status"] == "completed":
                shown = select(raw, V2_OUTCOME)
                for key in ("peak_c", "peak_mib", "cpu_seconds"):
                    shown[key] = places2(shown[key])
                if shown["peak_mib"] is not None and shown["peak_mib"] <= 0:
                    shown["peak_mib"] = None  # rounds to nothing; the contract wants above 0
                out["outcome"] = shown
        doc["job"] = out
        doc["recent"] = [select(dict(item, kind=public_kind(item),
                                     verified=item["completed"],
                                     started=stamp_of(item["started"]),
                                     finished=stamp_of(item["finished"])), V2_ROW)
                         for item in recent]
        if out["status"] in ("running", "queued"):
            doc["dispatch"] = "active" if running() else "paused"
    validate_v2(doc, now)
    coherent(doc, counts)
    recent_within_counts(doc, counts)
    return doc


def title_of(value):
    """A viewer title as the contract's title: at most 80 characters, ending in a letter or digit."""
    require(type(value) is str)
    return value[:80].rstrip(" -/,+(")


def unit_of(row, kind):
    if kind != "general":
        return KIND_UNIT[kind]
    unit = row.get("declared_unit")  # the job file's declared unit; none is declared today
    return unit if type(unit) is str and unit in UNITS else "tasks"


def stop_rule(raw):
    """The ledger's stop (spool.soak_decision) as the contract's tagged object."""
    if raw == "until-removed":
        return {"rule": "until-removed"}
    require(type(raw) is dict and len(raw) == 1)
    if "passes" in raw:
        integer(raw["passes"], 100000, 1)
        return {"rule": "passes", "passes": raw["passes"]}
    require("until" in raw)
    numeric(raw["until"], 2**40)
    return {"rule": "deadline", "deadline": stamp_of(raw["until"])}


def soak_block(row):
    """The soak block of a viewer row, or None. A soak row without its fields is refused."""
    if not row.get("soak"):
        return None
    info = row["soak_info"]
    require(type(info) is dict and type(info["yielded"]) is bool)
    open_job = row["status"] in ("running", "queued")
    return {"pass": info["pass"], "stop": stop_rule(info["stop"]), "repeats": info["repeats"],
            "yielded": info["yielded"] and open_job}


def coherent_v3(doc, data):
    """Like coherent, for the general ledger: a yielded soak waits for the boards, so it counts queued."""
    q, j = doc["queue"], doc["job"]
    yielded = data.get("yielded", 0)
    integer(yielded, q["queued"])
    require(q["running"] <= RUNNING)
    if j is None:
        require(not any(q.values()))
    else:
        require(q[j["status"]] > 0)
        if q["running"] or q["queued"]:
            require(j["status"] == ("running" if q["running"] else "queued"))
        require(j["status"] == "running" or j["assigned"] == 0)
        shown_yield = j["soak"] is not None and j["soak"]["yielded"]
        require(j["status"] != "queued" or j["verified"] == 0 or shown_yield)  # a yielded soak keeps its progress
        require(j["verified"] + j["assigned"] <= j["total"])


def row_v3(item):
    """The identity keys every version 3 job and recent row carries."""
    kind = public_kind(item, 3)
    require(kind is not None)
    require(item["issue"] is None or type(item["issue"]) is int)
    return dict(kind=kind, unit=unit_of(item, kind), status=item["status"], issue=item["issue"],
                title=title_of(item["title"]), total=item["total"], verified=item["completed"],
                started=stamp_of(item["started"]), finished=stamp_of(item["finished"]),
                soak=soak_block(item))


KNOWN_KINDS = frozenset(KINDS_V3)


def clamp_finished(row, utc):
    """Pull a finished time inside [started, utc]. It is the one value clamped, and only here."""
    try:
        if row["started"] is None or row["finished"] is None:
            return row
        start, finish = moment(row["started"]), moment(row["finished"])
    except (Refused, KeyError, TypeError):
        return row
    clamped = min(max(finish, start), utc)
    return row if clamped == finish else dict(row, finished=stamp_of(clamped))


def note(dropped, index, rule, item):
    """Record a row left out: rule, index, status and kind only. Never a title or any data."""
    status = item.get("status") if type(item) is dict else None
    kind = None
    if type(item) is dict:
        try:
            kind = public_kind(item, 3)
        except Refused:
            kind = None
    if dropped is not None:
        dropped.append(dict(rule=rule, index=index, status=status if status in states() else "unknown",
                            kind=kind if kind in KNOWN_KINDS else "unknown"))


def carriable_rows(data, utc, dropped):
    """[(index, item, row)] for each viewer recent row the contract can carry, newest first.

    A row is built the way a job is, then checked with the rules validate_v3 applies to a
    recent[] row. A row that fails any of them is left out and noted.
    """
    recent = data["recent"]
    require(type(recent) is list)
    kept = []
    for index, item in enumerate(recent):
        try:
            row = clamp_finished(row_v3(item), utc)
            check_row_v3(row, utc)
        except RowRefused as error:
            note(dropped, index, error.rule, item)
            continue
        except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
            note(dropped, index, "projection", item)
            continue
        kept.append((index, item, row))
    return kept


def job_body(job, row, waves):
    """The version 3 job and wave rows for a viewer job whose identity keys are `row`."""
    out = select(job, ("assigned", "received", "waveforms", "records", "rejected"))
    out.update(row, last_wave=None, wave=None, outcome=None)
    if out["kind"] == "general":
        out.update(waveforms=None, records=None)
    wave = job["wave"]  # an int, or a float from a progress file
    if type(wave) is float and wave.is_integer():
        wave = int(wave)
    out["wave"] = wave if type(wave) is int else None
    shown = []
    if out["kind"] in ("matrix", "general"):
        for item in waves[-MAX_WAVES:]:  # the viewer keeps 48, a page draws 18
            seconds = places2(item["seconds"])
            shown.append(dict(select(item, ("wave", "assigned", "accepted", "failed")),
                              seconds=seconds if seconds is not None and seconds > 0 else None,
                              peak_c=places2(item["peak_c"])))
        if shown:
            out["last_wave"] = select(shown[-1], ("accepted", "seconds", "peak_c"))
        raw = job["outcome"]
        if out["kind"] == "matrix" and raw is not None and job["status"] == "completed":
            outcome = select(raw, V2_OUTCOME)
            for key in ("peak_c", "peak_mib", "cpu_seconds"):
                outcome[key] = places2(outcome[key])
            if outcome["peak_mib"] is not None and outcome["peak_mib"] <= 0:
                outcome["peak_mib"] = None  # rounds to nothing; the contract wants above 0
            out["outcome"] = outcome
    return out, shown


def stand_in(item, row):
    """A recent row as the job, with no live detail (as visible() does for an unsupported job)."""
    kind = row["kind"]
    multiplier = KINDS_V3[kind]
    wavs = None if multiplier is None else item["completed"] * multiplier
    return dict(item, assigned=0, received=0, rejected=0, wave=None, outcome=None,
                waveforms=wavs, records=None if wavs is None else wavs * 2)


def fit_counts(rows, queue):
    """The leading rows, newest first, with no status shown more often than the queue counts it."""
    seen = dict.fromkeys(states(), 0)
    fitted = []
    for row in rows[:MAX_RECENT]:
        if seen[row["status"]] < queue[row["status"]]:
            seen[row["status"]] += 1
            fitted.append(row)
    return fitted


def assemble_v3(data, epoch, now, running, queue, yielded, job, row, waves, rows):
    """One candidate version 3 body, validated. Raises Refused when the contract cannot carry it."""
    fleet = data["fleet"]
    public = select(fleet, ("expected", "enrolled", *STATES, "oldest_sample_s", "peak_c", "history_warnings"))
    public["holds"] = select(fleet["holds"], HOLDS)
    public["min_available_mib"] = places2(fleet["min_available_mib"])
    public["swap_mib"] = places2(fleet["swap_mib"])
    doc = dict(version=3, seq=epoch, utc=stamp_of(epoch), dispatch="idle", fleet=public,
               queue=dict(queue), job=None, waves=[], recent=[])
    check_queue(doc["queue"])
    if job is not None:
        out, shown = job_body(job, row, waves)
        doc["job"], doc["waves"] = out, shown
        doc["recent"] = fit_counts([row] + [r for r in rows if r is not row], queue)
        if out["status"] in ("running", "queued"):
            paused = out["soak"] is not None and out["soak"]["yielded"]
            doc["dispatch"] = "active" if not paused and running() else "paused"
    validate_v3(doc, now)
    coherent_v3(doc, dict(yielded=yielded))
    return doc


def left_out(dropped, rows, start, why, job, doc):
    """Note what a fallback job left out: the job itself, and rows ahead of the stand-in."""
    # A current job that was not a carriable row was noted when the rows were checked.
    for index, item, _ in rows[:start]:
        note(dropped, index, why if index == 0 else "coherence", item)
    return doc


def project_v3(data, now, running=manager_running, dropped=None):
    """Version 3 body from the viewer's /api/status. General jobs and soaks are shown.

    The viewer's job is the contract's choice: a running primary, else a running soak, else the
    first queued, else the latest. A yielded soak as the job means dispatch is "paused".

    The producer heals around a request the contract cannot carry. Each recent row is checked
    with the rules validate_v3 applies to a recent[] row (kind, status, total 1 or more, verified,
    started and finished, unit, soak). A row that fails is left out, never repaired. The one
    value clamped is a finished time, into [started, snapshot time]. If the current job cannot
    be carried either, the newest carriable row is shown as the job with no live detail, and
    recent[0] is that row. When the job that cannot be carried is running or queued, the public
    queue counts less that one request, so the queue still agrees with the job shown. recent[]
    stays newest first with recent[0] equal to the job and no status shown more often than the
    queue counts it. Each row left out is appended to `dropped` as rule, index, status and kind.
    The whole snapshot is refused only for what a row cannot fix, such as a malformed fleet or
    queue, and the Refused error names the failing check.
    """
    integer(data["version"], 1, 1)
    require(data["stale"] is False)
    epoch = data["generated_at"]
    integer(epoch, int(now) + MAX_FUTURE, int(now) - MAX_AGE)
    queue = select(data["queue"], states())
    check_queue(queue)
    # Primaries run side by side on x86, so more may run than the contract counts. The rest count as queued:
    # the totals hold, and the site still accepts the body. The viewer lists the ones that matter most.
    over = queue["running"] - RUNNING
    if over > 0:
        queue = dict(queue, running=RUNNING, queued=queue["queued"] + over)
    yielded = data.get("yielded", 0)
    job = data["job"]
    if job is None:
        return assemble_v3(data, epoch, now, running, queue, yielded, None, None, None, [])
    rows = carriable_rows(data, epoch, dropped)
    first = None
    try:  # the viewer's own current job, with its live detail
        row = clamp_finished(row_v3(job), epoch)
        check_row_v3(row, epoch)
        mirror = [r for i, _, r in rows if i > 0]
        return assemble_v3(data, epoch, now, running, queue, yielded, job, row, data["waves"], mirror)
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError) as error:
        first = error
        why = getattr(error, "rule", None) or getattr(error, "check", "job")
    # The current job cannot be carried. Show the newest carriable row as the job. When the
    # request left out was running or queued, the public queue stops counting it.
    current = job.get("status") if type(job) is dict else None
    adjustments = [(queue, yielded)]
    if current in ("running", "queued") and queue[current] > 0:
        less = dict(queue, **{current: queue[current] - 1})
        soak = type(job.get("soak_info")) is dict and job["soak_info"].get("yielded") is True
        adjustments.append((less, max(0, yielded - 1) if soak and current == "queued" else yielded))
    for counts, yields in adjustments:
        for start, (index, item, row) in enumerate(rows):
            try:
                doc = assemble_v3(data, epoch, now, running, counts, yields, stand_in(item, row), row, [],
                                  [r for _, _, r in rows[start + 1:]])
            except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
                continue
            return left_out(dropped, rows, start, why, job, doc)
        try:
            return left_out(dropped, rows, len(rows), why, job,
                            assemble_v3(data, epoch, now, running, counts, yields, None, None, None, []))
        except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
            continue
    raise first


def x86_totals(group):
    """Totals for the public x86 block from the viewer's x86 group, or None.

    None when the group is absent, unavailable, malformed, empty of designated hosts or breaks the
    contract's agreement rules. Host names, architectures and per-host rows never leave this function.
    """
    try:
        if type(group) is not dict or group.get("available") is not True or not group["hosts"]:
            return None
        counts = dict.fromkeys(X86_STATES, 0)
        cap = ready = 0
        ages = []
        for host in group["hosts"]:
            state = host["state"]
            require(state in counts and type(host["enabled"]) is bool)
            require((state == "disabled") != host["enabled"])
            counts[state] += 1
            if host["enabled"]:
                integer(host["slots"], SLOTS_PER_HOST, 1)
                cap += host["slots"]
                if state == "ready":
                    ready += host["slots"]
                age = host["probe_age_s"] if state != "offline" else None
                if age is not None:
                    integer(age, 2**53)
                    ages.append(min(age, MAX_PROBE_S))  # a week or older reads as a week
        enabled = sum(counts.values()) - counts["disabled"]
        probed = enabled - counts["offline"]
        oldest = max(ages) if ages and probed else None
        out = dict(hosts=counts, slots_ready=ready, slots_cap=cap, oldest_probe_s=oldest)
        check_x86(out)
        return out
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
        return None


def project_v4(data, now, running=manager_running, dropped=None):
    """Version 4 body: the version 3 body plus x86 totals. x86 trouble never fails the export.

    Rows left out, and the refusal rules, are those of project_v3.
    """
    doc = project_v3(data, now, running, dropped)
    doc["version"] = 4
    doc["x86"] = x86_totals(data.get("x86"))
    validate_v4(doc, now)
    return doc


def throughput_block(raw, utc, dropped=None, check=check_throughput):
    """The public throughput object from the viewer's hourly counts, or None.

    The block is checked with the contract's rules. One that fails, or that the viewer could not
    build, is sent as null with the failing check noted in `dropped`: it never refuses the
    snapshot. Only the check's name is noted, never data.
    """
    if raw is None:
        return None
    try:
        require(type(raw) is dict and raw.keys() == {"hour", "checked", "failed"})
        integer(raw["hour"], 4102444800)
        block = dict(hour=stamp_of(raw["hour"]), checked=list(raw["checked"]), failed=list(raw["failed"]))
        check(block, utc)
        return block
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError) as error:
        rule = getattr(error, "check", None) or type(error).__name__
        if dropped is not None:
            dropped.append(dict(rule=rule, index=0, status="unknown", kind="throughput"))
        return None


def project_v5(data, now, running=manager_running, dropped=None):
    """Version 5 body: the version 4 body plus the cluster's hourly throughput.

    Throughput trouble never fails the export: a block that cannot be carried is sent as null.
    Rows left out, and the refusal rules, are those of project_v3.
    """
    doc = project_v4(data, now, running, dropped)
    doc["version"] = 5
    doc["throughput"] = throughput_block(data.get("throughput"), moment(doc["utc"]), dropped)
    validate_v5(doc, now)
    return doc


def project_v6(data, now, running=manager_running, dropped=None):
    """Version 6 body: the version 5 body with "interrupted" rows and queue.interrupted.

    The projection runs under the v6 rules, so an interrupted job or row is carried instead of left
    out. Everything else, including the rows left out and the refusal rules, is that of project_v3.
    """
    with v6_rules():
        doc = project_v5(data, now, running, dropped)
        doc["version"] = 6
    validate_v6(doc, now)
    return doc


def stamp_at(value):
    """A source time (Unix seconds or null) as the contract's string."""
    if value is None:
        return None
    numeric(value, 4102444800)
    return stamp_of(value)


def v7_note(dropped, block, rule):
    """Record a block sent as null, or a row left out: the block and the failing check, never data."""
    if dropped is not None:
        dropped.append(dict(rule=rule, index=0, status="unknown", kind="v7:" + block))


def v7_block(dropped, name, build):
    """build(), or None. A block the cluster could not read, or that fails its rules, is null on its own."""
    try:
        return build()
    except BAD as error:
        v7_note(dropped, name, getattr(error, "check", None) or type(error).__name__)
        return None


def v7_rows(dropped, name, raw, limit, build, check, utc):
    """At most limit public rows. A row that fails is left out; if none of several survives, the block fails."""
    require(type(raw) is list)
    out = []
    for item in raw[:limit]:
        try:
            row = build(item)
            check(row, utc)
        except BAD as error:
            v7_note(dropped, name + " row", getattr(error, "check", None) or type(error).__name__)
            continue
        out.append(row)
    require(out or not raw)
    return out


def v7_latest(item):
    """The run fields shared by runs[] rows and a workload's latest run, key by key."""
    out = select(item, V7_LATEST)
    out.update(started=stamp_at(out["started"]), finished=stamp_at(out["finished"]))
    return out


def x86_v7(group):
    """Version 7's x86 block. Unlike x86_totals, which versions 4 to 6 use, none designated is an object
    of zeros: null means the group could not be read."""
    if type(group) is dict and group.get("available") is True and group.get("hosts") == []:
        return dict(hosts=dict.fromkeys(X86_STATES, 0), slots_ready=0, slots_cap=0, oldest_probe_s=None)
    return x86_totals(group)


def v7_lane_run(item, keys):
    out = titled(select(item, keys))
    out.update(started=stamp_at(out["started"]), per_hour=places2(out["per_hour"]))
    return out


def v7_lane(item, utc):
    primaries = item["primaries"]
    require(type(primaries["rows"]) is list)
    out = dict(primaries=dict(total=primaries["total"], rows=[v7_lane_run(row, V7_PRIMARY)
                                                             for row in primaries["rows"][:V7_LANE_PRIMARIES]]),
               soak=None if item["soak"] is None else v7_lane_run(item["soak"], V7_LANE_SOAK),
               next=None if item["next"] is None else titled(select(item["next"], V7_NEXT)))
    check_lane(out, utc)
    return out


def v7_counts(raw):
    out = {kind: select(raw[kind], QUEUE_V6) for kind in V7_KINDS}
    check_counts_v7(out)
    return out


def v7_soak_row(item):
    out = titled(select(item, V7_SOAK_ROW))
    require(type(out["history"]) is list)
    out["history"] = out["history"][-V7_HISTORY:]
    if out["progress"] is not None:
        out["progress"] = select(out["progress"], V7_PROGRESS)
    return out


def v7_workload_row(item):
    out = titled(select(item, V7_WORKLOAD))
    require(type(out["on"]) is list)
    out["on"] = list(out["on"])
    if out["latest"] is not None:
        out["latest"] = v7_latest(out["latest"])
    if out["soak"] is not None:
        out["soak"] = select(out["soak"], V7_WORKLOAD_SOAK)
    return out


def v7_run_row(item):
    return dict(v7_latest(item), **titled(select(item, ("on", "issue", "title"))))


def v7_soaks(raw, utc, dropped):
    out = {}
    for group in V7_GROUPS:
        rows = v7_rows(dropped, "soaks", raw[group]["rows"], V7_SOAKS, v7_soak_row, check_soak_row, utc)
        out[group] = dict(total=raw[group]["total"], rows=rows)
    check_soaks_v7(out, utc)
    return out


def v7_runs(raw, utc, dropped):
    out = dict(total=raw["total"], rows=v7_rows(dropped, "runs", raw["rows"], V7_RUNS, v7_run_row,
                                                check_run_row, utc))
    check_runs_v7(out, utc)
    return out


def v7_workloads(raw, utc, dropped):
    out = dict(total=raw["total"], counts=select(raw["counts"], V7_WORKLOAD_WORDS),
               rows=v7_rows(dropped, "workloads", raw["rows"], V7_WORKLOADS, v7_workload_row,
                            check_workload_row, utc))
    check_workloads_v7(out, utc)
    return out


def project_v7(data, now, running=manager_running, dropped=None):
    """Version 7 body from the viewer's /api/feed7. Every object is built from an explicit key list.

    The fleet and the count of open requests are required. Any other block that the viewer could not
    build, or that fails the contract's rules, is sent as null and noted in `dropped`; a row that fails
    is left out. `running` is called only when a request is open.
    """
    integer(data["version"], 1, 1)
    require(data["stale"] is False)
    epoch = data["generated_at"]
    integer(epoch, int(now) + MAX_FUTURE, int(now) - MAX_AGE)
    fleet = data["fleet"]
    public = select(fleet, ("expected", "enrolled", *STATES, "oldest_sample_s", "peak_c", "history_warnings"))
    public["holds"] = select(fleet["holds"], HOLDS)
    public["min_available_mib"] = places2(fleet["min_available_mib"])
    public["swap_mib"] = places2(fleet["swap_mib"])
    integer(data["open"], 100000)
    dispatch = "idle" if not data["open"] else "active" if running() else "paused"
    lanes = data.get("lanes")
    lanes = lanes if type(lanes) is dict else {}

    def block(name, build):
        raw = data.get(name)
        return None if raw is None else v7_block(dropped, name, lambda: build(raw))

    doc = dict(
        version=7, seq=epoch, utc=stamp_of(epoch), dispatch=dispatch, fleet=public,
        x86=x86_v7(data.get("x86")),
        throughput=throughput_block(data.get("throughput"), epoch, dropped, check_throughput_v7),
        counts=block("counts", v7_counts),
        lanes={group: None if lanes.get(group) is None else
               v7_block(dropped, "lanes." + group, lambda: v7_lane(lanes[group], epoch))
               for group in V7_GROUPS},
        soaks=block("soaks", lambda raw: v7_soaks(raw, epoch, dropped)),
        runs=block("runs", lambda raw: v7_runs(raw, epoch, dropped)),
        workloads=block("workloads", lambda raw: v7_workloads(raw, epoch, dropped)))
    validate_v7(doc, now)
    return doc


EXPORT_TIMEOUT_S = 30  # /api/status is slow when many large job files are registered; 5 s froze the feed


def export(now=None, version=1, running=manager_running, dropped=None):
    """Read only loopback. Never resolve a remote host, follow redirects or consult proxies."""
    client = http.client.HTTPConnection("127.0.0.1", 8787, timeout=EXPORT_TIMEOUT_S)
    path, limit = ("/api/feed7", MAX_LOCAL_V7) if version == 7 else ("/api/status", MAX_LOCAL)
    try:
        client.request("GET", path)
        response = client.getresponse()
        require(response.status == 200 and response.getheader("Content-Type", "").split(";")[0] == "application/json")
        raw = response.read(limit + 1)
        require(len(raw) <= limit)
    finally:
        client.close()
    data = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
    now = int(time.time()) if now is None else now
    if version == 7:
        public = project_v7(data, now, running, dropped)
    elif version == 6:
        public = project_v6(data, now, running, dropped)
    elif version == 5:
        public = project_v5(data, now, running, dropped)
    elif version == 4:
        public = project_v4(data, now, running, dropped)
    elif version == 3:
        public = project_v3(data, now, running, dropped)
    elif version == 2:
        public = project_v2(data, now, running)
    else:
        public = project(data, now)
    body = json.dumps(public, separators=(",", ":"), allow_nan=False, sort_keys=True).encode() + b"\n"
    require(decode_any(body, now) == public)
    return body


def save(body, folder, name=V1_FILE):
    """Replace one file atomically. Errors preserve the previous snapshot."""
    folder = Path(folder)
    now = int(time.time())
    doc = decode_any(body, now)
    target = folder / name
    # Serialize local producers so a slow earlier read cannot win the rename.
    directory = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(directory, fcntl.LOCK_EX)
        if target.is_symlink():
            raise ValueError("Unexpected snapshot path")
        if target.exists():
            require(target.is_file())
            with target.open("rb") as stream:
                old = decode_any(stream.read(MAX_BYTES_V7 + 1), now)
            if old == doc:
                return
            require(old["seq"] < doc["seq"] and old["utc"] < doc["utc"])
        scratch = tempfile.NamedTemporaryFile(dir=folder, delete=False)
        try:
            with scratch:
                scratch.write(body)
                scratch.flush()
                os.fsync(scratch.fileno())
            os.replace(scratch.name, target)
        finally:
            Path(scratch.name).unlink(missing_ok=True)
    finally:
        os.close(directory)


DROP_LOG_EVERY = 3600  # seconds between journal lines for the same rule, status and kind
DROP_LOG_KEEP = 64


def log(message):
    print("cluster-feed: " + message, file=sys.stderr, flush=True)


def log_dropped(dropped, folder, version, now):
    """One journal line per (rule, status, kind) left out, at most once an hour each.

    The memory is a small file in the outbox folder. No title or other row data is logged.
    """
    groups = {}
    for item in dropped:
        groups.setdefault((item["rule"], item["status"], item["kind"]), []).append(item["index"])
    if not groups:
        return
    path = None if folder is None else Path(folder) / (".row-drops-v%d.json" % version)
    seen = {}
    try:
        loaded = json.loads(path.read_text()) if path is not None else {}
        seen = {k: v for k, v in loaded.items() if type(k) is str and type(v) is int}
    except (OSError, ValueError, AttributeError):
        pass
    due = {key: rows for key, rows in groups.items() if now - seen.get("|".join(key), 0) >= DROP_LOG_EVERY}
    for (rule, status, kind), rows in sorted(due.items()):
        if kind.startswith("v7:"):
            log("%s left out rule=%s count=%d" % (kind[3:], rule, len(rows)))
        elif kind == "throughput":
            log("throughput sent as null rule=%s" % rule)
        else:
            log("row left out rule=%s status=%s kind=%s count=%d index=%s"
                % (rule, status, kind, len(rows), ",".join(str(i) for i in rows[:10])))
        seen["|".join((rule, status, kind))] = now
    if due and path is not None:
        try:
            fresh = dict(sorted(seen.items(), key=lambda kv: kv[1])[-DROP_LOG_KEEP:])
            scratch = path.with_name(path.name + ".tmp")
            scratch.write_text(json.dumps(fresh))
            os.replace(scratch, path)
        except OSError:
            pass


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", type=int, choices=(1, 2, 3, 4, 5, 6, 7), default=1,
                        help="schema version to write (default 1)")
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--outbox", type=Path, metavar="DIR",
                         help="atomically replace DIR/cluster-watch.json (DIR/cluster-watch-v2.json "
                              "for --version 2, DIR/cluster-watch-v3.json for --version 3, DIR/cluster-watch-v4.json for --version 4, DIR/cluster-watch-v5.json for --version 5, DIR/cluster-watch-v6.json for --version 6, DIR/cluster-watch-v7.json for --version 7) on a "
                              "successful export")
    actions.add_argument("--check", action="store_true",
                         help="check a snapshot on standard input without contacting the viewer")
    args = parser.parse_args()
    try:
        if args.check:
            doc = decode_any(sys.stdin.buffer.read(MAX_BYTES_V7 + 1), int(time.time()))
            print("Valid Cluster watch v%d snapshot." % doc["version"])
            return
        dropped = []
        try:
            body = export(version=args.version, dropped=dropped)
        finally:
            log_dropped(dropped, args.outbox, args.version, int(time.time()))
        if args.outbox is None:
            sys.stdout.buffer.write(body)
        else:
            save(body, args.outbox, FILES[args.version])
    except (OSError, http.client.HTTPException, ValueError, TypeError, KeyError,
            OverflowError, RecursionError, IndexError, subprocess.SubprocessError) as error:
        # Name the rule that refused, never the data it refused.
        log("export refused check=%s error=%s" % (getattr(error, "rule", None) or getattr(error, "check", "none"),
                                                type(error).__name__))
        sys.exit("Cluster watch export unavailable. Keep the last valid snapshot.")


if __name__ == "__main__":
    main()

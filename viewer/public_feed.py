#!/usr/bin/env python3
"""Build a bounded Cluster watch snapshot from the local, read-only viewer."""
import argparse
import calendar
import datetime as dt
import fcntl
import http.client
import json
import math
import os
from pathlib import Path
import re
import sys
import tempfile
import time

MAX_BYTES = 4096
MAX_AGE = 300  # Refuse to manufacture a fresh export from a stale local source.
MAX_FUTURE = 600
MAX_BOARDS = 1000
STATES = ("ready", "held", "offline", "pending", "drained")
HOLDS = ("power", "temperature", "swap", "memory", "other")
QUEUE = ("running", "queued", "completed", "failed")
KINDS = {(6, "bases"): "matrix", (5, "cases"): "replay", (None, "tasks"): "synthetic"}
WAVS = {"matrix": 6, "replay": 1, "synthetic": None}
STAMP = "%Y-%m-%dT%H:%M:%SZ"


def require(ok):
    if not ok:
        raise ValueError("Invalid Cluster watch snapshot")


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


def validate(doc, now):
    """Check a v1 snapshot before replacing the last good public copy."""
    exact(doc, ("version", "seq", "utc", "fleet", "queue", "job"))
    integer(doc["seq"], 2**53 - 1, 1)
    integer(doc["version"], 1, 1)
    stamp = doc["utc"]
    require(type(stamp) is str and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", stamp))
    epoch = calendar.timegm(dt.datetime.strptime(stamp, STAMP).timetuple())
    require(epoch <= now + MAX_FUTURE)

    f = doc["fleet"]
    exact(f, (*STATES, "expected", "enrolled", "holds", "peak_c", "oldest_sample_s"))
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

    q = doc["queue"]
    exact(q, QUEUE)
    for state in QUEUE:
        integer(q[state], 100000)
    j = doc["job"]
    if j is None:
        return
    exact(j, ("kind", "status", "verified", "total", "assigned", "received",
              "waveforms", "records", "last_wave"))
    require(type(j["kind"]) is str and j["kind"] in WAVS)
    require(type(j["status"]) is str and j["status"] in QUEUE)
    multiplier = WAVS[j["kind"]]
    integer(j["total"], 100000, 1)
    integer(j["verified"], j["total"])
    integer(j["assigned"], f["expected"])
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
        integer(w["accepted"], f["expected"])
        if w["seconds"] is not None:
            numeric(w["seconds"], 604800)
            require(w["seconds"] > 0)
        temperature(w["peak_c"], 1)


def decode(body, now):
    """Validate the wire format, including duplicate keys and the byte limit."""
    require(type(body) is bytes and 0 < len(body) <= MAX_BYTES)
    try:
        doc = json.loads(body.decode("utf-8"), object_pairs_hook=unique)
        validate(doc, now)
        return doc
    except (ValueError, TypeError, OverflowError, RecursionError):
        raise ValueError("Invalid Cluster watch snapshot") from None


def select(row, keys):
    return {key: row[key] for key in keys}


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
    job = data["job"]
    if job is not None:
        require(job["issue"] is None or type(job["issue"]) is int)
        kind = KINDS[(job["issue"], job["unit"])]
        out = select(job, ("status", "total", "assigned", "received", "waveforms", "records"))
        out.update(kind=kind, verified=job["completed"], last_wave=None)
        if kind == "matrix" and data["waves"]:
            out["last_wave"] = select(data["waves"][-1], ("accepted", "seconds", "peak_c"))
        doc["job"] = out
    validate(doc, now)
    # The local controller has one FIFO. Refuse mixed snapshots during a transition.
    q, j = doc["queue"], doc["job"]
    require(q["running"] <= 1)
    if j is None:
        require(not any(q.values()))
    else:
        require(q[j["status"]] > 0)
        if q["running"] or q["queued"]:
            require(j["status"] == ("running" if q["running"] else "queued"))
        require(j["status"] == "running" or j["assigned"] == 0)
        require(j["status"] != "queued" or j["verified"] == 0)
        require(j["verified"] + j["assigned"] <= j["total"])
    return doc


def export(now=None):
    """Read only loopback. Never resolve a remote host, follow redirects or consult proxies."""
    client = http.client.HTTPConnection("127.0.0.1", 8787, timeout=5)
    try:
        client.request("GET", "/api/status")
        response = client.getresponse()
        require(response.status == 200 and response.getheader("Content-Type", "").split(";")[0] == "application/json")
        raw = response.read(65537)
        require(len(raw) <= 65536)
    finally:
        client.close()
    data = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
    now = int(time.time()) if now is None else now
    public = project(data, now)
    body = json.dumps(public, separators=(",", ":"), allow_nan=False, sort_keys=True).encode() + b"\n"
    require(decode(body, now) == public)
    return body


def save(body, folder):
    """Replace one file atomically. Errors preserve the previous snapshot."""
    folder = Path(folder)
    now = int(time.time())
    doc = decode(body, now)
    target = folder / "cluster-watch.json"
    # Serialize local producers so a slow earlier read cannot win the rename.
    directory = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(directory, fcntl.LOCK_EX)
        if target.is_symlink():
            raise ValueError("Unexpected snapshot path")
        if target.exists():
            require(target.is_file())
            with target.open("rb") as stream:
                old = decode(stream.read(MAX_BYTES + 1), now)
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--outbox", type=Path, metavar="DIR",
                         help="atomically replace DIR/cluster-watch.json on a successful export")
    actions.add_argument("--check", action="store_true",
                         help="check a snapshot on standard input without contacting the viewer")
    args = parser.parse_args()
    try:
        if args.check:
            decode(sys.stdin.buffer.read(MAX_BYTES + 1), int(time.time()))
            print("Valid Cluster watch v1 snapshot.")
            return
        body = export()
        if args.outbox is None:
            sys.stdout.buffer.write(body)
        else:
            save(body, args.outbox)
    except (OSError, http.client.HTTPException, ValueError, TypeError, KeyError,
            OverflowError, RecursionError, IndexError):
        sys.exit("Cluster watch export unavailable. Keep the last valid snapshot.")


if __name__ == "__main__":
    main()

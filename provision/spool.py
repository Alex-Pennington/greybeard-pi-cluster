"""Persistent, controller-local FIFO for the reviewed campaigns."""
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import time

from inventory import POOL, atomic
import functools

import general_job
import kg7hf
import matrix_job

HERE = Path(__file__).resolve().parent
REQUEST = re.compile(r"\d{19}-[a-f0-9]{12}")
DONE = {"completed", "failed"}
SYNTHETIC = "synthetic-BPSK-AWGN-1024-v1"


def build(policy):
    h = hashlib.sha256(policy.encode())
    for name in ("campaign.py", "transport.py", "remote.py", "batch.py",
                 "../reference/pilot.py", "../reference/audit.py"):
        h.update(hashlib.sha256((HERE / name).read_bytes()).digest())
    return h.hexdigest()


def ids():
    return sorted(p.name for p in (POOL / "requests").glob("*")
                  if REQUEST.fullmatch(p.name) and (p / "job").is_file())


def path(identifier):
    if not REQUEST.fullmatch(identifier):
        raise ValueError("Invalid request ID")
    return POOL / "requests" / identifier


def get(identifier):
    item = json.loads((path(identifier) / "job").read_bytes())
    if item["id"] != identifier:
        raise ValueError("Request identity changed")
    return item


def save(job):
    atomic(path(job["id"]) / "job", json.dumps(job, indent=2))


def report(identifier):
    job = get(identifier)
    public = {field: job[field] for field in ("id", "status", "attempts", "created", "workload")}
    if job.get("runner") == "general" and job["attempts"]:
        progress = POOL / "jobs" / (identifier + "-" + str(job["attempts"])) / "progress"
        if progress.is_file():
            public["progress"] = json.loads(progress.read_bytes())
    if job["workload"] == matrix_job.WORKLOAD and job["attempts"]:
        progress = POOL / "jobs" / (identifier + "-1") / "progress"
        if progress.is_file():
            public["progress"] = json.loads(progress.read_bytes())
    if job.get("failure"):
        public["failure"] = job["failure"]
    if job["status"] == "completed":
        summary = json.loads((path(identifier) / "result").read_bytes())
        summary.pop("manifest", None)
        public["result"] = summary
    return public


def enqueue(policy, issue=None, workload=None):
    extra = {}
    if workload is not None:
        if issue is not None:
            raise ValueError("Choose an issue or a workload")
        pin = general_job.fingerprint(policy, workload)
        extra = dict(runner="general")
    elif issue is None:
        workload, pin = SYNTHETIC, build(policy)
    elif issue == 5:
        workload, pin = kg7hf.WORKLOAD, kg7hf.fingerprint(policy)
    elif issue == 6:
        workload, pin = matrix_job.WORKLOAD, matrix_job.fingerprint(policy)
    else:
        raise ValueError("No reviewed runner for issue")
    parent = POOL / "requests"
    parent.mkdir(mode=0o700, exist_ok=True)
    identifier = str(time.time_ns()) + "-" + secrets.token_hex(6)
    path(identifier).mkdir(mode=0o700)
    save(dict(id=identifier, status="queued", created=time.time(), build=pin,
              attempts=0, workload=workload, **extra))
    return report(identifier)


def next_job():
    for key in ids():
        item = get(key)
        if item["status"] not in DONE:
            return item
    return None


def publish(job, folder):
    """A terminal result is the immutable winner for this request."""
    result = path(job["id"]) / "result"
    source = folder / "summary"
    summary = json.loads(source.read_bytes())
    if job.get("runner") == "general":
        general_job.validate(summary, job["workload"])
    elif job["workload"] == kg7hf.WORKLOAD:
        kg7hf.validate(summary)
    elif job["workload"] == matrix_job.WORKLOAD:
        matrix_job.validate(summary)
    elif (job["workload"] != SYNTHETIC or summary["accepted"] != 1024
          or summary["streams"] != 2048 or summary["missing"] or summary["scheduled_workers"] < 2):
        raise ValueError("Insufficient acceptance evidence")
    try:
        os.link(source, result)
    except FileExistsError:
        if not os.path.samefile(source, result):
            raise ValueError("Conflicting completed request") from None
    job.update(status="completed", finished=time.time())
    save(job)


def consume(policy, state, audit, run):
    """Called under the workload lock. No request can choose code or a target."""
    job = next_job()
    if not job:
        return
    key = job["id"]
    if job["status"] == "running":
        # A previous controller instance released the lock before returning a verdict.
        prior = POOL / "jobs" / (key + "-" + str(job["attempts"]))
        if (prior / "summary").is_file():
            publish(job, prior)
            return
    general = job.get("runner") == "general"
    matrix = job["workload"] == matrix_job.WORKLOAD and not general
    replay = job["workload"] == kg7hf.WORKLOAD and not general
    try:
        pin = (general_job.fingerprint(policy, job["workload"]) if general else
               matrix_job.fingerprint(policy) if matrix else
               kg7hf.fingerprint(policy) if replay else build(policy))
    except (OSError, ValueError, KeyError):
        pin = None
    known = general or job["workload"] in (SYNTHETIC, kg7hf.WORKLOAD, matrix_job.WORKLOAD)
    if not pin or job["build"] != pin or not known:
        job.update(status="failed", failure="reviewed build changed")
        save(job)
        return
    if job["attempts"] >= 3:
        job.update(status="failed", failure="controller restart limit")
        save(job)
        return
    ready = sum(s == "ready" for s, _ in state.values())
    if replay:
        if ready < 8 or ready != len(state):
            return
        run = kg7hf.submit
    elif ready < 2:
        return
    if matrix:
        run = matrix_job.submit
    if general:
        run = functools.partial(general_job.submit, name=job["workload"])
    waves = matrix or general
    if not waves or job["status"] != "running":
        job.update(status="running", attempts=job["attempts"]+1, started=time.time())
        save(job)
    folder = POOL / "jobs" / (key + "-" + str(job["attempts"]))
    try:
        result = run(state, audit, folder_name=folder.name)
        if waves and result is None:
            return  # Resume at the next wave with the same private ledger.
        publish(job, folder)
    except Exception as error:
        job.update(status="failed", failure=type(error).__name__, finished=time.time())
        save(job)
        raise

"""The Workloads tab (/api/workloads): one row per workload, with a computed disposition.

Served on its own endpoint, never inside /api/status, so the public feed cannot carry it. server.py calls
snapshot(server) from workloads_snapshot(); every rule lives here, and what the reviewer, autoqueue and git know is
read by workload_sources.py. Local files only, read-only, no network. Three jobs run in a background thread so a
build never waits for them: hashing an x86 bundle's manifest (to say which x86 hosts hold it), reading git, and the
optional `claude agents --json` liveness listing.

The full set of workloads is the union of: the registry (provision/registry.json), every workloads/PROJECT/JOB
folder with a job.yaml, every workload a request record names (spool.ids/get), every soaks.json entry,
the special kinds the viewer knows (issue 5, issue 6, the synthetic control) and every name in the owner
ledger (local/controller/workloads.json, provision/workload_ledger.py).

Dispositions, first match wins (see disposition()):

  retired             the ledger marks it retired, or it has primary history and is no longer registered
  running             its latest primary request is running
  queued              its latest primary request is queued
  blocked             the ledger holds a blocker note (the note is the reason)
  completed           its latest primary completed under the current pin (soaking or idle)
  failed-awaiting-fix its latest primary failed under the current pin: no newer pin yet
  not-submitted       the pin moved since the latest primary finished, and the new pin is not enqueued
  blocked             its latest primary was interrupted and nothing requeued it
  blocked             a detected problem: the job file differs from its pin, the bundle is not staged on
                      the controller or on any x86 host, or an arm64 job needs network: loopback
  not-submitted       registered and never enqueued
  under-review        in workloads/ (or a ledger PR) and not registered
  blocked             soaks.json names it and it is in neither the registry nor workloads/

"Needs a poke": a failed-awaiting-fix, blocked or not-submitted row older than POKE_AFTER_S (24 h), or a
row whose owner has gone quiet: a claude owner on this host whose session is not live, or no ledger update
and no request activity for QUIET_AFTER_S (3 days), for any row that is not completed, retired, running or
queued.

What the page shows first is `stage` and `state`, one short line for a reader who knows no internals:

  review    a pull request that is not decided yet, or an under-review workload
  queued    approved and on its way to the queue, or queued; also an x86 primary with no task out while no x86 host
            is ready, whatever its request says
  running   its latest primary is running
  look      sent back, failed, blocked, not submitted, or in need of a poke
  finished  completed or retired

A pull request has rows of its own (kind "submission", one per job in it) until its workload can stand for it:
submission_rows(). One that was sent back shows only while the reviewer's list says that it is open. A workload with
no request yet takes the facts of its pull request into its own row; a registered one only those of the pull request
that registered it. A job in workloads/ that is not registered, with no such pull request and no ticket, needs a look.

The public feed's version 7 (feed7_view.py) reads this body too: `pr` stays the ledger's number, and `problems` holds only
what must stop the feed's list. The pull request that a job came with is `pull`, and the other sources' problems are
`notices`.
"""
import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import threading
import time
import zipfile

import general_job
import spool
import workload_ledger
import workload_sources as sources

VERSION = 1
POKE_AFTER_S = 24 * 3600      # failed-awaiting-fix, blocked or not-submitted for this long needs a poke
QUIET_AFTER_S = 3 * 24 * 3600  # no ledger update and no request activity for this long: the owner is quiet
POKE = ("failed-awaiting-fix", "blocked", "not-submitted")
SETTLED = ("completed", "retired", "running", "queued")   # an owner of these is never "quiet"
ORDER = ("running", "queued", "failed-awaiting-fix", "blocked", "not-submitted", "under-review", "completed",
         "retired")
STAGES = ("review", "queued", "running", "look", "finished")
NEVER_QUEUED_S = 3600             # merged this long ago and still without a ticket: somebody has to look
ROLES = ("tyr", "ymir", "sindri", "codex")     # agent sessions are named ROLE-what-they-do
PLAIN = {                         # checks() in words for a reader who knows no internals
    "job.yaml missing from workloads/": "its job file is missing",
    "job.yaml differs from its registered pin": "its job file is not the one that was approved",
    "bundle not staged on the controller": "its program files are not on the controller",
    "bundle not staged on any x86 host": "its program files are on no x86 host",
    "arm64 needs network: loopback": "it needs local network access, which a Pi does not give"}
ROWS = 500
SKIP = {"_template", "reviews"}   # workloads/ folders that hold no workload
JOB_MAX = 8 * 1024 * 1024         # a larger job.yaml is not read for facts
LIVENESS_EVERY_S = 60
LIVENESS_TIMEOUT_S = 3
LIVENESS_MAX = 1 << 20
SPECIAL = {}                      # filled from server.JOBS at the first build: workload -> kind

# job.yaml facts without a YAML parse (a 4,752-task file takes about a second to parse).
TARGET_ARCH = re.compile(rb"^target:[ \t]*\r?\n(?:[ \t]+[^\n]*\n)*?[ \t]+architecture:[ \t]*['\"]?([A-Za-z0-9_]+)",
                         re.M)
BUNDLE_SHA = re.compile(rb"^bundle:[ \t]*\r?\n(?:[ \t]+[^\n]*\n)*?[ \t]+sha256:[ \t]*['\"]?([0-9a-f]{64})", re.M)
LOOPBACK = re.compile(rb"\bnetwork:[ \t]*['\"]?loopback\b")

_lock = threading.Lock()
_facts = {}       # job.yaml path -> (stat key, facts)
_shown = {}       # request id -> (record stat key, progress) for finished requests
_digests = {}     # (zip stat key, pin) -> x86 bundle manifest digest, or None when it cannot be made
_pending = set()  # digest keys the background thread still has to make
_live = dict(checked=None, names=None, reason="not checked yet", running=False)


def stat_key(path):
    try:
        info = Path(path).stat()
    except OSError:
        return None
    return (info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def short(pin):
    return pin[:12] if isinstance(pin, str) else None


def stamp(value):
    return value if type(value) in (int, float) and 0 < value < 4102444800 else None


def day_start(text):
    """The UNIX time of a ledger YYYY-MM-DD date at 00:00 UTC, or None."""
    try:
        d = datetime.date.fromisoformat(text)
    except (TypeError, ValueError):
        return None
    return int(datetime.datetime(d.year, d.month, d.day, tzinfo=datetime.timezone.utc).timestamp())


def ago(seconds):
    seconds = int(seconds)
    if seconds < 3600:
        return "%d m" % (seconds // 60)
    if seconds < 86400:
        return "%d h" % (seconds // 3600)
    return "%d d %d h" % (seconds // 86400, seconds // 3600 % 24)


def when(t):
    return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(t)) if stamp(t) else "an unknown time"


# ---- the union ------------------------------------------------------------------------------------------
def job_facts(path):
    """{sha, arch, bundle, loopback, mtime} of one job.yaml, cached by its stat identity, or None."""
    key = stat_key(path)
    if key is None:
        return None
    known = _facts.get(str(path))
    if known is not None and known[0] == key:
        return known[1]
    try:
        if Path(path).is_symlink() or key[1] > JOB_MAX:
            return None
        raw = Path(path).read_bytes()
    except OSError:
        return None
    arch = TARGET_ARCH.search(raw)
    bundle = BUNDLE_SHA.search(raw)
    facts = dict(sha=hashlib.sha256(raw).hexdigest(),
                 arch=arch.group(1).decode() if arch else general_job.ARM64,
                 bundle=bundle.group(1).decode() if bundle else None,
                 loopback=bool(LOOPBACK.search(raw)), mtime=int(key[2] // 10**9))
    _facts[str(path)] = (key, facts)
    return facts


def folders():
    """{name: job.yaml path} for every workloads/PROJECT/JOB folder that holds a job.yaml."""
    out = {}
    root = Path(general_job.WORKLOADS)
    try:
        projects = sorted(p for p in root.iterdir() if p.is_dir() and not p.is_symlink() and p.name not in SKIP)
    except OSError:
        return out
    for project in projects:
        try:
            jobs = sorted(j for j in project.iterdir() if j.is_dir() and not j.is_symlink())
        except OSError:
            continue
        for job in jobs:
            name = project.name + "/" + job.name
            if general_job.NAME.fullmatch(name) and (job / "job.yaml").is_file():
                out[name] = job / "job.yaml"
    return out


def registry():
    """(registry, problem). A bad file approves nothing, as general_job.Registry has it."""
    try:
        return dict(general_job.REGISTRY.items()), None
    except general_job.RegistryError as error:
        return {}, str(error)


def records():
    """Every readable request record, oldest first. spool.ids/get, never ./fleet jobs (which truncates)."""
    out = []
    for identifier in spool.ids():
        try:
            item = spool.get(identifier)
        except Exception:  # noqa: BLE001  an unreadable record names no workload
            continue
        if isinstance(item, dict) and isinstance(item.get("workload"), str):
            out.append(item)
    return out


def union(reg, dirs, jobs, soaks, special, ledger):
    """The sorted, deduplicated set of workload names from every source."""
    names = set(reg) | set(dirs) | set(special) | set(ledger)
    names |= {item["workload"] for item in jobs}
    names |= {entry["workload"] for entry in soaks if isinstance(entry.get("workload"), str)}
    return sorted(name for name in names if isinstance(name, str) and name and len(name) <= 120)


# ---- request facts --------------------------------------------------------------------------------------
def general_counts(item):
    """(completed, total) of a general request from its own files, without parsing its job file.

    A completed request reads its result; any other reads its last attempt's progress file and counts
    the receipts in accepted/, as describe() does. (None, None) when they cannot be read."""
    try:
        if item.get("status") == "completed":
            result = json.loads((spool.path(item["id"]) / "result").read_bytes())
            return result.get("accepted"), result.get("tasks")
        attempt = item.get("attempts")
        if type(attempt) is not int or not 0 < attempt <= 3:
            return 0, None
        root = spool.POOL / "jobs" / ("%s-%d" % (item["id"], attempt))
        if root.is_symlink():
            return None, None
        total = None
        if (root / "progress").is_file():
            total = json.loads((root / "progress").read_bytes()).get("total")
        done = 0
        with os.scandir(root / "accepted") as entries:
            for entry in entries:
                done += entry.name.endswith(".zip") and entry.is_file(follow_symlinks=False)
        return done, total if type(total) is int else None
    except (OSError, ValueError, AttributeError, TypeError):
        return None, None


def progress(server, item):
    """{status, soak, soak_pass, completed, total, unit, started, finished, failure, lane} of one request.

    A general request is read from its own files (general_counts); describe() would parse its job file. The
    special kinds go through describe(), which parses nothing for them."""
    key = None
    if item.get("status") in spool.DONE:
        key = stat_key(spool.path(item["id"]) / "job")
        known = _shown.get(item["id"])
        if known is not None and known[0] == key:
            return known[1]
    status = server.run_status(item) if "status" in item else "unreadable"
    finished = stamp(item.get("finished"))
    if finished is None and item.get("status") in spool.DONE:
        finished = server.last_changed(item)
    if item.get("runner") == "general":
        completed, total = general_counts(item)
        unit = "tasks"
    else:
        try:
            shown = server.describe(item)[0]
        except Exception:  # noqa: BLE001  one bad request leaves its row
            shown = {}
        completed, total, unit = shown.get("completed"), shown.get("total"), shown.get("unit")
    failure = item.get("failure")
    out = dict(status=status, soak=bool(item.get("soak")),
               soak_pass=item.get("soak_pass") if type(item.get("soak_pass")) is int else None,
               completed=completed if type(completed) is int else None,
               total=total if type(total) is int else None, unit=unit,
               started=stamp(item.get("started")), finished=finished,
               failure=failure[:120] if isinstance(failure, str) and status != "completed" else None,
               lane=item.get("lane") if item.get("lane") in spool.LANES else None,
               created=stamp(item.get("created")),
               manifest=item.get("manifest") if isinstance(item.get("manifest"), str) else None,
               changed=server.last_changed(item))
    doing = server.activity(item) if status == "running" else None
    if doing:
        out["activity"] = doing
    if key is not None:
        _shown[item["id"]] = (key, out)
    return out


def public(fact):
    """A request's facts for the page: the internal fields dropped."""
    if fact is None:
        return None
    return {k: v for k, v in fact.items() if k not in ("manifest", "changed", "created")}


# ---- x86 hosts and bundles ------------------------------------------------------------------------------
def x86_hosts_staged():
    """{host name: set of manifest digests its role receipt lists} for every enabled x86 host, or None."""
    try:
        import x86
        import x86_hosts
        out = {}
        for rec in x86_hosts.enabled():
            receipt = x86.read(x86.base() / "managed" / (rec["name"] + ".json"))
            bundles = receipt.get("bundles", ()) if isinstance(receipt, dict) else ()
            out[rec["name"]] = {b for b in bundles if isinstance(b, str)} if isinstance(bundles, list) else set()
        return out
    except Exception:  # noqa: BLE001  x86 evidence is optional on this tab
        return None


def manifest_digest(archive, binaries):
    """x86_general.manifest()'s SHA-256, streamed: no file is held in memory. None when not a valid bundle."""
    import x86_general
    files = []
    try:
        with zipfile.ZipFile(archive) as z:
            for info in z.infolist():
                if info.is_dir() or not x86_general.path_ok(info.filename):
                    return None
                h = hashlib.sha256()
                with z.open(info) as stream:
                    for block in iter(lambda: stream.read(1 << 20), b""):
                        h.update(block)
                files.append(dict(path=info.filename, sha256=h.hexdigest(),
                                  mode=x86_general.EXECUTABLE if info.filename in binaries else x86_general.DATA))
    except (OSError, zipfile.BadZipFile, ValueError, RuntimeError):
        return None
    files.sort(key=lambda f: f["path"])
    return hashlib.sha256(x86_general.canonical(dict(files=files))).hexdigest()


def _make_digests():
    while True:
        with _lock:
            if not _pending:
                return
            key = next(iter(_pending))
        zip_path, name, pin = key[1], key[2], key[3]
        digest = None
        try:
            spec, current = general_job.approved(name)
            if current == pin:
                digest = manifest_digest(zip_path, spec["build"]["binaries"])
        except Exception:  # noqa: BLE001
            digest = None
        with _lock:
            _digests[key] = digest
            _pending.discard(key)


def bundle_digest(name, pin, zip_path, background=True):
    """(digest or None, pending). The digest is made once per staged ZIP, off the request path."""
    key = (stat_key(zip_path), str(zip_path), name, pin)
    with _lock:
        if key in _digests:
            return _digests[key], False
        if background:
            if key not in _pending:
                _pending.add(key)
                if len(_pending) == 1:
                    threading.Thread(target=_make_digests, name="workload-digests", daemon=True).start()
            return None, True
        _pending.add(key)
    _make_digests()
    with _lock:
        return _digests.get(key), False


# ---- liveness -------------------------------------------------------------------------------------------
def this_host():
    return socket.gethostname().split(".")[0].lower()


def claude_path():
    found = shutil.which("claude")
    if found:
        return found
    for candidate in (Path.home() / ".local/lib/ccd-shim/bin/claude", Path.home() / ".local/bin/claude"):
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


def list_sessions():
    """{session name: state} from `claude agents --json` (active sessions on this host), or a reason string."""
    program = claude_path()
    if program is None:
        return "no claude CLI on this host"
    try:
        done = subprocess.run([program, "agents", "--json"], stdin=subprocess.DEVNULL, capture_output=True,
                              timeout=LIVENESS_TIMEOUT_S, check=False)
    except (OSError, subprocess.SubprocessError) as error:
        return "claude agents --json failed: " + type(error).__name__
    if done.returncode != 0 or len(done.stdout) > LIVENESS_MAX:
        return "claude agents --json exited %d" % done.returncode
    try:
        data = json.loads(done.stdout)
    except ValueError:
        return "claude agents --json printed no JSON"
    if not isinstance(data, list):
        return "claude agents --json printed no list"
    out = {}
    for row in data:
        if isinstance(row, dict) and isinstance(row.get("name"), str):
            state = row.get("status") if isinstance(row.get("status"), str) else row.get("state")
            out[row["name"][:120]] = state[:20] if isinstance(state, str) else None
    return out


def _probe():
    result = list_sessions()
    with _lock:
        _live.update(checked=time.time(), running=False,
                     names=result if isinstance(result, dict) else None,
                     reason=None if isinstance(result, dict) else result)


def sessions(wanted, background=True):
    """(names or None, reason, checked). Probed at most every LIVENESS_EVERY_S, only when a row wants it."""
    with _lock:
        due = wanted and not _live["running"] and (
            _live["checked"] is None or time.time() - _live["checked"] >= LIVENESS_EVERY_S)
        if due:
            _live["running"] = True
    if due:
        if background:
            threading.Thread(target=_probe, name="workload-liveness", daemon=True).start()
        else:
            _probe()
    with _lock:
        return _live["names"], _live["reason"], _live["checked"]


# ---- the rules ------------------------------------------------------------------------------------------
def disposition(w):
    """(disposition, reason, since) for one workload. w is the dict row() builds; every rule reads only it.

    since is when the row entered this state as far as the evidence shows, or None."""
    led = w["ledger"]
    primary, pin, kind = w["primary"], w["pin"], w["kind"]
    general = kind == "general"
    soak_text = ""
    if w["soaks"]:
        soak_text = "; soak " + w["soaks"][0]["state"]
    if led.get("retired"):
        return "retired", led["retired"], day_start(led.get("retired_date"))
    if general and not w["registered"] and primary is not None:
        return "retired", "no longer in the registry", primary["finished"] or primary["changed"]
    if primary is not None and primary["status"] == "running":
        done = primary["completed"]
        total = primary["total"]
        text = "primary running" + (", %s of %s" % (done, total) if total else "")
        return "running", text, primary["started"]
    if primary is not None and primary["status"] == "queued":
        extra = "".join("; " + c for c in w["checks"])
        return "queued", "primary queued" + extra, primary["created"]
    if led.get("blocker"):
        return "blocked", led["blocker"], day_start(led.get("blocker_date")) or led.get("updated")
    ended = None if primary is None else (primary["finished"] or primary["changed"])
    moved = (general and primary is not None and primary["manifest"] is not None and pin is not None
             and primary["manifest"] != pin)
    if primary is not None and primary["status"] == "completed" and not moved:
        live = next((s for s in w["soaks"] if s["position"] == "running"), None)
        if live is not None:
            tail = "; soak pass running"
        elif w["soaks"]:
            tail = soak_text
        else:
            tail = "; no soak nominated" if general else ""
        return "completed", "primary completed " + when(ended) + tail, ended
    if moved:
        return ("not-submitted", "re-pinned since the last primary (%s, %s); the new pin is not enqueued"
                % (primary["status"], short(primary["manifest"])), ended)
    if primary is not None and primary["status"] == "failed":
        why = primary["failure"] or "no reason recorded"
        return "failed-awaiting-fix", "last primary failed: %s (%s); no newer pin" % (why, when(ended)), ended
    if primary is not None and primary["status"] == "interrupted":
        why = primary["failure"] or "no reason recorded"
        tail = "; soak awaiting a completed primary" if w["soaks"] else ""
        return "blocked", "last primary interrupted: %s (%s); not requeued%s" % (why, when(ended), tail), ended
    if primary is not None:
        return "blocked", "latest primary record is unreadable", ended
    since = w["file_mtime"] or led.get("updated")
    if w["checks"]:
        return "blocked", "; ".join(w["checks"]), since
    if w["registered"]:
        tail = "; soak nominated, awaiting a completed primary" if w["soaks"] else ""
        return "not-submitted", "registered, never enqueued" + tail, since
    if w["in_dir"]:
        tail = " (PR #%d)" % led["pr"] if led.get("pr") else ""
        return "under-review", "in workloads/, not registered" + tail, since
    if led.get("pr"):
        return "under-review", "PR #%d, not registered" % led["pr"], since
    if w["soaks"]:
        return "blocked", "soaks.json names a workload that is not registered", since
    if not general:
        return "not-submitted", "never requested", since
    return "under-review", "ledger entry only: not in workloads/ or the registry", since


def checks(w):
    """Problems a registered general workload has that would stop or stall its primary. Detected, not noted."""
    out = []
    if w["kind"] != "general" or not w["registered"]:
        return out
    if w["file_sha"] is None:
        out.append("job.yaml missing from workloads/")
    elif w["file_sha"] != w["pin"]:
        out.append("job.yaml differs from its registered pin")
    if w["bundle"]["staged"] is False:
        out.append("bundle not staged on the controller")
    hosts = w["bundle"]["hosts"]
    if general_job.X86 in w["lanes"] and w["bundle"]["staged"] and hosts is not None and not any(hosts.values()):
        out.append("bundle not staged on any x86 host")
    if general_job.ARM64 in w["lanes"] and w["loopback"]:
        out.append("arm64 needs network: loopback")
    return out


def poke(w, now):
    """(needs a poke, reason). The threshold rules are in the module docstring."""
    reasons = []
    since = w["since"]
    if w["disposition"] in POKE and since is not None and now - since >= POKE_AFTER_S:
        reasons.append("%s for %s" % (w["disposition"], ago(now - since)))
    owner = w["owner"]
    if owner["agent"] and w["disposition"] not in SETTLED:
        if owner["live"] is False:
            reasons.append("owner session not live")
        else:
            heard = max([t for t in (w["ledger"].get("updated"), w["activity"]) if t] or [0])
            if heard and now - heard >= QUIET_AFTER_S:
                reasons.append("no word from the owner for " + ago(now - heard))
    return bool(reasons), "; ".join(reasons) or None


# ---- what the page shows first ----------------------------------------------------------------------------
def clock(t, now):
    """"today 08:51" or "28 Dec 23:20", in UTC, which the page says once."""
    if not stamp(t):
        return "at an unknown time"
    then, today = time.gmtime(t), time.gmtime(now)
    if then[:3] == today[:3]:
        return time.strftime("today %H:%M", then)
    year = "" if then.tm_year == today.tm_year else " %d" % then.tm_year
    return "%d %s%s %s" % (then.tm_mday, time.strftime("%b", then), year, time.strftime("%H:%M", then))


def short_line(text, limit=140):
    return text if len(text) <= limit else text[:limit - 3].rstrip() + "..."


def share(fact):
    """"127 of 251" of a request, or None."""
    done, total = fact.get("completed"), fact.get("total")
    return "{:,} of {:,}".format(done, total) if done is not None and total else None


def x86_power():
    """("ready", "off", "held" or None, problem) of the x86 hosts, from stored evidence. "off": no host answers."""
    try:
        import x86
        found = [status for status, *_ in x86.state().values()]
    except Exception as error:  # noqa: BLE001  x86 evidence is optional on this tab
        return None, "the x86 hosts' state cannot be read (%s)" % type(error).__name__
    if "ready" in found:
        return "ready", None
    return ("off" if found and set(found) <= {"offline", "disabled"} else "held"), None


def x86_waits(w, power):
    """The line of an x86 primary that cannot run now, or None."""
    primary = w["primary"]
    if power not in ("off", "held") or primary is None or primary["lane"] != general_job.X86:
        return None
    doing = primary.get("activity") or {}       # none when it cannot be read: then nothing shows a task out
    if primary["status"] != "queued" and not (primary["status"] == "running" and doing.get("state") in (None, "waiting")):
        return None
    done = share(primary)
    return ("Waiting for the x86 cluster, which is off" if power == "off" else "Waiting: no x86 host is ready") + (
        " (%s done)" % done if done else "")


def ended_badly(primary):
    done, why = share(primary), primary["failure"] or "no reason recorded"
    if primary["status"] == "failed":
        return "Failed%s: %s" % (" at " + done if done else "", why)
    if why == "operator stop":
        return "Stopped by the operator" + (" at " + done if done else "")
    return "Stopped%s: %s" % (" at " + done if done else "", why)


def ticket_line(ticket, facts):
    """(stage, state) of a workload that has a ticket and no request, or None."""
    if ticket["status"] == "refused":
        return "look", "Not queued: " + (ticket["why"] or "the reason is on the pull request")
    if ticket["status"] == "new" and not ticket["requested"]:
        if facts["hold"]:
            return "queued", "Approved, waits: the queue takes no new jobs now"
        if ticket["why"]:
            return "queued", "Approved, not queued yet, tried again by itself: " + ticket["why"]
        return "queued", "Approved, joins the queue in a few minutes"
    return None


def stage(w, now, power, ticket=None, facts=None, entry=None, review=None):
    """(stage, state) of a workload row. `entry` is a pull request that this row stands for (it has no request)."""
    primary, kind = w["primary"], w["disposition"]
    if kind == "retired":
        return "finished", "Retired: " + ("no longer registered" if w["reason"] == "no longer in the registry" else w["reason"])
    if kind in ("running", "queued"):
        waits = x86_waits(w, power)
        if waits:
            return "queued", waits
        done = share(primary)
        if kind == "queued":
            extra = "; ".join(PLAIN.get(c, c) for c in w["checks"])
            return "queued", "Queued" + (", %s done" % done if done and primary["completed"] else "") + (", but " + extra if extra else "")
        doing = primary.get("activity") or {}
        if doing.get("state") == "rechecking":
            done = share(doing)
            return "running", "Checking saved results again" + (", " + done if done else "")
        if doing.get("state") == "waiting":
            return "running", "Running, waits for a free %s%s" % (
                "slot" if primary["lane"] == general_job.X86 else "board", ", " + done if done else "")
        return "running", "Running" + (", " + done if done else "")
    if kind == "completed":
        short_of = primary["completed"] is not None and primary["total"] and primary["completed"] < primary["total"]
        return "finished", "Finished " + clock(w["since"], now) + (", " + share(primary) if short_of else "")
    if not w["ledger"].get("blocker") and primary is None:
        found = ticket_line(ticket, facts) if ticket else None
        if found is None and entry:
            found = entry_line(entry, review, facts, now)
        if found:
            return ("look" if w["poke"] and found[0] == "review" else found[0]), found[1]
    if kind == "under-review" and w["in_dir"] and primary is None:
        return "look", ("Merged without a review, so it will not be queued" if w["unreviewed"] else
                        "In the repository, but never registered")
    if kind == "under-review":
        pr = w["ledger"].get("pr")
        return "look" if w["poke"] else "review", "Not registered yet" + (", pull request %d" % pr if pr else "")
    if w["ledger"].get("blocker"):
        return "look", "Blocked: " + w["reason"]
    if kind == "not-submitted":
        return "look", "Changed since its last run, not queued again" if primary else "Registered, never queued"
    if primary is not None and primary["status"] in ("failed", spool.INTERRUPTED):
        return "look", ended_badly(primary)
    if w["checks"]:
        return "look", "Cannot start: " + "; ".join(PLAIN.get(c, c) for c in w["checks"])
    return "look", "Blocked: " + w["reason"]


def entry_line(e, review, facts, now):
    """(stage, state) of one pull request, from the reviewer's entry."""
    phase, said = e["phase"], e["said"]
    if phase in ("refused", "failed"):
        if e["merged"]:
            return "look", "Merged but never queued: " + (e["why"] or "the reason is on the pull request")
        return "look", ("Sent back: " if phase == "refused" else "The review failed: ") + (e["why"] or "the reason is on the pull request")
    if phase in ("merged", "done"):
        if facts["hold"] or review["hold"]:
            return "queued", "Approved, waiting: intake is on hold"
        if not facts["known"]:
            return "queued", "Approved and merged"
        if now - e["at"] > NEVER_QUEUED_S:
            return "look", "Merged but never queued" + (": the controller waits for the cluster agent" if facts["held"] else "")
        return "queued", "Approved, joins the queue in a few minutes"
    if phase in ("approved", "qualified", "merging"):
        if facts["hold"] or review["hold"]:
            return "queued", "Approved, waits: the operator has paused new jobs"
        if facts["held"] and e["next_try"]:
            return "queued", "Approved, waits: the controller waits for the cluster agent"
        return "queued", "Approved, last checks are running" if phase == "approved" else "Approved, joins the queue in a few minutes"
    if e["reviewing"]:
        return "review", "Being reviewed now"
    if review["hold"]:
        return "review", "Waiting: the operator has paused reviews"
    if e["faults"] >= 3:
        return "review", "Waiting: a fault of GitHub or the controller, tried again by itself"
    if phase == "seen":
        return "review", "Just arrived, checked in a few minutes"
    last = next((s.split(":", 1)[1] for s in reversed(said) if s in ("WAITING:pins", "WAITING:build", "WAITING:conflict")), None)
    if e["next_try"] and last and not e["faults"]:
        return "review", "Waiting: it conflicts with main, the submitter has to merge main" if last == "conflict" else \
            "Waiting for its build on GitHub"
    if e["again"] and e["again"] > now:
        return "review", "The review gave no answer, tried again " + clock(e["again"], now)
    if review["limited"]:
        return "review", "Waiting: the reviewer's usage limit, looked at again " + clock(review["limited"], now)
    if review["busy"]:
        return "review", "Waiting: another review is running"
    frees = [int(s.rsplit(":", 1)[1]) * 600 for s in said if re.fullmatch(r"WAITING:cap:[0-9]{1,9}", s)]
    if frees and max(frees) + 600 > now:
        return "review", "Waiting: the daily review limit frees " + clock(max(frees), now).replace("today", "at")
    return "review", "Checked, its review starts in a few minutes" if e["checked"] else "Received, being checked"


def submitter(name, declared, led):
    """dict(name, detail, source) of who submitted a workload: what the submission says, else the ledger's owner, else
    the prefix of the job's name. None when none of them says it: the page then says "Not known"."""
    prefix = re.match(r"(%s)-" % "|".join(ROLES), name.split("/", 1)[-1])
    for value, source in ((declared, "declared"), (led.get("owner_agent"), "ledger"), (prefix and prefix[1], "job name")):
        if value:
            role = re.match(r"(?i)(%s)(?![a-z0-9])" % "|".join(ROLES), value)
            return dict(name=role[1].capitalize() if role else value, detail=value, source=source)
    return dict(name=None, detail=None, source=None)


def submitted(pr, review, merged, items):
    """(time, how it is known) of a submission: when its pull request was opened, or the nearest thing on record."""
    known = review["first"].get(pr) or {}
    for at, how in ((known.get("opened"), "opened"), (known.get("seen"), "first seen"), (merged.get(pr), "merged")):
        if at:
            return at, how
    at = next((stamp(i.get("created")) for i in items if stamp(i.get("created"))), None)
    return (int(at), "first request") if at else (None, None)


# ---- the rows -------------------------------------------------------------------------------------------
def row(server, name, ctx, now):
    reg, dirs, by_name, soaks, ledger = ctx["registry"], ctx["dirs"], ctx["requests"], ctx["soaks"], ctx["ledger"]
    special = SPECIAL.get(name)
    kind = special or "general"
    items = by_name.get(name, [])
    primaries = [i for i in items if not i.get("soak")]
    led = ledger.get(name, {})
    facts = job_facts(dirs[name]) if name in dirs else None
    pin = reg.get(name)
    lanes = set()
    if special:
        lanes.add(general_job.ARM64)
    elif facts:
        lanes.add(general_job.X86 if facts["arch"] == general_job.X86 else general_job.ARM64)
    latest = progress(server, items[-1]) if items else None
    primary = progress(server, primaries[-1]) if primaries else None
    finished = next((progress(server, i) for i in reversed(items) if i.get("status") in spool.DONE), None)
    for fact in (latest, primary):
        if fact and fact.get("lane") in spool.LANES:
            lanes.add(fact["lane"])
    issue = led.get("issue") or server.listed_issue(server.GENERAL_ISSUES.get(name))
    if issue is None and special:
        issue = server.listed_issue(server.JOBS[name][0])
    for entry in soaks.get(name, []):
        issue = issue or entry.get("issue")
    if issue is None and items:
        issue = server.listed_issue(items[-1].get("issue"))
    bundle = dict(staged=None, hosts=None, pending=False)
    if kind == "general" and pin is not None and facts and facts["bundle"]:
        zip_path = Path(general_job.STORE) / name / (facts["bundle"] + ".zip")
        bundle["staged"] = zip_path.is_file() and not zip_path.is_symlink()
        if bundle["staged"] and general_job.X86 in lanes and ctx["x86"] is not None:
            digest, bundle["pending"] = bundle_digest(name, pin, zip_path, ctx["background"])
            if digest is not None:
                bundle["hosts"] = {host.replace("x86-", "", 1): digest in held for host, held in ctx["x86"].items()}
    elif kind == "general" and pin is not None:
        bundle["staged"] = False if facts else None
    agent = led.get("owner_agent")
    live = state = None
    if agent and led.get("owner_kind") == "claude" and str(led.get("owner_host", "")).lower() == ctx["host"]:
        if ctx["sessions"] is not None:
            live = agent in ctx["sessions"]
            state = ctx["sessions"].get(agent)
    activity = max([t for f in (latest, primary) if f for t in (f["changed"], f["finished"], f["started"],
                                                                f["created"]) if t] or [0]) or None
    w = dict(name=name, kind=kind, lanes=sorted(lanes), issue=issue, pr=led.get("pr"), registered=pin is not None,
             pin=pin, in_dir=name in dirs, file_sha=facts["sha"] if facts else None,
             file_mtime=facts["mtime"] if facts else None, loopback=bool(facts and facts["loopback"]),
             bundle=bundle, latest=latest, primary=primary, last_finished=finished,
             soaks=soaks.get(name, []), ledger=led, activity=activity,
             owner=dict(agent=agent, host=led.get("owner_host"), kind=led.get("owner_kind"),
                        text=workload_ledger.owner_text(led) or None, live=live, state=state))
    w["checks"] = checks(w)
    w["disposition"], w["reason"], w["since"] = disposition(w)
    w["poke"], w["poke_reason"] = poke(w, now)
    # The pull requests of this job. The newest that changed its job file is the one it was submitted with.
    merged, ticket = ctx["merges"].get(name, {}), ctx["tickets"].get(name)
    entry = ctx["mine"].get(name) if primary is None else None
    with_job = set(merged) | ctx["facts"]["prs"].get(name, set()) | {
        e["pr"] for e in ctx["review"]["entries"] if name in e["jobs"] and (e["phase"] in ("merged", "done") or e is entry)}
    w["prs"] = sorted(with_job | ({led["pr"]} if led.get("pr") else set()), reverse=True)
    w["pull"] = max(with_job, default=None) or led.get("pr")
    if pin is not None and primary is None:      # a later pull request of the same job does not take its place
        w["pull"] = ticket["pr"] if ticket else entry["pr"] if entry else w["pull"]
    w["unreviewed"] = any(pr in merged or name in jobs for pr, jobs in ctx["review"]["unreviewed"].items())
    w["submitted"], w["submitted_from"] = submitted(w["pull"], ctx["review"], merged, items)
    declared = sources.declared(dirs[name].parent) if name in dirs else None
    if entry and not declared:
        declared = ctx["heads"].get(entry["head"], {}).get("by", {}).get(name)
    w["submitter"] = submitter(name, declared, led)
    w["sent_back"] = bool(entry and entry["phase"] in ("refused", "failed") and not entry["merged"])
    w["stage"], text = stage(w, now, ctx["power"], ticket, ctx["facts"], entry, ctx["review"])
    w["state"] = short_line(text)
    if primary is None and w["stage"] != "finished" and w["state"] != text:
        w["reason"] = text           # Details then has all of it
    w["ended"] = (w["since"] or (finished or {}).get("finished")) if w["stage"] == "finished" else None
    return w


BARE = dict(kind="unknown", lanes=[], issue=None, pr=None, pull=None, prs=[], latest=None, primary=None, last_finished=None, soaks=[],
            since=None, checks=[], poke=False, poke_reason=None, blocker=None, notes=None, retired=None, submitted=None,
            submitted_from=None, ended=None, sent_back=False,
            pin=dict(registered=False, short=None, file_short=None, matches=None),
            bundle=dict(staged=None, hosts=None, pending=False), submitter=dict(name=None, detail=None, source=None),
            owner=dict(agent=None, host=None, kind=None, text=None, live=None, state=None))


def attach(review, tickets, by_name, names, reg):
    """({workload: its pull request's entry}, [(entry, job or None)]): which pull requests a workload's own row can
    stand for, and which need rows of their own. A job whose pull request has a ticket or a request since is neither, and
    neither is a pull request that was sent back and is not known to be open."""
    mine, own = {}, []
    for e in review["entries"]:
        if e["phase"] in ("refused", "failed") and not e["merged"] and e["pr"] not in (review["open"] or ()):
            continue
        for name in e["jobs"] or [None]:
            ticket, items = tickets.get(name), by_name.get(name, [])
            if e["phase"] in ("merged", "done") or e["merged"]:
                if name is None and any(t["pr"] == e["pr"] for t in tickets.values()):
                    continue
                # A held checkout has tickets for jobs that it does not hold yet: those have no other row.
                if ticket and ticket["pr"] >= e["pr"] and (name in names or ticket["status"] != "new") or items and str(items[-1].get("id")) >= "%d" % (e["since"] * 10**9):
                    continue
            # A registered job's row stands only for the pull request that registered it.
            registered = name in reg and not (e["phase"] in ("merged", "done") or ticket and ticket["pr"] == e["pr"])
            if name in names and not registered and not any(not i.get("soak") for i in items):
                mine[name] = e          # sorted by number, so the newest stands
            else:
                own.append((e, name))
    return mine, own


def submission_rows(ctx, own, now):
    """The rows of pull requests that no workload row stands for."""
    out = []
    for e, name in own:
        found = entry_line(e, ctx["review"], ctx["facts"], now)
        label, led = name or "PR %d" % e["pr"], ctx["ledger"].get(name, {})
        at, how = submitted(e["pr"], ctx["review"], {}, [])
        by = ctx["heads"].get(e["head"], {}).get("by", {}).get(name)
        out.append(dict(BARE, workload=label, kind="submission", pull=e["pr"], prs=[e["pr"]], submitted=at, submitted_from=how,
                        submitter=submitter(label, by, led) if name else BARE["submitter"], stage=found[0], state=short_line(found[1]),
                        disposition="under-review", reason=found[1], since=e["since"],
                        sent_back=e["phase"] in ("refused", "failed") and not e["merged"]))
    return out


def shape(w):
    """The public shape of a row."""
    pin = w["pin"]
    return dict(
        workload=w["name"], kind=w["kind"], lanes=w["lanes"], issue=w["issue"], pr=w["pr"],
        pin=dict(registered=w["registered"], short=short(pin), file_short=short(w["file_sha"]),
                 matches=None if pin is None or w["file_sha"] is None else w["file_sha"] == pin),
        bundle=w["bundle"], latest=public(w["latest"]), primary=public(w["primary"]),
        last_finished=public(w["last_finished"]),
        soaks=[dict(priority=s.get("priority"), passes=s.get("stop"), passes_done=s.get("passes_done"),
                    state=s.get("state"), running=s.get("position") == "running") for s in w["soaks"]],
        disposition=w["disposition"], reason=w["reason"], since=w["since"], checks=w["checks"],
        poke=w["poke"], poke_reason=w["poke_reason"], owner=w["owner"],
        blocker=dict(text=w["ledger"]["blocker"], date=w["ledger"].get("blocker_date"))
        if w["ledger"].get("blocker") else None,
        notes=w["ledger"].get("notes"), retired=w["ledger"].get("retired"),
        stage=w["stage"], state=w["state"], pull=w["pull"], prs=w["prs"], submitted=w["submitted"], submitted_from=w["submitted_from"],
        submitter=w["submitter"], ended=w["ended"], sent_back=w["sent_back"])


def order(w):
    return (not w["poke"], ORDER.index(w["disposition"]) if w["disposition"] in ORDER else len(ORDER), w["workload"])


def soak_rows(server, entries, problem, jobs):
    """{workload: [soak entry facts]} from soaks.json, soak-status.json and the soak pass records.

    The scheduler order is the Cluster tab's (/api/runs); here each entry carries its priority, passes
    against its stop rule, the manager's state text and whether a pass is running. No job file is parsed."""
    try:
        status = json.loads((spool.POOL / "soak-status.json").read_bytes())
        status = status if isinstance(status, dict) else {}
    except (OSError, ValueError):
        status = {}
    passes = {}
    for job in jobs:
        if job.get("soak") and isinstance(job.get("nomination"), str):
            passes.setdefault(job["nomination"], []).append(job)
    out = {}
    for index, entry in enumerate(entries):
        name = entry.get("workload")
        if not isinstance(name, str):
            continue
        mine = passes.get(spool.nomination(entry), [])
        done = sum(p.get("status") == "completed" for p in mine)
        said = status.get("%d:%s" % (index, name))
        running = any(p.get("status") == "running" and p.get("paused") is not True for p in mine)
        out.setdefault(name, []).append(dict(
            priority=entry["priority"] if type(entry.get("priority")) is int else None,
            stop=server.soak_stop_text(entry.get("stop"), done), passes_done=done,
            state="pass running" if running else said if isinstance(said, str) else "not yet evaluated",
            position="running" if running else None, issue=server.listed_issue(entry.get("issue"))))
    return out, problem


def snapshot(server, now=None, background=True):
    """The /api/workloads body."""
    now = time.time() if now is None else now
    if not SPECIAL:
        for workload, (issue, _title, _total, _unit) in server.JOBS.items():
            SPECIAL[workload] = "synthetic" if issue is None else "issue-%d" % issue
    reg, registry_problem = registry()
    dirs = folders()
    jobs = records()
    by_name = {}
    for item in jobs:
        by_name.setdefault(item["workload"], []).append(item)
    for items in by_name.values():
        items.sort(key=lambda i: (str(i.get("id"))))
    entries, soak_problem = spool.soak_entries()
    soaks, soak_problem = soak_rows(server, entries, soak_problem, jobs)
    ledger, ledger_problem = workload_ledger.load()
    names = union(reg, dirs, jobs, entries, SPECIAL, ledger)
    host = this_host()
    wanted = any(e.get("owner_kind") == "claude" and str(e.get("owner_host", "")).lower() == host
                 for e in ledger.values())
    names_live, live_reason, checked = sessions(wanted, background) if wanted else (None, "no claude owner on this host", None)
    review, review_problem = sources.reviews(spool.POOL, now)
    tickets, facts, ticket_problem = sources.tickets(spool.POOL)
    wanted = [e["head"] for e in review["entries"] if e["phase"] != "done" or not e["jobs"]]
    merges, heads, git_problem = sources.history(Path(general_job.WORKLOADS).parent, wanted, background)
    for e in review["entries"]:
        e["jobs"] = e["jobs"] or heads.get(e["head"], {}).get("jobs", [])
    mine, own = attach(review, tickets, by_name, names, reg)
    power, power_problem = x86_power()
    ctx = dict(registry=reg, dirs=dirs, requests=by_name, soaks=soaks, ledger=ledger, x86=x86_hosts_staged(),
               host=host, sessions=names_live, background=background, review=review, tickets=tickets, facts=facts,
               merges=merges, heads=heads, mine=mine, power=power)
    rows = []
    for name in names:
        try:
            rows.append(shape(row(server, name, ctx, now)))
        except Exception as error:  # noqa: BLE001  one bad workload leaves its row, never the page
            rows.append(dict(BARE, workload=name, disposition="blocked", reason="row unreadable: " + type(error).__name__,
                             pin=dict(registered=name in reg, short=short(reg.get(name)), file_short=None, matches=None),
                             stage="look", state="This row cannot be read (%s)" % type(error).__name__))
    rows.sort(key=order)
    # The pull requests' rows come on top of the cap, so no workload row (the public feed reads them) makes way for one.
    asked = submission_rows(ctx, own, now)
    shown = sorted(rows[:ROWS] + asked, key=order)
    rows += asked
    counts = dict.fromkeys(ORDER, 0)
    for r in rows:
        counts[r["disposition"]] = counts.get(r["disposition"], 0) + 1
    return dict(version=VERSION, generated_at=int(now), stale=False, rows=shown, rows_total=len(rows),
                counts=counts, stages={s: sum(r["stage"] == s for r in rows) for s in STAGES},
                poke=sum(r["poke"] for r in rows),
                rules=dict(poke_after_s=POKE_AFTER_S, quiet_after_s=QUIET_AFTER_S, poke=list(POKE)),
                problems=dict(registry=registry_problem, soaks=soak_problem, ledger=ledger_problem),
                notices=dict(submissions=review_problem, tickets=ticket_problem, history=git_problem, x86=power_problem),
                liveness=dict(available=names_live is not None, reason=live_reason, host=host,
                              checked_at=int(checked) if checked else None))

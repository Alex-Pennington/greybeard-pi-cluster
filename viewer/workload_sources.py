"""What the Workloads tab knows about submissions besides the ledger of requests (workload_view.py puts it together).

Three local sources, all read-only: the reviewer's state (local/controller/submissions/, provision/reviewer.py),
autoqueue's tickets (local/controller/autoqueue/state.json) and this checkout's own git objects. Git runs only in a
background thread, never fetches, and its answers are kept by commit. Each source that fails gives a problem line and
leaves its facts empty. Entries written before a field existed are read without it.

The title, body, comments and branch name of a pull request are not read here. Job names come from paths, and what was
written by others (a reason, a submitter's name) is cut to one plain line.
"""
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import threading
import time

import general_job
import submission

STATE_MAX = 8 * 1024 * 1024        # a larger state file is not read
VERDICT_MAX = 2 * 1024 * 1024
NOTE_MAX = 64 * 1024               # submission.json
GIT_EVERY_S, GIT_TIMEOUT_S = 60, 20
OPEN_OLD_S = 2 * 3600              # one review can hold up the look at GitHub for most of an hour
PHASES = ("seen", "new", "approved", "qualified", "merging", "merged", "done", "refused", "failed")
MERGE = re.compile(r"Merge (?:pull request|PR) #([0-9]{1,6})\b")

_lock = threading.Lock()
_files = {}                        # path -> (stat key, parsed value): verdicts and submission.json
_git = dict(head=None, merges={}, heads={}, checked=None, problem=None, running=False, root=None)


def stamp(value):
    return int(value) if type(value) in (int, float) and 0 < value < 4102444800 else None


def number(value):
    return value if type(value) is int and 1 <= value <= 999999 else None


def line(value, limit=300):
    """Text from elsewhere as one printable line, or None."""
    if not isinstance(value, str):
        return None
    text = " ".join("".join(c if c.isprintable() else " " for c in value[:4 * limit]).split())
    return (text if len(text) <= limit else text[:limit - 3].rstrip() + "...") or None


def names(value):
    if not isinstance(value, list):
        return []
    return [n for n in value[:50] if isinstance(n, str) and len(n) <= 120 and general_job.NAME.fullmatch(n)]


# ---- files ----------------------------------------------------------------------------------------------
def read(path, most):
    """(object, problem) of a private JSON file. A missing file, a link, a large or a damaged one is a problem."""
    try:
        info = os.lstat(path)
        if not stat.S_ISREG(info.st_mode):
            return None, "%s is not a regular file" % path.name
        if info.st_size > most:
            return None, "%s is too large" % path.name
        data = json.loads(Path(path).read_bytes())
    except FileNotFoundError:
        return None, "%s is missing" % path.name
    except (OSError, ValueError, RecursionError) as error:
        return None, "%s cannot be read (%s)" % (path.name, type(error).__name__)
    return (data, None) if isinstance(data, dict) else (None, "%s holds no object" % path.name)


def kept(path, most):
    """read() of a file that does not change often, kept by its stat identity. None when it cannot be read."""
    try:
        info = os.lstat(path)
    except OSError:
        return None
    key = (info.st_ino, info.st_size, info.st_mtime_ns)
    known = _files.get(str(path))
    if known is None or known[0] != key:
        if len(_files) > 4000:
            _files.clear()
        known = _files[str(path)] = (key, read(Path(path), most)[0])
    return known[1]


def declared(folder):
    """submitted_by of the submission.json in a job folder, or None."""
    value = (kept(folder / "submission.json", NOTE_MAX) or {}).get("submitted_by")
    return value if submission.named(value) else None


def reviews(pool, now):
    """(facts, problem). facts: entries (the newest head of each pull request that counts), first (pull request ->
    when it was first seen or opened), open (numbers, or None when nobody recorded them), hold, limited, unreviewed
    (pull request -> the jobs on record of one that a person merged before its review)."""
    empty = dict(entries=[], first={}, open=None, hold=False, limited=None, busy=False, unreviewed={})
    folder = Path(pool) / "submissions"
    data, problem = read(folder / "state.json", STATE_MAX)
    if data is None:
        return empty, problem
    rows = data.get("entries")
    if not isinstance(rows, dict):
        return empty, "state.json holds no entries"
    newest, first, bad, jobless, unreviewed = {}, {}, 0, {}, {}
    for raw in rows.values():
        pr = number(raw.get("pr")) if isinstance(raw, dict) else None
        head = raw.get("head") if pr else None
        since = stamp(raw.get("since")) if pr else None
        if not (isinstance(head, str) and re.fullmatch("[0-9a-f]{40}", head) and since and isinstance(raw.get("phase"), str)):
            bad += 1
            continue
        opened = stamp(raw.get("created"))
        seen = first.setdefault(pr, dict(opened=None, seen=since))
        seen["seen"], seen["opened"] = min(seen["seen"], since), opened or seen["opened"]
        if raw["phase"] not in PHASES:       # gone, or no job in it
            if raw["phase"] == "ignored":
                jobless[pr] = max(since, jobless.get(pr, 0))
            elif isinstance(raw.get("said"), list) and "CHANGES NEEDED:merged" in raw["said"]:  # reviewer.unreviewed()
                unreviewed[pr] = names(raw.get("jobs"))
            continue
        entry = dict(pr=pr, head=head, since=since, phase=raw["phase"], jobs=names(raw.get("jobs")), why=line(raw.get("why")),
                     said=[s for s in raw["said"] if isinstance(s, str)] if isinstance(raw.get("said"), list) else [],
                     reviewing=raw.get("reviewing") is True, checked=raw.get("checked") is True,
                     faults=raw["faults"] if type(raw.get("faults")) is int else 0, again=stamp(raw.get("again")),
                     next_try=stamp(raw.get("next_try")),
                     merged=isinstance(raw.get("merge"), str) or isinstance(raw.get("hand"), str),     # hand: by a person
                     at=stamp(raw.get("faulty")) or stamp(raw.get("served")) or since)
        if pr not in newest or since >= newest[pr]["since"]:
            newest[pr] = entry
    for pr, since in jobless.items():       # a later head holds no job: what was sent back before it is gone
        old = newest.get(pr)
        if old and old["since"] < since and old["phase"] in ("refused", "failed") and not old["merged"]:
            del newest[pr]
    for entry in newest.values():
        if entry["jobs"] and entry["why"]:
            continue
        verdict = kept(folder / "verdicts" / ("%d-%s.json" % (entry["pr"], entry["head"])), VERDICT_MAX) or {}
        entry["jobs"] = entry["jobs"] or names(sorted(verdict["jobs"]) if isinstance(verdict.get("jobs"), dict) else [])
        reasons = verdict.get("reasons")
        if entry["phase"] == "refused" and verdict.get("verdict") == "refuse" and isinstance(reasons, list) and reasons:
            entry["why"] = entry["why"] or line(reasons[0])
    is_open = data.get("open")
    is_open = {n for n in is_open if number(n)} if isinstance(is_open, list) else None
    looked = stamp(data.get("open_at"))
    if bad:
        problem = "%d entries of state.json cannot be read" % bad
    elif is_open is not None and looked and now - looked > OPEN_OLD_S:
        problem = "GitHub was last looked at %d h ago, so what waits there may have changed" % ((now - looked) // 3600)
    limited = stamp(data.get("limited"))
    return dict(entries=sorted(newest.values(), key=lambda e: e["pr"]), first=first, open=is_open,
                hold=(folder / "hold").exists(), limited=limited if limited and limited > now else None,
                busy=any(e["reviewing"] and e["phase"] == "new" for e in newest.values()), unreviewed=unreviewed), problem


def tickets(pool):
    """({workload: its newest ticket}, facts, problem). facts: known (whether the file was read), held, hold, prs."""
    folder = Path(pool) / "autoqueue"
    data, problem = read(folder / "state.json", STATE_MAX)
    rows = data.get("tickets") if data else None
    if data is not None and not isinstance(rows, dict):
        problem = "state.json holds no tickets"
    out, every, bad = {}, {}, 0
    for raw in (rows.values() if isinstance(rows, dict) else ()):
        pr = number(raw.get("pr")) if isinstance(raw, dict) else None
        name = raw.get("workload") if pr else None
        if not names([name]) or not isinstance(raw.get("status"), str):
            bad += 1
            continue
        every.setdefault(name, set()).add(pr)
        ticket = dict(pr=pr, status=raw["status"], why=line(raw.get("why")), requested=isinstance(raw.get("request"), str))
        if name not in out or pr >= out[name]["pr"]:
            out[name] = ticket
    if bad:
        problem = "%d tickets of state.json cannot be read" % bad
    return out, dict(known=isinstance(rows, dict), held=bool(data and data.get("held")), hold=(folder / "hold").exists(),
                     prs=every), problem


# ---- git ------------------------------------------------------------------------------------------------
def git(root, *args):
    return subprocess.run(["git", "-C", str(root), "--no-optional-locks", *args], stdin=subprocess.DEVNULL,
                          capture_output=True, timeout=GIT_TIMEOUT_S, check=True,
                          env=dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_NO_LAZY_FETCH="1", LC_ALL="C")).stdout


def merges_of(root, head):
    """{workload: {pull request: merge time}} from the merge commits of a commit's history."""
    out = {}
    raw = git(root, "log", "--merges", "--diff-merges=first-parent", "--no-renames", "--diff-filter=AM", "--name-only",
              "--format=%x00%ct %s", head)
    for block in raw.decode(errors="replace").split("\0")[1:]:
        top, *paths = block.split("\n")
        at, _, subject = top.partition(" ")
        found = MERGE.match(subject)
        for name in submission.jobs_in(p for p in paths if p) if found else ():
            out.setdefault(name, {})[int(found[1])] = stamp(int(at))
    return out


def head_of(root, main, head):
    """dict(jobs, by) of a pull request's head that the reviewer fetched: its jobs, and who submits each."""
    base = git(root, "merge-base", main, head).decode().strip()
    paths = git(root, "diff", "--name-only", "-z", "--no-renames", "--diff-filter=AM", base, head, "--", "workloads/")
    jobs, by = names(submission.jobs_in(os.fsdecode(p) for p in paths.split(b"\0") if p)), {}
    for name in jobs:
        where = "%s:workloads/%s/submission.json" % (head, name)
        try:
            if int(git(root, "cat-file", "-s", where)) <= NOTE_MAX:
                value = json.loads(git(root, "cat-file", "blob", where))
                value = value.get("submitted_by") if isinstance(value, dict) else None
                if submission.named(value):
                    by[name] = value
        except (OSError, ValueError, RecursionError, subprocess.SubprocessError):
            continue
    return dict(jobs=jobs, by=by)


def _look(root, wanted):
    problem = None
    try:
        if not (Path(root) / ".git").exists():
            raise FileNotFoundError
        head = git(root, "rev-parse", "--verify", "HEAD^{commit}").decode().strip()
        if head != _git["head"] or str(root) != _git["root"]:
            found = merges_of(root, head)
            with _lock:
                _git.update(head=head, merges=found, root=str(root))
        for sha in wanted:
            if sha not in _git["heads"]:
                try:
                    found = head_of(root, head, sha)
                except (OSError, ValueError, subprocess.SubprocessError):
                    continue            # not fetched yet, or another history: the row shows the number alone
                with _lock:
                    if len(_git["heads"]) > 500:
                        _git["heads"].clear()
                    _git["heads"][sha] = found
    except Exception as error:  # noqa: BLE001  the tab works without git
        problem = "the history cannot be read (%s)" % type(error).__name__
    with _lock:
        _git.update(checked=time.monotonic(), problem=problem, running=False)


def history(root, wanted, background=True):
    """(merges, heads, problem) as last read. Looked at again every GIT_EVERY_S, off the request path."""
    with _lock:
        due = not _git["running"] and (_git["checked"] is None or time.monotonic() - _git["checked"] >= GIT_EVERY_S
                                       or not background)
        if due:
            _git["running"] = True
    if due:
        if background:
            threading.Thread(target=_look, args=(root, list(wanted)), name="workload-history", daemon=True).start()
        else:
            _look(root, list(wanted))
    with _lock:
        return _git["merges"], dict(_git["heads"]), _git["problem"]


def forget():
    """Drop everything that is kept between two builds (tests)."""
    _files.clear()
    _git.update(head=None, merges={}, heads={}, checked=None, problem=None, running=False, root=None)

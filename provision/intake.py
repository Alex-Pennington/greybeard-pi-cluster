"""Intake watch: notice new submissions and failed requests. Detection only.

Every run (`poll`, from greybeard-intake.timer every 5 minutes) reads, and never writes to, GitHub through
the account's existing `gh` login, and reads the request ledger through spool.ids()/get():

- open pull requests that touch workloads/, new or with a new head commit;
- new issues;
- new comments on those pull requests and on open issues, except the cluster's own (by the owner's
  account, with "Generated with [Claude Code]" or a Greybeard timer's "Posted by" footer);
- requests that reached `failed`, each recorded once.

What it finds is kept in one owner-only state file (~/.local/state/greybeard/intake.json) as pending items
with status `new`, until an operator runs `./fleet intake done N`, the pull request or issue closes, or a
later request of the failed workload completes. The viewer's "Needs a look" strip reads
the file through /api/intake, and each new item is one journal line.

It never checks out, runs, merges, registers or enqueues anything, and it is outside every pin: no
general_job.CODE, x86 PIN_FILES or WORKER_FILES entry names it, and it imports spool only to read.
A GitHub outage or rate limit is logged and the run exits 0; the ledger check still runs and the
state file is replaced atomically, so nothing seen is lost.
"""
import argparse
import calendar
import contextlib
import copy
import fcntl
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

REPO = "Alex-Pennington/greybeard-pi-cluster"
STATE = Path.home() / ".local" / "state" / "greybeard" / "intake.json"
OWN = "Generated with [Claude Code]"   # the cluster's own comments carry this footer
AUTOQUEUE = "Posted by the Greybeard autoqueue"   # and so do the unattended intake script's (autoqueue.py)
TIMERS = ("Posted by the Greybeard end-report timer", "Posted by the Greybeard desk timer")   # endreport.py, desk.py
WORKLOADS = "workloads/"
VERSION = 1
GH_TIMEOUT = 60          # seconds per gh call
OVERLAP = 120            # seconds of comment history re-read each poll, so a slow clock misses nothing
KEEP_COMMENT_IDS = 86400 # seen comment ids older than this before the window are dropped
HANDLED_KEEP = 200       # handled items kept for reference
TITLE_MAX = 160
REQUEST = re.compile(r"\d{19}-[a-f0-9]{12}")
URL = re.compile(r"https://github\.com/[A-Za-z0-9._/#=-]{1,200}")
CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]+")


class Unavailable(Exception):
    """GitHub did not answer usefully (outage, rate limit, auth, timeout, bad JSON)."""


def iso(seconds):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(seconds))


def epoch(text):
    try:
        return calendar.timegm(time.strptime(text, "%Y-%m-%dT%H:%M:%SZ"))
    except (TypeError, ValueError):
        return None


def clean(text, limit=TITLE_MAX):
    """Remote text as one printable line: control characters become spaces, long text is cut."""
    text = " ".join(CONTROL.sub(" ", str(text or "")).split())
    return text if len(text) <= limit else text[:limit - 1] + "\u2026"


def link(url):
    return url if isinstance(url, str) and URL.fullmatch(url) else None


def owner(comment):
    """True for a comment by the repository owner's account. Anyone can quote a footer; only it can own one."""
    return ((comment.get("user") or {}).get("login") or "").lower() == REPO.split("/")[0].lower()


def log(line):
    print("intake: " + line, flush=True)


# ---- GitHub, read-only -------------------------------------------------------------------------------
def gh(path):
    """GET one API path with every page, as one list (or the object). Never prints or stores the token."""
    env = dict(os.environ, GH_PROMPT_DISABLED="1", GH_NO_UPDATE_NOTIFIER="1", NO_COLOR="1")
    try:
        done = subprocess.run(["gh", "api", "--method", "GET", "--paginate", "--slurp", path],
                              capture_output=True, timeout=GH_TIMEOUT, env=env, check=False)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise Unavailable(type(error).__name__) from None
    if done.returncode:
        raise Unavailable("gh exit %d: %s" % (done.returncode,
                                              clean(done.stderr.decode(errors="replace"), 160)))
    try:
        pages = json.loads(done.stdout)
    except ValueError:
        raise Unavailable("unparseable reply") from None
    if isinstance(pages, list) and all(isinstance(page, list) for page in pages):
        return [row for page in pages for row in page]
    return pages


def fetch(get, state, now):
    """Everything this poll needs from GitHub. Any failure raises Unavailable before state changes."""
    repo = "repos/" + REPO
    pulls = get(repo + "/pulls?state=open&per_page=100")
    issues = [row for row in get(repo + "/issues?state=open&per_page=100") if "pull_request" not in row]
    seen = state["seen"]["prs"]
    files = {}
    for pr in pulls:
        number, sha = pr["number"], pr["head"]["sha"]
        known = seen.get(str(number))
        if known and known["sha"] == sha:
            continue  # the same commit touches the same files: no call
        names = [row["filename"] for row in get("%s/pulls/%d/files?per_page=100" % (repo, number))]
        files[number] = any(name.startswith(WORKLOADS) for name in names)
    comments = []
    since = state.get("comments_since")
    if since is not None:
        query = "since=" + iso(since - OVERLAP) + "&per_page=100"
        comments = (get(repo + "/issues/comments?" + query) + get(repo + "/pulls/comments?" + query))
    return dict(pulls=pulls, issues=issues, files=files, comments=comments, at=now)


# ---- state -------------------------------------------------------------------------------------------
def empty():
    return dict(version=VERSION, repo=REPO, baseline_at=None, last_poll=None, last_ok=None, last_error=None,
                comments_since=None, seen=dict(prs={}, issues=[], comments={}), pending=[], handled=[],
                failures=[])


def load(path=STATE):
    """The state, or None when there is no file yet. A damaged file raises: it is never overwritten."""
    try:
        data = json.loads(path.read_bytes())
    except FileNotFoundError:
        return None
    if not isinstance(data, dict) or data.get("version") != VERSION:
        raise ValueError("intake state has an unknown shape")
    base = empty()
    base.update(data)
    return base


def save(state, path=STATE):
    """Write the whole state to a temporary file beside it, fsync, then rename over the old one."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    body = json.dumps(state, indent=1, sort_keys=True).encode()
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".intake-", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(body)
            out.flush()
            os.fsync(out.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


@contextlib.contextmanager
def locked(path=STATE):
    """One writer at a time: a poll and `done` never overwrite each other."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with open(str(path) + ".lock", "a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def item(kind, number, title, url, now, **more):
    entry = dict(kind=kind, number=number, title=clean(title), url=link(url), first_seen=iso(now),
                 status="new")
    entry.update(more)
    return entry


def key(entry):
    if entry["kind"] == "comment":
        return "comment:%d" % entry["comment_id"]
    return "%s:%d" % (entry["kind"], entry["number"])


def add(state, entry, note=None):
    state["pending"].append(entry)
    words = {"pr": "pull request", "issue": "issue", "comment": "comment on"}[entry["kind"]]
    extra = " head %s" % entry["head_sha"][:12] if entry.get("head_sha") else ""
    extra += " by %s" % entry["author"] if entry.get("author") else ""
    log("new %s #%d%s%s: %s %s" % (words, entry["number"], " (" + note + ")" if note else "", extra,
                                   entry["title"], entry["url"] or ""))


def merge(state, got, baseline=False):
    """Fold one fetch into the state. Returns the number of new pending items."""
    now, before = got["at"], len(state["pending"])
    seen = state["seen"]
    pending = {key(entry): entry for entry in state["pending"]}
    workload_prs = {}
    for pr in got["pulls"]:
        number, sha = pr["number"], pr["head"]["sha"]
        known = seen["prs"].get(str(number))
        touches = got["files"].get(number, known["workloads"] if known else False)
        seen["prs"][str(number)] = dict(sha=sha, workloads=touches)
        if not touches:
            continue
        workload_prs[number] = pr
        if known and known["sha"] == sha and known["workloads"]:
            continue
        waiting = pending.get("pr:%d" % number)
        if waiting:  # still pending from an earlier commit: carry the new head, keep first_seen
            waiting.update(head_sha=sha, title=clean(pr.get("title")), updated=iso(now))
            log("updated pull request #%d head %s, still pending" % (number, sha[:12]))
            continue
        note = "updated" if known else None
        entry = item("pr", number, pr.get("title"), pr.get("html_url"), now, head_sha=sha,
                     author=clean(pr.get("user", {}).get("login"), 40))
        add(state, entry, note)
        pending[key(entry)] = entry
    open_issues = {}
    for issue in got["issues"]:
        number = issue["number"]
        open_issues[number] = issue
        if number in seen["issues"]:
            continue
        seen["issues"].append(number)
        if not baseline:
            entry = item("issue", number, issue.get("title"), issue.get("html_url"), now,
                         author=clean(issue.get("user", {}).get("login"), 40))
            add(state, entry)
            pending[key(entry)] = entry
    watched = {**{n: pr.get("title") for n, pr in workload_prs.items()},
               **{n: issue.get("title") for n, issue in open_issues.items()}}
    window = (state["comments_since"] or now) - OVERLAP
    for comment in got["comments"]:
        ident = comment.get("id")
        parent = comment.get("issue_url") or comment.get("pull_request_url") or ""
        tail = parent.rsplit("/", 1)[-1]
        if not isinstance(ident, int) or not tail.isdigit() or str(ident) in seen["comments"]:
            continue
        created = epoch(comment.get("created_at")) or 0
        seen["comments"][str(ident)] = created
        number = int(tail)
        if created < window or number not in watched or (owner(comment) and any(
                mark in (comment.get("body") or "") for mark in (OWN, AUTOQUEUE) + TIMERS)):
            continue
        entry = item("comment", number, watched[number], comment.get("html_url"), now, comment_id=ident,
                     author=clean(comment.get("user", {}).get("login"), 40))
        add(state, entry)
        pending[key(entry)] = entry
    seen["comments"] = {k: v for k, v in seen["comments"].items() if v >= window - KEEP_COMMENT_IDS}
    state["comments_since"] = now
    added = len(state["pending"]) - before
    settle(state, {pr["number"] for pr in got["pulls"]} | set(open_issues), now)
    return added


def settle(state, still_open, now):
    """Move the pending items of a pull request or issue that is no longer open to handled."""
    closed = [entry for entry in state["pending"] if entry["number"] not in still_open]
    if not closed:
        return
    state["pending"] = [entry for entry in state["pending"] if entry["number"] in still_open]
    state["handled"] = (state["handled"] + [dict(entry, status="closed", handled_at=iso(now))
                                            for entry in closed])[-HANDLED_KEEP:]
    log("closed on GitHub, no longer pending: %s" % ", ".join(
        "#%d" % number for number in sorted({entry["number"] for entry in closed})))


def check_failures(state, now, ledger, baseline=False):
    """Record each failed request once. `ledger` is the spool module (ids/get)."""
    known = {entry["id"] for entry in state["failures"]}
    added = 0
    for identifier in ledger.ids():
        if identifier in known:
            continue
        try:
            job = ledger.get(identifier)
        except Exception:  # noqa: BLE001  an unreadable record is the viewer's to show, not ours
            continue
        if job.get("status") != "failed":
            continue
        entry = dict(id=identifier, workload=clean(job.get("workload"), 80),
                     failure=clean(job.get("failure") or "no reason recorded"),
                     finished=job.get("finished"), first_seen=iso(now),
                     status="baseline" if baseline else "new")
        if isinstance(job.get("issue"), int):
            entry["issue"] = job["issue"]
        state["failures"].append(entry)
        if not baseline:
            added += 1
            log("new failed request %s (%s): %s" % (identifier, entry["workload"], entry["failure"]))
    supersede(state, now, ledger)
    return added


def supersede(state, now, ledger):
    """Settle a new failure once a later request of the same workload completed. Request IDs sort by time."""
    waiting = [entry for entry in state["failures"] if entry["status"] == "new" and entry["workload"]]
    if not waiting:
        return
    first, latest = min(entry["id"] for entry in waiting), {}
    for identifier in ledger.ids():
        if identifier <= first:
            continue
        try:
            job = ledger.get(identifier)
        except Exception:  # noqa: BLE001  an unreadable record settles nothing
            continue
        if job.get("status") == "completed":
            name = clean(job.get("workload"), 80)
            latest[name] = max(identifier, latest.get(name, ""))
    for entry in waiting:
        if latest.get(entry["workload"], "") > entry["id"]:
            entry.update(status="superseded", handled_at=iso(now), completed_by=latest[entry["workload"]])
            log("failed request %s (%s) superseded by completed %s" % (entry["id"], entry["workload"],
                                                                     entry["completed_by"]))


def ledger():
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import spool  # noqa: PLC0415  read-only use: ids() and get()
    return spool


def poll(path=STATE, get=gh, spool=None, now=None):
    """One watcher run. Returns 0 unless the state file is damaged (then nothing is written)."""
    now = int(time.time() if now is None else now)
    with locked(path):
        try:
            state = load(path)
        except (OSError, ValueError) as error:
            log("state file unreadable, left untouched: %s" % type(error).__name__)
            return 1
        baseline = state is None
        state = state or empty()
        try:
            got = fetch(get, state, now)
            folded = copy.deepcopy(state)
            added = merge(folded, got, baseline)
        except (Unavailable, KeyError, TypeError, AttributeError, ValueError) as error:
            got = None
            reason = str(error) if isinstance(error, Unavailable) else "unexpected reply " + type(error).__name__
            log("GitHub unavailable, state kept: %s" % clean(reason, 200))
            if baseline:
                return 0  # no baseline without GitHub: write nothing that would hide a later item
            state["last_error"] = dict(at=iso(now), reason=clean(reason, 200))
        else:
            state = folded
            state["last_ok"], state["last_error"] = iso(now), None
        state["last_poll"] = iso(now)
        try:
            failed = check_failures(state, now, spool or ledger(), baseline)
        except Exception as error:  # noqa: BLE001  the GitHub half still saves
            failed = 0
            log("ledger unreadable: %s" % type(error).__name__)
            if baseline:
                return 0  # a baseline must cover the ledger too, or old failures would read as new
        if baseline:
            state["baseline_at"] = iso(now)
            log("baseline: %d open pull requests, %d open issues, %d failed requests recorded as seen; "
                "%d workload pull requests pending" % (len(got["pulls"]), len(got["issues"]),
                                                       len(state["failures"]), len(state["pending"])))
        save(state, path)
    if got is not None and not baseline:
        log("ok: %d new, %d new failed, %d pending" % (added, failed, len(state["pending"]) +
                                                       sum(f["status"] == "new" for f in state["failures"])))
    return 0


def done(target, path=STATE, now=None):
    """Mark the pending items for one issue or PR number, or one failed request ID, handled."""
    now = int(time.time() if now is None else now)
    with locked(path):
        state = load(path)
        if state is None:
            return 0
        count = 0
        if REQUEST.fullmatch(target):
            for entry in state["failures"]:
                if entry["id"] == target and entry["status"] == "new":
                    entry.update(status="handled", handled_at=iso(now))
                    count += 1
        elif target.isdigit():
            keep = []
            for entry in state["pending"]:
                if entry["number"] == int(target):
                    state["handled"].append(dict(entry, status="handled", handled_at=iso(now)))
                    count += 1
                else:
                    keep.append(entry)
            state["pending"] = keep
            state["handled"] = state["handled"][-HANDLED_KEEP:]
        else:
            raise ValueError("give an issue or pull request number, or a request ID")
        if count:
            save(state, path)
        return count


def listing(path=STATE):
    state = load(path)
    if state is None:
        return dict(pending=[], failures=[], last_poll=None, last_ok=None, last_error=None)
    return dict(pending=state["pending"], failures=[f for f in state["failures"] if f["status"] == "new"],
                last_poll=state["last_poll"], last_ok=state["last_ok"], last_error=state["last_error"])


def main(argv=None):
    parser = argparse.ArgumentParser(prog="fleet intake", description="Intake watch (detection only).")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("poll", help="check GitHub and the ledger once (the timer runs this)")
    sub.add_parser("list", help="print pending items and new failures as JSON")
    mark = sub.add_parser("done", help="mark an issue or PR number, or a failed request ID, handled")
    mark.add_argument("target")
    args = parser.parse_args(argv)
    if args.command == "poll":
        return poll()
    if args.command == "list":
        print(json.dumps(listing(), indent=2))
        return 0
    try:
        count = done(args.target)
    except ValueError as error:
        parser.error(str(error))
    print(json.dumps(dict(target=args.target, handled=count)))
    return 0 if count else 1


if __name__ == "__main__":
    sys.exit(main())

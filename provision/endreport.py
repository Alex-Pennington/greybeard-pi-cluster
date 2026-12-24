"""End reports: say on GitHub that a request ended, and ask a Tyr for the detailed report.

`poll` (greybeard-endreport.timer, every 5 minutes) reads the request ledger and never writes to it. For
each non-soak general request that ended after the first run it posts, through gh's own login:

1. one comment on the workload's issue (GENERAL_ISSUES in viewer/server.py): state, times and counts;
2. one "Question for Tyr:" per thread for the requests not yet asked about: on the workload's issue, after
   its end comment, or on the desk's home thread when the request has no issue. A round of questions starts
   at most once an hour. The desk timer (desk.py) starts a session for them when no live one answers.

Why the issue and not the home thread: desk.open_questions takes any later owner comment starting "Tyr:" in
a thread as the answer to every earlier question there, so on a shared thread one asker's answer would
close another's question.

"sending" is on disk before each post, so a post whose outcome was never saved is looked for by its marker
before it is made again. A comment carries counts and fixed words only: never a board name, an address, a
path or a raw result. It is outside every pin, and its only file is ~/.local/state/greybeard/endreport.json.
"""
import argparse
from collections import Counter
import json
import math
import os
from pathlib import Path
import re
import sys
import time
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import autoqueue  # noqa: E402  reuse requeues() and split_map(); it is not changed
import ci_bundle  # noqa: E402  REFUSE, the restricted workloads; it is not changed
import desk  # noqa: E402  reuse post(), save(), locked(), owners_open_pull(); it is not changed
import intake  # noqa: E402

REPO = intake.REPO
STATE = Path.home() / ".local" / "state" / "greybeard" / "endreport.json"
VERSION = 2
FOOTER = "Posted by the Greybeard end-report timer (greybeard-endreport.timer)"
GUIDE = "https://github.com/%s/blob/main/MANAGEMENT.md#end-reports" % REPO
WORKLOAD = re.compile(r"[a-z0-9][a-z0-9-]{0,79}/[a-z0-9][a-z0-9-]{0,79}")
RECEIPT = re.compile(r"([0-9a-f]{32})\.zip")
EXIT = re.compile(rb"-?[0-9]{1,5}")
PRIVATE = re.compile(r"mars-suite/recording-segments-.*")   # bundles or inputs hold private recordings
EXIT_BYTES = 64
METRICS_BYTES = 20 << 20    # a whole receipt is at most 17 MiB (general_job)
COUNT_SECONDS = 240         # counting one request; past it the counts are called unavailable
POSTS_PER_POLL = 5          # issue comments tried in one poll
TRIES = 5                   # tries at every poll, then one an hour
RETRY = 3600
QUESTION_EVERY = 3600       # a round of questions at most this often; the desk starts at most 6 sessions a day
QUESTION_MAX = 50           # requests in one question
QUESTIONS_PER_POLL = 4      # question comments tried in one poll
HOME = "home"               # where a question for requests without an issue goes


def log(line):
    print("endreport: " + line, flush=True)


# ---- state --------------------------------------------------------------------------------------------
def empty():
    return dict(version=VERSION, repo=REPO, baseline_at=None, baseline=[], unread=[], hold=False,
                last_poll=None, reports={}, questions={}, last_round=None, last_question=None, home_thread=None)


def load(path=STATE):
    """The state, or None when there is no file yet. A damaged file raises: it is never overwritten."""
    try:
        data = json.loads(path.read_bytes())
    except FileNotFoundError:
        return None
    if not isinstance(data, dict) or data.get("version") != VERSION:
        raise ValueError("end-report state has an unknown shape")
    return dict(empty(), **data)


def comment(marker):
    return dict(status="waiting", tries=0, tried=0, thread=None, marker="<!-- greybeard-endreport %s -->" % marker)


# ---- the ledger, read-only ----------------------------------------------------------------------------
def ended(item, ledger):
    """True when the request has its final state. One that the controller queued again, or is about to,
    goes on under a new request, which gets its own report."""
    return (item["status"] in ledger.DONE and not item.get("requeued_to")
            and not autoqueue.requeues(item, ledger))


def survey(state, ledger, now):
    """Add an entry for each request that ended and is owed a report. The first run is the baseline."""
    first = state["baseline_at"] is None
    known, unread = set(state["baseline"]) | set(state["reports"]), 0
    for identifier in ledger.ids():
        if identifier in known:
            continue
        try:
            item = ledger.get(identifier)
            if item.get("runner") != "general" or item.get("soak") or not ended(item, ledger):
                continue
            name, finished = item["workload"], item.get("finished")
        except Exception:  # noqa: BLE001  an unreadable record is read again at the next poll
            unread += 1
            if first:
                state["unread"].append(identifier)
            continue
        if first or (identifier in state["unread"] and moment(finished) and finished < state["baseline_at"]):
            state["baseline"].append(identifier)
            continue
        state["reports"][identifier] = dict(
            workload=name if type(name) is str and WORKLOAD.fullmatch(name) else None,
            state=item["status"], noticed=now, asked=False, comment=comment("request " + identifier))
        log("%s ended %s" % (identifier, item["status"]))
    if unread:
        log("%d unreadable request record(s)" % unread)
    if first:
        state["baseline_at"] = now
        log("baseline: %d requests had already ended" % len(state["baseline"]))


def issue_map():
    """GENERAL_ISSUES, parsed without running the viewer."""
    return autoqueue.split_map((desk.ROOT / autoqueue.MAP).read_bytes())[1]


def find_issues(state, issues):
    """Fix each new entry's issue number, or None when its workload has no entry. A map that cannot be
    read now (the checkout may be updating) leaves them for the next poll."""
    new = [entry for entry in state["reports"].values() if "issue" not in entry]
    if not new:
        return
    try:
        known = issues()
    except (OSError, ValueError, SyntaxError, TypeError) as error:
        log("reports wait: GENERAL_ISSUES not read: %s" % type(error).__name__)
        return
    for entry in new:
        number = known.get(entry["workload"])
        entry["issue"] = number if type(number) is int and 0 < number <= 100000 else None
        if entry["issue"] is None:
            entry["comment"]["status"] = "no issue"


def withhold(state):
    """Nothing about a private workload is posted, not even its name: the repository is public. Private are the
    packed recordings, whatever GENERAL_ISSUES says, and a restricted workload that has no issue."""
    for identifier, entry in state["reports"].items():
        name = entry["workload"] or ""
        if "issue" in entry and entry["comment"]["status"] in ("waiting", "no issue") and not entry["asked"] and (
                PRIVATE.fullmatch(name) or (entry["issue"] is None and name in ci_bundle.REFUSE)):
            entry.update(issue=None, asked=True)
            entry["comment"]["status"] = "private"
            log("%s is private: nothing is posted" % identifier)


# ---- counting -----------------------------------------------------------------------------------------
def member(archive, name, limit):
    with archive.open(name) as source:
        raw = source.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("oversize member")
    return raw


def receipt(folder, name):
    """(task, exit code, wall seconds) of one accepted receipt. Only two members are read."""
    fd = os.open(folder / name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as raw, zipfile.ZipFile(raw) as archive:
        code = member(archive, "attempt/exit", EXIT_BYTES).strip()
        row = json.loads(member(archive, "metrics.json", METRICS_BYTES))
    task, wall = row["task"], row["wall"]
    if (not EXIT.fullmatch(code) or type(task) is not str or type(wall) not in (int, float)
            or not math.isfinite(wall) or wall < 0):
        raise ValueError("malformed receipt")
    return task, int(code), wall


def count(item, pool, clock=time.monotonic):
    """Counts over the accepted receipts of the last attempt, one receipt at a time, or None.

    accepted/ of jobs/REQUEST-ATTEMPT holds every result the request counts: its own, and hard links to
    those carried over from earlier requests, which its `carried` file names. So one folder is the whole
    request, and adding the folders of a requeue chain would count carried tasks twice."""
    attempts = item.get("attempts")
    if attempts == 0:
        return dict(tasks=0, exits=Counter(), seconds=0, carried=0, unreadable=0)
    if type(attempts) is not int or attempts < 0:
        return None
    root, end = pool / "jobs" / ("%s-%d" % (item["id"], attempts)), clock() + COUNT_SECONDS
    try:
        carried = set(json.loads((root / "carried").read_bytes())["tasks"])
    except FileNotFoundError:
        carried = set()
    except (OSError, ValueError, KeyError, TypeError):
        carried = None
    seen, exits, seconds, brought, unreadable = set(), Counter(), 0, 0, 0
    try:
        with os.scandir(root / "accepted") as entries:
            for found in entries:
                match = RECEIPT.fullmatch(found.name)
                if not match:
                    continue
                if clock() > end:
                    log("%s: counting took over %d s" % (item["id"], COUNT_SECONDS))
                    return None
                try:
                    task, code, wall = receipt(root / "accepted", found.name)
                except Exception:  # noqa: BLE001  counted, never a crash
                    unreadable += 1
                    continue
                if task in seen:
                    continue
                seen.add(task)
                exits[code] += 1
                seconds += wall
                brought += carried is not None and match[1] in carried
    except OSError as error:
        log("%s: receipts not listed: %s" % (item["id"], type(error).__name__))
        return None
    if unreadable and not seen:
        return None
    return dict(tasks=len(seen), exits=exits, seconds=seconds, unreadable=unreadable,
                carried=brought if carried is not None else None)


# ---- the two comments ---------------------------------------------------------------------------------
def moment(value):
    return type(value) in (int, float) and 0 < value < 4102444800


def end_body(entry, item, counts):
    """The comment on the workload's issue. Fixed words, a checked name, times and counts."""
    start = intake.iso(item["started"]) if moment(item.get("started")) else (
        "never started" if item.get("attempts") == 0 else "not recorded")
    end = intake.iso(item["finished"]) if moment(item.get("finished")) else (
        "not recorded; noticed %s" % intake.iso(entry["noticed"]))
    lines = ["End of job", "", "- Workload: `%s`" % entry["workload"], "- Request: `%s`" % item["id"],
             "- Final state: %s" % entry["state"], "- Start (UTC): " + start, "- End (UTC): " + end]
    if counts is None:
        lines.append("- Counts are unavailable: the accepted results could not be read.")
    else:
        lines.append("- Accepted tasks: %d%s" % (counts["tasks"], ", of which %d carried over from earlier requests"
                                                 % counts["carried"] if counts["carried"] else ""))
        if counts["exits"]:
            lines.append("- Accepted tasks per exit code: " + ", ".join(
                "exit %d: %d" % row for row in sorted(counts["exits"].items())))
        lines.append("- Compute time of the accepted tasks: %.1f hours in total" % (counts["seconds"] / 3600))
        if counts["unreadable"]:
            lines.append("- Unreadable results, not counted above: %d" % counts["unreadable"])
        if any(counts["exits"][code] for code in counts["exits"] if code):
            lines += ["", "A non-zero exit code can be a valid scientific result. The verifier accepted every "
                          "task counted here."]
    return "\n".join(lines + ["", FOOTER, "", entry["comment"]["marker"]])


def question_body(rows, marker):
    """A question on one thread. Fixed words, checked names, request IDs and issue numbers."""
    lines = ["Question for Tyr: please write the detailed end report of each request listed here and post it in "
             "this thread. How to write it: " + GUIDE, ""]
    for identifier, entry in rows:
        name = "`%s`" % entry["workload"] if entry["workload"] else "(name not in the expected form)"
        where = "issue #%d" % entry["issue"] if entry["issue"] else (
            "no issue number: GENERAL_ISSUES has no entry for it, so no end comment was posted")
        lines.append("- Workload %s, request `%s`, %s" % (name, identifier, where))
    return "\n".join(lines + ["", FOOTER, "", marker])


# ---- posting ------------------------------------------------------------------------------------------
def due(record, now):
    return record["tries"] < TRIES or now - record["tried"] >= RETRY


def deliver(state, record, thread, body, path, now, get, send):
    """One try at one comment: True when it is on its thread. "sending" and the thread are saved before the
    post, so after a crash the marker is looked for on the thread it may have reached."""
    record["tries"] += 1
    record["tried"] = now
    desk.save(state, path)
    try:
        if record["status"] == "sending" and any(
                intake.owner(c) and (c.get("body") or "").strip().endswith(record["marker"])
                for c in get("repos/%s/issues/%d/comments?per_page=100" % (REPO, record["thread"]))):
            return True
        record.update(status="sending", thread=thread, posted=now)
        desk.save(state, path)
        send(thread, body)
    except Exception as error:  # noqa: BLE001  one comment's fault never stops another's
        log("comment on #%d not posted, try %d: %s" % (thread, record["tries"], type(error).__name__))
        return False
    return True


def tell_issues(state, ledger, pool, path, now, get, send):
    """At most one comment per request. The least tried go first, so failing ones never block new ones."""
    waiting = [(entry["comment"]["tries"], identifier) for identifier, entry in state["reports"].items()
               if entry.get("issue") and entry["comment"]["status"] != "sent" and due(entry["comment"], now)]
    for _, identifier in sorted(waiting)[:POSTS_PER_POLL]:
        entry = state["reports"][identifier]
        record = entry["comment"]
        if "body" not in record:        # counted once, so every try posts the same text
            try:
                item = ledger.get(identifier)
                record["body"] = end_body(entry, item, count(item, pool))
            except Exception as error:  # noqa: BLE001
                record["tries"], record["tried"] = record["tries"] + 1, now
                log("%s: report not made: %s" % (identifier, type(error).__name__))
                continue
        if deliver(state, record, entry["issue"], record["body"], path, now, get, send):
            record["status"] = "sent"
            del record["body"]
            desk.save(state, path)
            log("%s reported on #%d" % (identifier, entry["issue"]))


def desk_home(path):
    """The desk's home thread. Its state is only read; without a file the desk's own default holds."""
    home = (desk.load(path) or desk.empty())["home_pr"]
    if type(home) is not int or home < 1:
        raise ValueError("home_pr")
    return home


def ready(entry):
    """Its end comment is on the issue, or there is none to wait for, or it has failed TRIES times: a question
    never waits for ever on a failing end comment."""
    record = entry["comment"]
    return record["status"] in ("sent", "no issue") or record["tries"] >= TRIES


def start_round(state, now):
    """At most once an hour: one new question per thread that has requests not yet asked about and no
    question of its own still to post. The requests of a question are fixed when it is made."""
    if state["last_round"] is not None and now - state["last_round"] < QUESTION_EVERY:
        return
    busy = {record["where"] for record in state["questions"].values()}
    claimed = {identifier for record in state["questions"].values() for identifier in record["ids"]}
    groups = {}
    for identifier, entry in sorted(state["reports"].items()):
        if entry["asked"] or "issue" not in entry or identifier in claimed or not ready(entry):
            continue
        where = entry["issue"] or HOME
        if where not in busy:
            groups.setdefault(where, []).append(identifier)
    for where, ids in groups.items():
        ids = ids[:QUESTION_MAX]
        state["questions"][ids[0]] = dict(comment("question " + ids[0]), where=where, ids=ids, made=now)
    if groups:
        state["last_round"] = now
        log("round: %d question(s) to post" % len(groups))


def ask(state, path, desk_path, now, get, send):
    """Post the questions that are due, each on its own thread. Fewer tries first, so a failing or locked
    thread never takes the place of another; the home thread is read once, only when its question is due."""
    start_round(state, now)
    desk.save(state, path)
    due_now = sorted((record["tries"], key) for key, record in state["questions"].items() if due(record, now))
    home, tried = None, 0
    for _, key in due_now:
        if tried >= QUESTIONS_PER_POLL:
            break
        record = state["questions"][key]
        thread = record["where"]
        if thread == HOME:
            if home is None:
                home = False
                try:
                    number = desk_home(desk_path)
                    state["home_thread"] = "open" if desk.owners_open_pull(get, number) else "closed"
                except Exception as error:  # noqa: BLE001
                    state["home_thread"] = "unreadable"
                    log("question waits: home thread not read: %s" % type(error).__name__)
                else:
                    if state["home_thread"] == "open":
                        home = number
                    else:
                        log("question waits: home thread #%d is closed or not an open pull request" % number)
                desk.save(state, path)
            if not home:
                continue            # no try is counted: it is posted once the home thread is open
            thread = home
        tried += 1
        body = question_body([(identifier, state["reports"][identifier]) for identifier in record["ids"]],
                             record["marker"])
        if deliver(state, record, thread, body, path, now, get, send):
            for identifier in record["ids"]:
                state["reports"][identifier]["asked"] = True
            state["last_question"] = record["posted"]
            del state["questions"][key]
            desk.save(state, path)
            log("asked for %d detailed report(s) on #%d" % (len(record["ids"]), record["thread"]))


# ---- poll, status, hold -------------------------------------------------------------------------------
def poll(path=STATE, get=intake.gh, send=desk.post, ledger=None, pool=None, issues=issue_map,
         desk_path=desk.STATE, now=None):
    if ledger is None:
        import spool as ledger  # noqa: PLC0415  read-only use
    pool = pool or autoqueue.POOL
    now = int(time.time() if now is None else now)
    with desk.locked(path):
        try:
            state = load(path) or empty()
        except (OSError, ValueError) as error:
            log("state file unreadable, left untouched: %s" % type(error).__name__)
            return 1
        try:
            survey(state, ledger, now)
        except OSError as error:
            log("ledger not read: %s" % type(error).__name__)
            if state["baseline_at"] is None:
                return 1
        find_issues(state, issues)
        withhold(state)
        state["last_poll"] = intake.iso(now)
        desk.save(state, path)
        if state["hold"]:
            log("held: nothing is posted")
            return 0
        tell_issues(state, ledger, pool, path, now, get, send)
        ask(state, path, desk_path, now, get, send)
        desk.save(state, path)
    return 0


def status(path=STATE):
    state = load(path) or empty()
    rows = [dict(request=identifier, workload=entry["workload"], state=entry["state"], issue=entry.get("issue"),
                 comment=entry["comment"]["status"], tries=entry["comment"]["tries"], asked=entry["asked"])
            for identifier, entry in sorted(state["reports"].items())]
    questions = [dict(thread=record["where"], tried_on=record["thread"], status=record["status"],
                      tries=record["tries"], requests=record["ids"])
                 for _, record in sorted(state["questions"].items())]
    return dict(hold=state["hold"], last_poll=state["last_poll"], home_thread=state["home_thread"],
                reported=sum(row["comment"] == "sent" for row in rows),
                private=sum(row["comment"] == "private" for row in rows),
                last_round=intake.iso(state["last_round"]) if state["last_round"] else None,
                last_question=intake.iso(state["last_question"]) if state["last_question"] else None,
                questions=questions,
                waiting=[row for row in rows if row["comment"] in ("waiting", "sending") or not row["asked"]])


def set_hold(value, path=STATE):
    with desk.locked(path):
        state = load(path) or empty()
        state["hold"] = value
        desk.save(state, path)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="fleet reports", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("status", help="print the reports and the question still to be posted as JSON")
    sub.add_parser("poll", help="read the ledger once and post what is due (the timer runs this)")
    sub.add_parser("hold", help="post nothing until `resume`; ended requests are still noted")
    sub.add_parser("resume", help="post again")
    args = parser.parse_args(argv)
    if args.command == "poll":
        return poll()
    if args.command == "status":
        print(json.dumps(status(), indent=2))
        return 0
    set_hold(args.command == "hold")
    print(json.dumps(dict(hold=args.command == "hold")))
    return 0


if __name__ == "__main__":
    sys.exit(main())

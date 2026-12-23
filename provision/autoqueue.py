"""Unattended intake on the controller: take reviewed, merged and registered workloads from GitHub main
to the queue, with no agent.

    autoqueue.py run                      one pass (greybeard-autoqueue.timer, every 5 minutes)
    autoqueue.py check                    what a pass would do to the checkout; changes no file or queue
    autoqueue.py status | hold | resume   show the state, or stop and restart new intake
    autoqueue.py retry PROJECT/JOB        try a refused ticket again
    autoqueue.py register PROJECT/JOB --pr N --run URL    (reviewer side) write the pin, map and ticket

Alex, 2026-12-23: the cloud reviews, merges and registers; the controller runs this script. One pass:

1. Fast-forwards the live checkout to GitHub main, only when every change is data this script may take
   (`unsafe`): workloads/, docs/, registry.json, tickets.json, the two logs and new GENERAL_ISSUES
   entries. Any other change, controller code above all, holds the update for a person. It then pushes
   main to the controller's own `saga` remote, never by force, so its GitHub mirror stays in step.
2. For each new ticket in provision/tickets.json: the pull request must be merged, its last cloud review
   must be READY for its final head, and the workload folder must be unchanged since that head. Then
   ci_bundle.fetch verifies the attested CI bundle and stages it, the submission's verifier cases run in
   the verifier sandbox (`qualify`), and the workload is enqueued once.
3. Posts one comment per outcome on the pull request: queued, refused or waiting, then the end. A comment
   carries counts and states only, never a board name, address, path or raw result.

A ticket never makes a second pass: a workload whose pin is already in the ledger is not queued again.
Restricted bundles are refused by ci_bundle and keep the local build. This file is in no pin list, so
changing it moves no fingerprint, and it is never part of what it may deploy.
"""
import argparse
import ast
import contextlib
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time

import ci_bundle
import general_job
import intake
from inventory import POOL, ROOT, atomic

HERE = Path(__file__).resolve().parent
REPO = intake.REPO
OWNER = REPO.split("/")[0]
SOURCE = "https://github.com/%s.git" % REPO
BARE = "saga"            # the controller's own bare repository, which feeds the GitHub mirror
TICKETS = "provision/tickets.json"
REGISTRY = "provision/registry.json"
MAP = "viewer/server.py"
FOLDERS = ("workloads/", "docs/")
FILES = (REGISTRY, TICKETS, "ENGINEERING_LOG.md", "PROGRESS.md")
MODES = ("100644", "100755")
READY, CHANGES = "CLOUD REVIEW: READY", "CLOUD REVIEW: CHANGES NEEDED"
FOOTER = intake.AUTOQUEUE
TRIES = 3                # passes that may fail on one ticket before it is refused
CASE_BYTES = 4 << 20     # all files of one verifier case
PATHS = re.compile(r"(?<![\w:/.])/(?!/)[^\s'\",;)]+")
HEX40 = re.compile(r"[0-9a-f]{40}")


class Refused(ValueError):
    """This ticket is not queued. The message is written here, so it is safe to publish."""


class Held(Exception):
    """The checkout was not updated. The message is safe to publish."""


def refuse(ok, why):
    if not ok:
        raise Refused(why)


def hold(ok, why):
    if not ok:
        raise Held(why)


def log(line):
    print("autoqueue: " + line, flush=True)


def public(error):
    """An error as one line for a public comment: no local path, and only the class of an unexpected one."""
    if not isinstance(error, ValueError) or isinstance(error, (json.JSONDecodeError, UnicodeError)):
        return type(error).__name__
    return intake.clean(PATHS.sub("[path]", ci_bundle.scrub(str(error))), 400)


# ---- tickets ------------------------------------------------------------------------------------------
def canonical(data):
    return (json.dumps(data, indent=2, sort_keys=True) + "\n").encode()


def load_tickets(raw):
    """{"PROJECT/JOB": {"manifest": pin, "pr": N, "run": URL}}, canonical like registry.json."""
    try:
        data = json.loads(raw)
    except ValueError:
        raise Refused("tickets.json is not JSON") from None
    refuse(type(data) is dict and canonical(data) == raw, "tickets.json is not in its canonical layout")
    for name, row in data.items():
        refuse(general_job.NAME.fullmatch(name) and type(row) is dict and set(row) == {"manifest", "pr", "run"}
               and type(row["manifest"]) is str and general_job.HEX64.fullmatch(row["manifest"])
               and type(row["pr"]) is int and row["pr"] > 0
               and type(row["run"]) is str and ci_bundle.RUN_URL.fullmatch(row["run"]),
               "tickets.json has a malformed ticket")
    return data


def ident(name, row):
    """A corrected pull request or run URL makes a new ticket, so the reviewer can repair a refused one."""
    return "%s@%s@%d@%s" % (name, row["manifest"], row["pr"], row["run"])


# ---- the checkout -------------------------------------------------------------------------------------
def git(*args, root=None):
    done = subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "-C", str(root or ROOT), *args],
                          capture_output=True, timeout=180, check=False,
                          env=dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0", LC_ALL="C"))
    if done.returncode:
        raise subprocess.CalledProcessError(done.returncode, ["git", args[0]], done.stdout, done.stderr)
    return done.stdout


def ancestor(old, new):
    try:
        git("merge-base", "--is-ancestor", old, new)
    except subprocess.CalledProcessError as error:
        if error.returncode == 1:
            return False
        raise
    return True


def split_map(raw):
    """(the module without GENERAL_ISSUES, the map). Comments do not count; anything else does."""
    tree, found = ast.parse(raw), []
    for node in list(tree.body):
        if (isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name)
                and node.targets[0].id == "GENERAL_ISSUES"):
            found.append(ast.literal_eval(node.value))
            tree.body.remove(node)
    if len(found) != 1 or type(found[0]) is not dict:
        raise ValueError("GENERAL_ISSUES")
    return ast.dump(tree), found[0]


def map_only(old, new):
    """True when the viewer differs only by added GENERAL_ISSUES entries."""
    try:
        (rest, before), (rest_new, after) = split_map(old), split_map(new)
    except (SyntaxError, ValueError, TypeError):
        return False
    return (rest == rest_new and all(name in after and after[name] == n for name, n in before.items())
            and all(type(k) is str and general_job.NAME.fullmatch(k) and type(v) is int and 0 < v <= 100000
                    for k, v in after.items()))


def unsafe(old, new, busy):
    """Why the change from commit `old` to `new` needs a person, or None."""
    fields = git("diff", "--raw", "-z", "--no-renames", "--no-abbrev", old, new).decode().split("\0")
    for meta, path in zip(fields[0::2], fields[1::2]):
        mode = meta.split()[1]
        if path == MAP and mode in MODES:
            if not map_only(git("show", old + ":" + MAP), git("show", new + ":" + MAP)):
                return "viewer/server.py changes more than GENERAL_ISSUES"
        elif not (path in FILES or path.startswith(FOLDERS)):
            return "%s is not workload data" % intake.clean(path, 120)
        elif mode not in MODES:
            return "%s is deleted or is not a regular file" % intake.clean(path, 120)
        elif any(path == "workloads/%s/job.yaml" % name for name in busy):
            return "%s changes while its workload is unfinished" % path
    before = general_job.load_registry(git("show", old + ":" + REGISTRY))
    try:
        after = general_job.load_registry(git("show", new + ":" + REGISTRY))
        load_tickets(git("show", new + ":" + TICKETS))
    except ValueError:
        return "registry.json or tickets.json is malformed"
    for name, pin in before.items():
        if name not in after:
            return "registry.json drops %s" % name
        if after[name] != pin and name in busy:
            return "registry.json re-pins %s while it is unfinished" % name
    return None


def clean_head():
    """HEAD of the live checkout. Raises Held when it is not a clean main."""
    hold(git("rev-parse", "--abbrev-ref", "HEAD").strip() == b"main", "the live checkout is not on main")
    hold(not git("status", "--porcelain", "--untracked-files=no").strip(), "the live checkout has local changes")
    return git("rev-parse", "HEAD").decode().strip()


def target():
    """(HEAD, GitHub main) after fetching main."""
    old = clean_head()
    git("fetch", "--quiet", "--no-tags", SOURCE, "refs/heads/main")
    return old, git("rev-parse", "FETCH_HEAD").decode().strip()


def bare_main():
    """main of the `saga` remote, fetched, or None when the checkout has no such remote."""
    if BARE.encode() not in git("remote").split():
        return None
    git("fetch", "--quiet", "--no-tags", BARE, "refs/heads/main:refs/remotes/%s/main" % BARE)
    return git("rev-parse", "refs/remotes/%s/main" % BARE).decode().strip()


def give_back(bare, new):
    """Push GitHub main to the bare repository, never by force. Without this a merge made on GitHub
    blocks the bare repository's next push to its mirror."""
    if bare and bare != new and ancestor(bare, new):
        git("push", "--quiet", BARE, "%s:refs/heads/main" % new)
        log("%s main %s -> %s" % (BARE, bare[:12], new[:12]))


def update(busy, dry=False):
    """Fast-forward the live checkout to GitHub main. Returns (state, new commit or None)."""
    old, new = target()
    bare = bare_main()
    hold(not bare or ancestor(bare, new) or ancestor(new, bare), "the saga remote and GitHub main have diverged")
    if ancestor(new, old):          # equal, or the controller is ahead of a lagging mirror
        if not dry:
            give_back(bare, new)    # a push that failed last time
        return "current", None
    if not ancestor(old, new):
        raise Held("the live checkout and GitHub main have diverged")
    why = unsafe(old, new, busy)
    if why:
        raise Held(why)
    if not dry:
        # A person may have deployed here since the check above. A deploy still running holds index.lock,
        # so the merge fails and the next pass tries again.
        hold(clean_head() == old, "the live checkout moved during the pass")
        git("merge", "--quiet", "--ff-only", new)
        log("checkout %s -> %s" % (old[:12], new[:12]))
        give_back(bare, new)
    return "updated", new


def blocked_tickets():
    """The tickets on the fetched GitHub main, for the notice that an update is held."""
    try:
        return load_tickets(git("show", "FETCH_HEAD:" + TICKETS))
    except (ValueError, OSError, subprocess.SubprocessError):
        return {}


# ---- admission ----------------------------------------------------------------------------------------
def reviewed(name, row, get):
    """The final head of the merged pull request, when its last cloud review is READY for that head."""
    pr = get("repos/%s/pulls/%d" % (REPO, row["pr"]))
    pr = pr[0] if isinstance(pr, list) else pr      # gh --slurp wraps a single object
    refuse(pr.get("merged") is True and pr["base"]["ref"] == "main", "the pull request is not merged into main")
    head = pr["head"]["sha"]
    refuse(type(head) is str and HEX40.fullmatch(head), "the pull request has no head commit")
    verdict = None
    for comment in get("repos/%s/issues/%d/comments?per_page=100" % (REPO, row["pr"])):
        body = (comment.get("body") or "").strip()
        if ((comment.get("user") or {}).get("login") or "").lower() == OWNER.lower() \
                and body.startswith((READY, CHANGES)):
            verdict = body
    refuse(verdict is not None, "the pull request has no cloud review")
    refuse(verdict.startswith(READY), "the last cloud review asks for changes")
    refuse(head in verdict, "the last cloud review is not of the final head commit")
    refuse(ancestor(head, "HEAD"), "the reviewed commit is not in main; merge with a merge commit")
    refuse(not git("diff", "--name-only", head, "HEAD", "--", "workloads/%s" % name).strip(),
           "the workload folder changed after the reviewed commit")
    return head


def cases(folder, spec):
    """The submission's verifier cases: qualify/cases.json and one folder of attempt files per case."""
    root = folder / "qualify"
    refuse((root / "cases.json").is_file(), "the workload has no qualify/cases.json")
    rows = json.loads((root / "cases.json").read_bytes())
    refuse(type(rows) is list and 2 <= len(rows) <= 32, "qualify/cases.json must list 2 to 32 cases")
    tasks, out, names = {t["id"]: t for t in spec["tasks"]}, [], set()
    for row in rows:
        refuse(type(row) is dict and set(row) == {"name", "task", "exit", "expect"}
               and type(row["name"]) is str and re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", row["name"])
               and row["name"] not in names and type(row["task"]) is str and row["task"] in tasks
               and type(row["exit"]) is int and 0 <= row["exit"] <= 255
               and row["expect"] in ("accept", "reject"), "qualify/cases.json has a malformed case")
        names.add(row["name"])
        files, total, base = {}, 0, root / row["name"]
        for path in sorted(base.rglob("*")) if base.is_dir() else []:
            refuse(not path.is_symlink(), "a qualify case holds a symbolic link")
            if path.is_file():
                total += path.stat().st_size
                refuse(total <= CASE_BYTES, "a qualify case is over 4 MiB")
                files[path.relative_to(base).as_posix()] = path.read_bytes()
        refuse("exit" not in files, "a qualify case may not hold a file named exit")
        out.append((row, tasks[row["task"]], files))
    refuse({row["expect"] for row, _, _ in out} == {"accept", "reject"},
           "qualify/cases.json needs an accepted and a rejected case")
    return out


def qualify(name, spec):
    """Run every case through the root-owned verifier sandbox, laid out as general_job.verify does."""
    rows = cases(general_job.WORKLOADS / name, spec)
    general_job.preflight()
    bundle = general_job.staged_bundle(str(general_job.bundle_path(name, spec)), spec["bundle"]["sha256"])
    for row, task, files in rows:
        attempt = Path(tempfile.mkdtemp(prefix="a", dir=general_job.STAGE))
        try:
            argv = general_job.expand(spec["verifier"]["argv"], general_job.values(
                task, attempt_dir="/verify/attempt", exit=row["exit"]))
            atomic(attempt / "argv.json", json.dumps(argv))
            for rel, raw in {**files, "exit": b"%d\n" % row["exit"]}.items():
                dest = attempt / "attempt" / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(raw)
            for path in attempt.rglob("*"):
                path.chmod(0o755 if path.is_dir() else 0o644)
            attempt.chmod(0o755)
            code = general_job.sandbox(dict(bundle=bundle, attempt=attempt), spec)
        finally:
            shutil.rmtree(attempt, ignore_errors=True)
        got = "accept" if code in spec["verifier"]["accept_exit"] else "reject"
        refuse(got == row["expect"], "the verifier gave %s for case %s, expected %s" % (got, row["name"], row["expect"]))
    return len(rows)


def queued(name, pin, ledger):
    """The newest primary request of this exact workload pin, or None."""
    found = None
    for identifier in ledger.ids():
        item = ledger.get(identifier)       # an unreadable record stops intake: it could be this one
        if item.get("workload") == name and item.get("manifest") == pin and not item.get("soak"):
            found = max(found or identifier, identifier)
    return found


def admit(name, row, get, ledger, policy):
    """Everything between a ticket and the queue. Returns (request ID, whether this pass queued it)."""
    spec, pin = general_job.approved(name)
    refuse(pin == row["manifest"], "the ticket's manifest differs from registry.json")
    known = queued(name, pin, ledger)
    if known:
        return known, False
    ci_bundle.source_repo(spec, name)       # refuses a restricted or non-GitHub source before any download
    reviewed(name, row, get)
    ci_bundle.fetch(name, row["run"])
    qualify(name, spec)
    return ledger.enqueue(policy(), None, name)["id"], True


# ---- reports ------------------------------------------------------------------------------------------
def post(number, body):
    """One comment on a pull request through gh's own login."""
    done = subprocess.run(["gh", "api", "--method", "POST", "repos/%s/issues/%d/comments" % (REPO, number),
                           "--input", "-"], input=json.dumps(dict(body=body)).encode(), capture_output=True,
                          timeout=60, check=False, env=dict(os.environ, GH_PROMPT_DISABLED="1"))
    if done.returncode:
        raise intake.Unavailable("gh exit %d" % done.returncode)


def say(entry, stage, text):
    """Keep a report until it is posted: at most one per stage of a ticket."""
    if stage not in entry["said"]:
        entry["outbox"].append(dict(stage=stage, body=text + "\n\n" + FOOTER))
        entry["said"].append(stage)


def flush(state, send):
    for entry in state["tickets"].values():
        while entry["outbox"]:
            send(entry["pr"], entry["outbox"][0]["body"])
            entry["outbox"].pop(0)
            save(state)


def latest(identifier, ledger):
    """The request that now stands for this one, after any automatic requeue."""
    for _ in range(100):
        item = ledger.get(identifier)
        if not item.get("requeued_to"):
            return item
        identifier = item["requeued_to"]
    raise ValueError("requeue chain")


def follow(name, entry, ledger):
    item = latest(entry["request"], ledger)
    entry["request"] = item["id"]
    if item["status"] not in ledger.DONE:
        return
    if (item.get("failure") or "").startswith(ledger.BUILD_STOPS) and not item.get("not_requeued"):
        return      # the controller is about to queue it again by itself (spool.requeue)
    failed = item.get("failed_tasks") or 0
    tasks = "" if item["status"] != "completed" else (
        ", with %d failed task%s" % (failed, "" if failed == 1 else "s") if failed else ", with no failed tasks")
    say(entry, "ended", "AUTOQUEUE: ENDED\n\n`%s` request `%s` ended `%s`%s. The receipts and any failure "
        "detail are on the controller." % (name, item["id"], item["status"], tasks))
    entry["status"] = "ended"


# ---- state and one pass ---------------------------------------------------------------------------------
def folder():
    return POOL / "autoqueue"


def load():
    try:
        return json.loads((folder() / "state.json").read_bytes())
    except FileNotFoundError:
        return dict(tickets={}, held=None, last_run=None)


def save(state):
    atomic(folder() / "state.json", json.dumps(state, indent=1, sort_keys=True))


@contextlib.contextmanager
def locked():
    folder().mkdir(mode=0o700, parents=True, exist_ok=True)
    with open(folder() / "lock", "a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def entry_for(state, name, row):
    return state["tickets"].setdefault(ident(name, row), dict(
        workload=name, pr=row["pr"], status="new", tries=0, request=None, said=[], outbox=[]))


def busy_names(ledger):
    return {item["workload"] for item in map(ledger.get, ledger.ids()) if item["status"] not in ledger.DONE}


def step(state, name, row, get, ledger, policy):
    entry = entry_for(state, name, row)
    if entry["status"] != "new":
        return
    try:
        entry["request"], mine = admit(name, row, get, ledger, policy)
    except Exception as error:  # noqa: BLE001  one ticket's fault never stops the others
        entry["tries"] += 1
        log("%s try %d: %s: %s" % (name, entry["tries"], type(error).__name__, intake.clean(str(error), 400)))
        if isinstance(error, Refused) or entry["tries"] >= TRIES:
            entry["status"] = "refused"
            say(entry, "refused", "AUTOQUEUE: REFUSED\n\n`%s` was not queued: %s." % (name, public(error).rstrip(".")))
    else:
        entry["status"] = "queued"
        log("%s %s request %s" % (name, "queued as" if mine else "already has", entry["request"]))
        say(entry, "queued", "AUTOQUEUE: QUEUED\n\n`%s` %s request `%s`." % (
            name, "passed its bundle and verifier checks and is queued as" if mine else "already has", entry["request"]))
    save(state)


def run(get=intake.gh, send=post, ledger=None, policy=None):
    """One pass. Returns 0, or 1 when the checkout is held for a person."""
    if ledger is None:
        import manage  # noqa: PLC0415  heavy, and only a real pass needs it
        ledger, policy = manage.spool, manage.policy
    with locked():
        state = load()
        state["last_run"] = intake.iso(time.time())
        on_hold = (folder() / "hold").exists()
        if not on_hold:
            why = None
            try:
                update(busy_names(ledger))
            except Held as error:
                why = str(error)
                for name, row in blocked_tickets().items():
                    entry = entry_for(state, name, row)
                    if entry["status"] == "new":
                        say(entry, "waiting", "AUTOQUEUE: WAITING\n\n`%s` waits: the controller did not take the "
                            "latest main by itself, because %s. The cluster agent has to update it." % (name, why))
            except (OSError, ValueError, subprocess.SubprocessError) as error:
                log("checkout not updated: %s" % type(error).__name__)      # tried again next pass
            if why != state["held"]:
                log("checkout held: " + why if why else "checkout no longer held")
            state["held"] = why
            save(state)
            try:
                rows = load_tickets((ROOT / TICKETS).read_bytes())
            except (OSError, ValueError) as error:
                log("tickets unreadable: %s" % type(error).__name__)
                rows = {}
            for name, row in rows.items():
                step(state, name, row, get, ledger, policy)
        for entry in state["tickets"].values():     # reports go on during a hold
            if entry["status"] == "queued":
                try:
                    follow(entry["workload"], entry, ledger)
                except (OSError, ValueError, KeyError) as error:
                    log("%s: request unreadable: %s" % (entry["workload"], type(error).__name__))
        save(state)
        try:
            flush(state, send)
        except (intake.Unavailable, OSError, subprocess.SubprocessError) as error:
            log("reports wait: %s" % intake.clean(str(error), 160))
        return 1 if state["held"] and not on_hold else 0


def retry(name):
    with locked():
        state, count = load(), 0
        for entry in state["tickets"].values():
            if entry["workload"] == name and entry["status"] == "refused":
                entry.update(status="new", tries=0, said=[s for s in entry["said"] if s != "refused"])
                count += 1
        save(state)
    return count


# ---- the reviewer's side --------------------------------------------------------------------------------
def register(name, pr, run_url, root=None):
    """Write the registry pin, the GENERAL_ISSUES entry and the ticket for one reviewed workload."""
    root = Path(root or ROOT)
    refuse(general_job.NAME.fullmatch(name) and name not in ci_bundle.REFUSE, "not a public workload name")
    raw = (root / "workloads" / name / "job.yaml").read_bytes()
    spec = general_job.load(raw)
    refuse(spec["project"] + "/" + spec["job_name"] == name, "the job file names another workload")
    ci_bundle.run_id(run_url, ci_bundle.source_repo(spec, name))
    cases(root / "workloads" / name, spec)
    pin = general_job.sha(raw)
    registry = dict(general_job.load_registry((root / REGISTRY).read_bytes()))
    tickets = load_tickets((root / TICKETS).read_bytes())
    registry[name] = pin
    tickets[name] = dict(manifest=pin, pr=pr, run=run_url)
    old = (root / MAP).read_text()
    new, known = old, split_map(old)[1]
    if name not in known:
        new, count = re.subn(r"(?ms)^(GENERAL_ISSUES = \{\n.*?)^\}", lambda m: '%s    "%s": %d,\n}' % (m[1], name, pr),
                             old, count=1)
        refuse(count == 1 and map_only(old, new), "GENERAL_ISSUES could not be edited")
    elif known[name] != pr:
        log("GENERAL_ISSUES keeps %s on #%d" % (name, known[name]))
    general_job.load_registry(canonical(registry))
    load_tickets(canonical(tickets))
    (root / REGISTRY).write_bytes(canonical(registry))
    (root / TICKETS).write_bytes(canonical(tickets))
    (root / MAP).write_text(new)
    return pin


def main(argv=None):
    parser = argparse.ArgumentParser(prog="fleet autoqueue", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="verb", required=True)
    for verb in ("run", "check", "status", "hold", "resume"):
        sub.add_parser(verb)
    sub.add_parser("retry").add_argument("name", metavar="PROJECT/JOB")
    reg = sub.add_parser("register")
    reg.add_argument("name", metavar="PROJECT/JOB")
    reg.add_argument("--pr", type=int, required=True)
    reg.add_argument("--run", required=True, help="CI run URL in the source repository")
    args = parser.parse_args(argv)
    os.umask(0o077 if args.verb != "register" else 0o022)
    if args.verb == "run":
        return run()
    if args.verb == "check":
        import spool  # noqa: PLC0415  read-only use
        try:
            print(json.dumps(dict(zip(("checkout", "commit"), update(busy_names(spool), dry=True)))))
        except Held as error:
            print(json.dumps(dict(checkout="held", why=str(error))))
        return 0
    if args.verb == "status":
        print(json.dumps(dict(load(), on_hold=(folder() / "hold").exists()), indent=2))
    elif args.verb == "hold":
        folder().mkdir(mode=0o700, parents=True, exist_ok=True)
        (folder() / "hold").touch()
        with locked():      # returns once no pass is running, so a manual deploy may start
            pass
    elif args.verb == "resume":
        (folder() / "hold").unlink(missing_ok=True)
    elif args.verb == "retry":
        return 0 if retry(args.name) else 1
    else:
        try:
            print(register(args.name, args.pr, args.run))
        except (OSError, ValueError) as error:
            sys.exit("refused: %s" % error)
    return 0


if __name__ == "__main__":
    sys.exit(main())

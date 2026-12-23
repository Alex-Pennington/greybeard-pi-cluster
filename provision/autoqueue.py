"""Unattended intake on the controller: take reviewed, merged and registered workloads from GitHub main
to the queue, with no agent.

    autoqueue.py run                      one pass (greybeard-autoqueue.timer, every 5 minutes)
    autoqueue.py check                    what a pass would do to the checkout; it only fetches
    autoqueue.py status | hold | resume   show the state, or stop and restart new intake
    autoqueue.py retry PROJECT/JOB        try a refused ticket again
    autoqueue.py register PROJECT/JOB --pr N --run URL    (reviewer side) write the pin, map and ticket

Alex, 2026-12-23: the cloud reviews, merges and registers; the controller runs this script. One pass:

1. Fast-forwards the live checkout to GitHub main, only when every change is data this script may take
   (`unsafe`): workloads/, docs/, registry.json, tickets.json, the two logs and new GENERAL_ISSUES
   entries. Any other change, controller code above all, holds the update for a person. It then pushes
   main to the controller's own `saga` remote, never by force, so its GitHub mirror stays in step.
2. For each new ticket in provision/tickets.json: the pull request must be merged, that merge must have
   changed the workload's folder, its last cloud review must be READY and name the final head and this
   workload's exact pin, and the folder must be unchanged since that head. Then ci_bundle.fetch verifies
   the attested CI bundle and stages it, the submission's verifier cases run in the verifier sandbox
   (`qualify`), and the workload is enqueued once.
3. Posts one comment per outcome on the pull request: queued, refused, retrying or waiting, then the end.
   A comment carries counts and states only, never a board name, address, path or raw result.

A finding about the submission refuses its ticket. A fault of the controller, GitHub or a killed pass does
not: it is tried again, less and less often, and never keeps other tickets from their turn.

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
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import zipfile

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
GITHUB_REF, BARE_REF = "refs/autoqueue/github", "refs/autoqueue/saga"    # nothing else writes these
NOTICE = 3               # faults in a row on one ticket, or failed updates, before it is said in public
RETRY, RETRY_MAX = 300, 6 * 3600     # seconds to the next try of a ticket after a fault, doubling
PASS_SECONDS = 1800      # no ticket starts later than this in a pass (the unit allows 9,000 s)
CASES_SECONDS = 1500     # all verifier cases of one ticket
CASE_BYTES = 4 << 20     # all files of one verifier case
REVIEW = re.compile(r"(?im)^[\W_]*cloud[\W_]+review(?![a-z0-9])(?! for the saga cluster agent)")
OURS = "autoqueue_"      # after the a or b that the verifier wrapper asks for
OUTAGE = re.compile(r"(?i)HTTP (?:401|403|408|429|5\d\d)|rate limit|time[d ]*out|deadline|connect|dial |lookup |"
                    r"\bEOF\b|TLS|network|unavailable|auth login|failed: exit \d+$")
PLAIN = re.compile(r"[A-Za-z0-9._+@=,/ -]{1,240}")
PATHS = re.compile(r"(?<![\w:/.])/(?!/)[^\s'\",;)]+")
HEX40 = re.compile(r"[0-9a-f]{40}")


class Refused(ValueError):
    """This ticket is not queued. The message is written here, so it is safe to publish."""


class Unsure(ValueError):
    """The ticket could not be judged now, so it is tried again. The message is safe to publish."""


class NotPushed(Exception):
    """The checkout was updated, but its bare repository refused the push."""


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
    """{"PROJECT/JOB": {"manifest": pin, "pr": N, "run": URL, "try": N}}, canonical like registry.json."""
    try:
        data = json.loads(raw)
    except ValueError:
        raise Refused("tickets.json is not JSON") from None
    refuse(type(data) is dict and canonical(data) == raw, "tickets.json is not in its canonical layout")
    for name, row in data.items():
        refuse(general_job.NAME.fullmatch(name) and type(row) is dict and set(row) == {"manifest", "pr", "run", "try"}
               and type(row["manifest"]) is str and general_job.HEX64.fullmatch(row["manifest"])
               and all(type(row[k]) is int and row[k] > 0 for k in ("pr", "try"))
               and type(row["run"]) is str and ci_bundle.RUN_URL.fullmatch(row["run"]),
               "tickets.json has a malformed ticket")
    return data


def ident(name, row):
    """Registering again raises `try` and so makes a new ticket: the reviewer can repair a refused one."""
    return "%s@%s@%d@%s@%d" % (name, row["manifest"], row["pr"], row["run"], row["try"])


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
    fields = git("diff", "--raw", "-z", "--no-renames", "--no-abbrev", old, new).split(b"\0")
    jobs = set()        # a request outside the registry (issue 5) reads its whole package as it runs
    before = general_job.load_registry(git("show", old + ":" + REGISTRY))
    for meta, raw in zip(fields[0::2], fields[1::2]):
        mode, path = meta.split()[1].decode(), os.fsdecode(raw)
        if not PLAIN.fullmatch(path):
            return "a changed file has a name outside plain ASCII"
        if any(part.lower().startswith(".git") for part in path.split("/")):
            return "%s is a git control file" % path
        if path.startswith("workloads/") and path.endswith("/job.yaml"):
            jobs.add(path[len("workloads/"):-len("/job.yaml")])
        if path == MAP and mode in MODES:
            if not map_only(git("show", old + ":" + MAP), git("show", new + ":" + MAP)):
                return "viewer/server.py changes more than GENERAL_ISSUES"
        elif not (path in FILES or path.startswith(FOLDERS)):
            return "%s is not workload data" % path
        elif mode not in MODES:
            return "%s is deleted or is not a regular file" % path
        elif any(path == "workloads/%s/job.yaml" % name
                 or name not in before and path.startswith("workloads/%s/" % name) for name in busy):
            return "%s changes while its workload is unfinished" % path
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
    for name in sorted(jobs & set(after)):
        if general_job.sha(git("show", "%s:workloads/%s/job.yaml" % (new, name))) != after[name]:
            return "the job file of %s differs from its pin in registry.json" % name
    return None


def clean_head():
    """HEAD of the live checkout. Raises Held when it is not a clean main."""
    hold(git("rev-parse", "--abbrev-ref", "HEAD").strip() == b"main", "the live checkout is not on main")
    hold(not git("status", "--porcelain", "--untracked-files=no").strip(), "the live checkout has local changes")
    return git("rev-parse", "HEAD").decode().strip()


def fetch_main(remote, ref):
    """main of `remote`, as one commit ID. It goes to a private ref: FETCH_HEAD belongs to whoever fetched last."""
    git("fetch", "--quiet", "--no-tags", "--no-write-fetch-head", "--refmap=", remote, "+refs/heads/main:" + ref)
    commit = git("rev-parse", "--verify", ref + "^{commit}").decode().strip()
    hold(HEX40.fullmatch(commit), "main could not be read")
    return commit


def bare_main():
    """main of the `saga` remote, fetched, or None when the checkout has no such remote."""
    return fetch_main(BARE, BARE_REF) if BARE.encode() in git("remote").split() else None


def give_back(bare, new):
    """Push GitHub main to the bare repository, never by force. Without this a merge made on GitHub
    blocks the bare repository's next push to its mirror."""
    if bare and bare != new and ancestor(bare, new):
        try:
            git("push", "--quiet", BARE, "%s:refs/heads/main" % new)
        except (OSError, subprocess.SubprocessError):
            raise NotPushed from None
        log("%s main %s -> %s" % (BARE, bare[:12], new[:12]))


def marker():
    return folder() / "updating"


def recover():
    """Undo an update that was killed between its two steps: only registry.json is ahead of HEAD then.
    Anything else that differs is a person's, and stays."""
    if not marker().exists():
        return
    new = marker().read_text().strip()
    changed = git("status", "--porcelain", "-z", "--untracked-files=no").split(b"\0")[:-1]
    if len(changed) == 1 and changed[0][3:] == REGISTRY.encode() and HEX40.fullmatch(new):
        head, disk = git("show", "HEAD:" + REGISTRY), (ROOT / REGISTRY).read_bytes()
        if disk in (head, git("show", new + ":" + REGISTRY)):
            if disk != head:
                atomic(ROOT / REGISTRY, head.decode())
            git("add", "--", REGISTRY)
            log("undid an interrupted update")
    marker().unlink()


def advance(old, new):
    """Fast-forward the checkout. Requests read registry.json at any moment, and git replaces a file by
    unlinking it, so the new one is renamed into place and staged first: git then leaves it alone."""
    if Path(os.fsdecode(git("rev-parse", "--path-format=absolute", "--git-path", "index.lock").strip())).exists():
        raise OSError("another git command is running in the checkout")
    before, after = (git("show", c + ":" + REGISTRY) for c in (old, new))
    marker().parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    marker().write_text(new)
    try:
        if before != after:
            atomic(ROOT / REGISTRY, after.decode())
            git("add", "--", REGISTRY)
        git("merge", "--quiet", "--ff-only", new)
    except (OSError, subprocess.SubprocessError):
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            recover()
        raise
    marker().unlink()


def update(new, busy, dry=False):
    """Fast-forward the live checkout to `new`, GitHub main. `busy` is called for the unfinished workloads.
    Returns (state, new commit or None)."""
    if not dry:
        recover()
    old, bare = clean_head(), bare_main()
    hold(not bare or ancestor(bare, new) or ancestor(new, bare), "the saga remote and GitHub main have diverged")
    if ancestor(new, old):          # equal, or the controller is ahead of a lagging mirror
        if not dry:
            give_back(bare, new)    # a push that failed last time
        return "current", None
    hold(ancestor(old, new), "the live checkout and GitHub main have diverged")
    why = unsafe(old, new, busy())
    hold(not why, why)
    if not dry:
        # A person may have deployed here since the check above. A deploy still running holds index.lock,
        # so the update fails and the next pass tries again.
        hold(clean_head() == old, "the live checkout moved during the pass")
        advance(old, new)
        log("checkout %s -> %s" % (old[:12], new[:12]))
        give_back(bare, new)
    return "updated", new


def tickets_at(commit):
    """The tickets at a commit, for the notice that an update is held."""
    try:
        return load_tickets(git("show", commit + ":" + TICKETS))
    except (ValueError, OSError, subprocess.SubprocessError):
        return {}


# ---- admission ----------------------------------------------------------------------------------------
def verdict(body):
    """(READY or CHANGES or None, the head, {workload: pin}) of one review comment. The first line is the
    verdict; `Head: COMMIT` and `Workload: PROJECT/JOB PIN` are whole lines. Nothing else is read."""
    lines = [line.strip() for line in body.strip().splitlines()]
    heads = [m[1] for m in (re.fullmatch(r"Head: ([0-9a-f]{40})", line) for line in lines) if m]
    found = [m for m in (re.fullmatch(r"Workload: (\S+) ([0-9a-f]{64})", line) for line in lines) if m]
    names = {m[1]: m[2] for m in found}
    state = lines[0] if lines and lines[0] in (READY, CHANGES) else None
    return state, heads[0] if len(heads) == 1 else None, names if len(names) == len(found) else {}


def like_review(body):
    """True for a comment that is, or looks meant as, a cloud review: a veto in bold or lower case still
    stops the ticket, because `verdict` finds no exact line in it."""
    return bool(REVIEW.search(body)) or "CHANGES NEEDED" in body


def reviewed(name, row, get, tip):
    """The final head of the merged pull request, when its last cloud review passes this exact workload."""
    pr = get("repos/%s/pulls/%d" % (REPO, row["pr"]))
    pr = pr[0] if isinstance(pr, list) else pr      # gh --slurp wraps a single object
    refuse(intake.owner(pr), "the pull request is not by the repository owner's account")
    refuse(pr.get("merged") is True and pr["base"]["ref"] == "main", "the pull request is not merged into main")
    head, merge = pr["head"]["sha"], pr.get("merge_commit_sha")
    refuse(all(type(c) is str and HEX40.fullmatch(c) for c in (head, merge)), "the pull request has no merge commit")
    last = None
    for comment in get("repos/%s/issues/%d/comments?per_page=100" % (REPO, row["pr"])):
        body = (comment.get("body") or "").strip()
        if intake.owner(comment) and like_review(body):
            last = verdict(body)
    refuse(last is not None, "the pull request has no cloud review")
    refuse(last[0] != CHANGES, "the last cloud review asks for changes")
    refuse(last[0] == READY, "the last cloud review has no exact verdict line")
    refuse(last[1] == head, "the last cloud review does not name the final head commit")
    refuse(last[2].get(name) == row["manifest"], "the last cloud review does not name this workload and its pin")
    refuse(ancestor(merge, tip), "the merge commit is not in main")
    parents = git("rev-list", "--parents", "-n", "1", merge).decode().split()[1:]
    refuse(len(parents) == 2 and parents[1] == head, "the pull request was not merged with a merge commit")
    path = "workloads/" + name
    refuse(git("diff", "--name-only", parents[0], merge, "--", path).strip(),
           "the pull request does not change this workload")
    refuse(not git("diff", "--name-only", head, tip, "--", path).strip(),
           "the workload folder changed after the reviewed commit")
    return head


def tracked(name, commit):
    """{relative path: bytes} of a workload's qualify/ folder as committed, never as the disk has it."""
    base, out = "workloads/%s/qualify/" % name, {}
    for line in git("ls-tree", "-r", "-z", "--full-tree", commit, "--", base).split(b"\0")[:-1]:
        meta, path = line.split(b"\t", 1)
        mode, _, blob = meta.decode().split()
        refuse(mode in MODES, "qualify/ holds something other than regular files")
        out[os.fsdecode(path)[len(base):]] = git("cat-file", "blob", blob)
    return out


def on_disk(name, root):
    """The same from the working tree, for the reviewer before the commit."""
    base, out = root / "workloads" / name / "qualify", {}
    for path in sorted(base.rglob("*")):
        refuse(not path.is_symlink(), "qualify/ holds something other than regular files")
        if path.is_file():
            out[path.relative_to(base).as_posix()] = path.read_bytes()
    return out


def cases(files, spec):
    """The submission's verifier cases: cases.json and one folder of attempt files per case."""
    refuse("cases.json" in files, "the workload has no qualify/cases.json")
    try:
        rows = json.loads(files["cases.json"])
    except ValueError:
        raise Refused("qualify/cases.json is not JSON") from None
    refuse(type(rows) is list and 2 <= len(rows) <= 32, "qualify/cases.json must list 2 to 32 cases")
    tasks, out, names = {t["id"]: t for t in spec["tasks"]}, [], set()
    for row in rows:
        refuse(type(row) is dict and set(row) == {"name", "task", "exit", "expect"}
               and type(row["name"]) is str and re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", row["name"])
               and row["name"] not in names and type(row["task"]) is str and row["task"] in tasks
               and type(row["exit"]) is int and row["expect"] in ("accept", "reject"),
               "qualify/cases.json has a malformed case")
        names.add(row["name"])
        task = tasks[row["task"]]
        refuse(row["exit"] in spec["commands"][task["group"]]["exit_codes"],
               "case %s has an exit its task does not declare" % row["name"])
        mine = {rel[len(row["name"]) + 1:]: raw for rel, raw in files.items() if rel.startswith(row["name"] + "/")}
        refuse(sum(map(len, mine.values())) <= CASE_BYTES, "a qualify case is over 4 MiB")
        refuse("exit" not in mine, "a qualify case may not hold a file named exit")
        out.append((row, task, mine))
    refuse({row["expect"] for row, _, _ in out} == {"accept", "reject"},
           "qualify/cases.json needs an accepted and a rejected case")
    return out


@contextlib.contextmanager
def own_bundle(name, spec):
    """The staged bundle, unpacked for the verifier under a name of this pass alone, so it never meets the
    manager unpacking the same bundle (general_job.staged_bundle renames onto a shared name)."""
    top = Path(tempfile.mkdtemp(prefix="b" + OURS, dir=general_job.STAGE))
    try:
        with zipfile.ZipFile(general_job.bundle_path(name, spec)) as z:
            general_job.check_zip(z, 512 << 20)
            z.extractall(top)
        for path in sorted(top.rglob("*"), reverse=True):
            path.chmod(0o555 if path.is_dir() else 0o444)
        top.chmod(0o555)
        yield top
    finally:
        discard(top)


def discard(top):
    for path in [top, *top.rglob("*")]:
        if path.is_dir() and not path.is_symlink():
            path.chmod(stat.S_IRWXU)
    shutil.rmtree(top, ignore_errors=True)


def sweep():
    """Remove what a killed pass left on the verifier stage. The manager's folders have other names."""
    for kind in "ab":
        for path in general_job.STAGE.glob(kind + OURS + "*"):
            discard(path)


def judge(spec, bundle, row, task, files):
    """One case through the root-owned verifier sandbox, laid out as general_job.verify does."""
    attempt = Path(tempfile.mkdtemp(prefix="a" + OURS, dir=general_job.STAGE))
    try:
        argv = general_job.expand(spec["verifier"]["argv"], general_job.values(
            task, attempt_dir="/verify/attempt", exit=row["exit"]))
        atomic(attempt / "argv.json", json.dumps(argv))
        # Every real attempt holds the runner's log and exit file.
        for rel, raw in {"runner.log": b"", **files, "exit": b"%d\n" % row["exit"]}.items():
            dest = attempt / "attempt" / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(raw)
        for path in attempt.rglob("*"):
            path.chmod(0o755 if path.is_dir() else 0o644)
        attempt.chmod(0o755)
        code = general_job.sandbox(dict(bundle=bundle, attempt=attempt), spec)
    finally:
        shutil.rmtree(attempt, ignore_errors=True)
    return "accept" if code in spec["verifier"]["accept_exit"] else "reject"


def qualify(name, spec, tip):
    """Every case must get its verdict. A sandbox that does not start also ends with a status that is not
    accepted, so a rejection only counts while a good case (the control) is still accepted after it."""
    rows = sorted(cases(tracked(name, tip), spec), key=lambda case: case[0]["expect"])     # accept comes first
    general_job.preflight()
    end, control = time.monotonic() + CASES_SECONDS, None
    with own_bundle(name, spec) as bundle:
        def verdict_of(case):
            if time.monotonic() >= end:
                raise Unsure("the verifier cases take over %d minutes together" % (CASES_SECONDS // 60))
            return judge(spec, bundle, *case)

        def check_control():
            if control is None or verdict_of(control) != "accept":
                raise Unsure("the verifier accepts no case, or its sandbox does not start")

        for case in rows:
            got, expect = verdict_of(case), case[0]["expect"]
            if got != expect:
                if got == "reject":
                    check_control()
                raise Refused("the verifier gave %s for case %s, expected %s" % (got, case[0]["name"], expect))
            control = control or case
        check_control()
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
    tip = git("rev-parse", "HEAD").decode().strip()     # one commit for the whole ticket
    if general_job.sha(git("show", "%s:workloads/%s/job.yaml" % (tip, name))) != pin:
        raise Unsure("the checkout changed during the pass")
    known = queued(name, pin, ledger)
    if known:
        return known, False
    ci_bundle.source_repo(spec, name)       # refuses a restricted or non-GitHub source before any download
    reviewed(name, row, get, tip)
    ci_bundle.fetch(name, row["run"])
    qualify(name, spec, tip)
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
        entry["outbox"].append(dict(stage=stage, sent=False, body="%s\n\n%s\n\n<!-- autoqueue %s -->" % (
            text, FOOTER, secrets.token_hex(8))))
        entry["said"].append(stage)


def flush(state, send, get):
    """Post what waits. One pull request that takes no comments keeps no other report waiting."""
    for entry in state["tickets"].values():
        try:
            deliver(state, entry, send, get)
        except (intake.Unavailable, OSError, ValueError, subprocess.SubprocessError) as error:
            log("a report for #%d waits: %s" % (entry["pr"], intake.clean(str(error), 160)))


def deliver(state, entry, send, get):
    """The reports of one ticket. A post whose outcome was never saved is looked for on the thread first."""
    while entry["outbox"]:
        first = entry["outbox"][0]
        there = first["sent"] and any(
            intake.owner(c) and first["body"].rsplit("\n", 1)[-1] in (c.get("body") or "")
            for c in get("repos/%s/issues/%d/comments?per_page=100" % (REPO, entry["pr"])))
        if not there:
            first["sent"] = True
            save(state)
            send(entry["pr"], first["body"])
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


def requeues(item, ledger):
    """True for a stopped request that the controller is about to queue again by itself (spool.requeue)."""
    return (item["status"] == "interrupted" and item.get("runner") == "general"
            and item.get("failure") in ledger.REQUEUE and not item.get("soak") and not item.get("requeued_to") and not item.get("not_requeued"))


def follow(name, entry, ledger):
    item = latest(entry["request"], ledger)
    entry["request"] = item["id"]
    if item["status"] not in ledger.DONE:
        return
    if requeues(item, ledger):
        return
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
        return dict(tickets={}, held=None, last_run=None, update_faults=0, push_refused=False)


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
        workload=name, pr=row["pr"], status="new", tries=0, begun=False, next_try=0, request=None,
        said=[], outbox=[]))


def busy_names(ledger):
    return {item["workload"] for item in map(ledger.get, ledger.ids())
            if item["status"] not in ledger.DONE or requeues(item, ledger)}


def final(error):
    """True when the submission is at fault. ci_bundle words a gh failure as "gh ...": a failed attestation
    is a finding unless gh says that it could not ask; any other gh failure is taken for an outage."""
    text = str(error)
    return isinstance(error, Refused) or (isinstance(error, ci_bundle.Refused) and (
        not text.startswith("gh ") or (text.startswith("gh attestation verify failed") and not OUTAGE.search(text))))


def fault(name, entry, why, now):
    """Something other than the submission failed: try again later, and say so once if it lasts."""
    entry["tries"] += 1
    entry["next_try"] = now + min(RETRY * 2 ** (entry["tries"] - 1), RETRY_MAX)
    if entry["tries"] >= NOTICE:
        say(entry, "retrying", "AUTOQUEUE: RETRYING\n\n`%s` is not queued yet: %s. The controller keeps "
            "trying by itself." % (name, why.rstrip(".")))


def step(state, name, row, get, ledger, policy, now):
    """One try of one ticket. `begun` is on disk before any work, so a killed pass still counts as a try."""
    entry = entry_for(state, name, row)
    entry["begun"] = True
    save(state)
    try:
        entry["request"], mine = admit(name, row, get, ledger, policy)
    except Exception as error:  # noqa: BLE001  one ticket's fault never stops the others
        log("%s: %s: %s" % (name, type(error).__name__, intake.clean(str(error), 400)))
        if final(error):
            entry["status"] = "refused"
            say(entry, "refused", "AUTOQUEUE: REFUSED\n\n`%s` was not queued: %s." % (name, public(error).rstrip(".")))
        else:
            fault(name, entry, public(error), now)
    else:
        entry["status"] = "queued"
        log("%s %s request %s" % (name, "queued as" if mine else "already has", entry["request"]))
        say(entry, "queued", "AUTOQUEUE: QUEUED\n\n`%s` %s request `%s`." % (
            name, "passed its bundle and verifier checks and is queued as" if mine else "already has", entry["request"]))
    entry["begun"] = False
    save(state)


def take_main(state, ledger):
    """Step 1 of a pass: the checkout. Records why it is held, if it is."""
    why = new = None
    try:
        new = fetch_main(SOURCE, GITHUB_REF)
        update(new, lambda: busy_names(ledger))
        state["update_faults"], state["push_refused"] = 0, False
    except NotPushed:       # the checkout is up to date; only its bare repository is behind
        state["update_faults"], state["push_refused"] = 0, True
        log("the %s remote did not take main; its mirror is blocked until it does" % BARE)
    except Held as error:
        why = str(error)
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        state["update_faults"] = state.get("update_faults", 0) + 1
        log("checkout not updated: %s" % type(error).__name__)
        if state["update_faults"] >= NOTICE:
            why = "the update failed %d times in a row" % NOTICE
    if why and new:
        for name, row in tickets_at(new).items():
            entry = entry_for(state, name, row)
            if entry["status"] == "new":
                say(entry, "waiting", "AUTOQUEUE: WAITING\n\n`%s` waits: the controller did not take the latest "
                    "main by itself, because %s. The cluster agent has to look." % (name, why))
    if why != state["held"]:
        log("checkout held: " + why if why else "checkout no longer held")
    state["held"] = why
    save(state)


def take_tickets(state, get, ledger, policy, clock):
    """Step 2: the tickets that are due, the least tried first, so a slow or broken one never blocks the rest."""
    try:
        rows = load_tickets((ROOT / TICKETS).read_bytes())
    except (OSError, ValueError) as error:
        log("tickets unreadable: %s" % type(error).__name__)
        return
    now, end, due = int(clock()), clock() + PASS_SECONDS, []
    for name, row in rows.items():
        entry = entry_for(state, name, row)
        if entry["begun"]:
            entry["begun"] = False
            fault(name, entry, "a pass ended before its checks did", now)
            log("%s: the last pass was cut off" % name)
        if entry["status"] == "new" and entry["next_try"] <= now:
            due.append((entry["tries"], name, row))
    save(state)
    for _, name, row in sorted(due, key=lambda d: d[:2]):
        if clock() >= end:
            log("the rest waits for the next pass")
            return
        step(state, name, row, get, ledger, policy, int(clock()))


def report(state, send, get, ledger):
    """Step 3: follow the queued requests and post what waits."""
    for entry in state["tickets"].values():
        if entry["status"] == "queued":
            try:
                follow(entry["workload"], entry, ledger)
            except (OSError, ValueError, KeyError) as error:
                log("%s: request unreadable: %s" % (entry["workload"], type(error).__name__))
    save(state)
    flush(state, send, get)


def tidy():
    """Undo what a killed pass left in the checkout and on the verifier stage."""
    for job in (recover, sweep):
        try:
            job()
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            log("%s failed: %s" % (job.__name__, type(error).__name__))


def run(get=intake.gh, send=post, ledger=None, policy=None, clock=time.time):
    """One pass. Returns 0, or 1 when the checkout is held for a person."""
    if ledger is None:
        import manage  # noqa: PLC0415  heavy, and only a real pass needs it
        ledger, policy = manage.spool, manage.policy
    with locked():
        state = load()
        state["last_run"] = intake.iso(clock())
        tidy()                                  # before a hold or an outage can end the pass
        report(state, send, get, ledger)        # first, so no ticket can keep a report waiting
        if (folder() / "hold").exists():
            return 0
        take_main(state, ledger)
        take_tickets(state, get, ledger, policy, clock)
        report(state, send, get, ledger)
        return 1 if state["held"] or state["push_refused"] else 0


def retry(name):
    with locked():
        state, count = load(), 0
        for entry in state["tickets"].values():
            if entry["workload"] == name and entry["status"] in ("refused", "new"):
                entry.update(status="new", tries=0, next_try=0,
                             said=[s for s in entry["said"] if s not in ("refused", "retrying")])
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
    cases(on_disk(name, root), spec)
    pin = general_job.sha(raw)
    registry = dict(general_job.load_registry((root / REGISTRY).read_bytes()))
    tickets = load_tickets((root / TICKETS).read_bytes())
    registry[name] = pin
    tickets[name] = dict({"try": tickets.get(name, {}).get("try", 0) + 1}, manifest=pin, pr=pr, run=run_url)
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
            with locked():
                got = update(fetch_main(SOURCE, GITHUB_REF), lambda: busy_names(spool), dry=True)
            print(json.dumps(dict(zip(("checkout", "commit"), got))))
        except Held as error:
            print(json.dumps(dict(checkout="held", why=str(error))))
        return 0
    if args.verb == "status":
        print(json.dumps(dict(load(), on_hold=(folder() / "hold").exists()), indent=2))
    elif args.verb == "hold":
        folder().mkdir(mode=0o700, parents=True, exist_ok=True)
        (folder() / "hold").touch()
        with locked():      # returns once no pass is running and the checkout is whole
            recover()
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

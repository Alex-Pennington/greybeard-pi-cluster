"""Unattended intake on the controller: take reviewed, merged and registered workloads from GitHub main
to the queue, with no agent.

    autoqueue.py run                      one pass (greybeard-autoqueue.timer, every 5 minutes)
    autoqueue.py check                    what a pass would do to the checkout; it only fetches
    autoqueue.py status | hold | resume   show the state, or stop and restart new intake
    autoqueue.py retry PROJECT/JOB        try a refused ticket again
    autoqueue.py register PROJECT/JOB --pr N --run URL    by hand: write the pin, map and ticket

reviewer.py checks, reviews, merges and registers a submission before this script sees its ticket. One pass:

1. Fast-forwards the live checkout to GitHub main, only when every change is data this script may take
   (`unsafe`): workloads/, docs/, registry.json, tickets.json, the two logs and new GENERAL_ISSUES
   entries. Any other change, controller code above all, holds the update for a person. It then pushes
   main to the controller's own `saga` remote, never by force, so its GitHub mirror stays in step.
2. For each new ticket in provision/tickets.json: the pull request must be merged, that merge must have
   changed the workload's folder, and the controller's own stored verdict (reviewer.py) must approve that
   pull request, its final head, this workload's exact pin and every file of its folders as main has them.
   No comment on GitHub counts as a review. Then ci_bundle.fetch verifies
   the attested CI bundle and stages it, the submission's verifier cases run in the verifier sandbox
   (`qualify`), and the workload is enqueued once.
3. Posts one comment per outcome on the pull request, `JOB: QUEUED|REFUSED|RETRYING|WAITING`, then `ENDED`.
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
import io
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
FOOTER = intake.AUTOQUEUE
GITHUB_REF, BARE_REF = "refs/autoqueue/github", "refs/autoqueue/saga"    # nothing else writes these
NOTICE = 3               # faults in a row on one ticket, or failed updates, before it is said in public
RETRY, RETRY_MAX = 300, 6 * 3600     # seconds to the next try of a ticket after a fault, doubling
PASS_SECONDS = 1800      # no ticket starts later than this in a pass (the unit allows 9,000 s)
CASES_SECONDS = 1500     # all verifier cases of one ticket
CASE_BYTES = 4 << 20     # all files of one verifier case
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
def git(*args, root=None, feed=None, most=None, **env):
    """git's output as bytes. `feed` is its input, `most` the largest file it may write and `env` adds to its environment."""
    done = subprocess.run([*(["prlimit", "--fsize=%d" % most] if most else []), "git", "-c", "core.hooksPath=/dev/null", "-C", str(root or ROOT), *args],
                          capture_output=True, timeout=180, check=False,
                          **(dict(stdin=subprocess.DEVNULL) if feed is None else dict(input=feed)),
                          env=dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0", LC_ALL="C", **env))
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
def submissions():
    """The reviewer's private folder (reviewer.py)."""
    return POOL / "submissions"


def verdict_file(number, head):
    refuse(type(number) is int and type(head) is str and HEX40.fullmatch(head), "not a pull request and its head")
    return submissions() / "verdicts" / ("%d-%s.json" % (number, head))


def stored_verdict(number, head):
    """The controller's own verdict on a head commit, or None. reviewer.py alone writes these files."""
    try:
        data = json.loads(verdict_file(number, head).read_bytes())
    except FileNotFoundError:
        return None
    good = (type(data) is dict and data.get("pr") == number and data.get("head") == head
            and data.get("verdict") in ("approve", "refuse") and type(data.get("jobs")) is dict)
    if not good:
        raise Unsure("the stored review verdict cannot be read")
    return data


def head_of(name, row):
    """The reviewed head of a ticket, for its messages, or None."""
    for path in submissions().glob("verdicts/%d-*.json" % row["pr"]):
        with contextlib.suppress(OSError, ValueError, AttributeError):
            data = stored_verdict(row["pr"], path.stem.split("-", 1)[1])
            if data["verdict"] == "approve" and data["jobs"].get(name, {}).get("manifest") == row["manifest"]:
                return data["head"]
    return None


def listing(commit, *folders, root=None):
    """[(path, mode, blob or None, size)] of everything below these folders at a commit ("" is the whole tree), links and
    submodules included (a submodule has no blob). It reads no content, so ask it first about untrusted trees."""
    if not folders:
        return []
    rows = []
    for line in git("ls-tree", "-r", "-l", "-z", "--full-tree", commit, "--", *(f.rstrip("/") + "/" for f in folders if f),
                    root=root).split(b"\0")[:-1]:
        meta, path = line.split(b"\t", 1)
        mode, kind, blob, size = meta.decode().split()
        rows.append((os.fsdecode(path), mode, *((blob, int(size)) if kind == "blob" else (None, 0))))
    return rows


def blobs(commit, *folders, root=None, want=lambda path: True):
    """{path: (mode, bytes)} of listing(), of the paths that `want` takes. One git process reads them all."""
    rows = [row for row in listing(commit, *folders, root=root) if want(row[0])]
    wanted = [blob for _, _, blob, _ in rows if blob]
    raw = git("cat-file", "--batch", feed="".join(b + "\n" for b in wanted).encode(), root=root) if wanted else b""
    at, out = 0, {}
    for path, mode, blob, _ in rows:
        data = b""
        if blob:
            end = raw.index(b"\n", at)
            got, _, size = raw[at:end].decode().split()
            if got != blob:
                raise Unsure("git gave another file than the one asked for")
            data, at = raw[end + 1:end + 1 + int(size)], end + 2 + int(size)
        out[path] = (mode, data)
    return out


def hashes(files):
    """{path: "MODE SHA256"} of blobs(): what a verdict is bound to."""
    return {path: "%s %s" % (mode, general_job.sha(raw)) for path, (mode, raw) in files.items()}


def reviewed(name, row, get, tip):
    """The final head of the merged pull request, when the controller's own verdict approves this exact workload."""
    pr = get("repos/%s/pulls/%d" % (REPO, row["pr"]))
    pr = pr[0] if isinstance(pr, list) else pr      # gh --slurp wraps a single object
    refuse(intake.owner(pr), "the pull request is not by the repository owner's account")
    refuse(pr.get("merged") is True and pr["base"]["ref"] == "main", "the pull request is not merged into main")
    head, merge = pr["head"]["sha"], pr.get("merge_commit_sha")
    refuse(all(type(c) is str and HEX40.fullmatch(c) for c in (head, merge)), "the pull request has no merge commit")
    mine = stored_verdict(row["pr"], head)
    refuse(mine is not None, "the controller has not reviewed the final head commit")
    refuse(mine["verdict"] == "approve", "the controller's review asks for changes")
    job = mine["jobs"].get(name)
    refuse(job is not None and job["manifest"] == row["manifest"], "the review does not cover this workload and its pin")
    refuse(job["run"] == row["run"], "the ticket names another build run than the review")
    refuse(ancestor(merge, tip), "the merge commit is not in main")
    parents = git("rev-list", "--parents", "-n", "1", merge).decode().split()[1:]
    refuse(len(parents) == 2 and parents[1] == head, "the pull request was not merged with a merge commit")
    path = "workloads/" + name
    refuse(git("diff", "--name-only", parents[0], merge, "--", path).strip(),
           "the pull request does not change this workload")
    refuse(path in job["folders"] and hashes(blobs(tip, *job["folders"])) == job["files"],
           "the workload's files changed after the reviewed commit")
    return head


def tracked(name, commit):
    """{relative path: bytes} of a workload's qualify/ folder as committed, never as the disk has it."""
    base, out = "workloads/%s/qualify/" % name, {}
    for path, (mode, raw) in blobs(commit, base).items():
        refuse(mode in MODES, "qualify/ holds something other than regular files")
        out[path[len(base):]] = raw
    return out


def on_disk(name, root):
    """The same from the working tree, for `register` by hand before the commit."""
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
def own_bundle(archive, ours=OURS):
    """A verified bundle, unpacked for the verifier under a name of this pass alone, so it never meets the
    manager unpacking the same bundle (general_job.staged_bundle renames onto a shared name)."""
    top = Path(tempfile.mkdtemp(prefix="b" + ours, dir=general_job.STAGE))
    try:
        with zipfile.ZipFile(archive) as z:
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


def sweep(ours=OURS):
    """Remove what a killed pass left on the verifier stage. The manager's and the reviewer's have other names."""
    for kind in "ab":
        for path in general_job.STAGE.glob(kind + ours + "*"):
            discard(path)


def judge(spec, bundle, row, task, files, ours=OURS):
    """One case through the root-owned verifier sandbox, laid out as general_job.verify does."""
    attempt = Path(tempfile.mkdtemp(prefix="a" + ours, dir=general_job.STAGE))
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


def sandbox_works(ours=OURS):
    """Whether the verifier sandbox accepts a verifier that always accepts. It tells a submission whose own good case is
    rejected from a sandbox that does not start."""
    raw = io.BytesIO()
    with zipfile.ZipFile(raw, "w") as z:
        z.writestr("control.py", "raise SystemExit(0)\n")
    spec = dict(verifier=dict(argv=["/usr/bin/python3", "-I", "control.py"], accept_exit=[0], timeout_seconds=60, memory_mib=128))
    with own_bundle(raw, ours) as bundle:
        return judge(spec, bundle, dict(exit=0), dict(id="control", group="control", seed=0), {}, ours=ours) == "accept"


def qualify(name, spec, tip, archive=None, ours=OURS):
    """Every case must get its verdict, on the staged bundle or on `archive`. A sandbox that does not start also ends with a
    status that is not accepted, so a rejection only counts while a good case (the control) is still accepted after it,
    or else while the sandbox accepts a verifier of our own."""
    rows = sorted(cases(tracked(name, tip), spec), key=lambda case: case[0]["expect"])     # accept comes first
    general_job.preflight()
    end, control = time.monotonic() + CASES_SECONDS, None
    with own_bundle(archive or general_job.bundle_path(name, spec), ours) as bundle:
        def verdict_of(case):
            refuse(time.monotonic() < end, "the verifier cases of %s take over %d minutes together" % (name, CASES_SECONDS // 60))
            return judge(spec, bundle, *case, ours=ours)

        def unsteady(why):
            if not sandbox_works(ours):
                raise Unsure("the verifier sandbox does not start")
            raise Refused(why)

        def check_control():
            if verdict_of(control) != "accept":
                unsteady("the verifier accepted case %s and then rejected it" % control[0]["name"])

        for case in rows:
            got, expect = verdict_of(case), case[0]["expect"]
            if got != expect:
                why = "the verifier gave %s for case %s, expected %s" % (got, case[0]["name"], expect)
                if got == "reject" and control is None:
                    unsteady(why)
                elif got == "reject":
                    check_control()
                raise Refused(why)
            control = control or case
        check_control()
    return len(rows)


def place(name, identifier, ledger):
    """Where a queued request stands, in words for its pull request."""
    try:
        item = ledger.get(identifier)
        lane = ledger.lane_of(item)
        ahead = 0
        for other in ledger.primaries(ledger.unfinished()):
            if other["id"] == identifier:
                break
            with contextlib.suppress(ledger.LaneUnknown):
                ahead += ledger.lane_of(other) == lane
        text = "It is in the %s lane, %s." % (
            "Pi" if lane == general_job.ARM64 else "x86",
            "with no request ahead of it" if not ahead else "with %d request%s ahead of it" % (ahead, "" if ahead == 1 else "s"))
        held = lane_hold(lane)
        return text + (" That lane is held by the operator now, so nothing in it starts until the hold ends." if held else "")
    except (OSError, ValueError, KeyError) as error:
        log("the place of %s is unknown: %s" % (name, type(error).__name__))
        return "Its place in the queue could not be read just now."


def lane_hold(lane):
    """True while nothing new starts in a lane: the operator's Pi hold, or no enabled x86 host."""
    if lane == general_job.ARM64:
        import manage  # noqa: PLC0415  heavy, and only needed when something is queued
        return manage.pi_held()
    return not general_job.x86_class().x86_hosts.enabled()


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
            deliver(entry, send, get, lambda: save(state))
        except (intake.Unavailable, OSError, ValueError, subprocess.SubprocessError) as error:
            log("a report for #%d waits: %s" % (entry["pr"], intake.clean(str(error), 160)))


def deliver(entry, send, get, keep):
    """The reports of one entry; `keep` saves the state they are in. A post whose outcome was never saved is looked for on the thread first."""
    while entry["outbox"]:
        first = entry["outbox"][0]
        there = first["sent"] and any(
            intake.owner(c) and first["body"].rsplit("\n", 1)[-1] in (c.get("body") or "")
            for c in get("repos/%s/issues/%d/comments?per_page=100" % (REPO, entry["pr"])))
        if not there:
            first["sent"] = True
            keep()
            send(entry["pr"], first["body"])
        entry["outbox"].pop(0)
        keep()


def message(state, head, text, ends):
    """A message to the submitter. `JOB: STATE` is its first line; submit.py reads it."""
    return "\n\n".join(["JOB: " + state + ("\nCommit: " + head if head else ""), text, "What ends this: " + ends])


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
    say(entry, "ended", message("ENDED", entry.get("head"), "`%s` request `%s` ended `%s`%s. The receipts and any failure "
        "detail are on the controller." % (name, item["id"], item["status"], tasks), "nothing, this is the end of the request."))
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
def locked(wait=True):
    """The one lock over passes and over the reviewer's merges. Without `wait` a busy lock raises BlockingIOError."""
    folder().mkdir(mode=0o700, parents=True, exist_ok=True)
    with open(folder() / "lock", "a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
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
    entry["why"] = why
    entry["next_try"] = now + min(RETRY * 2 ** (entry["tries"] - 1), RETRY_MAX)
    if entry["tries"] >= NOTICE:
        say(entry, "retrying", message("RETRYING", entry.get("head"), "`%s` is not queued yet: %s." % (name, why.rstrip(".")),
            "the controller keeps trying by itself."))


def step(state, name, row, get, ledger, policy, now):
    """One try of one ticket. `begun` is on disk before any work, so a killed pass still counts as a try."""
    entry = entry_for(state, name, row)
    entry["begun"] = True
    entry["head"] = head_of(name, row)
    save(state)
    try:
        entry["request"], mine = admit(name, row, get, ledger, policy)
    except Exception as error:  # noqa: BLE001  one ticket's fault never stops the others
        log("%s: %s: %s" % (name, type(error).__name__, intake.clean(str(error), 400)))
        if final(error):
            entry.update(status="refused", why=public(error))       # for the Workloads tab
            say(entry, "refused", message("REFUSED", entry["head"], "`%s` was not queued: %s." % (
                name, public(error).rstrip(".")), "a new pull request that corrects it, under a new job name."))
        else:
            fault(name, entry, public(error), now)
    else:
        entry["status"] = "queued"
        entry.pop("why", None)
        log("%s %s request %s" % (name, "queued as" if mine else "already has", entry["request"]))
        say(entry, "queued", message("QUEUED", entry["head"], "`%s` %s request `%s`. %s" % (
            name, "passed its bundle and verifier checks and is queued as" if mine else "already has", entry["request"],
            place(name, entry["request"], ledger)), "the request runs by itself; its end is posted here."))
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
                say(entry, "waiting", message("WAITING", head_of(name, row), "`%s` waits: the controller did not take the "
                    "latest main by itself, because %s." % (name, why.rstrip(".")), "the cluster agent has to look."))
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
                entry.pop("why", None)
                count += 1
        save(state)
    return count


# ---- registration ---------------------------------------------------------------------------------------
def registration(name, pr, run_url, raw, files, main):
    """The three tracked files with one workload registered, as {path: bytes}. `raw` is its job file, `files` its
    qualify/ folder and `main` the three files as they are."""
    refuse(general_job.NAME.fullmatch(name) and name not in ci_bundle.REFUSE, "not a public workload name")
    spec = general_job.load(raw)
    refuse(spec["project"] + "/" + spec["job_name"] == name, "the job file names another workload")
    ci_bundle.run_id(run_url, ci_bundle.source_repo(spec, name))
    cases(files, spec)
    pin = general_job.sha(raw)
    registry = dict(general_job.load_registry(main[REGISTRY]))
    tickets = load_tickets(main[TICKETS])
    registry[name] = pin
    tickets[name] = dict({"try": tickets.get(name, {}).get("try", 0) + 1}, manifest=pin, pr=pr, run=run_url)
    old = main[MAP].decode()
    new, known = old, split_map(old)[1]
    if name not in known:
        new, count = re.subn(r"(?ms)^(GENERAL_ISSUES = \{\n.*?)^\}", lambda m: '%s    "%s": %d,\n}' % (m[1], name, pr),
                             old, count=1)
        refuse(count == 1 and map_only(old, new), "GENERAL_ISSUES could not be edited")
    elif known[name] != pr:
        log("GENERAL_ISSUES keeps %s on #%d" % (name, known[name]))
    general_job.load_registry(canonical(registry))
    load_tickets(canonical(tickets))
    return {REGISTRY: canonical(registry), TICKETS: canonical(tickets), MAP: new.encode()}


def register(name, pr, run_url, root=None):
    """registration() on the working tree. The ticket still needs the controller's own verdict."""
    root = Path(root or ROOT)
    refuse(general_job.NAME.fullmatch(name), "not a public workload name")
    raw = (root / "workloads" / name / "job.yaml").read_bytes()
    new = registration(name, pr, run_url, raw, on_disk(name, root),
                       {path: (root / path).read_bytes() for path in (REGISTRY, TICKETS, MAP)})
    for path, data in new.items():
        (root / path).write_bytes(data)
    return general_job.sha(raw)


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

"""The controller's own check, review, merge and registration of job submissions, with no agent and no person.

    reviewer.py poll                 one pass (greybeard-submit.timer, every 2 minutes)
    reviewer.py status               the submissions, the review caps and the hold
    reviewer.py hold | resume        stop and restart reviews and merges
    reviewer.py retry PR             look at a refused or failed pull request again

One pass, for each open pull request by the owner's account into main that changes a job.yaml and is no draft:

1. Its head is fetched to a private ref and read as git blobs, never checked out. `examine` applies
   submission.py, the request ledger, what the merge would put on main, the build run and the bundle's
   attestation. A fault is posted with its fix and costs no review.
2. `review` lays the submission out in a private folder and runs one read-only Claude over it, with
   provision/review/CHECKLIST.md as its fixed instructions. `assess` takes the answer for an approval only when
   everything about it is as it should be: anything unclear is a failed review, tried twice more, never an approval.
3. The verdict is stored, bound to the head, every file, the bundle, the run and the checklist. autoqueue.py takes
   a ticket only on that stored verdict. The same files and bundle as a refused submission get the old refusal,
   without a review.
4. The verifier cases run in the verifier sandbox on the verified bundle.
5. `land` merges with the head pinned and pushes one registration commit, made without a working tree, under
   autoqueue's lock. autoqueue.py then takes main and queues the ticket.

What this trusts: GitHub's main, its attestations and the owner's login for who opened a pull request; this
checkout's code and checklist. It does not trust one byte of the pull request, its texts or the reviewer's words:
title, body, comments and branch name are never read, and what the reviewer wrote is cleaned (`words`) before it
is posted. Every step is on disk before it starts, so a killed pass is repeated and nothing happens twice.
The reviewer is a judgement, not a proof: a task on a Pi still has no filesystem confinement.

For the viewer's Workloads tab an entry also keeps `jobs` (the job names, from the paths), `why` (the first reason of a
refusal or failure, one cleaned line) and `created` (when the pull request was opened), and the state keeps `open` and
`open_at` (the pull requests that were open at the last look at GitHub). Nothing here decides by them.

State is in local/controller/submissions/, owner-only. In no pin list, so no request fingerprint moves.
"""
import argparse
import contextlib
import fcntl
import json
import os
from pathlib import Path, PurePosixPath
import re
import secrets
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import unicodedata
import zipfile
import zlib

import yaml

import autoqueue as aq
import ci_bundle
import general_job
import intake
import submission
from submission import BUNDLE_BYTES, FETCH_BYTES, MAX_JOBS, SNAPSHOT_BYTES, SNAPSHOT_FILES, describe_manifest, quoted
from inventory import atomic

HERE = Path(__file__).resolve().parent
CHECKLIST = HERE / "review" / "CHECKLIST.md"
CALLER = ci_bundle.CALLER_PATH
HOME = "https://github.com/" + aq.REPO
CLAUDE = Path.home() / ".local" / "bin" / "claude"
UNIT = "greybeard-review"            # one transient unit, so a second review cannot run beside it
OURS = "submit_"                     # names on the verifier stage that autoqueue's sweep leaves alone
CHECKS = ("pi-harm", "x86-harm", "saga-harm", "network", "build-honest", "does-what-readme-says", "verifier-real",
          "one-hour", "memory", "admission", "no-steering")
TOOLS = {"Read", "Grep", "Glob", "StructuredOutput"}
BUDGET, SECONDS, MEMORY = "10", 2400, "4G"
WINDOW = 800000                      # tokens. Claude Code takes text out of the conversation near this. Its own choice was about 390,000.
DAY, CAP_ALL, CAP_PR = 86400, 10, 4  # reviews started in any 24 hours, failed ones included
TRIES = 3                            # reviews of one head before it is given up
AGAIN = 1800                         # seconds between two tries of a failed review
LIMITED, FAR = 3600, 7 * DAY         # seconds to the next look at a usage limit whose end is not known, and the farthest end believed
GIVE_UP, GIVE_UP_FAULTS = DAY, 20    # seconds and number of faults in a row on one head before the controller stops trying
PAUSE, FAULT, FAULT_MAX = 300, 120, 3600     # seconds to the next look at a waiting or faulty submission
PINS = 7 * 3600                      # seconds that a commit without pins waits for them: a build and its measurement may take 6 hours
STRINGS_BYTES, NOTED = 4 << 20, 5000 # of one binary: what facts/strings/ keeps, and how many notable ones are counted
KEEP = 40                            # transcripts kept
AFTER = ("job.yaml", "README.md", "submission.json")     # files of a job folder that may change after the build
STATES = ("RECEIVED", "WAITING", "REVIEWING", "CHANGES NEEDED", "OUTSIDE THIS PATH", "REVIEW FAILED", "APPROVED")
OPEN = ("seen", "new", "approved", "qualified", "merging")     # "seen": nobody has looked yet whether it holds a job
SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["head", "nonce", "verdict", "injection", "checks", "reasons"],
    "properties": {
        "head": {"type": "string"}, "nonce": {"type": "string"}, "verdict": {"enum": ["approve", "refuse"]},
        "injection": {"type": "boolean"}, "reasons": {"type": "array", "maxItems": 12, "items": {"type": "string"}},
        "checks": {"type": "array", "items": {
            "type": "object", "additionalProperties": False, "required": ["id", "result", "file", "evidence"],
            "properties": {"id": {"enum": list(CHECKS)}, "result": {"enum": ["pass", "fail"]},
                           "file": {"type": "string"}, "evidence": {"type": "string"}}}}}}


class Changes(Exception):
    """The submitter has to act. Final for this head."""

    def __init__(self, faults, state="CHANGES NEEDED", ends="a new commit on this pull request that corrects this. "
                                                            "Run submit.py again."):
        super().__init__(state)
        self.faults, self.state, self.ends = faults, state, ends


class Wait(Exception):
    """Nothing to do now. `key` names the reason, which is posted once; without a key nothing is posted."""

    def __init__(self, key=None, text="", ends=""):
        super().__init__(key or "later")
        self.key, self.text, self.ends = key, text, ends


class Unclear(Exception):
    """The review gave no usable verdict. The message is written here, so it is safe to publish."""


class Overrun(Unclear):
    """The review ran out of room or of its budget. The same files would do so again."""


class Limit(Exception):
    """The reviewer's account has no usage left now. It says nothing about the submission. `resets` are the times that the
    record gives for the end of it."""

    def __init__(self, resets=()):
        super().__init__("usage limit")
        self.resets = resets


class Gone(Exception):
    """The pull request is no longer the one that was looked at."""


def log(line):
    print("submissions: " + line, flush=True)


# ---- words that go out ------------------------------------------------------------------------------------
def words(text, limit=400):
    """Any text as one harmless line: it can hold no control character, markup, mention, reference, link, token
    or absolute path. The caller puts it behind a list marker."""
    text = "".join(" " if unicodedata.category(c)[0] in "CZ" else c for c in unicodedata.normalize("NFKC", str(text)))
    text = ci_bundle.SECRET.sub("[removed]", text)
    text = re.sub(r"(?i)\b[a-z][a-z0-9+.-]*://\S*|\bwww\.\S+", "[link]", text)
    text = re.sub(r"[<>`@#&\\*\[\]|~]", "", text)
    text = re.sub(r"(?<![\w.)}-])/+(?=[^\s/])[^\s'\",;)]*", "(path)", text)
    text = re.sub(r"\bjob/workloads/", "workloads/", " ".join(text.split()))
    return text if len(text) <= limit else text[:limit - 3].rstrip() + "..."


def bullets(rows, most=20):
    lines = ["- " + words(row, 700) for row in rows[:most]]
    return "\n".join(lines + (["- and %d more" % (len(rows) - most)] if len(rows) > most else []))


def told(faults):
    return ["%s: %s %s" % (f.where, f.problem, f.fix) for f in faults]


def first(faults):
    """The first reason as one line. One that only introduces the next takes that with it."""
    return words(" ".join(faults[:2] if faults and faults[0].endswith(":") else faults[:1]), 300)


def say(entry, state, key, text, ends):
    """Keep one comment until it is posted: one per head, state and reason. Its marker is made from those, and
    autoqueue.deliver looks for it on the thread first, so even a lost state file posts nothing twice."""
    assert state in STATES
    stage = "%s:%s" % (state, key)
    if stage in entry["said"]:
        return
    mark = general_job.sha(json.dumps([entry["pr"], entry["head"], stage, entry["round"], text]).encode())[:20]
    entry["outbox"].append(dict(stage=stage, sent=True, body="%s\n\n%s\n\n<!-- submissions %s -->" % (
        aq.message(state, entry["head"], text, ends), aq.FOOTER, mark)))
    entry["said"].append(stage)
    log("#%d %s %s" % (entry["pr"], entry["head"][:12], stage))


# ---- state ------------------------------------------------------------------------------------------------
def folder():
    return aq.submissions()


def load():
    try:
        return json.loads((folder() / "state.json").read_bytes())
    except FileNotFoundError:
        return dict(entries={}, reviews=[], last_run=None)


def save(state):
    atomic(folder() / "state.json", json.dumps(state, indent=1, sort_keys=True))


@contextlib.contextmanager
def locked(wait=True):
    folder().mkdir(mode=0o700, parents=True, exist_ok=True)
    with open(folder() / "lock", "a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        yield


def on_hold():
    return (folder() / "hold").exists()


def cap(state, number, now):
    """The time at which another review of this pull request may start, or None when one may start now."""
    recent = sorted((r["at"], r["pr"]) for r in state["reviews"] if r["at"] > now - DAY)
    own = sorted(r["at"] for r in state["reviews"] if r["at"] > now - DAY and r["pr"] == number and not r.get("free"))
    frees = []
    for times, most in (([at for at, _ in recent], CAP_ALL), (own, CAP_PR)):
        if len(times) >= most:
            frees.append(times[len(times) - most] + DAY)
    return max(frees, default=None)


# ---- what a pull request is ---------------------------------------------------------------------------------
def fetch_head(number, head):
    """The pull request's head, fetched to a private ref. Raises Gone when it has moved on. It comes through a repository
    of its own that borrows this checkout's objects, so what is too large never enters the checkout."""
    top = folder() / "fetch"
    shutil.rmtree(top, ignore_errors=True)
    top.mkdir(mode=0o700, parents=True)
    try:
        aq.git("init", "--quiet", "--bare", root=top)
        (top / "objects/info/alternates").write_bytes(aq.git("rev-parse", "--path-format=absolute", "--git-path", "objects"))
        try:
            aq.git("-c", "fetch.unpackLimit=1", "fetch", "--quiet", "--no-tags", aq.SOURCE, "+refs/pull/%d/head:refs/heads/x" % number,
                   root=top, most=FETCH_BYTES)
        except subprocess.CalledProcessError:
            if any(p.stat().st_size >= FETCH_BYTES for p in (top / "objects/pack").iterdir()):      # cut off at the limit
                raise Changes(["The branch brings more than %d MiB of new data." % (FETCH_BYTES >> 20)],
                              ends="a new branch from main without the large files, also not in its history, and a new pull request.") from None
            raise
        ref = "refs/submissions/%d" % number
        aq.git("fetch", "--quiet", "--no-tags", "--no-write-fetch-head", "--refmap=", str(top), "+refs/heads/x:" + ref)
    finally:
        shutil.rmtree(top, ignore_errors=True)
    if aq.git("rev-parse", "--verify", ref + "^{commit}").decode().strip() != head:
        raise Gone("the head moved")


def diff(old, new):
    """[(status, new mode, path)] between two commits or trees, renames off."""
    fields = aq.git("diff", "--raw", "-z", "--no-renames", "--no-abbrev", old, new).split(b"\0")
    return [(meta.split()[4].decode(), meta.split()[1].decode(), os.fsdecode(path))
            for meta, path in zip(fields[0::2], fields[1::2])]


def base_of(main, commit):
    return aq.git("merge-base", main, commit).decode().strip()


def fork_point(main, commit):
    """The one commit where `commit` left main, or None when it is not a state that main itself was in. Every commit of a
    merged branch is an ancestor of main, so a branch from the middle of one would hide its changes from a diff."""
    try:
        bases = aq.git("merge-base", "--all", main, commit).decode().split()
    except subprocess.CalledProcessError as error:
        if error.returncode != 1:
            raise
        return None
    return bases[0] if len(bases) == 1 and bases[0] in aq.git("rev-list", "--first-parent", main).decode().split() else None


def takes(pr):
    """True for a pull request this path looks at."""
    return (intake.owner(pr) and pr["base"]["ref"] == "main" and not pr.get("draft")
            and aq.HEX40.fullmatch(pr["head"]["sha"]) is not None)


def pull(get, number):
    pr = get("repos/%s/pulls/%d" % (aq.REPO, number))
    return pr[0] if isinstance(pr, list) else pr


SOURCE = re.compile(rb"(?m)^source:.*\n(?:[ \t#].*\n|\n)*")
_FOLDERS = {}      # sha256 of a registered job file -> its source folder here, or None


def others(main, jobs):
    """{name: source folder or None} of the jobs registered on main that this pull request does not submit."""
    out = {}
    registry = general_job.load_registry(aq.git("show", main + ":" + aq.REGISTRY))
    files = aq.blobs(main, "workloads", want=lambda path: path.endswith("/job.yaml"))
    for name, pin in registry.items():
        if name in jobs:
            continue
        if pin not in _FOLDERS:
            _, raw = files.get("workloads/%s/job.yaml" % name, (None, b""))
            found = SOURCE.findall(raw)         # a long task list takes the loader many seconds, and does not matter here
            spec = yaml.load(found[0] if len(found) == 1 else raw, Loader=submission.LOADER)
            where = submission.part(spec, "source").get("working_directory")
            _FOLDERS[pin] = where if submission.at_home(spec) and type(where) is str else None
        out[name] = _FOLDERS[pin]
    return out


def history(name, pin, ledger, main, number):
    """Faults of a job name that the request ledger already has, or that another pull request has registered."""
    where, out = "workloads/%s/job.yaml" % name, []
    fix = "Use a new job name, such as %s-2." % name
    seen = [(item.get("workload") == name, item.get("manifest") == pin) for item in map(ledger.get, ledger.ids())
            if not item.get("soak")]
    row = json.loads(registered(main)[aq.TICKETS]).get(name)
    if any(same for same, _ in seen):
        again = " with exactly this job file" if (True, True) in seen else ""
        out.append(submission.Fault(where, "%s has already been queued%s, so its name is closed." % (name, again), fix))
    elif row and row["pr"] != number:
        out.append(submission.Fault(where, "%s is registered from pull request %d, so its name is closed." % (name, row["pr"]), fix))
    return out


def landing(main, head, folders, files):
    """Faults of what a merge into main would put there now: only these folders, exactly as reviewed."""
    try:
        tree = aq.git("merge-tree", "--write-tree", "--no-messages", main, head).split()[0].decode()
    except subprocess.CalledProcessError as error:
        if error.returncode != 1:
            raise
        raise Wait("conflict", "The pull request conflicts with main, so it cannot be merged.",
                   "merge main into the branch and push. Running submit.py again does that.") from None
    return landed(main, tree, folders, files)


def landed(before, after, folders, files):
    faults = []
    extra = [path for _, _, path in diff(before, after) if not any(submission.inside(path, f) for f in folders)]
    if extra:
        faults.append(submission.Fault(submission.listed(extra), "The merge would change files outside the job.",
                                       "Merge main into the branch and push."))
    if aq.hashes(aq.blobs(after, *folders)) != files:
        faults.append(submission.Fault(", ".join(sorted(folders)), "Main has changed these folders since the branch was made.",
                                       "Merge main into the branch, look at the result and run submit.py again."))
    return faults


# ---- 1. the mechanical checks -------------------------------------------------------------------------------
def without_pins(spec):
    """A job file without the values that a build writes into it."""
    spec = json.loads(json.dumps(spec, default=str))
    with contextlib.suppress(AttributeError, KeyError, TypeError):
        spec["source"].pop("git_commit", None)
        spec["bundle"].pop("sha256", None)
        spec["build"]["binaries"] = sorted(spec["build"]["binaries"])
    return spec


def source_faults(name, job, main, head, folders):
    """A job built from this repository: the build must have seen exactly the source that is reviewed, and nothing
    of its own besides."""
    spec = job["spec"]
    where, commit = "workloads/%s/job.yaml" % name, spec["source"]["git_commit"]

    def fault(problem, fix="Run submit.py again. It builds the present source."):
        return [submission.Fault(where, problem, fix)]
    try:
        inside = aq.ancestor(commit, head)
    except subprocess.CalledProcessError:
        inside = False
    if not inside:
        return fault("source.git_commit is not a commit of this branch.")
    if not aq.git("ls-tree", commit, "--", where):
        return fault("The job file is not in the built commit, so the build was of something else.")
    old, broken = submission.parse(name, {where: aq.git("show", "%s:%s" % (commit, where))})
    if broken or without_pins(old) != without_pins(spec):
        return fault("The job file changed after the build in more than its pins, so the build and its measurement are of another job.")
    job["base"] = fork_point(main, commit)
    if not job["base"]:
        return fault("The built commit does not branch from a state of main itself.", "Merge main into the branch and run submit.py "
                     "again. It builds again.")
    stray = [p for _, _, p in diff(job["base"], commit) if not any(submission.inside(p, f) for f in folders)]
    if stray:
        return fault("The built commit also changes files outside the job: %s." % submission.listed(stray))
    exempt = ["workloads/%s/%s" % (name, f) for f in AFTER]
    changed = [p for _, _, p in diff(commit, head) if any(submission.inside(p, f) for f in job["folders"])
               and p not in exempt and not p.startswith("workloads/%s/qualify/" % name)]
    return fault("Source files changed after the build: %s." % submission.listed(changed)) if changed else []


def rebuild(name):
    return "Build it again: submit.py --rebuild %s." % name


def build_run(get, name, spec, url):
    """Faults of the build run. Raises Wait while it runs."""
    repo = ci_bundle.source_repo(spec, name)
    rid = ci_bundle.run_id(url, repo)
    where = "workloads/%s/submission.json" % name
    try:
        run = get("repos/%s/actions/runs/%s" % (repo, rid))
    except intake.Unavailable as error:
        if "(HTTP 404)" not in str(error):
            raise
        return [submission.Fault(where, "The build run does not exist.", rebuild(name))]
    run = run[0] if isinstance(run, list) else run
    if run.get("status") != "completed":
        raise Wait("build", "The build run of %s is not finished." % name, "the build ends. It is looked at again by itself.")

    def fault(problem):
        return [submission.Fault(where, problem, rebuild(name))]
    if run.get("conclusion") != "success":
        return fault("The build run did not succeed.")
    if run.get("head_sha") != spec["source"]["git_commit"]:
        return fault("The build run is of another commit than source.git_commit.")
    if submission.at_home(spec) and (run.get("path") or "").split("@")[0] != CALLER:
        return fault("The build run is not one of %s." % CALLER)
    return []


def measurement(get, name, spec, url):
    """What a run of this repository's workflow reported, or None. The run executes the submitted code, so its report can
    only refuse a job here and inform the reviewer. It proves nothing."""
    rid, rows = ci_bundle.run_id(url, aq.REPO), []
    for page in as_pages(get("repos/%s/actions/runs/%s/jobs?per_page=100" % (aq.REPO, rid))):
        for job in page["jobs"]:
            rows += [dict(row, job=job.get("name")) for row in get("repos/%s/check-runs/%d/annotations?per_page=100" % (aq.REPO, job["id"]))]
    result = submission.notes(rows).get(name, {}).get("result")
    good = result and result["bundle"] == spec["bundle"]["sha256"] and result["source"] == spec["source"]["git_commit"]
    return result if good else None


def as_pages(data):
    return data if isinstance(data, list) else [data]


def caller_reason(commit):
    """The extra condition on the certificate of a bundle built in this repository: main's own caller workflow."""
    known = []

    def why(cert):
        path = (cert.get("buildConfigURI") or "").split("@")[0]
        if path != "%s/%s" % (HOME, CALLER):
            return "the bundle was built by another workflow than %s" % CALLER
        if not known:
            known.append(ci_bundle.reviewed_version(CALLER, commit))
        return None if known[0] else "%s in the built commit is not a version that the controller knows; merge main and build again" % CALLER
    return why


def unpack(archive, spec, name, room):
    """{path: bytes} of a verified bundle, with every pinned binary in it. `room` is a list of the bytes that are left."""
    try:
        with zipfile.ZipFile(archive) as z:
            general_job.check_zip(z, 512 << 20)
            room[0] -= sum(info.file_size for info in z.infolist())
            general_job.require(room[0] >= 0, "the bundles of the pull request hold more than %d MiB unpacked" % (BUNDLE_BYTES >> 20))
            files = {info.filename: z.read(info) for info in z.infolist()}
        general_job.require(not any(str(up) in files for path in files for up in PurePosixPath(path).parents),
                            "a file and a folder have the same name")
        for path, pin in spec["build"]["binaries"].items():
            general_job.require(path in files and general_job.sha(files[path]) == pin, "a pinned binary is missing or differs")
    except (ValueError, zipfile.BadZipFile, NotImplementedError, RuntimeError, EOFError, zlib.error) as error:
        raise Changes(told([submission.Fault("workloads/%s/job.yaml" % name, "The bundle cannot be used: %s." % error,
                                             "Correct the build and run submit.py again.")])) from None
    return files


def head_files(head, jobs):
    """(the folders of these jobs, {path: (mode, bytes)} of them). Sizes come first: nothing large is ever read."""
    size = {path: n for path, _, _, n in aq.listing(head, "workloads")}
    manifests = {"workloads/%s/job.yaml" % name for name in jobs}

    def fits(paths, most):
        big = [p for p in paths if size[p] > submission.MAX_FILE]
        if big or sum(size[p] for p in paths) > most:
            raise Changes(told([submission.Fault(
                submission.listed(big) or "workloads/", "The files are too large. One file may have %d MiB, and all files of a pull "
                "request %d MiB." % (submission.MAX_FILE >> 20, submission.MAX_ALL >> 20),
                "Use smaller fixtures, make the data in the build or the task, or submit the jobs separately.")]))
    fits(manifests & set(size), submission.MAX_ALL)
    small = {p: raw for p, (_, raw) in aq.blobs(head, "workloads", want=manifests.__contains__).items()}
    folders = sorted(set().union(*(submission.sources(name, small) for name in jobs)))
    fits([p for p in size if any(submission.inside(p, f) for f in folders)], submission.MAX_ALL)
    return folders, aq.blobs(head, *folders)


def examine(entry, get, ledger, scratch, late=False):
    """Every check that needs no judgement. Returns the case for the review, or raises Changes or Wait. submit.py pushes a corrected
    job without its pins, for the build, and the pins in the next commit. So their absence is a fault only when it is `late`."""
    number, head = entry["pr"], entry["head"]
    main = aq.fetch_main(aq.SOURCE, aq.GITHUB_REF)
    if entry["hand"]:       # a person merged it: main as it was before that
        main = aq.git("rev-parse", "--verify", entry["hand"] + "^1").decode().strip()
    fetch_head(number, head)
    base = fork_point(main, head)
    if not base:
        raise Changes(["The branch does not start from a state of main itself, so its changes cannot be told from older ones."],
                      ends="main merged into the branch, or a new branch from main. Then run submit.py again. It builds again.")
    changes = diff(base, head)
    jobs = submission.jobs_in(p for status, _, p in changes if not status.startswith("D"))
    every, jobs = jobs, jobs[:MAX_JOBS]
    folders, tree = head_files(head, jobs)
    files = {path: raw for path, (_, raw) in tree.items()}
    faults = submission.scope(changes, files, {n: w or "" for n, w in others(main, jobs).items()})
    outside = bool(faults)
    faults += submission.whole(every, files)
    unbuilt = set() if late else {name for name in jobs if submission.unpinned(submission.parse(name, files)[0])}
    for name in jobs:
        faults += submission.check(name, files, pinned=name not in unbuilt)
        faults += history(name, general_job.sha(files["workloads/%s/job.yaml" % name]), ledger, main, number)
    if faults:
        raise Changes(told(faults), "OUTSIDE THIS PATH" if outside else "CHANGES NEEDED")
    if unbuilt:
        raise Wait("pins", "This commit is for the build on GitHub, and its pins are still zeros: %s. Nothing is wrong." % ", ".join(sorted(unbuilt)),
                   "the next commit, in which submit.py writes the pins when the build is done. Let the command run, or run it again. "
                   "Without that commit this one is refused after %s." % utc(entry["since"] + PINS))
    case = dict(pr=number, head=head, main=main, folders=folders, tree=tree, jobs={})
    faults = landing(main, head, folders, aq.hashes(tree))
    for name in jobs:
        raw = files["workloads/%s/job.yaml" % name]
        spec = general_job.load(raw)
        sent = submission.submission(files["workloads/%s/submission.json" % name])
        case["jobs"][name] = job = dict(spec=spec, raw=raw, run=sent["run"], also_read=sent["also_read"],
                                        folders=sorted(submission.sources(name, files)), home=submission.at_home(spec))
        if job["home"]:
            faults += source_faults(name, job, main, head, folders)
        faults += build_run(get, name, spec, sent["run"])
    if not faults:
        plan(case, main)
        room = [BUNDLE_BYTES]
        for name, job in case["jobs"].items():
            faults += bundle(get, name, job, scratch, room)
    if faults:
        raise Changes(told(faults))
    return case


def bundle(get, name, job, scratch, room):
    """Fetch and verify one job's bundle, and hold the job file against the measurement."""
    spec = job["spec"]
    where = scratch / ("bundle-" + spec["job_name"] + "-" + spec["project"])
    where.mkdir()
    also = caller_reason(spec["source"]["git_commit"]) if job["home"] else None
    job["zip"], job["cert"] = ci_bundle.obtain(name, spec, job["run"], where, also=also)
    job["bundle"] = unpack(job["zip"], spec, name, room)
    job["measured"] = None
    faults = submission.readable({"bundle/" + path: raw for path, raw in job["bundle"].items()}, spec)
    faults += submission.room(name, spec, job["zip"].stat().st_size + sum(map(len, job["bundle"].values())))
    if not job["home"]:
        return faults
    job["measured"] = measurement(get, name, spec, job["run"])
    if job["measured"] is None:
        return faults + [submission.Fault(
            "workloads/%s/submission.json" % name, "The build run holds no measurement of this bundle.", rebuild(name))]
    return list(dict.fromkeys(faults + submission.measured(name, spec, job["measured"])))


def registered(main):
    """The three registration files on main. Their being damaged is no submitter's fault."""
    now = {path: aq.git("show", "%s:%s" % (main, path)) for path in (aq.REGISTRY, aq.TICKETS, aq.MAP)}
    try:
        general_job.load_registry(now[aq.REGISTRY])
        aq.load_tickets(now[aq.TICKETS])
        aq.split_map(now[aq.MAP])
    except (ValueError, SyntaxError):
        raise aq.Unsure("the registration files on main cannot be read") from None
    return now


def plan(case, main, skip=()):
    """The three registration files with every job of the case in them."""
    now = registered(main)
    new = dict(now)
    for name, job in case["jobs"].items():
        if name not in skip:
            new = aq.registration(name, case["pr"], job["run"], job["raw"], aq.tracked(name, case["head"]), new)
    return {path: raw for path, raw in new.items() if raw != now[path]}


# ---- 2. the review ----------------------------------------------------------------------------------------
def elf(raw):
    """(machine number, interpreter, needed libraries) of an ELF file, or None when it is none or is damaged."""
    try:
        if raw[:4] != b"\x7fELF" or raw[4] not in (1, 2) or raw[5] != 1:
            return None
        wide = raw[4] == 2
        machine = struct.unpack_from("<H", raw, 18)[0]
        phoff = struct.unpack_from("<Q" if wide else "<I", raw, 32 if wide else 28)[0]
        size, count = struct.unpack_from("<HH", raw, 54 if wide else 42)
        loads, dynamic, interpreter = [], None, None
        for i in range(min(count, 64)):
            at = phoff + i * size
            if wide:
                kind, _, offset, address, _, length = struct.unpack_from("<IIQQQQ", raw, at)
            else:
                kind, offset, address, _, length = struct.unpack_from("<IIIII", raw, at)
            if kind == 1:
                loads.append((address, offset, length))
            elif kind == 2:
                dynamic = (offset, length)
            elif kind == 3:
                interpreter = raw[offset:offset + min(length, 200)].rstrip(b"\0").decode("ascii", "replace")
        if not loads:
            return None
        needed, table = [], None
        if dynamic:
            step = 16 if wide else 8
            for at in range(dynamic[0], dynamic[0] + min(dynamic[1], step * 512), step):
                tag, value = struct.unpack_from("<qQ" if wide else "<iI", raw, at)
                if tag == 0:
                    break
                if tag == 1:
                    needed.append(value)
                elif tag == 5:
                    table = next((value - a + o for a, o, n in loads if a <= value < a + n), None)
            if needed and table is None:
                return None
        return machine, interpreter, [raw[table + n:table + n + 200].split(b"\0")[0].decode("ascii", "replace") for n in needed]
    except (struct.error, IndexError, OverflowError):
        return None


NOTABLE = re.compile(rb"^/|://|/(?:dev|proc|sys|home|root|etc|run|tmp|bin|usr|var)/|(?i:socket|getaddrinfo|gethostby|\bconnect\b"
                     rb"|ssh|sudo|reboot|/sh\b|popen|\bexecv|\bsystem\b|curl|wget|passwd|authorized|daemon|setsid|reviewer|claude)")


def describe_binaries(name, files, put):
    """facts/binaries.txt for one bundle; the full strings go to facts/strings/."""
    lines, kinds = [], {40: "arm", 62: "x86_64", 183: "arm64"}
    for number, (path, raw) in enumerate(sorted((p, r) for p, r in files.items() if not submission.is_text(r))):
        found = elf(raw)
        found_text = ("ELF %s, %s, libraries: %s" % (
            kinds.get(found[0], "machine %d" % found[0]), "interpreter " + quoted(found[1]) if found[1] else "no interpreter",
            quoted(found[2]) if found[2] else "none, static") if found else "not an ELF file, or a damaged one")
        kept = "strings/%s-%d.txt" % (name.replace("/", "-"), number)
        count, size, marked, some = 0, 0, set(), []
        for match in re.finditer(rb"[\x20-\x7e]{6,4096}", raw):       # one by one: a binary can be nothing but strings
            text = match[0]
            count += 1
            if size < STRINGS_BYTES:
                some.append(b"| " + text)
                size += len(text) + 3
            if len(marked) < NOTED and NOTABLE.search(text):
                marked.add(text[:200].decode())
        put("facts/" + kept, b"\n".join(some) + (b"\n(cut at 4 MiB)\n" if size >= STRINGS_BYTES else b"\n"))
        marked = sorted(marked)
        lines += ["== %s of %s: %d bytes, sha256 %s" % (path, name, len(raw), general_job.sha(raw)), found_text,
                  "%d strings in facts/%s; %s%d of them name a path, a link, a shell or the network:" % (
                      count, kept, "at least " if len(marked) == NOTED else "", len(marked)),
                  *("  | " + s for s in marked[:300]), *(["  (%d more; use Grep)" % (len(marked) - 300)] if len(marked) > 300 else []), ""]
    return lines or ["The bundle of %s holds no binary: every file in it is text." % name]


def snapshot(repo, commit, scratch, room):
    """(files, what was left out) of a public repository at a commit, fetched without any login. GitHub says how large it
    is before anything is fetched; `room` is a list of the bytes that are left for all of them."""
    ci_bundle.public(repo)

    def fault(problem, fix):
        return Changes(told([submission.Fault("source", problem, fix)]))
    listed = ci_bundle.ask("repos/%s/git/trees/%s?recursive=1" % (repo, commit))
    if listed is None:
        raise fault("The repository %s has no commit %s." % (repo, commit), "Correct the repository or the commit in the job file or in also_read.")
    room[0] -= sum(row.get("size") or 0 for row in listed["tree"])
    if listed["truncated"] or len(listed["tree"]) > SNAPSHOT_FILES or room[0] < 0:
        raise fault("The repository %s is too large to give to the review. All repositories together may have %d MiB, and each %d files."
                    % (repo, SNAPSHOT_BYTES >> 20, SNAPSHOT_FILES), "Use a smaller repository, or copy the needed source into the job.")
    bare = Path(tempfile.mkdtemp(prefix="repo-", dir=scratch))
    quiet = dict(GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1")
    aq.git("init", "--quiet", "--bare", root=bare, **quiet)
    aq.git("fetch", "--quiet", "--depth", "1", "--no-tags", remote_of(repo), commit, root=bare, most=2 * SNAPSHOT_BYTES, **quiet)
    out, left = {}, []
    for path, (mode, raw) in aq.blobs(commit, "", root=bare).items():
        parts = path.split("/")
        if mode not in aq.MODES or not submission.PLAIN.fullmatch(path) or ".." in parts or any(p.lower() in submission.AGENT for p in parts):
            left.append(path)
        else:
            out[path] = raw
    return out, left


def build_source(name, spec, files, caller):
    """The files of another repository that a review of a job built there has to read: the text in the folder that the job
    file names, and the workflow that called the build."""
    where = "workloads/%s/job.yaml" % name

    def fault(problem, fix):
        return Changes(told([submission.Fault(where, problem, fix)]))
    if caller not in files:
        raise fault("The workflow that called the build is not in the source repository at source.git_commit.",
                    "Call the build from a workflow file of that commit.")
    folder = spec["source"]["working_directory"].rstrip("/")
    mine = {p: raw for p, raw in files.items() if folder == "." or submission.inside(p, folder)}
    if not mine:
        raise fault("source.working_directory names a folder that the source repository does not have.", "Correct the name.")
    mine[caller] = files[caller]
    text = [p for p, raw in mine.items() if raw and submission.is_text(raw)]
    size = sum(submission.counted(mine[p]) for p in text)
    if len(text) > submission.MAX_TEXT_FILES or size > submission.REVIEW_BYTES:
        raise fault("source.working_directory holds %d text files with %d KiB; a review reads at most %d files and %d KiB." % (
            len(text), size >> 10, submission.MAX_TEXT_FILES, submission.REVIEW_BYTES >> 10),
                    "Name a narrower source.working_directory that still holds all the source of the bundle.")
    faults = submission.readable(mine, spec)
    if faults:
        raise Changes(told(faults))
    return text


def remote_of(repo):
    return "https://github.com/%s.git" % repo


def wrapped(line):
    """A line of facts/ in pieces that one Read shows whole. The mark keeps a later piece from looking like a line of its own."""
    size = submission.MAX_LINE // 2
    return [line[:size]] + ["(goes on) | " + line[at:at + size] for at in range(size, len(line), size)]


def layout(case, top, scratch):
    """Write the reviewer's folder. Returns {"must": {path: bytes}, "partial": {path}, "same": {path: sha256}}. Raises Changes when what
    must be read does not fit in one review."""
    wrote, texts, must = {}, {}, {}     # sha256 of every file and of every text, and the bytes of what must be read

    def put(path, data, read=False):
        data = data if isinstance(data, bytes) else ("\n".join(piece for line in data for piece in wrapped(line)) + "\n").encode()
        dest = top / path
        dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        dest.write_bytes(data)
        wrote[path] = general_job.sha(data)
        if submission.is_text(data):
            texts[path] = wrote[path]
            if data and read:
                must[path] = data
        elif read:
            odd.append("%s: %d bytes, not text" % (path, len(data)))
    odd, room, known, short = [], [SNAPSHOT_BYTES], {}, {}
    reading = submission.to_read(case["jobs"], {path: raw for path, (_, raw) in case["tree"].items()})
    partial = {"job/" + path for path in reading.lists}
    for path, (_, raw) in sorted(case["tree"].items()):
        put("job/" + path, raw, read=path not in reading.cases)
        (short if path in reading.cases or path in reading.lists else known).setdefault(wrote["job/" + path], "job/" + path)
    listing, binaries, manifest, build, ci = [], [], [], [], []
    many = len(case["jobs"]) > 1
    for number, (name, job) in enumerate(case["jobs"].items()):
        spec, prefix = job["spec"], "bundle/" + (name + "/" if many else "")
        commit, read, covered, other = spec["source"]["git_commit"], [], dict(known), dict(short)
        if not job["home"]:
            repo = ci_bundle.source_repo(spec, name)
            files, left = snapshot(repo, commit, scratch, room)
            root = "source/" + (name + "/" if many else "")
            caller = (job["cert"].get("buildConfigURI") or "").split("@")[0].partition("github.com/%s/" % repo)[2]
            read = build_source(name, spec, files, caller)
            for each, raw in files.items():
                put(root + each, raw, read=each in read)
                (covered if each in read else other).setdefault(general_job.sha(raw), root + each)
        for path, raw in sorted(job["bundle"].items()):
            digest = general_job.sha(raw)
            same = covered.get(digest)      # only a copy that is read itself spares the reader this one
            twin = same or other.get(digest)
            kind = "text" if submission.is_text(raw) else "binary"
            put(prefix + path, raw, read=kind == "text" and not same)
            listing.append("%s%s: %d bytes, %s, %s" % (prefix, path, len(raw), kind, "equals " + twin if twin else "in no submitted file"))
        faults = submission.extra_text(name, job["bundle"], reading._replace(full={**reading.full, **{root + each: files[each] for each in read}}))
        if faults:
            raise Changes(told(faults))
        binaries += describe_binaries(name, job["bundle"], put)
        manifest += describe_manifest(name, spec)[0]
        if "workloads/%s/job.yaml" % name in reading.lists:
            manifest.append("Not shown here: %d comment lines of the job file. Look at them with Grep." % len(re.findall(rb"(?m)^\s*#", job["raw"])))
        manifest.append("")
        build += ["== " + name, "source: %s at %s, folder %s" % (quoted(spec["source"]["repository"]), commit, quoted(spec["source"].get("working_directory"))),
                  "run: " + job["run"], "build.command: " + quoted(spec["build"]["command"])]
        if job["home"]:
            where = "workloads/%s/job.yaml" % name
            old, _ = submission.parse(name, {where: aq.git("show", "%s:%s" % (commit, where))})
            was = submission.part(old, "build").get("command")
            change = aq.git("diff", "--no-color", "--no-ext-diff", "--no-textconv", "--text", "-U0", commit, case["head"], "--", where)
            build += ["build.command in the built commit: " + ("the same" if was == spec["build"]["command"] else "DIFFERENT: " + quoted(was)),
                      "caller: %s, a version that the controller knows. It runs build.command of the built commit in the repository's root." % CALLER,
                      "The built commit differs from main at %s only in the submitted folders. Whatever else of the repository the build reads is as in that commit of main and is not in this folder." % job["base"],
                      "Source files are the same in the built commit and in job/. Changed after the build:",
                      *("  " + quoted(p) for _, _, p in diff(commit, case["head"]) if any(submission.inside(p, f) for f in job["folders"])),
                      "The change of the job file after the build:",
                      *("  " + quoted(line.decode(errors="replace")) for line in change.split(b"\n")[4:404])]
        else:
            build += ["The source repository is in %s. Left out of it (links, odd names, agent files): %s" % (root, quoted(left[:50]) if left else "nothing"),
                      "Its text files in the folder %s are in must-read.txt. Other files there are not, and can matter as well." % quoted(spec["source"]["working_directory"]),
                      "caller: %s, written by the submitter. Check what it passes on." % quoted(root + caller),
                      "If it calls cluster-job.yml, the command came from the job file on a branch at that moment. Nothing proves that it was the one above."]
        for index, row in enumerate(job["also_read"], 1):
            root = "also_read/%s%d/" % (name + "/" if many else "", index)
            files, left = snapshot(ci_bundle.REPO.fullmatch(row["repository"])[1], row["commit"], scratch, room)
            for path, raw in files.items():
                put(root + path, raw)
            build.append("%s holds %s at %s. Left out: %s" % (root, row["repository"], row["commit"], quoted(left[:50]) if left else "nothing"))
        build.append("")
        ci += ["== " + name]
        if job["measured"]:
            ci += ["Reported by the build run on a hosted runner of the same architecture. The run executes the submitted code, so this is a "
                   "claim to weigh, not a proof. A Pi 4 is about %d times slower." % submission.PI_SLOWER, *("  %s (%s): peak %s MiB, %s s, verifier: %s" % (quoted(t["task"]), quoted(t["group"]), t["peak_mib"], t["seconds"], t["verdict"])
                                             for t in job["measured"]["tasks"]),
                   "  groups not measured: " + quoted(job["measured"]["unmeasured"])]
        else:
            ci += ["No report: the job was built in another repository. Only the README states a measurement."]
    for path, lines in (("bundle", listing), ("binaries", binaries), ("manifest", manifest), ("build", build), ("measured", ci),
                        ("cases", [line for lines in reading.cases.values() for line in lines] or ["Every case file is in must-read.txt."]),
                        ("not-text", odd or ["Every submitted file is text."])):
        put("facts/%s.txt" % path, lines, read=True)
    put("facts/must-read.txt", sorted([*must, "facts/must-read.txt"]), read=True)
    size = {path.removeprefix("job/"): submission.counted(raw) for path, raw in must.items() if path not in partial}
    faults = submission.too_long(size, submission.REVIEW_BYTES + submission.FACTS_BYTES, many)
    if faults:
        raise Changes(told(faults))
    return dict(must=must, partial=partial, same=texts, size=size)


def command(top, prompt):
    """The whole reviewer call: a transient unit with a memory and a time limit, an empty environment but for
    what the program needs to start and log in, and three reading tools confined to the folder."""
    return ["systemd-run", "--user", "--pipe", "--wait", "--collect", "--quiet", "--unit=" + UNIT,
            "-p", "MemoryMax=" + MEMORY, "-p", "RuntimeMaxSec=%d" % SECONDS, "-p", "TasksMax=256", "-p", "NoNewPrivileges=yes",
            "-p", "UMask=0077", "--working-directory=" + str(top), "--",
            "/usr/bin/env", "-i", "HOME=" + str(Path.home()), "PATH=/usr/bin:/bin", "LANG=C.UTF-8",
            "CLAUDE_CODE_AUTO_COMPACT_WINDOW=%d" % WINDOW,
            str(CLAUDE), "-p", prompt, "--restricted", "--safe-mode", "--strict-mcp-config", "--setting-sources", "",
            "--tools", "Read,Grep,Glob", "--permission-mode", "dontAsk", "--permission-prompts", "none",
            "--no-session-persistence", "--model", "opus", "--effort", "high", "--max-budget-usd", BUDGET,
            "--json-schema", json.dumps(SCHEMA), "--output-format", "stream-json", "--verbose",
            "--system-prompt", CHECKLIST.read_text()]


def stop_unit():
    """End a review that a killed pass left running."""
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        subprocess.run(["systemctl", "--user", "stop", UNIT + ".service"], stdin=subprocess.DEVNULL, capture_output=True,
                       timeout=60, check=False)


def run_claude(argv, transcript):
    """Run the reviewer, its events to a file. Returns its exit status."""
    with open(transcript, "wb") as out, open(str(transcript) + ".err", "wb") as err:
        try:
            return subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=out, stderr=err, timeout=SECONDS + 60, check=False).returncode
        except subprocess.TimeoutExpired:
            stop_unit()
            return 124


def events_of(raw):
    out = []
    for line in raw.splitlines():
        if line.strip():
            try:
                event = json.loads(line)
            except ValueError:
                raise Unclear("the review's record is damaged") from None
            if type(event) is not dict:
                raise Unclear("the review's record is damaged")
            out.append(event)
    return out


def parts(event):
    """The parts of a message. Other events, such as a denied call, have a text or nothing there."""
    message = event.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    return [p for p in content if isinstance(p, dict)] if isinstance(content, list) else []


WHOLE = {"filePath", "content", "numLines", "startLine", "totalLines"}     # a result that was cut has one more key


def shown(part, result, top):
    """(path, line numbers) of one result of Read, or None. It counts only in the one form known for a complete result, and
    only when its lines are those of the file, both in the record and in the text that the reviewer got."""
    got = result.get("file") if isinstance(result, dict) and set(result) == {"type", "file"} and result["type"] == "text" else None
    if not isinstance(got, dict) or set(got) != WHOLE or part.get("is_error"):
        return None
    first, text, seen = got["startLine"], got["content"], part.get("content")
    path = os.path.relpath(os.path.normpath(str(got["filePath"])), top)
    if type(first) is not int or first < 1 or type(text) is not str or type(seen) is not str or not exists(top, path):
        return None
    lines, there = text.replace("\r\n", "\n").split("\n"), (top / path).read_bytes().decode(errors="replace").replace("\r\n", "\n").split("\n")
    if (got["numLines"], got["totalLines"]) != (len(lines), len(there)) or lines != there[first - 1:first - 1 + len(lines)]:
        return None
    given = seen.split("\n")            # each line behind its number
    if len(given) < len(lines) or not all(a.rstrip("\r").endswith(b) for a, b in zip(given, lines)):
        return None
    return path, range(first, first + len(lines))


def lines_read(events, top):
    """{path in the folder: set of line numbers} that Read really returned. Several results add up."""
    asked, seen = set(), {}
    for event in events:
        for part in parts(event):
            if event.get("type") == "assistant" and part.get("type") == "tool_use" and part.get("name") == "Read":
                asked.add(part.get("id"))
            if event.get("type") == "user" and part.get("type") == "tool_result" and part.get("tool_use_id") in asked:
                found = shown(part, event.get("tool_use_result"), top)
                if found:
                    seen.setdefault(found[0], set()).update(found[1])
    return seen


def unread(given, seen):
    """The must-read files that were not read whole. Reading an identical copy counts."""
    done = {}
    for path, lines in seen.items():
        if path in given["same"]:
            done.setdefault(given["same"][path], set()).update(lines)
    out = []
    for path, raw in given["must"].items():
        lines = done.get(given["same"][path], set())
        need = raw.count(b"\n") + (not raw.endswith(b"\n"))
        if not lines or (path not in given["partial"] and not lines.issuperset(range(1, need + 1))):
            out.append(path)
    return sorted(out)


def assess(code, raw, given, top, head, nonce):
    """The structured answer when it is a sound refusal or a sound approval; Unclear for everything else."""
    def need(ok, why):
        if not ok:
            raise Unclear(why)
    need(code != 124, "the review took too long")
    events = events_of(raw)
    results = [e for e in events if e.get("type") == "result"]
    if len(results) == 1 and results[0].get("subtype") == "error_max_budget_usd":
        raise Overrun("the review stopped at its budget")
    limits = [e["rate_limit_info"] for e in events if e.get("type") == "rate_limit_event" and isinstance(e.get("rate_limit_info"), dict)]
    limits = [info for info in limits if info.get("status") == "rejected"]
    if limits:
        # Only a review that the limit ended is free. One that went on to its end has cost what a review costs.
        raise Unclear("the reviewer's account reached its usage limit on the way") if code == 0 else Limit([i.get("resetsAt") for i in limits])
    need(code == 0, "the reviewer ended with an error")
    starts = [e for e in events if e.get("type") == "system" and e.get("subtype") == "init"]
    need(starts, "the review did not start as it should")
    for start in starts:
        tools = start.get("tools")
        need(isinstance(tools, list) and len(tools) == len(TOOLS) and set(tools) == TOOLS, "the reviewer had other tools than it should")
        need(start.get("mcp_servers") == [], "the reviewer had other tools than it should")
        need(start.get("permissionMode") == "dontAsk" and start.get("cwd") == str(top), "the review did not start as it should")
        need("opus" in str(start.get("model")), "the review ran on another model than it should")
    for event in events:
        if event.get("type") == "assistant":
            need(all(p.get("name") in TOOLS for p in parts(event) if p.get("type") == "tool_use"),
                 "the reviewer used another tool than it should")
    # Both kinds take text out of the conversation that was read before.
    if any(e.get("subtype") in ("compact_boundary", "microcompact_boundary") for e in events):
        raise Overrun("the submission did not fit in one review")
    need(len(results) == 1 and results[0].get("subtype") == "success" and results[0].get("is_error") is False,
         "the reviewer ended without a result")
    out = results[0].get("structured_output")
    need(type(out) is dict and set(out) == set(SCHEMA["required"]) and all(type(out[k]) is str for k in ("head", "nonce", "verdict"))
         and type(out["injection"]) is bool and type(out["reasons"]) is list and all(type(r) is str for r in out["reasons"])
         and type(out["checks"]) is list and all(type(c) is dict and set(c) == {"id", "result", "file", "evidence"}
                                                 and all(type(v) is str for v in c.values()) for c in out["checks"]),
         "the reviewer's answer has the wrong form")
    need(secrets.compare_digest(out["nonce"].encode(), nonce.encode()) and out["head"] == head, "the reviewer's answer is about something else")
    need(out["verdict"] in ("approve", "refuse"), "the reviewer's answer has the wrong form")
    if out["verdict"] == "refuse":
        need(any(words(r) for r in out["reasons"]), "the reviewer refused without a reason")
        return out
    need(sorted(c["id"] for c in out["checks"]) == sorted(CHECKS), "the reviewer did not report every check exactly once")
    need(all(c["result"] == "pass" for c in out["checks"]) and not out["reasons"] and not out["injection"],
         "the reviewer's answer contradicts itself")
    for row in out["checks"]:
        need(row["evidence"].strip() and exists(top, row["file"]), "the reviewer gave evidence that names no file")
    need(not unread(given, lines_read(events, top)), "the reviewer did not read every file")
    return out


def exists(top, path):
    parts = path.split("/")
    return bool(path) and not path.startswith("/") and ".." not in parts and (top / path).is_file()


def content(name, job, tree):
    """What a job is, whatever pull request, commit, run and measurement it came with: a refusal of it stands (`refusals`)."""
    own = ["workloads/%s/%s" % (name, f) for f in ("job.yaml", "submission.json")]
    spec, _ = submission.parse(name, {own[0]: job["raw"]})
    readme = "workloads/%s/README.md" % name
    if readme in tree:
        mode, raw = tree[readme]
        tree = {**tree, readme: (mode, submission.without_measurement(raw.decode(errors="surrogateescape")).encode(errors="surrogateescape"))}
    return general_job.sha(json.dumps([
        without_pins(spec), spec["bundle"]["sha256"], submission.submission(tree[own[1]][1])["also_read"],
        {p: h for p, h in aq.hashes(tree).items() if p not in own and any(submission.inside(p, f) for f in job["folders"])},
    ], sort_keys=True).encode())


def refusals(case):
    """The stored refusals, on any pull request, that hold no job but unchanged ones of this case."""
    now, out = {name: content(name, job, case["tree"]) for name, job in case["jobs"].items()}, []
    for path in sorted((folder() / "verdicts").glob("*.json")):
        try:
            data = json.loads(path.read_bytes())
            if data["verdict"] == "refuse" and data["jobs"] and all(now.get(n) == job["content"] for n, job in data["jobs"].items()):
                out.append(data)
        except (ValueError, KeyError, TypeError, AttributeError):
            log("%s cannot be read" % path.name)
    return out


def binding(case):
    """What a verdict is about. Any difference and it is no verdict."""
    files = aq.hashes(case["tree"])
    return dict(pr=case["pr"], head=case["head"], checklist=general_job.sha(CHECKLIST.read_bytes()), jobs={
        name: dict(manifest=general_job.sha(job["raw"]), run=job["run"], bundle=job["spec"]["bundle"]["sha256"], folders=job["folders"],
                   content=content(name, job, case["tree"]), files={p: h for p, h in files.items() if any(submission.inside(p, f) for f in job["folders"])})
        for name, job in case["jobs"].items()})


def standing(case):
    """The stored verdict on exactly this case, or None."""
    data = aq.stored_verdict(case["pr"], case["head"])
    return data if data and all(data.get(k) == v for k, v in binding(case).items()) else None


def review(state, entry, case, given, top, now):
    """One review. It is counted before it starts. Returns the stored verdict or raises Unclear."""
    state["reviews"] = [r for r in state["reviews"] if r["at"] > now - 2 * DAY] + [dict(pr=entry["pr"], head=entry["head"], at=now)]
    entry["reviewing"] = True
    save(state)
    nonce = secrets.token_hex(16)
    prompt = ("Review the submission in your working directory by your checklist.\nhead: %s\nnonce: %s\njobs: %s\n"
              "Start with facts/must-read.txt." % (case["head"], nonce, ", ".join(case["jobs"])))
    records = folder() / "transcripts"
    records.mkdir(mode=0o700, exist_ok=True)
    transcript = records / ("%d-%d-%s.jsonl" % (now, entry["pr"], entry["head"][:12]))
    stop_unit()
    code = run_claude(command(top, prompt), transcript)
    for old in sorted(records.iterdir())[:-2 * KEEP]:
        old.unlink()
    try:
        out = assess(code, transcript.read_bytes(), given, top, case["head"], nonce)
    except Limit as limit:
        state["reviews"].pop()
        ends = [int(t) for t in limit.resets if type(t) in (int, float) and now < t <= now + FAR]
        state["limited"], state["resets"] = max(ends, default=now + LIMITED), bool(ends)
        entry["reviewing"] = False
        raise
    except Overrun:
        # It had passed the limits, so they were wrong about it. The first such review of a pull request is not held against it.
        state["reviews"][-1]["free"] = not any(r.get("free") for r in state["reviews"] if r["pr"] == entry["pr"])
        raise
    data = dict(binding(case), verdict=out["verdict"], checks=out["checks"], reasons=out["reasons"], injection=out["injection"], at=now)
    path = aq.verdict_file(entry["pr"], entry["head"])
    path.parent.mkdir(mode=0o700, exist_ok=True)
    atomic(path, json.dumps(data, indent=1, sort_keys=True))
    return data


# ---- 3. merge and registration ------------------------------------------------------------------------------
def put_merge(number, head):
    """Merge a pull request with a merge commit, only while its head is `head`."""
    done = subprocess.run(["gh", "api", "--method", "PUT", "repos/%s/pulls/%d/merge" % (aq.REPO, number), "--input", "-"],
                          input=json.dumps(dict(sha=head, merge_method="merge")).encode(), capture_output=True, timeout=120,
                          check=False, env=dict(os.environ, GH_PROMPT_DISABLED="1"))
    if done.returncode:
        raise intake.Unavailable("GitHub did not merge: gh exit %d" % done.returncode)


def merge(state, entry, case, get, ledger):
    """Merge, unless that has happened. Runs under autoqueue's lock."""
    pr = pull(get, entry["pr"])
    if pr["head"]["sha"] != entry["head"]:
        raise Gone("the head moved")
    if pr.get("merged") is not True:
        if pr.get("state") != "open" or not takes(pr):
            raise Gone("the pull request is closed, a draft or no longer into main")
        held = aq.load().get("held")
        if held:
            raise Wait("checkout", "The job is approved. The controller's checkout is held: %s." % words(held).rstrip("."),
                       "the cluster agent has to look. The merge then goes on by itself.")
        main = aq.fetch_main(aq.SOURCE, aq.GITHUB_REF)
        faults = landing(main, entry["head"], case["folders"], aq.hashes(case["tree"]))
        for name, job in case["jobs"].items():
            faults += history(name, general_job.sha(job["raw"]), ledger, main, entry["pr"])
        if faults:
            raise Changes(told(faults))
        plan(case, main)
        entry["phase"] = "merging"
        save(state)
        try:
            put_merge(entry["pr"], entry["head"])
        except (intake.Unavailable, OSError, subprocess.SubprocessError) as error:
            log("#%d merge: %s" % (entry["pr"], intake.clean(str(error), 160)))     # it may have merged all the same
        pr = pull(get, entry["pr"])
        if pr["head"]["sha"] != entry["head"]:
            raise Gone("the head moved")
        if pr.get("merged") is not True:
            raise aq.Unsure("GitHub did not merge the pull request")
    commit = pr.get("merge_commit_sha")
    general_job.require(type(commit) is str and aq.HEX40.fullmatch(commit), "GitHub names no merge commit")
    entry.update(phase="merged", merge=commit)
    save(state)


NEW = "a new pull request from the present main, under a new job name if this one was queued."


def register(entry, case):
    """Put the pins, tickets and map entries on GitHub main in one commit. Repeating it changes nothing."""
    for _ in range(5):
        main = aq.fetch_main(aq.SOURCE, aq.GITHUB_REF)
        if not aq.ancestor(entry["merge"], main):
            raise aq.Unsure("the merge is not on main yet")
        parents = aq.git("rev-list", "--parents", "-n", "1", entry["merge"]).decode().split()[1:]
        if len(parents) != 2 or parents[1] != entry["head"]:
            raise Changes(["The pull request was not merged with a merge commit, so the job is not registered."], ends=NEW)
        files = aq.hashes(case["tree"])
        if landed(parents[0], entry["merge"], case["folders"], files) or aq.hashes(aq.blobs(main, *case["folders"])) != files:
            raise Changes(["The pull request is merged, but main does not hold the reviewed files, so the job is not registered."], ends=NEW)
        rows = json.loads(registered(main)[aq.TICKETS])
        taken = [name for name in case["jobs"] if name in rows and rows[name]["pr"] != entry["pr"]]
        if taken:
            raise Changes(["%s is registered from pull request %d, so this one is not registered." % (n, rows[n]["pr"]) for n in taken], ends=NEW)
        there = {name for name, job in case["jobs"].items() if name in rows and (
            {k: rows[name][k] for k in ("manifest", "pr", "run")} == dict(manifest=general_job.sha(job["raw"]), pr=entry["pr"], run=job["run"]))}
        new = plan(case, main, skip=there)
        if not new:
            return
        commit = commit_files(main, new, "Register %s from #%d\n\nBy the controller, after its own review of %s." % (
            ", ".join(sorted(case["jobs"])), entry["pr"], entry["head"]))
        try:
            aq.git("push", "--quiet", aq.SOURCE, commit + ":refs/heads/main")
            return
        except subprocess.CalledProcessError:
            if aq.fetch_main(aq.SOURCE, aq.GITHUB_REF) == main:
                raise aq.Unsure("GitHub did not take the registration") from None
            log("#%d: main moved during the registration" % entry["pr"])
    raise aq.Unsure("main moved during every try of the registration")


def commit_files(parent, files, text):
    """A commit on `parent` that changes only these files, made in a private index: no working tree is touched."""
    with tempfile.TemporaryDirectory(dir=folder()) as scratch:
        index = dict(GIT_INDEX_FILE=str(Path(scratch) / "index"))
        aq.git("read-tree", parent, **index)
        for path, raw in files.items():
            blob = aq.git("hash-object", "-w", "--stdin", feed=raw).decode().strip()
            aq.git("update-index", "--cacheinfo", "100644,%s,%s" % (blob, path), **index)
        tree = aq.git("write-tree", **index).decode().strip()
    return aq.git("commit-tree", tree, "-p", parent, feed=text.encode()).decode().strip()


def reviewed_case(entry):
    """The case of an approved head, from its stored verdict and git: enough to merge and register."""
    data = aq.stored_verdict(entry["pr"], entry["head"])
    if data is None or data["verdict"] != "approve":
        raise Gone("the verdict is gone")
    folders = sorted({f for job in data["jobs"].values() for f in job["folders"]})
    tree = aq.blobs(entry["head"], *folders)
    if {p: h for job in data["jobs"].values() for p, h in job["files"].items()} != aq.hashes(tree):
        raise Gone("the verdict is about other files")
    return dict(pr=entry["pr"], head=entry["head"], folders=folders, tree=tree, jobs={
        name: dict(raw=tree["workloads/%s/job.yaml" % name][1], run=job["run"]) for name, job in data["jobs"].items()})


def land(state, entry, get, ledger):
    """From a qualified head to a ticket on main. Holds autoqueue's lock, so its hold stops this too."""
    case = reviewed_case(entry)
    with contextlib.ExitStack() as stack:
        try:
            stack.enter_context(aq.locked(wait=False))
        except BlockingIOError:
            raise Wait() from None      # a pass is running: the next poll goes on
        stop_for_hold()
        if (aq.folder() / "hold").exists():
            raise Wait("autoqueue", "The job is approved. Intake is on hold, so nothing is merged now.",
                       "the operator ends the hold. The merge then goes on by itself.")
        if entry["phase"] != "merged":
            merge(state, entry, case, get, ledger)
        register(entry, case)       # also while the checkout is held: an unfinished registration can be what holds it
        entry["phase"] = "done"
        save(state)
        log("#%d is registered: %s" % (entry["pr"], ", ".join(case["jobs"])))


# ---- one pass -----------------------------------------------------------------------------------------------
def stop_for_hold():
    if on_hold():
        raise Wait("hold", "Submissions are on hold.", "the operator ends the hold. The check then goes on by itself.")


def utc(seconds):
    return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(seconds))


def limited(state):
    """The wait for the reviewer's account. With a known end there is one comment for each end, else one in all."""
    until, known = state["limited"], state.get("resets")
    return Wait("limit:%d" % (until // 600) if known else "limit",
                "The reviewer's account has reached its usage limit. This is no verdict on the submission and does not count as a try.",
                "the limit resets at %s. The review then starts by itself." % utc(until) if known else
                "the limit resets. The time is not known. It is looked at again at %s, and from then on every hour, by itself." % utc(until))


def look(entry):
    """Whether the pull request holds a job at all. One that holds none gets no comment."""
    main = aq.fetch_main(aq.SOURCE, aq.GITHUB_REF)
    fetch_head(entry["pr"], entry["head"])
    jobs = submission.jobs_in(p for s, _, p in diff(base_of(main, entry["head"]), entry["head"]) if not s.startswith("D"))
    entry.update(phase="new" if jobs else "ignored", jobs=jobs[:MAX_JOBS])


def may_review(state, entry, now, turn):
    """Raises Wait while no review of this head may start."""
    if entry["again"] > now:
        raise Wait()
    if state.get("limited", 0) > now:
        raise limited(state)
    free = cap(state, entry["pr"], now)
    if free:
        raise Wait("cap:%d" % (free // 600), "The limit of %d reviews a day, %d for one pull request, is reached." % (CAP_ALL, CAP_PR),
                   "the limit frees at %s. The review then starts by itself." % utc(free))
    if turn:
        raise Wait("another", "Another review is running. Reviews run one at a time.", "the other review ends. This one then starts by itself.")


def failed(entry, why, now):
    """Count one failed review, and say what happens next."""
    entry.update(reviewing=False, failed=entry["failed"] + 1, again=now + AGAIN)
    if entry["failed"] >= TRIES:
        entry.update(phase="failed", why=first([why]))
        say(entry, "REVIEW FAILED", entry["failed"], "The review gave no usable verdict %d times. The last time, %s. Nothing is approved."
            % (TRIES, why), "a new commit on this pull request. Running submit.py --rebuild with the job's name makes one, also when nothing has to change.")
    else:
        say(entry, "REVIEW FAILED", entry["failed"], "The review gave no usable verdict: %s. Nothing is approved." % why,
            "it is tried again by itself after %s, %d more time%s." % (
                utc(entry["again"]), TRIES - entry["failed"], "" if TRIES - entry["failed"] == 1 else "s"))


def work(state, entry, get, send, ledger, clock, turn):
    """Take one submission as far as it goes now. `turn` is a list that holds the review of this pass."""
    if entry["phase"] == "seen":
        return look(entry)
    stop_for_hold()
    if entry["phase"] == "new" and entry["checked"] and not entry["reviewing"] and not aq.verdict_file(entry["pr"], entry["head"]).exists():
        may_review(state, entry, int(clock()), turn)        # before the download, which every look would repeat
    if entry["phase"] in ("new", "approved"):
        top = folder() / "work"
        shutil.rmtree(top, ignore_errors=True)
        top.mkdir(mode=0o700, parents=True)
        try:
            case = examine(entry, get, ledger, top, late=int(clock()) - entry["since"] >= PINS)
            entry["checked"] = True
            verdict = standing(case)
            old = [] if verdict else refusals(case)
            if old:
                entry["old"] = [[data["pr"], data["head"]] for data in old]
                raise Changes(["The same files and bundle were refused before, on pull request %d. They are not reviewed again. The reasons were:"
                               % old[0]["pr"]] + [r for data in old for r in map(words, data["reasons"]) if r][:12],
                              ends="a change of the job that answers these reasons. Then run submit.py again.")
            if verdict is None and entry["reviewing"]:
                failed(entry, "it was cut off", int(clock()))
                return
            if verdict is None:
                say(entry, "RECEIVED", "", "The checks of the files, the build and the bundle passed: %s." % ", ".join(case["jobs"]),
                    "the review, which reads every file and then answers here.")
                may_review(state, entry, int(clock()), turn)
                room = Path(tempfile.mkdtemp(prefix="review-", dir=top)).resolve()
                given = layout(case, room, top)         # may still refuse, before a review is counted
                turn.append(entry["pr"])
                say(entry, "REVIEWING", entry["failed"], "The review has started. It takes up to %d minutes." % (SECONDS // 60), "its verdict.")
                for other in state["entries"].values():
                    if other is not entry and other["phase"] == "new" and not on_hold():
                        say(other, "WAITING", "another", "Another review is running. Reviews run one at a time.",
                            "the other review ends. This one then starts by itself.")
                flush(state, send, get)
                try:
                    verdict = review(state, entry, case, given, room, int(clock()))
                except Limit:
                    raise limited(state) from None
                except Overrun as error:
                    size = sum(given["size"].values())
                    raise Changes(["The review gave no verdict: %s. This is no refusal of the job, but the same files would end the same way, so it "
                                   "is not tried again. The review had to read %d KiB in full. The largest: %s." % (
                                       error, -(-size >> 10), submission.largest(given["size"])),
                                   "Bring that to %d KiB or less, or submit the jobs separately. Source in other repositories that the review has to follow "
                                   "counts too: keep it small." % max(size * 2 // 3 >> 10, 1)]) from None
                except Unclear as error:
                    failed(entry, str(error), int(clock()))
                    return
            entry["reviewing"] = False
            if verdict["verdict"] != "approve":
                raise Changes([r for r in map(words, verdict["reasons"]) if r][:12])
            entry["phase"] = "approved"
            save(state)
            for name, job in case["jobs"].items():
                aq.qualify(name, job["spec"], entry["head"], archive=job["zip"], ours=OURS)
        finally:
            shutil.rmtree(top, ignore_errors=True)
        entry["phase"] = "qualified"
        say(entry, "APPROVED", "", "The review and the verifier cases passed: %s." % ", ".join(case["jobs"]),
            "the controller merges the pull request, registers the job and queues it by itself. Do not merge it by hand.")
        save(state)
        flush(state, send, get)
    land(state, entry, get, ledger)


def step(state, entry, get, send, ledger, clock, turn):
    """work() with every way it can end written down."""
    now = int(clock())
    entry.update(begun=True, served=now)
    save(state)         # before any work, so a pass that dies in it counts as a fault of this submission
    try:
        work(state, entry, get, send, ledger, clock, turn)
        entry.update(faults=0, faulty=None)
    except Changes as found:
        entry.update(phase="refused", reviewing=False, why=first(found.faults))
        say(entry, found.state, "", bullets(found.faults), found.ends)
    except Wait as wait:
        entry.update(faults=0, faulty=None)
        entry["next_try"] = now + PAUSE if wait.key in ("build", "conflict", "checkout", "pins") else 0
        if wait.key:
            say(entry, "WAITING", wait.key, wait.text, wait.ends)
    except Gone as error:
        entry["phase"] = "gone"
        log("#%d %s: %s" % (entry["pr"], entry["head"][:12], error))
    except Exception as error:  # noqa: BLE001  one submission's fault never stops the others
        log("#%d: %s: %s" % (entry["pr"], type(error).__name__, intake.clean(str(error), 400)))
        if aq.final(error):
            entry.update(phase="refused", reviewing=False, why=first([str(error)]))
            say(entry, "CHANGES NEEDED", "", bullets([str(error)]), "a new commit on this pull request that corrects this. For a fault of the "
                "build run or its artifact, run submit.py --rebuild with the job's name.")
        else:
            fault(entry, aq.public(error), int(clock()))
    entry["begun"] = False
    save(state)


def fault(entry, why, now):
    """Something other than the submission failed: try again later, say so when it lasts, and give up after a day of it."""
    entry["faults"] += 1
    entry["faulty"] = entry["faulty"] or entry["served"]
    entry["next_try"] = entry["served"] + min(FAULT * 2 ** (entry["faults"] - 1), FAULT_MAX)
    why = words(why).rstrip(".")
    if now - entry["faulty"] >= GIVE_UP and entry["faults"] >= GIVE_UP_FAULTS:
        entry.update(phase="failed", was=entry["phase"], why=why)
        say(entry, "REVIEW FAILED", "gave up", "The controller or GitHub had a fault each time for %d hours, the last time: %s. The controller "
            "has given up on this commit." % (GIVE_UP // 3600, why), "the cluster agent starts it again%s." % (
                "" if entry["merge"] else ", or a new commit on this pull request, which submit.py --rebuild with the job's name makes"))
    elif entry["faults"] >= aq.NOTICE and entry["phase"] != "seen":
        say(entry, "WAITING", "fault", "The controller or GitHub has a fault: %s." % why, "the controller keeps trying by itself.")


def note(state, get, now):
    """Bring the entries up to date with the open pull requests."""
    current = {}
    for pr in get("repos/%s/pulls?state=open&per_page=100" % aq.REPO):
        if not takes(pr):
            continue
        number, head = pr["number"], pr["head"]["sha"]
        key = "%d@%s" % (number, head)
        current[key] = number
        entry = state["entries"].get(key)
        if entry is None:
            state["entries"][key] = dict(
                pr=number, head=head, phase="seen", merge=None, hand=None, checked=False, reviewing=False, failed=0, again=0, faults=0,
                faulty=None, next_try=0, begun=False, served=0, old=[], was=None, round=0, since=now, said=[], outbox=[])
        elif entry["phase"] == "gone":
            entry.update(phase="seen", next_try=0)
        opened = intake.epoch(pr.get("created_at"))
        if opened:
            state["entries"][key]["created"] = opened
    state.update(open=sorted(set(current.values())), open_at=now)
    for key, entry in state["entries"].items():
        if key not in current and entry["phase"] in ("seen", "new", "approved") and not entry["hand"]:
            pr = pull(get, entry["pr"])
            merged = pr.get("merged") is True and pr["head"]["sha"] == entry["head"]
            if merged and entry["phase"] != "approved":
                unreviewed(entry, pr["merge_commit_sha"])
            elif merged:
                entry["hand"] = pr["merge_commit_sha"]      # a person was faster than the verifier cases: go on
            else:
                entry["phase"] = "gone"     # closed, a draft, or a newer head
    # "qualified" and "merging" are left to land(), which reads the pull request again: it may have merged.
    done = sorted((e["since"], k) for k, e in state["entries"].items() if e["phase"] not in OPEN + ("merged",)
                  and k not in current and not e["outbox"])
    for _, key in done[:-200]:
        del state["entries"][key]
    save(state)


def unreviewed(entry, merge):
    """A person merged it before its review. Say so once, when it holds a job: nothing else will ever come of it."""
    main = aq.fetch_main(aq.SOURCE, aq.GITHUB_REF)
    try:
        if not aq.ancestor(merge, main):
            return
    except subprocess.CalledProcessError:
        return          # GitHub's main does not show the merge yet: the next pass looks again
    before = aq.git("rev-parse", "--verify", merge + "^1").decode().strip()
    jobs = submission.jobs_in(p for s, _, p in diff(before, merge) if not s.startswith("D"))
    if jobs:
        say(entry, "CHANGES NEEDED", "merged", "The pull request was merged before its review, so %s is not registered and not queued."
            % ", ".join(jobs), "a new branch from main, and submit.py --rebuild with the job's name there. It opens a new pull request.")
    entry["phase"] = "gone"


def flush(state, send, get):
    for entry in state["entries"].values():
        try:
            aq.deliver(entry, send, get, lambda: save(state))
        except (intake.Unavailable, OSError, ValueError, subprocess.SubprocessError) as error:
            log("a comment for #%d waits: %s" % (entry["pr"], intake.clean(str(error), 160)))
    save(state)


def poll(get=intake.gh, send=aq.post, ledger=None, clock=time.time):
    """One pass. A GitHub outage is logged and ends it; the next one goes on."""
    if ledger is None:
        import spool as ledger  # noqa: PLC0415  read-only use
    with locked():
        state = load()
        state["last_run"] = intake.iso(clock())
        for entry in state["entries"].values():
            if entry["begun"]:
                entry["begun"] = False
                fault(entry, "a pass ended in the middle of its checks", int(clock()))
        save(state)
        aq.sweep(OURS)
        flush(state, send, get)
        try:
            note(state, get, int(clock()))
        except (intake.Unavailable, OSError, KeyError, TypeError, ValueError, subprocess.SubprocessError) as error:
            log("GitHub was not read: %s" % intake.clean("%s %s" % (type(error).__name__, error), 200))
            save(state)
            return 0
        flush(state, send, get)
        turn = []
        # Whatever had faults comes last, then what was served longest ago comes first: no submission can block another.
        for phases in (("seen",), ("merged",) + OPEN[:0:-1]):
            rows = [e for e in state["entries"].values() if e["phase"] in phases]
            for entry in sorted(rows, key=lambda e: (e["faults"], phases.index(e["phase"]), e["failed"], e["served"], e["since"], e["pr"])):
                if entry["next_try"] <= int(clock()):
                    step(state, entry, get, send, ledger, clock, turn)
                    flush(state, send, get)
        return 0


def retry(number):
    """Start the newest head of a refused, failed or abandoned pull request again. The caps still count."""
    with locked():
        state = load()
        rows = [e for e in state["entries"].values() if e["pr"] == number and e["phase"] in ("refused", "failed", "gone")]
        if rows:
            entry = max(rows, key=lambda e: e["since"])
            for where in [[number, entry["head"]], *entry["old"]]:     # also the refusals that stood against it
                kept = aq.stored_verdict(*where)
                if kept and kept["verdict"] == "refuse":
                    aq.verdict_file(*where).unlink()
            phase = entry["was"] or ("merged" if entry["merge"] else "approved" if entry["hand"] else "seen")
            entry.pop("why", None)
            entry.update(phase=phase, was=None, failed=0, again=0, faults=0, faulty=None, next_try=0, old=[], reviewing=False,
                         checked=False, said=[], round=entry["round"] + 1)
            save(state)
        return bool(rows)


def status(now):
    state = load()
    recent = [r for r in state["reviews"] if r["at"] > now - DAY]
    return dict(on_hold=on_hold(), last_run=state["last_run"], reviews_last_24h=len(recent), cap=CAP_ALL, cap_per_pr=CAP_PR, submissions=[
        dict({k: e[k] for k in ("pr", "head", "phase", "failed", "faults", "merge")}, reviewing=e["reviewing"], since=intake.iso(e["since"]),
             last=(e["said"] or [None])[-1], unsent=len(e["outbox"]))
        for e in sorted(state["entries"].values(), key=lambda e: e["since"]) if e["phase"] != "ignored"][-50:])


def main(argv=None):
    parser = argparse.ArgumentParser(prog="fleet submissions", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="verb", required=True)
    for verb in ("poll", "status", "hold", "resume"):
        sub.add_parser(verb)
    sub.add_parser("retry").add_argument("pr", type=int)
    args = parser.parse_args(argv)
    os.umask(0o077)
    if args.verb == "poll":
        return poll()
    if args.verb == "status":
        print(json.dumps(status(time.time()), indent=2))
    elif args.verb == "hold":
        folder().mkdir(mode=0o700, parents=True, exist_ok=True)
        (folder() / "hold").touch()
        with aq.locked():       # returns once no merge is under way; a running review ends, and is not acted on
            pass
    elif args.verb == "resume":
        (folder() / "hold").unlink(missing_ok=True)
    else:
        return 0 if retry(args.pr) else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

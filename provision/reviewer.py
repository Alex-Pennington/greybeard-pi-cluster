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
   a ticket only on that stored verdict.
4. The verifier cases run in the verifier sandbox on the verified bundle.
5. `land` merges with the head pinned and pushes one registration commit, made without a working tree, under
   autoqueue's lock. autoqueue.py then takes main and queues the ticket.

What this trusts: GitHub's main, its attestations and the owner's login for who opened a pull request; this
checkout's code and checklist. It does not trust one byte of the pull request, its texts or the reviewer's words:
title, body, comments and branch name are never read, and what the reviewer wrote is cleaned (`words`) before it
is posted. Every step is on disk before it starts, so a killed pass is repeated and nothing happens twice.
The reviewer is a judgement, not a proof: a task on a Pi still has no filesystem confinement.

State is in local/controller/submissions/, owner-only. In no pin list, so no request fingerprint moves.
"""
import argparse
import contextlib
import difflib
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
from inventory import atomic

HERE = Path(__file__).resolve().parent
CHECKLIST = HERE / "review" / "CHECKLIST.md"
CALLER = ".github/workflows/cluster-job.yml"
HOME = "https://github.com/" + aq.REPO
CLAUDE = Path.home() / ".local" / "bin" / "claude"
UNIT = "greybeard-review"            # one transient unit, so a second review cannot run beside it
OURS = "submit_"                     # names on the verifier stage that autoqueue's sweep leaves alone
CHECKS = ("pi-harm", "x86-harm", "saga-harm", "network", "build-honest", "does-what-readme-says", "verifier-real",
          "one-hour", "memory", "admission", "no-steering")
TOOLS = {"Read", "Grep", "Glob", "StructuredOutput"}
BUDGET, SECONDS, MEMORY = "10", 2400, "4G"
DAY, CAP_ALL, CAP_PR = 86400, 10, 4  # reviews started in any 24 hours, failed ones included
TRIES = 3                            # reviews of one head before it is given up
AGAIN = 1800                         # seconds between two tries of a failed review
PAUSE, FAULT, FAULT_MAX = 300, 120, 3600     # seconds to the next look at a waiting or faulty submission
MAX_JOBS, MAX_FILES, MAX_BYTES = 4, 160, 3 << 19         # jobs and text of one review
SNAPSHOT_FILES, SNAPSHOT_BYTES = 20000, 200 << 20        # of one repository beside the submission
VALUES = 400                         # distinct values of a parameter that the manifest summary lists
KEEP = 40                            # transcripts kept
AFTER = ("job.yaml", "README.md", "submission.json")     # files of a job folder that may change after the build
BLIND = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg", ".pdf", ".ipynb"}  # Read does not show these as text
AGENT = {"claude.md", "claude.local.md", "agents.md", "gemini.md", ".claude", ".mcp.json", ".cursor", ".codex"}
STATES = ("RECEIVED", "WAITING", "REVIEWING", "CHANGES NEEDED", "OUTSIDE THIS PATH", "REVIEW FAILED", "APPROVED")
OPEN = ("new", "approved", "qualified", "merging")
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
    frees = []
    for times, most in (([at for at, _ in recent], CAP_ALL), ([at for at, pr in recent if pr == number], CAP_PR)):
        if len(times) >= most:
            frees.append(times[len(times) - most] + DAY)
    return max(frees, default=None)


# ---- what a pull request is ---------------------------------------------------------------------------------
def fetch_head(number, head):
    """The pull request's head, fetched to a private ref. Raises Gone when it has moved on."""
    ref = "refs/submissions/%d" % number
    aq.git("fetch", "--quiet", "--no-tags", "--no-write-fetch-head", "--refmap=", aq.SOURCE,
           "+refs/pull/%d/head:%s" % (number, ref))
    if aq.git("rev-parse", "--verify", ref + "^{commit}").decode().strip() != head:
        raise Gone("the head moved")


def diff(old, new):
    """[(status, new mode, path)] between two commits or trees, renames off."""
    fields = aq.git("diff", "--raw", "-z", "--no-renames", "--no-abbrev", old, new).split(b"\0")
    return [(meta.split()[4].decode(), meta.split()[1].decode(), os.fsdecode(path))
            for meta, path in zip(fields[0::2], fields[1::2])]


def base_of(main, commit):
    return aq.git("merge-base", main, commit).decode().strip()


def takes(pr):
    """True for a pull request this path looks at."""
    return (intake.owner(pr) and pr["base"]["ref"] == "main" and not pr.get("draft")
            and aq.HEX40.fullmatch(pr["head"]["sha"]) is not None)


def pull(get, number):
    pr = get("repos/%s/pulls/%d" % (aq.REPO, number))
    return pr[0] if isinstance(pr, list) else pr


_FOLDERS = {}      # sha256 of a registered job file -> its source folder here, or None


def others(main, jobs):
    """{name: source folder or None} of the jobs registered on main that this pull request does not submit."""
    out = {}
    registry = general_job.load_registry(aq.git("show", main + ":" + aq.REGISTRY))
    files = aq.blobs(main, "workloads")
    for name, pin in registry.items():
        if name in jobs:
            continue
        if pin not in _FOLDERS:
            _, raw = files.get("workloads/%s/job.yaml" % name, (None, b""))
            spec = yaml.load(raw, Loader=submission.LOADER) if raw else None
            where = submission.part(spec, "source").get("working_directory")
            _FOLDERS[pin] = where if submission.at_home(spec) and type(where) is str else None
        out[name] = _FOLDERS[pin]
    return out


def history(name, pin, ledger):
    """Faults of a job name or pin that the request ledger already has."""
    where, out = "workloads/%s/job.yaml" % name, []
    seen = [(item.get("workload") == name, item.get("manifest") == pin) for item in map(ledger.get, ledger.ids())
            if not item.get("soak")]
    if any(same for same, _ in seen):
        again = " with exactly this job file" if (True, True) in seen else ""
        out.append(submission.Fault(where, "%s has already been queued%s, so its name is closed." % (name, again),
                                    "Use a new job name, such as %s-2." % name))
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
def names_ok(files):
    """Faults of file names that mean something to an agent, or that the reviewer's Read cannot show as text."""
    agent = [p for p in files if any(part.lower() in AGENT for part in p.split("/"))]
    blind = [p for p, raw in files.items() if Path(p).suffix.lower() in BLIND and submission.is_text(raw)]
    return ([submission.Fault(submission.listed(agent), "These names are instructions for an agent.", "Remove the files.")]
            if agent else []) + (
        [submission.Fault(submission.listed(blind), "These are text files with the name of an image or document, which the "
                          "review cannot read.", "Rename them, for example to .txt, or remove them.")] if blind else [])


def without_pins(spec):
    """A job file without the values that a build writes into it."""
    spec = json.loads(json.dumps(spec, default=str))
    with contextlib.suppress(AttributeError, KeyError, TypeError):
        spec["source"].pop("git_commit", None)
        spec["bundle"].pop("sha256", None)
        spec["build"]["binaries"] = sorted(spec["build"]["binaries"])
    return spec


def source_faults(name, spec, main, head, folders):
    """A job built from this repository: the build must have seen exactly the source that is reviewed, and nothing
    of its own besides."""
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
    stray = [p for _, _, p in diff(base_of(main, commit), commit) if not any(submission.inside(p, f) for f in folders)]
    if stray:
        return fault("The built commit also changes files outside the job: %s." % submission.listed(stray))
    exempt = ["workloads/%s/%s" % (name, f) for f in AFTER]
    changed = [p for _, _, p in diff(commit, head) if any(submission.inside(p, f) for f in sources_of(name, spec))
               and p not in exempt and not p.startswith("workloads/%s/qualify/" % name)]
    return fault("Source files changed after the build: %s." % submission.listed(changed)) if changed else []


def sources_of(name, spec):
    return submission.sources(name, {"workloads/%s/job.yaml" % name: yaml.safe_dump(dict(source=spec["source"])).encode()})


def build_run(get, name, spec, url):
    """Faults of the build run. Raises Wait while it runs."""
    repo = ci_bundle.source_repo(spec, name)
    rid = ci_bundle.run_id(url, repo)
    run = get("repos/%s/actions/runs/%s" % (repo, rid))
    run = run[0] if isinstance(run, list) else run
    if run.get("status") != "completed":
        raise Wait("build", "The build run of %s is not finished." % name, "the build ends. It is looked at again by itself.")
    where = "workloads/%s/submission.json" % name

    def fault(problem):
        return [submission.Fault(where, problem, "Run submit.py again.")]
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
            rows += get("repos/%s/check-runs/%d/annotations?per_page=100" % (aq.REPO, job["id"]))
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
            known.append(ci_bundle.carried(CALLER, commit))
        return None if known[0] else "%s was changed in the built commit" % CALLER
    return why


def unpack(archive, spec, name):
    """{path: bytes} of a verified bundle, with every pinned binary in it."""
    try:
        with zipfile.ZipFile(archive) as z:
            general_job.check_zip(z, 512 << 20)
            files = {info.filename: z.read(info) for info in z.infolist()}
        general_job.require(not any(str(up) in files for path in files for up in PurePosixPath(path).parents),
                            "a file and a folder have the same name")
        for path, pin in spec["build"]["binaries"].items():
            general_job.require(path in files and general_job.sha(files[path]) == pin, "a pinned binary is missing or differs")
    except (ValueError, zipfile.BadZipFile, NotImplementedError, RuntimeError, EOFError, zlib.error) as error:
        raise Changes(told([submission.Fault("workloads/%s/job.yaml" % name, "The bundle cannot be used: %s." % error,
                                             "Correct the build and run submit.py again.")])) from None
    return files


def examine(entry, get, ledger, scratch):
    """Every check that needs no judgement. Returns the case for the review, or raises Changes or Wait."""
    number, head = entry["pr"], entry["head"]
    main = aq.fetch_main(aq.SOURCE, aq.GITHUB_REF)
    fetch_head(number, head)
    changes = diff(base_of(main, head), head)
    jobs = submission.jobs_in(p for status, _, p in changes if not status.startswith("D"))
    tree = aq.blobs(head, "workloads")
    files = {path: raw for path, (_, raw) in tree.items()}
    faults = submission.scope(changes, files, {n: w or "" for n, w in others(main, jobs).items()})
    outside = bool(faults)
    if len(jobs) > MAX_JOBS:
        faults.append(submission.Fault("workloads/", "The pull request holds %d jobs; at most %d are reviewed together."
                                       % (len(jobs), MAX_JOBS), "Split it into several pull requests."))
        jobs = jobs[:MAX_JOBS]
    for name in jobs:
        faults += submission.check(name, files, pinned=True)
        faults += history(name, general_job.sha(files["workloads/%s/job.yaml" % name]), ledger)
    folders = sorted(set().union(*(submission.sources(name, files) for name in jobs)))
    mine = {p: raw for p, raw in files.items() if any(submission.inside(p, f) for f in folders)}
    faults += names_ok(mine)
    text = [raw for raw in mine.values() if submission.is_text(raw)]
    if len(text) > MAX_FILES or sum(map(len, text)) > MAX_BYTES:
        faults.append(submission.Fault("workloads/", "The jobs hold %d text files with %d KiB together; one review reads at "
                                       "most %d files and %d KiB." % (len(text), sum(map(len, text)) >> 10, MAX_FILES,
                                                                      MAX_BYTES >> 10), "Submit the jobs separately."))
    if faults:
        raise Changes(told(faults), "OUTSIDE THIS PATH" if outside else "CHANGES NEEDED")
    case = dict(pr=number, head=head, main=main, folders=folders, tree={p: tree[p] for p in mine}, jobs={})
    faults = landing(main, head, folders, aq.hashes(case["tree"]))
    for name in jobs:
        raw = files["workloads/%s/job.yaml" % name]
        spec, own = general_job.load(raw), sorted(sources_of(name, general_job.load(raw)))
        sent = submission.submission(files["workloads/%s/submission.json" % name])
        case["jobs"][name] = dict(spec=spec, raw=raw, run=sent["run"], also_read=sent["also_read"], folders=own,
                                  home=submission.at_home(spec))
        if submission.at_home(spec):
            faults += source_faults(name, spec, main, head, folders)
        faults += build_run(get, name, spec, sent["run"])
    if not faults:
        plan(case, main)
        for name, job in case["jobs"].items():
            faults += bundle(get, name, job, scratch)
    if faults:
        raise Changes(told(faults))
    return case


def bundle(get, name, job, scratch):
    """Fetch and verify one job's bundle, and hold the job file against the measurement."""
    spec = job["spec"]
    where = scratch / ("bundle-" + spec["job_name"] + "-" + spec["project"])
    where.mkdir()
    also = caller_reason(spec["source"]["git_commit"]) if job["home"] else None
    job["zip"], job["cert"] = ci_bundle.obtain(name, spec, job["run"], where, also=also)
    job["bundle"] = unpack(job["zip"], spec, name)
    job["measured"] = None
    if not job["home"]:
        return names_ok(job["bundle"])
    job["measured"] = measurement(get, name, spec, job["run"])
    if job["measured"] is None:
        return names_ok(job["bundle"]) + [submission.Fault(
            "workloads/%s/submission.json" % name, "The build run holds no measurement of this bundle.", "Run submit.py again.")]
    return names_ok(job["bundle"]) + submission.measured(name, spec, job["measured"])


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
            kinds.get(found[0], "machine %d" % found[0]), "interpreter " + found[1] if found[1] else "no interpreter",
            ", ".join(found[2]) or "none, static") if found else "not an ELF file, or a damaged one")
        strings = re.findall(rb"[\x20-\x7e]{6,}", raw)
        kept = "strings/%s-%d.txt" % (name.replace("/", "-"), number)
        whole = b"\n".join(strings)
        put("facts/" + kept, whole[:4 << 20] + (b"\n(cut at 4 MiB)\n" if len(whole) > 4 << 20 else b"\n"))
        marked = sorted({s[:200].decode() for s in strings if NOTABLE.search(s)})
        lines += ["== %s of %s: %d bytes, sha256 %s" % (path, name, len(raw), general_job.sha(raw)), found_text,
                  "%d strings in facts/%s; %d of them name a path, a link, a shell or the network:" % (len(strings), kept, len(marked)),
                  *("  | " + s for s in marked[:300]), *(["  (%d more; use Grep)" % (len(marked) - 300)] if len(marked) > 300 else []), ""]
    return lines or ["The bundle of %s holds no binary: every file in it is text." % name]


def spread(values):
    """The distinct values of one placeholder in words, and whether all of them are covered. Texts that differ only in
    their digits are one shape, written with N for a run of digits."""
    values = {str(v) for v in values}
    numbers = {int(v) for v in values if re.fullmatch(r"[0-9]{1,18}", v)}
    shapes = {}
    for value in sorted(v for v in values if not re.fullmatch(r"[0-9]{1,18}", v)):
        shapes.setdefault(re.sub(r"[0-9]+", "N", value), []).append(value)
    rest = [v[0] if len(v) == 1 else "%s (%d, such as %s)" % (shape, len(v), v[0]) for shape, v in shapes.items()]
    text = ["%d whole numbers from %d to %d" % (len(numbers), min(numbers), max(numbers))] if numbers else []
    if rest:
        text.append("%d shapes of text: %s" % (len(rest), "  ".join(rest[:VALUES])))
    return "; ".join(text), len(rest) <= VALUES


def describe_manifest(name, spec):
    """(lines, complete): the job file without its task list, and every value that the tasks pass to a command."""
    lines = ["== %s, everything but the task list" % name,
             *yaml.safe_dump({k: v for k, v in spec.items() if k != "tasks"}, sort_keys=False, width=200).splitlines(),
             "", "== %s, tasks: %d" % (name, len(spec["tasks"]))]
    complete = True
    for group, command in spec["commands"].items():
        tasks = [t for t in spec["tasks"] if t["group"] == group]
        lines += ["group %s: %d tasks, network %s" % (group, len(tasks), sorted({general_job.network(spec, t) for t in tasks}))]
        for key in ("peak_ram_mib", "timeout_seconds", "scratch_mib"):
            found = [general_job.task_limits(spec, t)[key] for t in tasks]
            lines.append("  %s: %d to %d" % (key, min(found), max(found)))
        used = set(general_job.PLACE.findall(" ".join(command["argv"] + spec["verifier"]["argv"])))
        every = [general_job.values(t, attempt_dir="ATTEMPT", work_dir="WORK", exit=0) for t in tasks]
        for key in sorted(used - {"attempt_dir", "work_dir", "exit", "group"}):
            text, whole = spread(row[key] for row in every if key in row)
            complete &= whole
            lines.append("  {%s}: %s" % (key, text or "missing"))
        with contextlib.suppress(KeyError, ValueError):
            lines.append("  first command: " + " ".join(general_job.expand(command["argv"], every[0])))
    return lines, complete


def snapshot(repo, commit, scratch):
    """(files, what was left out) of a public repository at a commit, fetched without any login."""
    ci_bundle.public(repo)
    bare = Path(tempfile.mkdtemp(prefix="repo-", dir=scratch))
    quiet = dict(GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1")
    aq.git("init", "--quiet", "--bare", root=bare, **quiet)
    aq.git("fetch", "--quiet", "--depth", "1", "--no-tags", remote_of(repo), commit, root=bare, **quiet)
    sizes = [line.split()[3] for line in aq.git("ls-tree", "-r", "-l", "--full-tree", commit, root=bare).splitlines()]
    if len(sizes) > SNAPSHOT_FILES or sum(int(s) for s in sizes if s.isdigit()) > SNAPSHOT_BYTES:
        raise Changes(told([submission.Fault("source", "The repository %s is too large to give to the review." % repo,
                                             "Use a smaller repository, or copy the needed source into the job.")]))
    out, left = {}, []
    for path, (mode, raw) in aq.blobs(commit, "", root=bare).items():
        parts = path.split("/")
        if mode not in aq.MODES or not submission.PLAIN.fullmatch(path) or ".." in parts or any(p.lower() in AGENT for p in parts):
            left.append(path)
        else:
            out[path] = raw
    return out, left


def remote_of(repo):
    return "https://github.com/%s.git" % repo


def layout(case, top, scratch):
    """Write the reviewer's folder. Returns {"must": {path: bytes}, "partial": {path}, "same": {path: sha256}}."""
    wrote = {}

    def put(path, data):
        data = data if isinstance(data, bytes) else ("\n".join(data) + "\n").encode()
        dest = top / path
        dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        dest.write_bytes(data)
        wrote[path] = data
    must, partial = [], set()
    for path, (_, raw) in case["tree"].items():
        put("job/" + path, raw)
        if raw and submission.is_text(raw):
            must.append("job/" + path)
    known = {}
    for path in sorted(wrote):
        known.setdefault(general_job.sha(wrote[path]), path)
    listing, binaries, manifest, build, ci = [], [], [], [], []
    many = len(case["jobs"]) > 1
    for number, (name, job) in enumerate(case["jobs"].items()):
        spec, prefix = job["spec"], "bundle/" + (name + "/" if many else "")
        commit, size, count = spec["source"]["git_commit"], 0, 0
        for path, raw in sorted(job["bundle"].items()):
            put(prefix + path, raw)
            same = known.get(general_job.sha(raw))
            kind = "text" if submission.is_text(raw) else "binary"
            listing.append("%s%s: %d bytes, %s, %s" % (prefix, path, len(raw), kind, "equals " + same if same else "in no submitted file"))
            if kind == "text" and raw and not same:
                must.append(prefix + path)
                size, count = size + len(raw), count + 1
        if count > submission.MAX_TEXT_FILES or size > submission.MAX_TEXT_BYTES:
            raise Changes(told([submission.Fault(
                "workloads/" + name, "The bundle holds %d text files with %d KiB that are not in the source; the review must read "
                "them and cannot read that many." % (count, size >> 10), "Put them in the source, generate them in the task, or leave them out.")]))
        binaries += describe_binaries(name, job["bundle"], put)
        lines, complete = describe_manifest(name, spec)
        manifest += lines + [""]
        here = "job/workloads/%s/job.yaml" % name
        if complete and job["raw"].count(b"\n") > 2000:
            partial.add(here)
        build += ["== " + name, "source: %s at %s, folder %s" % (spec["source"]["repository"], commit, spec["source"].get("working_directory")),
                  "run: " + job["run"], "build.command: " + json.dumps(spec["build"]["command"])]
        if job["home"]:
            old = aq.git("show", "%s:workloads/%s/job.yaml" % (commit, name))
            was = submission.part(yaml.safe_load(old), "build").get("command")
            build += ["build.command in the built commit: " + ("the same" if was == spec["build"]["command"] else "DIFFERENT: " + json.dumps(was)),
                      "caller: %s, unchanged from main. It runs build.command of the built commit in the repository's root." % CALLER,
                      "The built commit differs from main only in the submitted folders. Whatever else of the repository the build reads is as on main and is not in this folder.",
                      "Source files are the same in the built commit and in job/. Changed after the build:",
                      *("  " + p for _, _, p in diff(commit, case["head"]) if any(submission.inside(p, f) for f in job["folders"])),
                      "The change of the job file after the build:",
                      *("  " + line for line in list(difflib.unified_diff(old.decode(errors="replace").splitlines(),
                                                                         job["raw"].decode(errors="replace").splitlines(), lineterm="", n=0))[:400])]
        else:
            repo = ci_bundle.source_repo(spec, name)
            files, left = snapshot(repo, commit, scratch)
            root = "source/" + (name + "/" if many else "")
            for path, raw in files.items():
                put(root + path, raw)
            path = (job["cert"].get("buildConfigURI") or "").split("@")[0].partition("github.com/%s/" % repo)[2]
            build += ["The source repository is in %s. Left out of it (links, odd names, agent files): %s" % (root, ", ".join(left[:50]) or "nothing"),
                      "caller: %s%s, written by the submitter. Check what it passes on." % (root, path),
                      "If it calls cluster-job.yml, the command came from the job file on a branch at that moment. Nothing proves that it was the one above."]
            if path in files:
                must.append(root + path)
            else:
                build.append("WARNING: the caller workflow is not among the files.")
        for index, row in enumerate(job["also_read"], 1):
            root = "also_read/%s%d/" % (name + "/" if many else "", index)
            files, left = snapshot(ci_bundle.REPO.fullmatch(row["repository"])[1], row["commit"], scratch)
            for path, raw in files.items():
                put(root + path, raw)
            build.append("%s holds %s at %s. Left out: %s" % (root, row["repository"], row["commit"], ", ".join(left[:50]) or "nothing"))
        build.append("")
        ci += ["== " + name]
        if job["measured"]:
            ci += ["Reported by the build run on a hosted runner of the same architecture. The run executes the submitted code, so this is a "
                   "claim to weigh, not a proof. A Pi 4 is about %d times slower." % submission.PI_SLOWER, *("  %s (%s): peak %s MiB, %s s, verifier: %s" % (t["task"], t["group"], t["peak_mib"], t["seconds"], t["verdict"])
                                             for t in job["measured"]["tasks"]),
                   "  groups not measured: " + (", ".join(job["measured"]["unmeasured"]) or "none")]
        else:
            ci += ["No report: the job was built in another repository. Only the README states a measurement."]
    odd = ["%s: %d bytes, not text" % (p, len(raw)) for p, raw in sorted(wrote.items()) if p.startswith("job/") and not submission.is_text(raw)]
    for path, lines in (("bundle", listing), ("binaries", binaries), ("manifest", manifest), ("build", build), ("measured", ci),
                        ("not-text", odd or ["Every submitted file is text."])):
        put("facts/%s.txt" % path, lines)
        must.append("facts/%s.txt" % path)
    must.append("facts/must-read.txt")
    put("facts/must-read.txt", sorted(must))
    return dict(must={p: wrote[p] for p in must}, partial=partial,
                same={p: general_job.sha(raw) for p, raw in wrote.items() if submission.is_text(raw)})


def command(top, prompt):
    """The whole reviewer call: a transient unit with a memory and a time limit, an empty environment but for
    what the program needs to start and log in, and three reading tools confined to the folder."""
    return ["systemd-run", "--user", "--pipe", "--wait", "--collect", "--quiet", "--unit=" + UNIT,
            "-p", "MemoryMax=" + MEMORY, "-p", "RuntimeMaxSec=%d" % SECONDS, "-p", "TasksMax=256", "-p", "NoNewPrivileges=yes",
            "-p", "UMask=0077", "--working-directory=" + str(top), "--",
            "/usr/bin/env", "-i", "HOME=" + str(Path.home()), "PATH=/usr/bin:/bin", "LANG=C.UTF-8",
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


def lines_read(events, top):
    """{path in the folder: set of line numbers} that Read really returned."""
    asked, seen = set(), {}
    for event in events:
        content = (event.get("message") or {}).get("content")
        for part in content if isinstance(content, list) else []:
            if not isinstance(part, dict):
                continue
            if event.get("type") == "assistant" and part.get("type") == "tool_use" and part.get("name") == "Read":
                asked.add(part.get("id"))
            result = event.get("tool_use_result")
            if (event.get("type") == "user" and part.get("type") == "tool_result" and part.get("tool_use_id") in asked
                    and not part.get("is_error") and isinstance(result, dict) and result.get("type") == "text"):
                got = result.get("file") or {}
                path = os.path.relpath(os.path.normpath(str(got.get("filePath"))), top)
                first, count = got.get("startLine"), got.get("numLines")
                if type(first) is int and type(count) is int and 0 < first and 0 <= count < 1 << 24:
                    seen.setdefault(path, set()).update(range(first, first + count))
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
        raise Unclear("the review stopped at its budget")
    if any(e.get("type") == "rate_limit_event" and (e.get("rate_limit_info") or {}).get("status") == "rejected" for e in events):
        raise Unclear("the reviewer's account has reached its usage limit")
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
        content = (event.get("message") or {}).get("content")
        if event.get("type") == "assistant" and isinstance(content, list):
            need(all(p.get("name") in TOOLS for p in content if isinstance(p, dict) and p.get("type") == "tool_use"),
                 "the reviewer used another tool than it should")
    need(not any(e.get("subtype") == "compact_boundary" for e in events), "the submission did not fit in one review")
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


def binding(case):
    """What a verdict is about. Any difference and it is no verdict."""
    files = aq.hashes(case["tree"])
    return dict(pr=case["pr"], head=case["head"], checklist=general_job.sha(CHECKLIST.read_bytes()), jobs={
        name: dict(manifest=general_job.sha(job["raw"]), run=job["run"], bundle=job["spec"]["bundle"]["sha256"], folders=job["folders"],
                   files={p: h for p, h in files.items() if any(submission.inside(p, f) for f in job["folders"])})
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
    out = assess(code, transcript.read_bytes(), given, top, case["head"], nonce)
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
            faults += history(name, general_job.sha(job["raw"]), ledger)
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


def may_review(state, entry, now, turn):
    """Raises Wait while no review of this head may start."""
    if entry["again"] > now:
        raise Wait()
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
        entry["phase"] = "failed"
        say(entry, "REVIEW FAILED", entry["failed"], "The review gave no usable verdict %d times. The last time, %s. Nothing is approved."
            % (TRIES, why), "a new commit on this pull request, or the cluster agent starts it again.")
    else:
        say(entry, "REVIEW FAILED", entry["failed"], "The review gave no usable verdict: %s. Nothing is approved." % why,
            "it is tried again by itself after %s, %d more time%s." % (
                utc(entry["again"]), TRIES - entry["failed"], "" if TRIES - entry["failed"] == 1 else "s"))


def work(state, entry, get, send, ledger, clock, turn):
    """Take one submission as far as it goes now. `turn` is a list that holds the review of this pass."""
    stop_for_hold()
    if entry["phase"] == "new" and entry["checked"] and not entry["reviewing"] and not aq.verdict_file(entry["pr"], entry["head"]).exists():
        may_review(state, entry, int(clock()), turn)        # before the download, which every look would repeat
    if entry["phase"] in ("new", "approved"):
        top = folder() / "work"
        shutil.rmtree(top, ignore_errors=True)
        top.mkdir(mode=0o700, parents=True)
        try:
            case = examine(entry, get, ledger, top)
            entry["checked"] = True
            verdict = standing(case)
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
    try:
        work(state, entry, get, send, ledger, clock, turn)
        entry.update(faults=0)
    except Changes as found:
        entry.update(phase="refused", reviewing=False)
        say(entry, found.state, "", bullets(found.faults), found.ends)
    except Wait as wait:
        entry["next_try"] = now + PAUSE if wait.key in ("build", "conflict", "checkout") else 0
        if wait.key:
            say(entry, "WAITING", wait.key, wait.text, wait.ends)
    except Gone as error:
        entry["phase"] = "gone"
        log("#%d %s: %s" % (entry["pr"], entry["head"][:12], error))
    except Exception as error:  # noqa: BLE001  one submission's fault never stops the others
        log("#%d: %s: %s" % (entry["pr"], type(error).__name__, intake.clean(str(error), 400)))
        if aq.final(error):
            entry.update(phase="refused", reviewing=False)
            say(entry, "CHANGES NEEDED", "", bullets([str(error)]), Changes([]).ends)
        else:
            entry["faults"] += 1
            entry["next_try"] = now + min(FAULT * 2 ** (entry["faults"] - 1), FAULT_MAX)
            if entry["faults"] >= aq.NOTICE:
                say(entry, "WAITING", "fault", "The controller or GitHub has a fault: %s." % words(aq.public(error)).rstrip("."),
                    "the controller keeps trying by itself.")
    save(state)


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
            try:
                main = aq.fetch_main(aq.SOURCE, aq.GITHUB_REF)
                fetch_head(number, head)
                jobs = submission.jobs_in(p for s, _, p in diff(base_of(main, head), head) if not s.startswith("D"))
            except (Gone, OSError, ValueError, aq.Held, subprocess.SubprocessError) as error:
                log("#%d waits: %s" % (number, type(error).__name__))
                continue
            state["entries"][key] = dict(pr=number, head=head, phase="new" if jobs else "ignored", merge=None, checked=False,
                                         reviewing=False, failed=0, again=0, faults=0, next_try=0, round=0, since=now, said=[], outbox=[])
        elif entry["phase"] == "gone":
            entry.update(phase="new", next_try=0)
    for key, entry in state["entries"].items():
        if key not in current and entry["phase"] in ("new", "approved"):
            entry["phase"] = "gone"         # closed, a draft, or a newer head
    # "qualified" and "merging" are left to land(), which reads the pull request again: it may have merged.
    done = sorted((e["since"], k) for k, e in state["entries"].items() if e["phase"] not in OPEN + ("merged",)
                  and k not in current and not e["outbox"])
    for _, key in done[:-200]:
        del state["entries"][key]
    save(state)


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
        aq.sweep(OURS)
        flush(state, send, get)
        try:
            note(state, get, int(clock()))
        except (intake.Unavailable, OSError, KeyError, TypeError, ValueError, subprocess.SubprocessError) as error:
            log("GitHub was not read: %s" % intake.clean("%s %s" % (type(error).__name__, error), 200))
            save(state)
            return 0
        turn = []
        rows = [e for e in state["entries"].values() if e["phase"] in OPEN + ("merged",)]
        for entry in sorted(rows, key=lambda e: (-(OPEN + ("merged",)).index(e["phase"]), e["failed"], e["since"], e["pr"])):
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
            kept = aq.stored_verdict(number, entry["head"])
            if kept and kept["verdict"] == "refuse":
                aq.verdict_file(number, entry["head"]).unlink()
            entry.update(phase="merged" if entry["merge"] else "new", failed=0, again=0, faults=0, next_try=0, reviewing=False,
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

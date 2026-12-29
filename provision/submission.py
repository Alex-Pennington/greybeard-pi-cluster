"""The static rules of a workload submission, in one place for everyone who applies them.

submit.py (the submitter), job_ci.py (GitHub's runners) and the controller all import this module, so a job
that passes in one place passes in the others. It trusts nothing: every file is untrusted bytes, passed as
{path in the repository: bytes}. It runs no git and no gh, reads no state and writes nothing.

    jobs_in(paths)                    the jobs whose job.yaml is among these paths
    scope(changes, files, others)     faults of a change as a whole: what it may touch
    check(name, files, pinned=True)   faults of one job
    whole(names, files)               faults of the jobs of one pull request together
    sources(name, files)              the folders that belong to a job
    submission(raw)                   submission.json, parsed strictly
    named(value)                      a submitter's name, as submitted_by may hold it
    odd_text(raw)                     what in a text a reader would not see, or None
    must_be_text(path, raw, spec)     whether a file is code that has to be readable text
    without_measurement(text)         a README without the line that submit.py writes
    notes(annotations)                what a cluster-job run measured, from its public annotations
    measured(spec, result)            faults of a job file against that measurement
    room(name, spec, size)            whether an arm64 task fits in the free memory of a board
    to_read(names, files)             what a review reads in full, and what it is shown in short
    extra_text(name, bundle, reading) whether a review can also read what only the bundle holds

A fault says where, what is wrong and what to do about it. It quotes author text only through `plain`, so it is
safe to publish. Every function returns all the faults it can find, not the first one.
"""
import base64
import contextlib
import functools
import io
import itertools
import json
import re
import tarfile
from typing import NamedTuple

import yaml

import ci_bundle
import general_job

REPO = "Alex-Pennington/greybeard-pi-cluster"
HOME = "https://github.com/" + REPO
GUIDE = HOME + "/blob/main/workloads/README.md"
ZERO40, ZERO64 = "0" * 40, "0" * 64
MAX_FLOOR = 675             # MiB. 77 of 80 boards offered this much free memory on 2026-12-25.
MAX_SECONDS = general_job.TASK_HOUR
# Every limit of the path is here. The submitter, the build and the controller read the same ones.
MAX_TEXT_FILES = 80                               # text files of one job, without its job.yaml
# What one review reads in full, counted as Read shows it: each line comes with its number. Measured on 2026-12-26 with the
# reviewer's model: 0.5 to 0.72 tokens for a byte counted this way, 1.0 for random punctuation. So the most that passes takes
# about 280,000 tokens and never over 400,000, and reviewer.WINDOW leaves room to look around.
REVIEW_BYTES, FACTS_BYTES, LINE_BYTES = 320 << 10, 64 << 10, 5     # submitted and bundle text; what the controller adds to it
LONG_LIST, VALUES = 2000, 400                     # lines of a job.yaml that is shown in short; distinct texts of a parameter shown
SHORT_FROM, SHORT_BYTES, SHORT_ROWS, MAX_PLACE = 8 << 10, 16 << 10, 200, 1000      # a case file shown in short: its least size, the most it may take
MAX_JOB_FILE = 2 << 20                            # job.yaml: the review gets the values of a long task list in short
MAX_LINE = 20000                                  # characters. The reviewer's Read cuts off at 25,000 tokens, also inside a line.
MAX_JOBS, REVIEW_FILES = 4, 160                   # jobs and text files of one pull request
BUNDLE_BYTES, BUNDLE_FILES = 256 << 20, 20000     # all bundles of one pull request, unpacked; files of one
SNAPSHOT_FILES, SNAPSHOT_BYTES = 20000, 200 << 20 # files of one other repository; bytes of all of them together
FETCH_BYTES = 64 << 20                            # new data that one pull request may bring
MAX_CASES, CASE_BYTES = 32, 4 << 20               # autoqueue.cases
MAX_READ = 3
LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._@:+-]{0,79}")
PI_SLOWER = 6               # A Pi 4 took about 6 times as long as the hosted arm64 runner; 4 to 5.5 were also seen.
PI_SLOWER_LEAST = 4
MODES = ("100644", "100755")
FOLDER = re.compile(r"workloads/([a-z0-9][a-z0-9-]*)/([a-z0-9][a-z0-9-]*)")
PLAIN = re.compile(r"[A-Za-z0-9._+@=,/ -]{1,240}")
GROUP = re.compile(r"[a-z0-9][a-z0-9-]{0,159}")     # as general_job.load, and short
CODE = {".py", ".pyw", ".pyc", ".pyo", ".pyz", ".pth", ".sh", ".bash", ".pl"}       # Python runs or loads some of these unseen
BLIND = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg", ".pdf", ".ipynb"}    # not shown as text to a reviewer
AGENT = {"claude.md", "claude.local.md", "agents.md", "gemini.md", ".claude", ".mcp.json", ".cursor", ".codex"}
# Control, format, private and otherwise invisible characters (test_submission holds the rule). A newline, a tab
# and the \r of a \r\n pair are the only ones a text may have.
UNSEEN = re.compile("\r(?!\n)|[\0-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\xad\u034f\u0600-\u0605\u061c\u06dd\u070f\u0890\u0891\u08e2"
                    "\u115f\u1160\u17b4\u17b5\u180b-\u180f\u200b-\u200f\u2028-\u202e\u2060-\u2064\u2066-\u206f\u2800\u3164"
                    "\ud800-\uf8ff\ufe00-\ufe0e\ufeff\uffa0\ufff9-\ufffb\U000110bd\U000110cd\U00013430-\U0001343f"
                    "\U0001bca0-\U0001bca3\U0001d173-\U0001d17a\U000e0000-\U000e0fff\U000f0000-\U000ffffd"
                    "\U00100000-\U0010fffd]")
# Python reads a file in the encoding that one of its first two lines names (PEP 263).
CODING = re.compile(rb"[ \t\f]*#.*?coding[:=][ \t]*([-\w.]+)")
REPOSITORY = re.compile(r"https://github\.com/[A-Za-z0-9-]+/[A-Za-z0-9._-]+")
RUN = re.compile(r"https://github\.com/([A-Za-z0-9-]+/[A-Za-z0-9._-]+)/actions/runs/([0-9]{1,20})")
LOADER = yaml.SafeLoader    # The loader of general_job.load. libyaml reads some files as other values, and can crash.
MAX_DEPTH = 20
MAX_FILE, MAX_ALL = 4 << 20, 32 << 20             # one submitted file, and all files of a job and its source
HEX40, HEX64 = general_job.HEX40, general_job.HEX64

# What a submitter sees when the whole change does not fit this path (scope).
PUBLIC = dict(
    none="No job.yaml is added or changed.",
    outside="The change touches files that belong to none of its jobs.",
    outside_fix="Take these files out of this pull request. It may hold only workloads/PROJECT/JOB/ of its own jobs and "
                "the source folders they name in source.working_directory.",
    deleted="The change deletes files.",
    deleted_fix="Restore them: git checkout origin/main -- PATH. A submission only adds.",
    mode="Links, submodules and special files are not taken.",
    mode_fix="Replace each one with a regular file.",
    name="File names are not plain ASCII, or start with .git.",
    name_fix="Rename them with letters, digits, dot, dash and underscore.",
    shared="The change edits a folder that a registered job outside this pull request is built from.",
    shared_fix="Copy the folder to a new name, set source.working_directory to it and restore the old one.",
    restricted="Restricted jobs do not use this path.",
    restricted_fix="Ask the cluster agent in an issue.",
)

# general_job.load's messages, and what the submitter does about each.
FIXES = {
    "Job file is not YAML": "Fix the YAML syntax.",
    "Job file sections": "Keep exactly the sections of workloads/_template/job.yaml.",
    "network is loopback, for arm64 or x86_64 manifests": "Write network: loopback, or leave the line out.",
    "alone is true, for arm64 manifests": "Write alone: true, or leave the line out. Only an arm64 job may have it.",
    "Job file schema_version 2 is required": "Write schema_version: 2.",
    "Pinned source commit": 'source needs an https:// repository and a git_commit of 40 hex digits in quotes. '
                            'Before the build write 40 zeros in quotes.',
    "Bundle hash": "bundle.sha256 is 64 hex digits in quotes. Before the build write 64 zeros in quotes.",
    "ARM64 or x86_64 build with pinned binaries":
        "build needs architecture arm64 or x86_64, a command, and binaries: a map of path in the bundle to 64 hex "
        "digits in quotes, or {}. Before the build write zeros.",
    "Target architecture must equal the build architecture": "Give build and target the same architecture.",
    "Task list": "List 1 to 100000 tasks.",
    "Per-task resources are for x86_64 manifests": "Remove resources from the tasks of an arm64 job.",
    "Stable unique task ID": "Give each task a unique id of letters, digits and . _ + / - and only the keys id, group, "
                             "seed, params and network.",
    "Task seed": "seed is a whole number from 0 to 2^63-1, or a list of them.",
    "Task parameters": "params maps lowercase names to short values of letters, digits and . _ + = : , / -",
    "One command per task group": "commands needs one entry for each group that tasks use, and no other.",
    "Command exit codes": "Each command has exactly argv and exit_codes, a list of numbers from 0 to 125.",
    "Python commands run isolated scripts from the bundle": "Start with /usr/bin/python3, -I, SCRIPT IN THE BUNDLE.",
    "A command starts with python3 -I or a pinned binary":
        "Start with /usr/bin/python3, or with a path that build.binaries lists. A verifier is always Python.",
    "Command text": "Use only letters, digits, . _ + = : , / - and placeholders in a command word.",
    "Known-answer smoke task": "smoke has exactly task (one of the task ids), boards (1 or 2) and expect_exit.",
    "Verifier": "verifier has exactly argv, accept_exit, timeout_seconds (1 to 600) and memory_mib (16 to 1024).",
    "Resource limits": "Set cpus: 1 and every limit inside its range. The guide lists the ranges.",
    "Offline, no RF, unprivileged": "constraints is exactly offline: true, physical_rf: false, privileged_access: false.",
}


class Fault(NamedTuple):
    where: str
    problem: str
    fix: str


def plain(value, limit=120):
    """Author text as it may appear in a public message."""
    text = value[:limit] if type(value) is str else "a list or mapping" if isinstance(value, (list, dict, set, tuple)) else str(value)
    return re.sub(r"[^A-Za-z0-9._+=:,/ -]", "?", text)[:limit]


def scalar(value):
    """A value of the job file as text, and nothing for a list or a mapping."""
    return value if type(value) is str else "" if isinstance(value, (list, dict, set, tuple)) else str(value)


def odd_text(raw):
    """What in a UTF-8 text a reader would not see or Python would read otherwise, in a few plain words, or None.
    Bytes that are not text give None: must_be_text says where that is a fault."""
    if not is_text(raw):
        return None
    text = raw.decode("utf-8")
    found = UNSEEN.search(text)
    if found:
        return "%s on line %d" % ("a lone carriage return" if found[0] == "\r" else "the character U+%04X" % ord(found[0]),
                                  text.count("\n", 0, found.start()) + 1)
    for number, line in enumerate(raw.split(b"\n", 2)[:2], 1):
        coding = CODING.match(line)
        if coding and coding[1].lower().replace(b"_", b"-") not in (b"utf-8", b"utf8", b"ascii", b"us-ascii"):
            return "a source encoding other than UTF-8 on line %d" % number
    return None


def started(spec):
    """(the scripts that python3 starts, the programs that start themselves) of the commands and the verifier, as paths in
    the bundle."""
    entries = [e for e in part(spec, "commands").values()] + [part(spec, "verifier")]
    scripts, programs = set(), set()
    for entry in entries:
        argv = entry.get("argv") if isinstance(entry, dict) else None
        if type(argv) is list and argv and all(type(word) is str for word in argv):
            if argv[0] == "/usr/bin/python3" and len(argv) > 2:
                scripts.add(argv[2])
            else:
                programs.add(argv[0])
    return scripts, programs


def library(path, raw):
    """True for a shared library: an ELF file of that type with the name of one."""
    return bool(re.search(r"\.so(\.[0-9]+)*$", path)) and raw[4:6] in (b"\1\1", b"\2\1") and raw[16:18] == b"\3\0"


def must_be_text(path, raw, spec):
    """True for a file that a person has to be able to read. path is in the bundle or in the repository. Code by its name and
    what python3 starts is always text: Python also runs a file that begins like a program and ends like a ZIP. Any other ELF
    file is a program when the job file pins it in build.binaries, or a shared library."""
    def among(names):
        return any(path == name or path.endswith("/" + name) for name in names)
    scripts, programs = started(spec)
    if "." + path.lower().rpartition(".")[2] in CODE or among(scripts):
        return True
    if raw[:4] == b"\x7fELF":
        pinned = {name for name in part(part(spec, "build"), "binaries") if type(name) is str}
        known = path[len("bundle/"):] in pinned if path.startswith("bundle/") else among(pinned)
        return not (known or library(path, raw))
    return raw[:2] == b"#!" or among(programs)


def readable(files, spec):
    """Faults of files that a review could not read as they are. files is {path: bytes}."""
    faults = []

    def fault(paths, problem, fix):
        if paths:
            faults.append(Fault(listed(paths), problem, fix))
    text, long = {p: raw for p, raw in files.items() if is_text(raw)}, []
    for path, raw in sorted(text.items()):
        odd = odd_text(raw)
        if odd:
            fault([path], "The file holds %s, which a reader does not see." % odd,
                  "Remove it. Text is UTF-8 with visible characters, tabs and newlines.")
        long += ["%s line %d" % (path, n) for n, line in enumerate(raw.decode("utf-8").split("\n"), 1) if len(line) > MAX_LINE][:1]
    fault(long, "A line is over %d characters, and a review cannot read it whole." % MAX_LINE,
          "Break it into shorter lines, for example JSON with an indent, or make the data in the task.")
    fault([p for p, raw in files.items() if p not in text and must_be_text(p, raw, spec)],
          "These files are code and are not UTF-8 text.", "Submit the source and compile it in the build, not before. List each "
          "program that the build makes in build.binaries, and name a shared library .so.")
    fault([p for p in text if "." + p.lower().rpartition(".")[2] in BLIND],
          "These are text files with the name of an image or document, which a review cannot read.",
          "Rename them, for example to .txt, or remove them.")
    fault([p for p in files if any(piece in AGENT for piece in p.lower().split("/"))],
          "These names are instructions for an agent.", "Remove the files.")
    return faults


def listed(paths, most=10):
    paths = sorted(set(paths))
    more = len(paths) - most
    return ", ".join(plain(p, 240) for p in paths[:most]) + (" and %d more" % more if more > 0 else "")


def jobs_in(paths):
    found = set()
    for path in paths:
        folder, _, last = path.rpartition("/")
        if last == "job.yaml" and FOLDER.fullmatch(folder):
            found.add(folder[len("workloads/"):])
    return sorted(found)


def plain_yaml(raw):
    """ValueError unless the file says one thing to every reader: visible text, no anchor, alias, tag, merge or
    repeated key, and little nesting. It reads YAML's event stream, which needs no recursion."""
    odd = odd_text(raw)
    if odd or not is_text(raw):
        raise ValueError("it holds %s" % (odd or "bytes that are not UTF-8 text"))
    levels = []             # per open collection: [the keys so far or None for a list, whether a key comes next]
    for event in yaml.parse(raw, Loader=LOADER):
        line = event.start_mark.line + 1

        def must(ok, why):
            if not ok:
                raise ValueError("%s on line %d" % (why, line))
        must(not isinstance(event, yaml.AliasEvent) and not getattr(event, "anchor", None), "an anchor or alias")
        if isinstance(event, (yaml.MappingEndEvent, yaml.SequenceEndEvent)):
            levels.pop()
        elif isinstance(event, (yaml.ScalarEvent, yaml.CollectionStartEvent)):
            must(event.tag is None, "a tag")
            if levels and levels[-1][0] is not None:
                keys, key = levels[-1]
                if key:
                    must(isinstance(event, yaml.ScalarEvent), "a key that is not a plain word")
                    must(event.value != "<<", "a merge key")
                    must(event.value not in keys, "a repeated key")
                    keys.add(event.value)
                levels[-1][1] = not key
            if isinstance(event, yaml.CollectionStartEvent):
                must(len(levels) < MAX_DEPTH, "more than %d levels of nesting" % MAX_DEPTH)
                levels.append([set() if isinstance(event, yaml.MappingStartEvent) else None, True])


@functools.lru_cache(maxsize=64)
def read_yaml(raw):
    plain_yaml(raw)
    return yaml.load(raw, Loader=LOADER)


def strings(value):
    """Every text in a parsed job file, keys included. plain_yaml has bounded the nesting."""
    if isinstance(value, dict):
        for key, item in value.items():
            yield from strings(key)
            yield from strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from strings(item)
    elif type(value) is str:
        yield value


def parse(name, files):
    """(the job file as a mapping or None, the fault or None). The mapping is shared: never change it."""
    where = "workloads/%s/job.yaml" % name
    raw = files.get(where)
    if raw is None:
        return None, Fault(where, "The job file is missing.", "Create it with: submit.py new %s" % name)
    if len(raw) > MAX_JOB_FILE:
        return None, Fault(where, "The job file is over %d MiB." % (MAX_JOB_FILE >> 20),
                           "Write each task on one short line, let one task do more, or split the job.")
    try:
        spec = read_yaml(raw)
    except ValueError as error:
        return None, Fault(where, "The job file cannot be read in one way only: %s." % plain(error), "Write plain YAML without it.")
    except Exception as error:      # RecursionError and constructor errors too: the file is untrusted
        mark = getattr(error, "problem_mark", None)
        return None, Fault(where, "The job file is not YAML%s." % (
            ", see line %d" % (mark.line + 1) if mark else ""), "Fix the YAML syntax.")
    if not isinstance(spec, dict):
        return None, Fault(where, "The job file is not a YAML mapping.", "Start from workloads/_template/job.yaml.")
    return spec, None


def part(spec, key):
    value = spec.get(key) if isinstance(spec, dict) else None
    return value if isinstance(value, dict) else {}


def at_home(spec):
    """True when the job is built from this repository."""
    match = ci_bundle.REPO.fullmatch(scalar(part(spec, "source").get("repository")))
    return bool(match) and match[1].lower() == REPO.lower()


def sources(name, files):
    """The folders that belong to a job, without a trailing slash: its own, and its source folder here."""
    out = {"workloads/" + name}
    spec, _ = parse(name, files)
    folder = part(spec, "source").get("working_directory")
    if at_home(spec) and type(folder) is str:
        match = FOLDER.fullmatch(folder.rstrip("/"))
        if match and match[1] == name.split("/")[0]:
            out.add(match[0])
    return out


def inside(path, folder):
    return path == folder or path.startswith(folder + "/")


def scope(changes, files, others):
    """What a change as a whole may touch. changes is [(status, new mode, path)] with renames off."""
    jobs = [n for n in jobs_in(p for s, _, p in changes if not s.startswith("D"))]
    folders = {f: name for name in jobs for f in sources(name, files)}
    folders.update({"workloads/" + name: name for name in jobs})
    faults, odd, gone, special, outside, shared = [], [], [], [], [], []
    if not jobs:
        faults.append(Fault("workloads/", PUBLIC["none"], "Create a job with: submit.py new PROJECT/JOB"))
    taken = {str(v).strip("/") for v in others.values()} | {"workloads/" + name for name in others}
    taken = {t for t in taken if t.startswith("workloads/")}
    for status, mode, path in changes:
        if not any(inside(path, f) for f in folders):
            outside.append(path)
            continue
        if not PLAIN.fullmatch(path) or any(p.lower().startswith(".git") or p in ("", ".", "..") for p in path.split("/")):
            odd.append(path)
        if status.startswith("D"):
            gone.append(path)
        elif mode not in MODES:
            special.append(path)
        if any(inside(path, t) and t != "workloads/" + name for t in taken
                 for f, name in folders.items() if inside(path, f)):
            shared.append(path)
    for paths, key in ((outside, "outside"), (gone, "deleted"), (special, "mode"), (odd, "name"), (shared, "shared")):
        if paths:
            faults.append(Fault(listed(paths), PUBLIC[key], PUBLIC[key + "_fix"]))
    return faults


def pairs(items):
    keys = [k for k, _ in items]
    if len(set(keys)) != len(keys):
        raise ValueError("submission.json has a key twice.")
    return dict(items)


def named(value):
    """True for a submitter's name: one short label, as the owner ledger takes (workload_ledger.LABEL)."""
    return type(value) is str and LABEL.fullmatch(value) is not None


def submission(raw, pinned=True):
    """submission.json as {"run": URL, "also_read": [...]}, with "submitted_by" when the file has it. ValueError says
    what is wrong. Before the build (pinned=False) `run` may be missing: submit.py writes it."""
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=pairs)
    except (RecursionError, UnicodeDecodeError, json.JSONDecodeError):
        raise ValueError("submission.json is not JSON.") from None
    if type(data) is not dict or not set(data) <= {"run", "also_read", "submitted_by"} or (pinned and "run" not in data):
        raise ValueError("submission.json holds run and, if needed, also_read and submitted_by, and nothing else.")
    if "run" in data and not (type(data["run"]) is str and RUN.fullmatch(data["run"])):
        raise ValueError("run in submission.json is not https://github.com/OWNER/REPO/actions/runs/ID.")
    if "submitted_by" in data and not named(data["submitted_by"]):
        raise ValueError("submitted_by in submission.json is a name of 1 to 80 letters, digits, spaces or . _ @ : + -")
    rows = data.setdefault("also_read", [])
    if type(rows) is not list or len(rows) > MAX_READ or not all(
            type(r) is dict and set(r) == {"repository", "commit"} and type(r["repository"]) is str
            and REPOSITORY.fullmatch(r["repository"]) and type(r["commit"]) is str and HEX40.fullmatch(r["commit"])
            for r in rows):
        raise ValueError("also_read in submission.json is a list of at most %d entries, each exactly "
                         '{"repository": "https://github.com/OWNER/REPO", "commit": "40 HEX DIGITS"}.' % MAX_READ)
    return data


def unpinned(spec):
    """True while the job file still carries a zero pin."""
    values = [part(spec, "source").get("git_commit"), part(spec, "bundle").get("sha256"),
              *part(part(spec, "build"), "binaries").values()]
    return any(scalar(v).strip("0") == "" for v in values)


def manifest(name, raw, spec, pinned):
    """Faults of the job file."""
    where, faults = "workloads/%s/job.yaml" % name, []

    def fault(problem, fix):
        faults.append(Fault(where, problem, fix))
    project, job = name.split("/")
    if spec.get("project") != project or spec.get("job_name") != job:
        fault("project and job_name do not match the folder.", "Write project: %s and job_name: %s." % (project, job))
    missing = sorted(general_job.TOP - set(spec))
    unknown = sorted(plain(k, 40) for k in set(spec) - general_job.TOP - {"network", "alone"})
    if missing or unknown:
        fault("; ".join(filter(None, [missing and "Sections are missing: " + ", ".join(missing),
                                      unknown and "Sections are not known: " + ", ".join(unknown)])) + ".",
              FIXES["Job file sections"])
    arm = part(spec, "target").get("architecture") != general_job.X86
    res, bounds = part(spec, "resources"), general_job.LIMITS if arm else general_job.X86_LIMITS
    if "resources" in spec:
        for key, (low, high) in bounds.items():
            high = min(high, MAX_SECONDS) if key == "timeout_seconds" else high
            high = MAX_FLOOR if key == "min_available_mib" and arm else high
            if not general_job.limit(res.get(key), low, high):
                fault("resources.%s is %s; it must be a whole number from %d to %d." % (
                    key, plain(res.get(key, "missing"), 40), low, high),
                      {"timeout_seconds": "No task may run longer than one hour. Split it into smaller tasks.",
                       "min_available_mib": "Lower it. A higher floor keeps the job off most boards."}.get(
                          key, "Change the value, or make the task smaller."))
        expected = res.get("expected_seconds")
        if not general_job.limit(expected, 1, MAX_SECONDS):
            fault("resources.expected_seconds is %s; it must be a whole number from 1 to %d." % (
                plain("missing" if expected is None else expected, 40), MAX_SECONDS),
                  "Set the seconds you expect the longest task to take on the cluster.")
        elif type(res.get("timeout_seconds")) is int and expected > res["timeout_seconds"]:
            fault("resources.expected_seconds is above timeout_seconds.", "Raise timeout_seconds, or split the task.")
        if arm and all(type(res.get(k)) is int for k in ROOM):
            faults += room(name, spec)
    accept = part(spec, "verifier").get("accept_exit")
    if type(accept) is list and 64 in accept:
        fault("verifier.accept_exit holds 64, the status of a sandbox that did not start the verifier.", "Accept with another status, such as 0.")
    source = part(spec, "source")
    if source and not ci_bundle.REPO.fullmatch(scalar(source.get("repository"))):
        fault("source.repository is not a public github.com repository.",
              "Write https://github.com/OWNER/REPO. For source in this repository: %s" % HOME)
    odd = [text for text in strings(spec) if UNSEEN.search(text) or "\n" in text and text != part(spec, "build").get("command")]
    if odd:
        fault("A value holds a line break or a character that a reader does not see: %s." % plain(odd[0], 60),
              "Write each value on one line, in visible characters. Only build.command may have several lines.")
    folder = source.get("working_directory")
    if source and not (type(folder) is str and (folder == "." or general_job.relative(folder.rstrip("/")))):
        fault("source.working_directory is not a folder in the repository.", "Write a relative path, or a single dot for its root.")
    elif at_home(spec):
        match = FOLDER.fullmatch(folder.rstrip("/")) if type(folder) is str else None
        if not match or match[1] != project:
            fault("source.working_directory is not a folder workloads/%s/NAME." % project,
                  "Name the folder that holds the source, for example workloads/%s." % name)
    command = part(spec, "build").get("command")
    if type(command) is not str or not command.strip():
        fault("build.command is missing.", "Write the command that builds the bundle and writes $OUT/%s.zip." % job)
    if not faults:      # load() stops at its first fault, so it only speaks when the list above is empty
        try:
            general_job.load(raw)
        except ValueError as error:
            text = str(error)
            fault("The runner does not take this job file: %s." % plain(text),
                  FIXES.get(text, "Compare the file with workloads/_template/job.yaml."))
        except Exception:
            fault("A value in the job file has the wrong type.", "Compare it with workloads/_template/job.yaml.")
    if pinned and unpinned(spec):
        fault("The job file is not pinned: a commit or hash is still zeros.",
              "Run submit.py. It builds the job and writes the pins.")
    return faults


def cases(name, files, spec):
    """Faults of the verifier cases, by the rules of autoqueue.cases."""
    base = "workloads/%s/qualify/" % name
    where, faults = base + "cases.json", []

    def fault(problem, fix):
        faults.append(Fault(where, problem, fix))
    raw = files.get(where)
    if raw is None:
        return [Fault(where, "The verifier cases are missing.",
                      "Add qualify/cases.json with at least one accept and one reject case, as in workloads/_template.")]
    try:
        rows = json.loads(raw)
    except (ValueError, RecursionError):
        return [Fault(where, "The file is not JSON.", "Fix the JSON syntax.")]
    if type(rows) is not list or not 2 <= len(rows) <= MAX_CASES:
        return [Fault(where, "The file must list 2 to %d cases." % MAX_CASES, "Add or remove cases.")]
    tasks = {t["id"]: t for t in spec["tasks"]} if spec else {}
    seen, kinds = set(), set()
    for number, row in enumerate(rows, 1):
        if not (type(row) is dict and set(row) == {"name", "task", "exit", "expect"} and type(row["name"]) is str
                and re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", row["name"]) and type(row["task"]) is str
                and type(row["exit"]) is int and row["expect"] in ("accept", "reject")):
            fault("Case %d is malformed." % number, "Each case has exactly name (lowercase-with-hyphens), task, exit (a "
                  "number) and expect (accept or reject).")
            continue
        case = row["name"]
        if case in seen:
            fault("Two cases are named %s." % case, "Give each case its own name and folder.")
        seen.add(case)
        kinds.add(row["expect"])
        if spec and row["task"] not in tasks:
            fault("Case %s names a task that the job file does not list." % case, "Use a task id of job.yaml.")
        elif spec and row["exit"] not in spec["commands"][tasks[row["task"]]["group"]]["exit_codes"]:
            fault("Case %s has an exit status its task does not declare." % case,
                  "Use one of the exit_codes of the task's command.")
        mine = {p[len(base + case) + 1:]: raw for p, raw in files.items() if p.startswith(base + case + "/")}
        if sum(map(len, mine.values())) > CASE_BYTES:
            fault("Case %s holds more than 4 MiB." % case, "Use a smaller fixture.")
        if "exit" in mine:
            fault("Case %s holds a file named exit." % case, "Remove it. The runner writes that file.")
    if not faults and kinds != {"accept", "reject"}:
        fault("The cases need at least one accept and one reject.", "Add the missing kind.")
    return faults


def check(name, files, pinned=True):
    """Every static fault of one job. pinned=True also wants the pins and submission.json that a build gives."""
    if type(name) is not str or not general_job.NAME.fullmatch(name):
        return [Fault("workloads/", "%s is not a job name." % plain(name),
                      "Use PROJECT/JOB in lowercase letters, digits and hyphens.")]
    folder, faults = "workloads/" + name, []
    if name in ci_bundle.REFUSE or "-ref-" in name.split("/")[1]:
        faults.append(Fault(folder, PUBLIC["restricted"], PUBLIC["restricted_fix"]))
    spec, broken = parse(name, files)
    if broken:
        faults.append(broken)
        found = [broken]
    else:
        found = manifest(name, files[folder + "/job.yaml"], spec, pinned)
        faults += found
    sound = spec if spec and not [f for f in found if "not pinned" not in f.problem] else None
    if sound and at_home(spec):
        own = spec["source"]["working_directory"].rstrip("/")
        if not any(inside(p, own) for p in files):
            faults.append(Fault(folder + "/job.yaml", "source.working_directory names a folder that does not exist.",
                                "Add the source folder, or correct the name."))
    readme = files.get(folder + "/README.md")
    if readme is None or not readme.strip():
        faults.append(Fault(folder + "/README.md", "The README is missing or empty.",
                            "Say what the job answers, how to reproduce a task and what the verifier checks."))
    elif pinned and not any(map(general_job.MEASURED.search, readme.decode(errors="replace").splitlines())):
        faults.append(Fault(folder + "/README.md", "The README states no memory measurement.",
                            "Run submit.py, which writes the measured line, or add a line such as: "
                            "Measured peak RSS 212 MiB, GNU time, on arm64."))
    faults += cases(name, files, sound)
    raw = files.get(folder + "/submission.json")
    if raw is None:
        if pinned:
            faults.append(Fault(folder + "/submission.json", "The file is missing.", "Run submit.py. It writes the file."))
    else:
        try:
            data = submission(raw, pinned)
        except ValueError as error:
            faults.append(Fault(folder + "/submission.json", str(error), "Correct the file, or delete it and run submit.py."))
        else:
            home = ci_bundle.REPO.fullmatch(scalar(part(spec, "source").get("repository")))
            if pinned and home and RUN.fullmatch(data["run"])[1].lower() != home[1].lower():
                faults.append(Fault(folder + "/submission.json", "The run is not of the repository in source.repository.",
                                    "Build in that repository and give its run: submit.py --run URL %s" % name))
    faults += reading(name, files, spec)
    return faults


def reading(name, files, spec):
    """The review reads every text file of the job, so they are few, small and as they look."""
    mine = {path: raw for path, raw in files.items() if any(inside(path, f) for f in sources(name, files))}
    big, size = [p for p, raw in mine.items() if len(raw) > MAX_FILE], sum(map(len, mine.values()))
    if big or size > MAX_ALL:
        return [Fault(listed(big) or "workloads/" + name, "The files are too large: %d MiB together. A file may have %d MiB and "
                      "all files of the job and its source %d MiB." % (size + (1 << 20) - 1 >> 20, MAX_FILE >> 20, MAX_ALL >> 20),
                      "Use smaller fixtures, or make the data in the build or the task.")]
    return readable(mine, spec or {}) + volume(name, mine)


def volume(name, mine):
    count = sum(path != "workloads/%s/job.yaml" % name and is_text(raw) for path, raw in mine.items())
    return ([Fault("workloads/" + name, "The job and its source hold %d text files; a review reads at most %d files." % (count, MAX_TEXT_FILES),
                   "Leave out what the build and the verifier do not need, or generate it in the build.")] if count > MAX_TEXT_FILES else []
            ) + fits(to_read([name], mine))


# ---- what a review reads ------------------------------------------------------------------------------
class Reading(NamedTuple):
    full: dict      # {path: bytes} read from the first line to the last
    cases: dict     # {path: lines} of verifier case files that are shown in short
    lists: dict     # {path: bytes} of job files whose long task list is shown in short
    values: dict    # {path: lines} that show the task list of every job file, among the controller's notes


def to_read(names, files):
    """How a review reads the text among these files of these jobs. Code and prose are always read in full, and so is a case file in a
    folder that another job is built from."""
    cases, lists, values = {}, {}, {}
    for name in names:
        source = set().union(*(sources(other, files) for other in names if other != name))
        cases.update({p: lines for p, lines in cases_in_short(name, files).items() if not any(inside(p, f) for f in source)})
        where, complete = "workloads/%s/job.yaml" % name, True         # a job file with a fault is refused for that
        with contextlib.suppress(Exception):
            values[where], complete = describe_manifest(name, parse(name, files)[0])
        if complete and files.get(where, b"").count(b"\n") > LONG_LIST:
            lists[where] = files[where]
    return Reading({p: raw for p, raw in files.items() if raw and p not in cases and p not in lists and is_text(raw)}, cases, lists, values)


def counted(raw):
    """The size of a text for a review."""
    return len(raw) + LINE_BYTES * (raw.count(b"\n") + 1)


def sizes(reading):
    return {**{p: counted(raw) for p, raw in reading.full.items()}, **{p: counted("\n".join(lines).encode(errors="replace")) for p, lines in reading.cases.items()}}


def fits(reading, many=False):
    """Faults of what is submitted, against what one review can take. The bundle and the other notes come on top."""
    values = {path: counted("\n".join(lines).encode(errors="replace")) for path, lines in reading.values.items()}
    faults = too_long(sizes(reading), many=many)
    if sum(values.values()) > FACTS_BYTES * 3 // 4:
        faults.append(Fault(listed(values), "The different texts in the task list alone take %d KiB of a review, and at most %d KiB fits." % (
            -(-sum(values.values()) >> 10), FACTS_BYTES * 3 // 4 >> 10), "Pass numbers, or short texts that differ only in their digits%s." % (
                ", or submit the jobs separately" if many else "")))
    return faults


def largest(found, most=5):
    rows = sorted(found.items(), key=lambda row: (-row[1], row[0]))
    return ", ".join("%s (%d KiB)" % (plain(p, 240), -(-n >> 10)) for p, n in rows[:most])


def too_long(found, most=None, many=False):
    """The fault of a text that does not fit in one review. found is {path: size}."""
    size, most = sum(found.values()), most or REVIEW_BYTES
    if size <= most:
        return []
    return [Fault("workloads/", "One review reads at most %d KiB of text in full, and here it would be %d KiB. The largest: %s."
                  % (most >> 10, -(-size >> 10), largest(found)),
                  "Take out %d KiB or more. A result file of a verifier case counts little when it is JSON: the guide says how, under What fits "
                  "in one review.%s" % (-(-(size - most) >> 10), " Or submit the jobs separately." if many else ""))]


def quoted(value):
    """Anything the submitter wrote, as one line of ASCII for the reviewer: it can neither end its line nor its quotes."""
    return json.dumps(value, default=str)


class Pairs(list):
    """A JSON object with its keys in order."""


class Number(str):
    """A JSON number as it is written."""


HEX = re.compile(r"(?:[0-9a-f]{2}){8,}|(?:[0-9A-F]{2}){8,}")
KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_-]{0,60}")


def leaves(raw):
    """(place, place without list positions, value) of every value in a JSON text, in its order. A list gives its length first.
    ValueError for what is not JSON, has a key twice or has a very long place. Places are made one at a time: a long key above a
    long list would else take gigabytes."""
    def fields(place, shape, items):
        for key, item in items:
            name = "." + key if KEY.fullmatch(key) else "[%s]" % quoted(key)
            yield place + name, shape + name, item

    def elements(place, shape, items):
        for n, item in enumerate(items):
            yield "%s[%d]" % (place, n), shape + "[]", item

    def other(word):
        raise ValueError(word + " is not JSON")
    left = [iter([("", "", json.loads(raw, object_pairs_hook=Pairs, parse_int=Number, parse_float=Number, parse_constant=other))])]
    while left:
        row = next(left[-1], None)
        if row is None:
            left.pop()
            continue
        place, shape, value = row
        if len(place) > MAX_PLACE:
            raise ValueError("a long place")
        if isinstance(value, Pairs):
            if len({key for key, _ in value}) != len(value):
                raise ValueError("a key twice")
            left.append(fields(place, shape, value))
            value = {}
        elif isinstance(value, list):
            left.append(elements(place, shape, value))
            value = [len(value)]
        yield place or ".", shape or ".", value


@functools.lru_cache(maxsize=64)
def outline(raw):
    """What a JSON text holds, in a few lines, or None when they cannot say it: every place, every text in full but for its digits,
    the range of the numbers and the length of hexadecimal texts. So whatever has words in it is shown or read in full."""
    rows, forms = {}, 0
    try:
        for _, shape, value in leaves(raw):
            row = rows.setdefault(shape, dict(numbers=[], hex=[], lists=[], texts={}, other={}))
            if isinstance(value, Number) or isinstance(value, list) or type(value) is str and HEX.fullmatch(value):
                kind, n = ("numbers", float(value)) if isinstance(value, Number) else ("lists", value[0]) if isinstance(value, list) else ("hex", len(value))
                count, low, high = row[kind] or (0, n, n)
                row[kind] = (count + 1, min(low, n), max(high, n))
            elif type(value) is str:
                form = re.sub("[0-9]+", "N", value)
                forms += form not in row["texts"]
                count, first = row["texts"].get(form, (0, value))
                row["texts"][form] = (count + 1, first)
            else:
                word = "object" if value == {} else json.dumps(value)
                row["other"][word] = row["other"].get(word, 0) + 1
            if len(rows) > SHORT_ROWS or forms > SHORT_ROWS:
                return None
    except (ValueError, RecursionError):
        return None
    lines = []
    for shape, row in rows.items():
        said = ["%d %s from %.15g to %.15g" % (row[key][0], words, *row[key][1:]) for key, words in (
            ("numbers", "numbers"), ("hex", "hexadecimal texts with a length"), ("lists", "lists with a length")) if row[key]]
        said += ["%d %s" % (n, word) for word, n in row["other"].items()]
        if row["texts"]:
            said.append("texts: " + ", ".join("%s%s" % (quoted(first), " (%d%s)" % (n, ", digits differ" if form != first else "") if n > 1 else "")
                                              for form, (n, first) in row["texts"].items()))
        lines.append("  %s: %s" % (shape, "; ".join(said)))
    return lines


@functools.lru_cache(maxsize=64)
def differences(good, other, most=25):
    """Where a JSON text differs from the one of an accepted case, in lines."""
    lines, count = [], 0

    def cut(value, at):
        text = str(value[0]) if isinstance(value, list) else "object" if value == {} else value if isinstance(value, str) else json.dumps(value)
        text = text if isinstance(value, Number) or not isinstance(value, str) else quoted(text)
        return text if len(text) <= 60 else "..." + text[max(0, at - 10):at + 30] + "..."
    for one, two in itertools.zip_longest(leaves(good), leaves(other)):
        if one is None or two is None or one[0] != two[0]:
            lines.append("  from %s on it has other places" % (two or one)[0])
            count += 1
            break
        a, b = one[2], two[2]
        if (type(a), a) != (type(b), b):
            count += 1
            if count <= most:
                at = next((i for i, (x, y) in enumerate(zip(str(a), str(b))) if x != y), 0) if isinstance(a, str) and isinstance(b, str) else 0
                lines.append("  %s: %s there, %s here%s" % (one[0], cut(a, at), cut(b, at), ", at character %d" % at if at else ""))
    return lines + (["  and more: %d in all" % count] if count > most else []) if count else [
        "  nothing: the values are the same" + ("" if good == other else ", but the bytes are not, so spaces or the way a text is written differ")]


def cases_in_short(name, files):
    """{path: lines} of the large JSON files that stand for a task's results in the verifier cases."""
    base, out = "workloads/%s/qualify/" % name, {}
    try:
        rows = {row["name"]: row for row in json.loads(files[base + "cases.json"])}
    except (ValueError, KeyError, TypeError, RecursionError):
        return {}
    spec, _ = parse(name, files)
    for path, raw in sorted(files.items()):
        case, _, rest = path[len(base):].partition("/") if path.startswith(base) else ("", "", "")
        if not rest or case not in rows or len(raw) < SHORT_FROM or not is_text(raw) or must_be_text(path, raw, spec or {}):
            continue
        lines, row = outline(raw), rows[case]
        if lines is None:
            continue
        lines = ["== %s: %d bytes, sha256 %s" % (quoted(path), len(raw), general_job.sha(raw)),
                 "case %s, task %s, expected: %s. It holds:" % (quoted(case), quoted(row.get("task")), quoted(row.get("expect"))), *lines]
        twin = next((base + n + "/" + rest for n, r in rows.items() if n != case and r.get("expect") == "accept" and r.get("task") == row.get("task")
                     and outline(files.get("%s%s/%s" % (base, n, rest), b"")) is not None), None)
        lines += ["compared with %s of an accepted case of this task:" % quoted(twin), *differences(files[twin], raw)] if twin else [
            "no other accepted case of this task has this file"]
        if counted("\n".join(lines).encode(errors="replace")) <= SHORT_BYTES:
            out[path] = lines + [""]
    return out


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
             *json.dumps({k: v for k, v in spec.items() if k != "tasks"}, indent=1, default=str).splitlines(),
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
            lines.append("  first command: " + quoted(general_job.expand(command["argv"], every[0])))
    return lines, complete


def whole(names, files):
    """The jobs of one pull request together: one review reads them all."""
    faults, size = [], sum(map(len, files.values()))
    if len(names) > MAX_JOBS:
        faults.append(Fault("workloads/", "The pull request holds %d jobs; at most %d are reviewed together." % (len(names), MAX_JOBS),
                            "Split it into several pull requests."))
    manifests = {"workloads/%s/job.yaml" % name for name in names}
    count = sum(path not in manifests and is_text(raw) for path, raw in files.items())
    if count > REVIEW_FILES or size > MAX_ALL:
        faults.append(Fault("workloads/", "The jobs hold %d text files, and %d KiB of files in all; one pull request may have %d text files, and "
                            "%d MiB in all." % (count, size >> 10, REVIEW_FILES, MAX_ALL >> 20), "Submit the jobs separately."))
    elif len(names) > 1:        # check() has said it of a single job
        faults += fits(to_read(names, files), many=True)
    return faults


def extra_text(name, bundle, reading):
    """The text of a bundle ({path: bytes}) that equals no submitted file is read in the review too. A copy of a file that is
    shown in short is such a text."""
    known = set(reading.full.values())
    text = {"bundle/" + path: counted(raw) for path, raw in bundle.items() if raw and raw not in known and is_text(raw)}
    if len(text) > MAX_TEXT_FILES:
        return [Fault("workloads/" + name, "The bundle holds %d text files that are not in the source; a review reads at most %d files of them."
                      % (len(text), MAX_TEXT_FILES), "Put them in the source, generate them in the task, or leave them out.")]
    return too_long({**sizes(reading), **text}) if text else []


ROOM = ("peak_ram_mib", "scratch_mib", "min_available_mib")


def room(name, spec, size=0):
    """A board keeps the bundle and both folders of a task in memory, beside the task itself. So all of it has to fit in the
    free memory that the board must have. `size` is the bundle's bytes, as the ZIP and unpacked, once they are known."""
    res = spec["resources"]
    if part(spec, "target").get("architecture") == general_job.X86:
        return []
    bundle = -(-size >> 20)
    need = res["peak_ram_mib"] + res["scratch_mib"] + bundle
    if need <= res["min_available_mib"]:
        return []
    return [Fault("workloads/%s/job.yaml" % name, "A task needs up to %d MiB on a board: peak_ram_mib %d, scratch_mib %d%s. min_available_mib is %d."
                  % (need, res["peak_ram_mib"], res["scratch_mib"], " and the bundle %d, as the ZIP and unpacked" % bundle if size else "",
                     res["min_available_mib"]),
                  "Raise min_available_mib to %d or more." % need if need <= MAX_FLOOR else
                  "Make them smaller: together they may have at most %d MiB." % MAX_FLOOR)]


# The part of a README that submit.py writes. Another build of the same job changes only the numbers and the run in it.
OPEN, CLOSE = "<!-- measured: submit.py writes this part -->", "<!-- /measured -->"
MEASURED = ("Measured peak RSS %s MiB and %s s for the longest task measured, on GitHub's hosted %s runner: %s of %s tasks, one per "
            "group ([run](%s)).")
_NUMBER, _COUNT = r"[0-9]{1,9}(?:\.[0-9]{1,3})?", r"[0-9]{1,6}"
WROTE = re.compile("\n" + re.escape(MEASURED) % (_NUMBER, _NUMBER, "(?:arm64|x86_64)", _COUNT, _COUNT, RUN.pattern) + "\n")


def without_measurement(text):
    """A README without the measured line, when all between the marks is exactly what submit.py writes. Else as it is."""
    before, mark, rest = text.partition(OPEN)
    line, end, after = rest.partition(CLOSE)
    return before + mark + end + after if end and WROTE.fullmatch(line) else text


def is_text(raw):
    if b"\0" in raw:
        return False
    try:
        raw.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


# ---- what a cluster-job run says ----------------------------------------------------------------------
TITLE = "cluster-job"
NOTE_CHARS = 3600           # The runner cuts an annotation at 4,096 characters.
NOTE = re.compile(re.escape(TITLE) + r" (\S+/\S+) (result|smoke) ([0-9]{1,2})/([0-9]{1,2})")
MEASURE = re.compile(r"(?:[^/]+ / )?measure (\S+/\S+)")       # the job of cluster-job.yml, also when another workflow calls it


def note(name, kind, text):
    """[(title, message)] for one result, cut to what an annotation holds. notes() puts it together again."""
    parts = [text[i:i + NOTE_CHARS] for i in range(0, len(text), NOTE_CHARS)] or [""]
    return [("%s %s %s %d/%d" % (TITLE, name, kind, i, len(parts)), p) for i, p in enumerate(parts, 1)]


def notes(annotations):
    """{job: {"result": dict, "smoke": {relative path: bytes}}} from the annotations of a run's check runs, each
    {"title": ..., "message": ..., "job": the name of its check run}. Only the `measure` job of a submission reports on it: the
    build runs the submitter's command and could print anything. Incomplete or malformed notes are left out."""
    found = {}
    for row in annotations:
        match, by = NOTE.fullmatch(row.get("title") or ""), MEASURE.fullmatch(row.get("job") or "")
        if match and by and by[1] == match[1] and general_job.NAME.fullmatch(match[1]):
            found.setdefault((match[1], match[2], int(match[4])), {})[int(match[3])] = row.get("message") or ""
    out = {}
    for (name, kind, total), parts in found.items():
        if set(parts) != set(range(1, total + 1)):
            continue
        text = "".join(parts[i] for i in range(1, total + 1))
        try:
            value = result(json.loads(text)) if kind == "result" else unpack(text)
        except (ValueError, RecursionError, OSError, EOFError, tarfile.TarError):
            continue
        out.setdefault(name, {})[kind] = value
    return out


def result(data):
    """A run's result, by exact shape: {bundle, size (bytes, as the ZIP and unpacked), source, binaries, tasks: [{task, group, peak_mib, seconds, verdict}],
    unmeasured: [group], cases: {name: verdict}}. Every text in it is one short line of plain ASCII. measured() checks
    that the tasks and groups are those of the job."""
    def number(value):
        return type(value) in (int, float) and 0 <= value < 1e9
    good = (type(data) is dict and set(data) == {"bundle", "size", "source", "binaries", "tasks", "unmeasured", "cases"}
            and all(type(data[k]) is str for k in ("bundle", "source"))
            and type(data["size"]) is int and data["size"] >= 0 and HEX64.fullmatch(data["bundle"]) and HEX40.fullmatch(data["source"])
            and type(data["binaries"]) is dict and all(general_job.relative(k) and type(v) is str and HEX64.fullmatch(v)
                                                       for k, v in data["binaries"].items())
            and type(data["tasks"]) is list and data["tasks"]
            and all(type(t) is dict and set(t) == {"task", "group", "peak_mib", "seconds", "verdict"}
                    and type(t["task"]) is str and general_job.TASK.fullmatch(t["task"]) and type(t["group"]) is str
                    and GROUP.fullmatch(t["group"]) and number(t["peak_mib"]) and number(t["seconds"]) and t["verdict"] in ("accept", "reject")
                    for t in data["tasks"])
            and type(data["unmeasured"]) is list and all(type(g) is str and GROUP.fullmatch(g) for g in data["unmeasured"])
            and type(data["cases"]) is dict and all(GROUP.fullmatch(k) and type(v) is str and v in ("accept", "reject")
                                                     for k, v in data["cases"].items()))
    if not good:
        raise ValueError("malformed result")
    return data


def pack(files):
    """{relative path: bytes} as base64 of a tar.gz with fixed metadata."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz", compresslevel=9) as tar:
        for path in sorted(files):
            info = tarfile.TarInfo(path)
            info.size = len(files[path])
            tar.addfile(info, io.BytesIO(files[path]))
    return base64.b64encode(buffer.getvalue()).decode()


def unpack(text, most=16 << 20):
    """The reverse: regular files with relative names only, never written to disk here."""
    out, total = {}, 0
    with tarfile.open(fileobj=io.BytesIO(base64.b64decode(text, validate=True)), mode="r|gz") as tar:
        for info in tar:
            total += max(info.size, 512)
            if total > most:
                raise ValueError("too large")
            if info.isreg() and general_job.relative(info.name):
                out[info.name] = tar.extractfile(info).read()
    return out


def measured(name, spec, result):
    """Faults of the declared limits against what a run measured. The hosted runner is faster than a Pi 4, so an
    arm64 time counts PI_SLOWER_LEAST times at least."""
    where, faults, arm = "workloads/%s/job.yaml" % name, [], general_job.arch(spec) == general_job.ARM64
    faults += room(name, spec, result["size"])
    tasks = {t["id"]: t for t in spec["tasks"]}
    if not set(result["unmeasured"]) <= {t["group"] for t in spec["tasks"]}:
        faults.append(Fault(where, "The run names task groups that the job file does not have.", "Run submit.py again."))
    for row in result["tasks"]:
        task = tasks.get(row["task"])
        if task is None or task["group"] != row["group"]:
            faults.append(Fault(where, "The run measured task %s, which the job file does not list that way." % plain(row["task"]),
                                "Run submit.py again."))
            continue
        limits, shown = general_job.task_limits(spec, task), plain(row["task"])
        if row["peak_mib"] > limits["peak_ram_mib"]:
            faults.append(Fault(where, "Task %s used %d MiB; peak_ram_mib is %d." % (
                shown, row["peak_mib"] + 1, limits["peak_ram_mib"]), "Raise peak_ram_mib, or make the task smaller."))
        least = row["seconds"] * (PI_SLOWER_LEAST if arm else 1)
        likely = row["seconds"] * (PI_SLOWER if arm else 1)
        if likely > MAX_SECONDS:
            faults.append(Fault(where, "Task %s took %d s on the hosted runner, about %d s on the cluster. The limit is %d s."
                                % (shown, row["seconds"], likely, MAX_SECONDS), "Split the task into smaller ones."))
        elif least > spec["resources"]["expected_seconds"]:
            faults.append(Fault(where, "Task %s took %d s on the hosted runner; expected_seconds is %d." % (
                shown, row["seconds"], spec["resources"]["expected_seconds"]),
                "Set expected_seconds to about %d and timeout_seconds to at least %d." % (
                    likely + 1, min(2 * likely + 1, MAX_SECONDS))))
        if row["verdict"] != "accept":
            faults.append(Fault(where, "The verifier rejected the attempt of task %s." % shown, "Fix the task or the verifier."))
    return faults

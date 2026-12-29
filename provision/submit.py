"""Submit a job to the Greybeard cluster. One command, and running it again is always the right next step.

    python3 -B provision/submit.py new PROJECT/JOB       copy the working example to workloads/PROJECT/JOB
    python3 -B provision/submit.py --check PROJECT/JOB   say what is wrong; changes and sends nothing
    python3 -B provision/submit.py PROJECT/JOB [...]     submit, and follow it until it is queued or refused
    python3 -B provision/submit.py --rebuild PROJECT/JOB build it again and make a new commit, with nothing changed

It runs in a clone of the cluster repository, on a branch that is not main. It checks the job, commits the job's
own files, pushes, waits until GitHub has built and measured the job (cluster-job.yml), writes the pins and the
measurement, opens the pull request and shows what the cluster answers. It keeps no state that matters: what is
left to do follows from the branch, the runs and the pull request.

It uses gh when gh is logged in, else GH_TOKEN or GITHUB_TOKEN, else the public API without a login. Without a
login it cannot open the pull request; then it says which one call to make. It never prints a token.

Exit status: 0 done, 1 something to correct, 3 one step is yours, 4 nothing decided yet: run it again.
workloads/README.md is the guide.
"""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

try:
    import yaml
except ImportError:
    sys.exit("submit.py needs PyYAML: python3 -m pip install pyyaml")

import general_job
import submission
from submission import CLOSE, Fault, HOME, OPEN, REPO, ZERO40, ZERO64

ROOT = Path(__file__).resolve().parent.parent
OWNER = REPO.split("/")[0]
WORKFLOW = ".github/workflows/cluster-job.yml"
API = "https://api.github.com/"
BASE, MAIN = "main", "refs/remotes/origin/main"
NOTES = ".tmp/submit"               # ignored by git
START_SECONDS = 300                 # a run appears seconds after a push
DISPATCH_SECONDS = 90               # then the run is started by hand, when there is a login
SAY_SECONDS = 300
ALONE = 150                         # seconds between two looks without a login: 60 requests an hour, two for a look
STATE = re.compile(r"JOB: (RECEIVED|WAITING|REVIEWING|CHANGES NEEDED|OUTSIDE THIS PATH|REVIEW FAILED|APPROVED|QUEUED|"
                   r"REFUSED|RETRYING|ENDED)\b")
BAD = {"CHANGES NEEDED", "OUTSIDE THIS PATH", "REFUSED"}
GOOD = {"QUEUED", "ENDED"}


class Stop(Exception):
    """The end of this run: an exit status and what to say."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def say(text=""):
    print(text, flush=True)


# ---- git ----------------------------------------------------------------------------------------------
class Git:
    def __init__(self, root):
        self.root = root

    def __call__(self, *args, data=None, env=None, check=True):
        done = subprocess.run(["git", "-C", str(self.root), *args], input=data, capture_output=True,
                              env=dict(os.environ, GIT_TERMINAL_PROMPT="0", LC_ALL="C", **(env or {})))
        if check and done.returncode:
            raise Stop(1, "git %s failed:\n%s" % (args[0], hide(done.stderr.decode(errors="replace")).strip()[-1500:]))
        return done.stdout if check else done

    def line(self, *args):
        return self(*args).decode().strip()

    def ok(self, *args):
        return self(*args, check=False).returncode == 0

    def paths(self, *args, data=None):
        return [os.fsdecode(p) for p in self(*args, data=data).split(b"\0") if p]

    def files(self, tree, folders):
        """{path: bytes} of a commit or tree."""
        rows = [r.split("\t", 1) for r in self.paths("ls-tree", "-r", "-z", "--full-tree", tree, "--", *folders)]
        rows = [(meta.split(), path) for meta, path in rows]
        blobs = [(meta[2], path) for meta, path in rows if meta[1] == "blob"]
        raw, out, at = self("cat-file", "--batch", data="".join(b + "\n" for b, _ in blobs).encode()), {}, 0
        for _, path in blobs:
            end = raw.index(b"\n", at)
            size = int(raw[at:end].split()[2])
            out[path] = raw[end + 1:end + 1 + size]
            at = end + size + 2
        return out


def hide(text):
    """git repeats the remote URL, and some clones keep a login in it."""
    return re.sub(r"(https?://)[^/@\s]+@", r"\1", submission.ci_bundle.SECRET.sub("[redacted]", text))


def zero_paths(spec):
    """The places of the pins in a job file."""
    return [("source", "git_commit"), ("bundle", "sha256"), *(("build", "binaries", p) for p in spec["build"]["binaries"])]


def set_values(text, values):
    """The YAML text with some scalars replaced, everything else and every comment as it was."""
    root, edits = yaml.compose(text, Loader=yaml.SafeLoader), []
    for path, value in values.items():
        node = root
        for key in path:
            node = next(v for k, v in node.value if k.value == key)
        edits.append((node.start_mark.index, node.end_mark.index, json.dumps(value)))
    for start, end, value in sorted(edits, reverse=True):
        text = text[:start] + value + text[end:]
    return text


def without_pins(raw):
    """What a job file says apart from its pins, to see whether anything else changed."""
    spec = json.loads(json.dumps(submission.read_yaml(raw), default=str))
    spec["source"]["git_commit"] = spec["bundle"]["sha256"] = None
    spec["build"]["binaries"] = sorted(spec["build"]["binaries"])
    return spec


# ---- GitHub -------------------------------------------------------------------------------------------
class Missing(Exception):
    """GitHub answered 403 or 404 to something that needs a login or does not exist."""


class Hub:
    """GitHub's API through gh, a token or nobody's login."""

    def __init__(self, sleep=time.sleep):
        self.sleep, self.token = sleep, os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
        self.gh = bool(shutil.which("gh")) and subprocess.run(
            ["gh", "auth", "status", "--hostname", "github.com"], stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0
        self.login = self.gh or bool(self.token)
        self.how = "gh" if self.gh else "a token" if self.token else "no login"
        self.alone = not self.login                 # read without the login
        self.pause = 20 if self.login else ALONE

    def call(self, path, data=None, method=None):
        method = method or ("POST" if data is not None else "GET")
        for wait in (2, 5, 15, 45, 0):
            code, body, reset = (self.by_gh if self.gh and not (self.alone and method == "GET") else self.by_url)(path, data, method)
            if 200 <= code < 300:
                return json.loads(body) if body else None
            if code in (401, 403) and method == "GET" and not reset and not self.alone:
                self.by_itself(code)
                return self.call(path, method=method)
            if reset:
                rest = reset - time.time() + 5
                if rest > 3700 or method != "GET":
                    raise Stop(4, "GitHub's request limit is used up. Run the command again in an hour, or log in with gh.")
                say("GitHub's request limit is used up. Waiting %d minutes." % (rest // 60 + 1))
                self.sleep(max(rest, 1))
            elif code in (401, 403, 404, 422):
                raise Missing("HTTP %d" % code)
            elif not wait or method != "GET":
                raise Stop(4, "GitHub does not answer (%s). Run the command again." % (code or "no connection"))
            else:
                self.sleep(wait)
        raise Stop(4, "GitHub does not answer. Run the command again.")

    def by_itself(self, code):
        """This login may not read what everyone may: read without it. After a 401 it is good for nothing else either."""
        say("GitHub refuses this login (HTTP %d). Reading without it from here on, which is slower." % code)
        self.alone, self.pause = True, ALONE
        if code == 401:
            self.gh, self.token, self.login = False, None, False

    def by_gh(self, path, data, method):
        try:
            return self.run_gh(path, data, method)
        except (OSError, subprocess.TimeoutExpired):
            return 0, b"", None

    def run_gh(self, path, data, method):
        done = subprocess.run(["gh", "api", "--method", method, path, *(["--input", "-"] if data is not None else [])],
                              input=None if data is None else json.dumps(data).encode(), capture_output=True,
                              stdin=subprocess.DEVNULL if data is None else None, timeout=120)
        if done.returncode == 0:
            return 200, done.stdout, None
        text = done.stderr.decode(errors="replace")
        match = re.search(r"HTTP (\d{3})", text)
        limited = "rate limit" in text.lower()
        return int(match[1]) if match else 0, b"", time.time() + 600 if limited else None

    def by_url(self, path, data, method):
        headers = {"Accept": "application/vnd.github+json", "User-Agent": "submit.py", "X-GitHub-Api-Version": "2022-11-28"}
        if self.token and not (self.alone and method == "GET"):
            headers["Authorization"] = "Bearer " + self.token
        request = urllib.request.Request(API + path, method=method, headers=headers,
                                         data=None if data is None else json.dumps(data).encode())
        try:
            with urllib.request.urlopen(request, timeout=60) as answer:
                return answer.status, answer.read(), None
        except urllib.error.HTTPError as error:
            used_up = error.code in (403, 429) and error.headers.get("x-ratelimit-remaining") == "0"
            return error.code, b"", float(error.headers.get("x-ratelimit-reset") or time.time() + 600) if used_up else None
        except (OSError, ValueError):
            return 0, b"", None

    def all(self, path, key=None):
        """Every page of a list."""
        out, page = [], 1
        while True:
            rows = self.call("%s%sper_page=100&page=%d" % (path, "&" if "?" in path else "?", page))
            rows = rows[key] if key else rows
            out += rows
            if len(rows) < 100:
                return out
            page += 1


# ---- the submission -----------------------------------------------------------------------------------
class Submit:
    def __init__(self, names, root=ROOT, hub=None, run=None, clock=time.monotonic, limit=3 * 3600, rebuild=False,
                 by=None):
        self.names, self.root, self.git, self.hub, self.run = names, root, Git(root), hub, run
        self.clock, self.limit, self.branch, self.rebuild, self.by = clock, limit, None, rebuild, by

    # -- what is here
    def prepare(self):
        """The branch and GitHub's main."""
        for name in self.names:
            if not self.disk(name, "job.yaml").is_file() and not self.git.ok("cat-file", "-e", "HEAD:workloads/%s/job.yaml" % name):
                raise Stop(1, "There is no workloads/%s/job.yaml here. Check the name and the folder, or create the job with:\n  python3 -B "
                              "provision/submit.py new %s" % (name, name))
        if self.merging():
            raise Stop(1, "A merge is under way in this clone. Finish it (git commit) or drop it (git merge --abort), then run this command again.")
        branch = self.git("symbolic-ref", "--short", "-q", "HEAD", check=False).stdout.decode().strip()
        if branch in ("", "main"):
            raise Stop(1, "You are %s. Work on a branch of your own: git switch -c submit/%s" % (
                "on main" if branch else "on no branch", self.names[0].replace("/", "-")))
        self.branch = branch
        if self.git.line("rev-parse", "--is-shallow-repository") == "true":
            self.git("fetch", "-q", "--unshallow", "origin")
        self.git("fetch", "-q", "--no-tags", "origin", "+refs/heads/%s:%s" % (BASE, MAIN))
        if not self.git.ok("merge-base", MAIN, "HEAD"):
            raise Stop(1, "This branch shares no history with origin/main. Start from it: git switch -c NAME origin/main")

    def merging(self):
        return self.git.ok("rev-parse", "-q", "--verify", "MERGE_HEAD")

    def disk(self, name, *rest):
        return self.root.joinpath("workloads", name, *rest)

    def folders(self):
        """The folders of the named jobs, by the job files on disk."""
        out = set()
        for name in self.names:
            path = "workloads/%s/job.yaml" % name
            raw = self.root / path
            out |= submission.sources(name, {path: raw.read_bytes()} if raw.is_file() else {})
        return sorted(out)

    def tree(self):
        """HEAD with the jobs' folders as they are on disk, as a git tree. Your index and files stay as they are."""
        folders = self.folders()
        known = self.git.paths("ls-files", "-z", "--", *folders)
        new = self.git.paths("ls-files", "-z", "--others", "--exclude-standard", "--", *folders)
        old = self.git.paths("ls-tree", "-r", "-z", "--name-only", "--full-tree", "HEAD", "--", *folders)
        paths = {p for p in known + new if os.path.lexists(self.root / p)} | set(old)
        paths |= {p for p in ("workloads/%s/submission.json" % n for n in self.names) if (self.root / p).is_file()}
        with tempfile.TemporaryDirectory(dir=self.notes()) as tmp:
            env = dict(GIT_INDEX_FILE=str(Path(tmp) / "index"))
            self.git("read-tree", "HEAD", env=env)
            if paths:
                self.git("add", "-f", "--pathspec-from-file=-", "--pathspec-file-nul", env=dict(env, GIT_LITERAL_PATHSPECS="1"),
                         data=b"".join(os.fsencode(p) + b"\0" for p in sorted(paths)))
            return self.git("write-tree", env=env).decode().strip()

    def notes(self):
        path = self.root / NOTES
        path.mkdir(parents=True, exist_ok=True)
        return path

    def changes(self, tree):
        base = self.git.line("merge-base", MAIN, "HEAD")
        rows = self.git.paths("diff-tree", "-r", "--raw", "-z", "--no-renames", "--no-abbrev", base, tree)
        return [(meta.split()[4], meta.split()[1], path) for meta, path in zip(rows[0::2], rows[1::2])]

    def others(self):
        """{registered job outside this submission: its source folder}, from main."""
        registry = general_job.load_registry(self.git("show", MAIN + ":provision/registry.json"))
        files = self.git.files(MAIN, ["workloads/%s/job.yaml" % n for n in registry if n not in self.names])
        # Only a job built from this repository has a source folder here. Reading all the job files takes a while.
        files = {p: raw for p, raw in files.items() if REPO.split("/")[1].encode() in raw}
        out = {}
        for name in registry:
            if name not in self.names:
                spec, _ = submission.parse(name, files)
                out[name] = submission.part(spec, "source").get("working_directory") if submission.at_home(spec) else ""
        self.registered = {n for n in self.names if n in registry}
        self.tickets = {n for n in json.loads(self.git("show", MAIN + ":provision/tickets.json")) if n in self.names}
        return out

    def on_line(self, commit):
        """True when a commit branched from main itself. A commit of a branch that was merged later is in main too,
        but main never stood there, so the cluster could not tell what the branch changed."""
        bases = set(self.git.line("merge-base", "--all", MAIN, commit).split())
        return bases <= set(self.git.line("rev-list", "--first-parent", MAIN).split())

    def landed(self, tree):
        """True when this branch is in main and nothing here is new."""
        return self.git.ok("merge-base", "--is-ancestor", "HEAD", MAIN) and tree == self.git.line("rev-parse", "HEAD^{tree}")

    # -- checks
    def check(self, tree, pinned=False):
        files = self.git.files(tree, self.folders())
        changes = self.changes(tree)
        faults = submission.scope(changes, files, self.others())
        for name in sorted(self.tickets):
            faults.append(Fault("workloads/" + name, "%s was submitted before, and main has its ticket, so the name is closed." % name,
                                "Use a new name, such as %s-2: rename the folder and correct the names in job.yaml." % name))
        for name in sorted((self.registered - self.tickets) & self.unchanged(tree) if self.rebuild else ()):
            faults.append(Fault("workloads/" + name, "%s is already registered in main, so the name is closed." % name,
                                "Use a new name, such as %s-2, for a new job." % name))
        extra = [n for n in submission.jobs_in(p for s, _, p in changes if s != "D") if n not in self.names]
        gone = [n for n in extra if not self.disk(n, "job.yaml").exists()]
        if gone:        # renamed or removed here, and still in the last commit
            where = " ".join("workloads/" + n for n in gone)
            faults.append(Fault(", ".join(gone), "This job is gone from the folder here, and the branch still holds it.",
                                "Commit the removal: git commit -m 'Remove the old name' -- %s" % where))
        extra = [n for n in extra if n not in gone]
        if extra:
            faults.append(Fault(", ".join(extra), "This branch also changes jobs that you did not name.",
                                "Name every job of the branch, or give each its own branch."))
        for name in self.names:
            faults += submission.check(name, files, pinned)
        faults += submission.whole(self.names, files)
        lasts = [n.split("/")[1] for n in self.names]
        if len(set(lasts)) != len(lasts):
            faults.append(Fault(", ".join(self.names), "Two jobs have the same last name.", "Rename one, or use two branches."))
        complain(faults)
        return files

    def remarks(self, files):
        """What is worth knowing and stops nothing."""
        hidden = [p for p in self.git.paths("ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--",
                                            *self.folders())
                  if "__pycache__" not in p and not p.endswith("/submission.json")]
        if hidden:
            say("Note: .gitignore keeps these files out: %s. If the build needs one, rename it or run git add -f on it." %
                submission.listed(hidden))
        for name in sorted(self.registered):
            say("Note: %s is already registered. A name that was queued is closed: if this one was, use %s-2." %
                (name, name))

    def fresh(self, name, files, tree):
        """True when the pins fit what is on disk now, and the named run is the one that made them."""
        folder = "workloads/" + name
        raw, note = files[folder + "/job.yaml"], files.get(folder + "/submission.json")
        spec = submission.read_yaml(raw)
        try:
            found = submission.submission(note or b"")
        except ValueError:
            return False
        if submission.unpinned(spec) or (self.run and not submission.at_home(spec) and found["run"] != self.run):
            return False
        if submission.at_home(spec):
            since = spec["source"]["git_commit"]
            if not (self.git.ok("cat-file", "-e", since + "^{commit}") and self.git.ok("merge-base", "--is-ancestor", since, "HEAD")
                    and self.on_line(since)):
                return False
        else:
            since = self.git.line("log", "-1", "--format=%H", "HEAD", "--", folder + "/submission.json")
            if not since:
                return False
        mine = {folder + "/README.md", folder + "/submission.json"}
        for path in self.git.paths("diff-tree", "-r", "-z", "--name-only", since, tree, "--", *submission.sources(name, files)):
            if path == folder + "/job.yaml":
                old = self.git("show", "%s:%s" % (since, path), check=False)
                if old.returncode or without_pins(old.stdout) != without_pins(raw):
                    return False
            elif path not in mine:
                return False
        return not self.hub or self.made(name, spec, found["run"])

    def made(self, name, spec, url):
        """True when a run is of the pinned commit and measured the pinned bundle."""
        repo, number = submission.RUN.fullmatch(url).groups()
        try:
            run = self.hub.call("repos/%s/actions/runs/%s" % (repo, number))
            if run["head_sha"] != spec["source"]["git_commit"] or run["conclusion"] != "success":
                return False
            result = self.results(repo, run).get(name, {}).get("result")
        except Missing:
            return False
        return bool(result) and (result["bundle"], result["source"]) == (spec["bundle"]["sha256"], spec["source"]["git_commit"])

    # -- changes to the branch
    def commit(self, message):
        """Commit the jobs' own files, each by its path. Anything else you have changed or staged stays yours."""
        tree = self.tree()
        paths = self.git.paths("diff-tree", "-r", "-z", "--name-only", "HEAD", tree)
        if not paths:
            return False
        data, literal = b"".join(os.fsencode(p) + b"\0" for p in paths), dict(GIT_LITERAL_PATHSPECS="1")
        known = set(self.git.paths("ls-files", "-z"))
        here = [p for p in paths if p in known or os.path.lexists(self.root / p)]       # git add knows no path that git rm took
        if here:
            self.git("add", "-f", "--pathspec-from-file=-", "--pathspec-file-nul", data=b"".join(os.fsencode(p) + b"\0" for p in here),
                     env=literal)
        self.git("commit", "-q", "-m", message, "--pathspec-from-file=-", "--pathspec-file-nul", data=data, env=literal)
        return True

    def reopen(self):
        """--rebuild of a job that is in main, unchanged here and never registered: take its pins out, so that this branch
        changes its job file. Returns the job files as they were."""
        tree, was = self.tree(), {}
        same = self.unchanged(tree)
        if same:
            self.others()
            files = self.git.files(tree, self.folders())
            for name in same - self.registered - self.tickets:      # check() refuses those, and a job with a fault
                if not submission.check(name, files, pinned=False):
                    path = self.disk(name, "job.yaml")
                    was[path] = path.read_bytes()
                    self.unpin([name])
        return was

    def unchanged(self, tree):
        """The named jobs whose job file is as in main."""
        changed = {path for _, _, path in self.changes(tree)}
        return {n for n in self.names if "workloads/%s/job.yaml" % n not in changed}

    def merge_main(self):
        if self.git.ok("merge-base", "--is-ancestor", MAIN, "HEAD"):
            return
        done = self.git("merge", "-q", "--no-edit", MAIN, check=False)
        if done.returncode:
            text = hide((done.stdout + done.stderr).decode(errors="replace")).strip()[-800:]
            if self.merging():      # prepare() made sure that no other merge was under way
                self.git("merge", "--abort", check=False)
            raise Stop(1, "origin/main does not merge into this branch by itself:\n%s\nMerge it by hand (git merge "
                          "origin/main), commit, and run this command again." % text)
        say("Merged origin/main into the branch.")

    def push(self):
        done = self.git("push", "-q", "origin", "HEAD:refs/heads/" + self.branch, check=False)
        if done.returncode:
            raise Stop(1, "git push was refused:\n%s\nIf the branch on GitHub is ahead, run git pull --no-rebase origin %s. If "
                          "this session may push only to its own branch, switch to that branch. Then run this command again."
                       % (hide(done.stderr.decode(errors="replace")).strip()[-800:], self.branch))

    # -- the build
    def runs(self, commit):
        rows = self.hub.call("repos/%s/actions/runs?head_sha=%s&per_page=100" % (REPO, commit))["workflow_runs"]
        rows = [r for r in rows if (r.get("path") or "").split("@")[0] == WORKFLOW and r["head_sha"] == commit]
        return max(rows, key=lambda r: r["id"], default=None)

    def reported(self, run, write=False):
        """Whether the failure of this run was already shown, so that running again means building again."""
        file, mark = self.notes() / "reported", "%s/%s" % (run["id"], run.get("run_attempt", 1))
        known = file.read_text().split() if file.is_file() else []
        if write and mark not in known:
            file.write_text("\n".join(known[-50:] + [mark]) + "\n")
        return mark in known

    def build(self, names, files, tree):
        """Build and measure on GitHub. Returns {name: (commit, run URL, result)}."""
        head = self.git.line("rev-parse", "HEAD")
        waiting = all(submission.unpinned(submission.read_yaml(files["workloads/%s/job.yaml" % n])) for n in names)
        run = self.runs(head) if waiting and tree == self.git.line("rev-parse", "HEAD^{tree}") and self.on_line(head) else None
        if self.rebuild:
            run = None
        again = waiting and (self.rebuild or run and self.reported(run))      # the same files once more: only a new commit starts a run
        if again:
            run = None
        if not run:
            self.unpin(names)
            if not self.commit("%s: submit for the build" % ", ".join(names)) and again:
                self.git("commit", "-q", "--allow-empty", "-m", "%s: build again" % ", ".join(names))
            self.merge_main()
            self.push()
            head = self.git.line("rev-parse", "HEAD")
            say("Pushed %s to %s. GitHub builds and measures %s." % (head[:12], self.branch, ", ".join(names)))
        run = self.wait_run(head)
        found = self.results(REPO, run)
        self.keep_smoke(found)
        if run["conclusion"] != "success":
            self.reported(run, write=True)
            raise Stop(1, "The build or the measurement failed: %s\n%s\nCorrect it and run this command again. Run it again "
                          "without a change to build once more." % (run["html_url"], self.why(REPO, run)))
        out = {}
        for name in names:
            result = found.get(name, {}).get("result")
            if not result or result["source"] != head:
                self.reported(run, write=True)
                raise Stop(1, "The run %s says nothing about %s. Run this command again to build once more." % (run["html_url"], name))
            out[name] = (head, run["html_url"], result)
        return out

    def unpin(self, names):
        for name in names:
            path = self.disk(name, "job.yaml")
            text = path.read_text()
            spec = yaml.safe_load(text)
            path.write_text(set_values(text, {p: ZERO40 if p[-1] == "git_commit" and len(p) == 2 else ZERO64 for p in zero_paths(spec)}))

    def wait_run(self, commit):
        start, shown, told, run, asked = self.clock(), None, self.clock(), None, False
        while True:
            run = self.runs(commit) or run      # GitHub's list leaves a run out now and then
            state = run and ("%s %s" % (run["status"], run["conclusion"] or "")).strip()
            if state != shown or self.clock() - told > SAY_SECONDS:
                say("  %s%s" % (state or "waiting for the run to start", " " + run["html_url"] if run else ""))
                shown, told = state, self.clock()
            if run and run["status"] == "completed":
                return run
            if not run and not asked and self.hub.login and self.clock() - start > DISPATCH_SECONDS:
                asked = True
                self.dispatch()
            if not run and self.clock() - start > START_SECONDS:
                raise Stop(4, "No cluster-job run started for commit %s. Check that origin is %s and that GitHub Actions is up "
                              "(https://www.githubstatus.com), then run this command again." % (commit[:12], HOME))
            if self.clock() - start > self.limit:
                raise Stop(4, "The run is still going: %s. Run this command again to go on." % run["html_url"])
            self.hub.sleep(self.hub.pause)

    def dispatch(self):
        """Start the run by hand: GitHub can leave out the run of a push."""
        try:
            self.hub.call("repos/%s/actions/workflows/%s/dispatches" % (REPO, WORKFLOW.rsplit("/", 1)[1]), dict(ref=self.branch))
            say("  no run came with the push, so this command started one")
        except Missing as error:
            say("  no run came with the push, and this login cannot start one (%s)" % error)

    def annotations(self, repo, run):
        out = []
        for job in self.hub.all("repos/%s/actions/runs/%s/jobs" % (repo, run["id"]), "jobs"):
            if job["conclusion"] not in ("skipped", None):
                for row in self.hub.all("repos/%s/check-runs/%s/annotations" % (repo, job["id"])):
                    out.append(dict(title=row.get("title"), message=row.get("message"), job=job["name"],
                                    level=row.get("annotation_level")))
        return out

    def results(self, repo, run):
        self.seen = self.annotations(repo, run)
        return submission.notes(self.seen)

    def why(self, repo, run):
        """The error annotations, the plain ones only when there is nothing better."""
        errors = [r for r in self.seen if r["level"] == "failure"]
        best = [r for r in errors if (r["title"] or "").startswith(submission.TITLE)] or errors
        return "\n".join("- %s: %s" % ((r["title"] or r["job"]).replace(submission.TITLE + " ", ""), hide(r["message"] or ""))
                         for r in best) or "- GitHub gives no reason (conclusion: %s)." % run["conclusion"]

    def keep_smoke(self, found):
        for name, kinds in found.items():
            if "smoke" in kinds and name in self.names:
                folder = self.notes() / name / "smoke"
                shutil.rmtree(folder, ignore_errors=True)
                for rel, raw in kinds["smoke"].items():
                    dest = folder / rel
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_bytes(raw)
                say("The files of the smoke attempt are in %s: use them for an accept case." % folder.relative_to(self.root))

    def away(self, name, files):
        """The result of a job that another public repository built."""
        spec = submission.read_yaml(files["workloads/%s/job.yaml" % name])
        repo = submission.ci_bundle.REPO.fullmatch(spec["source"]["repository"])[1]
        if not self.run:
            if not submission.unpinned(spec):
                self.unpin([name])
            self.commit("%s: submit for the build" % name)
            self.merge_main()
            self.push()
            raise Stop(3, "%s is built in %s. The branch is pushed. Now start the caller workflow there, on the commit to build:\n"
                          "  job: %s\n  cluster-ref: %s\nworkloads/CI.md has the workflow to copy. When the run is green:\n"
                          "  python3 -B provision/submit.py --run RUN_URL %s" % (name, repo, name, self.branch, name))
        match = submission.RUN.fullmatch(self.run)
        if not match or match[1].lower() != repo.lower():
            raise Stop(1, "--run must be https://github.com/%s/actions/runs/ID, a run of source.repository." % repo)
        try:
            run = self.hub.call("repos/%s/actions/runs/%s" % (repo, match[2]))
        except Missing:
            raise Stop(1, "GitHub knows no public run %s." % self.run) from None
        if run["status"] != "completed":
            raise Stop(4, "The run is not finished: %s. Run this command again when it is." % self.run)
        found = self.results(repo, run)
        self.keep_smoke(found)
        if run["conclusion"] != "success":
            raise Stop(1, "The run failed: %s\n%s" % (self.run, self.why(repo, run)))
        result = found.get(name, {}).get("result")
        if not result or result["source"] != run["head_sha"]:
            raise Stop(1, "The run %s did not build and measure %s. Use the caller workflow in workloads/CI.md." % (self.run, name))
        return run["head_sha"], self.run, result

    def pin(self, name, commit, url, result):
        """Write the pins, submission.json and the measured line."""
        folder = self.disk(name)
        text = (folder / "job.yaml").read_text()
        spec = general_job.load(text.encode())
        if set(result["binaries"]) != set(spec["build"]["binaries"]):
            raise Stop(1, "The run measured other binaries than job.yaml of %s lists. Run this command again." % name)
        complain(submission.measured(name, spec, result), "The measurement does not fit the job file of %s:" % name)
        note = folder / "submission.json"
        old = submission.submission(note.read_bytes(), pinned=False) if note.is_file() else {}
        by = self.by or old.get("submitted_by")
        note.write_text(json.dumps(dict(run=url, **(dict(also_read=old["also_read"]) if old.get("also_read") else {}),
                                        **(dict(submitted_by=by) if by else {})), indent=2) + "\n")
        readme = folder / "README.md"
        readme.write_text(with_measurement(readme.read_text(), spec, result, url))
        # The pins come last: cut off before them, the job is still unpinned and the next call starts here again.
        (folder / "job.yaml").write_text(set_values(text, {
            ("source", "git_commit"): commit, ("bundle", "sha256"): result["bundle"],
            **{("build", "binaries", p): h for p, h in result["binaries"].items()}}))
        peak, seconds = most(result, "peak_mib"), most(result, "seconds")
        say("%s: measured %s MiB (peak_ram_mib %d) and %s s (expected_seconds %d)." % (
            name, peak, spec["resources"]["peak_ram_mib"], seconds, spec["resources"]["expected_seconds"]))
        if result["unmeasured"]:
            say("Note: these task groups were not measured: %s." % submission.listed(result["unmeasured"]))
        if spec["resources"]["peak_ram_mib"] > 4 * peak + 64:
            say("Note: peak_ram_mib is far above the measurement. A lower value lets more work run beside the job.")

    # -- the pull request
    def pull_request(self, landed=False):
        """This branch's pull request, opened now if there is none and the branch is not in main yet."""
        head = self.git.line("rev-parse", "HEAD")
        rows = self.hub.call("repos/%s/pulls?head=%s:%s&state=all&per_page=100" % (REPO, OWNER, self.branch))
        rows = sorted(rows, key=lambda r: r["number"], reverse=True)
        for row in rows:
            if row["state"] == "open":
                if row["base"]["ref"] != "main":
                    raise Stop(3, "Pull request %s goes to %s. Change its base to main and run this command again." % (
                        row["html_url"], submission.plain(row["base"]["ref"])))
                if row.get("draft"):
                    raise Stop(3, "Pull request %s is a draft, and the cluster skips drafts. Mark it ready for review and run "
                                  "this command again." % row["html_url"])
                if row["user"]["login"] != OWNER:
                    raise Stop(3, "Pull request %s was opened by another account. The cluster takes only those of %s." % (
                        row["html_url"], OWNER))
                say("Pull request: %s" % row["html_url"])
                return row
        for row in rows:
            if row.get("merged_at") and row["head"]["sha"] == head:
                say("Pull request: %s (merged)" % row["html_url"])
                return row
        if landed:
            raise Stop(1, "There is nothing to submit: main has all of this branch, and no pull request of %s ended at this commit. "
                          "Change the job, or make a new one with: submit.py new PROJECT/JOB" % self.branch)
        data = dict(title="Submit " + ", ".join(self.names), head=self.branch, base="main", body=(
            "Cluster job submission, made by `provision/submit.py`.\n\n%s\n\nThe pins, the build run and the measurement are in each "
            "job's folder." % "\n".join("- `workloads/%s/`" % n for n in self.names)))
        if self.hub.login:
            try:
                row = self.hub.call("repos/%s/pulls" % REPO, data)
                say("Opened pull request %s" % row["html_url"])
                return row
            except Missing as error:
                say("This login cannot open the pull request (%s)." % error)
        file = self.notes() / "pull-request.json"
        file.write_text(json.dumps(data, indent=2) + "\n")
        raise Stop(3, "Everything is pushed. One step is yours: open the pull request with your GitHub tool, not as a draft.\n"
                      "  repository: %s\n  head: %s\n  base: main\n  title: %s\n  body: the text in %s\n"
                      "Then run this command again to follow it." % (REPO, self.branch, data["title"], file.relative_to(self.root)))

    def follow(self, row):
        """Show the cluster's answers until every job is queued, or one is refused."""
        head, number = self.git.line("rev-parse", "HEAD"), row["number"]
        start, told, seen, over = self.clock(), self.clock(), set(), {}
        say("Waiting for the cluster. It answers on the pull request, the first time within a few minutes or after a review that is running.")
        while True:
            states = {}
            for comment in self.hub.all("repos/%s/issues/%d/comments" % (REPO, number)):
                state, body = answer(comment, head)
                if not state:
                    continue
                named = [n for n in self.names if re.search(re.escape(n) + r"(?![a-z0-9-])", body)]
                states.update(dict.fromkeys(named or self.names, state))
                over.update(dict.fromkeys(named or self.names, body if given_up(state, body) else ""))
                if comment["id"] not in seen:
                    seen.add(comment["id"])
                    told = self.clock()
                    say("\n" + body)
            lost = sorted(n for n, body in over.items() if body)
            if lost:
                raise Stop(1, "\nThe cluster has given up on this commit of %s. It is no refusal of the job. %s" % (", ".join(lost), (
                    "Make a new commit of the same files, which is reviewed like a new one:\n  python3 -B provision/submit.py --rebuild %s"
                    % " ".join(self.names)) if any("--rebuild" in over[n] for n in lost) else "Only the cluster agent can go on: ask in an issue."))
            if set(states) == set(self.names) and set(states.values()) <= GOOD | BAD:
                bad = sorted(n for n, state in states.items() if state in BAD)
                if bad:
                    raise Stop(1, "\nNot queued: %s. Correct what the comment says and run the command again. The cluster does not "
                                  "review an unchanged job again after a refusal." % ", ".join(bad))
                say("\nQueued. Results: the pull request gets one more comment when the job ends.")
                return
            if not states and self.hub.call("repos/%s/pulls/%d" % (REPO, number))["state"] != "open":
                raise Stop(1, "The pull request is closed and the cluster gave no answer for %s." % head[:12])
            if self.clock() - start > self.limit:
                raise Stop(4, "No decision yet. Run this command again to go on waiting.")
            if self.clock() - told > SAY_SECONDS:
                told = self.clock()
                say("  still waiting (%s)" % (", ".join(sorted(set(states.values()))) or "no answer yet"))
            self.hub.sleep(self.hub.pause)

    # -- all of it
    def go(self, only_check=False, wait=True):
        self.prepare()
        was = self.reopen() if self.rebuild else {}
        try:
            tree = self.tree()
        finally:
            for path, raw in was.items() if only_check else ():
                path.write_bytes(raw)
        if self.landed(tree) and not self.rebuild:
            say("Main has everything on this branch.")
            if not only_check:
                self.hub = self.hub or Hub()
                row = self.pull_request(landed=True)
                if wait:
                    self.follow(row)
            return
        files = self.check(tree)
        self.remarks(files)
        if not only_check:
            self.hub = self.hub or Hub()
            say("GitHub access: %s." % self.hub.how)
        stale = [n for n in self.names if self.rebuild or not self.fresh(n, files, tree)]
        if only_check:
            size = sum(submission.sizes(submission.to_read(self.names, files)).values())
            say("A review reads %d KiB of this in full, of at most %d KiB. Text that only the bundle holds comes on top." % (
                -(-size >> 10), submission.REVIEW_BYTES >> 10))
            say("The job files pass every check here. %s" % (
                "Still to build and measure: %s." % ", ".join(stale) if stale else "The pins are current."))
            return
        away = [n for n in stale if not submission.at_home(submission.read_yaml(files["workloads/%s/job.yaml" % n]))]
        if len(away) > 1:
            raise Stop(1, "Submit jobs that another repository builds one at a time: %s." % ", ".join(away))
        home = [n for n in stale if n not in away]
        built = self.build(home, files, tree) if home else {}
        for name, (commit, url, result) in built.items():
            self.pin(name, commit, url, result)
        if built:
            self.commit("%s: pin the measured build" % ", ".join(home))
        if away:
            self.pin(away[0], *self.away(away[0], files))
            self.commit("%s: pin the measured build" % away[0])
        self.commit("%s: update" % ", ".join(self.names))
        self.check(self.git.line("rev-parse", "HEAD^{tree}"), pinned=True)
        if not (self.git.ok("merge-tree", "--write-tree", "HEAD", MAIN) and self.on_line("HEAD")):
            self.merge_main()
        self.push()
        row = self.pull_request()
        if wait:
            self.follow(row)


def most(result, key):
    return max(row[key] for row in result["tasks"])


def with_measurement(text, spec, result, url):
    """The README with the measured line, between its marks. A README without marks gets them at the end."""
    arch = general_job.arch(spec)
    line = submission.MEASURED % (most(result, "peak_mib"), most(result, "seconds"), arch, len(result["tasks"]), len(spec["tasks"]), url)
    if OPEN in text and CLOSE in text.split(OPEN, 1)[1]:
        before, rest = text.split(OPEN, 1)
        return before + OPEN + "\n" + line + "\n" + CLOSE + rest.split(CLOSE, 1)[1]
    return text.rstrip("\n") + "\n\n## Measured\n\n%s\n%s\n%s\n" % (OPEN, line, CLOSE)


def answer(comment, head):
    """(state, text) of a comment by the cluster about this commit, else (None, None)."""
    body = (comment.get("body") or "").strip()
    match = STATE.match(body)
    if not match or (comment.get("user") or {}).get("login") != OWNER:
        return None, None
    about = re.search(r"(?m)^Commit: ([0-9a-f]{40})\s*$", body)
    if about and about[1] != head:
        return None, None
    body = re.sub(r"<!--.*?-->", "", body, flags=re.S)
    return match[1], re.sub(r"[^\n\x20-\x7e]", "?", body).strip()


def given_up(state, body):
    """True for a REVIEW FAILED that is not tried again. The cluster says when it tries again by itself."""
    return state == "REVIEW FAILED" and "by itself" not in body


def complain(faults, head="Correct these and run the command again:"):
    if faults:
        raise Stop(1, "\n".join([head] + ["- %s\n    %s\n    %s" % f for f in faults]))


def new(name, root=ROOT):
    """A copy of the working example under a new name."""
    if not general_job.NAME.fullmatch(name):
        raise Stop(1, "%s is not a job name. Use PROJECT/JOB in lowercase letters, digits and hyphens." % submission.plain(name))
    if name in submission.ci_bundle.REFUSE or "-ref-" in name.split("/")[1]:
        raise Stop(1, "%s %s" % (submission.PUBLIC["restricted"], submission.PUBLIC["restricted_fix"]))
    dest, source = root / "workloads" / name, root / "workloads" / "_template"
    if dest.exists():
        raise Stop(1, "workloads/%s exists already. Edit it, or choose another name." % name)
    shutil.copytree(source, dest, ignore=shutil.ignore_patterns("__pycache__"))
    project, job = name.split("/")
    for path in dest.rglob("*"):
        if path.is_file():
            path.write_text(re.sub(r"\bJOB\b", job, re.sub(r"\bPROJECT\b", project, path.read_text())))
    say("Created workloads/%s, a small job that works as it is.\nReplace its task, verifier, cases and README with yours. "
        "Then:\n  python3 -B provision/submit.py --check %s\n  python3 -B provision/submit.py %s" % (name, name, name))


def submitter(given):
    """The name for submitted_by, or None. --by must be right; an environment value that is no name is left out, because
    whoever runs the command may not know of it."""
    if given is not None and not submission.named(given):
        raise Stop(1, "--by is a name of 1 to 80 letters, digits, spaces or . _ @ : + -")
    value = given or os.environ.get("GREYBEARD_SUBMITTER")
    return value if submission.named(value) else None


def main(args=None):
    args = sys.argv[1:] if args is None else args
    parser = argparse.ArgumentParser(prog="submit.py", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("jobs", nargs="+", metavar="PROJECT/JOB", help="or: new PROJECT/JOB")
    parser.add_argument("--check", action="store_true", help="check the files here and stop")
    parser.add_argument("--run", metavar="URL", help="the run in another public repository that built the job")
    parser.add_argument("--rebuild", action="store_true", help="build again and make a new commit, also when nothing changed")
    parser.add_argument("--by", metavar="NAME", help="who submits, for the cluster's Workloads page (or GREYBEARD_SUBMITTER); it is written with the pins")
    parser.add_argument("--no-wait", action="store_true", help="stop when the pull request is open")
    a = parser.parse_args(args)
    try:
        if a.jobs[0] == "new":
            if len(a.jobs) != 2:
                raise Stop(1, "Use: submit.py new PROJECT/JOB")
            new(a.jobs[1])
            return 0
        names = sorted(set(a.jobs))
        for name in names:
            if not general_job.NAME.fullmatch(name):
                raise Stop(1, "%s is not a job name. Use PROJECT/JOB, for example cluster/my-job." % submission.plain(name))
        Submit(names, run=a.run and a.run.rstrip("/"), rebuild=a.rebuild, by=submitter(a.by)).go(only_check=a.check, wait=not a.no_wait)
        return 0
    except Stop as stop:
        say(hide(str(stop)))
        return stop.code
    except Missing as error:
        say("GitHub does not show something that this command needs (%s). Check that origin is %s and that your login may read it, then "
            "run the command again." % (error, HOME))
        return 4
    except KeyboardInterrupt:
        say("Stopped. Run the command again to go on.")
        return 4
    except Exception as error:      # noqa: BLE001  whoever runs this gets a next step, not a traceback
        say("This command failed in a way that it does not know (%s: %s). Run it again. If it stays, open an issue with this line." % (
            type(error).__name__, hide(str(error))[:300]))
        return 4


if __name__ == "__main__":
    sys.exit(main())

"""Offline tests of the one command. Git runs on temporary repositories; GitHub is a small stand-in."""
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import general_job
import submission
import submit

HERE = Path(__file__).resolve().parent
NAME, OTHER = "cluster/foo", "cluster/bar"
ENV = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.com", GIT_COMMITTER_NAME="t",
           GIT_COMMITTER_EMAIL="t@example.com", GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1")
BUNDLE = "b" * 64


class GitHub:
    """Runs, annotations, pull requests and comments, driven by what the test pushed."""

    def __init__(self, bare, login=True):
        self.bare, self.login, self.how, self.pause = bare, login, "test", 0
        self.built, self.pulls, self.comments, self.asked = {}, [], [], []
        self.conclusion, self.errors, self.change, self.no_runs, self.on_sleep = "success", [], {}, False, None
        self.never = False

    def sleep(self, _):
        if self.on_sleep:
            self.on_sleep()

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.bare), *args], capture_output=True, text=True, check=True).stdout

    def run(self, commit, repo=submission.REPO):
        if commit not in self.built:
            self.built[commit] = dict(id=len(self.built) + 1, path=submit.WORKFLOW, head_sha=commit, status="completed",
                                      conclusion=self.conclusion, run_attempt=1,
                                      html_url="https://github.com/%s/actions/runs/%d" % (repo, len(self.built) + 1))
        return self.built[commit]

    def call(self, path, data=None, method=None):
        self.asked.append((path, data))
        if "actions/runs?head_sha=" in path:
            commit = path.split("head_sha=")[1].split("&")[0]
            return dict(workflow_runs=[] if self.no_runs else [self.run(commit)])
        if path.endswith("/dispatches"):
            self.no_runs = self.never
            return None
        if "/actions/runs/" in path:
            return next(r for r in self.built.values() if str(r["id"]) == path.rsplit("/", 1)[1])
        if path.endswith("/pulls") and data:
            head = self.git("rev-parse", data["head"]).strip()
            self.pulls.append(dict(number=7, state="open", draft=False, base=dict(ref="main"), head=dict(sha=head),
                                   user=dict(login=submit.OWNER), html_url="PR7", merged_at=None))
            return self.pulls[-1]
        if "/pulls?head=" in path:
            return self.pulls
        if "/pulls/7" in path:
            return self.pulls[0]
        raise AssertionError(path)

    def all(self, path, key=None):
        if path.endswith("/jobs"):
            return [dict(id="%s-%s" % (path.split("/")[-2], n), conclusion=self.conclusion, name="measure " + n.replace("_", "/"))
                    for n in ("cluster_foo", "cluster_bar")]
        if path.endswith("/annotations"):
            number, name = path.split("/")[-2].split("-")
            run = next(r for r in self.built.values() if str(r["id"]) == number)
            rows = [dict(title=t, message=m, annotation_level="failure") for t, m in self.errors]
            for name in [name.replace("_", "/")]:
                result = dict(dict(bundle=BUNDLE, size=5000, source=run["head_sha"], binaries={}, unmeasured=[], cases={},
                                   tasks=[dict(task="block/0", group="count", peak_mib=12.5, seconds=.3, verdict="accept")]), **self.change)
                for kind, text in (("result", json.dumps(result)), ("smoke", submission.pack({"result.json": b"{}"}))):
                    rows += [dict(title=t, message=m, annotation_level="notice") for t, m in submission.note(name, kind, text)]
            return rows
        if path.endswith("/comments"):
            return self.comments
        raise AssertionError(path)

    def comment(self, state, text="", commit=None, login=submit.OWNER):
        body = "JOB: %s\n\n%s%s\n\n<!-- x -->" % (state, "Commit: %s\n" % commit if commit else "", text)
        self.comments.append(dict(id=len(self.comments) + 1, body=body, user=dict(login=login)))


class Command(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = patch.dict(os.environ, ENV)
        env.start()
        self.addCleanup(env.stop)
        self.base = Path(tmp.name)
        self.bare, self.root = self.base / "bare", self.base / "clone"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.bare)], check=True)
        subprocess.run(["git", "clone", "-q", str(self.bare), str(self.root)], check=True, capture_output=True)
        self.git("switch", "-q", "-c", "main")
        self.write("provision/registry.json", "{}\n")
        self.write("provision/tickets.json", "{}\n")
        shutil.copy(HERE.parent / ".gitignore", self.root / ".gitignore")
        shutil.copytree(HERE.parent / "workloads/_template", self.root / "workloads/_template",
                        ignore=shutil.ignore_patterns("__pycache__"))
        self.commit_all("base")
        self.git("push", "-q", "origin", "main")
        self.git("switch", "-q", "-c", "work")
        self.hub = GitHub(self.bare)
        self.quiet(submit.new, NAME, self.root)

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.root), *args], capture_output=True, text=True, check=True).stdout.strip()

    def commit_all(self, message):
        self.git("add", "-f", ".")          # a temporary repository of this test alone
        self.git("commit", "-q", "-m", message)

    def write(self, path, text):
        (self.root / path).parent.mkdir(parents=True, exist_ok=True)
        (self.root / path).write_text(text)

    def file(self, rel="job.yaml", name=NAME):
        return self.root / "workloads" / name / rel

    def quiet(self, call, *args, **more):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            try:
                call(*args, **more)
            finally:
                self.said = out.getvalue()

    def submit(self, *names, code=0, run=None, by=None, rebuild=False, **more):
        try:
            self.quiet(submit.Submit(list(names or [NAME]), self.root, self.hub, run, by=by, rebuild=rebuild).go, **{"wait": False, **more})
        except submit.Stop as stop:
            self.said += str(stop)
            self.assertEqual(stop.code, code, self.said)
        else:
            self.assertEqual(code, 0, self.said)
        return self.said

    def spec(self, name=NAME):
        return general_job.load(self.file(name=name).read_bytes())

    # -- the way through
    def test_from_unpinned_to_an_open_pull_request(self):
        before = self.file().read_text()
        self.submit()
        source = self.git("rev-parse", "HEAD^")
        spec = self.spec()
        self.assertEqual((spec["source"]["git_commit"], spec["bundle"]["sha256"]), (source, BUNDLE))
        self.assertEqual(self.file().read_text().replace(source, submission.ZERO40).replace(BUNDLE, submission.ZERO64), before)
        self.assertEqual(json.loads(self.file("submission.json").read_text()), dict(run=self.hub.built[source]["html_url"]))
        self.assertIn("Measured peak RSS 12.5 MiB", self.file("README.md").read_text())
        self.assertEqual(self.hub.git("rev-parse", "work").strip(), self.git("rev-parse", "HEAD"))
        self.assertEqual(self.git("status", "--porcelain"), "")
        self.assertEqual(self.hub.pulls[0]["head"]["sha"], self.git("rev-parse", "HEAD"))
        self.assertEqual((self.root / submit.NOTES / NAME / "smoke/result.json").read_bytes(), b"{}")

    def test_running_again_changes_nothing(self):
        self.submit()
        head = self.git("rev-parse", "HEAD")
        self.submit()
        self.submit(only_check=True)
        self.assertIn("pins are current", self.said)
        self.assertEqual((self.git("rev-parse", "HEAD"), len(self.hub.built), len(self.hub.pulls)), (head, 1, 1))

    def test_a_changed_file_builds_again_and_a_changed_readme_does_not(self):
        self.submit()
        old = self.spec()["source"]["git_commit"]
        self.file("README.md").write_text(self.file("README.md").read_text() + "\nMore words.\n")
        self.submit()
        self.assertEqual((self.spec()["source"]["git_commit"], len(self.hub.built)), (old, 1))
        self.assertEqual(self.git("status", "--porcelain"), "")
        self.file("task.py").write_text(self.file("task.py").read_text() + "# more\n")
        self.submit()
        self.assertNotEqual(self.spec()["source"]["git_commit"], old)
        self.assertEqual(self.file("README.md").read_text().count("Measured peak RSS"), 1)
        old = self.spec()["source"]["git_commit"]
        self.file().write_text(self.file().read_text().replace("peak_ram_mib: 64", "peak_ram_mib: 96"))
        self.submit()
        self.assertNotEqual(self.spec()["source"]["git_commit"], old)

    def test_a_run_that_is_under_way_is_not_abandoned(self):
        self.hub.conclusion = None
        rows = iter(["success"])

        def end():
            for run in self.hub.built.values():
                run.update(status="completed", conclusion=next(rows))
        original = self.hub.run
        self.hub.run = lambda commit: {**original(commit)} if original(commit)["conclusion"] else dict(original(commit), status="in_progress")
        clock = iter(range(0, 10**9, 4 * 3600))
        with self.assertRaises(submit.Stop) as stop:
            self.quiet(submit.Submit([NAME], self.root, self.hub, clock=lambda: next(clock)).go, wait=False)
        self.assertEqual(stop.exception.code, 4)
        head = self.git("rev-parse", "HEAD")
        self.hub.on_sleep, self.hub.conclusion = end, "success"
        self.submit()
        self.assertEqual(self.spec()["source"]["git_commit"], head)

    def test_two_jobs_in_one_submission(self):
        self.quiet(submit.new, OTHER, self.root)
        self.assertIn("did not name", self.submit(code=1)) if self.git("add", "workloads/" + OTHER) or self.git(
            "commit", "-q", "-m", "x") else None
        self.submit(OTHER, NAME)
        self.assertEqual(self.spec()["source"], dict(self.spec(OTHER)["source"], working_directory="workloads/" + NAME))

    # -- what stops it
    def test_check_changes_and_sends_nothing(self):
        before = self.git("rev-parse", "HEAD"), self.git("status", "--porcelain")
        self.assertIn("Still to build", self.submit(only_check=True))
        self.assertEqual((self.git("rev-parse", "HEAD"), self.git("status", "--porcelain")), before)
        self.assertEqual((self.hub.asked, self.hub.git("branch").split()), ([], ["*", "main"]))

    def test_all_faults_at_once_and_nothing_is_sent(self):
        self.file("README.md").unlink()
        self.file().write_text(self.file().read_text().replace("timeout_seconds: 60 ", "timeout_seconds: 6000 "))
        said = self.submit(code=1)
        self.assertIn("README", said)
        self.assertIn("timeout_seconds is 6000", said)
        self.assertEqual(self.hub.asked, [])

    def test_the_branch(self):
        self.git("switch", "-q", "main")
        self.assertIn("git switch -c", self.submit(code=1))
        self.git("switch", "-q", "--detach")
        self.assertIn("on no branch", self.submit(code=1))

    def test_files_outside_the_job(self):
        self.write("workloads/notes.txt", "mine")
        self.git("add", "workloads/notes.txt")
        self.submit()                       # staged and uncommitted: it stays out, and stays staged
        self.assertEqual(self.git("status", "--porcelain"), "A  workloads/notes.txt")
        self.git("commit", "-q", "-m", "mine")
        self.assertIn("workloads/notes.txt", self.submit(code=1))

    def test_a_link_and_an_ignored_file(self):
        self.file("data.json").write_text("{}")
        self.submit(only_check=True)
        self.assertIn("workloads/cluster/foo/data.json", self.said)
        self.file("link").symlink_to("task.py")
        self.assertIn("Links", self.submit(code=1))

    def test_a_shared_source_folder(self):
        self.git("switch", "-q", "main")
        self.write("workloads/cluster/shared/a.c", "int x;\n")
        old = self.file().read_text() if self.file().exists() else ""
        self.quiet(submit.new, "cluster/old", self.root)
        text = self.file(name="cluster/old").read_text().replace("workloads/cluster/old  ", "workloads/cluster/shared  ")
        self.file(name="cluster/old").write_text(text.replace(
            "working_directory: workloads/cluster/old", "working_directory: workloads/cluster/shared"))
        pin = general_job.sha(self.file(name="cluster/old").read_bytes())
        self.write("provision/registry.json", json.dumps({"cluster/old": pin}, indent=2, sort_keys=True) + "\n")
        self.git("add", "-f", "workloads/cluster/old", "workloads/cluster/shared", "provision/registry.json")
        self.git("commit", "-q", "-m", "registered")
        self.git("push", "-q", "origin", "main")
        self.git("switch", "-q", "work")
        self.git("merge", "-q", "main")
        self.file().write_text(old.replace("working_directory: workloads/cluster/foo", "working_directory: workloads/cluster/shared"))
        self.submit(only_check=True)
        self.write("workloads/cluster/shared/a.c", "int y;\n")
        self.assertIn("registered job outside this pull request", self.submit(code=1))

    def test_a_failed_run_says_why_and_the_next_try_builds_once_more(self):
        self.hub.conclusion = "failure"
        self.hub.errors = [(None, "Process completed with exit code 1."), ("cluster-job %s" % NAME, "Task block/0 needs 80 MiB")]
        said = self.submit(code=1)
        self.assertIn("- %s: Task block/0 needs 80 MiB" % NAME, said)
        self.assertNotIn("Process completed", said)
        self.assertEqual(self.spec()["source"]["git_commit"], submission.ZERO40)
        self.hub.conclusion, self.hub.errors = "success", []
        self.submit()
        self.assertEqual(len(self.hub.built), 2)

    def test_a_failed_run_that_was_never_shown_is_shown_first(self):
        self.hub.conclusion = "failure"
        with patch.object(submit.Submit, "reported", return_value=False):
            self.submit(code=1)
            self.submit(code=1)
        self.assertEqual(len(self.hub.built), 1)

    def test_a_measurement_that_does_not_fit(self):
        self.hub.change = dict(tasks=[dict(task="block/0", group="count", peak_mib=70, seconds=30, verdict="accept")])
        said = self.submit(code=1)
        self.assertIn("used 71 MiB; peak_ram_mib is 64", said)
        self.assertIn("expected_seconds is 5", said)
        self.assertEqual(self.hub.pulls, [])
        self.hub.change = dict(source="d" * 40)
        self.file().write_text(self.file().read_text().replace("peak_ram_mib: 64", "peak_ram_mib: 96"))
        self.assertIn("says nothing about", self.submit(code=1))

    def test_no_run_appears(self):
        self.hub.no_runs = self.hub.never = True
        clock = iter(range(0, 10**6, 100))
        with self.assertRaises(submit.Stop) as stop:
            self.quiet(submit.Submit([NAME], self.root, self.hub, clock=lambda: next(clock)).go)
        self.assertEqual(stop.exception.code, 4)
        self.assertEqual([data for path, data in self.hub.asked if path.endswith("/dispatches")], [dict(ref="work")])
        # With a login the run is started by hand, and its result counts.
        self.hub.never = False
        clock = iter(range(0, 10**6, 20))
        self.quiet(submit.Submit([NAME], self.root, self.hub, clock=lambda: next(clock)).go, wait=False)
        self.assertEqual(self.spec()["bundle"]["sha256"], BUNDLE)

    def test_main_moves_and_a_conflict_is_explained(self):
        other = self.base / "other"
        subprocess.run(["git", "clone", "-q", str(self.bare), str(other)], check=True)

        def main_gets(path, text):
            (other / path).parent.mkdir(parents=True, exist_ok=True)
            (other / path).write_text(text)
            for args in (["add", "-f", path], ["commit", "-q", "-m", "m"], ["push", "-q", "origin", "main"]):
                subprocess.run(["git", "-C", str(other), *args], check=True)
        main_gets("docs/x.md", "x")
        self.submit()
        self.assertTrue((self.root / "docs/x.md").exists())
        head = self.git("rev-parse", "HEAD")
        main_gets("docs/y.md", "y")
        self.submit()                       # nothing to build and no conflict: the head stays, and so does its review
        self.assertEqual(self.git("rev-parse", "HEAD"), head)
        main_gets("workloads/cluster/foo/task.py", "other\n")
        self.assertIn("does not merge into this branch by itself", self.submit(code=1))
        self.assertEqual(self.git("status", "--porcelain"), "")

    def merge_pull_request(self, *extra):
        """What the cluster does with an approved job."""
        other = self.base / "cluster"
        subprocess.run(["git", "clone", "-q", str(self.bare), str(other)], check=True)
        for args in (["merge", "-q", "--no-ff", "-m", "merge", "origin/work"], ["push", "-q", "origin", "main"]):
            subprocess.run(["git", "-C", str(other), *args], check=True)
        if self.hub.pulls:
            self.hub.pulls[0].update(state="closed", merged_at="now")
        return other

    def ticket(self, other):
        (other / "provision/tickets.json").write_text(json.dumps({NAME: dict(pr=7)}) + "\n")
        for args in (["commit", "-q", "-am", "ticket"], ["push", "-q", "origin", "main"]):
            subprocess.run(["git", "-C", str(other), *args], check=True)

    def test_after_the_merge_it_goes_on_following(self):
        self.submit()
        self.ticket(self.merge_pull_request())
        self.hub.comment("QUEUED", NAME)
        self.assertIn("Queued.", self.submit(wait=True))
        self.assertEqual((len(self.hub.built), len(self.hub.pulls)), (1, 1))
        self.assertIn("Main has everything", self.submit(only_check=True))
        self.hub.pulls.clear()
        self.assertIn("nothing to submit", self.submit(code=1))

    def rebuild(self, code=0, **more):
        try:
            self.quiet(submit.Submit([NAME], self.root, self.hub, rebuild=True).go, **{"wait": False, **more})
        except submit.Stop as stop:
            self.said += str(stop)
            self.assertEqual(stop.code, code, self.said)
        else:
            self.assertEqual(code, 0, self.said)
        return self.said

    def test_rebuild_of_a_job_that_was_merged_before_its_review(self):
        self.submit()
        old = self.spec()["source"]["git_commit"]
        self.merge_pull_request()
        self.git("fetch", "-q", "origin")
        self.git("switch", "-q", "-c", "again", "origin/main")
        raw, head = self.file().read_bytes(), self.git("rev-parse", "HEAD")
        self.assertIn("Still to build", self.rebuild(only_check=True))
        self.assertEqual((self.file().read_bytes(), self.git("rev-parse", "HEAD"), self.git("status", "--porcelain")), (raw, head, ""))
        self.assertIn("Opened pull request", self.rebuild())
        new = self.spec()["source"]["git_commit"]
        self.assertNotEqual(new, old)
        self.assertEqual(self.git("merge-base", "origin/main", new), head)
        self.assertEqual(self.hub.git("rev-parse", "again").strip(), self.git("rev-parse", "HEAD"))
        self.assertIn("workloads/%s/job.yaml" % NAME, self.git("diff", "--name-only", "origin/main", "HEAD").split())

    def test_rebuild_of_a_job_that_is_registered_or_has_a_ticket(self):
        self.submit()
        other = self.merge_pull_request()
        for file, text in (("registry.json", {NAME: "a" * 64}), ("tickets.json", {NAME: dict(pr=7)})):
            (other / "provision/registry.json").write_text("{}\n")
            (other / "provision" / file).write_text(json.dumps(text, indent=2) + "\n")
            for args in (["commit", "-q", "-am", file], ["push", "-q", "origin", "main"]):
                subprocess.run(["git", "-C", str(other), *args], check=True)
            self.git("fetch", "-q", "origin")
            self.git("switch", "-q", "-C", "again", "origin/main")
            self.assertIn("the name is closed", self.rebuild(code=1))
            self.assertEqual((self.git("status", "--porcelain"), len(self.hub.built)), ("", 1))

    def test_a_name_with_a_ticket_is_closed(self):
        self.submit()
        self.ticket(self.merge_pull_request())
        self.file("task.py").write_text(self.file("task.py").read_text() + "# more\n")
        self.assertIn("the name is closed", self.submit(code=1))
        self.assertIn("Use a new name, such as cluster/foo-2", self.submit(only_check=True, code=1))

    def test_a_build_from_a_branch_that_was_merged_is_made_again(self):
        """Main contains the commit this branch starts from, but main itself never stood there."""
        self.git("stash", "-q", "-u")
        self.git("switch", "-q", "-c", "earlier")
        self.write("docs/a.md", "a")
        self.commit_all("one")
        middle = self.git("rev-parse", "HEAD")
        self.write("docs/a.md", "b")
        self.commit_all("two")
        self.git("switch", "-q", "work")
        self.git("reset", "-q", "--hard", middle)
        self.git("stash", "pop", "-q")
        with patch.object(submit.Submit, "on_line", return_value=True), patch.object(submit.Submit, "check", lambda s, t, pinned=False: (
                setattr(s, "registered", set()), s.git.files(t, s.folders()))[1]):
            self.submit()                   # as if main had stood at `middle`
        old = self.spec()["source"]["git_commit"]
        self.git("switch", "-q", "main")
        self.git("merge", "-q", "--no-ff", "-m", "merge", "earlier")
        self.git("push", "-q", "origin", "main")
        self.git("switch", "-q", "work")
        self.submit()
        new = self.spec()["source"]["git_commit"]
        self.assertNotEqual(new, old)
        self.assertEqual(self.git("merge-base", "origin/main", new), self.git("rev-parse", "origin/main"))

    def test_a_refused_push(self):
        (self.bare / "hooks").mkdir(exist_ok=True)
        hook = self.bare / "hooks/pre-receive"
        hook.write_text("#!/bin/sh\necho no >&2\nexit 1\n")
        hook.chmod(0o755)
        self.assertIn("git push was refused", self.submit(code=1))

    # -- GitHub access
    def test_without_a_login_one_step_is_left(self):
        self.hub.login = False
        said = self.submit(code=3)
        self.assertIn("open the pull request", said)
        data = json.loads((self.root / submit.NOTES / "pull-request.json").read_text())
        self.assertEqual((data["head"], data["base"]), ("work", "main"))
        self.hub.call("repos/x/pulls", data)
        self.submit()
        self.assertEqual(len(self.hub.built), 1)

    def test_a_pull_request_that_the_cluster_would_skip(self):
        self.submit()
        for change, words in ((dict(draft=True), "draft"), (dict(base=dict(ref="dev")), "Change its base"),
                              (dict(user=dict(login="other")), "another account")):
            with patch.dict(self.hub.pulls[0], change):
                self.assertIn(words, self.submit(code=3))

    def test_the_client_falls_back_from_gh_to_a_token_to_nothing(self):
        with patch.object(submit.shutil, "which", return_value=None):
            with patch.dict(os.environ, {"GH_TOKEN": "", "GITHUB_TOKEN": "secret"}):
                hub = submit.Hub()
                self.assertEqual((hub.how, hub.login), ("a token", True))
            with patch.dict(os.environ, {"GH_TOKEN": "", "GITHUB_TOKEN": ""}):
                hub = submit.Hub(sleep=lambda _: None)
                self.assertEqual((hub.how, hub.login), ("no login", False))
        with patch.object(hub, "by_url", return_value=(404, b"", None)):
            self.assertRaises(submit.Missing, hub.call, "x")
        with patch.object(hub, "by_url", side_effect=[(502, b"", None), (0, b"", None), (200, b'{"a": 1}', None)]):
            self.assertEqual(hub.call("x"), {"a": 1})
        with patch.object(hub, "by_url", side_effect=[(403, b"", submit.time.time() + 60), (200, b"{}", None)]), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(hub.call("x"), {})

    def test_a_login_that_github_refuses_still_reads(self):
        for code, login in ((401, False), (403, True)):
            with patch.object(submit.shutil, "which", return_value=None), patch.dict(os.environ, {"GH_TOKEN": "secret"}):
                hub, sent = submit.Hub(sleep=lambda _: None), []

            def urlopen(request, timeout):
                sent.append(request.get_header("Authorization"))
                if sent[-1]:
                    raise submit.urllib.error.HTTPError(request.full_url, code, "no", {}, None)
                answer = MagicMock(status=200)
                answer.__enter__.return_value.read.return_value, answer.__enter__.return_value.status = b"[1]", 200
                return answer
            with patch.object(submit.urllib.request, "urlopen", urlopen), contextlib.redirect_stdout(io.StringIO()) as said:
                self.assertEqual((hub.call("x"), hub.call("y")), ([1], [1]))
            self.assertEqual((sent, hub.login, hub.pause), (["Bearer secret", None, None], login, submit.ALONE))
            self.assertNotIn("secret", said.getvalue())
        self.assertGreaterEqual(submit.ALONE * 60, 2 * 3600)        # two calls a look, 60 requests an hour

    def test_no_traceback(self):
        for error in (submit.Missing("HTTP 403"), KeyError("ghp_abcdefgh12"), OSError("x")):
            with patch.object(submit, "Submit", side_effect=error), contextlib.redirect_stdout(io.StringIO()) as said:
                self.assertEqual(submit.main([NAME]), 4)
            self.assertIn("run ", said.getvalue().lower())
            self.assertNotIn("ghp_", said.getvalue())

    def test_what_a_login_looks_like_is_never_shown(self):
        self.assertEqual(submit.hide("https://u:p@github.com/x ghp_abcdefgh12"), "https://github.com/x [redacted]")

    # -- the answers
    def test_the_answers_until_the_end(self):
        self.submit()
        head = self.git("rev-parse", "HEAD")
        self.hub.comment("CHANGES NEEDED", "of an older commit", "0" * 40)
        self.hub.comment("QUEUED", "by a stranger", head, login="stranger")
        steps = [("RECEIVED", ""), ("REVIEW FAILED", "it is tried again by itself"), ("QUEUED", "%s is third" % NAME)]
        self.hub.on_sleep = lambda: self.hub.comment(*steps.pop(0), head)
        said = self.submit(wait=True)
        self.assertNotIn("stranger", said)
        self.assertNotIn("older", said)
        self.assertLess(said.index("RECEIVED"), said.index("is third"))
        self.assertNotIn("<!--", said)

    def test_a_refusal_ends_it(self):
        self.submit()
        self.hub.comment("CHANGES NEEDED", "- memory: too much", self.git("rev-parse", "HEAD"))
        self.assertIn("too much", self.submit(wait=True, code=1))

    def test_a_review_that_was_given_up_ends_it_and_rebuild_makes_a_new_commit(self):
        self.submit()
        head = self.git("rev-parse", "HEAD")
        self.hub.comment("REVIEW FAILED", "no verdict 3 times.\n\nWhat ends this: a new commit. submit.py --rebuild makes one.", head)
        self.assertIn("submit.py --rebuild " + NAME, self.submit(wait=True, code=1))
        with patch.object(submit.Submit, "follow"):
            self.quiet(submit.Submit([NAME], self.root, self.hub, rebuild=True).go)
        self.assertNotEqual(self.git("rev-parse", "HEAD"), head)
        self.assertEqual(len(self.hub.built), 2)
        self.assertEqual(self.hub.git("rev-parse", "work").strip(), self.git("rev-parse", "HEAD"))

    def test_a_submission_that_was_cut_off_while_pinning(self):
        self.submit()
        self.file("task.py").write_text(self.file("task.py").read_text() + "# more\n")
        write = Path.write_text

        def cut(path, text, *args, **more):
            if path.name == "README.md":
                raise KeyboardInterrupt
            return write(path, text, *args, **more)
        with patch.object(Path, "write_text", cut), self.assertRaises(KeyboardInterrupt):
            self.submit()
        self.submit()
        run = json.loads(self.file("submission.json").read_text())["run"]
        self.assertEqual(run, self.hub.built[self.spec()["source"]["git_commit"]]["html_url"])

    def test_a_run_that_is_not_of_the_pins_is_built_again(self):
        self.submit()
        note = json.loads(self.file("submission.json").read_text())
        other = self.hub.run("c" * 40)
        self.file("submission.json").write_text(json.dumps(dict(note, run=other["html_url"])))
        self.submit()
        self.assertEqual(json.loads(self.file("submission.json").read_text())["run"],
                         self.hub.built[self.spec()["source"]["git_commit"]]["html_url"])

    def test_files_removed_and_moved_with_git(self):
        self.file("notes.txt").write_text("x\n")
        self.submit()
        self.git("rm", "-q", "workloads/%s/notes.txt" % NAME)
        self.git("mv", "workloads/%s/qualify/other-task" % NAME, "workloads/%s/qualify/another" % NAME)
        self.file("qualify/cases.json").write_text(self.file("qualify/cases.json").read_text().replace("other-task", "another"))
        self.submit()
        there = self.hub.git("ls-tree", "-r", "--name-only", "work", "workloads/" + NAME)
        self.assertIn("qualify/another/result.json", there)
        self.assertNotIn("notes.txt", there)
        self.assertNotIn("other-task", there)

    def test_a_renamed_job_says_to_commit_the_removal(self):
        self.submit()
        self.quiet(submit.new, OTHER, self.root)
        self.git("rm", "-qr", "workloads/" + NAME)
        self.assertIn("git commit -m 'Remove the old name' -- workloads/" + NAME, self.submit(OTHER, code=1))
        self.git("commit", "-qm", "Remove the old name", "--", "workloads/" + NAME)
        self.submit(OTHER)

    def test_a_name_that_is_not_here(self):
        with patch.object(submit.Submit, "check", side_effect=AssertionError):
            self.assertIn("There is no workloads/cluster/nope/job.yaml", self.submit("cluster/nope", code=1))
        self.assertEqual(self.hub.asked, [])

    def test_a_merge_of_yours_is_left_alone(self):
        self.submit()
        self.git("switch", "-q", "-c", "side", "HEAD~1")
        self.write("side.txt", "x\n")
        self.commit_all("side")
        self.git("switch", "-q", "work")
        self.git("merge", "-q", "--no-commit", "--no-ff", "side")
        self.assertIn("A merge is under way", self.submit(code=1))
        self.assertTrue((self.root / ".git/MERGE_HEAD").exists())

    def test_two_jobs_end_apart(self):
        self.quiet(submit.new, OTHER, self.root)
        self.submit(NAME, OTHER)
        self.hub.comment("QUEUED", NAME)
        steps = [("REFUSED", OTHER + ": no")]
        self.hub.on_sleep = lambda: self.hub.comment(*steps.pop(0))
        self.assertIn("Not queued: " + OTHER, self.submit(NAME, OTHER, wait=True, code=1))

    def test_the_submitter_is_written_with_the_pins_and_kept_on_a_rebuild(self):
        self.submit(by="tyr-cluster-1229")
        self.assertEqual(json.loads(self.file("submission.json").read_text())["submitted_by"], "tyr-cluster-1229")
        self.submit(rebuild=True)
        note = json.loads(self.file("submission.json").read_text())
        self.assertEqual((set(note), note["submitted_by"]), ({"run", "submitted_by"}, "tyr-cluster-1229"))

    def test_the_submitter_comes_from_the_command_or_the_environment(self):
        with patch.dict(os.environ, GREYBEARD_SUBMITTER="sindri"):
            self.assertEqual((submit.submitter(None), submit.submitter("tyr")), ("sindri", "tyr"))
        with patch.dict(os.environ, GREYBEARD_SUBMITTER="<b>"):     # whoever runs it may not know of it: no failure
            self.assertIsNone(submit.submitter(None))
        with patch.dict(os.environ):
            os.environ.pop("GREYBEARD_SUBMITTER", None)
            self.assertIsNone(submit.submitter(None))
        self.assertRaises(submit.Stop, submit.submitter, "<b>")

    # -- another repository
    def test_a_job_that_another_repository_builds(self):
        self.file().write_text(self.file().read_text().replace(submission.HOME, "https://github.com/example/app").replace(
            "working_directory: workloads/cluster/foo", "working_directory: src"))
        self.assertIn("cluster-ref: work", self.submit(code=3))
        self.assertEqual(self.hub.built, {})
        run = self.hub.run("e" * 40, "example/app")
        self.assertIn("a run of source.repository", self.submit(run=submission.HOME + "/actions/runs/1", code=1))
        self.submit(run=run["html_url"])
        self.assertEqual(self.spec()["source"]["git_commit"], "e" * 40)
        self.assertEqual(json.loads(self.file("submission.json").read_text()), dict(run=run["html_url"]))
        head = self.git("rev-parse", "HEAD")
        self.submit()
        self.assertEqual(self.git("rev-parse", "HEAD"), head)
        self.file("verify.py").write_text(self.file("verify.py").read_text() + "# more\n")
        self.assertIn("start the caller workflow", self.submit(code=3))

    # -- the example
    def test_new(self):
        for name, words in ((NAME, "exists already"), ("cluster/Bad", "not a job name"), ("a/b-ref-c", "Restricted")):
            with self.assertRaises(submit.Stop) as stop:
                submit.new(name, self.root)
            self.assertIn(words, str(stop.exception))
        for path in self.file("").rglob("*"):
            if path.is_file():
                self.assertNotRegex(path.read_text(), r"\b(PROJECT|JOB)\b")

    def test_values_are_set_in_place(self):
        text = "a:  # keep\n  b: 000   # this too\n  c: {\"x/y\": '0', z: 1}\n"
        self.assertEqual(submit.set_values(text, {("a", "b"): "ff", ("a", "c", "x/y"): "e"}),
                         'a:  # keep\n  b: "ff"   # this too\n  c: {"x/y": "e", z: 1}\n')


if __name__ == "__main__":
    unittest.main()

"""Offline tests for CI-attested bundle intake. gh is mocked throughout; nothing reaches GitHub."""
import copy
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import yaml

import autoqueue
import ci_bundle
import general_job as job
from test_general_job import BINARY, NAME, issue1_shaped

HERE = Path(__file__).resolve().parent
REPO = "example/modem"
COMMIT = "3" * 40
SIGNER_SHA = "a" * 40
GOOD, EVIL = "e54ff833f1bed16d18f7a1b2d8300d1ba7762a07", "e" * 40       # blobs of build-bundle.yml


def certificate(**changes):
    cert = dict(issuer=ci_bundle.ISSUER,
                buildSignerURI="https://github.com/%s@refs/heads/main" % ci_bundle.SIGNER_WORKFLOW,
                buildSignerDigest=SIGNER_SHA, runnerEnvironment="github-hosted",
                sourceRepositoryURI="https://github.com/" + REPO, sourceRepositoryDigest=COMMIT,
                sourceRepositoryVisibilityAtSigning="public")
    cert.update(changes)
    return cert


class FakeGh:
    """Answers the gh calls ci_bundle makes, and records them."""

    def __init__(self, zip_bytes, cert, sha256, files=None):
        self.zip_bytes, self.cert, self.sha256 = zip_bytes, cert, sha256
        self.files = files
        self.artifacts = [dict(id=5, name="bundle-modem-110-short", size_in_bytes=99, expired=False)]
        self.calls = []
        self.visibility = "public"
        self.signer_blob = GOOD
        self.verify_fails = None
        self.results = None

    def __call__(self, *args, into=None):
        self.calls.append(args)
        if args[0] == "api" and "/artifacts?" in args[1]:
            if self.artifacts is None:
                raise ci_bundle.Refused("gh api failed: gh: Not Found (HTTP 404)")
            return json.dumps(dict(total_count=len(self.artifacts), artifacts=self.artifacts))
        if args[0] == "api" and args[1].endswith("/zip"):
            with zipfile.ZipFile(into, "w") as z:
                for rel, data in (self.files or {"wid0.zip": self.zip_bytes}).items():
                    z.writestr(rel, data)
            return ""
        if args[0] == "api" and args[1].startswith("repos/" + ci_bundle.SIGNER_REPO + "/contents/"):
            return json.dumps(dict(type="file", sha=self.signer_blob))
        if args[0] == "api":
            return json.dumps(dict(visibility=self.visibility, private=self.visibility != "public"))
        if args[:2] == ("attestation", "verify"):
            if self.verify_fails:
                raise ci_bundle.Refused("gh attestation verify failed: " + self.verify_fails)
            if self.results is not None:
                return json.dumps(self.results)
            return json.dumps([dict(verificationResult=dict(
                signature=dict(certificate=self.cert),
                statement=dict(subject=[dict(name="wid0.zip", digest=dict(sha256=self.sha256))])))])
        raise AssertionError("unexpected gh call %r" % (args,))

    def verbs(self):
        return [c[:2] for c in self.calls]


class Intake(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        bundle = self.root / "bundle.zip"
        with zipfile.ZipFile(bundle, "w") as z:
            z.writestr("build/m110_tx", BINARY)
            z.writestr("verify_task.py", "raise SystemExit(0)\n")
            z.writestr("conformance/run_line.py", "print('ok')\n")
        self.zip = bundle.read_bytes()
        self.sha = hashlib.sha256(self.zip).hexdigest()
        self.spec = issue1_shaped()
        self.spec["bundle"]["sha256"] = self.sha
        self.register(self.spec)
        self.gh = FakeGh(self.zip, certificate(), self.sha)
        p = patch.object(ci_bundle, "gh", self.gh)
        p.start()
        self.addCleanup(p.stop)
        self.scratch = self.root / "scratch"
        self.scratch.mkdir()

    def register(self, spec):
        raw = yaml.safe_dump(spec, sort_keys=False).encode()
        folder = self.root / "workloads" / NAME
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "job.yaml").write_bytes(raw)
        for target, value in (("WORKLOADS", self.root / "workloads"), ("STORE", self.root / "store"),
                              ("REGISTRY", {NAME: hashlib.sha256(raw).hexdigest()})):
            p = patch.object(job, target, value)
            p.start()
            self.addCleanup(p.stop)

    def fetch(self, run="123456"):
        return ci_bundle.fetch(NAME, run, scratch=self.scratch)

    def stored(self):
        return job.bundle_path(NAME, self.spec)

    def refused(self, fragment, run="123456"):
        with self.assertRaises(ci_bundle.Refused) as caught:
            self.fetch(run)
        self.assertIn(fragment, str(caught.exception))
        self.assertFalse(self.stored().exists(), "a refused bundle must not be staged")
        self.assertEqual(list(self.scratch.iterdir()), [], "the download folder is removed")
        return caught.exception

    def test_good_attestation_stages_the_bundle(self):
        self.assertEqual(self.fetch(), self.sha)
        self.assertEqual(self.stored().read_bytes(), self.zip)
        self.assertEqual(list(self.scratch.iterdir()), [])
        verify = next(c for c in self.gh.calls if c[:2] == ("attestation", "verify"))
        flags = dict(zip(verify[3::2], verify[4::2]))
        self.assertEqual(flags["--repo"], REPO)
        self.assertEqual(flags["--signer-workflow"], ci_bundle.SIGNER_WORKFLOW)
        self.assertEqual(flags["--source-digest"], COMMIT)
        self.assertEqual(flags["--cert-oidc-issuer"], ci_bundle.ISSUER)
        self.assertIn("--deny-self-hosted-runners", verify)
        self.assertIn(("api", "repos/example/modem/actions/runs/123456/artifacts?per_page=100&name=bundle-modem-110-short"), self.gh.calls)
        self.assertIn(("api", "repos/example/modem/actions/artifacts/5/zip"), self.gh.calls)
        asked = [c for c in self.gh.calls if "/contents/" in c[1]]
        self.assertEqual(asked, [("api", "repos/%s/contents/%s?ref=%s" % (ci_bundle.SIGNER_REPO, ci_bundle.SIGNER_PATH, SIGNER_SHA))])

    def test_run_url_of_the_source_repository(self):
        self.assertEqual(self.fetch("https://github.com/example/modem/actions/runs/987/job/1"), self.sha)
        self.assertTrue([c for c in self.gh.calls if "/actions/runs/987/artifacts" in c[1]])

    def test_run_url_of_another_repository_is_refused(self):
        self.refused("run is of other/modem", "https://github.com/other/modem/actions/runs/987")
        self.assertFalse(self.downloads())

    def test_wrong_signer_workflow(self):
        self.gh.cert = certificate(buildSignerURI="https://github.com/example/modem/.github/workflows/build.yml@refs/heads/main")
        self.refused("signer workflow is https://github.com/example/modem/.github/workflows/build.yml")

    def test_signer_workflow_of_a_fork(self):
        self.gh.cert = certificate(buildSignerURI="https://github.com/fork/greybeard-pi-cluster/%s@refs/heads/main"
                                   % ci_bundle.SIGNER_PATH)
        self.refused("signer workflow is")

    def test_a_signer_workflow_that_is_not_a_known_version(self):
        for blob in (EVIL, None):
            self.gh.signer_blob = blob
            self.refused("is not a version that the controller knows")

    def test_obtain_verifies_without_a_registration_and_stages_nothing(self):
        with patch.object(job, "REGISTRY", {}):
            path, cert = ci_bundle.obtain(NAME, self.spec, "123456", self.scratch)
        self.assertEqual((path.read_bytes(), cert["buildSignerDigest"]), (self.zip, SIGNER_SHA))
        self.assertFalse(self.stored().exists())

    def test_one_more_condition_on_the_certificate(self):
        seen = []
        with self.assertRaisesRegex(ci_bundle.Refused, "not this caller"):
            ci_bundle.obtain(NAME, self.spec, "123456", self.scratch, also=lambda cert: seen.append(cert) or "not this caller")
        self.assertEqual(len(seen), 1)

    def test_wrong_source_commit(self):
        self.gh.cert = certificate(sourceRepositoryDigest="4" * 40)
        self.refused("attested source commit is " + "4" * 40)

    def test_wrong_source_repository(self):
        self.gh.cert = certificate(sourceRepositoryURI="https://github.com/other/modem")
        self.refused("attested source repository")

    def test_self_hosted_runner(self):
        self.gh.cert = certificate(runnerEnvironment="self-hosted")
        self.refused("GitHub-hosted")

    def test_private_at_signing(self):
        self.gh.cert = certificate(sourceRepositoryVisibilityAtSigning="private")
        self.refused("not public when the bundle was signed")

    def test_subject_is_not_the_bundle(self):
        self.gh.sha256 = "f" * 64
        self.refused("subject")

    def test_hash_mismatch(self):
        self.gh.zip_bytes = self.zip + b"tampered"
        error = self.refused("differs from the job file's bundle.sha256")
        self.assertIn(self.sha, str(error))
        self.assertNotIn(("attestation", "verify"), self.gh.verbs())

    def test_missing_attestation(self):
        self.gh.verify_fails = "no attestations found for subject"
        self.refused("no attestations found")

    def test_empty_attestation_list(self):
        self.gh.results = []
        self.refused("no attestation verified")

    def test_one_good_attestation_among_others(self):
        bad = dict(verificationResult=dict(signature=dict(certificate=certificate(sourceRepositoryDigest="4" * 40)),
                                           statement=dict(subject=[dict(digest=dict(sha256=self.sha))])))
        good = copy.deepcopy(bad)
        good["verificationResult"]["signature"]["certificate"] = certificate()
        self.gh.results = [bad, good]
        self.assertEqual(self.fetch(), self.sha)

    def test_artifact_must_hold_one_zip(self):
        self.gh.files = {"a.zip": self.zip, "b.zip": self.zip}
        self.refused("exactly one .zip")

    def test_an_artifact_that_is_missing_expired_or_of_no_run(self):
        row = self.gh.artifacts[0]
        for rows, why in (([], "holds no artifact"), ([dict(row, expired=True)], "has expired"), (None, "run does not exist")):
            self.gh.artifacts = rows
            self.assertTrue(autoqueue.final(self.refused(why)))
        self.assertFalse(self.downloads())

    def test_the_size_is_known_before_the_download_and_before_the_unpacking(self):
        self.gh.artifacts[0]["size_in_bytes"] = ci_bundle.MAX_ZIP + 1
        self.refused("over 512 MiB")
        self.assertFalse(self.downloads())
        self.gh.artifacts[0]["size_in_bytes"] = 99
        with patch.object(ci_bundle, "MAX_ZIP", len(self.zip) - 1), patch.object(ci_bundle.shutil, "copyfileobj", side_effect=AssertionError("unpacked")):
            self.gh.artifacts[0]["size_in_bytes"] = 1
            self.refused("over 512 MiB")

    def downloads(self):
        return [c for c in self.gh.calls if c[1].endswith("/zip")]

    def test_restricted_in_the_refuse_list(self):
        with patch.object(ci_bundle, "REFUSE", frozenset({NAME})):
            self.refused("restricted")
        self.assertEqual(self.gh.calls, [], "a restricted workload makes no gh call")

    def test_restricted_source_not_on_github(self):
        spec = copy.deepcopy(self.spec)
        spec["source"]["repository"] = "https://git.example.org/private/provider"
        self.register(spec)
        self.refused("cannot come from a public CI build")
        self.assertEqual(self.gh.calls, [])

    def test_restricted_private_repository(self):
        self.gh.visibility = "private"
        self.refused("is not public")
        self.assertFalse(self.downloads())

    def test_unregistered_workload(self):
        with self.assertRaises(ValueError):
            ci_bundle.fetch("other/workload", "1", scratch=self.scratch)
        self.assertEqual(self.gh.calls, [])

    def test_cli_refusal_is_one_clear_line(self):
        self.gh.cert = certificate(sourceRepositoryDigest="4" * 40)
        with self.assertRaises(SystemExit) as caught:
            ci_bundle.main(["fetch", NAME, "--run", "5"])
        self.assertTrue(str(caught.exception.code).startswith("refused: attested source commit"))


class Versions(unittest.TestCase):
    def test_the_present_workflows_are_known_versions(self):
        """This fails when a workflow changes: add its new blob ID to ci_bundle.WORKFLOWS, as a reviewed change."""
        for path, known in ci_bundle.WORKFLOWS.items():
            raw = (HERE.parent / path).read_bytes()
            self.assertIn(hashlib.sha1(b"blob %d\0" % len(raw) + raw).hexdigest(), known, path)

    def test_only_a_known_version_counts_and_an_outage_is_no_answer(self):
        for answer, want in ((dict(type="file", sha=GOOD), True), (dict(type="file", sha=EVIL), False), (dict(type="dir", sha=GOOD), False), ([], False)):
            with patch.object(ci_bundle, "gh", lambda *a, answer=answer: json.dumps(answer)):
                self.assertEqual(ci_bundle.reviewed_version(ci_bundle.SIGNER_PATH, SIGNER_SHA), want)
                self.assertFalse(ci_bundle.reviewed_version(ci_bundle.CALLER_PATH, SIGNER_SHA))
        for text, gone in (("gh api failed: gh: Not Found (HTTP 404)", True), ("gh api failed: HTTP 502", False)):
            with patch.object(ci_bundle, "gh", side_effect=ci_bundle.Refused(text)):
                if gone:
                    self.assertFalse(ci_bundle.reviewed_version(ci_bundle.SIGNER_PATH, SIGNER_SHA))
                else:
                    self.assertRaises(ci_bundle.Refused, ci_bundle.reviewed_version, ci_bundle.SIGNER_PATH, SIGNER_SHA)


class Gh(unittest.TestCase):
    def test_failure_message_never_carries_a_token(self):
        token = "ghp_" + "x" * 36
        done = subprocess.CompletedProcess([], 1, "", "HTTP 401: bad credentials for %s\n" % token)
        with patch.object(ci_bundle.shutil, "which", return_value="/usr/bin/gh"), \
                patch.object(ci_bundle.subprocess, "run", return_value=done) as run:
            with self.assertRaises(ci_bundle.Refused) as caught:
                ci_bundle.gh("attestation", "verify", "x.zip")
        self.assertNotIn(token, str(caught.exception))
        self.assertIn("[redacted]", str(caught.exception))
        self.assertEqual(run.call_args.args[0][0], "/usr/bin/gh")
        self.assertNotIn("GH_DEBUG", run.call_args.kwargs["env"])

    def test_missing_gh(self):
        with patch.object(ci_bundle.shutil, "which", return_value=None):
            self.assertRaises(ci_bundle.Refused, ci_bundle.gh, "api", "x")


class Pins(unittest.TestCase):
    def test_no_pin_list_names_the_intake_tool(self):
        import x86_general
        for files in (job.CODE, job.WORKER, x86_general.PIN_FILES, x86_general.WORKER_FILES):
            self.assertNotIn("ci_bundle.py", files)

    def test_every_reference_workload_is_refused(self):
        refs = {"%s/%s" % (p.parent.name, p.name) for p in (HERE.parent / "workloads").glob("*/*-ref-*")}
        self.assertTrue(refs)
        self.assertLessEqual(refs, ci_bundle.REFUSE)

    def test_the_workflow_pins_every_action_by_commit(self):
        text = (HERE.parent / ci_bundle.SIGNER_PATH).read_text()
        uses = [line.split("uses:", 1)[1].split("#")[0].strip() for line in text.splitlines() if "uses:" in line]
        self.assertTrue(uses)
        for ref in uses:
            self.assertRegex(ref, r"^[a-z0-9-]+/[a-z0-9-]+@[0-9a-f]{40}$")
        flow = yaml.safe_load(text)
        call = flow[True]["workflow_call"]  # PyYAML reads the bare key `on` as True.
        self.assertTrue({"job-name", "architecture", "source-commit", "bundle"} <= set(call["inputs"]))
        self.assertEqual(flow["jobs"]["attest"]["permissions"],
                         {"contents": "read", "id-token": "write", "attestations": "write"})


if __name__ == "__main__":
    unittest.main()

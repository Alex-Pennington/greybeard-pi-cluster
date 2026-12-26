"""Intake of a public workload bundle built and attested by GitHub CI.

    python3 -B provision/ci_bundle.py fetch PROJECT/JOB --run URL|ID [--artifact NAME]

Alex, 2026-12-22: public workload bundles are trusted on a signed GitHub CI build, with no local
rebuild; restricted builds stay local. This tool is the cluster side of that. For a registered
workload it downloads the artifact of one run of the submitting repository, checks the ZIP's
SHA-256 against the job file's bundle.sha256, verifies the GitHub build provenance attestation
with `gh attestation verify`, and requires that

- the signer workflow is this repository's .github/workflows/build-bundle.yml on a GitHub-hosted
  runner, and that file at the signer commit is, byte for byte, a version that GitHub main itself has
  carried (`carried`). A signer commit that is merely on main is not enough: every commit of a merged
  branch is on main, so a branch could change the workflow, sign with it and change it back;
- the attested source repository and commit are the job file's source.repository and
  source.git_commit, and the source repository was public when it was signed;

and only then stages the ZIP with general_job.stage, which checks the bundle and binary pins again.
`obtain` is all of that without the staging, for the review of a job that is not registered yet
(reviewer.py). Any mismatch refuses with the reason and stages nothing. A restricted workload (REFUSE, or any job
file whose source is not a public GitHub repository) is refused: it keeps the local reproducible
build and the existing `general_job.py stage`.

It uses gh's own authentication and never reads, sets or prints a token. This file is not in
general_job.CODE or any x86 pin list: it runs once at intake, and the staged bundle's hash is what
the request fingerprint covers.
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

import general_job
from inventory import ROOT

SIGNER_REPO = "Alex-Pennington/greybeard-pi-cluster"
SIGNER_PATH = ".github/workflows/build-bundle.yml"
SIGNER_WORKFLOW = SIGNER_REPO + "/" + SIGNER_PATH
SIGNER_REF = "refs/ci-bundle/main"      # GitHub main as this file fetched it; nothing else writes it
ISSUER = "https://token.actions.githubusercontent.com"
# Restricted workloads: their bundles hold the separately authorized Brain reference provider kit
# and are built locally from a private input. They never take CI intake, whatever their job file says.
REFUSE = frozenset({"mars-suite/m110a-study-ref-arm64", "mars-suite/m110a-study-ref-x86",
                    "mars-suite/m110a-study-ref-fix-arm64", "mars-suite/m110a-study-ref-fix-x86",
                    "mars-suite/m110a-study-ref-six-arm64", "mars-suite/m110a-study-ref-six-x86"})
REPO = re.compile(r"https://github\.com/([A-Za-z0-9-]+/[A-Za-z0-9._-]+?)(?:\.git)?/?")
RUN_URL = re.compile(r"https://github\.com/([A-Za-z0-9-]+/[A-Za-z0-9._-]+)/actions/runs/([0-9]+)(?:/.*)?")
HEX40, HEX64 = re.compile(r"[0-9a-f]{40}"), re.compile(r"[0-9a-f]{64}")
SECRET = re.compile(r"(gh[pousr]_[A-Za-z0-9_]{8,}|github_pat_[A-Za-z0-9_]{8,})")
MAX_ZIP = 512 << 20


class Refused(ValueError):
    """CI intake refused: nothing was staged."""


def refuse(ok, why):
    if not ok:
        raise Refused(why)


def scrub(text):
    """gh's message for the operator, with anything shaped like a token removed, and short."""
    return SECRET.sub("[redacted]", text or "").strip()[-600:]


def gh(*args):
    """Run gh with its existing authentication. Returns stdout; refuses with gh's (scrubbed) message."""
    exe = shutil.which("gh")
    refuse(exe is not None, "gh is not installed")
    proc = subprocess.run([exe, *args], capture_output=True, text=True, timeout=600,
                          env={k: v for k, v in os.environ.items() if k != "GH_DEBUG"})
    refuse(proc.returncode == 0, "gh %s failed: %s" % (" ".join(args[:2]), scrub(proc.stderr) or "exit %d" % proc.returncode))
    return proc.stdout


def source_repo(spec, name):
    """OWNER/REPO of the job file's public GitHub source, or refuse: CI intake is for public bundles."""
    refuse(name not in REFUSE, "%s is restricted: it keeps the local reproducible build" % name)
    match = REPO.fullmatch(spec["source"]["repository"])
    refuse(match is not None, "source.repository is not a github.com repository, so the bundle "
                              "cannot come from a public CI build")
    refuse(HEX40.fullmatch(spec["source"]["git_commit"]) is not None, "source.git_commit is not a full commit")
    return match.group(1)


def run_id(run, repo):
    """The run ID, from a run URL (which must be of the source repository) or a bare ID."""
    if run.isdigit():
        return run
    match = RUN_URL.fullmatch(run)
    refuse(match is not None, "--run is neither a run ID nor a https://github.com/OWNER/REPO/actions/runs/ID URL")
    refuse(match.group(1).lower() == repo.lower(),
           "run is of %s, but the job file's source repository is %s" % (match.group(1), repo))
    return match.group(2)


def public(repo):
    info = json.loads(gh("api", "repos/" + repo))
    refuse(info.get("visibility") == "public" and info.get("private") is False,
           "%s is not public: a restricted bundle keeps the local reproducible build" % repo)


def download(repo, rid, artifact, into):
    """Download one artifact into an empty directory; it must hold exactly one regular ZIP."""
    gh("run", "download", rid, "--repo", repo, "--name", artifact, "--dir", str(into))
    found = []
    for root, dirs, files in os.walk(into):
        for entry in dirs + files:
            path = Path(root) / entry
            refuse(not path.is_symlink(), "artifact holds a symbolic link")
            if path.is_file():
                found.append(path)
    refuse(len(found) == 1 and found[0].suffix == ".zip",
           "artifact %s must hold exactly one .zip, found %d file(s)" % (artifact, len(found)))
    refuse(found[0].stat().st_size <= MAX_ZIP, "artifact ZIP is over 512 MiB")
    return found[0]


def git(*args, root=None):
    """Read-only git in the controller's checkout, except for the fetch to SIGNER_REF."""
    done = subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "-C", str(root or ROOT), *args],
                          capture_output=True, text=True, timeout=180, check=False,
                          env=dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0", LC_ALL="C"))
    # autoqueue.final takes a message that starts with "gh " for an outage, not for a finding.
    refuse(done.returncode == 0, "gh or git could not be asked for main: git %s exit %d" % (args[0], done.returncode))
    return done.stdout


def versions(path, ref, root=None):
    """The blob IDs that `path` has had on the first-parent history of `ref`: what main itself carried after each
    push or merge, without the commits inside a merged branch."""
    out = git("log", "--first-parent", "--diff-merges=first-parent", "--raw", "--no-abbrev", "--no-renames",
              "--format=", ref, "--", path, root=root)
    rows = [line.split() for line in out.splitlines() if line.startswith(":")]
    return {row[3] for row in rows if row[1] == "100644" and row[3].strip("0")}


def main_versions(path):
    """versions() on GitHub main as it is now."""
    git("fetch", "--quiet", "--no-tags", "--no-write-fetch-head", "--refmap=", "https://github.com/%s.git" % SIGNER_REPO,
        "+refs/heads/main:" + SIGNER_REF)
    return versions(path, SIGNER_REF)


def blob_at(path, commit):
    """The blob ID of a file of this repository at a commit, from GitHub."""
    info = json.loads(gh("api", "repos/%s/contents/%s?ref=%s" % (SIGNER_REPO, path, commit)))
    return info.get("sha") if isinstance(info, dict) and info.get("type") == "file" else None


def carried(path, commit):
    """True when `path` at `commit` is a version that GitHub main has carried."""
    blob = blob_at(path, commit)
    return bool(blob) and blob in main_versions(path)


def check(result, sha256, repo, commit):
    """Why one verified attestation does not fit the job file, or None when it does."""
    vr = result.get("verificationResult") or {}
    cert = (vr.get("signature") or {}).get("certificate") or {}
    subjects = (vr.get("statement") or {}).get("subject") or []
    if not any((s.get("digest") or {}).get("sha256") == sha256 for s in subjects):
        return "attestation subject is not the bundle's SHA-256"
    if cert.get("issuer") != ISSUER:
        return "attestation was not issued by GitHub Actions"
    signer = cert.get("buildSignerURI") or ""
    if signer.split("@", 1)[0] != "https://github.com/" + SIGNER_WORKFLOW:
        return "signer workflow is %s, not %s" % (signer.split("@", 1)[0] or "absent", SIGNER_WORKFLOW)
    digest = cert.get("buildSignerDigest") or ""
    if not HEX40.fullmatch(digest):
        return "signer workflow commit is absent"
    if cert.get("runnerEnvironment") != "github-hosted":
        return "bundle was not built on a GitHub-hosted runner"
    if (cert.get("sourceRepositoryURI") or "").lower() != ("https://github.com/" + repo).lower():
        return "attested source repository is %s, not %s" % (cert.get("sourceRepositoryURI"), repo)
    if cert.get("sourceRepositoryDigest") != commit:
        return "attested source commit is %s, not the pinned %s" % (cert.get("sourceRepositoryDigest"), commit)
    if cert.get("sourceRepositoryVisibilityAtSigning") != "public":
        return "source repository was not public when the bundle was signed"
    if not carried(SIGNER_PATH, digest):
        return "%s at the signer commit %s is not a version that main of %s has carried" % (SIGNER_PATH, digest, SIGNER_REPO)
    return None


def attested(zip_path, sha256, repo, commit, also=None):
    """Verify the attestation with gh and the fields gh does not check; refuse unless one fits. `also` may give one more
    reason against a certificate that otherwise fits."""
    out = gh("attestation", "verify", str(zip_path), "--repo", repo,
             "--signer-workflow", SIGNER_WORKFLOW, "--source-digest", commit,
             "--cert-oidc-issuer", ISSUER, "--deny-self-hosted-runners", "--format", "json")
    try:
        results = json.loads(out)
    except ValueError:
        raise Refused("gh attestation verify returned no JSON") from None
    results = [r for r in results if isinstance(r, dict)] if isinstance(results, list) else []
    refuse(results, "no attestation verified for the bundle")
    reasons = [check(r, sha256, repo, commit) for r in results]
    if also:
        reasons = [why or also(r["verificationResult"]["signature"]["certificate"]) for why, r in zip(reasons, results)]
    refuse(None in reasons, next((r for r in reasons if r), ""))
    return results[reasons.index(None)]["verificationResult"]["signature"]["certificate"]


def obtain(name, spec, run, folder, artifact=None, also=None):
    """Download the bundle of a job file into the empty directory `folder` and verify it. Returns (the ZIP, the
    certificate that fits). Stages nothing and needs no registration."""
    repo = source_repo(spec, name)
    commit, want = spec["source"]["git_commit"], spec["bundle"]["sha256"]
    rid = run_id(run, repo)
    public(repo)
    into = Path(folder) / "artifact"
    into.mkdir()
    zip_path = download(repo, rid, artifact or "bundle-" + spec["job_name"], into)
    got = general_job.digest(zip_path)
    refuse(got == want, "bundle SHA-256 %s differs from the job file's bundle.sha256 %s" % (got, want))
    return zip_path, attested(zip_path, want, repo, commit, also)


def fetch(name, run, artifact=None, scratch=None):
    """Download, verify and stage one registered workload's CI bundle. Returns the staged SHA-256."""
    spec, _ = general_job.approved(name)
    folder = Path(tempfile.mkdtemp(prefix="ci-bundle-", dir=scratch))
    try:
        zip_path, cert = obtain(name, spec, run, folder, artifact)
        staged = general_job.stage(name, zip_path)
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    print("verified: %s from %s@%s, signer %s@%s" % (
        name, source_repo(spec, name), spec["source"]["git_commit"], SIGNER_WORKFLOW, cert["buildSignerDigest"]),
          file=sys.stderr)
    return staged


def main(argv=None):
    parser = argparse.ArgumentParser(prog="ci_bundle.py", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="verb", required=True)
    f = sub.add_parser("fetch", help="download, verify and stage a CI-attested public bundle")
    f.add_argument("name", metavar="PROJECT/JOB")
    f.add_argument("--run", required=True, help="workflow run URL or ID in the source repository")
    f.add_argument("--artifact", help="artifact name (default bundle-JOB_NAME)")
    args = parser.parse_args(argv)
    os.umask(0o077)
    try:
        print(fetch(args.name, args.run, args.artifact))
    except (Refused, ValueError) as error:
        sys.exit("refused: %s" % error)


if __name__ == "__main__":
    main()

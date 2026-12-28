"""Intake of a public workload bundle built and attested by GitHub CI.

    python3 -B provision/ci_bundle.py fetch PROJECT/JOB --run URL|ID [--artifact NAME]

Alex, 2026-12-22: public workload bundles are trusted on a signed GitHub CI build, with no local
rebuild; restricted builds stay local. This tool is the cluster side of that. For a registered
workload it downloads the artifact of one run of the submitting repository, checks the ZIP's
SHA-256 against the job file's bundle.sha256, verifies the GitHub build provenance attestation
with `gh attestation verify`, and requires that

- the signer workflow is this repository's .github/workflows/build-bundle.yml on a GitHub-hosted
  runner, and that file at the signer commit is, byte for byte, one of the reviewed versions listed here
  (WORKFLOWS). A signer commit that is merely on main is not enough: every commit of a merged branch is on
  main, so a branch could change the workflow, sign with it and change it back;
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
import urllib.parse
import zipfile
import zlib

import general_job

SIGNER_REPO = "Alex-Pennington/greybeard-pi-cluster"
SIGNER_PATH = ".github/workflows/build-bundle.yml"
SIGNER_WORKFLOW = SIGNER_REPO + "/" + SIGNER_PATH
CALLER_PATH = ".github/workflows/cluster-job.yml"
# The blob IDs of the workflows whose builds are taken: every version that main has carried, and the present one.
# Changing a workflow means adding its new ID here (git rev-parse HEAD:PATH), so it is a reviewed change of
# controller code. Keep the old ones while bundles that they built are still in use. A test compares the files.
WORKFLOWS = {
    SIGNER_PATH: frozenset({"e54ff833f1bed16d18f7a1b2d8300d1ba7762a07"}),
    CALLER_PATH: frozenset({"0313ed2032ad992b247b0ce151e05d46987ccd0b"}),
}
ISSUER = "https://token.actions.githubusercontent.com"
# Restricted workloads: their bundles hold the separately authorized Brain reference provider kit
# and are built locally from a private input. They never take CI intake, whatever their job file says.
REFUSE = frozenset({"mars-suite/m110a-study-ref-arm64", "mars-suite/m110a-study-ref-x86",
                    "mars-suite/m110a-study-ref-fix-arm64", "mars-suite/m110a-study-ref-fix-x86",
                    "mars-suite/m110a-study-ref-six-arm64", "mars-suite/m110a-study-ref-six-x86",
                    "mars-suite/m110a-upgrade-ref-arm64", "mars-suite/m110a-upgrade-ref-x86"})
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


def gh(*args, into=None):
    """Run gh with its existing authentication. Returns stdout, or writes it to the file `into`; refuses with gh's
    (scrubbed) message."""
    exe = shutil.which("gh")
    refuse(exe is not None, "gh is not installed")
    env = {k: v for k, v in os.environ.items() if k != "GH_DEBUG"}
    if into:
        with open(into, "wb") as out:
            proc = subprocess.run([exe, *args], stdout=out, stderr=subprocess.PIPE, text=True, timeout=600, env=env)
    else:
        proc = subprocess.run([exe, *args], capture_output=True, text=True, timeout=600, env=env)
    refuse(proc.returncode == 0, "gh %s failed: %s" % (" ".join(args[:2]), scrub(proc.stderr) or "exit %d" % proc.returncode))
    return proc.stdout


def ask(path):
    """GitHub's answer about one thing, or None when GitHub says that there is no such thing."""
    try:
        return json.loads(gh("api", path))
    except Refused as error:
        if re.search(r"\(HTTP (?:404|409|422)\)", str(error)):
            return None
        raise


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
    info = ask("repos/" + repo) or {}
    refuse(info.get("visibility") == "public" and info.get("private") is False,
           "%s is not public or does not exist: a restricted bundle keeps the local reproducible build" % repo)


def download(repo, rid, artifact, into):
    """Download one artifact into an empty directory; it must hold exactly one ZIP. GitHub says how large it is
    before a byte is fetched, and the ZIP inside is measured before it is unpacked."""
    found = ask("repos/%s/actions/runs/%s/artifacts?per_page=100&name=%s" % (repo, rid, urllib.parse.quote(artifact, safe="")))
    refuse(found is not None, "the build run does not exist")
    rows = [r for r in found["artifacts"] if r["name"] == artifact and not r["expired"]]
    refuse(rows, "the build run holds no artifact %s, or it has expired" % artifact)
    row = max(rows, key=lambda r: r["id"])
    refuse(row["size_in_bytes"] <= MAX_ZIP, "artifact %s is over 512 MiB" % artifact)
    outer, inner = into / "artifact", into / "bundle.zip"
    gh("api", "repos/%s/actions/artifacts/%d/zip" % (repo, row["id"]), into=outer)
    try:
        with zipfile.ZipFile(outer) as z:
            files = z.infolist()
            refuse(len(files) == 1 and files[0].filename.endswith(".zip"),
                   "artifact %s must hold exactly one .zip, found %d file(s)" % (artifact, len(files)))
            refuse(files[0].file_size <= MAX_ZIP, "artifact ZIP is over 512 MiB")
            with z.open(files[0]) as source, open(inner, "wb") as out:
                shutil.copyfileobj(source, out)     # reads no more than file_size
    except (zipfile.BadZipFile, zlib.error, EOFError):
        raise Refused("gh gave a damaged artifact") from None       # an outage, not a finding: autoqueue.final
    outer.unlink()
    return inner


def reviewed_version(path, commit):
    """True when the workflow `path` of this repository was one of its reviewed versions at a commit."""
    info = ask("repos/%s/contents/%s?ref=%s" % (SIGNER_REPO, path, commit))
    return isinstance(info, dict) and info.get("type") == "file" and info.get("sha") in WORKFLOWS[path]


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
    if not reviewed_version(SIGNER_PATH, digest):
        return "%s at the signer commit %s is not a version that the controller knows" % (SIGNER_PATH, digest)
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

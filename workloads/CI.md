# CI-attested bundles

A public workload bundle can be built by GitHub CI instead of on the submitter's host. The cluster then stages it after checking its build provenance, with no local rebuild (Alex, 2026-12-22). Restricted bundles, such as the reference jobs that carry the separately authorized Brain provider kit, never use this route: they keep the local reproducible build. See [MANAGEMENT.md, Intake: CI-attested bundles](../MANAGEMENT.md#intake-ci-attested-bundles) for what the reviewer does.

## What the workflow does

[`.github/workflows/build-bundle.yml`](../.github/workflows/build-bundle.yml) in this repository is a reusable workflow. A submitting project calls it with `workflow_call`.

1. It checks the inputs. `source-commit` must equal the commit the run was started on (`github.sha`), because the provenance records that commit as the source digest.
2. It builds the bundle twice, on two fresh GitHub-hosted VMs: `ubuntu-24.04` for x86_64 and native `ubuntu-24.04-arm` for arm64. Pass 2 checks out at a different, deeper path and under a different time zone. Both passes get `SOURCE_DATE_EPOCH` set to the commit time.
3. It fails unless the two ZIPs are byte-identical. This replaces the cluster's local determinism check, which once caught a `__FILE__` path baked into a binary.
4. It attests the ZIP with `actions/attest-build-provenance`. The signed provenance names this workflow and its commit as the signer, and the caller's repository and commit as the source.
5. It uploads the ZIP as the artifact `bundle-<job-name>` and writes its SHA-256 to the run summary and the `sha256` output. The artifact is kept for `retention-days`, at least 30.

Every third-party action is pinned by full commit SHA.

## Inputs

| Input | Required | Meaning |
|---|---|---|
| `job-name` | yes | The manifest's `job_name`. The artifact is `bundle-<job-name>`. |
| `architecture` | yes | The manifest's `build.architecture`: `x86_64` or `arm64`. |
| `source-commit` | yes | The manifest's `source.git_commit`. It must equal the run's commit. |
| `bundle` | yes | Path of the ZIP relative to the output directory `$OUT`, for example `wid0.zip`. |
| `build-command` | one of these two | Bash command. `$SRC` is the checkout and `$OUT` an empty output directory. It runs from `working-directory`. With a `dockerfile` it runs inside the built image, with the checkout read-only at `/src` and `$OUT` at `/out`. |
| `dockerfile` | one of these two | Dockerfile path in the checkout. Without a `build-command`, its final stage is exported to `$OUT` (`docker buildx build --output type=local`). Built with `--no-cache --pull`. |
| `working-directory` | no, `.` | Checkout directory the build command starts in. |
| `docker-context` | no, `.` | Docker build context in the checkout. |
| `docker-target` | no | Docker build stage. |
| `retention-days` | no, `30` | Artifact retention, 30 to 90. |

Outputs: `sha256` (the ZIP's SHA-256) and `artifact` (its name).

## Requirements on the caller

- **Run on the pinned commit.** `github.sha` must be the manifest's `source.git_commit`, so start the run on a tag at that commit (`workflow_dispatch` on the tag, or a `push` of the tag). The caller workflow file must therefore already be in that commit. A manifest pinned to an older commit without it needs a new pin.
- **Public repository.** The cluster refuses a source repository that is not public, or was not public when the bundle was signed.
- **Permissions.** The calling job must grant `contents: read`, `id-token: write` and `attestations: write`. A called workflow cannot hold more than its caller grants.
- **Pin the reusable workflow** by a commit of this repository's `main`. The cluster accepts only a signer commit that is on `main`.
- **The manifest's `bundle.sha256` is the CI hash.** If the CI ZIP differs from a bundle built earlier elsewhere, re-pin the manifest to the CI hash in the submission pull request.
- **No secrets.** The build is of public source. Pass none.

## Example caller (mARScom-modem, WID 0 integrity)

`.github/workflows/cluster-bundle.yml` in the submitting repository. The Dockerfile here is illustrative: the project supplies the build environment its README names (Debian, GCC 14.2, glibc 2.41).

```yaml
name: cluster-bundle
on:
  workflow_dispatch:   # Start it on the tag at the manifest's pinned commit.
jobs:
  wid0-x86:
    permissions:
      contents: read
      id-token: write
      attestations: write
    uses: Alex-Pennington/greybeard-pi-cluster/.github/workflows/build-bundle.yml@<40-hex commit on main>
    with:
      job-name: wid0-integrity-x86
      architecture: x86_64
      source-commit: ${{ github.sha }}
      dockerfile: tests/wid0_integrity/Dockerfile
      build-command: >-
        cd "$OUT" && python3 "$SRC/tests/wid0_integrity/generate.py" "$SRC" --panel &&
        python3 "$SRC/tests/wid0_integrity/bundle.py"
      bundle: wid0.zip
```

`source-commit: ${{ github.sha }}` is the simplest form. Write the pinned commit itself to make the run fail when it is started anywhere else. For the arm64 manifest add a second job with `job-name: wid0-integrity-arm64` and `architecture: arm64`. A workload in this repository calls the same file with a relative `uses: ./.github/workflows/build-bundle.yml`. Its manifest's `source.repository` is then this repository, because the attested source is the caller.

## Handing it to the cluster

Post the run URL and the SHA-256 from its summary on the submission pull request or issue. The cluster agent fetches and verifies it with:

```sh
python3 -B provision/ci_bundle.py fetch PROJECT/JOB --run https://github.com/OWNER/REPO/actions/runs/ID
```

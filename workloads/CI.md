# Build a job in another public repository

[Submit a job](README.md) is the guide. This page holds one detail of it: a job whose source is another public repository on GitHub. A job whose source is in this repository needs nothing from here.

The other repository runs this repository's shared workflow, [`cluster-job.yml`](../.github/workflows/cluster-job.yml). It reads `workloads/PROJECT/JOB/job.yaml` from your branch here, runs `build.command` in the other repository, and measures the result. GitHub signs which repository, commit and workflow made the bundle, and the cluster checks that signature. So there is no hash to copy.

## The workflow to copy

Put this in the other repository as `.github/workflows/cluster-job.yml`:

```yaml
name: cluster-job
on:
  workflow_dispatch:
    inputs:
      job: {description: PROJECT/JOB, required: true}
      cluster-ref: {description: The branch of greybeard-pi-cluster that holds the job, required: true}
jobs:
  cluster-job:
    permissions:
      actions: read
      attestations: write
      contents: read
      id-token: write
    uses: Alex-Pennington/greybeard-pi-cluster/.github/workflows/cluster-job.yml@main
    with:
      job: ${{ inputs.job }}
      cluster-ref: ${{ inputs.cluster-ref }}
```

GitHub offers a workflow for a manual start only when the file is also on the default branch.

**From a cloud session** that cannot start a workflow, let a push start it. Replace everything from `on:` to `jobs:` by a push trigger, and write the two values into the file:

```yaml
on:
  push:
    branches: ["claude/**"]        # or tags: ["cluster-*"]
```

```yaml
    with:
      job: PROJECT/JOB
      cluster-ref: YOUR_BRANCH_IN_GREYBEARD_PI_CLUSTER
```

Do step 1 below first, then push the commit to build. This works from any branch, without the file on the default branch.

## Run it

1. `python3 -B provision/submit.py PROJECT/JOB` in your clone of this repository. It checks the job, pushes the branch and prints `job` and `cluster-ref`.
2. Start the workflow on a branch or tag of the other repository whose head is the commit to build:
   `gh workflow run cluster-job.yml --repo OWNER/REPO --ref BRANCH -f job=PROJECT/JOB -f cluster-ref=YOUR_BRANCH`
3. `python3 -B provision/submit.py --run https://github.com/OWNER/REPO/actions/runs/ID PROJECT/JOB`

The command takes the commit, the hashes and the measurement from the run. The review reads the source at that commit, so `submission.json` need not list the other repository.

After a change to the job folder, other than to its README, do all three steps again.

## Rules

- **The repository is public**, when the bundle is built and when the cluster checks it.
- **One job at a time.** Submit each job of another repository with its own command and run.
- **The build starts from the commit of the run.** That commit becomes `source.git_commit`. The workflow file must be in it.
- **`build.command` starts in the root of the other repository.** `$SRC` is that checkout and `$OUT` the empty folder for `JOB.zip`. Nothing from the job folder here is there, so the task and the verifier must be in the other repository too.
- **Pass no secrets.** The build needs none.
- **Give the four permissions.** A called workflow cannot have more than its caller, and GitHub does not start the run without them.

[`build-bundle.yml`](../.github/workflows/build-bundle.yml) does the building inside `cluster-job.yml`: twice on fresh machines, then a comparison, a signature and an upload that is kept for 90 days. Calling it directly builds a bundle but measures nothing, and `submit.py` does not take such a run.

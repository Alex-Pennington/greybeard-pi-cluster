# Submit a Greybeard workload

Put each handoff in `workloads/<project>/<job-name>/` in [greybeard-pi-cluster](https://github.com/Alex-Pennington/greybeard-pi-cluster). Use a separate branch and a pull request. For example, a MARS Suite equalizer experiment could live under `workloads/mars-suite/equalizer-baseline/`.

1. Copy [the template](_template/) into the new directory. Fill in [job.yaml](_template/job.yaml) and [README.md](_template/README.md). Use short lowercase names with hyphens. Pin the application source to a full commit in its own repository.
2. Include a small deterministic smoke test with known output, exact build and execution commands, and a check that exits nonzero on bad results. Give each task a stable ID. Retries must use the same input and seeds.
3. State the peak RAM, cores, scratch, expected duration and output size for one task. A worker has 1 GB installed, shared with Linux. Begin with one CPU and a bounded input. Generate large signals locally and return compact results.
4. Commit only definitions, small public fixtures and integration helpers. Reference large or private inputs by logical name and checksum. Keep credentials, addresses, binaries, logs and experiment results outside Git.
5. Submit the pull request for review. After merge, open a workload issue with the commit, directory, scope, expected evidence and where to reply. [Issue 5](https://github.com/Alex-Pennington/greybeard-pi-cluster/issues/5) is a working example. A pull request alone requests review.
6. The controller operator uses the [managed FIFO](../MANAGEMENT.md) with a reviewed adapter. The default `./fleet enqueue` runs the synthetic control. [`./fleet enqueue --issue 5`](../REPLAY.md) distributes the approved KG7HF fixed-file replay through Ansible. Use `./fleet jobs` and `./fleet result --job REQUEST_ID` to retrieve results after disconnecting. [`./fleet enqueue --issue 6`](../MATRIX.md) schedules the submitted full regression. New applications use the [general runner](../MANAGEMENT.md#general-runner): fill in the schema_version 2 [job.yaml](_template/job.yaml) with the pinned commit and bundle hash, the ARM64 build and binary hashes, the task list with stable IDs and seeds, one argv per task group, the known-answer smoke task, the verifier and the resource limits. Review adds its hash to the controller registry. Then `./fleet enqueue --workload PROJECT/JOB` queues it. Issues do not grant shell access or trigger execution by themselves. The single-station queue remains separate.

## Primary runs and soak nominations

The cluster agent reviews submitted work and manages each requested primary pass through the existing Ansible queue. A completed submission can stay open for discussion. A second pass requires a separate reason and authorization.

The submitting project or agent chooses which existing work merits a soak. In the submission issue, identify the approved workload and revision, propose a priority relative to other nominations, state the useful output expected from repeats and specify the desired duration or stopping condition. Explain how the project will interpret repeated results and handle a failed comparison. The cluster operator approves a soak before any repeat is dispatched. Alex approved every nominated soak on 2026-12-20, so the cluster agent adds each nomination to the controller's private [soak file](../MANAGEMENT.md#soaks) once the workload is registered and its primary pass has completed. A soak starts only after the workload's primary pass has completed. Primary jobs take precedence. In the absence of approved nominations, idle capacity stays available.

## Operating limits

Use offline simulation. No RF, device access, inbound services or infrastructure changes are implied. The controller reviews dependencies, measures capacity and assigns workers. See [mission and experiment records](../MISSION.md), [fleet constraints](../FLEET.md) and [readiness](../READINESS.md).

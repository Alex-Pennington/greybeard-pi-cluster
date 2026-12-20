# Submit a Greybeard workload

Put each handoff in `workloads/<project>/<job-name>/` in [greybeard-pi-cluster](https://github.com/Alex-Pennington/greybeard-pi-cluster). Use a separate branch and a pull request. For example, a MARS Suite equalizer experiment could live under `workloads/mars-suite/equalizer-baseline/`.

1. Copy [the template](_template/) into the new directory. Fill in [job.yaml](_template/job.yaml) and [README.md](_template/README.md). Use short lowercase names with hyphens. Pin the application source to a full commit in its own repository.
2. Include a small deterministic smoke test with known output, exact build and execution commands, and a check that exits nonzero on bad results. Give each task a stable ID. Retries must use the same input and seeds.
3. State the peak RAM, cores, scratch, expected duration and output size for one task. A worker has 1 GB installed, shared with Linux. Begin with one CPU and a bounded input. Generate large signals locally and return compact results.
4. Commit only definitions, small public fixtures and integration helpers. Reference large or private inputs by logical name and checksum. Keep credentials, addresses, binaries, logs and experiment results outside Git.
5. Send the operator the branch or pull request, commit and workload directory. A handoff requests review. It never starts a job or authorizes a deployment. The [managed fleet](../MANAGEMENT.md) accepts the approved synthetic workload through `./fleet enqueue`. This allows an agent to disconnect and retrieve the report later with `./fleet result --job REQUEST_ID`. A new application requires an explicit reviewed runner. The single-station queue remains separate.

Use offline simulation. No RF, device access, inbound services or infrastructure changes are implied. The controller reviews dependencies, measures capacity and assigns workers. See [mission and experiment records](../MISSION.md), [fleet constraints](../FLEET.md) and [readiness](../READINESS.md).

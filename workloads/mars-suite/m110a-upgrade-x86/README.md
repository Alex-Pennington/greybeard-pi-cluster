# M110A upgrade check on x86_64 · public receivers

> **PENDING PIN.** [job.yaml](job.yaml) holds zero hashes for the upgrade's commit, its two executables and the bundle. It loads and cannot be staged. [One command](../m110a-upgrade/README.md#set-the-pin) sets them.

## Question and scope

Does the upgraded mARScom receiver keep the gains of the four-core study and remove its three faults? This part covers the upgrade's recording receiver (MF) and live receiver (ML) on the 2,996 selected inputs from the `kg7hf` and `mars` transmitters, beside the study's stock and study receivers and KG7HF (KF, KL) on the same audio. This x86_64 job is a cross-check of the ARM64 job: it runs only the inputs of the named, locked, timing and cut-off groups, with the same task IDs, seeds and observations. It cannot pass a goal alone ([which architecture decides](../m110a-upgrade/PROTOCOL.md#which-architecture-decides)). See the [protocol](../m110a-upgrade/PROTOCOL.md) for the groups, the arms and the five pass or fail goals. Offline primary only. One pass. No soak.

## Reproduce one task

[Schema v2 manifest](job.yaml) · Ubuntu 24.04 x86_64 and CPython 3.12 · NumPy 2.2.6 · the study's receivers at their [pins](../m110a-study/pins.json) · the upgrade at the [candidate pin](../m110a-upgrade/up_pins.json).

Build the [public overlay](../m110a-upgrade/README.md#set-the-pin) on the registered `m110a-study-x86` bundle. This package has no licensed reference executable. Then use the [local commands](../m110a-upgrade/README.md#local-qualification) with `JOB=m110a-upgrade-x86`, a fresh attempt directory and a fresh scratch directory.

## Verify the result

Use `qualification` with seed `990001`. KF, KL and each MF and ML arm (`stock`, `short`, `cand`, `off`) must deliver the 64 bytes. `short` and `cand` must show the 2400S technique marker on the correct path, `stock` and `off` must show none. The verifier computes each outcome again from `input.json`, `observations.jsonl` and `receipt.sha256` plus the task exit code. It checks the channel metadata of each simulator and condition pair; white noise from `m110d_chan` is `awgn` with `paths=0`.

A receiver's behaviour is an observation, never a task failure: a miss, a wrong delivery, an unexpected trace marker, refused evidence (`unscored`) and a receiver that failed or reached its 900 s limit (`failed`) are all recorded and the task exits 0. A task fails only when no receiver gave evidence, when the render fails, or when the bundle or runtime is not the pinned one.

## Scale and recover

3,328 primary tasks plus qualification cover 2,996 inputs and 29,240 observations. One CPU, 640 MiB minimum available memory before staging, 512 MiB process-tree RSS ceiling, 320 MiB scratch, 3,600 second ceiling and at most 8 MiB returned. The native executables are static. ML needs the isolated loopback class for its local DTE. No RF, remote service or worker download.

Planned time: about 180 s for a task at the 90th percentile, median 87 s, longest 243 s, 85 core-hours in all. These come from a planning model ([totals](../m110a-upgrade/README.md#totals)), not from a run of this bundle. No receiver starts later than 2,400 s into a task and one receiver has at most 900 s, so a task ends before 3,300 s in the worst case and records what it did not start as `skipped`.

Memory: we measured a peak of 269 MiB RSS, summed over the task's process and all its descendants and sampled every 0.1 s from `/proc`, which is how the cluster's worker measures its ceiling. The host was a Linux x86_64 development machine with local builds of the same sources, under the worker's limits (one CPU, 768 MiB address space per process). This is the largest of the local tasks (`d0289-a`, a 75L input with the paced KG7HF receiver). The task's own process does not import NumPy: the render and each receiver run in a child, so the parent stays small while a receiver runs. The study bundle, which supplies every executable here but the two of the upgrade, was measured at 377.1 MiB on ARM64 for a 75L input ([study README](../m110a-study-arm64/README.md#scale-and-recover)) with NumPy in the parent. This bundle on its target has not been measured. The maximum across all tasks is unknown.

An input with 15 s of audio or more is two tasks: `ID-a` has the reference columns and the stock and study arms, `ID-b` has the upgrade's arms. Each renders the whole input from the same seed. The base ID is the study's ledger ID (panel letter and four-digit index). A retry keeps the task, the seed and the bundle and uses a fresh directory. The [review](../m110a-upgrade/README.md#review) joins the parts of an input only when their input digests are equal, counts equal outcomes once and holds conflicts. The cluster team owns distribution and recovery.

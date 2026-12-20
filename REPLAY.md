# Issue 5 · ARM64 fixed-file replay

[Issue 5](https://github.com/Alex-Pennington/greybeard-pi-cluster/issues/5) requests the [eight submitted fixtures](workloads/mars-suite/kg7hf-110a-matrix/) at `de0fa373af0550082f7e31a969fac7a8bbe3c3d5`. Report results on [issue 3](https://github.com/Alex-Pennington/greybeard-pi-cluster/issues/3). The experiment compares the historical receiver outcomes, including misses, using the original rendered audio. It does not generate a new channel, qualify the historical fading model, measure live links or establish standards conformance.

## Results on 20 December 2026

**All 16 historical receiver records matched.** The [managed run](https://github.com/Alex-Pennington/greybeard-pi-cluster/commit/676fa2c95a2687aefa767a7db5ce48c31efae0fd) covered 80 enrolled Pi 4 boards in one attempt. The two qualification pairs took 35.295 and 35.193 seconds each. The main run produced 160 verified receiver records from ten placements per case. Each of the eight accepted pairs has one linked receipt. The repeats add evidence of consistency across boards.

KG7HF reported exact delivery for **5/8**, Greybeard whole for **5/8** and Greybeard streaming for **4/8**. A match means the receiver reproduced its published outcome, including any miss. The two receivers did not always succeed on the same cases.

| Reference case | KG7HF | Whole | Streaming | Median wall (s) | Median CPU (s) | Peak group RSS (MiB) |
|---|---|---|---|---:|---:|---:|
| `A-600L-60000.greybeard.hfchansim` | Exact | Exact | Exact | 21.268 | 20.425 | 53.49 |
| `A-600L-60000.greybeard.signal_lab` | Exact | Miss | Miss | 20.962 | 20.133 | 53.48 |
| `B-2400S-awgn-+8-70009.kg7hf.hfchansim` | Miss | Exact | Miss | 5.157 | 4.918 | 41.61 |
| `B-2400S-poor-+16-70000.kg7hf.signal_lab` | Exact | Miss | Miss | 8.017 | 7.600 | 75.37 |
| `B-300S-poor-+5-70002.greybeard.hfchansim` | Miss | Exact | Exact | 14.205 | 13.618 | 51.59 |
| `B-300S-poor-+8-70000.kg7hf.hfchansim` | Exact | Exact | Exact | 13.905 | 13.322 | 51.49 |
| `B-300S-poor-+8-70000.kg7hf.signal_lab` | Exact | Miss | Miss | 14.409 | 13.822 | 51.52 |
| `B-75S-awgn--6-70003.kg7hf.signal_lab` | Miss | Exact | Exact | 35.218 | 33.807 | 94.84 |

On 75S, KG7HF acquired a burst, returned 68 of 256 bytes and missed the end marker. Both Greybeard paths returned the exact 256 bytes. On 2400S AWGN, the Greybeard whole path succeeded and streaming missed. Across all 82 paired executions, repeats had identical decoded bytes and parsed outcomes for their case. Only the timing fields `turbo_probe_seconds`, `turbo_finish_seconds`, `cpu_whole` and `cpu_stream` varied in receiver output. The original logs and their distinct hashes remain private.

The request entered the queue at 12:48:17 UTC and finished at 12:54:33 UTC. Both qualifications, the fleet run and controller verification took 371.95 s after dispatch. The main Ansible play took 197.91 s, or 259.83 s including its health checks and verification. Paired worker wall time ranged from 5.14 to 35.50 s with a median of 14.28 s. CPU time ranged from 4.90 to 33.95 s with a median of 13.71 s.

The main run peaked at 94.84 MiB sampled group RSS, 31.20 MiB scratch and 2.91 MiB output per pair. The minimum available memory was 581.63 MiB. The peak sampled temperature was 61.835 °C. All 730 worker samples showed zero swap and no active firmware warning. Five boards retained previous voltage and throttle flags. Their voltage event counts and recovery timestamps were unchanged. No board rebooted. The summed RX and TX errors, drops and collisions increased by zero. Keep one pair per participating board for this workload. No higher concurrency was exercised.

A second clean offline build reproduced the entire six-tool build manifest byte for byte. The controller separately reopened the 82 original receipts and reverified every report, all paired decoded outputs and all eight accepted links.

## Run the approved job

From the controller checkout with its reviewed private bundle already staged, use

```sh
./fleet status
./fleet enqueue --issue 5
./fleet jobs
./fleet result --job REQUEST_ID
```

The management service owns the FIFO and workload lock. It waits for the enrolled inventory to be ready. It rechecks the package, controller, Ansible play, worker and bundle before dispatch. The request selects only the compiled-in issue adapter. Paths, code, aliases and flags in an issue cannot reach the shell. The existing unprivileged account, pinned Ansible inventory, health audits and power recovery rules apply. Enrollment, root access, LEDs and provisioned services are unchanged.

The [play](provision/kg7hf.yml) first runs the 75S signal_lab smoke pair on two distinct boards in sequence. Their raw outputs must pass independent controller verification and agree with one another. The controller then assigns one paired case to every ready board, sorted by the private inventory label and cycling through the eight reference IDs. The pilot boards participate in the main run. On 80 boards each case has ten placements. Ansible limits dispatch to 16 forks. Neither the number of placements nor the number of cores measures simultaneous capacity.

Both decoders run sequentially with one CPU in an executable tmpfs directory. The [worker](provision/kg7hf_worker.py) checks SHA-256, boot ID, architecture, temperature, available memory, swap and power. It limits virtual memory to 512 MiB per process, watches the group and enforces the submitted 600 s per receiver and 1,200 s per pair limits. Allow 64 MiB scratch and 16 MiB of returned evidence per pair. Ansible fetches each uncompressed receipt, including input copies, logs, dumps and JSON, then removes that attempt's workspace. The worker installs nothing.

The [controller](provision/kg7hf.py) checks the exact file list and sizes, reruns the submitted verifier on each raw receipt and compares the decoded bytes, parsed fields and exit codes across repeats. A valid historical difference is reportable. An invalid exit, missing evidence, a change of boot or a disagreement between repeats stops publication. A recovered historical power flag stays in the record. Once all repeats agree, the controller links the first verified fleet receipt per case, preserving the remaining copies as replication evidence. Each request has one published result. Rerunning the same inputs adds no independent channel realizations.

## Rebuild on the controller

Keep the ZIP, licences, Git caches, binaries and attempts outside version control. Follow the [submitted staging procedure](workloads/mars-suite/kg7hf-110a-matrix/README.md) to obtain the published ZIP and a JSON map of five local Git repositories containing the exact commit pins. Repository paths must be absolute. The archive SHA-256 is `28e6700e1703f8ec82040e75abbbaf1edbedbf6d4470a26dd4ae0a27086a679f`.

The recorded build used Ubuntu 24.04 x86_64, Python 3.12.3, CMake 3.28.3, Ninja 1.11.1, Git 2.43.0, AArch64 binutils 2.42-4ubuntu2.12 and arm64-cross libc development files 2.39-0ubuntu8cross1. The isolated toolchain prefix is the `usr` directory extracted with `dpkg-deb -x` from verified Ubuntu packages. These are `ninja-build` 1.11.1-2 and the following version 14.2.0-4ubuntu2~24.04.2cross1 packages.

- `gcc-14-aarch64-linux-gnu-base`, `cpp-14-aarch64-linux-gnu`
- `gcc-14-aarch64-linux-gnu`, `g++-14-aarch64-linux-gnu`
- `libgcc-14-dev-arm64-cross`, `libstdc++-14-dev-arm64-cross`

Use a new private build directory. The builder permits local Git fetches only. The staging command refuses a different source, executable or bundle digest.

```sh
provision/build-kg7hf-arm64 "$ARCHIVE" "$SOURCES" "$PREFIX" "$NEW_WORK"
python3 -B provision/kg7hf.py stage "$ARCHIVE" "$NEW_WORK/build"
```

The original compiler rejected `__builtin_ia32_rdtsc()` in the optional `--profile` branch of `m110_app_decode.cpp`. Only that translation unit receives a compiler definition that traps if the x86 counter is called. The runner rejects profiling arguments. The five Git revisions, decoding logic and input flags remain unchanged. The submitted builder's Linux file-discovery adjustment still applies. All execution measurements come from physical Pi 4s.

| Artifact | SHA-256 |
|---|---|
| KG7HF m110_app_decode | `49510afa6eeea769c6552dc033c48a6d4b7e21af5fa07a0b3c5a89b1354bbd37` |
| Greybeard stream_vs_whole | `b9ee3de8df376b7ca0c501485331bd8f5b4f966d10e0f183636b3bec0870868e` |
| Distributed ZIP | `52e1fc3940cb05d8dc6d6ae08b89c8ebf7d5ceab3f8d43f26d3030b84828a8d9` |

## Evidence and interpretation

The private `local/controller/latest-replay` points to the latest attempt. The immutable request result lives under `local/controller/requests/REQUEST_ID/`. Each attempt under `local/controller/jobs/` keeps the context, source bundle, qualification and fleet plans, before and after audit paths, per-board receipts, eight accepted links and a separate summary. Keep this storage private.

To recheck an extracted pair, set RUN to its attempt root, PAIR to its private board directory under `fleet/`, and CASE to its reference ID. This command only verifies the saved outputs.

```sh
python3 -B workloads/mars-suite/kg7hf-110a-matrix/packet.py verify \
  "$RUN/source/inputs" "$RUN/source/build" "$PAIR/out" --case "$CASE"
```

Verifier exit 0 indicates a reference match. Exit 1 identifies a valid difference. Exit 2 indicates malformed evidence. Receiver process exits have different meanings. A KG7HF miss can be expected. Greybeard exit zero indicates whole and streaming agreement and can include two misses.

Elapsed time includes local input validation, the two sequential receivers and report creation. Child CPU time includes the runner and decoders. The supervisor samples process-tree RSS about every 20 ms, so brief peaks can be missed and shared pages may count twice. Per-process limits and sampling cannot guarantee aggregate isolation on this image. Scratch measures logical bytes staged plus outputs and the return archive before its final metadata. Network deltas are Linux interface counter differences across the audits. They cannot establish a packet loss rate.

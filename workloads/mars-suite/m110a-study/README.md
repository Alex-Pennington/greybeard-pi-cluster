# M110A four-core receiver study

Can short-interleaver equalization improve correct delivery in fading without compromising live delivery, integrity or cost? This is one offline primary investigation for [#3](https://github.com/Alex-Pennington/greybeard-pi-cluster/issues/3). [Protocol, contrasts and decision rules](PROTOCOL.md) · [Source and fixture pins](pins.json) · [Exact coverage](coverage.csv).

Four Linux receiver cores give six observable profiles per architecture. Every profile receives **every one of Paul Decker’s 4,752 historical inputs** on ARM64 and x86_64. That gives 38,016 core/input/architecture combinations and **57,024 stock profile observations** in the historical panel. Each mARScom core also has its own experimental comparisons. The complete study includes nine panels, 18,169 input IDs and **593,144 observations**, excluding qualification.

| Core | Profile | Receiver boundary |
|---|---|---|
| mARScom recording | MF | `m110a_rx` with analytic IQ at 96 kHz |
| mARScom real time | ML | `m110_lan` with 1× paced PCM at 48 kHz and local DTE output |
| KG7HF | KF, KL | File decoder and paced live receiver, both at 48 kHz |
| G4GUO Brain Core | BF, BL | Separate licensed Linux compatibility build at 9.6 kHz, as recording and 1× paced callbacks |

The two declarations for a given architecture partition the work at the licensed reference boundary. Each task makes one master signal for the assigned profiles. The public package covers all non-Brain transmitters with MF, ML, KF and KL. The restricted package supplies BF and BL across **all** inputs and the other four profiles for the 5,024 inputs transmitted by Brain. This keeps licensed code out of the public builds and counts each observation exactly once. A public pass alone leaves the study incomplete.

| Schema v2 workload | Primary tasks | Observations | Target |
|---|---:|---:|---|
| [m110a-study-arm64](../m110a-study-arm64/) | 13,145 | 216,170 | Raspberry Pi OS 64-bit Trixie |
| [m110a-study-ref-arm64](../m110a-study-ref-arm64/) | 18,169 | 80,402 | Same, licensed reference |
| [m110a-study-x86](../m110a-study-x86/) | 13,145 | 216,170 | Ubuntu 24.04 x86_64 |
| [m110a-study-ref-x86](../m110a-study-ref-x86/) | 18,169 | 80,402 | Same, licensed reference |

Each declaration also contains one deterministic `qualification` task. These are workload definitions for the general runner. The cluster team owns review, Ansible integration, admission, worker selection, placement, scheduling and recovery. No soak, radio, physical devices, external network or controller changes are requested. Live means sample-clock pacing of saved audio inside the offline worker. ML needs isolated local loopback for DTE. The x86 declarations request the existing loopback profile. The ARM operator must be able to contain the local DTE within the approved offline profile. If a required profile is unavailable, report that gap without substituting a different receiver.

## Reproducible build

Run these examples from the root of a clean public checkout on a Linux amd64 Docker BuildKit builder. The [Dockerfile](Dockerfile) fetches the public inputs and pins GCC 14.2, the cross toolchain, CPython 3.12.14 and the hashed wheels. Compilation and packaging have no network. Use a new directory outside Git. The final ZIPs contain static modem tools and unpacked target NumPy 2.2.6. The ARM runtime is CPython 3.13 and x86 is 3.12.

```sh
set -eu
umask 077
STUDY=workloads/mars-suite/m110a-study
PUBLIC=$(mktemp -d)
docker build --platform linux/amd64 -f "$STUDY/Dockerfile" \
  --output "type=local,dest=$PUBLIC" .
docker build --platform linux/amd64 -f "$STUDY/Dockerfile" \
  --target toolchain -t m110a-study-tools .
```

[Stock](https://github.com/Alex-Pennington/mARScom-modem/tree/5c4f4722a19e0683be2f62ba05fc14476335211d) is pinned to integration/full-110-60. The [observer](https://github.com/Alex-Pennington/mARScom-modem/commit/cd6a88d9beb198eaedd1e46adff424537677ac2b) adds live diagnostics. The [experimental commit](https://github.com/Alex-Pennington/mARScom-modem/tree/4293d72c332445a03887b10cc13cab26ef305287/experiments/m110a-study) is its direct child. The builder verifies this ancestry. KG7HF and the historical generators retain the archive pins. The integration changes cover the live sample clock, the Signal Lab scratch spool and an ARM64 compile guard on the unused x86 cycle profiler. Invoking the guarded path traps. KF retains Paul’s historical 75 bps versus SISO preset selection and declares that advantage. No receiver is given the correct payload.

### Reference build for authorized systems

The logical dependency is **cm110s-linux-qt-compat-v1**. Use only on systems authorized to receive and execute this reference. An authorized provider supplies the private `PROVIDER` directory with `arm64/` and `x86_64/` (a static executable and its build record in each), the adapter and the separately reviewed verification and rendering modules in `runtime/`. The expected build records are `brain_reference.linux_arm64` and `brain_reference.linux_x86_64` in [pins.json](pins.json). The packager checks both exact records, the adapter digest, [private module digests](provider_runtime.py), target ELF architecture and executable SHA-256. Use an absolute path outside the checkout and Docker build context.

```sh
umask 077
PRIVATE=$(mktemp -d)
docker run --rm --network none --user "$(id -u):$(id -g)" \
  -v "$PWD/workloads/mars-suite:/work/intake/workloads/mars-suite:ro" \
  -v "$PROVIDER:/provider:ro" -v "$PRIVATE:/out" \
  m110a-study-tools python3 -I /work/intake/workloads/mars-suite/m110a-study/package.py \
  /out --provider /provider
```

This Linux compatibility build includes receive enablement and a memory-safety correction. Equivalence to archived Windows or Linux binaries is unproven. The authorized provider retains the private build instructions and original and staged digests. The reference process runs separately. No reference implementation appears here or links into mARScom. Keep source, objects, executables, restricted ZIPs, machine details, logs and raw receipts private. If these inputs or required permissions are missing, report the affected cells and keep the reference comparisons pending.

### Check manifests and bundles

```sh
docker run --rm --network none \
  -v "$PWD:/checkout:ro" -v "$PUBLIC:/public:ro" -v "$PRIVATE:/restricted:ro" \
  m110a-study-tools python3 -I /checkout/workloads/mars-suite/m110a-study/audit.py \
    /work/archive/110a-matrix-extension --public /public --licensed /restricted
```

For a public-only audit omit the restricted mount and `--licensed /restricted`. Both ZIP arguments are optional. The audit also checks all four static manifests against the repository loader, expected memberships and the common generated ledger. The SHA-256 of `plan.jsonl` is `00f5aad8caba82e629a280d9adf9bf2f8f5f87927217fcbbac950c7311773dc5`. A mismatch in a pinned input, binary, manifest or ZIP requires investigation before use.

## Local qualification

On the matching native target, use the job name from the table and its verified ZIP. Keep `REPO` set to the absolute checkout path. Set `BUNDLES` to the corresponding private or public output directory. Run in an isolated, unprivileged offline environment with a fresh work area and one CPU. These examples only exercise the separate known-answer task.

```sh
set -eu
umask 077
D=$(mktemp -d)
mkdir "$D/code" "$D/attempt" "$D/scratch"
ZIP="$BUNDLES/$JOB.zip"
EXPECTED=$(awk '$1 == "sha256:" {print $2; exit}' "$REPO/workloads/mars-suite/$JOB/job.yaml")
printf '%s  %s\n' "$EXPECTED" "$ZIP" | sha256sum -c -
unzip -q "$ZIP" -d "$D/code"
cd "$D/code"
/usr/bin/python3 -I worker.py qualification 990001 "$D/attempt" "$D/scratch"
/usr/bin/python3 -I verify.py qualification 990001 "$D/attempt" 0
set --
case "$JOB" in
  m110a-study-ref-*) set -- --provider "$PROVIDER" ;;
esac
/usr/bin/python3 -I "$REPO/workloads/mars-suite/m110a-study/check_receipt.py" "$D/code" "$D/attempt" "$@"
```

The fixture is a clean 2400S KG7HF transmission with 64 bytes and 105,600 frames. Payload SHA-256 is `8e2f614cf4acabdb2b6480c896a1cf80514cc233db1bf688a1e3f4ae7d00a276`. WAV SHA-256 is `361b4892851e4a1bea5210aad6554ae8c90d00f233fa117551b98c92e2715591`. Require byte-exact complete delivery and the correct mode in every assigned observation. Check EOM where exposed, the MF/ML short activation markers and the independent native Brain TX fixture in its own package. Dropped input, fallback or failure to settle invalidates live qualification. A late producer wake is separately marked as timing-ineligible. Timing has no bearing on the fixture byte comparison.

The verifier checks the case and executable identities, ordering, native hashes, outputs, event consistency and recomputed scores. The negative controls include a changed input hash and a fabricated score with a recomputed checksum. A valid channel miss stays a scientific result. Missing receipts, crashes and malformed attempts stay separate. Preserve `input.json`, `observations.jsonl`, `receipt.sha256`, exit and runner metrics privately. The [review tool](review.py) consumes accepted receipt ZIPs only. See [the reporting protocol](PROTOCOL.md#analysis) for use and limitations.

# Mercury rung sweep on CCIR channels

## Question and scope

How much does each of Mercury's OFDM data modes deliver over S/N on the standard CCIR 520-2 / ITU-R F.1487 Watterson channels, and how much do the results vary from seed to seed? Mercury (Rhizomatica, GPL-3.0) is the HF modem of the HERMES project.

- Implementation: `utils/rung_sweep` in Rhizomatica/mercury at `227497082532743d5bc92a8451bf09cd171b6b4a`.
- Channel model: Mercury's own Watterson engine (`common/watterson.c`). It uses a complex Gaussian tap with a Gaussian Doppler spectrum, validated in Mercury's `docs/CHANNEL-MODEL.md`. Presets come from that file's table.
- Modes: `datac1`, `datac3`, `datac17`, `qam16c2`, `qam64c2` (the shipped modes `rung_sweep` names in its header).
- Channels: `awgn`, `ccir-good`, `ccir-moderate`, `ccir-poor`, `ccir-flutter`.
- Exclusions: no ARQ sessions, no on-air or sound-card paths, and no candidate (`x:`) modes.

**Question for the submitting project.** Should the ten seeds sample
independent fades? On all four CCIR channels, `utils/rung_sweep.c:289`
uses the fixed seed `1234u` for the in-burst fade and noise. The task seed
varies the payload and the noise after each burst. The fade realisation
stays the same across seeds.

## Submission

The 250 matrix IDs use two-digit seeds `01` through `10`, for example
`datac3.ccir-poor.s07`. Every task runs 100 bursts at each integer carrier
S/N from −5 through +20 dB in 3 kHz at the transmitter peak. A separate
251st ID, `reference.datac1.awgn.s01`, runs first and alone on one board.
This keeps all 250 sweeps intact. Its required exit is zero. There are no
input files, RF paths, device operations or runtime downloads.

Use the [measurement submission](../mercury-rung-peak/README.md) before
requesting the full matrix. Each manifest needs separate review, registration
and staging through the general runner. No idle repeat is nominated.

## Rebuild from the pinned source

Run in this directory on Ubuntu 24.04 x86_64 with Git, tar, GNU Make, Python 3
and PyYAML. The build checks the following Ubuntu cross packages.

| Package | Version |
|---|---|
| gcc-13-aarch64-linux-gnu | 13.3.0-6ubuntu2~24.04.2cross1 |
| libgcc-13-dev-arm64-cross | 13.3.0-6ubuntu2~24.04.2cross1 |
| binutils-aarch64-linux-gnu | 2.42-4ubuntu2.12 |
| libc6-dev-arm64-cross | 2.39-0ubuntu8cross1 |

```sh
mkdir -p .build
git init -q .build/mercury
git -C .build/mercury fetch --depth=1 https://github.com/Rhizomatica/mercury.git 227497082532743d5bc92a8451bf09cd171b6b4a
python3 -I -B make_bundle.py > .build/pins.json
python3 -I -B gen_job.py
python3 -I -B test_job.py -v
```

The builder uses a clean git archive, GCC 13.3.0, Mercury's internal FFT,
`-O2 -ffp-contract=off` and static linking for both architectures. It builds
only `modem/freedv/libfreedvdata.a` and `utils/rung_sweep`. The stored ZIP
uses fixed entry order, permissions and timestamps. Keep `.build/bundle.zip`
outside Git. The generator writes both manifests. Compare the regenerated
pins before staging. In a checkout with the general runner, from its root run

```sh
python3 -B provision/general_job.py check workloads/rhizomatica/mercury-rung-sweep/job.yaml
python3 -B provision/general_job.py check workloads/rhizomatica/mercury-rung-peak/job.yaml
```

## Reproduce the measurements and controls

The native build used Ubuntu gcc-13 13.3.0-6ubuntu2~24.04.2 and libc6-dev
2.39-0ubuntu8.13. Use GNU time and qemu-aarch64 8.2.2. From this directory,
with Mercury's optional RS_* environment overrides unset, run

```sh
python3 -I -B make_bundle.py --native
cd .build
unzip -o bundle.zip
./rung_sweep.native datac1 20 -10 20 1 awgn 1 > native-ref.txt
./rung_sweep.native datac1 20 -20 -20 1 awgn 1 > native-neg.txt
cmp native-ref.txt ../reference.txt
cmp native-neg.txt ../negative.txt
qemu-aarch64 ./rung_sweep datac1 20 -10 20 1 awgn 1 > arm-ref.txt
qemu-aarch64 ./rung_sweep datac1 20 -20 -20 1 awgn 1 > arm-neg.txt
diff -u native-ref.txt arm-ref.txt
diff -u native-neg.txt arm-neg.txt
/usr/bin/time -v ./rung_sweep.native qam64c2 100 -5 20 1 ccir-poor 1 > native.txt
/usr/bin/time -v qemu-aarch64 ./rung_sweep qam64c2 100 -5 20 1 ccir-poor 1 > arm.txt
wc -c native.txt arm.txt
```

## Evidence and recovery

The worker invokes the bundled binary by absolute path. It prepends a
`seed N` line to each unmodified stdout stream because Mercury omits the seed.
The same argument supplies the header and the binary. The runner records
`exit` and `runner.log`. A normal attempt returns `sweep.txt`. Smoke returns
`reference.txt` and `negative.txt`. Both use datac1, AWGN, seed 1 and 20 trials.
The [native reference](reference.txt) spans −10 through +20 dB. The
[negative control](negative.txt) at −20 dB must deliver zero bursts.

The controller runs the read-only verifier in isolated Python. It checks
the exit, file set, mode, channel title, seed, trial counts, column header
and every ordered S/N point. Missing, duplicate, reordered or malformed
rows fail. Counts must satisfy delivered ≤ acquired ≤ trials. Mercury prints
a literal dash for the modem estimate exactly when no burst decoded
(`utils/bench_common.c` and `utils/rung_sweep.c`). All other data fields must
be numeric. The runner retains the first verified receipt per ID. A failed
attempt remains incomplete and retries reuse the ID, seed and arguments.

## Measured results and limits

Both targets produced byte-identical reference stdout, including the header
and all 31 rows (SHA-256
`7bcbd9acd57d0c11b3d64374eae129e09aabf86e93fdbfea8395c20af941d343`).
The verifier requires that exact native fixture after the seed line. Both
negative controls delivered 0/20. QEMU and native outputs also agreed for
all 26 points of `qam64c2.ccir-poor.s01`. This comparison covers seed 1 only.

| qam64c2.ccir-poor.s01 | Peak RSS (KiB) | Wall time (s) | stdout (bytes) | Attempt (bytes) |
|---|---:|---:|---:|---:|
| x86_64 native | 6,216 | 231.59 | 1,990 | 1,999 |
| ARM64 under QEMU | 15,112 | 5,183 | 1,990 | 1,999 |

GNU time measured the binary or emulator alone on one CPU. The emulator
includes translation overhead and provides a conservative planning estimate.
Neither figure measures the Pi or includes the Python launcher. Scratch peaks
at the final logical file size because the program only appends stdout.
The attempt adds seven seed bytes and two exit bytes, with no separate
scratch files. Smoke returns 2,566 bytes. The worker also holds the ZIP
(3,496,736 bytes) and extracted files (3,496,334 bytes) in RAM. Reserve
7 MiB for both plus the 128 MiB process allowance and 1 MiB for scratch
including outputs. Admission requires 256 MiB available.

The sweep's `expected_seconds` remains provisional at 1,800 s. Wait for
Pi 4 measurements of `datac1.ccir-flutter.s01` and `datac17.ccir-flutter.s01`
before revising it or deciding whether to split the flutter cases. Splitting
by S/N can change the output bytes because the receiver carries state between
S/N points. Check timeout headroom and process-tree RSS including Python
before requesting the matrix.

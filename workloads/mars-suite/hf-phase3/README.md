# Phase 3 | Does probe-guided feedback improve accepted 110A payloads?

[Enhancement #72](https://github.com/Alex-Pennington/mARScom-modem/issues/72) · [Source and replay harness](https://github.com/Alex-Pennington/mARScom-modem/tree/38bf8779190171ce34759ff5e82b3993910cbd04/experiments/hf-phase3) · [Native CI](https://github.com/Alex-Pennington/mARScom-modem/actions/runs/51298636326) · [Pi job](../hf-phase3-arm64/) · [x86 job](../hf-phase3-x86/)

## Decision

Keep the stock default. This packet proposes one offline primary per architecture with identical IDs and inputs. No soak, RF or live network. The [Phase 2 simulation](https://github.com/Alex-Pennington/greybeard-pi-cluster/issues/49#issuecomment-7985577896) used ideal snapshots and gave the linear filters additional lookahead. It motivates this comparison but cannot predict production gain. Here the actual modem estimates its channel from received symbols. Compare policies within each API path, retaining the original iteration count, update cadence, window and quality gates.

The base is integration/full-110-61 at b9ffb652bd8b4da0e5d90db304fcd5d8874667a1. It incorporates the earlier uncoded, repeated-mode and streaming MMSE changes. The test config explicitly selects MMSE in AUTO mode. The default API selection and fallback logic are untouched. Profile counters expose whether the intervention ran. A result with zero frames is an acquisition failure or bypass, never evidence of an equaliser gain.

## Frozen design

Each task creates one ModemTX waveform at 48 kHz, with 1 s lead and 3 s tail. The existing Appendix E simulator runs once. All six ModemRX instances get that same immutable capture. The file path uses whole-buffer decode. The stream path feeds 480 samples per call and drains blocks through finish. Neither path sees payload truth. Run stock, probe-only and guided in seed-rotated order. Do not compare file with stream as if they have the same latency.

| Mode | Bytes | Equal-power paths | Doppler width per path | Nominal SNR | Stress SNR |
|---|---:|---|---:|---:|---:|
| 4800S | 1800 | 0, 2 ms | 0.5 Hz | 27 dB | 23 dB |
| 2400L | 1800 | 0, 2 ms | 1 Hz | 18 dB | 14 dB |
| 150L | 112 | 0, 5 ms | 5 Hz | 5 dB | 1 dB |
| 300L | 225 | 0, 5 ms | 5 Hz | 7 dB | 3 dB |

Use 12 seeds each for fade and stress per mode. Add two seeds per mode each for clean, AWGN at nominal SNR, and known-bad AWGN at −20 dB. SNR refers to 3 kHz. These are short research bursts, with no formal conformance claim. An additional clean 2400L task qualifies each lane and is excluded from statistics. Each lane has 121 IDs and 726 decodes before any duplicate qualification. One matched two-architecture experiment has 120 independent scored captures. Do not pool repeated seeds across architectures as additional evidence.

IDs, payload seeds and cell order are frozen by design.py. For zero-based mode i in table order and profile j in clean, awgn, bad, fade, stress, use s = 720000 + 1000i + 100j + replicate. The payload LCG starts at s. Channel seed is s + 1000000. Seeds 100 and 101 were reserved for development. No retuning on these held-out cells.

Guided feedback scales unknown symbol means according to the current fitted residual energy divided by received energy on known probe positions. It leaves means unchanged through 0.25 and reaches zero at 0.75. Repeated coded modes have a minimum multiplier of 0.98, selected after an unrestricted development trial caused quality rejections at 150L and 300L. Probe-only suppresses all unknown priors. The original quality criteria still apply. The residual is an in-sample proxy affected by interference, not an independent channel measurement.

## Evidence and analysis

Preserve each winning receipt privately as ROOT/TASK_ID/result.tsv, plus manifest, CI artifact, attempt identity, exit and verifier decision. Recheck counts and compare only complete sets. From a cluster checkout, using Python 3.12+, PyYAML, and the pinned modem checkout:

```sh
D=workloads/mars-suite/hf-phase3
V=/path/to/modem/experiments/hf-phase3/verify.py
python3 -B "$D/test_packet.py" "$V"
python3 -B "$D/analyse.py" "$V" ARM_ROOT X86_ROOT NEW_OUTPUT
```

The scorer checks the hash of the source verifier before import. paired.csv contains seed-level counts, feedback use, paired gains, losses and timing. cells.csv excludes smoke and keeps architecture, profile, path and policy separate. architecture.csv flags differences in the float-sample fingerprint and key outcome counts. The fingerprint is a diagnostic of identical inputs, not proof of byte identity or a security check. Separate input drift from receiver drift. Inspect anomalous raw results privately. Keep only aggregate findings in public reports.

Accepted delivery requires the right mode, EOM and exact payload plus receiver success. Streaming additionally requires at least one block and every block to pass. False delivery means an accepted but incorrect result. Count missing bytes as eight errors each. Report extra bytes, rejections, mode and EOM errors, and the longest LSB-first bit error run separately. Inspect fallback cases and activation counts alongside the full intention-to-test totals. No inactive cases are silently dropped.

Report paired guided minus stock BER per mode, profile and path. Negative favours guided. The half-width is 2.201 times the sample standard error of 12 seed differences (95% t, 11 df). Treat these as exploratory, without multiple-comparison adjustment. The two-seed controls have no interval. Report exact delivery gains and losses separately. Probe-only is an ablation and can legitimately fail quality gates.

Compare CPU and elapsed time, peak process RSS, and input samples to first nonempty block. Missing first-block pairs are excluded only from latency means. The worst positive backlog accumulates measured push time minus elapsed audio, floors at zero and adds final flush. Flag a deadline proxy at more than 0.6 s for 4800S or 4.8 s for long modes. This unpaced microbenchmark cannot establish real-time capability, or memory bounds on indefinite streams. Report thermal data, refusals, retries, losses and resource stops from the controller separately.

## Promotion and recovery

No automatic promotion. Require a consistent paired benefit on held-out fading cases on both hosts, no deterioration in accepted clean delivery, no new false deliveries or deadline flags, and bounded memory. Inspect each target mode and the adverse cases before proposing a change. Require a longer paced streaming check before release. A neutral or negative result retains the existing receiver. If an error affects the evidence itself, stop, retain the receipt, and review before repinning. Never retry merely because an experimental policy performed poorly.

# Study protocol · m110a-c4-v1

## Evidence and question

[Paul Decker’s historical matrix](https://github.com/Alex-Pennington/mars-suite/issues/27#issuecomment-7803947635) supplies the historical cases and target hashes. His KG7HF strict / Greybeard whole / Greybeard streaming deliveries were 1,856 / 423 / 424 in A fading, 1,411 / 691 / 691 in B fading and 1,406 / 1,423 / 1,422 in B white noise. Totals were 4,673 / 2,537 / 2,537. The [ARM64 report](https://github.com/Alex-Pennington/greybeard-pi-cluster/issues/3#issuecomment-7890824967) gave 4,674 / 2,536 / 2,536 with different rendered bytes on the two changed deliveries. The [Linux x86 report](https://github.com/Alex-Pennington/greybeard-pi-cluster/pull/19#issuecomment-7919742249) gave the original totals. Totals alone cannot establish which cases matched. Today's controls use the pinned, newer mARScom receivers. Historical streaming and the real-time station have different output boundaries.

[G4GUO’s HF Channel Equalisation Primer reproduction](../hf-primer/) and the [expected counts](https://github.com/Alex-Pennington/mARScom-modem/blob/b7ee8f1395f51eb49a1b6f949dfc7ebe077d779d/experiments/hf-primer/expected.json) suggest a tradeoff between residual distortion and noise enhancement. For 200,000 static BPSK bits at 10 dB and seed 20261218 the errors fall from 9,760 raw to 740 with zero forcing and 642 with MMSE. At 16 dB over 32 seeds the ordering reverses, 200 versus 243. These observations motivate paired tests with lighter and heavier regularization. Their Es/N0 is distinct from modem SNR in 3 kHz. We use the project reproduction and its pinned fixture. The original primer PDF was unavailable for independent checking.

**Primary hypothesis** — Correct short-interleaver geometry and iterative, probe-based MMSE improve exact recovery at 1200S and 2400S in two-path fading on both mARScom receivers and both architectures. Use current stock on identical bytes as the control. KG7HF and the independent Brain process supply reference outcomes only. No reference decisions, channel truth or expected bits enter the candidate.

## Panels

All base profiles cover every input on both architectures, including noise controls. The letters are study labels. They convey no cluster execution order, placement or batching.

| Panel | Definition | Input IDs | Purpose |
|---|---|---:|---|
| H | 792 original bases × 2 original transmitters × 3 original simulators | 4,752 | Full historical regression |
| T | Same 792 × 2 additional transmitters × 3 original simulators | 4,752 | Current mARScom and Brain as transmitters |
| C | 12 modes × 2 lengths × 3 transmitters | 72 | Clean compatibility, framing and byte order |
| D | 61 historical channel points × 8 fresh pairs of seeds × 3 transmitters | 1,464 | Mechanism and channel sensitivity |
| O | 4 points × 8 seeds × 3 transmitters × 20 starting offsets | 1,920 | Acquisition stability within one symbol |
| L | 12 modes × 2 channel conditions × 4 seeds × 3 transmitters | 288 | Sustained delivery during 32 seconds of data |
| N | Silence, 360 noise, 360 tone-plus-noise and 360 truncated messages | 1,081 | False acquisition and invalid delivery |
| V | 4 points × 160 fresh seed pairs × 3 transmitters | 1,920 | Locked primary comparison on complex Watterson fading |
| X | Same 640 blocks and 3 transmitters as V, rendered with Signal Lab | 1,920 | Independent simulator implementation, paired scenarios |
| **Total** | | **18,169** | Several panels intentionally reuse a scenario or a burst |

H uses 312 A fading bases and 240 each of B fading and B white-noise bases. Preserve the actual A labels including 2400H and 2400V, both long interleave. Only B includes 75S. Historical simulators are PathSim, Signal Lab and the original magnitude-only hfchansim. A corrected hfchansim would require its own panel. The old Greybeard source remains in H. Combine T with the KG7HF transmitter rows in H to view the current three-way transmitter comparison without counting those KG7HF rows twice.

C, D, O, L, V, X and the truncated N controls use KG7HF, current mARScom and authorized Brain transmitters. C has 256 and 512 bytes per mode. D uses the 13 A points and the following 48 B points (two per channel × six rates × short and long). L uses a clean channel and the higher fading SNR of B. The pinned mode, payload and channel seeds are in the generated `plan.jsonl` from [plan.py](plan.py).

| Bit rate | B white noise, dB | B fading, dB at 2 ms and 2 Hz |
|---:|---|---|
| 75 | −6, −3 | 0, 3 |
| 150 | −2, 0 | 3, 6 |
| 300 | 0, 2 | 5, 8 |
| 600 | 1, 3 | 7, 10 |
| 1200 | 4, 6 | 10, 13 |
| 2400 | 8, 10 | 16, 20 |

O uses A-600L and A-1200S (2 ms, 1 Hz at 7 and 11 dB), A-2400S (2 ms, 1 Hz at 18 dB) and A-150L (5 ms, 5 Hz at 5 dB). Remove 0 through 19 leading idle samples from each already-rendered 48 kHz burst. Preserve the transmitted data, noise over the active burst, time origin and channel realization. Check the internal candidate cut where reported. A 20-sample swing is one 2,400-baud symbol. These are repeated observations of 96 bursts within 32 seed blocks. Report how many bursts keep the same lock, mode, bytes and end decision for all 20 offsets, including always-missed bursts separately. Show worst offset, flips, acquisition position adjusted for the cut and quality range. The test extends [#49](https://github.com/Alex-Pennington/mARScom-modem/issues/49) to the public audio interfaces. Stable external decoding can mask an unstable internal search.

## What changes in our receiver

For an unmodified recording, [the equalizer selector](https://github.com/Alex-Pennington/mARScom-modem/blob/5c4f4722a19e0683be2f62ba05fc14476335211d/third_party/m110-modem/api/modem_rx.cpp#L299-L308) sends supported long coded modes through MMSE. [The station selector](https://github.com/Alex-Pennington/mARScom-modem/blob/5c4f4722a19e0683be2f62ba05fc14476335211d/third_party/m110-modem/m110_lan/main.cpp#L1936-L1947) requests block MMSE for 600L, 1200L and 2400L. Several other modes use decision feedback equalization (DFE). The control retains the real selectors. Count an experimental path as exercised only when the evidence shows activation. The 75 bps Walsh modes stay on their own path. There is no 4800 transmitter case in Paul’s matrix. A false 4800 detection still counts.

### Primary candidate · short

For only 600S, 1200S and 2400S, route the detected mode to the appropriate short-interleaver form of the existing coded MMSE estimator. Hold the source pin, front end, acquisition, thresholds, EOM handling and output policy constant. Use the actual short interleaver’s dimensions, block and tail boundaries. Leave 600S as a secondary generalization check. A silent DFE or file fallback cannot establish that this technique was evaluated.

Retain the [stock estimator settings](https://github.com/Alex-Pennington/mARScom-modem/blob/5c4f4722a19e0683be2f62ba05fc14476335211d/third_party/m110-modem/src/equalizer/mmse_turbo.h#L44-L63). Fit known probes and soft data using the nine-frame triangular window with linear slope prior 0.3, three initial profile refinements, noise variance initialized at 0.02 times received power and four equalization/BCJR passes. The wide tap search extends 14 symbols before and 16 after, with a 0.003 power threshold and two-symbol margin. Keep the live minimum span of 14 on each side. Use the existing final soft-input Viterbi path.

The station form gets six frames of left context, at most five frames of right lookahead and the existing 96 coded-bit left guard. No future block of soft decisions is available. The file form can use the whole record. Verify block divisibility, the number of coded bits per frame, partial last blocks, pad/flush handling and the [stream support condition](https://github.com/Alex-Pennington/mARScom-modem/blob/5c4f4722a19e0683be2f62ba05fc14476335211d/third_party/m110-modem/src/equalizer/mmse_turbo.h#L354-L360). Require an independently checked short-interleaver mapping and a clean end-to-end result before interpreting a change as equalization gain.

## Exploratory comparisons

[techniques.csv](techniques.csv) specifies each variant, parent, target mode and panel. Repeat the paired contrast separately for each architecture and mARScom path. Report gains, losses, common successes and common misses. Keep all negative and unaffected cases visible. An unchanged non-target path is a control. It cannot demonstrate that an experimental path ran.

| Contrast | Question |
|---|---|
| one vs short | What changes if the decoder has a single equalization pass and no iterative updates? |
| light, heavy vs short | How sensitive is recovery to multiplying the residual noise diagonal by 0.5 or 2? |
| brief vs short | Does fitting five adjacent frames track rapid changes better? |
| damp vs short | Does scaling extrinsic log likelihoods by 0.75 reduce error propagation? |
| split vs short | Does fitting on the same side of a timing-grid step improve decisions near a discontinuity? |
| joint, split, damp, short | Measure interaction as joint − split − damp + short on complete, identical-input sets. |
| norm, slow vs stock | Compare normalized DFE updates and half-rate adaptation after training separately. |
| repeat vs stock | Assess repeated-symbol handling at 150 and 300 bps, both short paths and the long live path. |

The exploratory settings apply on H, C, D and N. The slower DFE also runs on O. Only the fixed short candidate and stock enter V and X. Keep V and X locked against outcome-driven changes. Any tuning on revealed cases requires a new design and fresh confirmation seeds.

## Signal and delivery contract

Eight H files come directly from the archive. Every other H input uses the original case seed, archived payload digest, rendering parameters and historical transmitter and simulator. T reuses H payloads and conditions. Other payloads are the specified number of bytes from SHAKE256 of the ASCII string `m110a-c4-v1/payload/` followed by the decimal payload seed. [plan.py](plan.py) fixes each channel seed, panel, mode and variant. The manifest seed is the channel seed when present or the payload seed otherwise.

For V, D, O and faded L, the complex channel runs at 9.6 kHz with a 3 kHz noise reference. The 161-tap conversion filter is [pinned](kaiser.txt). Preserve input and return PCM digests, clipping status and the master WAV. Branch the same signed 16-bit 48 kHz master into the actual interfaces. MF uses the pinned conformance IQ adapter. ML, KF and KL take PCM directly. BF and BL share a single 9.6 kHz input digest per case. Record the 9.6 kHz Brain TX and its conversion separately. The authorized reference adapter fixes byte order and framing independently of the expected answer. Flag embedded markers and inspect post-marker bytes.

Keep payload equality, completeness, byte count, missing and extra bytes, ordering, overlap bit errors, end marker, quality and acceptance as separate fields. Unknown acceptance or EOM remains unknown. A false acquisition, incorrect delivery and false complete acceptance are different events. Check the N controls separately for each stimulus. Preserve misses, multiple bursts and trailing output. KF uses the published adaptive preset at 75 bps, SISO elsewhere, and a larger output limit on L. KL uses the live receiver with CW cancellation. Avoid ranking the modes as if they had identical prior information.

Live comparisons retain pacing, starvation, stalls, drops, backlog, fallback, first output and final delivery time. A verified exact payload can lack valid timing. Count a timely exact outcome only for settled, non-starved input, exact complete delivery within two seconds after the end, no drops, no fallback and no detected KG7HF deadline hit. A station that buffers all bytes until the end may meet that limit. Report progressive delivery separately.

## Decision rule for the primary hypothesis

V contains 160 fresh payload/channel pairs at each of 1200S at 10 and 13 dB, and 2400S at 16 and 20 dB. Each pair appears under the three transmitters. Use all four SNR/rate cells equally. The primary event is `payload_exact` at the designated output boundary in [score.py](score.py). Also require the real-time, integrity and false-delivery safeguards below.

1. For each architecture × mARScom path separately, subtract the stock exact indicator from the candidate exact indicator on the same master and adapter bytes. Average the three transmitter differences within a block, the 160 block means per cell and then the four cell means. Express the result in percentage points. Report both raw gains and raw losses. Show each transmitter and each cell separately.
2. Use a paired stratified block bootstrap with 50,000 replicates, PCG64 seed 410501. In each replicate draw 160 block IDs with replacement per cell in listed order, from ascending numeric IDs. Use those same draws for both paths, architectures, transmitters and X. Use linearly interpolated 0.625th and 99.375th percentiles for each of the four contrasts. These 98.75% marginal intervals give an approximate 95% familywise assessment by Bonferroni. If fewer than 20 blocks contain any discordant transmitter result, or the interval collapses to one value, mark interval-based evidence inconclusive. Also show the unadjusted paired counts.
3. Recommend further engineering evaluation only when **each** of the four V estimates is at least +5 percentage points, each adjusted lower bound exceeds zero, no transmitter has a negative aggregate delta, and each corresponding X estimate is positive. X measures transfer between simulators using the same cases. It provides no extra independent seeds. Failure in one path or architecture stays visible.
4. Hold a recommendation if C loses any clean exact delivery, H white-noise exact delivery falls by more than 1 point overall on any path/architecture, the candidate introduces any new false complete acceptance in N or C, or a non-target mode exhibits a changed deterministic payload or EOM on unchanged processing. Investigate any new unflagged wrong delivery in V, X or L before recommending the change. Show the two historical Greybeard-only sets explicitly.
5. For ML, require no new dropped input or deadline failure relative to stock, no loss of timely exact deliveries on L, no growth in backlog across consecutive complete blocks on L, and no additional whole-capture fallback. Require on-time delivery for any V gain claimed as a live gain. Report p50/p95/p99 first-byte latency, completion delay, CPU per audio second and memory on matched hardware classes. Flag a p95 CPU or RSS increase over 25% for a separate cost decision.

These are engineering thresholds for this study. The primary estimate has 640 independent scenario blocks under the stated seed model. If 15% of single-pair outcomes disagree and the block effectively behaves like one pair, a rough adjusted half-width is 2.50 × √(0.15/640) ≈ 3.8 points. Greater discordance widens it. A 5-point true effect has no guarantee of clearing the decision rule. With zero false events in 360 independent negative windows of one type, the one-sided 95% upper limit is about 0.83% per window. Report rare-event limits without extrapolating to operational false alarms per hour.

If a required native build, transmitter, adapter, paired receipt or score is unavailable, show the missing cells, descriptive complete-pair estimates and best/worst bounds. Keep the full verdict open. Never treat missing data as a miss, a pass, a zero-delta observation or an excuse to reweight the surviving transmitters.

## Analysis

Use a private directory for each set of controller-accepted receipt ZIPs and an empty destination that does not yet exist. The arguments below name directories mounted or accessible on the analysis machine. `ARCHIVE` is the verified extracted `110a-matrix-extension` directory. `PUBLIC` and `PRIVATE` are bundle output directories. Use the build toolchain's CPython 3.12, NumPy 2.2.6 and PyYAML 6.0.3 with the reviewed checkout.

```sh
umask 077
python3 -I workloads/mars-suite/m110a-study/review.py "$ARCHIVE" "$RESULTS" --provider "$PROVIDER" \
  --lane "$PUBLIC/m110a-study-arm64.zip" "$ARM_RECEIPTS" \
  --lane "$PRIVATE/m110a-study-ref-arm64.zip" "$ARM_REF_RECEIPTS" \
  --lane "$PUBLIC/m110a-study-x86.zip" "$X86_RECEIPTS" \
  --lane "$PRIVATE/m110a-study-ref-x86.zip" "$X86_REF_RECEIPTS"
```

For an exclusively public audit, omit the two reference arguments and `--provider`. The latter selects the independently approved local analysis modules, verified by digest. The reader rebuilds the ledger, verifies baseline checksums and counts, and re-scores each accepted attempt. It reads the ZIPs as data. It cannot independently certify machine identity, licensing, scheduling, prior access to the locked results or the controller's decision to admit the evidence. Retain the controller's attempt history for rejected attempts, retries and interruption accounting. The tool treats an omitted lane, missing file, invalid receipt, conflicting duplicate and valid miss separately. A repeated identical decision adds no observation. Partial input produces a descriptive report with a hold.

- `report.json` gives coverage, the four watched IDs, paired estimates, bounds and outstanding checks. `coverage.csv`, `unavailable.csv.gz`, `invalid-or-duplicate.csv` and `counts.csv` give denominators.
- `historical.csv`, `pairs.csv`, `changes.csv.gz`, `verified.csv.gz` and `input_differences.csv` distinguish changed renderings, changed adapters, same native bytes and shared master audio. Inspect individual replay IDs in both gain and loss directions. H includes the two [#13](https://github.com/Alex-Pennington/greybeard-pi-cluster/issues/13) differences and both whole/streaming disagreements in [WATCH](plan.py). Historical comparisons use the archive’s endpoint for each profile.
- `interaction.csv` and `offsets.csv` give the two-factor totals and start-offset checks. Only interpret complete offset sets with the same original PCM. `resources.csv` and `attempt_resources.csv` separate per-receiver costs from task wall time and peak memory. Summed task seconds do not measure elapsed fleet time.
- Cross-architecture attribution requires identical receiver input bytes. Differences after separate renders remain end-to-end differences. [freeze.py](freeze.py) supports a separately reviewed byte-identical diagnostic if needed. No diagnostic rerun is part of this submission.

Review false deliveries, clock validity, missing markers, fallback and all holds before interpreting performance. Publish aggregate findings and case identifiers on [#3](https://github.com/Alex-Pennington/greybeard-pi-cluster/issues/3), with a link from [#13](https://github.com/Alex-Pennington/greybeard-pi-cluster/issues/13). Keep the results distinct from formal conformance, live RF and any corrected simulator.

## Public task estimates and admission

The [intake review](https://github.com/Alex-Pennington/greybeard-pi-cluster/pull/30#pullrequestreview-6452651241) measured 558 s for `h4751` and 1,049 s for `n0779` on public x86. Paced ML accounted for about 80% of those wall times. Public estimates are 900 s on x86 and 1,000 s on ARM64. The latter remains a planning assumption. Both have a 3,600 s ceiling.

The public ARM64 manifest requires support for `network: loopback` and `build.static_only: true` on the Pi. Its admission is pending the cluster team's containment work. The two separate reference declarations keep their original pins pending review. All lanes require isolated loopback evidence for analysis. Hold any lane whose containment or review is incomplete.

## Comparing repeat passes

The controller can compare any two independently approved passes of **the same architecture, lane and bundle**. Never mix their receipts. First run [review.py](review.py) separately on each accepted directory as above. The original `receipt.sha256` is mandatory for integrity and covers the entire byte stream, including timings. The comparison uses a second digest computed **after** that verification. It changes neither the worker nor the receipt format.

[The versioned definition](outcomes.py) uses `plan.encode` (sorted compact JSON, ASCII escaping, no non-finite numbers, one trailing LF) and SHA-256. The `m110a-outcome-v1` task digest includes the task, case, build and receiver identities, seed, payload, clean and rendered hashes where present, adapter input, and each ordered observation. Each message contributes its own length, digest of decoded octets, mode, completion, EOM evidence, quality, acceptance, route and selection when exposed. The score preserves byte, error, ordering, acquisition and delivery decisions. Missing observations fail verification. Null evidence stays distinct from a negative decision.

Costs, host identity, clocks, chunk times, sequence numbers, deadlines and derived timing eligibility are excluded. Review these separately in `verified.csv.gz`, `resources.csv` and `attempt_resources.csv`. Equal digests alone cannot establish timely live delivery, freedom from fallback, equal computational cost or successful reception. A repeated miss can match. Within a pass the reader also holds duplicates with conflicting timing eligibility or deadline decisions.

Each supplied lane gets `outcomes-ARCH-LANE.json` with the per-task digests and a separate qualification digest. The root hashes the format, architecture, lane, bundle SHA-256 and primary task-ID-to-digest map in canonical order. An accepted qualification, every expected primary task and zero invalid or conflicting attempts are required for a root. An identical verified retry counts once. Qualification never adds a primary observation.

```sh
STUDY=workloads/mars-suite/m110a-study
python3 -I "$STUDY/test_outcomes.py"
python3 -I "$STUDY/outcomes.py" compare \
  "$FIRST/outcomes-x86_64-public.json" "$SECOND/outcomes-x86_64-public.json"
```

Exit 0 means both complete sets and qualifications agree. Exit 1 means a complete comparison differs. Exit 2 means incomplete, incompatible or invalid evidence. The JSON comparison lists changed, left-only and right-only task IDs and flags qualification changes. For a difference, inspect the corresponding waveform and input hashes before attributing it to a receiver. Use the original verified records to locate the affected profile and variant, check live evidence separately and retain both sets for review.

To inspect one qualification using the unpacked **audited** bundle and the provider arguments from [local qualification](README.md#local-qualification), use the actual worker exit code as the final positional argument.

```sh
python3 -I "$REPO/workloads/mars-suite/m110a-study/outcomes.py" receipt \
  "$D/code" "$D/attempt" qualification 990001 0 "$@"
```

Keep outcome maps and individual records private. These tools grant no approval to repeat a workload.

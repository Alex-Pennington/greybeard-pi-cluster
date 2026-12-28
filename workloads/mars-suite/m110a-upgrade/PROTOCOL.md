# Protocol · m110a-upgrade-v1

## Question

The [four-core study](../m110a-study/PROTOCOL.md) found that the short technique gives more exact deliveries in fading. It also found three faults: wrong data that the receiver accepted, cut-off transmissions that the live receiver accepted as complete, and a processor cost that made the live receiver late on the Pi. The upgrade is a new mARScom receiver that makes the techniques the default and is written to remove those faults.

This check runs the upgrade on the inputs of the study, with the same seeds, beside the receivers the study ran. It answers five questions. Each has a pass or fail rule in [Goals](#goals).

## Arms

Each input is rendered once per task. Every receiver of the task gets the same audio. [up_arms.csv](up_arms.csv) is the table that starts each arm.

| Arm | Receiver | Runs on |
|---|---|---|
| `stock` | Study bundle, mARScom-modem `5c4f472` (ML: observer `cd6a88d`) | every input |
| `short` | Study bundle, experiment `4293d72`, `M110_STUDY=short` | 600S, 1200S, 2400S and no-signal inputs |
| `repeat` | Study bundle, experiment `4293d72`, `M110_STUDY=repeat` | 150S, 300S, 150L, 300L and no-signal inputs |
| `cand` | The upgrade with its defaults and its opt-in trace | every input |
| `off` | The upgrade with both techniques switched off | the modes above and no-signal inputs |

The stock and study executables are the files of the registered study bundles. They are not built again. The upgrade is the only new executable pair (`candidate_rx`, `candidate_lan`).

`off` is a control. Its result must be the result of the upgrade's parent branch. No executable of the parent branch is in the bundle, so the check is indirect: `off` must show no technique marker in a short mode, and its results are compared with `stock`. For 75 bps, 600L to 2400L and 4800 bps no technique acts, so `off` would repeat `cand` and is not run.

KG7HF (KF, KL) and Brain Core (BF, BL) run as reference columns, as in the study. KL does not run on base `B-75S-awgn--6-70002` with PathSim, where it used all of its 900 s limit three times in the study (`h4585-a`, `t4584`). No input of that base and simulator is selected.

## Inputs

All inputs are rows of the study ledger with their IDs and seeds unchanged, plus the ten rows of panel S. [up_groups.csv](up_groups.csv) gives the rule and the count of each group. [up_coverage.csv](up_coverage.csv) gives the planned observations per lane, panel, profile and arm. [upgrade.py](upgrade.py) holds the rules. An input can be in more than one group.

| Group | Inputs | Why |
|---|---:|---|
| `named` | 11 | The three accepted-wrong targets and each case that the study thread names. All six profiles see them |
| `locked` | 3,840 | Panels V and X complete. The study's locked decision rule is defined on V, with X as the transfer check |
| `timing` | 288 | Panel L complete: 32 s messages for on-time delivery and backlog. The clean 2400S rows are the long 2400S case |
| `cutoff` | 360 | Each cut-off input of panel N. Stock ML accepted 140 of 240 as complete in the study |
| `nosignal` | 721 | Each silence, noise and tone input of panel N: false acquisition and false delivery |
| `coverage` | 3,648 | Fading and white noise in each mode the upgrade changes or can disturb: panel D without 75 bps, panel T complete for 150S to 2400S, and stratum B seeds 70000 to 70003 of the long modes |
| `payload-b` | 1,870 | The stratum B inputs of the panel T selection. They use the payload files of Paul Decker's archive |
| `sanity` | 416 | Modes that no technique acts on: 75S and 75L, and panel S for 4800 bps |

The counts are distinct inputs of both lanes together (9,273 in all). The study's transmitter split applies: `kg7hf` and `mars` transmissions are in the public lane, `brain` transmissions are in the licensed lane. The named cases with a public transmitter also get BF and BL in the licensed lane.

### The two architectures

ARM64 (the Pi boards) runs each selected input. x86_64 is a cross-check and runs only the inputs of the `named`, `locked`, `timing` and `cutoff` groups: 2,996 public and 1,507 licensed inputs. The task IDs, seeds and observations of those inputs are the same on the two architectures. The no-signal, coverage, stratum B and sanity inputs run on ARM64 only (the named cases among them run on both).

Panel H (Paul Decker's 4,752 historical inputs) is not used. Panel T has the same 792 base cases and seeds under the `mars` and `brain` transmitters. The legacy Greybeard transmitter is thus not in this check.

Panel S is new. The study has no 4800 bps transmission. It has ten inputs from the mARScom transmitter: two clean, four with white noise (20 dB) and four with fading (2 ms, 0.5 Hz, 30 dB) from `m110d_chan`. The KG7HF transmitter tool of the study bundle refuses 4800 bps with the short interleaver. It is a smoke test, not a measurement.

### Size against a loss of 1 in 500

Goal (i) looks for inputs that the study arm delivers exactly and the upgrade does not. To see a loss rate of 1 in 500 with 95% probability, about 1,500 inputs that the study arm delivers exactly are necessary (0.998^1498 = 0.05). The selection has 6,960 inputs in the modes that a technique acts on (4,288 public, 2,672 licensed), each with an MF and an ML pair. The study arm does not deliver all of them: many are at the edge of the fading range. The review therefore prints the count of study-exact pairs and the 95% upper limit of the loss rate (3 divided by that count) for each architecture and path. Read the limit, not the word PASS, when the count is below 1,500. Per mode, 150S, 300S and 600S have 528 inputs each and cannot show 1 in 500 alone.

## Signals and scoring

The renderer, the receivers' harness and the byte scorer are the study's files in the bundle ([render.py](../m110a-study/render.py), [receivers.py](../m110a-study/receivers.py), [score.py](../m110a-study/score.py)). The [signal and delivery contract](../m110a-study/PROTOCOL.md#signal-and-delivery-contract) of the study applies without change: MF gets analytic IQ at 96 kHz, ML gets 1× paced PCM at 48 kHz with local DTE, and the fields `payload_exact`, `accepted`, `complete`, `wrong_delivered`, `accepted_wrong`, `false_complete` and `timely_exact` have the study's definitions.

Two things are different, both in [up_score.py](up_score.py):

1. **A receiver's behaviour is a result, not an error.** The study's scorer refused marker combinations that a receiver can really produce, and whole tasks failed ("inconsistent activation"). Here the byte scorer runs with the markers set aside. The markers are read into an `attribution` record that never refuses them. If the byte scorer refuses the evidence for another reason, the observation is kept as `unscored` with the reason. A receiver that failed or reached its time limit is kept as `failed`. An observation that the task had no time to start is `skipped`. Only the qualification task turns a wrong result into a task failure.
2. **Attribution of each delivery.** From the upgrade's trace: `path` is `live` (the turbo equalizer ran on blocks as the audio arrived), `file` (a whole-record decode on the recording receiver), `fallback` (the live receiver decoded the whole record at the end), `none` (no marker) or `unexpected` (a line that the adapter does not know). `in_scope` is false when a marker names a mode that the arm must not act on. `lag` is the count of samples read and not yet given to the decoder at the first, last and largest block record of the live trace.

The verifier ([up_verify.py](up_verify.py)) computes each outcome again from the saved evidence and rejects a receipt when they differ.

## Goals

[up_review.py](up_review.py) prints one verdict per goal and architecture: PASS, FAIL or OPEN. FAIL needs evidence of the fault. OPEN means that no fault is seen and data is missing: a lane, an architecture, a target or a valid clock. Missing data is never a miss and never a pass. PASS is given only when both lanes of the architecture are complete: each task has one accepted receipt.

| | Goal | FAIL when |
|---|---|---|
| i | No exact delivery lost against the study arm | Any input is exact on the study arm (`short` or `repeat` for its mode) and not exact on `cand`, MF or ML |
| ii | Accepted-wrong no more than stock, and the three targets clear | `cand` has more accepted-wrong deliveries than `stock` on the same inputs, or `cand` accepts wrong data on a target: `V-Q543.kg7hf` (MF), `V-Q401.mars` (ML), `T-B-1200S-awgn-+4-70001.brain.hfchansim` (MF and ML) |
| iii | Cut-off transmissions accepted as complete: near zero, as MF | ML `cand` accepts more cut-off inputs as complete than the larger of stock MF's count and 2% of the inputs |
| iv | On-time delivery not lost against stock, and long 2400S on time | An input is on time and exact on ML `stock` and not on ML `cand`, or a clean 2400S input of panel L is not on time and exact on ML `cand`. An observation whose pacing clock is not valid (`timing_valid` false: the source was starved or did not settle) is not on time. If the clock is not valid on `stock` and on `cand` for the same input, the host is the cause and the goal is OPEN. The Pi lane decides. x86_64 is shown beside it |
| v | No new failure elsewhere | `cand` loses an exact delivery against `stock`, or has a new false complete or wrong delivery against `stock`, or has an observation that is `failed`, `unscored` or `skipped` |

Goal (v) is strict. A single stochastic miss at the edge of a fading range fails it, and the lists of the review show each such input so that a person can judge it. The review also prints, without a verdict: candidate deliveries with no in-scope technique marker in a target mode, `off` observations that show a technique marker in a short mode, and gains of `cand` over `stock` without a technique marker.

### Which architecture decides

The review gives the five verdicts for each architecture on the inputs that the architecture runs, and one overall verdict per goal:

- **FAIL** if the goal fails on ARM64 or on x86_64.
- **PASS** only if it passes on ARM64 (the whole matrix, both lanes complete) and on x86_64 (its four groups, both lanes complete).
- **OPEN** in each other case.

So ARM64 decides the goals that need the whole matrix: the size of goal (i), the no-signal and coverage part of goal (v), and goal (iv), which is about the Pi. x86_64 cannot pass a goal alone. It can fail one, and it must not contradict ARM64 on the three targets, the cut-off inputs and panels V, X and L. On x86_64, goal (i) covers the study-exact pairs of panels V, X and L and the named cases only, and goal (v) covers no no-signal input. The review also lists each input on which the upgrade's result (exact, accepted) differs between the architectures; that list has no verdict.

### The locked rule

The review also applies the [decision rule of the study](../m110a-study/PROTOCOL.md#decision-rule-for-the-primary-hypothesis) to `cand` against `stock`, with the study's own bootstrap function (50,000 replicates, PCG64 seed 410501, the 0.625th and 99.375th percentiles). The rule is met only when each of the four V estimates (two architectures, MF and ML) is at least +5 percentage points, each lower bound is above zero, no transmitter has a negative total and each X estimate is positive. All three transmitters are necessary, so both lanes and both architectures must be given to the review. Without them the verdict is OPEN. The same figures are printed for `short` against `stock` on this run, as a check against the study's published result, and for `cand` against `short`.

### Cost and timing

For each architecture, board or CPU model, profile, arm and mode class the review gives the median and 95th percentile of CPU seconds per second of audio, the delay between the end of the signal and the end of delivery, and the largest resident memory of the receiver. For panel L it gives, per arm: on-time exact deliveries, inputs with a growing backlog (the study's `backlog_growth`), and the growth and maximum of `lag`. Timing figures of an x86_64 host say nothing about the Pi, and the reverse.

## Tasks

One task renders one input and runs its receivers one after the other. A task with 15 s of audio or more is split in two: part `-a` has the reference columns and the stock and study arms, part `-b` has the upgrade's arms and the Brain profiles. Each part renders the whole input from the same seed. No audio and no receiver state is divided. The review joins the parts of an input only when their master and receiver input digests are equal.

No receiver starts later than 2,400 s into a task. One receiver has at most 900 s. A task thus ends before 3,300 s in the worst case and records the receivers it did not start as `skipped`. The planned longest task is 475 s (see the [README](README.md#totals)).

## What this check does not show

- Nothing about a real radio, an audio device or an HF path. All inputs are simulated.
- Nothing about the legacy Greybeard transmitter, which is only in panel H.
- No direct comparison with the upgrade's parent branch.
- No measured task time before the run. The time figures in the README come from a planning model.

# m110a-confirm: does `short+wide+p6` hold up on inputs it has not seen

Phase B of the `m110a-c5` design on [issue 31](https://github.com/Alex-Pennington/greybeard-pi-cluster/issues/31), in
two jobs from one plan: [`../m110a-confirm-arm64`](../m110a-confirm-arm64/README.md) on the Pi lane and
[`../m110a-confirm-x86`](../m110a-confirm-x86/README.md) on the x86 lane. Offline simulation only: synthetic signals,
no RF, no recordings, no network beyond loopback.

## Question

The screening run ([results](../m110a-screen/RESULTS.md)) compared 26 equalizer cells on 516 inputs. Wide tap span
with six passes (`short+wide+p6`) delivered the most on the recording path with no accepted-but-wrong message. It was
chosen from many cells on those inputs, so its measured gain is biased upward. This run tests it on 2,400 new inputs
with the cells and the rule fixed in advance.

The first pick also halved the noise diagonal (`d50`). That was withdrawn: on fading, every `d50` cell accepted wrong
messages, which the screening rule did not count.

## What is locked

- The task, verifier, `modem.patch` and modem commit are the screening run's, taken from `../m110a-screen`. The
  bundler checks the patch's SHA-256 into the pins.
- New seeds: payload from 520000, channel from 620000 (screening: 510000 and 610000).
- The cells, on every input:

| | Recording path (`m110a_rx`) | Live path (`m110_lan`) |
| --- | --- | --- |
| Reference | `stock` | `stock` |
| Baseline | `short` | `short` |
| Candidate | `short+wide+p6` | `short+p6` |
| Four-pass form | `short+wide` | `short`, the baseline |
| Watched, cannot be adopted | `short+wide+p6+d50` | `short+p6+d50` |

The live path already keeps the wide span, so `wide` is a recording-path flag only.

## Inputs

Per mode (600S, 1200S, 2400S); 800 per mode, 2,400 in all, 9 receiver runs each.

| Stratum | Conditions | Seeds each | Why |
| --- | --- | ---: | --- |
| Clean | no channel | 20 | |
| White noise | two SNRs | 160 | 1,020 clean and white-noise inputs: none wrong bounds that rate below about 0.3% |
| Fading, as screened | 2 ms/2 Hz at two SNRs; 2 ms/1 Hz; 5 ms/2 Hz; 0.5 ms/1 Hz | 60 | one input is 1.7 points of a row |
| Fading, not screened | 1 ms/2 Hz; 3 ms/1 Hz | 60 | the span was screened at 0.5, 2 and 5 ms only |
| Long message | 2 ms/2 Hz; white noise; about 32 s on air | 20 | screening messages were about 7 s |

SNRs are the first study's Table B, as in screening. A long message is three tasks of three receiver runs.

## Decision rule

`summarize.py` applies it. Per path, against `short` on the same inputs; all four to adopt the candidate.

1. **Gain.** Gains exceed losses over the noisy inputs, one-sided exact sign test p < 0.01.
2. **No row hurt.** No mode-and-condition row with a net loss above 2 points.
3. **No wrong deliveries.** No accepted-but-wrong delivery on clean or white-noise inputs, and on fading no more
   than `short`. Counted on every input.
4. **The equalizer ran.** Every candidate run that decoded a mode shows the equalizer's marker.
5. **The sixth pass.** If the candidate does not beat the four-pass form (p < 0.05), the four-pass form stands in,
   provided it passes rules 1 to 4.

If rule 1 or 2 fails on a path, that path keeps `short`. The `d50` cells are reported and cannot be adopted here.

## Limits

- One transmitter, the modem's own. The first study's 2400S gap on G4GUO Brain transmissions is not tested; that
  needs that study's case files and is a separate job.
- `modem.patch` is not in mARScom-modem. It applies to the first study's experiment commit `4293d72`.
- CPU figures compare cells. They are not a real-time figure for any machine.
- The live path's candidate gained 5 of 516 in screening. This run may well not confirm it.

## Files

| File | What it is |
| --- | --- |
| `screen_lib.py` | the confirmation plan; in the bundle it takes the place of the screening run's `screen_lib.py` |
| `build.sh`, `make_bundle.py` | the CI build and the deterministic bundle |
| `ci_measure.sh` | runs sample tasks in CI for the job files' limits |
| `gen_job.py` | writes both job files |
| `summarize.py` | applies the decision rule to the accepted results |

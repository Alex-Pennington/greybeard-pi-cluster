# m110a-screen-arm64: results

Aggregate results of the screening run of 2026-12-25, request `1798193387178966882-be4b00d0bd18`. Committed at Alex's request, for phase B of `m110a-c5` ([issue 31](https://github.com/Alex-Pennington/greybeard-pi-cluster/issues/31)). The job is described in [its README](../m110a-screen-arm64/README.md). All signals are synthetic, from one transmitter (mARScom).

1,549 of 1,549 tasks were accepted, on Raspberry Pi 4 boards. There are 516 inputs, and every cell decoded all of them. MF is the recording path (`m110a_rx`) and ML the live path (`m110_lan`).

- **Exact:** the delivered bytes equal the sent bytes, whether or not the receiver's quality check accepted the message.
- **Wrong:** the receiver accepted a complete message whose bytes are not the ones sent.

## Finding for phase B

**The selection rule does not see wrong messages on fading.** It counts them on clean and white-noise inputs only. On fading, every cell with `d50` or `d25` accepted some.

| Path | Cell | Exact | Wrong on fading |
| --- | --- | ---: | ---: |
| MF | `short+wide+p6` | 498 | 0 |
| MF | `short+wide+p6+d50` | 497 | 6 |
| ML | `short+p6` | 488 | 0 |
| ML | `short+p6+d50` | 497 | 3 |

On MF, `d50` adds nothing to `short+wide+p6`. On ML it gives 9 more exact messages and 3 more wrong ones. The confirmation run should count wrong messages on fading as well.

## All cells

Gain and loss are against `short` on the same input. "Worst row" is the largest net loss in one mode and condition. The last column is a median receiver CPU ratio; `short` and the other cell could run on different boards of the same model, so small differences mean nothing.

| Path | Cell | Exact | Gain | Loss | Worst row, % | Wrong, clean and white noise | Wrong, fading | CPU against `short` |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| MF | `short` | 460 | 0 | 0 | 0.0 | 0 | 1 |  |
| MF | `short+avg` | 455 | 0 | 5 | 12.5 | 0 | 0 | 0.97 |
| MF | `short+d25` | 478 | 28 | 10 | 8.3 | 2 | 22 | 1.00 |
| MF | `short+d50` | 484 | 27 | 3 | 0.0 | 0 | 9 | 1.00 |
| MF | `short+p2` | 391 | 0 | 69 | 62.5 | 0 | 0 | 0.96 |
| MF | `short+p6` | 488 | 28 | 0 | 0.0 | 0 | 1 | 1.04 |
| MF | `short+p6+d25` | 481 | 30 | 9 | 8.3 | 2 | 21 | 1.02 |
| MF | `short+p6+d50` | 490 | 33 | 3 | 0.0 | 0 | 9 | 1.03 |
| MF | `short+track` | 457 | 0 | 3 | 4.2 | 0 | 1 | 1.00 |
| MF | `short+wide` | 472 | 13 | 1 | 0.0 | 0 | 0 | 1.57 |
| MF | `short+wide+d25` | 495 | 38 | 3 | 4.2 | 1 | 11 | 1.52 |
| MF | `short+wide+d50` | 494 | 36 | 2 | 0.0 | 0 | 6 | 1.55 |
| MF | `short+wide+p6` | 498 | 38 | 0 | 0.0 | 0 | 0 | 1.84 |
| MF | `short+wide+p6+d25` | 496 | 39 | 3 | 4.2 | 1 | 11 | 1.78 |
| MF | `short+wide+p6+d50` | 497 | 38 | 1 | 0.0 | 0 | 6 | 1.81 |
| MF | `stock` | 161 |  |  |  | 3 | 0 |  |
| ML | `short` | 483 | 0 | 0 | 0.0 | 0 | 0 |  |
| ML | `short+avg` | 482 | 1 | 2 | 4.2 | 0 | 0 | 0.67 |
| ML | `short+d25` | 497 | 16 | 2 | 4.2 | 1 | 8 | 1.00 |
| ML | `short+d50` | 496 | 13 | 0 | 0.0 | 0 | 3 | 0.99 |
| ML | `short+p2` | 428 | 0 | 55 | 62.5 | 0 | 0 | 0.67 |
| ML | `short+p6` | 488 | 5 | 0 | 0.0 | 0 | 0 | 1.32 |
| ML | `short+p6+d25` | 498 | 17 | 2 | 4.2 | 1 | 7 | 1.32 |
| ML | `short+p6+d50` | 497 | 14 | 0 | 0.0 | 0 | 3 | 1.32 |
| ML | `short+track` | 474 | 0 | 9 | 16.7 | 0 | 0 | 0.66 |
| ML | `stock` | 159 |  |  |  | 3 | 0 |  |

## Exact deliveries by mode and condition

| Mode and condition | Inputs | MF `stock` | MF `short` | MF `short+wide+p6` | MF `short+wide+p6+d50` | ML `stock` | ML `short` | ML `short+p6` | ML `short+d50` | ML `short+p6+d50` |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 600S clean | 4 | 4 | 4 | 4 | 4 | 4 | 4 | 4 | 4 | 4 |
| 600S awgn-lo | 24 | 24 | 24 | 24 | 24 | 24 | 24 | 24 | 24 | 24 |
| 600S awgn-hi | 24 | 24 | 24 | 24 | 24 | 24 | 24 | 24 | 24 | 24 |
| 600S f2ms2hz-lo | 24 | 0 | 22 | 22 | 22 | 0 | 22 | 22 | 22 | 22 |
| 600S f2ms2hz-hi | 24 | 3 | 24 | 24 | 24 | 1 | 23 | 23 | 23 | 23 |
| 600S f2ms1hz-lo | 24 | 3 | 20 | 20 | 20 | 3 | 20 | 20 | 20 | 20 |
| 600S f5ms2hz-hi | 24 | 0 | 23 | 23 | 23 | 0 | 22 | 22 | 22 | 22 |
| 600S f0p5ms1hz-hi | 24 | 2 | 24 | 24 | 24 | 2 | 24 | 24 | 24 | 24 |
| 1200S clean | 4 | 4 | 4 | 4 | 4 | 4 | 4 | 4 | 4 | 4 |
| 1200S awgn-lo | 24 | 23 | 24 | 24 | 24 | 23 | 24 | 24 | 24 | 24 |
| 1200S awgn-hi | 24 | 24 | 24 | 24 | 24 | 24 | 24 | 24 | 24 | 24 |
| 1200S f2ms2hz-lo | 24 | 0 | 24 | 24 | 24 | 0 | 24 | 24 | 24 | 24 |
| 1200S f2ms2hz-hi | 24 | 0 | 24 | 24 | 24 | 0 | 24 | 24 | 24 | 24 |
| 1200S f2ms1hz-lo | 24 | 0 | 21 | 22 | 22 | 0 | 22 | 22 | 22 | 22 |
| 1200S f5ms2hz-hi | 24 | 0 | 24 | 24 | 24 | 0 | 24 | 24 | 24 | 24 |
| 1200S f0p5ms1hz-hi | 24 | 0 | 24 | 24 | 24 | 0 | 24 | 24 | 24 | 24 |
| 2400S clean | 4 | 4 | 4 | 4 | 4 | 4 | 4 | 4 | 4 | 4 |
| 2400S awgn-lo | 24 | 22 | 24 | 24 | 24 | 22 | 24 | 24 | 24 | 24 |
| 2400S awgn-hi | 24 | 24 | 24 | 24 | 24 | 24 | 24 | 24 | 24 | 24 |
| 2400S f2ms2hz-lo | 24 | 0 | 13 | 22 | 22 | 0 | 18 | 19 | 23 | 23 |
| 2400S f2ms2hz-hi | 24 | 0 | 13 | 22 | 22 | 0 | 17 | 19 | 22 | 23 |
| 2400S f2ms1hz-lo | 24 | 0 | 11 | 23 | 22 | 0 | 22 | 22 | 23 | 23 |
| 2400S f5ms2hz-hi | 24 | 0 | 13 | 20 | 20 | 0 | 17 | 19 | 19 | 19 |
| 2400S f0p5ms1hz-hi | 24 | 0 | 24 | 24 | 24 | 0 | 24 | 24 | 24 | 24 |
| **Total** | 516 | 161 | 460 | 498 | 497 | 159 | 483 | 488 | 496 | 497 |

## Wrong messages by mode and condition

Rows that are not listed have none in these cells.

| Mode and condition | Inputs | MF `stock` | MF `short` | MF `short+wide+p6` | MF `short+wide+p6+d50` | ML `stock` | ML `short` | ML `short+p6` | ML `short+d50` | ML `short+p6+d50` |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 600S f2ms2hz-lo | 24 | 0 | 0 | 0 | 1 | 0 | 0 | 0 | 2 | 2 |
| 1200S awgn-lo | 24 | 1 | 0 | 0 | 0 | 1 | 0 | 0 | 0 | 0 |
| 2400S awgn-lo | 24 | 2 | 0 | 0 | 0 | 2 | 0 | 0 | 0 | 0 |
| 2400S f2ms2hz-lo | 24 | 0 | 0 | 0 | 1 | 0 | 0 | 0 | 0 | 0 |
| 2400S f2ms2hz-hi | 24 | 0 | 1 | 0 | 1 | 0 | 0 | 0 | 0 | 0 |
| 2400S f2ms1hz-lo | 24 | 0 | 0 | 0 | 1 | 0 | 0 | 0 | 0 | 0 |
| 2400S f5ms2hz-hi | 24 | 0 | 0 | 0 | 2 | 0 | 0 | 0 | 1 | 1 |
| **Total** | 516 | 3 | 1 | 0 | 6 | 3 | 0 | 0 | 3 | 3 |

## The inputs with a missing marker or a fallback

Two inputs account for all of them.

**`600S/f2ms1hz-lo/08`: nothing was decoded, by any receiver.** This is the one input without the equalizer's marker, in all 24 study cells, and one of the two with a live-path fallback.

| | MF, all 16 cells | ML, all 10 cells |
| --- | --- | --- |
| `markers` | none | none |
| `fallbacks` | 0 | 1 |
| `mode` | `AUTO` | none |
| `exact` | no | no |
| Delivered | 0 bytes, one empty message, not accepted | no message, `bursts_seen` 1 |

`stock` failed in the same way, so the equalizer did not cause it. MF never determined a mode. ML noticed a burst and got no message from it.

**`600S/f2ms2hz-hi/02`: the live receiver fell back once, in all 10 cells, and still delivered in the study cells.**

| ML cells | `markers` | `fallbacks` | `mode` | `exact` | Accepted | `quality` |
| --- | --- | ---: | --- | --- | --- | --- |
| `stock` | none | 1 | 600S | no, 540 bytes | no | 1.33 |
| `short`, `+p2`, `+p6`, `+track`, `+avg` | `file 600 36` | 1 | 600S | yes | no | 2.30 to 2.51 |
| `+d50`, `+p6+d50` | `file 600 36` | 1 | 600S | yes | yes | 4.83 |
| `+d25`, `+p6+d25` | `file 600 36` | 1 | 600S | yes | yes | 6.89 |

The marker says `file` where the live path normally says `block`: after the fallback, the message was decoded by the whole-record path. On this input the reported quality rises as the diagonal falls, with the same bytes delivered. If that holds generally, the quality check is looser with `d50` and `d25`, which could explain their wrong messages. That is a guess from one input and has not been checked.

## Time and memory on a Pi 4

| | Measured | Job file |
| --- | --- | --- |
| Smoke task | 30.1 s | 110 s limit |
| Median task | 225 s | 354 s expected |
| Longest task | 447 s | 1,320 s timeout |
| Largest memory bound | 328 MiB | 448 MiB reserved |

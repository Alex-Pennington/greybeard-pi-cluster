# Decoding recordings of MIL-STD-188-110 test signals

Decodes recorded test signals on both kinds of node, the Pi 4 boards (arm64) and the x86 hosts, with the receivers the live stations use. A radio sends known test signals, a receiver records them, and the cluster decodes afterwards. The design comes from [PRIVATE-DECODE.md](../receiver-timing/PRIVATE-DECODE.md).

Two public demonstration jobs share this directory: [`recording-decode-arm64`](../recording-decode-arm64/) and [`recording-decode-x86`](../recording-decode-x86/). Their recordings are synthetic and made inside each task. Modem: [mARScom-modem](https://github.com/Alex-Pennington/mARScom-modem) `60b761e02412290ef3103170ef14234890f1d859`.

**Not run yet on a Pi 4 board, on a cluster host or on a real recording.** All results below are synthetic signals on GitHub's hosted runners.

## Segment format

One recording segment is two files:

- `NAME.wav`: 48 kHz, 16-bit, mono PCM.
- `NAME.json`, with exactly these keys:

| Key | Value |
|---|---|
| `schema` | `recording-segment/1` |
| `receiver` | `serial`, `appc` or `appd` |
| `mode` | the expected mode as the tools name it (`600S`, `3200VL`, `D3S`), or null |
| `known` | null, or a list with one `{"generator": "conformance", "seed": N, "bytes": N}` per burst, in the order sent |
| `signal_s` | seconds of signal, a number |

Nothing in it says when, where or on which frequency. `conformance` data is `numpy.random.Generator(PCG64(seed)).bytes(bytes)`, what the modem's conformance runner sends for a row without a test pattern. `mode` is only recorded: each receiver finds the mode by itself. `4800S` names a serial and an Appendix C mode, and `receiver` tells them apart.

## Decode one segment

From the unpacked bundle:

    python3 -I decode_task.py --segment NAME.wav --task-id ID --out RECORD.txt --work-dir DIR

It calls the unmodified receive functions of the bundle's `conformance/stream_rx.py`, which drive the receivers as the stations do. Those return only the longest burst, so `decode_task.py` listens in and keeps all of them. A segment may hold several bursts, silence, noise before and after, and a low level.

Exit 0 means that a record was written, whatever was decoded. Exit 2 means that there is none: a bad input, or a receiver that did not run.

## The record

One text file per segment, `KEY VALUE` lines, no audio:

1. **Head:** format, task ID, segment name, input SHA-256, receiver and its SHA-256, modem commit, machine, expected mode, `signal_s`, length, known data.
2. **Each `burst N`:** `start_s` and `end_s` as the receiver gives them, mode found, `eom`, the receiver's own lines unchanged behind `rx.`, and `bits` (count and hex). With known data also `known_burst`, `compared`, `wrong`, `missing` and `extra`. Without it, the line `no error count`.
3. **Each `lost N`:** a burst that was sent and not received. All its bits are `missing`.
4. **Each `unread N`:** something the receiver detected and did not read as a burst.
5. **`total`** of all bursts, processor seconds and peak memory of the receiver.

- **Matching.** Received bursts are matched to sent ones in order, so that the sum of wrong, missing and extra bits is smallest.
- **Counting** is by position from the first bit, as the conformance runner counts. A slip therefore shows as many wrong bits.
- **Appendix C** delivers bits only for a burst that it calls clean. Any other counts as found, with all bits missing.
- **Times.** `m110_lan` gave a burst's end 0.5 to 2 s late on the synthetic segments. The other two were within 0.1 s.
- **Memory.** `peak_mib` ends with how it was read (`maxrss`, `vmhwm`, or `upper-bound` where a confined slot hides the receiver), as in [receiver-timing](../receiver-timing/README.md#what-is-measured).

The record holds the received bits. For private recordings it is as private as the recording.

## The demonstration

One task per mode, 99 on each kind of node. A task makes two segments of two bursts each, with 3 s between the bursts and 2 s of silence around them, then decodes each with the command above:

| Segment | Signal |
|---|---|
| `clean` | nothing added |
| `noisy` | noise 10 dB above the mode's requirement, 20 Hz offset, 50 ppm clock error |

- **Requirement:** the mode's line in the bundle's `110D.json`, in 3 kHz: the line with one fixed path where the rate has one, else its line with the lowest SNR. The table has such lines for one interleaver per rate, so a rate's other interleavers take the same line. `demo.json` names the line used.
- **Rates without a fixed-path line:** 75 to 1200 bps serial. Their lines are for fading channels, so 10 dB above them is an easier test than for the other modes.
- **SNR correction.** The simulator averages the signal's power over the silent gap too. The task corrects for that, and stops if its own figure for the bursts' level and the simulator's differ by more than 0.25 dB.
- **Data per burst:** 8, 12 or 24 s, by interleaver.

**The 99 modes** are those the bundle's `tools/live_110a.py` and `conformance/summary_page.py` name: 13 serial, 31 Appendix C and 55 Appendix D at 3 kHz.

- 4800 bps serial exists as `4800S` only (no data path for `4800L`).
- 12800 bps Appendix C exists with the ultra-short interleaver only.
- `summary_page.py` also names `D0U`. It does not exist: `m110d_tx` answers "WID 0 has no ultra-short".
- `live_110a.py` can also report `600H` and `1200H`. No transmitter for them is in the bundle, so they are not tested.

Task names carry the station's `C` for Appendix C: `decode/C3200VL/s1`.

@@RESULTS@@

## Verifier and summary

`verify_decode.py` accepts a decode whatever it found. It rejects a record of another task, seed, build, modem commit or machine, and one made under other conditions. It also makes the known data again from the seeds, compares it with the received bits in the record and requires every count to be the same. The smoke task, Appendix C 3200S, must have decoded all four bursts without an error.

`qualify/` in each job folder holds its cases: `good`, a real attempt from CI, and one change each in `other-task`, `other-build`, `tampered-counts` and `tampered-bits`.

    python3 -I summarize.py ACCEPTED_DIR [ACCEPTED_DIR ...]      # the requests' accepted/ folders

It prints one table per kind of node: bursts found, EOM, bits, errors, the receiver's own quality figure, processor time and memory for each mode. The three receivers do not measure quality alike.

## Build and check

[`recording-decode.yml`](../../../.github/workflows/recording-decode.yml) builds both bundles through `build-bundle.yml` (two passes, byte-identical, attested) and runs every task on hosted runners under the job files' limits. `build.sh` takes the bundle of [receiver-timing](../receiver-timing/) and adds the scripts of this directory. The eight modem binaries have the same hashes as in the reviewed receiver-timing jobs.

@@BUNDLES@@

    python3 -B test_record.py
    python3 -B test_verify.py
    python3 -B test_job.py                 # needs PyYAML
    python3 -B provision/general_job.py check workloads/mars-suite/recording-decode-x86/job.yaml      # and -arm64

To run one task by hand, from the unpacked bundle:

    python3 -I demo_task.py --task-id decode/D3S/s1 --mode D3S --seed 1 --attempt-dir out --work-dir work
    python3 -I verify_decode.py --task-id decode/D3S/s1 --mode D3S --seed 1 --attempt-dir out --exit 0

## Not part of this

- **Cutting and packing recordings** into segments: a separate piece of work. The segment format above is the interface.
- **Private recordings.** They need a private input per task ([PRIVATE-DECODE.md](../receiver-timing/PRIVATE-DECODE.md#what-would-have-to-change)). Never put a recording into a public bundle.

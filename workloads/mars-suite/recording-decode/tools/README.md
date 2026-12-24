# From a recording to decode tasks

A Radioberry sends known test signals in bursts, an SDRplay receives them, a Pi records. These tools check the recording, cut it into one segment per burst and pack the segments into jobs for this cluster. Start with bench recordings over a cable.

**Tested on synthetic signals only.** No recording from a radio, no Pi 4 and no x86 host of the cluster has been through this yet.

| File | |
|---|---|
| [`cut.py`](cut.py) | recording to segments, a list for each node type and a private map (Python 3.11 or later, NumPy) |
| [`pack.py`](pack.py) | segments and the decoder bundle to restricted jobs, with every command (standard library) |
| [`limits.py`](limits.py) | the one table of how long a segment a node can take |
| [`verify_segment.py`](verify_segment.py) | goes into the bundle: the controller's check of each result |
| [`check_no_audio.py`](check_no_audio.py) | run by [`no-recordings.yml`](../../../../.github/workflows/no-recordings.yml) on every pull request |

## Rules

- A recording, a segment, a bundle and the map are private. They never go into Git, CI, an issue or a pull request. `.gitignore` leaves out `*.wav`, `*.iq`, `*.cs16` and `*.cs24_32`, and the check refuses audio by name and content.
- `job.yaml` says nothing about the traffic: task IDs `seg/000001`, the node type, and which tasks need the loopback network (the serial receiver). Mode, seed and length are inside the bundle.
- Work in `local/`, which Git ignores, on the controller.

## The way

**1. Record** on the Pi with the recorder of the receiver project. It writes `NAME-00000.wav`, `NAME-00001.wav` and so on, each with `NAME-00000.wav.json`. If you recorded I/Q (`.cs16`, `.cs24_32`), make the WAV first with the recorder's own tool: `cut.py` does not read I/Q.

**2. Write the schedule** of what was sent, one JSON object per line and burst, in the order sent:

```json
{"start": "2030-01-01T00:00:00Z", "length_s": 13.2, "receiver": "serial", "mode": "600S", "seed": 11, "bytes": 900}
{"start": "2030-01-01T00:00:19Z", "length_s": 10.9, "receiver": "appc", "mode": "3200S", "seed": 12, "bytes": 4000}
```

`start` is UTC, or a number: seconds after the recording's first sample. It may be 2 s off. `length_s` is the whole burst, preamble to end. `receiver` is `serial`, `appc` or `appd`; `mode` is the tools' name (600S, 3200VL, D3S) or null. `seed` and `bytes` are those of the conformance generator, or both null: then the result has no error count.

**3. Copy** the recording and the schedule from the Pi to `local/recordings/` on the controller, and cut:

    python3 -B workloads/mars-suite/recording-decode/tools/cut.py local/recordings/NAME local/cut-1 --schedule local/recordings/sent.jsonl

Without a schedule, for one receiver and at most one mode in the whole recording:

    python3 -B .../cut.py local/recordings/NAME local/cut-1 --receiver serial --mode 600S

Read every `WARNING`. Exit 0: every burst is in a segment. 3: something was left out, and it says what. 1: nothing usable. `local/cut-1/` now holds `segments/`, `arm64.txt`, `x86.txt` and `PRIVATE-map.jsonl`. To send a segment to the other node type, move its line.

**4. Pack**, once for each list that is not empty. `DECODER.zip` is the reviewed bundle of [`recording-decode`](../) for that node type, `HEX` the `bundle.sha256` in its `job.yaml`:

    python3 -B .../pack.py arm64 local/cut-1 DECODER.zip local/jobs-1 --decoder-sha256 HEX
    python3 -B .../pack.py x86   local/cut-1 DECODER.zip local/jobs-1 --decoder-sha256 HEX

**5. Stage, run, keep the results, delete.** Each job folder has a `COMMANDS.txt` with the exact lines, which `pack.py` also prints. They are for the cluster agent: a restricted bundle is registered by a reviewed change and never through CI. `ci_bundle.REFUSE` must cover the job names first.

**6. Read the result.** `results/seg-000001.txt` is the record of one segment: the bits, the receiver's own quality lines and, with known data, the errors. `PRIVATE-map.jsonl` says which recording and moment it was.

**Deleting is by hand.** A board drops the bundle when the request ends. The controller and every x86 host keep it on disk until the lines of step 4 in `COMMANDS.txt` have run. An x86 host that was off then still has it.

## How it cuts

- **Joining.** Every file's SHA-256, format and sample count must match its sidecar, or nothing is written. Files are joined by `first_sample`, so a burst may run across files. Missing samples read as silence.
- **With a schedule** each burst is looked for within 2 s of its time. If the level shows both its edges, and they fit its length within half a second, it is cut there. If not (a weak signal, a gap at the edge) the segment takes 2 s more on each side, so the burst is inside wherever it lies.
- **Quiet.** Every segment has at least 1 s on both sides, unless the recording ends sooner. Bursts too close for that share a segment, with one `known` entry each. If they are for different receivers they are left out, loudly. **Leave at least 9 s between bursts when you send**: then each gets its own segment even when none shows in the level and every time is 2 s off.
- **Without a schedule** a burst is what stands 6 dB (`--threshold-db`) above the quietest tenth of the recording, between 300 and 3300 Hz. Pauses up to 2 s (`--join-s`) count as fades. This needs a clear signal and a steady noise floor, as on a cable. On the air use a schedule: a burst that begins or ends in a long fade can lose that part.
- **Gaps.** A segment that touches a recording gap is still cut and listed, but marked `gap` in its list and the map, with a warning. The segment's own JSON has fixed keys and cannot say it. `edge` marks one that the recording's start or end may have cut off.

## Limits

`python3 -I limits.py` prints the table.

| | Pi 4 | x86 | receiver memory per minute | |
|---|---|---|---|---|
| 75 bps | 2 min | 23 min | 112 MiB | measured |
| 150 bps | 2 min | 23 min | 112 MiB | estimated |
| 300, 2400 bps | 17 min | 23 min | 11 MiB | measured |
| 600, 1200 bps | 17 min | 23 min | 11 MiB | estimated |
| 4800 bps | 6 min | 22 min | 48 MiB | measured |
| Appendix C 3200, 6400, 9600 | 8 min | 23 min | 31 MiB | measured |
| Appendix C, other rates | 8 min | 23 min | 31 MiB | estimated |
| Appendix D WID 0, 7, 10, 13 | 27 min | 23 min | none | measured |
| Appendix D, other WIDs | 27 min | 23 min | none | estimated |

- **Measured** means on GitHub's hosted runners at 120 s and 296 s of signal ([`receiver-timing`](../../receiver-timing/README.md)), carried on in a straight line. **No node of the cluster has measured any of it.** Replace the figures when the timing jobs have run.
- **On x86 memory is not what ends it.** One file in an x86 bundle may have 128 MiB (`x86_stage.py`), which is 23.3 minutes of audio. At 4800 bps the rule of one hour per task comes first, at 22 minutes on the slowest host.
- A mode of null takes its receiver's worst row.
- **Bundle size.** A board holds the ZIP and its unpacked copy in memory beside the task: 675 MiB free at the start, less 128 the worker keeps free, less the task. An x86 bundle is at most 512 MiB unpacked. `pack.py` counts both and makes several jobs when one is too small. A segment that does not fit alone is refused. Every board of a request gets every segment of its bundle.

## Test

    python3 -B test_cut.py
    python3 -B test_pack.py              # needs PyYAML, as the controller does
    python3 -B test_check_no_audio.py

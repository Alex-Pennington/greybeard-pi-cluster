# p1-core1228-hour99-arm64

On identical synthetic input, does the mARScom-modem core candidate `7277795f`, built as shipped, deliver what the baseline
delivers, in each of the 99 station modes, over 3,600 s of data per mode? Synthetic, offline, one primary run. A
regression comparison, not a conformance test.

## Arms and pins

* Baseline: mARScom-modem `8441166b4dd64f29d19ceba52734959649945981`, the last modem core with a complete run of this test.
* Candidate: `7277795f3b98a300d80f2be224141048cc38aed0` (branch `candidate/1228`): main `e51e98ab` (the 75 bps excision
  repair, PR #93) plus PR #90 (survivor ring) plus PR #91 (Appendix C probe recovery).
* The candidate is built **as shipped**: `M110A_RESEARCH_SURVIVOR_RING` is not defined and no option is set, in either arm.
  **This run does not exercise the two opt-in features**: the survivor ring of PR #90 and the buffered probe recovery of
  PR #91 (`RxConfig::busy_recovery`, off by default). The ring, enabled, ran this same test on the older base in
  greybeard-pi-cluster PR #94 (`p1-ring84-hour99-arm64-v3`).
* The candidate changes six files and `build.sh` refuses any other list: in `third_party/m110-modem`,
  `docs/m110a-75bps.md`, `src/m110a/m75_excise.h`, `src/modem/viterbi.h` and `test/test_m75.cpp`; in
  `third_party/m110b-appc`, `src/appc_rx.cpp` and `src/appc_rx.h`.
* Data: the hour of greybeard-radioberry `docs/HOURS_99.md`, made by `hour99.py` in the standard library. The preflight
  checks it against `tools/bench_set.py` at radioberry `76dccac0`. Mode list: greybeard-pi-cluster `19fd35c8`
  `workloads/mars-suite/recording-decode/modes.py`, copied in `hour99.py`.
* NumPy: the wheel `numpy-2.1.3-cp313-cp313-manylinux_2_17_aarch64.manylinux2014_aarch64.whl`, SHA-256
  `c181ba05ce8299c7aa3125c27b9c2167bca4a4445b7ce73d5febc411ca692e43`, is shipped whole in the bundle (`make_bundle.py`
  refuses any other file) and unpacked by `task.py` into the task's work directory. `pins.json` records the same hash.
* Both arms are static arm64 builds of the same compiler run. `pins.json` in the bundle names every binary's SHA-256 and
  which receivers differ. `make_bundle.py` refuses a bundle unless `m110_lan` and `appc_rx` differ between the arms and
  `m110d_rx` is byte-identical. The two `m110d_rx` arms are therefore the control for determinism.

## Tasks

5,940 tasks: 99 modes x 60 segments. A segment is one transmission of 60 s of data: the 2047-bit pattern of ITU-T O.153
in the bit order of greybeard-radioberry `docs/HOURS_99.md`. The pattern runs on unbroken from one segment to the next, so a
mode's 60 segments carry the same 3,600 s of data as the hour of HOURS_99.md. **They are 60 separate transmissions, each with
its own preamble and end of message, not one continuous reception.** A continuous hour does not fit a board. HOURS_99.md
measured 1.4 to 7.3 GB for a serial receiver over a whole hour, and a task has at most 675 MiB and one hour.

Each task:

1. makes the segment's signal with the baseline transmitter at 9,600 Hz, as `bench_set.py` and the conformance runner do;
2. passes it through the modem's channel simulator `m110d_chan`, built from the baseline with the runner's flags and called
   through the runner's own `run_m110d_chan`, which refuses a clipped run. It uses the figures of the HOURS_99.md bench
   cable: one path, 20 Hz offset, 50 ppm clock error, 40 dB in 3 kHz, seeded by the task. The cable's player filter is
   not applied, because its code would not fit the review;
3. feeds the one cable file to the baseline and to the candidate live receiver, in turn, through the modem's
   `conformance/stream_rx.py`, as `hours_decode.py` does. Even seeds run the baseline first and odd seeds the candidate;
4. writes `result.json` and each arm's delivered bytes, zlib-compressed. `task.py` starts every process through a wrapper that sets the parent-death signal (SIGKILL), except `m110_lan`,
which `tools/live_110a.py` starts with its own hook (SIGTERM), and
kills and waits for every child in a `finally` path, so a receiver is not left running when feeding it raises.

Serial receivers talk to their DTE over 127.0.0.1, hence `network: loopback`. The conformance runner starts `m110_lan`
with `--bind 127.0.0.1` (`tools/live_110a.py`, `Modem`). In `third_party/m110-modem/m110_lan/main.cpp` that one flag is
the address of all three of its sockets: the TCP data port and the rci port (the listener function binds `cfg.bind`) and
the UDP port (`inet_pton` of `cfg.bind`, then `bind`). None of them is open to another host. The modem source is in the
review through `submission.json` (`also_read`: mARScom-modem at the baseline and at the candidate).

## What the verifier checks

`verify.py` reads `result.json` and each `got-*.z` with a bound: a result of more than 1 MiB is rejected. A delivered
stream is rejected when it gives more than 4 x the segment's length plus 64 KiB (a guard against a zip bomb, not a test of
the receiver), and when it is truncated or not one whole zlib stream. A stream longer than the segment but under that cap is
a measurement: its extra bits are errors. Every rejection prints its reason. `verify.py` makes the segment's payload again
from the pattern. It decompresses each arm's delivered bytes and checks their SHA-256 and length against the record. It
counts wrong, missing and extra bits itself, positionally from the first delivered bit as the modem runner does, and requires
the record to match. The exact flag must follow from the record, and `failed` must be null or a message of at most 400
characters. The receiver binaries must be the pinned ones, the arm order must follow the seed, and the `identical` flag must
follow from the two arms. A wrong decode and a receiver that failed are accepted as measurements. The smoke task
`seg/2400S/00` must be exact in both arms and identical. Exit 3 means the stream path could not set itself up; it is a failed
attempt and is retried.

Verdict of a segment, recomputed by `verify.py` and `summarize.py` from the two arms and never from the task's `identical`
flag: `identical` (neither arm failed, the arms agree); `differs` (the arms disagree, which includes a failure in exactly one
arm: a crash only in the candidate is a regression finding); `failed` (both arms failed, so there is no comparison, even
when the two messages agree and the flag says identical). Verdict of a mode: `failed` when any segment of it is `failed`,
else `differs` when any segment differs, else `incomplete` when a segment is missing, else `identical`. `summarize.py`
counts the failed segments of each arm with the arm's `failed` messages (last 400 characters) and lists the segments that
differ and those that failed. Its `refused` list holds only results that cannot be read as a segment of this job, each with
its `reason`.

Qualify cases come from the real smoke attempt, the one attempt the measurement keeps. Each rejected case changes one
thing; the accepted cases on `seg/2400S/01` show a failure in one arm, in both arms, and a stream over the segment but under the cap. One is a consistently restated wrong decode, rejected only because the smoke task must be exact.

## Reproduce one task from the unpacked bundle

```sh
mkdir -p out work
python3 -I task.py --mode 2400S --segment 0 --seed 841000 --attempt-dir out --work-dir work
python3 -I verify.py --mode 2400S --segment 0 --seed 841000 --attempt-dir out --exit 0
```

## What would make the answer wrong

* A receiver that is nondeterministic on one input. The two arms of `m110d_rx` are the same binary, so a difference there
  shows nondeterminism, not the candidate.
* A candidate change that is not in its binaries. Refused by `make_bundle.py` and visible in `pins.json`.
* Reading this run as evidence for either opt-in feature. Neither is enabled.
* Reading segments as continuous reception, or the bench cable as a table channel. Neither is claimed.

## End report requested

Run `python3 -I summarize.py ACCEPTED_DIR` over the job's accepted results and post the JSON (or attach it) with its
SHA-256. Its verdict per mode is `identical`, `differs`, `failed` or `incomplete`. A segment with no accepted result is missing,
not failed. Please list separately every task that failed all three attempts, with its last exit status and the last
lines of its log, and every segment where the arms differ, with the `exact` flag of each arm from its `result.json`,
so that losses and gains can be read. Report CPU per arm and receiver family as figures only. Tasks
share boards, so no speed claim follows from them.

## How a difference is read

The excision repair may change what the 75S and 75L receivers do. Each segment is read from its two arms, by the exact
flag of `verify.py`:

* **Loss:** the baseline delivers the segment exactly and the candidate does not. One loss fails the candidate.
* **Gain:** the candidate delivers the segment exactly and the baseline does not. It is reported.
* A segment that differs with neither arm exact, or with both exact, is neither. It is reported with both arms' figures.
* A segment with no accepted result cannot be read, so the run does not pass with one missing.

`summarize.py` lists the segments that differ and those where both arms failed, and counts the exact segments per arm and
mode. Equal counts do not exclude a loss offset by a gain, so each listed segment is read from its own `result.json`.

## Differences from p1-ring84-hour99-arm64-v3

* Candidate pin: `7277795f` in place of `10108a14`. The baseline pin is the same.
* No `-DM110A_RESEARCH_SURVIVOR_RING`: the candidate is built with no flag, and `candidate_cxxflags` in `pins.json` is empty.
* `build.sh` allows the six changed files above in place of `viterbi.h` alone, and uses its own build path and ZIP name.
* `make_bundle.py` requires `m110_lan` and `appc_rx` to differ and `m110d_rx` to be identical. v3 required only that
  `m110_lan` differ.
* The job name in `gen_job.py` and `job.yaml`, the pins that follow from the build, `submission.json`, `qualify/` (from
  this job's own smoke attempt) and this file.
* The section on how a difference is read, and the two `exact` flags in the end report.

The modes, segments, seeds, channel, limits, `task.py`, `verify.py`, `hour99.py` and `summarize.py` are unchanged. Their
comments and the schema name `p1-ring84` name the job they were first written for.

## Memory limit

`peak_ram_mib` is 448, as in v3. The baseline arm needs it: on four 75 bps segments its receiver goes over 320 MiB
(`findings-75L-memory.md`). That file records the v2 and v3 pins, not this candidate.

## Measured

<!-- measured: submit.py writes this part -->
<!-- /measured -->

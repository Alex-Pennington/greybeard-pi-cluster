# candidate-1228-arm64

## Question

Does the mARScom-modem merge candidate `7277795f3b98a300d80f2be224141048cc38aed0` pass on ARM64 boards? The control is
`8441166b4dd64f29d19ceba52734959649945981`, before the 75 bps excision repair (pull request 93 of that repository).
Synthetic, offline, one primary run. The loopback tests are in `candidate-1228-lan-arm64`.

1. `m75test/default`: does the repository's `test_m75` pass all 70 cases?
2. `edge/...` (17 tasks): a 75S or 75L message of about 60 s that ends in digital silence. Does the candidate deliver
   the exact payload with 0 excised frames? What does the control do, and what is each receiver's peak memory?
3. `unit/...` (23 tasks): do the compiled tests of the release suite and of the `rx`, `tx` and `lan` groups
   (`tools/m110_modem.py`) pass?

## The 75 bps tasks

The task id is `edge/MODE/BYTES/cutSAMPLES/CHANNEL/SEED`. The payload is `BYTES` seeded random bytes. `modem_tx_wav`
sends it at 48 kHz with 0.5 s of lead and no tail. `chan` passes that through the modem's `m110d_chan` (40 dB in
3 kHz, 20 Hz offset, 50 ppm, seeded); `clean` does not. `cutSAMPLES` samples are then cut from the end, which stops the
transmitter inside the flush bits, and 2 s of zeros are appended, as `conformance/stream_rx.py` appends them.
`m75_edge.cpp`, built once against each arm, runs `ModemRX` in AUTO, once on the whole recording and once streaming.
Each run is its own process and reports its own `VmHWM`.

This is not the chain of the `p1-ring84-hour99` jobs, which makes the signal at 9,600 Hz with NumPy and receives it
through `m110_lan`. Their four hit segments are not repeated byte for byte.

On x86 builds, the control excises 1 frame, whole and streaming, on these seven inputs, and the candidate none: 75L
`cut4000/chan/11`, `cut2000/chan/43`, `cut3900/clean/11`, and 75S `cut8900/clean` at 530, 533, 575 and 578 bytes. The
control's streaming receiver then peaks near 310 MiB against about 200 MiB. On the other ten inputs neither arm excises.

## Reproduce one task

From the unpacked bundle:

```sh
mkdir -p out work
python3 -I task.py --task-id edge/75L/562/cut4000/chan/11 --seed 11 --attempt-dir out --work-dir work
python3 -I verify.py --task-id edge/75L/562/cut4000/chan/11 --seed 11 --attempt-dir out --exit 0
```

## What the verifier checks

* `unit/` and `m75test/`: the test's exit status is 0, its summary line with the complete count appears once, the
  number of `PASS` lines is the full count and no line says `FAIL` (the table is in `plan.py`). `test_m75` must also
  show the excision cases that the repair added. `test_appd_preamble` prints nothing, so it must have printed nothing.
  The line of `bench_channel` holds a speed figure, which is not judged.
* `edge/`: the candidate, whole and streaming, delivered the payload that the verifier makes again from the seed, with
  success and end of message and 0 excised frames; the recording ends in the 2 s of silence; a `chan` task's simulator
  reported its seed and no clipping. The control is an observation: a wrong payload, excised frames or a failed
  receiver are accepted when the record is well formed.

`qualify/` holds an accepted case of each kind and one rejected case for each of these checks.

## What would make the answer wrong

* An arm built from another commit. `build.sh` fetches each by its hash and checks it.
* Reading a control that excises nothing on the boards as a repair that did nothing: the hit is about 1 dB over the
  threshold and ARM64 rounding can move it. The report must give the control's figures with the candidate's.
* Reading `peak_rss_kib` of the whole and streaming runs as one figure. They are separate processes.

## Not run here

* NumPy or SciPy tests: `hfchansim_freq_tones`, `hfchansim_freq_loopback` (`rx`); `harris_tx_loopback`, the five
  `tx_loopback_*` tests, `rx_end_fade`, `tx_noise_gate`, `harris_melpe_scorer` (`tx`); `appa_rx_stream`, `appa_lan_75`
  (`lan`). The boards have the standard library only.
* `server_output_dir` (`tx`): its server listens on all interfaces and has no option to bind.
* The release suite's Python tests (`appa_tx`, `m110a_check`, `payload`, `archive_check`, `air_preflight`): not
  compiled tests.
* Tests in none of the four sets, such as `test_mode_read` or `appd_long_*`.

## Memory and time

<!-- measured: submit.py writes this part -->
Measured peak RSS 334.7 MiB and 121.1 s for the longest task measured, on GitHub's hosted arm64 runner: 4 of 41 tasks, one per group ([run](https://github.com/Alex-Pennington/greybeard-pi-cluster/actions/runs/52424774091)).
<!-- /measured -->

The largest process tree measured on x86 is the control's streaming 75L receiver, 314 MiB. The longest task on x86 is
`appc_test --quick`, 108 s.

## End report requested

Accepted and failed tasks, with the last lines of each failed log. For each `edge/` task and arm, whole and streaming:
exact payload, excised frames and `peak_rss_kib`.

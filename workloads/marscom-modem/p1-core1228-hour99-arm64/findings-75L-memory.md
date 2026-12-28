# Which arm goes over 320 MiB on 75L/11, 75L/27, 75L/30 and 75S/43

## Verdict

Both arms go over, by the same amount and through the same allocation. Neither arm is at fault alone. PR #90 is not the
cause: it changes only `src/modem/viterbi.h` (`git diff --stat 8441166 10108a1`), and the code that grows is the 75 bps
stream path, which is the same in both arms.

The process that grows is the receiver, `m110_lan`, in each arm. The channel simulator and the transmitter end before
the receivers start, and they peak at 30 to 64 MiB.

On these four segments the receiver's narrowband-interference excision reports one or two hit frames. The hit is a
false one, at the edge where the burst stops and the 2 s of digital zeros that stream_rx appends begin. From that hit on,
the stream keeps a constant-modulus FFT buffer (`CmStream`) sized to the next power of two over the whole burst: 2^22
complex floats for `z` (32 MiB) and the same again for `roots` (32 MiB, grown 8 to 16 to 32 MiB). That adds about 88 MiB
in 30 ms, at the end of the input. The receiver then peaks at 299 to 311 MiB, against 219 to 224 MiB on the controls.
With task.py's own 64 MiB, the process tree reaches 340 to 343 MiB, over the job's `peak_ram_mib` 320 (gen_job.py:19).
The controls reach 267 to 269 MiB.

The canceller itself never runs on these segments: `finish_receive` calls `cm_cancel` only when `p > 0`
(m75_rx.h:738), the decode is exact with `p = 0`, and the allocation log shows no `cm_cancel` buffer. So the 64 MiB holds
no result.

Whose fault: the baseline modem's (both arms), triggered by the job's input. The memory limit of 320 MiB sits 20 to 23
MiB under what the unchanged baseline receiver needs on these inputs. Deciding whether the repair is in the program
(the excision false hit at a zero edge, or the buffer kept for a canceller that is not used) or in the limit belongs to
the owner (RULES.md).

## Measurements

Host Munin (x86_64, 8 cores), 2026-12-28. Each segment was run once with the job's task.py, hour99.py and verify.py,
byte-identical to this branch's copies and taken from the v2 job bundle. The binaries were x86 builds of the pinned
modem commits (base 8441166, cand 10108a1, cand with `-DM110A_RESEARCH_SURVIVOR_RING`). Every process in the tree was
polled every 0.1 s for VmRSS and VmHWM.

| segment | seed | wall s | tree peak MiB | base m110_lan VmHWM / RSS MiB | cand m110_lan VmHWM / RSS MiB | task.py MiB | excised_frames |
|---|---|---|---|---|---|---|---|
| 75L/11 | 840111 | 20.4 | 340.8 | 304.8 / 290.5 | 309.7 / 295.5 | 64.1 | 1 |
| 75L/27 | 840127 | 23.6 | 339.5 | 306.8 / 291.9 | 308.6 / 294.3 | 64.0 | 1 |
| 75L/30 | 840130 | 23.9 | 341.9 | 310.6 / 295.6 | 310.5 / 296.8 | 63.7 | 1 |
| 75S/43 | 840043 | 22.3 | 342.6 | 298.8 / 297.8 | 304.6 / 293.3 | 63.8 | 2 |
| 75L/10 (control) | 840110 | 23.7 | 268.7 | 221.8 / 221.8 | 223.8 / 223.8 | 63.7 | 0 |
| 75L/12 (control) | 840112 | 24.1 | 267.2 | 219.0 / 219.0 | 222.3 / 222.3 | 63.7 | 0 |

- modem_tx_wav peaked at 13 to 64 MiB and m110d_chan at 30 to 50 MiB. Both had exited before the first receiver started.
- Every task exited 0, and every arm was exact. The two arms were identical in every segment.
- verify.py rejected each run only because the x86 receiver is not the pinned arm64 binary.
- `excised_frames` is taken from the receiver's own `[RX M75]` line in modem.log, and it is the same in both arms.

### The curve, each receiver (seconds from its start, RSS MiB)

- 75L/11 cand: 128 at 1 s, 155 at 3 s, 192 at 5 s, 212 at 6 s, a peak of 310 (HWM) at about 7 s, then 54 until the end.
  base: the same, to within 3 MiB.
- 75L/10 (control): 121 at 1 s, 145 at 3 s, 177 at 5 s, 213 at 7 s, a peak of 222 at about 8 s, then 44.
- The rise is linear while the 60 s of audio is fed faster than real time. The two cases match until the end of the
  input. Only the step at the end differs: about +90 MiB on the failing segments, +9 MiB on the controls.

### Allocations of 8 MiB and more (LD_PRELOAD logger, 75L/11 cand against 75L/10 base)

Both runs share: 2 x 44 MiB `SlidingAcq`, 2 x 29.5 MiB matched-filter `y` (the raw and the clean Track), 14 MiB
excision output, 19.9 MiB `rf75` and 18.8 MiB raw samples. These take the receiver to about 220 MiB.

Only the failing run then adds, within 30 ms at the end of the input, under `CmStream::push < stream_75`: 32 MiB `z`,
then `roots` at 8, 16 and 32 MiB (each growth frees the last). RSS went from 221.5 to 310.5 MiB. All of it is freed when
ModemRX is destroyed, about 0.15 s later. The baseline arm of 75L/11 logs the same six CmStream events. The logger did
not change the peaks: 310.1 and 305.2 MiB on 75L/11, 222.8 and 223.5 MiB on 75L/10.

### Why these four segments (an offline copy of the detection step)

numpy was run over each segment's 48 kHz receiver input plus the 2 s zero tail, with excise()'s detection
(4096-point Hann, hop 1024, band carrier +/-1650 Hz, floor as the pooled median of +/-1000 Hz over +/-32 frames / ln 2,
hit above 20 dB). The frame that straddles the end of the signal comes out at:

- 75L/11: 20.9 dB, 75L/27: 21.1 dB, 75L/30: 20.9 dB and 75S/43: 20.4 dB. All four are hits.
- 75L/10: 19.3 dB and 75L/12: 18.8 dB. Neither is a hit.

Without the zero tail, no frame of any segment passes 16.1 dB. So the hit is the abrupt end of the burst into digital
zeros: the zero frames pull the pooled median floor down, and the last frame's spectrum crosses 20 dB by up to 1 dB
depending on the segment's last symbols. Inference: the margin is set by the payload and the phase at the end of the
burst. This model aligns frames to the file, not to `rf75`, and it finds 1 hit for 75S/43 where the receiver reports 2.

## What is NOT DETERMINABLE here

- The arm64 figures. This was x86. The cluster receipts do not record per-process memory. The accepted segments' peak
  of at most 253 MiB on arm64 is below this host's control tree of 268 MiB, so the two measurements differ in method
  or in platform. The +88 MiB step from a 2^22-point buffer does not depend on the platform.
- Which arm the cluster guard killed at 27.9 to 32.9 s. The x86 runs show both arms cross 320 MiB in the tree. Inference:
  on arm64 the kill falls at the end of the first arm's input, whichever arm the seed puts first (odd seeds: cand first).

## Commands

Workspace: proofs/.work/ of this worktree (git-ignored). bx/ holds the v2 bundle's sources with the x86 builds from the
P0 worker's bl/.

- `./runmem.sh MODE SEG`: memwatch.py polls the tree around
  `env -i PATH=/usr/bin:/bin HOME=$W TMPDIR=$W/tmp python3 -I bx/task.py --mode MODE --segment SEG --seed SEED --attempt-dir runs/MODE-SEG/out --work-dir runs/MODE-SEG/work`,
  then verify.py.
- The same command, with `LD_PRELOAD=shim/bigalloc.so BIGALLOC_DIR=...`, for 75L/11 and 75L/10. Then
  `python3 -I resolve.py BIN LOG` maps the return addresses to nm symbols.
- `python3 -I hits.py runs/*/work/cable.wav`: the offline detection model.

## Code (mARScom-modem at 8441166, paths in third_party/m110-modem unless given)

- `src/m110a/m75_rx.h:1022-1042` `Stream::advance`: `if (hit && !eof) cm.push(rf);` at :1036. One hit anywhere selects
  the excised branch for the burst.
- `src/m110a/m75_excise.h:240-256` `CmStream::push`: `z.resize(n)` (:244) and `roots.resize(h * 2)` (:249), with n the
  power of two at or above the burst's sample count. For about 70 s at 48 kHz that is 2^22.
- `src/m110a/m75_excise.h:47` `detect_db = 20.0`; :160-165 the pooled median floor; :183 the hit test.
- `src/m110a/m75_rx.h:738`: `cm_cancel` runs only when `!r.preamble || r.p > 0.0`.
- `api/modem_rx.cpp:3012-3019` `stream_75` drives `Stream::advance`; :3040 `finish_receive`.
- `m110_lan/main.cpp:1926`, `:1968`: decoder sample rate 48000.
- `conformance/stream_rx.py:45`, `:108` (modem repository root): 2.0 s of zeros after the audio.

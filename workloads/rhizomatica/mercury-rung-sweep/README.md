# Mercury rung sweep on CCIR channels

## Question and scope

How much does each of Mercury's OFDM data modes deliver over S/N on the standard CCIR 520-2 / ITU-R F.1487 Watterson channels, and how much do the results vary from seed to seed? Mercury (Rhizomatica, GPL-3.0) is the HF modem of the HERMES project.

- Implementation: `utils/rung_sweep` in Rhizomatica/mercury at `227497082532743d5bc92a8451bf09cd171b6b4a`.
- Channel model: Mercury's own Watterson engine (`common/watterson.c`). It uses a complex Gaussian tap with a Gaussian Doppler spectrum, validated in Mercury's `docs/CHANNEL-MODEL.md`. Presets come from that file's table.
- Modes: `datac1`, `datac3`, `datac17`, `qam16c2`, `qam64c2` (the shipped modes `rung_sweep` names in its header).
- Channels: `awgn`, `ccir-good`, `ccir-moderate`, `ccir-poor`, `ccir-flutter`.
- Exclusions: no ARQ sessions, no on-air or sound-card paths, and no candidate (`x:`) modes.

## Reproduce one task

```
git clone https://github.com/Rhizomatica/mercury && cd mercury
git checkout 227497082532743d5bc92a8451bf09cd171b6b4a
make -C modem/freedv && make -C utils rung_sweep        # TO CONFIRM
mkdir -p out
utils/rung_sweep datac3 100 -5 20 1 ccir-poor 7 > out/datac3.ccir-poor.s07.txt
```

The arguments are `rung_sweep <mode> <trials> <lo> <hi> <step> [channel] [seed]`. Trials are bursts per S/N point. The S/N axis is in 3 kHz, at the transmitter's peak. The seed is the only source of randomness, so a retry with the same task ID reproduces the same rows. Scratch is the `out/` directory only.

## Verify the result

- **Reference case:** `datac1`, `awgn`, seed 1, 20 trials, from −10 to +20 dB. TO RECORD: the exact rows from an x86_64 baseline at the pinned commit. The verifier then requires an ARM64 run to match them row for row, as the KG7HF replay (#5) did.
- **Negative control:** the same mode and channel at −20 dB must deliver 0 bursts. A run that delivers bursts there is rejected.
- **The verifier rejects:**
  - missing or duplicate S/N points;
  - rows out of order;
  - non-numeric fields;
  - any row where delivered > acquired or acquired > trials;
  - a file whose header names a different mode, channel or seed than its task ID.
- **Raw artifacts kept:** each task's stdout file and its exit status.

## Scale and recover

- **Tasks:** 5 modes × 5 channels × 10 seeds = 250 tasks.
- **Task IDs:** `<mode>.<channel>.s<seed>`, which are stable across retries.
- **Resources:** one CPU per task, no input files, text output. Peak RAM, scratch and duration are TO MEASURE on one Pi 4 with the largest mode (`qam64c2`) on `ccir-poor` before execution is requested.
- **Duplicates:** a second file for one task ID is a duplicate, and an identical one is dropped.
- **Incomplete results:** a file that fails the verifier is incomplete, and its task is retried with the same seed.
- **Worker profile:** nothing beyond the offline profile is expected.


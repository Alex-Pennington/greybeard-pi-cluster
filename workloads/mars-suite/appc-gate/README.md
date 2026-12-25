# appc-gate: shared scripts of the Appendix C gate jobs

The Appendix C receiver of mARScom-modem (`third_party/m110b-appc`) marks a burst `clean` by per-rate limits on block
SNR and soft BER. These jobs gather what those limits are chosen and checked on, with the modem unmodified at the
commit in `modem_commit.txt`. Synthetic signals only: no RF, no recordings, no network.

| Job | Sets | State |
| --- | --- | --- |
| [`appc-gate-arm64`](../appc-gate-arm64/README.md) | `calib`, `heldout1`, `calib_other`, `repeat`, `timing` | job file here |
| `appc-gate2-arm64` | `heldout3` (seeds 300001-300100), `heldout4` (seeds 400001-400100) | plan code only |

**Job 2's seeds stay unseen until the limit is frozen.** Do not run any trial of seeds 300001-300100 or 400001-400100
anywhere before that, not in CI either. CI measurements use seeds 900001 up.

| File | What it is |
| --- | --- |
| `appc_gate_lib.py` | the plan: sets, seeds, the split of a point and the packing into tasks |
| `cost.tsv` | runner CPU seconds per trial and per 60 s decode, which the packing projects from |
| `gate_task.py` | one task: run `appc_sim` points, or write a signal with `appc_tx` and time `appc_rx` |
| `verify_gate.py` | accept or reject one attempt |
| `merge.py` | rebuild the modem's `results/` files from accepted attempts and summarize the timings |
| `build.sh`, `make_bundle.py`, `modem_commit.txt` | the static CI build and the deterministic bundle |
| `ci_measure.sh`, `ci_split.py` | CI only: sample tasks under one CPU, and split against whole |
| `gen_job.py` | writes `../<job>/job.yaml` |

## Splitting a point

A trial is fixed by its seed alone: `appc_sim.cpp` seeds the payload, the channel and the noise of trial `t` from
`seed0 + t`, so neither the seed range nor `--threads` changes a record. Each sim task runs `--threads 1`, the one CPU
a Pi task gets. A point runs as one `appc_sim` line unless it is projected above 25 minutes.

Every field of a split point's line is rebuilt exactly from its parts except `payload_ber`: a line prints it to three
digits and prints neither bit errors nor bits. `merge.py` weights the parts by their payload bits, which it derives
from the seeds as `appc_sim` does, so the figure can differ from a whole run's in the last digit. `summary.txt` names
every split point with a nonzero `payload_ber`. The records, which the limits are chosen from, are exact.
`ci_split.py` compares split against whole on seven points in every CI run.

## Merge

```bash
python3 -I merge.py BUNDLE_DIR OUT_DIR ACCEPTED_DIR
```

It fails on a missing, doubled or extra task or trial. Records come out in seed order within a point; the modem's
committed files are in thread completion order. `repeat` differences from the modem's `heldout2` files are listed as
`MISMATCH` lines in `summary.txt`; they are findings, not errors.

## Job 2

1. Commit the chosen limit to mARScom-modem, and put that commit in `modem_commit.txt`.
2. In `.github/workflows/appc-gate.yml`, build `appc-gate2-arm64` (the job name selects the sets). Its CI sample
   must not run tasks of `heldout3` or `heldout4`: run the smoke task only, and take memory and time from job 1.
3. Write the job file: `python3 -I gen_job.py write appc-gate2-arm64 PINS.json COMMIT`, with an `evidence.tsv` and
   `qualify/` cases in `../appc-gate2-arm64/`.

The smoke task expects one clean burst at 33 dB; a limit that fails that fails the smoke task.

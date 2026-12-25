# m110a-screen: shared scripts

The scripts, patch and CI inputs of the job in [`../m110a-screen-arm64`](../m110a-screen-arm64/README.md), which holds
the job file, its evidence and the full description. Changing a file here (other than the `.md` files) rebuilds the bundle
through `.github/workflows/m110a-screen.yml`.

| File | What it is |
| --- | --- |
| `screen_lib.py` | the plan: inputs, equalizer cells, tasks |
| `screen_task.py` | one task: make the signal, run each receiver cell, write `result.json` |
| `verify_screen.py` | accept or reject one attempt |
| `modem.patch`, `modem_commit.txt` | the receiver changes under test and the mARScom-modem commit they apply to |
| `kaiser.txt` | the 48 kHz / 9.6 kHz converter filter of the first study |
| `build.sh`, `make_bundle.py` | the CI build and the deterministic bundle |
| `ci_measure.sh` | runs sample tasks in CI for the job file's limits |
| `gen_job.py` | writes `../m110a-screen-arm64/job.yaml` |
| [`RESULTS.md`](RESULTS.md) | what the run of 2026-12-25 found, per cell and per mode and condition |

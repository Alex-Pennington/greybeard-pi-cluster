# C12800US clean EOM and the weakest payload bit on ARM64

## Question

Can a waveform comparison correct a clean but wrong 240-byte delivery
without introducing a wrong bit? This is an offline shadow comparison
only. It cannot authorize release or change receiver events.

[Preliminary study and frozen criteria](https://github.com/Alex-Pennington/mARScom-modem/blob/c9dc17302147ea84a2358e8082bbc41a298c5415/tests/sindri/90/global769-results.md)
on Linux x86_64 measured 13 to 20 exact deliveries on 20 prior inputs
and 12 to 14 on 16 held-out inputs, with no new wrong bits or losses.
Two held-out wrongs remained on the same seed as both gains. The
[stock modem](https://github.com/Alex-Pennington/mARScom-modem/tree/8441166b4dd64f29d19ceba52734959649945981/third_party/m110b-appc)
uses the default variant. The second build adds a trace of both
blocks. Both tools count completions and consumed samples. Tasks
require equal native output and bytes with and without the trace in
file and stream paths. Each task includes an exact 120-byte control.

## Design

One known smoke (7700100, all four exact unchanged), nine bridge
tasks (7610104, 7660101–104, 7690101–104) and 24 fresh tasks
(7700101–124). Four paired conditions use the same payload and
noise draws per seed. They are aligned, advanced or delayed by 0.45
sample using fixed 65-tap Kaiser sinc coefficients (beta 8.6), or
given a 0.25 echo after 20 samples. Use 48 kHz PCM16 and Gaussian
sigma 900 then 4 with seed offsets 9000000 and 37000000 respectively.
The two clamp operations round to nearest even and bound to ±32767.

Only a clean delivery with one unique weakest absolute likelihood
is eligible. Keep ties. Re-render stock bytes and one flipped bit
using the native transmitter. Use streaming QR for the same 49-tap
least squares problem as the NumPy study. Fit only on windows where
both predictions share all samples. Select the rival only on strictly
lower squared error over the other windows. The local QR port matched
all 12 decisions on bridges 0, 3 and 5 within 0.001 absolute difference
in cost differences. ARM floating point may differ. Compare input
hashes before attributing any discrepancy to a receiver.

## Verification and interpretation

The controller regenerates truth, reconstructs delivered bytes from
bit error positions and checks both path digests. It recomputes the
global choice from per-64-bit first and second minima. It checks
segment energies against the independent residual expansion and
Cauchy bound, then recomputes the selected digest. These checks rely
on native observations. They do not independently reconstruct analog
signals or rerun a decoder on the controller. Only compact synthetic
witnesses are returned. Negative cases alter identity, choice, energy
or bit index. Failed tasks count as missing.

Require 34 unique verified tasks, all short controls, bridge outcomes
per the linked study and a fresh gain. Any new wrong bit, newly
wrong delivery or exact loss fails the comparison. Report native
clean flags, nonclean cases, residual wrongs, gains and losses per
arm, CPU and memory. Keep smoke and bridge out of the 96 fresh pairs.
Use seeds as the independent units for uncertainty. A completed job
alone establishes no gain. No inference about other modes or live use.

## Reproduce one task

From the repository root on Ubuntu 24.04 with Python 3.12, Git, Bash,
G++ and unzip, choose a new scratch directory.

```sh
set -eu
export OUT=$(mktemp -d)
bash workloads/marscom-modem/sindri-i23-global-arm64/build.sh
cd "$OUT"
unzip -q sindri-i23-global-arm64.zip
chmod +x appc_rx appc_tx observer fit
mkdir result work
python3 -I task.py --task-id smoke --seed 7700100 --attempt-dir result --work-dir work
python3 -I verify.py --task-id smoke --seed 7700100 --attempt-dir result --exit 0
```

## Measured

<!-- measured: submit.py writes this part -->
Measured peak RSS 27.2 MiB and 3 s for the longest task measured, on GitHub's hosted arm64 runner: 2 of 34 tasks, one per group ([run](https://github.com/Alex-Pennington/greybeard-pi-cluster/actions/runs/52442674721)).
<!-- /measured -->

# I28 · Local 600S playback check on ARM64

Sindri · December 31 · One ARM64 primary. No soak. Offline only.

Does a veto on an already approved 600S claim preserve the correct
claim and flag a remerged one-bit error on the same equalized data?
The [frozen public study](https://github.com/Alex-Pennington/mARScom-modem/blob/20b8372081ee8d54d8865450fd45b49a66fb3e21/tests/sindri/90/local1102p.md)
observed 5→0 false approvals in 280 supplied errors including 2→0
in 140 held out, with all 14 true approvals preserved. No spontaneous
receiver result. The scalar source here is byte-identical to
[the port](https://github.com/Alex-Pennington/mARScom-modem/blob/20b8372081ee8d54d8865450fd45b49a66fb3e21/tests/sindri/90/scalar1102p.py).
The build checks its hash. No external source fetch.

## Scope

This isolates the veto. Its input is 144 frames of 40 complex symbols
after equalization and de-rotation. Normalize a correct point to +1.
The last two frames of each block are excluded. Each real and imaginary
noise component uses twelve uniforms minus six scaled to variance
0.4 times ten to the power −SNR/10. This approximates white noise,
with symbol energy 1, 2400 symbols/s and nominal 3 kHz bandwidth.
The first arm is the supplied prior approval at the veto boundary.
The second applies the candidate to those same observations. An
error changes the claimed sign at mapped data points, leaving probes
alone. The fixture derives positions in read order. The screen maps
them forward. No alternative learns the injected bit or expected bytes.

One clean smoke, then 32 fresh independent seeds 11027000–31, even
at 5 dB and odd at 6. For each seed, one correct prior approval and
16 supplied wrong approvals, bits 258, 335, 336 and 24 in each of
four blocks. Two prior refusals must stay refused. Read result rows
as block, bit, prior approval, screened approval and best log fit
advantage in thousandths. Row −1 is correct. Rows −2 test refusals,
with frame count in place of bit and no score.

Report all paired transitions. Fail on any true loss, changed refusal,
missed injected error, missing or invalid result or failed smoke.
Exclude smoke. Group by seed, level and bit. Compare 32 true,
512 altered and 64 refusal controls. The claims within a seed are
dependent. The baseline flags are controlled inputs, never stock
error rates. This tests neither front-end acquisition nor how often
stock actually approves an error. No sensitivity or field inference.
CPU includes generation. RSS is for the task. No timing gate.

## Reproduce

From this folder with Python 3.13 and the standard library, run

~~~sh
d=$(mktemp -d)
python3 -I task.py admit-11027000 11027000 "$d" "$d"
python3 -I verify.py admit-11027000 11027000 "$d" 0
~~~

The verifier recomputes the task using the same scalar code, checks
the exact quantized input digest, all ordered transitions and scores,
and independently checks the clean known answers. Valid adverse
results count. Resource counters must be positive integers.

## Measured

<!-- measured: submit.py writes this part -->
Measured peak RSS 21.9 MiB and 0.3 s for the longest task measured, on GitHub's hosted arm64 runner: 1 of 33 tasks, one per group ([run](https://github.com/Alex-Pennington/greybeard-pi-cluster/actions/runs/53027471811)).
<!-- /measured -->

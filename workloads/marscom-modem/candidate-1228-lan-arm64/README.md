# candidate-1228-lan-arm64

## Question

Do the loopback tests of the mARScom-modem merge candidate `7277795f3b98a300d80f2be224141048cc38aed0` pass on ARM64?
They are `appa_lan_dte` and `appa_lan_110d` of the `lan` group (`tools/m110_modem.py`). The other compiled tests are in `candidate-1228-arm64`.

Each test is the repository's own script, run against a static build of `m110_lan`. The scripts and the server
talk over 127.0.0.1 only, hence `network: loopback`. `task.py` kills and waits for every process that a test leaves, also
after a time limit. Not run: `appa_rx_stream` and `appa_lan_75` of the `lan` group, which need NumPy, and
`server_output_dir` of the `tx` group, whose `m110a_server` listens on all interfaces and has no option to bind.

## Reproduce one task

From the unpacked bundle:

```sh
mkdir -p out work
python3 -I task.py --task-id unit/appa_lan_110d --seed 0 --attempt-dir out --work-dir work
python3 -I verify.py --task-id unit/appa_lan_110d --seed 0 --attempt-dir out --exit 0
```

## What the verifier checks

The test's exit status is 0, its summary line appears once, the number of `PASS` lines is the full count (125 and
112) and no line says `FAIL`. `qualify/` shows one failed check, a wrong exit status, cut output and another task's
result being rejected.

## What would make the answer wrong

* A build of another commit. `build.sh` fetches it by its hash and checks it.
* A test that depends on real time failing on a slower board. `network: loopback` gives each task a board to itself.

## Memory and time

<!-- measured: submit.py writes this part -->
Measured peak RSS 89.6 MiB and 19.8 s for the longest task measured, on GitHub's hosted arm64 runner: 1 of 3 tasks, one per group ([run](https://github.com/Alex-Pennington/greybeard-pi-cluster/actions/runs/52407604996)).
<!-- /measured -->

On x86 the longest, `appa_lan_dte`, takes 122 s and the largest peaks at 54 MiB.

## End report requested

Accepted and failed tasks, with the last lines of each failed log.

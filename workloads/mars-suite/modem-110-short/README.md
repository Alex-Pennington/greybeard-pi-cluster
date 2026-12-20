# MIL-STD-188-110 modem: pre-checks and short runs

## Question and scope

The mARScom modem conformance plan ([mARScom-modem#2](https://github.com/Alex-Pennington/mARScom-modem/issues/2)) runs each performance-table line of MIL-STD-188-110A, 110B (with Appendix C) and 110D through the plan's runner. A line goes: seeded known data, then our transmitter, then the `m110d_chan` Watterson channel simulator (checked against ITU-R F.520), then our receiver, then a bit-error count. 91 of the 116 table lines can run; 25 are gaps (mARScom-modem#18, #19, #20).

This workload asks the cluster for the parts that fit a 1 GB node (Alex, 2026-12-20: Pi cluster for short runs, a large-memory host for full length):

- **smoke**: one known-answer task.
- **zero**: the plan's zero-impairment pre-check on all 91 lines, 30 s each. Every line must give 0 errors.
- **knownbad**: the known-bad pre-check on all 91 lines, with SNR set 10 dB under the line's value (or to -10 dB for sync and 40 dB+ lines). Every line must fail.
- **short**: one exploratory run per line at the table's channel and SNR, shortened to fit 1 GB: 60 s for 110A/110B/110D serial lines, 300 s for Appendix C and D lines. These records carry `"conformance": false`. **They are not conformance results.** The JITC 110B procedure is one continuous run for the full duration, and full-length lines need 1.8–12 GB.

Excluded: full-length conformance runs (a separate host), the codec2 cross-check, and any RF. Application code stays in mARScom-modem.

## Reproduce one task

Source: `https://github.com/Alex-Pennington/mARScom-modem` at `a7594169f354b167c62ca47d1b573ba5b1f1f08b` (branch `conf/lowmem`).

    git clone https://github.com/Alex-Pennington/mARScom-modem && cd mARScom-modem
    git checkout a7594169f354b167c62ca47d1b573ba5b1f1f08b
    sudo apt install -y git python3-numpy python3-scipy cmake g++ make   # if the image lacks them
    JOBS=1 sh build.sh build      # about 1 GB while compiling m110a_rx: build once with swap, or cross-compile

Cross-compiling on an x86_64 host and copying the binaries to each node also works: `conformance/cluster.md` at the commit has the exact commands. The binaries are `build/bM/bin/{modem_tx_wav,m110a_rx,m110d_tx,m110d_rx}`, `build/dsp/{appc_tx,appc_rx}` and `build/conformance/m110d_chan`. Note that aarch64 TX audio differs from x86 by 1 LSB in about 0.05% of samples, so run the whole job on one architecture.

Run one task. Set `TMPDIR` and `CONF_SCRATCH` to the node's own disk, and use one `WORK` directory per task:

    export TMPDIR=$SCRATCH CONF_SCRATCH=$SCRATCH
    python3 -I conformance/run_line.py ROW --build build --out OUT --work WORK --max-rss-mb 600 \
        --data-seed 1 --chan-seed 1 GROUP_FLAGS
    echo $? > OUT/exit

| Group | GROUP_FLAGS | Task ID |
|---|---|---|
| smoke | `--precheck zero --seconds 30` with ROW = `110B-C-3200VL-awgn` | `smoke/110B-C-3200VL-awgn/d1c1` |
| zero | `--precheck zero --seconds 30` | `zero/<row>/d1c1` |
| knownbad | `--precheck known-bad --seconds 30` | `knownbad/<row>/d1c1` |
| short | `--seconds 60` (rows `110A-*`, `110B-<rate>*`, `110D-<rate>*`) or `--seconds 300` (rows `*-C-*`, `*-D-*`) | `short/<row>/d1c1` |

ROW comes from `rows.txt`, 91 lines. There are 1 + 91 + 91 + 91 = 274 tasks. Seeds are fixed by the task ID, never by the worker or the retry.

Exit codes: 0 pass (for a pre-check, the pre-check is satisfied), 1 BER fail, 2 run error (tool failure, simulator clipping, or the memory guard tripped above 600 MB, with no valid result), 3 gap.

## Verify the result

    python3 -I verify_task.py GROUP OUT/<row>__*.json "$(cat OUT/exit)"

`verify_task.py` (this directory, standard library only) accepts a task only when:
- the record has its required fields;
- the recorded peak memory is 600 MB or less;
- the outcome matches the group:
  - **smoke**: 96,000 bits, 0 errors, exit 0;
  - **zero**: exit 0 and 0 errors;
  - **knownbad**: exit 0 with result `fail`;
  - **short**: exit 0 or 1 and `"conformance": false`.

It rejects anything else, including every exit 2.

- **Reference case:** the smoke task, checked 2026-12-20 at this commit on x86_64.
- **Negative control:** the knownbad group, which proves the counter detects errors.
- **Reference values:** the 91 zero and knownbad answers are in mARScom-modem `conformance/records/precheck-*` at the commit.
- **Raw artifacts:** the decision needs only the JSON records. No audio leaves the node; the runner deletes it.

## Scale and recover

- **Tasks:** 274, each independent, one CPU, one at a time per node.
- **Resources:** peak memory measured on x86_64 is 80–390 MB per task, with a 600 MB guard. Scratch is up to about 250 MB, freed when the task ends; the output is one record of a few kB.
- **Duration:** on x86 a task took about 30 s to 4 min of compute. Allow 4× on a Pi 4. The longest are the 300 s Appendix C Poor short runs.
- **Duplicates:** a retry reruns the same task ID with the same seeds and must reproduce `bit_errors` and `received_sha256`. Two accepted records for one ID that disagree mean a fault: report both. A task with no record, or no `exit` file, is incomplete.
- **Returning results:** return the records (not audio) to the requester; they go into mARScom-modem under `conformance/records/` with the node architecture noted.
- **Needs beyond the offline profile:** none for running. A one-time build or copy of binaries is needed. Building on the node needs `cmake`, `g++` and about 1 GB with swap.

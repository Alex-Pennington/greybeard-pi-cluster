# Design: decoding private on-air recordings on the cluster

**Built for the Pi boards, not for the x86 hosts** (2026-12-24): [private task input](../../../MANAGEMENT.md#private-task-input) and the [recording tools](../recording-decode/tools/README.md), which is where to look for how it works. The text below is the design as it was written before, kept for the x86 part. This describes a later workload, `air-decode`, and what this repository would have to change first. It is written from the code of this repository; the modem's own options were not read. Points marked *unproven* need a check.

## The task

One task decodes one segment of one recording.

| | |
|---|---|
| In | a 48 kHz 16-bit mono WAV; the mode; the known data, as a generator name and seed, or none |
| Receiver | chosen by mode: serial `m110_lan --rx-fast`, Appendix C `appc_rx --stream-48k`, Appendix D `m110d_rx --stream`, fed unpaced as in these timing jobs |
| Out | one text record, `decode.txt`, and nothing else. No audio leaves the worker |
| Exit | 0 for every completed decode, also when nothing was acquired |

**The record** is `key value` lines: format version, task ID, input SHA-256, segment start and length, mode, receiver and its SHA-256, modem commit; `acquired`, `eom`, delivered bits; the received bits as hex; with known data also the alignment offset, compared, wrong, missing and extra bits; the receiver's own quality lines, copied unchanged with a `rx.` prefix; processor seconds and peak memory. What quality figures each receiver prints is *unproven* here: list them from the modem before fixing the format.

**Segments.** Cut on the controller, before submission. A cut inside a transmission loses the burst for a receiver that joins at the preamble, so cut in the gaps, or overlap segments by at least one whole transmission and drop duplicates by start time. The segment length per mode comes from [`summarize.py`](summarize.py), the smaller of its `1 h` and, on a board, `Pi memory` columns. Whether a receiver takes several transmissions in one stream is *unproven*; these jobs time one long transmission.

**Errors against known data** can only be counted when the sender used a known pattern. Otherwise the record holds bits and quality figures and no error count, and says so.

## How private input can reach a worker today

Only one thing travels to a worker: the bundle ZIP, pinned by SHA-256 in a public `job.yaml`.

- **Pi boards:** `provision/general.yml` copies `bundle.zip` to a RAM folder; `general_worker.py` unpacks it there. The folder is removed when the request ends.
- **x86 hosts:** `provision/x86_bundles.yml` uploads the ZIP and unpacks it on the host's disk, on every enabled host. No step that deletes a staged bundle after its request was found.
- **Task parameters** (`params`) are public text of at most 160 plain characters. They cannot carry a recording.
- **No download:** tasks have no network (`constraints.offline`). On a board that is a rule and not a barrier, unless the task declares `network: loopback`.

**The one route that exists** is the restricted bundle ([MANAGEMENT.md](../../../MANAGEMENT.md#intake-ci-attested-bundles)): build the ZIP on a private host with the recordings inside, stage it on the controller with `general_job.py stage`, and never use CI. It needs no runner change, but it fits badly:

1. Every board and host gets every recording, not only its own segment.
2. A board holds the ZIP and its unpacked copy in RAM. One minute is 5.5 MiB, so 5 minutes of audio cost about 55 MiB and an hour cannot fit.
3. An x86 bundle is at most 512 MiB unpacked (`provision/x86_stage.py`): about 93 minutes of audio in all.
4. The recordings stay on the x86 disks after the request.
5. Each new batch needs a new bundle, a new pin and a merged registration.

It is good enough for a first trial of a few minutes on x86, if the operator deletes the staged copies by hand afterwards.

## What would have to change

A private input per task, so that a worker gets only its own segment and loses it when the task ends.

1. **`provision/general_job.py`**
   - `load()`: accept an optional `input` per task, `{sha256, bytes}`, with a size limit per architecture, and a placeholder `{input}`. Today unknown task keys are refused.
   - A private store on the controller, `local/controller/workloads/inputs/SHA256`, owner-only, filled by a new `stage-input` command that checks the hash. Enqueue refuses while an input is missing.
   - The assignment carries the hash. The receipt records it, and `verify()` compares it.
2. **Pi lane:** a step in `general.yml` that copies one input to the board's RAM folder after the bundle and removes it in an `always` step; `general_worker.py` checks its hash, counts it in the memory check and deletes it before packing the receipt.
3. **x86 lane:** the same in `x86_general.py`, `x86_lane.py`, `x86_slot.py` and `x86_task.py`: upload beside the slot, read-only under Landlock, removed with the slot's scratch, also after a crash or a lost connection. This is the largest part, because the gate and the disk accounting pin what a slot may hold.
4. **Pins:** these files are in the reviewed code and worker lists. Every queued request changes its fingerprint and earlier receipts stop crediting, so deploy between requests. This is controller code: the autoqueue does not install it, a person does.
5. **Verifier:** it runs on the controller, in the sandbox, and sees the bundle and the attempt only. It can check that the record names the task's input hash, but it cannot decode again unless the sandbox also gets the input.
6. **Publishing paths:** add the workload to `ci_bundle.REFUSE`. Check that nothing reports more than counts:
   - `endreport.py` posts counts, and its question asks for a detailed report on a public issue. That report must stay aggregate.
   - The public feed carries no general workload's job, but the viewer shows task IDs on the private page.
   - The receipt holds the received bits. Receipts stay under `local/`, which Git ignores.
7. **`.gitignore`** ignores `/local/`, not `*.wav`. Add `*.wav`, and a check that fails a pull request holding audio.

## Rules for the public job file

`job.yaml` and the registry are public, so the task list must say nothing about the traffic. Use task IDs such as `seg/000123`. Put in no time, frequency, station, channel, tester or file name. The mode is visible; if that is too much, keep the mode in the private input. The input's SHA-256 is visible too: it reveals nothing by itself, but lets anyone who already has the file recognise it. If that matters, put a random 32-byte prefix in front of the WAV before hashing.

The map from `seg/000123` to the recording stays on the controller, beside the results. Results go back to the owner from `accepted/`, never through an issue or a pull request.

## Order of work

1. Run the two timing jobs and read the segment lengths off the tables.
2. Trial with the restricted bundle on x86, using synthetic recordings only.
3. Review and build the private input, x86 first or Pi first as the timing figures say.
4. Test deletion with a synthetic marker file: after success, failure, timeout, a lost board and a stopped request, search the worker for it.
5. Only then stage a real recording.

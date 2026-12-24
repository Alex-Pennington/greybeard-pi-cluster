# Progress: make recording-decode-x86 run in an x86 slot

- Started. Cause: `demo_task.py` starts `sys.executable`, which the x86 slot's Landlock rules refuse.
- Next: a CI check under the rules of `provision/x86_task.py`, shown failing on today's sources, then the fix.
- `slot_check.py` and the CI job `slot` added, with today's `demo_task.py` unchanged: run 51486619433 failed with `PermissionError: /usr/bin/python3` on all four tasks, as on the hosts.
- `demo_task.py` runs its steps in forked children; `test_demo.py` tests them. The workflow can compare all records with an earlier run.
- Run 51487088111 (commit 85a476e): slot check passes, all 99 modes decode without an error on both architectures. x86 job.yaml, evidence and verifier cases are from it.
- Running: 51487807306, all 99 modes under the slot rules and a comparison of every record with run 51483303719.
- Every record compared: no result differs from run 51483303719; only when a serial receiver notices the end of a burst varies, also between runs of the unchanged code. Final run: 51490572613.

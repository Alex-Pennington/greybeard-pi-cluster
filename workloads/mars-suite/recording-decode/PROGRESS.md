# Progress: make recording-decode-x86 run in an x86 slot

- Started. Cause: `demo_task.py` starts `sys.executable`, which the x86 slot's Landlock rules refuse.
- Next: a CI check under the rules of `provision/x86_task.py`, shown failing on today's sources, then the fix.
- `slot_check.py` and the CI job `slot` added, with today's `demo_task.py` unchanged: this run must fail with the PermissionError.

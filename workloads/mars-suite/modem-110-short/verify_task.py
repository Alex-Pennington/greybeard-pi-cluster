#!/usr/bin/env python3
"""Accept or reject one finished modem-110-short task. Usage: verify_task.py GROUP RECORD.json EXIT_CODE.
Exits 0 when the task's outcome is the expected one for its group, nonzero otherwise."""
import json, sys

group, path, code = sys.argv[1], sys.argv[2], int(sys.argv[3])
r = json.load(open(path))
need = ("bits_sent", "bit_errors", "result", "seeds", "modem", "run_time")
missing = [k for k in need if k not in r]
if missing:
    sys.exit(f"reject: record lacks {missing}")
mem = (r["run_time"].get("memory") or {}).get("peak_mb")
if mem is None or mem > 600:
    sys.exit(f"reject: peak memory {mem} MB missing or over 600")
if group == "smoke":
    ok = code == 0 and r["bits_sent"] == 96000 and r["bit_errors"] == 0
elif group == "zero":
    ok = code == 0 and r["bit_errors"] == 0
elif group == "knownbad":
    ok = code == 0 and r["result"] == "fail"
elif group == "short":
    ok = code in (0, 1) and r.get("conformance") is False
else:
    sys.exit(f"reject: unknown group {group}")
print(f"{'accept' if ok else 'reject'}: {group} {r.get('row_id')} bits={r['bits_sent']} errors={r['bit_errors']} exit={code} peak_mb={mem}")
sys.exit(0 if ok else 1)

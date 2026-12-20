#!/usr/bin/env python3
"""Write job.yaml (schema_version 2) for the ARM64 peak-memory measurement. Reuses ../modem-110-short.

Usage: python3 -I gen_job.py PINS.json [OUT]
PINS.json is the output of make_bundle.py (the same bundle and pins as modem-110-short). Needs PyYAML.
The tasks are the two 60 s short rows and the two known-bad rows below, then the runner's numerics self-check
(conformance/selfcheck.py) last; the commands, argv, verifier and pins
come from modem-110-short/gen_job.py, so only the task list and the resources are written here.
"""
import json, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SHORT = HERE.parent / "modem-110-short"
sys.path.insert(0, str(SHORT))
import gen_job as S
import verify_task as V

PEAK_RAM_MIB = 480           # the most a task can hold at the 690 MiB admission floor (see README): 501 MiB less a margin
SMOKE = ("short", "110A-2400L-2f-2ms-1hz")          # passes at 60 s on x86 (exit 0), so it is a known-answer smoke
SHORT_ROWS = ("110A-2400L-1fixed", "110A-2400L-2f-2ms-1hz")
KNOWN_BAD_ROWS = ("110A-2400L-2f-2ms-5hz", "110B-2400L-2f-5ms-1hz")
RESOURCES = dict(cpus=1, peak_ram_mib=PEAK_RAM_MIB, scratch_mib=64, timeout_seconds=3600, output_mib=1,
                 min_available_mib=690, expected_seconds=600)


def spec(pins):
    rows = (SHORT / "rows.txt").read_text().split()
    tasks = [S.task("short", r, seconds=V.short_seconds(r)) for r in SHORT_ROWS]
    tasks += [S.task("knownbad", r) for r in KNOWN_BAD_ROWS]
    tasks.append(S.task("selfcheck", V.SELFCHECK_ROW))      # last: a selfcheck FAIL must not stop the measurements
    assert all(t["params"]["row"] in rows for t in tasks[:-1])
    commands = dict(
        selfcheck=dict(argv=["/usr/bin/python3", "-I", "conformance/selfcheck.py"], exit_codes=[0, 1]),   # exit 1 keeps the log of a FAIL
        short=dict(argv=S.run_argv(["--seconds", "{param.seconds}"], PEAK_RAM_MIB), exit_codes=[0, 1]),
        knownbad=dict(argv=S.run_argv(["--precheck", "known-bad", "--seconds", "30"], PEAK_RAM_MIB), exit_codes=[0, 1]))
    out = S.render(pins, "modem-110-peak", tasks, commands, f"{SMOKE[0]}/{SMOKE[1]}/d1c1", dict(RESOURCES))
    out["smoke"]["boards"] = 1
    return out


def main(argv):
    if len(argv) not in (2, 3):
        sys.exit(__doc__)
    out = Path(argv[2]) if len(argv) == 3 else HERE / "job.yaml"
    S.write(out, spec(json.loads(Path(argv[1]).read_text())))


if __name__ == "__main__":
    main(sys.argv)

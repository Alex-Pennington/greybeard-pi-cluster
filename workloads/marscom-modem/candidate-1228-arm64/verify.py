"""Accept a task of the merge-candidate job only when its result shows what the task must show.

    python3 -I verify.py --task-id ID --seed N --attempt-dir DIR --exit CODE

Unit tests and test_m75: exit status 0, the summary line, the full count of PASS lines and no FAIL line (plan.py).
75 bps edge tasks: the merge candidate, whole and streaming, delivered the payload exactly (made again here from the
seed), with success and end of message and 0 excised frames. The control arm is an observation: any outcome is
accepted when it is well formed.
"""
import argparse
import json
import os
import re
import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import plan as P  # noqa: E402

RESULT_MAX = 1 << 20


def whole_number(x, low, high):
    return type(x) is int and low <= x <= high


def program(task, r):
    _, line, passes = P.UNIT[task]
    if r["status"] != 0 or type(r["status"]) is not int:
        return f"the test exit status is {r['status']}"
    out = r["out"]
    lines = out.splitlines()
    if line is None:
        return "the test printed something" if out else None
    if sum(x.strip().startswith(line) for x in lines) != 1:
        return f"the output does not hold this line once: {line}"
    if sum(bool(re.search(r"\bPASS\b", x)) for x in lines) != passes:
        return f"the output does not say PASS on {passes} lines"
    if any(re.search(r"\bFAIL(ED:)?\b", x) for x in lines):
        return "the output says FAIL"
    if task.startswith("m75test/"):
        for case in P.M75_EDGE_CASES:
            if sum(x.startswith(case) and x.endswith("PASS") for x in lines) != 1:
                return f"missing case: {case}"
    return None


def edge(task, r):
    mode, size, cut, channel, seed = P.EDGE_BY_ID[task]
    want = P.payload(size, seed).hex()
    if not (whole_number(r["samples"], 48000 * 60, 48000 * 120)
            and r["samples"] - r["signal_samples"] == 48000 * P.SILENCE_S):
        return "the recording is not the signal and its silence"
    if not re.fullmatch("[0-9a-f]{64}", r["input_sha256"]):
        return "input hash"
    said = r["channel"]
    if channel:
        if not (f"seed={seed}" in said and "snr_db=40.00" in said and "clipped=0" in said):
            return "the channel simulator did not report this channel"
    elif said:
        return "a clean task reports a channel"
    if set(r["arms"]) != set(P.ARMS):
        return "arms"
    for arm in P.ARMS:
        if set(r["arms"][arm]) != {"whole", "stream"}:
            return f"{arm}: paths"
        for how, x in r["arms"][arm].items():
            name = f"{arm} {how}"
            if arm == "control" and x.get("status") != 0:
                if type(x.get("status")) is not int or type(x.get("error")) is not str:
                    return f"{name}: record"
                continue
            if x.get("status") != 0:
                return f"{name}: the receiver exit status is {x.get('status')}"
            if not (x["success"] in (0, 1) and x["eom"] in (0, 1) and whole_number(x["excised_frames"], 0, 100000)
                    and whole_number(x["peak_rss_kib"], 1000, 700 * 1024)
                    and re.fullmatch("([0-9a-f]{2})*", x["hex"])):
                return f"{name}: record"
            if arm == "candidate":
                if x["hex"] != want:
                    return f"{name}: the payload is not exact"
                if x["success"] != 1 or x["eom"] != 1:
                    return f"{name}: no success with end of message"
                if x["excised_frames"] != 0:
                    return f"{name}: {x['excised_frames']} excised frames"
    return None


def check(a):
    if a.exit != "0":
        return f"exit {a.exit}"
    if P.TASKS.get(a.task_id, (None, None))[1] != int(a.seed):
        return "not a task of this job"
    with open(Path(a.attempt_dir) / "result.json", "rb") as f:
        data = f.read(RESULT_MAX + 1)
    if len(data) > RESULT_MAX:
        return "result is too large"
    r = json.loads(data)
    if (r["task"], r["seed"]) != (a.task_id, int(a.seed)):
        return "result is of another task"
    return (edge if a.task_id.startswith("edge/") else program)(a.task_id, r)


def main():
    p = argparse.ArgumentParser()
    for name in ("--task-id", "--seed", "--attempt-dir", "--exit"):
        p.add_argument(name, required=True)
    a = p.parse_args()
    try:
        why = check(a)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        why = f"unreadable result: {type(e).__name__}: {e}"
    if why:
        print("reject:", why)
        return 1
    print("accept")
    return 0


if __name__ == "__main__":
    sys.exit(main())

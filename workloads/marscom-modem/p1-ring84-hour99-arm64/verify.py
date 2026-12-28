"""Accept one segment's result only when it is of this task and every figure in it follows from the returned bytes.

    python3 -I verify.py --mode M --segment K --seed S --attempt-dir DIR --exit CODE

It makes the segment's payload again from the pattern, decompresses what each receiver delivered, counts the bit errors
itself and checks them, the exact flags, the identity of the two arms, the payload hash and the receiver binaries against
pins.json of the bundle. A receiver that delivered wrong data is a valid measurement and is accepted; a result that
misstates it is refused. The smoke task must be exact in both arms and identical.
"""
import argparse
import json
import os
import sys
import zlib
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hour99 as H  # noqa: E402

SMOKE = ("2400S", 0)
RECEIVER = dict(serial="m110_lan", appc="appc_rx", appd="m110d_rx")


def check(a):
    mode, segment, seed = a.mode, int(a.segment), int(a.seed)
    if a.exit != "0":
        return f"exit {a.exit}"
    if mode not in H.MODES or not 0 <= segment < H.SEGMENTS or seed != H.seed(mode, segment):
        return "not a task of this job"
    here = Path(os.path.dirname(os.path.abspath(__file__)))
    pins = json.loads((here / "pins.json").read_text())
    att = Path(a.attempt_dir)
    r = json.loads((att / "result.json").read_text())
    if r.get("schema") != "p1-ring84-segment/1":
        return "schema"
    if (r["mode"], r["segment"], r["seed"]) != (mode, segment, seed):
        return "result is of another task"
    sent = H.payload(mode, segment)
    if (r["bytes"], r["phase"], r["payload_sha256"]) != (len(sent), H.phase(mode, segment), H.sha256(sent)):
        return "payload differs from the pattern"
    if r["segment_s"] != H.SEGMENT_S or r["pins"] != pins["commits"]:
        return "segment length or pins differ"
    if sorted(r["order"]) != sorted(H.ARMS) or r["order"] != (list(H.ARMS) if seed % 2 == 0 else list(H.ARMS[::-1])):
        return "arm order"
    if set(r["arms"]) != set(H.ARMS):
        return "arms"
    for arm in H.ARMS:
        rec = r["arms"][arm]
        want_bin = pins["binaries"][arm][RECEIVER[H.receiver(mode)]]
        if rec["binary"] != want_bin:
            return f"{arm}: receiver binary is not the pinned one"
        got = zlib.decompress((att / f"got-{arm}.z").read_bytes())
        if H.sha256(got) != rec["got_sha256"] or len(got) != rec["got_bytes"]:
            return f"{arm}: delivered bytes differ from the record"
        for k, v in H.errors(sent, got).items():
            if rec[k] != v:
                return f"{arm}: {k} is {rec[k]}, the bytes give {v}"
        if rec["exact"] != H.exact(mode, rec):
            return f"{arm}: exact flag does not follow from the record"
        if not isinstance(rec["cpu_s"], (int, float)) or rec["cpu_s"] < 0:
            return f"{arm}: cpu_s"
    b, c = r["arms"]["base"], r["arms"]["cand"]
    same = all(b[k] == c[k] for k in ("got_sha256", "found", "messages", "eom", "failed"))
    if r["identical"] != same:
        return "identical flag does not follow from the arms"
    if (mode, segment) == SMOKE and not (b["exact"] and c["exact"] and same):
        return "smoke task must be exact in both arms and identical"
    return None


def main():
    p = argparse.ArgumentParser()
    for name in ("--mode", "--segment", "--seed", "--attempt-dir", "--exit"):
        p.add_argument(name, required=True)
    a = p.parse_args()
    try:
        why = check(a)
    except (OSError, ValueError, KeyError, TypeError, zlib.error) as e:
        why = f"unreadable result: {type(e).__name__}: {e}"
    if why:
        print("reject:", why)
        return 1
    print("accept")
    return 0


if __name__ == "__main__":
    sys.exit(main())

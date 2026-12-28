"""Accept one segment's result only when it is of this task and every figure in it follows from the returned bytes.

    python3 -I verify.py --mode M --segment K --seed S --attempt-dir DIR --exit CODE

It makes the segment's payload again from the pattern, decompresses what each receiver delivered, counts the bit errors
itself and checks them, the exact flags, the identity of the two arms, the payload hash and the receiver binaries against
pins.json of the bundle. A receiver that delivered wrong data, or that failed, is a valid measurement and is accepted: a failure in one arm is
a difference between the arms, a failure in both is the verdict "failed" (hour99.segment_verdict, recomputed here and in
summarize.py, never taken from the task's flag). A result that misstates what it holds is refused, with its reason. The
smoke task must be exact in both arms and identical.
"""
import argparse
import json
import os
import sys
import zlib
from pathlib import Path

sys.dont_write_bytecode = True      # the verifier only reads the bundle
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hour99 as H  # noqa: E402

SMOKE = ("2400S", 0)
RESULT_MAX = 1 << 20       # bytes: a result.json is a few kilobytes
# Hard cap on what one arm may deliver, as a guard against a zip bomb and nothing else. A receiver that keeps decoding
# after the end of message delivers at most about one segment of data again, so 4 x the segment sent is well above any
# plausible output; the 64 KiB is for the short segments (the 75 bps payload is a few hundred bytes), where 4 x would
# be too tight. The largest cap is below 0.5 MB. A stream above the segment but under the cap is a measurement: its
# extra bits are counted as errors by H.errors. Only a stream over the cap, or a truncated or corrupt one, is refused.
CAP_FACTOR = 4
CAP_PAD = 64 * 1024
RECEIVER = dict(serial="m110_lan", appc="appc_rx", appd="m110d_rx")


def read_bounded(path, limit):
    """The file's bytes, or ValueError when it is longer than limit. Never reads more than limit + 1 bytes."""
    with open(path, "rb") as f:
        data = f.read(limit + 1)
    if len(data) > limit:
        raise ValueError(f"{Path(path).name} is longer than {limit} bytes")
    return data


def unzip_bounded(path, limit):
    """The zlib stream in path, or ValueError when it gives more than limit bytes or is not one whole stream."""
    d = zlib.decompressobj()
    out = d.decompress(read_bounded(path, limit + 1024), limit + 1)
    if len(out) > limit or d.unconsumed_tail:
        raise ValueError(f"{Path(path).name} gives more than {limit} bytes")
    if not d.eof:
        raise ValueError(f"{Path(path).name} is not a whole zlib stream")
    return out


def check(a):
    mode, segment, seed = a.mode, int(a.segment), int(a.seed)
    if a.exit != "0":
        return f"exit {a.exit}"
    if mode not in H.MODES or not 0 <= segment < H.SEGMENTS or seed != H.seed(mode, segment):
        return "not a task of this job"
    here = Path(os.path.dirname(os.path.abspath(__file__)))
    pins = json.loads((here / "pins.json").read_text())
    att = Path(a.attempt_dir)
    r = json.loads(read_bounded(att / "result.json", RESULT_MAX))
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
        got = unzip_bounded(att / f"got-{arm}.z", CAP_FACTOR * len(sent) + CAP_PAD)
        if H.sha256(got) != rec["got_sha256"] or len(got) != rec["got_bytes"]:
            return f"{arm}: delivered bytes differ from the record"
        for k, v in H.errors(sent, got).items():
            if rec[k] != v:
                return f"{arm}: {k} is {rec[k]}, the bytes give {v}"
        if rec["exact"] != H.exact(mode, rec):
            return f"{arm}: exact flag does not follow from the record"
        if rec["failed"] is not None and not (isinstance(rec["failed"], str) and len(rec["failed"]) <= H.FAILED_MAX):
            return f"{arm}: failed is not a message of at most {H.FAILED_MAX} characters"
        if not isinstance(rec["cpu_s"], (int, float)) or rec["cpu_s"] < 0:
            return f"{arm}: cpu_s"
    b, c = r["arms"]["base"], r["arms"]["cand"]
    same = H.same_arms(b, c)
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

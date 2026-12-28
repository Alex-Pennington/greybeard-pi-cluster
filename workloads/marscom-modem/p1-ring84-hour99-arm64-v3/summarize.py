"""Per-mode table of the comparison from the accepted results. Standard library only.

    python3 -I summarize.py ACCEPTED_DIR [ACCEPTED_DIR ...] > summary.json

ACCEPTED_DIR holds one folder per accepted attempt, each with result.json (any depth). A segment with no accepted result
is MISSING, never a failure. A result with `failed` set in an arm is a measurement and is counted: the verdict of every
segment is recomputed here (hour99.segment_verdict) and the task's `identical` flag is never trusted. A result that cannot
be read as a segment of this job (not JSON, wrong schema, unknown mode or segment, missing fields) is left out and listed
under `refused`, each entry with its `reason` and the SHA-256 of the file. For each mode: segments accepted of 60 and the
data seconds they cover; per arm the exact segments, the summed wrong, missing and extra bits, and the number of segments
where that arm failed, with each failed segment's message (the last 400 characters, as task.py keeps them); the segments
where the arms differ and those where both failed, by number; the SHA-256 of every result.json read, so a reader can match
the table to the controller's files. The verdict per mode:

  failed         at least one accepted segment where both arms failed: no comparison there (whatever the rest)
  differs        no such segment, but at least one accepted segment where the arms differ, which includes exactly one
                 arm failed (a regression finding)
  identical      every one of the 60 segments accepted, neither arm failed, and the arms equal in all of them
  incomplete     no failed or differing segment among the accepted ones, but at least one segment is missing
"""
import hashlib
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hour99 as H  # noqa: E402


def read_segment(data):
    """The result as a dict, or a string: why it cannot be a segment of this job."""
    try:
        r = json.loads(data)
        if r.get("schema") != "p1-ring84-segment/1":
            return "schema is not p1-ring84-segment/1"
        if r["mode"] not in H.MODES or not isinstance(r["segment"], int) or not 0 <= r["segment"] < H.SEGMENTS:
            return "not a segment of this job"
        for arm in H.ARMS:
            a = r["arms"][arm]
            if not (a["failed"] is None or isinstance(a["failed"], str)):
                return f"{arm}: failed is neither null nor a message"
            for k in ("exact", "wrong", "missing", "extra", "cpu_s", "binary"):
                a[k]
        r["pins"], r["identical"]
    except (ValueError, KeyError, TypeError, AttributeError) as e:
        return f"unreadable: {type(e).__name__}: {e}"
    return r


def main(dirs):
    seen, refused = {}, []
    for d in dirs:
        for f in sorted(Path(d).rglob("result.json")):
            data = f.read_bytes()
            digest = hashlib.sha256(data).hexdigest()
            r = read_segment(data)
            if isinstance(r, str):
                refused.append(dict(path=str(f), result_sha256=digest, reason=r))
                continue
            key = (r["mode"], r["segment"])
            if key in seen and seen[key][1] != digest:
                sys.exit(f"two different accepted results for {key}")
            seen[key] = (r, digest)
    modes, totals = [], dict(identical=0, differs=0, failed=0, incomplete=0)
    for mode in H.MODES:
        rows = [seen[(mode, k)] for k in range(H.SEGMENTS) if (mode, k) in seen]
        missing = [k for k in range(H.SEGMENTS) if (mode, k) not in seen]
        verdicts = {r["segment"]: H.segment_verdict(r) for r, _ in rows}
        differ = [k for k, v in verdicts.items() if v == "differs"]
        failed_both = [k for k, v in verdicts.items() if v == "failed"]
        arms = {}
        for arm in H.ARMS:
            recs = [(r["segment"], r["arms"][arm]) for r, _ in rows]
            arms[arm] = dict(exact=sum(x["exact"] for _, x in recs), wrong=sum(x["wrong"] for _, x in recs),
                             missing_bits=sum(x["missing"] for _, x in recs), extra_bits=sum(x["extra"] for _, x in recs),
                             failed=sum(x["failed"] is not None for _, x in recs),
                             failed_messages=[dict(segment=k, message=x["failed"][-H.FAILED_MAX:]) for k, x in recs
                                              if x["failed"] is not None],
                             cpu_s=round(sum(x["cpu_s"] for _, x in recs), 1))
        verdict = "failed" if failed_both else "differs" if differ else "incomplete" if missing else "identical"
        totals[verdict] += 1
        modes.append(dict(mode=mode, receiver=H.receiver(mode), accepted=len(rows), missing_segments=missing,
                          data_s=len(rows) * H.SEGMENT_S, differ_segments=differ, failed_segments=failed_both,
                          verdict=verdict, arms=arms,
                          binaries={a: sorted({r["arms"][a]["binary"] for r, _ in rows}) for a in H.ARMS},
                          results_sha256=[h for _, h in rows]))
    pins = sorted({json.dumps(r["pins"], sort_keys=True) for r, _ in seen.values()})
    out = dict(schema="p1-ring84-summary/1", segments_accepted=len(seen), segments_planned=99 * H.SEGMENTS,
               pins=[json.loads(p) for p in pins], verdicts=totals, refused=refused, modes=modes,
               duration="segmented: 60 separate 60 s transmissions per mode, not one continuous reception")
    json.dump(out, sys.stdout, indent=1, sort_keys=True)
    sys.stdout.write("\n")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    main(sys.argv[1:])

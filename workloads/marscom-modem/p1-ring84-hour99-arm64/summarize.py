"""Per-mode table of the comparison from the accepted results. Standard library only.

    python3 -I summarize.py ACCEPTED_DIR [ACCEPTED_DIR ...] > summary.json

ACCEPTED_DIR holds one folder per accepted attempt, each with result.json (any depth). A segment with no accepted result
is MISSING, never a failure. A result with `failed` set in either arm is no measurement: it is left out, so its segment is
missing, and it is listed under `refused` with its SHA-256. For each mode: segments accepted of 60 and the data seconds they cover; per arm the exact
segments and the summed wrong, missing and extra bits; the segments where the arms differ, by number; the SHA-256 of
every result.json read, so a reader can match the table to the controller's files. The verdict per mode:

  identical      every one of the 60 segments accepted and the arms equal in all of them
  differs        at least one accepted segment where the arms differ (a regression finding, whatever the rest)
  incomplete     no difference among the accepted segments, but at least one segment is missing
"""
import hashlib
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hour99 as H  # noqa: E402


def main(dirs):
    seen, refused = {}, []
    for d in dirs:
        for f in sorted(Path(d).rglob("result.json")):
            data = f.read_bytes()
            r = json.loads(data)
            if any(r["arms"][arm]["failed"] is not None for arm in H.ARMS):
                refused.append(dict(mode=r["mode"], segment=r["segment"], result_sha256=hashlib.sha256(data).hexdigest()))
                continue
            key = (r["mode"], r["segment"])
            if key in seen and seen[key][1] != hashlib.sha256(data).hexdigest():
                sys.exit(f"two different accepted results for {key}")
            seen[key] = (r, hashlib.sha256(data).hexdigest())
    modes, totals = [], dict(identical=0, differs=0, incomplete=0)
    for mode in H.MODES:
        rows = [seen[(mode, k)] for k in range(H.SEGMENTS) if (mode, k) in seen]
        missing = [k for k in range(H.SEGMENTS) if (mode, k) not in seen]
        differ = [r["segment"] for r, _ in rows if not r["identical"]]
        arms = {}
        for arm in H.ARMS:
            recs = [r["arms"][arm] for r, _ in rows]
            arms[arm] = dict(exact=sum(x["exact"] for x in recs), wrong=sum(x["wrong"] for x in recs),
                             missing_bits=sum(x["missing"] for x in recs), extra_bits=sum(x["extra"] for x in recs),
                             failed=sum(x["failed"] is not None for x in recs), cpu_s=round(sum(x["cpu_s"] for x in recs), 1))
        verdict = "differs" if differ else "incomplete" if missing else "identical"
        totals[verdict] += 1
        modes.append(dict(mode=mode, receiver=H.receiver(mode), accepted=len(rows), missing_segments=missing,
                          data_s=len(rows) * H.SEGMENT_S, differ_segments=differ, verdict=verdict, arms=arms,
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

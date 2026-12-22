#!/usr/bin/env python3
"""One verdict per row and receive path from the segment records of modem-110-full-x86. Standard library only.

Usage: python3 -I combine.py DIR [DIR ...]
Each DIR holds accepted receipts (*.zip, as in the controller's jobs/*/accepted) or runner records (*.json).
Nothing is written; the report goes to stdout. Exit 0: every row has a verdict on both paths and no input is
refused (a `fail` verdict is a finished result). Exit 1: a row is incomplete or invalid, or an input is refused.

A record must meet verify_full.py's record rules for its task in limits.tsv: the row, the path, the segment's
length, its seed, the pinned commit. A record whose seed is no task of its row, a second record of one segment,
or a record that breaks a rule makes that row and path `invalid`. A missing segment makes it `incomplete`.
Neither is ever a pass.

A segmented row's verdict sums every segment: bits sent and bit errors (missing and extra bits already count as
errors). Pass = total errors <= floor(max_ber x total bits), the runner's floor in exact decimal. A segment's own
result is not used. A segment that did not acquire, or lost its EOM, is flagged whatever the row's verdict.
A whole row's verdict is its one record's result.

An unbroken task (limits.tsv flags `unbroken`) is one full-length transmission of a row that is also measured in
segments. Its bits are never summed into that row's verdict: it has its own line, marked UNBROKEN. Missing is
incomplete and a fail is a fail.
"""
import sys, zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import verify_full as V

SEGMENTED = ("SEGMENTED MEASUREMENT: a row listed with segments N > 0 is N independent transmissions of the stated length, "
             "each with its own data and channel seed, their bits and errors summed. It is not one unbroken transmission.\n"
             "MIL-STD-188-110D C.6.1 fixes the time measured per condition: \"Each condition shall be measured for at "
             "least 60 minutes\" (AWGN), \"at least 5 hours\" (Poor).")


def records(folders):
    """(source name, record text) for every input; a receipt holds exactly one record."""
    for folder in folders:
        folder = Path(folder)
        if not folder.is_dir():
            raise SystemExit(f"{folder}: not a directory")
        for f in sorted(folder.iterdir()):
            try:
                if f.suffix == ".zip":
                    with zipfile.ZipFile(f) as z:
                        names = [n for n in z.namelist() if n.startswith("attempt/records/")]
                        V.need(len(names) == 1, f"receipt holds {len(names)} records, not one")
                        yield str(f), z.read(names[0]).decode()
                elif f.suffix == ".json":
                    yield str(f), f.read_text()
            except (V.Reject, OSError, ValueError, KeyError, zipfile.BadZipFile) as e:
                yield str(f), e


def plan():
    """{(row, path, unbroken): {seed: limits line}} in limits.tsv's order."""
    out = {}
    for lim in V.load_limits().values():
        out.setdefault((lim["row"], lim["rx_path"], V.is_unbroken(lim)), {})[int(lim["seed"])] = lim
    return out


def combine(folders):
    """-> (results, refused). results: one dict per row and path; refused: inputs that belong to no row."""
    want, table = plan(), V.load_table()
    got, bad, refused = {}, {}, []
    for source, text in records(folders):
        key = None
        try:
            if isinstance(text, Exception):
                raise V.Reject(str(text))
            r = V.load_record(text)
            key = (r.get("row_id"), r.get("rx_path") or "file", False)
            if key not in want:
                key = None
                raise V.Reject(f"row {r.get('row_id')!r} on path {r.get('rx_path')!r} is not in limits.tsv")
            seed = (r.get("seeds") or {}).get("data")
            if V.is_int(seed) and seed in want.get((*key[:2], True), {}):
                key = (*key[:2], True)
            V.need(V.is_int(seed) and seed in want[key], f"seed {seed!r} is not a task of this row")
            V.check_record(r, key[0], key[1], seed, want[key][seed])
            V.need(seed not in got.setdefault(key, {}), f"duplicate record of seed {seed}")
            got[key][seed] = r
        except (V.Reject, ValueError, KeyError, TypeError, AttributeError) as e:
            if key is None:
                refused.append(f"{source}: {e}")
            else:
                bad.setdefault(key, []).append(f"{source}: {e}")
    results = []
    for key, segments in want.items():
        row, path, unbroken = key
        t, have = table[row], got.get(key, {})
        n = int(next(iter(segments.values()))["segments"])
        res = dict(row=row, path=path, unbroken=unbroken, segments=n, present=len(have), required=len(segments), problems=bad.get(key, []),
                   missing=[s for s in segments if s not in have], parts=[], bits=None, errors=None, max_errors=None, flagged=[])
        for seed in segments:
            if seed not in have:
                continue
            r = have[seed]
            part = dict(segment=int(segments[seed]["segment"]), seed=seed, bits=r["bits_sent"], errors=r["bit_errors"],
                        acquired=r["receiver"]["acquired"], eom=r["receiver"]["eom"])
            res["parts"].append(part)
            if not (part["acquired"] and part["eom"]):
                res["flagged"].append(seed)
        if res["problems"]:
            res["verdict"] = "invalid"
        elif res["missing"]:
            res["verdict"] = "incomplete"
        else:
            res["bits"] = sum(p["bits"] for p in res["parts"])
            res["errors"] = sum(p["errors"] for p in res["parts"])
            res["max_errors"] = V.pass_line_errors(t["max_ber"], res["bits"])
            assert res["bits"] >= t["rate"] * t["duration"] // 8 * 8, f"{row}: segments carry less than the required time"
            if n:
                res["verdict"] = "pass" if res["errors"] <= res["max_errors"] else "fail"
            else:
                res["verdict"] = have[V.WHOLE_SEED]["result"]      # one record: a whole row, or the unbroken run
        results.append(res)
    return results, refused


def report(results, refused):
    out = [SEGMENTED, ""]
    for r in sorted(results, key=lambda r: r["unbroken"]):          # stable: the unbroken runs come last
        length = (f"segments={r['segments']}" if r["segments"] else
                  "UNBROKEN full-length run, not part of the row's segmented verdict" if r["unbroken"] else "whole row")
        line = f"{r['verdict'].upper():10} {r['row']} {r['path']} {length} present={r['present']}/{r['required']}"
        if r["bits"] is not None:
            line += f" bits={r['bits']} errors={r['errors']}"
            line += f" max_errors={r['max_errors']}" if r["max_errors"] is not None else " (sync row, no BER line)"
        if r["flagged"]:
            line += f" FLAG: seeds {','.join(map(str, r['flagged']))} did not acquire or lost EOM"
        out.append(line)
        for p in r["parts"]:
            out.append(f"    seg={p['segment']} seed={p['seed']} errors={p['errors']}/{p['bits']} "
                       f"acquired={'yes' if p['acquired'] else 'NO'} eom={'yes' if p['eom'] else 'NO'}")
        if r["missing"] and r["present"]:
            out.append(f"    missing seeds {','.join(map(str, r['missing']))}")
        out += [f"    refused {p}" for p in r["problems"]]
    out += [f"refused {x}" for x in refused]
    rows = [r for r in results if not r["unbroken"]]
    for label, group in (("", rows), ("unbroken_", [r for r in results if r["unbroken"]])):
        counts = {v: sum(r["verdict"] == v for r in group) for v in ("pass", "fail", "incomplete", "invalid")}
        tail = (f" refused_inputs={len(refused)} flagged_rows={sum(bool(r['flagged']) for r in rows)} row_paths={len(rows)}"
                if not label else f" unbroken_runs={len(group)}")
        out.append(" ".join(f"{label}{k}={v}" for k, v in counts.items()) + tail)
    return "\n".join(out)


def main(argv):
    if not argv:
        print(__doc__, file=sys.stderr)
        return 64
    results, refused = combine(argv)
    print(report(results, refused))
    return 1 if refused or any(r["verdict"] in ("incomplete", "invalid") for r in results) else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

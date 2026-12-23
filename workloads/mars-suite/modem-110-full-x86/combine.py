#!/usr/bin/env python3
"""One verdict per row and receive path from the segment records of modem-110-full-x86. Standard library only.

Usage: python3 -I combine.py [--job JOB_DIR] DIR [DIR ...]
JOB_DIR holds the plan (limits.tsv) and, for a replacement job, verified.tsv (default: this directory, the first job).
A job with its own modem_commit.txt is scored against that commit and its row table (limits.pin_dir).
To combine the first job's receipts with its replacement's, give the replacement's JOB_DIR and both jobs' DIRs.
Each DIR holds accepted receipts (*.zip, as in the controller's jobs/*/accepted) or runner records (*.json).
Nothing is written; the report goes to stdout. Exit 0: every row has a verdict on both paths and no input is
refused (a `fail` verdict is a finished result). Exit 1: a row is incomplete or invalid, or an input is refused.

A record must meet verify_full.py's record rules for its task in limits.tsv: the row, the path, the segment's
length, its seed, the pinned commit, the memory limit. One exception: a record of a task in verified.tsv may carry the
limit listed there (the first job's), if its received_sha256 is the listed one. A second record of one task is
accepted, and counted once, only if its commit, bits, bit errors, EOM, acquisition and received_sha256 equal the
first's (the smoke task runs in both jobs). A record whose seed is no task of its row, a differing second record,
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
import limits as L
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


def plan(job):
    """{(row, path, unbroken): {seed: limits line}} in the order of the job's limits.tsv."""
    out = {}
    for lim in L.read_limits(Path(job) / "limits.tsv").values():
        out.setdefault((lim["row"], lim["rx_path"], V.is_unbroken(lim)), {})[int(lim["seed"])] = lim
    return out


def limits_of(r, lim, verified):
    """The limits line a record is checked against: the plan's, or with the older memory limit verified.tsv lists
    for this task, when the record carries that limit and the listed received_sha256."""
    old = verified.get("conformance/" + lim["task"])
    if old is None or old["peak_ram_mib"] == lim["peak_ram_mib"]:
        return lim
    carried = ((r.get("run_time") or {}).get("memory") or {}).get("limit_mb")
    if carried != float(old["peak_ram_mib"]) or r.get("received_sha256") != old["received_sha256"]:
        return lim
    return dict(lim, peak_ram_mib=old["peak_ram_mib"])


def identity(r):
    """What two records of one task must share to count as the same result."""
    return dict(commit=r["modem"]["commit"], bits=r["bits_sent"], bit_errors=r["bit_errors"],
                eom=r["receiver"]["eom"], acquired=r["receiver"]["acquired"], received_sha256=r["received_sha256"])


def combine(folders, job=HERE):
    """-> (results, refused). results: one dict per row and path; refused: inputs that belong to no row."""
    V.HERE = L.pin_dir(job)                 # verify_full.py reads the pinned commit and row table beside itself, as in a bundle
    want, table, verified = plan(job), V.load_table(), L.read_verified(job)
    got, bad, refused, copies = {}, {}, [], {}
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
            V.check_record(r, key[0], key[1], seed, limits_of(r, want[key][seed], verified))
            first = got.setdefault(key, {}).get(seed)
            if first is None:
                got[key][seed] = r
                continue
            a, b = identity(first), identity(r)
            differ = [k for k in a if a[k] != b[k]]
            V.need(not differ, f"duplicate record of seed {seed} differs in {', '.join(differ)}")
            copies[key, seed] = copies.get((key, seed), 1) + 1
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
                        acquired=r["receiver"]["acquired"], eom=r["receiver"]["eom"], records=copies.get((key, seed), 1))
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
                       f"acquired={'yes' if p['acquired'] else 'NO'} eom={'yes' if p['eom'] else 'NO'}"
                       + (f" identical_records={p['records']}" if p["records"] > 1 else ""))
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
    job, argv = L.job_argument(argv)
    if not argv:
        print(__doc__, file=sys.stderr)
        return 64
    results, refused = combine(argv, job)
    print(report(results, refused))
    return 1 if refused or any(r["verdict"] in ("incomplete", "invalid") for r in results) else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

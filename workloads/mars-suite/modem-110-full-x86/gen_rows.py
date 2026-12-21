#!/usr/bin/env python3
"""Write rows.txt and row_table.tsv from the pinned modem tables.

Usage: python3 -I gen_rows.py MODEM_SRC [OUT]
row_table.tsv (id, rate_bps, kind, max_ber, snr_db, family, duration_s) is the pinned table resolution
(runner_lib.row_rate, the row's kind, max_ber, snr_db, row_family and default_duration_s) that
verify_full.py binds a record to and limits.py sizes a task from; the record is never the source.
MODEM_SRC is a directory holding the pinned tree's conformance/ (see README "Check the row list").
A row is runnable when the pinned runner's plan_row() picks a TX/RX pair for it; the other rows
raise Gap. The ids come from the `id` field of the table JSON, in table order, never from a
terminal listing.
"""
import sys
from pathlib import Path

EDITIONS = ("110A", "110B", "110D")


def runnable_ids(modem_src):
    sys.path.insert(0, str(Path(modem_src) / "conformance"))
    import runner_lib as R
    rows = R.load_rows()
    ids = []
    for edition in EDITIONS:
        for rid, row in rows.items():
            if row["edition"] != edition:
                continue
            try:
                R.plan_row(row)
            except R.Gap:
                continue
            ids.append(rid)
    return rows, ids


def table_lines(modem_src, ids):
    import runner_lib as R
    rows = R.load_rows()
    out = []
    for i in ids:
        r = rows[i]
        mb = r.get("max_ber")
        out.append(f"{i}\t{R.row_rate(r)}\t{r['kind']}\t{'-' if mb is None else repr(float(mb))}\t{r['snr_db']}"
                   f"\t{R.plan_row(r)['family']}\t{R.default_duration_s(r)}\n")
    return out


def main(argv):
    if len(argv) not in (2, 3):
        sys.exit(__doc__)
    _, ids = runnable_ids(argv[1])
    out = Path(argv[2]) if len(argv) == 3 else Path(__file__).resolve().parent / "rows.txt"
    out.write_text("".join(i + "\n" for i in ids))
    tsv = out.with_name("row_table.tsv")
    tsv.write_text("".join(table_lines(argv[1], ids)))
    print(f"wrote {len(ids)} rows to {out} and {tsv}")


if __name__ == "__main__":
    main(sys.argv)

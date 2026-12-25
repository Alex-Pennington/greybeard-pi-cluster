#!/usr/bin/env python3
"""Tabulate accepted screening results. Standard library only.

    python3 -I summarize.py DIR        every result.json under DIR, one per accepted task

Per receiver path and cell: exact deliveries, and against `short` on the same inputs the gains, the losses and the
worst loss in one mode and condition; accepted-but-wrong deliveries on clean and white-noise inputs; and the median
receiver CPU as a ratio to `short` on the same input (a comparison on one board, not a real-time figure).
"""
import collections, json, statistics, sys
from pathlib import Path


def main(root):
    seen, rows = {}, collections.defaultdict(dict)        # rows[(profile, input)][cell] = observation
    kind = {}
    for f in sorted(Path(root).rglob("result.json")):
        r = json.loads(f.read_bytes())
        if r["task_id"] == "smoke":
            continue
        assert seen.setdefault(r["input"], r["signal"]["audio_sha256"]) == r["signal"]["audio_sha256"], r["input"]
        kind[r["input"]] = "channel" not in r["signal"] or r["signal"]["channel"]["paths"] == "0"
        for o in r["observations"]:
            rows[o["profile"], r["input"]][o["cell"]] = o
    cells = collections.defaultdict(lambda: dict(n=0, exact=0, gain=0, loss=0, wrong=0, ratio=[],
                                                 by=collections.defaultdict(lambda: [0, 0])))
    for (profile, name), got in rows.items():
        base = got.get("short")
        for cell, o in got.items():
            c = cells[profile, cell]
            c["n"] += 1
            c["exact"] += o["exact"]
            c["wrong"] += bool(kind[name] and o["accepted"] and o["complete"] and not o["exact"])
            if base and cell not in ("short", "stock"):
                c["gain"] += o["exact"] and not base["exact"]
                c["loss"] += base["exact"] and not o["exact"]
                b = c["by"][name.rsplit("/", 1)[0]]
                b[0] += 1
                b[1] += int(base["exact"]) - int(o["exact"])
                if base["cpu_s"] > 0:
                    c["ratio"].append(o["cpu_s"] / base["cpu_s"])
    print("path\tcell\tinputs\texact\tgain\tloss\tworst_row_loss_pct\twrong_accepted\tcpu_vs_short")
    for (profile, cell), c in sorted(cells.items()):
        worst = max((100 * d / n for n, d in c["by"].values()), default=0.0)
        ratio = f"{statistics.median(c['ratio']):.2f}" if c["ratio"] else ""
        print(profile, cell, c["n"], c["exact"], c["gain"], c["loss"], f"{worst:.1f}", c["wrong"], ratio, sep="\t")
    print(f"# {len(seen)} inputs")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main(sys.argv[1])

#!/usr/bin/env python3
"""Apply the confirmation run's decision rule to its accepted results. Standard library only.

    python3 -I summarize.py DIR        every result.json under DIR, one per accepted task

Prints, per receiver path: exact and accepted-but-wrong deliveries per cell, the candidate against `short` on the
same inputs (gains, losses, one-sided exact sign test), the rows that break a rule, and the verdict under each rule
of README.md. Wrong deliveries are counted on every input, fading included.
"""
import collections, json, math, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(HERE))
import screen_lib as S


def sign_p(gain, loss):
    """One-sided exact sign test: the chance of at least `gain` of gain + loss under no difference."""
    n = gain + loss
    return sum(math.comb(n, k) for k in range(gain, n + 1)) / 2 ** n if n else 1.0


def wrong(o):
    return bool(o["accepted"] and o["complete"] and not o["exact"])


def pair(rows, a, b, pick=lambda o: o["exact"]):
    """(a better, b better) over the inputs both cells decoded."""
    gain = sum(1 for got in rows if pick(got[a]) and not pick(got[b]))
    return gain, sum(1 for got in rows if pick(got[b]) and not pick(got[a]))


def main(root):
    audio, got = {}, collections.defaultdict(dict)          # got[(profile, input)][cell] = observation
    for f in sorted(Path(root).rglob("result.json")):
        r = json.loads(f.read_bytes())
        if r["task_id"] == S.SMOKE:
            continue
        assert r["design"] == S.DESIGN, f
        assert audio.setdefault(r["input"], r["signal"]["audio_sha256"]) == r["signal"]["audio_sha256"], r["input"]
        for o in r["observations"]:
            got[o["profile"], r["input"]][o["cell"]] = o
    quiet = {row["input"] for row in S.inputs() if row["kind"] != "fading"}
    print(f"# {len(audio)} of {len(S.inputs())} inputs")
    for path, role in S.ROLES.items():
        cells = S.CELLS[path]
        full = {name: g for (p, name), g in got.items() if p == path and set(g) == set(cells)}
        rows = collections.defaultdict(list)
        for name, g in full.items():
            rows[name.rsplit("/", 1)[0]].append(g)
        print(f"\n## {path}: {len(full)} inputs with every cell\n")
        print("cell\texact\twrong_quiet\twrong_fading")
        for c in cells:
            print(c, sum(g[c]["exact"] for g in full.values()),
                  sum(wrong(g[c]) for n, g in full.items() if n in quiet),
                  sum(wrong(g[c]) for n, g in full.items() if n not in quiet), sep="\t")
        base, cand, four = role["base"], role["candidate"], role["four"]
        noisy = [g for n, g in full.items() if "/clean/" not in n]
        gain, loss = pair(noisy, cand, base)
        p1 = sign_p(gain, loss)
        hurt = []
        for row, gs in sorted(rows.items()):
            a, b = pair(gs, cand, base)
            if 100 * (b - a) / len(gs) > 2:
                hurt.append(f"{row} ({b - a} of {len(gs)})")
        wq = sum(wrong(g[cand]) for n, g in full.items() if n in quiet)
        wf = [(sum(wrong(g[cand]) for g in gs), sum(wrong(g[base]) for g in gs), row) for row, gs in sorted(rows.items())
              if row.split("/")[1] not in ("clean", "awgn-lo", "awgn-hi", "long-awgn-lo")]
        wf_cand, wf_base = sum(w[0] for w in wf), sum(w[1] for w in wf)
        ran = [g[cand] for g in full.values() if g[cand]["mode"] not in (None, "AUTO")]
        unmarked = sum(1 for o in ran if not o["markers"])
        rules = [("1 gain", p1 < 0.01, f"+{gain} / -{loss}, p = {p1:.2g}"),
                 ("2 no row hurt", not hurt, "; ".join(hurt) or "none"),
                 ("3 no wrong deliveries", wq == 0 and wf_cand <= wf_base,
                  f"clean and white noise {wq}; fading {wf_cand} against {wf_base} for {base}"),
                 ("4 equalizer ran", unmarked == 0, f"{unmarked} of {len(ran)} decoded runs without the marker")]
        for name, ok, detail in rules:
            print(f"rule {name}: {'PASS' if ok else 'FAIL'}  ({detail})")
        if four != base:
            g5, l5 = pair(noisy, cand, four)
            print(f"rule 5 sixth pass: {cand} against {four}: +{g5} / -{l5}, p = {sign_p(g5, l5):.2g} "
                  f"({'kept' if sign_p(g5, l5) < 0.05 else 'not shown to help: the four-pass form stands in, if it passes 1 to 4'})")
        else:
            print(f"rule 5 sixth pass: on this path the four-pass form is {base}, so rule 1 decides it")
        print(f"verdict: {cand} {'passes rules 1 to 4' if all(ok for _, ok, _ in rules) else 'is not adopted'}")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main(sys.argv[1])

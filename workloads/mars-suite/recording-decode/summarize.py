#!/usr/bin/env python3
"""Print one table per kind of node from decode records. Standard library only.

    python3 -I summarize.py DIR [DIR ...]

DIR holds accepted receipts (*.zip, the request's accepted/ folder) or unpacked attempts (*.txt records below it).
Records are grouped by mode and by segment name where the name is clean or noisy; other segments count as "recorded".
  bursts   found / sent, and how many of the found had their end of message; without known data only the number found
  bits     bits sent, then wrong, missing and extra bits; "no error count" without known data
  quality  the lowest signal-to-noise figure, dB, that the receiver itself gave for any burst
  mode     "ok", or the modes found where they differ from the expected one
"""
import json, re, sys, zipfile
sys.dont_write_bytecode = True
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import modes, record

KIND = {"m110_lan": "serial", "appc_rx": "appc", "m110d_rx": "appd"}
NODES = {"aarch64": "Pi 4 boards (arm64)", "x86_64": "x86 hosts"}


def texts(paths):
    for base in map(Path, paths):
        for f in sorted(base.rglob("*")) if base.is_dir() else [base]:
            if f.suffix == ".zip":
                with zipfile.ZipFile(f) as z:
                    yield from (z.read(n).decode() for n in sorted(z.namelist()) if n.startswith("attempt/") and n.endswith(".txt"))
            elif f.suffix == ".txt" and f.is_file():
                yield f.read_text()


def quality(burst):
    """The receiver's own SNR figure for a burst, dB: the decode line of m110_lan, the lowest block of appc_rx, the
    equaliser's of m110d_rx. The three are not measured alike. None when it gave none."""
    text = "\n".join(burst["rx"])
    if text.startswith("{"):
        blocks = json.loads(burst["rx"][0]).get("block_snr_db")
        return min(blocks) if blocks else None
    found = re.search(r"(?:bytes, quality |^eq_snr_db=)(-?[\d.]+)", text, re.M)
    return float(found[1]) if found else None


def row(facts):
    c = [record.counts(f) for f in facts]
    q = [v for f in facts for v in map(quality, f["bursts"]) if v is not None]
    odd = sorted({b["mode"] for f in facts for b in f["bursts"] if f["expected_mode"] not in ("none", b["mode"])})
    known = [x for x in c if x["sent"] is not None]

    def total(key):
        return sum(x[key] for x in known)
    cells = ["%d%s" % (sum(x["found"] for x in c), " / %d" % total("sent_bursts") if known else ""), str(sum(x["eom"] for x in c))]
    cells += [str(total(k)) for k in ("sent", "wrong", "missing", "extra")] if known else ["no error count", "", "", ""]
    return cells + ["%.1f" % min(q) if q else "-", " ".join(odd) or "ok",
                    "%.1f" % max(float(f["cpu_s"]) for f in facts), "%.0f" % max(float(f["peak_mib"]) for f in facts)]


def main(argv):
    if not argv or argv[0].startswith("-"):
        sys.exit(__doc__)
    nodes = {}
    for text in texts(argv):
        if text.startswith("format " + record.FORMAT):
            f = record.read(text)
            name = f["segment"] if f["segment"] in ("clean", "noisy") else "recorded"
            nodes.setdefault(f["machine"], {}).setdefault((modes.station_name(KIND[f["receiver"]], f["expected_mode"]), name), []).append(f)
    if not nodes:
        sys.exit("no record found")
    order = {m: i for i, m in enumerate(modes.MODES)}
    for machine, groups in sorted(nodes.items()):
        print("\n## %s, %d records\n" % (NODES.get(machine, machine), sum(map(len, groups.values()))))
        print("| Mode | Segment | bursts | EOM | bits | wrong | missing | extra | quality | mode | cpu s | MiB |\n|" + "---|" * 12)
        for (mode, name), facts in sorted(groups.items(), key=lambda g: (order.get(g[0][0], 999), g[0])):
            print("| " + " | ".join([mode, name, *row(facts)]) + " |")
        ran = {m for m, _ in groups}
        if ran & set(modes.MODES) and set(modes.MODES) - ran:
            print("\nNo record of: " + " ".join(m for m in modes.MODES if m not in ran))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

#!/usr/bin/env python3
"""CI only: a point split by seed range, and run with four threads, gives what one run prints. Seeds 900001 up.

    python3 -I ci_split.py BUNDLE_DIR
"""
import json, subprocess, sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import appc_gate_lib as G
import merge

POINTS = (("poor", "9600S", 27), ("moderate", "3200S", 9), ("good", "8000VS", 21), ("poor", "4800US", 15),
          ("poor", "6400L", 21), ("awgn", "3200M", 3), ("poor", "9600VL", 18))
TRIALS, FIRST = 8, 900001


def sim(exe, item, *extra):
    p = subprocess.run([exe, *G.sim_argv(item), *extra], capture_output=True, text=True, check=True)
    records = [l for l in p.stderr.splitlines() if l.startswith('{"rec"')]
    return p.stdout.strip(), sorted(records, key=lambda l: json.loads(l)["seed"]), p.stderr


def main(bundle):
    exe = str(Path(bundle).resolve() / "build/appc_sim")
    lengths, bad = 0, 0
    for channel, mode, snr in POINTS:
        item = dict(set="x", channel=channel, mode=mode, snr=snr, seed=FIRST, trials=TRIALS)
        line, records, said = sim(exe, item, "--verbose")
        four = sim(exe, item, "--threads", "4")
        assert (four[0], four[1]) == (line, records), f"{mode} {channel} {snr}: threads change the result"
        for row in said.splitlines():          # --verbose names the payload length of each detected miss
            if row.startswith("seed "):
                seed, length = int(row.split()[1]), int(row.split()[3].rstrip(":"))
                assert merge.payload_length(mode, seed) == length, f"{mode} seed {seed}: payload length"
                lengths += 1
        parts, got = [], []
        for first, trials in ((FIRST, 3), (FIRST + 3, 5)):
            part = dict(item, seed=first, trials=trials)
            out, rec, _ = sim(exe, part)
            parts.append((part, dict(point=out, records="".join(l + "\n" for l in rec))))
            got += rec
        assert got == records, f"{mode} {channel} {snr}: the split changes a record"
        joined, _ = merge.point_line(item, parts)
        a, b = json.loads(joined), json.loads(line)
        assert {k: v for k, v in a.items() if k != "payload_ber"} == {k: v for k, v in b.items() if k != "payload_ber"}, (joined, line)
        assert abs(a["payload_ber"] - b["payload_ber"]) <= 0.006 * max(b["payload_ber"], 1e-12), (joined, line)
        bad += joined != line
        print("SPLIT", mode, channel, snr, "same" if joined == line else f"payload_ber {a['payload_ber']} vs {b['payload_ber']}")
    print(f"SPLIT {len(POINTS)} points, {bad} with a different payload_ber digit, {lengths} payload lengths checked")


if __name__ == "__main__":
    main(sys.argv[1])

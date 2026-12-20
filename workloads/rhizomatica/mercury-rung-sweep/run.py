"""Capture Mercury stdout with a seed header. The runner records our exit."""
from pathlib import Path
import subprocess
import sys

BINARY = Path(__file__).resolve().with_name("rung_sweep")


def main(attempt, group, mode, channel, seed):
    cases = [("sweep", 100, -5, 20)]
    if group == "smoke":
        cases = [("reference", 20, -10, 20), ("negative", 20, -20, -20)]
    for name, trials, low, high in cases:
        with (Path(attempt) / (name + ".txt")).open("xb") as out:
            out.write(f"seed {seed}\n".encode("ascii"))
            out.flush()
            subprocess.run([BINARY, mode, str(trials), str(low), str(high), "1", channel, seed],
                           stdout=out, check=True)


if __name__ == "__main__":
    main(*sys.argv[1:])

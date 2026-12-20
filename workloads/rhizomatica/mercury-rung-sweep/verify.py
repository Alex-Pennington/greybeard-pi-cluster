"""Read-only general-runner verifier for Mercury rung_sweep."""
from pathlib import Path
import re
import sys

MODES = ("datac1", "datac3", "datac17", "qam16c2", "qam64c2")
CHANNELS = {
    "awgn": "awgn",
    "ccir-good": "CCIR 520 Good: 0.5 ms, 0.1 Hz",
    "ccir-moderate": "CCIR 520 Moderate: 1 ms, 0.5 Hz",
    "ccir-poor": "CCIR 520 Poor: 2 ms, 1 Hz",
    "ccir-flutter": "CCIR 520 Flutter: 0.5 ms, 10 Hz",
}
SMOKE = "reference.datac1.awgn.s01"
COLUMNS = "  carrier S/N   burst S/N   modem reads   delivered   acquired   goodput"
ROW = re.compile(
    r" +([+-]\d+\.\d) +[+-]\d+\.\d +([+-]\d+\.\d|-) +"
    r"(\d+)/(\d+) +(\d+)/(\d+) +\d+"
)


def valid(raw, mode, channel, seed, trials, low, high):
    lines = raw.decode("ascii").split("\n")
    if len(lines) != high - low + 5 or lines[-1] or lines[0] != f"seed {seed}":
        return False
    header = (rf"{mode}: \d+ B payload, burst \d+\.\d{{2}} s, \d+ bit/s, "
              rf"\d+\.\d dB under the carrier, channel {re.escape(CHANNELS[channel])}, {trials} trials")
    if not re.fullmatch(header, lines[1]) or lines[2] != COLUMNS:
        return False
    for snr, line in enumerate(lines[3:-1], low):
        match = ROW.fullmatch(line)
        if not match or match[1] != f"{snr:+.1f}":
            return False
        delivered, total, acquired, attempts = map(int, match.groups()[2:])
        if not (delivered <= acquired <= trials == total == attempts):
            return False
        if (match[2] == "-") != (delivered == 0):
            return False
        if snr == -20 and delivered:
            return False
    return True


def verify(attempt, task, seed, status):
    if status != "0" or (attempt / "exit").read_bytes() != b"0\n":
        return False
    expected = {"reference.txt", "negative.txt"} if task == SMOKE else {"sweep.txt"}
    names = {p.name for p in attempt.iterdir()} - {"exit", "runner.log"}
    if names != expected:
        return False
    if task == SMOKE:
        ref = (attempt / "reference.txt").read_bytes()
        negative = (attempt / "negative.txt").read_bytes()
        return (seed == 1 and valid(ref, "datac1", "awgn", 1, 20, -10, 20)
                and ref == b"seed 1\n" + Path(__file__).with_name("reference.txt").read_bytes()
                and valid(negative, "datac1", "awgn", 1, 20, -20, -20))
    mode, channel, suffix = task.split(".")
    return (mode in MODES and channel in CHANNELS and 1 <= seed <= 10
            and suffix == f"s{seed:02d}"
            and valid((attempt / "sweep.txt").read_bytes(), mode, channel, seed, 100, -5, 20))


if __name__ == "__main__":
    try:
        _, directory, task, seed, status = sys.argv
        ok = verify(Path(directory), task, int(seed), status)
    except (ValueError, OSError):
        ok = False
    sys.exit(0 if ok else 1)

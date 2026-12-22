"""Exercise every public simulator/condition pair with a local, unpacked study ZIP."""

import argparse
from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
import tempfile

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from parts import assignments
from plan import KAT, encode, require, sha


# Include production clean separately from qualification. Exercise the first
# reported 1200L rejection on both public transmitters, plus a 2400S control.
TASKS = (
    KAT,
    "c0060-a",
    "n0000-a",
    "n0001-a",
    "n0002-a",
    "n1021-a",
    "d0312-a",
    "d0313-a",
    "d0792-a",
    "v0960",
    "t0864",
    "t0865",
    "t0866",
    "t3072",
    "t3073",
    "t3074",
)


def negative_controls(code, attempt, command):
    """Keep the envelope valid so each failure must come from the channel check."""
    header = json.loads((attempt / "input.json").read_bytes())
    original = (attempt / "observations.jsonl").read_bytes()
    c = header["master"]["channel"]
    tests = [
        ("paths", "1"),
        ("paths", "2" if c["paths"] == "0" else "0"),
        ("paths", int(c["paths"])),
        ("preset", "custom" if c["preset"] == "awgn" else "awgn"),
        ("seed", str(int(c["seed"]) + 1)),
        ("clipped", "1"),
        ("noise_bw_hz", "3100"),
        ("fs", "48000"),
        ("snr_db", "-99.00"),
    ]
    with tempfile.TemporaryDirectory(dir=attempt.parent) as tmp:
        dst = Path(tmp)
        for key, value in tests:
            h = deepcopy(header)
            h["master"]["channel"][key] = value
            head = encode(h)
            records = [dict(json.loads(line), header=sha(head)) for line in original.splitlines()]
            data = b"".join(map(encode, records))
            (dst / "input.json").write_bytes(head)
            (dst / "observations.jsonl").write_bytes(data)
            (dst / "receipt.sha256").write_text(sha(head + data) + "\n")
            result = subprocess.run(command + [tmp, "0"], cwd=code, capture_output=True)
            require(
                result.returncode == 1 and b"(ValueError) channel metadata" in result.stderr,
                f"expected channel rejection for {key}={value!r}",
            )
    return len(tests)


def check(code, root, check_only):
    for module in ("verify.py", "parts.py", "plan.py", "worker.py"):
        require((code / module).read_bytes() == (HERE / module).read_bytes(), module)
    rows = list(map(json.loads, (code / "plan.jsonl").read_bytes().splitlines()))
    tasks = dict(assignments(rows, "public"))
    pairs = {(r["sim"], r["condition"]) for t, r in tasks.items() if t != KAT}
    seen = set()
    rejected = 0
    for task in TASKS:
        row = tasks[task]
        args = [task, str(row["seed"])]
        dest = root / task / "attempt"
        if not check_only:
            dest.mkdir(parents=True, exist_ok=False)
            with tempfile.TemporaryDirectory(dir=dest.parent) as scratch:
                subprocess.run(
                    [sys.executable, "-I", "worker.py", *args, str(dest), scratch],
                    check=True,
                    cwd=code,
                    timeout=3600,
                )
        command = [sys.executable, "-I", "verify.py", *args]
        subprocess.run(command + [str(dest), "0"], cwd=code, check=True)
        if task != KAT:
            seen.add((row["sim"], row["condition"]))
        if row["sim"] == "m110d_chan":
            rejected += negative_controls(code, dest, command)
        print("verified", task, row["sim"], row["condition"], flush=True)
    require(seen == pairs, f"missing {sorted(pairs - seen)}")
    print(len(seen), "pairs covered,", rejected, "altered channels rejected")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("code", type=Path, help="unpacked public bundle for this host")
    p.add_argument("root", type=Path, help="fresh directory outside the checkout")
    p.add_argument("--check-only", action="store_true", help="reuse the saved local receipts")
    a = p.parse_args()
    check(a.code.resolve(), a.root.resolve(), a.check_only)

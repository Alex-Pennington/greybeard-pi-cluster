"""Negative controls using a private local smoke receipt and extracted bundle."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

bundle, original = map(lambda p: Path(p).resolve(), sys.argv[1:])
base = "B-2400S-poor-+16-70000"


def check(folder, valid, seed="70000", code="0"):
    argv = [sys.executable, "-I", "replay.py", "verify", base, seed, folder, code]
    result = subprocess.run(argv, cwd=bundle, capture_output=True)
    if (result.returncode == 0) != valid:
        raise RuntimeError("unexpected verifier outcome", result.stderr)


with tempfile.TemporaryDirectory() as tmp:
    out = Path(tmp) / "attempt"
    shutil.copytree(original, out)
    check(out, True)
    check(out, False, seed="70001")
    check(out, False, code="1")
    path = out / "records.jsonl"
    raw = path.read_bytes()
    rows = [json.loads(line) for line in raw.splitlines()]
    for bad in (rows[:-1], rows[:-1] + rows[:1]):
        path.write_text("".join(json.dumps(row) + "\n" for row in bad))
        check(out, False)
    for key, value in (("payload_sha256", "0" * 64), ("seed", 1), ("alex_whole_exact", 1),
                       ("paul_bytes", 2), ("render_status", "error"), ("render_sha256", "bad")):
        bad = [dict(rows[0], **{key: value}), *rows[1:]]
        path.write_text("".join(json.dumps(row) + "\n" for row in bad))
        check(out, False)
    path.write_bytes(raw)
    (out / (rows[0]["replay_id"] + ".log")).write_bytes(b"")
    check(out, False)
    print("Smoke accepted and 11 negative controls rejected")

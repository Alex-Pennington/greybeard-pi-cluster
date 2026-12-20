"""Negative controls using a local smoke receipt and extracted bundle under CPython 3.12."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

bundle, original = map(lambda p: Path(p).resolve(), sys.argv[1:])
task = "B-2400S-poor-+16-70000.greybeard.signal_lab"


def check(folder, valid, seed="70000", code="0"):
    argv = [sys.executable, "-I", "replay.py", "verify", task, seed, folder, code]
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
    for bad in ([], rows + rows):
        path.write_text("".join(json.dumps(row) + "\n" for row in bad))
        check(out, False)
    for key, value in (("payload_sha256", "0" * 64), ("seed", 1), ("alex_whole_exact", 1),
                       ("replay_id", task.replace("greybeard", "kg7hf")), ("sim", "pathsim"),
                       ("paul_bytes", 2), ("render_status", "error"), ("render_sha256", "bad"),
                       ("numpy_version", "2.2.4"), ("numpy_wheel_sha256", "0" * 64),
                       ("cpu_model", ""), ("cpu_model", "two\nlines"), ("python_version", "3.13.0")):
        path.write_text(json.dumps(dict(rows[0], **{key: value})) + "\n")
        check(out, False)
    path.write_bytes(raw)
    (out / (rows[0]["replay_id"] + ".log")).write_bytes(b"")
    check(out, False)
    print("Smoke accepted and 18 negative controls rejected")

    # A broken wheel must stop execution even when the host already has NumPy.
    code = Path(tmp) / "code"
    code.mkdir()
    for name in ("replay.py", "packet.py", "cases.csv", "numpy.json"):
        shutil.copyfile(bundle / name, code / name)
    (code / "numpy.whl").write_bytes(b"truncated")
    result = subprocess.run([sys.executable, "-I", "replay.py", "run", task, "70000", out, tmp],
                            cwd=code, capture_output=True)
    if result.returncode == 0 or b"NumPy wheel hash" not in result.stderr:
        raise RuntimeError("wheel integrity check failed", result.stderr)
    print("Corrupt NumPy wheel rejected before import")

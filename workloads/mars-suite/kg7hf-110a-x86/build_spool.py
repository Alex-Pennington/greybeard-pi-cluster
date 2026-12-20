"""Rebuild only the pinned Signal Lab renderer with a case-local Linux spool."""
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys

PATCH = Path(__file__).with_name("signal-lab-spool.patch").resolve()
ORIGINAL = "a4fa047344cdf19baa84ffd5440a5126deb5b60b1a50eb596e6681bb396ffb53"
HEADER = "90efcf58317db89d3369631f9de4e55109bb94d58fe79a25e478aecf357fe86f"


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def rebuild(root):
    src = root / "src/waveform-generator"
    header = src / "host/render/stream_wav.hpp"
    manifest = root / "build-signal-lab.json"
    info = json.loads(manifest.read_text())
    exe = root / "bin/signal_lab_render"
    if (digest(header) != HEADER or digest(exe) != ORIGINAL
            or info["sha256"] != {exe.name: ORIGINAL}):
        raise SystemExit("run the original pinned build_signal_lab.py first")
    build = root / "b/signal-lab"
    subprocess.run(["git", "apply", PATCH], cwd=src, check=True)
    try:
        info["spool_patch"] = dict(file=PATCH.name, sha256=digest(PATCH),
                                   original_binary_sha256=ORIGINAL, header_sha256=digest(header))
        subprocess.run(["cmake", "--build", build, "--target", exe.name, "--parallel", "2"], check=True)
        shutil.copy2(build / "host/render" / exe.name, exe)
    finally:
        subprocess.run(["git", "apply", "--reverse", PATCH], cwd=src, check=True)
    info["sha256"][exe.name] = digest(exe)
    if digest(header) != HEADER or digest(exe) == ORIGINAL:
        raise SystemExit("spool rebuild or source restoration failed")
    manifest.write_text(json.dumps(info, indent=2) + "\n")
    print("Rebuilt", exe.name, digest(exe))


if __name__ == "__main__":
    rebuild(Path(sys.argv[1]).resolve())

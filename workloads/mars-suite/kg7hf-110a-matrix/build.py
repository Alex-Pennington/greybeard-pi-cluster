"""Run the pinned reproduction builder with Linux executable discovery."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile

from packet import PINS, require

BUILDER = "57957b08242b858881ad68606a24ae274e5151b17d6e867602a937112cf8c155"


def main():
    source = Path(sys.argv[1]) / "reproduce/build.py"
    data = source.read_bytes()
    require(hashlib.sha256(data).hexdigest() == BUILDER, "unexpected upstream builder")
    old = "files = list(b.rglob(target+SUFFIX))"
    new = "files = [p for p in b.rglob(target+SUFFIX) if p.is_file()]"
    script = data.decode()
    require(script.count(old) == 1, "unrecognized target discovery")
    with tempfile.TemporaryDirectory() as scratch:
        temp = Path(scratch)
        (temp / "source-revisions.json").write_text(json.dumps(PINS))
        builder = temp / "build.py"
        builder.write_text(script.replace(old, new))
        subprocess.run([sys.executable, builder, *sys.argv[2:]], check=True)


if __name__ == "__main__":
    main()

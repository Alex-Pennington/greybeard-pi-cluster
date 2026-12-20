"""Replay the original manifest checker with the same ARM Python runtime."""
import base64
import json
from pathlib import Path
import subprocess
import sys

from inventory import POOL, records
from remote import command
from verify_batch import verify


def native_check(folder):
    info = verify(folder)
    name = (folder / "selected").read_text().splitlines()[0]
    rec, = (row for row in records(POOL / "enrolled") if row["name"] == name)
    accepted = folder / "accepted"
    data = dict(manifest=json.loads((accepted / "manifest.json").read_bytes()),
                workers=info["workers"],
                rows=[json.loads((accepted / f"{i}.json").read_bytes()) for i in range(64)])
    payload = base64.b64encode(json.dumps(data).encode())
    code = (f"PAYLOAD = {payload!r}\n".encode()
            + Path(__file__).with_name("native_check.py").read_bytes())
    with (folder / "native-check.log").open("wb") as log:
        proc = subprocess.run(command(rec, folder) + ["/usr/bin/python3 -I -B -"],
                              input=code, stdout=log, stderr=log, timeout=45)
    if proc.returncode or b"Synthetic controls passed." not in (folder / "native-check.log").read_bytes():
        raise ValueError("Native pilot validation failed")
    info["native_check"] = True
    info["four_pi_mode"] = info["workers"] == 4
    (folder / "summary").write_text(json.dumps(info, indent=2))
    return info


if __name__ == "__main__":
    print(json.dumps(native_check(Path(sys.argv[1]))))

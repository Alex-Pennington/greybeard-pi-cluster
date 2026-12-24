#!/usr/bin/env python3
"""Add this workload's scripts to a receiver-timing bundle and print the pins that job.yaml needs. Standard library only.

Usage: python3 -I make_bundle.py BASE.zip OUT.zip
BASE.zip is what ../receiver-timing/build.sh makes: conformance/, tools/, build/, pylib/, timing_task.py and
modem_commit.txt. Its verifier is left out. Sorted entries and a fixed timestamp: the same inputs give the same ZIP.
"""
import hashlib, json, sys, zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPTS = ("decode_task.py", "demo_task.py", "modes.py", "record.py", "verify_decode.py")
COMMIT = "60b761e02412290ef3103170ef14234890f1d859"


def main(base, out):
    with zipfile.ZipFile(base) as z:
        files = {i.filename: (z.read(i), i.external_attr >> 16) for i in z.infolist() if i.filename != "verify_timing.py"}
    assert files["modem_commit.txt"][0].decode().strip() == COMMIT, "another modem commit"
    for name in SCRIPTS:
        assert name not in files, name
        files[name] = (HERE / name).read_bytes(), 0o644
    with zipfile.ZipFile(out, "w") as z:
        for name in sorted(files):
            info = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
            info.compress_type, info.external_attr = zipfile.ZIP_DEFLATED, files[name][1] << 16
            z.writestr(info, files[name][0], compresslevel=9)
    data, sha = Path(out).read_bytes(), lambda d: hashlib.sha256(d).hexdigest()
    print(json.dumps({"bundle": {"sha256": sha(data), "bytes": len(data), "files": len(files),
                                 "unpacked_bytes": sum(len(d) for d, _ in files.values())},
                      "binaries": {n: sha(d) for n, (d, _) in sorted(files.items()) if n.startswith("build/")}}, indent=1))


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    main(*sys.argv[1:])

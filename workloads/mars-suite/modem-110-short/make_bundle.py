#!/usr/bin/env python3
"""Build the worker bundle ZIP for job.yaml and print the pins it needs. Standard library only.

Usage: python3 -I make_bundle.py MODEM_SRC BUILD_DIR OUT.zip
MODEM_SRC   a git checkout of the pinned mARScom-modem commit (job.yaml source.git_commit)
BUILD_DIR   the ARM64 build tree: bM/bin/{modem_tx_wav,m110a_rx,m110d_tx,m110d_rx},
            dsp/{appc_tx,appc_rx} and conformance/m110d_chan (README "Build the bundle")
The bundle holds the tracked files of conformance/ (without the committed records and findings), the two
sources the runner hashes for its simulator version, the seven binaries under build/, and this directory's
verify_task.py, rows.txt and row_table.tsv at the root. Entries are sorted, carry a fixed timestamp and fixed
modes, so the same inputs give the same ZIP. It prints bundle.sha256 (the SHA-256 of the ZIP file) and
build.binaries (the SHA-256 of each binary's bytes), the values job.yaml pins.
"""
import hashlib, json, subprocess, sys, zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
BINARIES = ("bM/bin/modem_tx_wav", "bM/bin/m110a_rx", "bM/bin/m110d_tx", "bM/bin/m110d_rx",
            "dsp/appc_tx", "dsp/appc_rx", "conformance/m110d_chan")
SOURCES = ("third_party/m110-modem/m110d_chan/main.cpp", "third_party/m110-modem/src/channel/appe_channel.h")
SKIP = ("conformance/records/", "conformance/findings/")
STAMP = (1980, 1, 1, 0, 0, 0)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def main(src, build, out):
    src, build, out = Path(src).resolve(), Path(build).resolve(), Path(out)
    tracked = subprocess.check_output(["git", "-C", str(src), "ls-files", "-z", "conformance", *SOURCES]).decode().split("\0")
    files = {}                      # name in the ZIP -> (bytes, mode)
    for name in tracked:
        if name and not name.startswith(SKIP):
            files[name] = ((src / name).read_bytes(), 0o644)
    for name in SOURCES:
        assert name in files, name
    pins = {}
    for b in BINARIES:
        data = (build / b).read_bytes()
        assert data[:4] == b"\x7fELF" and data[18:20] == b"\xb7\x00", f"{b} is not an ARM64 ELF"
        files["build/" + b] = (data, 0o755)
        pins["build/" + b] = sha(data)
    for name in ("verify_task.py", "rows.txt", "row_table.tsv"):
        files[name] = ((HERE / name).read_bytes(), 0o644)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for name in sorted(files):
            data, mode = files[name]
            info = zipfile.ZipInfo(name, STAMP)
            info.compress_type, info.external_attr = zipfile.ZIP_DEFLATED, mode << 16
            z.writestr(info, data, compresslevel=9)
    print(json.dumps({"bundle": {"sha256": sha(out.read_bytes()), "bytes": out.stat().st_size, "files": len(files)},
                      "binaries": pins}, indent=1))


if __name__ == "__main__":
    if len(sys.argv) != 4:
        sys.exit(__doc__)
    main(*sys.argv[1:])

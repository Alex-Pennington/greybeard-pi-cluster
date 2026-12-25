#!/usr/bin/env python3
"""Pack the worker bundle ZIP and print the pins that job.yaml needs. Standard library only.

Usage: python3 -I make_bundle.py FLOPS_BINARY OUT.zip
Called by build.sh. The bundle holds the static binary as build/flops, the verifier, and the three source
files the binary was built from, which the verifier hashes. Entries are sorted with a fixed timestamp, so
the same inputs give the same ZIP.
"""
import hashlib, json, sys, zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
STAMP = (1980, 1, 1, 0, 0, 0)
SOURCES = ("flops.c", "kernels.c", "kernels.h")       # in the order build.sh hashes them
ROOT_FILES = SOURCES + ("verify.py",)
BINARY = "build/flops"
MACHINES = {62: "x86_64", 183: "arm64"}


def sha(data):
    return hashlib.sha256(data).hexdigest()


def static_elf(data):
    """The ELF machine number of a static little-endian ELF64 executable; refuse anything else."""
    assert data[:6] == b"\x7fELF\x02\x01", "the binary is not a little-endian ELF64"
    phoff, size, count = (int.from_bytes(data[o:o + n], "little") for o, n in ((32, 8), (54, 2), (56, 2)))
    kinds = [int.from_bytes(data[phoff + i * size:phoff + i * size + 4], "little") for i in range(count)]
    assert 3 not in kinds, "the binary is not static"                 # PT_INTERP
    return int.from_bytes(data[18:20], "little")


def main(binary, out):
    out = Path(out)
    data = Path(binary).read_bytes()
    files = {name: ((HERE / name).read_bytes(), 0o644) for name in ROOT_FILES}
    files[BINARY] = (data, 0o755)
    source = sha(b"".join(files[name][0] for name in SOURCES))
    assert source.encode() in data, "the binary was not built from these sources"
    with zipfile.ZipFile(out, "w") as z:
        for name in sorted(files):
            info = zipfile.ZipInfo(name, STAMP)
            info.compress_type, info.external_attr = zipfile.ZIP_DEFLATED, files[name][1] << 16
            z.writestr(info, files[name][0], compresslevel=9)
    print(json.dumps({"bundle": {"sha256": sha(out.read_bytes()), "bytes": out.stat().st_size, "files": len(files),
                                 "unpacked_bytes": sum(len(d) for d, _ in files.values())},
                      "architecture": MACHINES[static_elf(data)], "source_sha256": source,
                      "binaries": {BINARY: sha(data)}}, indent=1))


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    main(*sys.argv[1:])

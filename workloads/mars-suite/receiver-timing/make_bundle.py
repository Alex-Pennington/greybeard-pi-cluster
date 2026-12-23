#!/usr/bin/env python3
"""Pack the worker bundle ZIP and print the pins that job.yaml needs. Standard library only.

Usage: python3 -I make_bundle.py MODEM_SRC BUILD_DIR NUMPY_WHEEL OUT.zip
Called by build.sh. The file selection is that of ../modem-110-full-x86/make_bundle.py: conformance/ without the
committed records, the simulator sources the runner hashes, the station tools the stream path imports, the eight
static binaries under build/ and NumPy 2.1.3 under pylib/. Added here: timing_task.py, verify_timing.py and
modem_commit.txt at the root. Entries are sorted with a fixed timestamp, so the same inputs give the same ZIP.
"""
import importlib.util, json, sys, zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "modem-110-full-x86"))
_spec = importlib.util.spec_from_file_location("shared_bundle", HERE.parent / "modem-110-full-x86" / "make_bundle.py")
M = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(M)

# The two pinned wheels, as published on PyPI: ELF machine number -> (file name, SHA-256).
WHEELS = {62: (M.NUMPY_WHEEL, M.NUMPY_WHEEL_SHA256),
          183: ("numpy-2.1.3-cp313-cp313-manylinux_2_17_aarch64.manylinux2014_aarch64.whl",
                "c181ba05ce8299c7aa3125c27b9c2167bca4a4445b7ce73d5febc411ca692e43")}
ROOT_FILES = ("timing_task.py", "verify_timing.py", "modem_commit.txt")


def static_elf(data, name):
    """The ELF machine number of a static little-endian ELF64 executable; refuse anything else."""
    assert data[:6] == b"\x7fELF\x02\x01", f"{name} is not a little-endian ELF64"
    phoff, size, count = (int.from_bytes(data[o:o + n], "little") for o, n in ((32, 8), (54, 2), (56, 2)))
    kinds = [int.from_bytes(data[phoff + i * size:phoff + i * size + 4], "little") for i in range(count)]
    assert 3 not in kinds, f"{name} is not static"                    # PT_INTERP
    return int.from_bytes(data[18:20], "little")


def main(src, build, wheel, out):
    src, build, out = Path(src).resolve(), Path(build).resolve(), Path(out)
    files = {n: ((src / n).read_bytes(), 0o644) for n in M.source_files(src, HERE)}   # checks the checkout's commit
    machines, pins = set(), {}
    for b in M.BINARIES:
        data = (build / b).read_bytes()
        machines.add(static_elf(data, b))
        files["build/" + b], pins["build/" + b] = (data, 0o755), M.sha(data)
    (machine,) = machines
    M.NUMPY_WHEEL, M.NUMPY_WHEEL_SHA256 = WHEELS[machine]
    for name, data, mode in M.wheel_files(wheel):
        files[name] = (data, mode)
    for name in ROOT_FILES:
        files[name] = ((HERE / name).read_bytes(), 0o644)
    for name in files:
        assert M.MEMBER.fullmatch(name), f"{name!r} is not a valid bundle name"
    with zipfile.ZipFile(out, "w") as z:
        for name in sorted(files):
            info = zipfile.ZipInfo(name, M.STAMP)
            info.compress_type, info.external_attr = zipfile.ZIP_DEFLATED, files[name][1] << 16
            z.writestr(info, files[name][0], compresslevel=9)
    print(json.dumps({"bundle": {"sha256": M.sha(out.read_bytes()), "bytes": out.stat().st_size, "files": len(files),
                                 "unpacked_bytes": sum(len(d) for d, _ in files.values())},
                      "architecture": {62: "x86_64", 183: "arm64"}[machine], "binaries": pins}, indent=1))


if __name__ == "__main__":
    if len(sys.argv) != 5:
        sys.exit(__doc__)
    main(*sys.argv[1:])

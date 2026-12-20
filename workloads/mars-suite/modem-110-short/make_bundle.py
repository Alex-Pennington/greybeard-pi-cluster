#!/usr/bin/env python3
"""Build the worker bundle ZIP for job.yaml and print the pins it needs. Standard library only.

Usage: python3 -I make_bundle.py MODEM_SRC BUILD_DIR NUMPY_WHEEL OUT.zip
MODEM_SRC   a git checkout of the pinned mARScom-modem commit (job.yaml source.git_commit)
BUILD_DIR   the ARM64 build tree: bM/bin/{modem_tx_wav,m110a_rx,m110d_tx,m110d_rx},
            dsp/{appc_tx,appc_rx} and conformance/m110d_chan (README "Build the bundle")
NUMPY_WHEEL the cp313 manylinux_2_17_aarch64 wheel of NumPy 2.1.3, whose SHA-256 is pinned below
            (pip download numpy==2.1.3 --no-deps --only-binary=:all: --platform manylinux_2_17_aarch64
             --python-version 3.13); any other file is refused
The bundle holds the tracked files of conformance/ (without the committed records and findings), the two
sources the runner hashes for its simulator version, the seven binaries under build/, the wheel's files under
pylib/ (without numpy/**/tests/, which also drops every dot-prefixed name the wheel carries), and this
directory's verify_task.py, rows.txt and row_table.tsv at the root. Entries are sorted, carry a fixed
timestamp and fixed modes, so the same inputs give the same ZIP. It prints bundle.sha256 (the SHA-256 of the
ZIP file), its size, the file count, the unpacked size, and build.binaries (the SHA-256 of each binary's
bytes), the values job.yaml pins. The runner puts <bundle root>/pylib first on sys.path (mARScom-modem
conformance/cluster.md, "Running from a bundle"); SciPy is not bundled.
"""
import hashlib, json, re, subprocess, sys, zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
BINARIES = ("bM/bin/modem_tx_wav", "bM/bin/m110a_rx", "bM/bin/m110d_tx", "bM/bin/m110d_rx",
            "dsp/appc_tx", "dsp/appc_rx", "conformance/m110d_chan")
SOURCES = ("third_party/m110-modem/m110d_chan/main.cpp", "third_party/m110-modem/src/channel/appe_channel.h")
SKIP = ("conformance/records/", "conformance/findings/")
STAMP = (1980, 1, 1, 0, 0, 0)
NUMPY_WHEEL = "numpy-2.1.3-cp313-cp313-manylinux_2_17_aarch64.manylinux2014_aarch64.whl"
NUMPY_WHEEL_SHA256 = "c181ba05ce8299c7aa3125c27b9c2167bca4a4445b7ce73d5febc411ca692e43"   # as published on PyPI
# the controller's rule for a bundle member name (provision/general_job.py REL): no leading dot, no odd characters
MEMBER = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._+/-]{0,159}")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def wheel_files(wheel):
    """(name under pylib/, bytes, mode) for every file of the pinned wheel except numpy/**/tests/."""
    wheel = Path(wheel)
    data = wheel.read_bytes()
    assert wheel.name == NUMPY_WHEEL, f"{wheel.name} is not {NUMPY_WHEEL}"
    assert sha(data) == NUMPY_WHEEL_SHA256, f"{wheel.name} sha256 {sha(data)} is not the pinned {NUMPY_WHEEL_SHA256}"
    out = []
    with zipfile.ZipFile(wheel) as z:
        for info in z.infolist():
            parts = info.filename.split("/")
            if info.is_dir() or (parts[0] == "numpy" and "tests" in parts[:-1]):
                continue
            name = "pylib/" + info.filename
            assert MEMBER.fullmatch(name), f"wheel member {info.filename!r} is not a valid bundle name"
            out.append((name, z.read(info), 0o755 if name.endswith(".so") or ".so." in name else 0o644))
    return out


def main(src, build, wheel, out):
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
    for name, data, mode in wheel_files(wheel):
        assert name not in files, name
        files[name] = (data, mode)
    for name in files:
        assert MEMBER.fullmatch(name), f"{name!r} is not a valid bundle name"
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for name in sorted(files):
            data, mode = files[name]
            info = zipfile.ZipInfo(name, STAMP)
            info.compress_type, info.external_attr = zipfile.ZIP_DEFLATED, mode << 16
            z.writestr(info, data, compresslevel=9)
    print(json.dumps({"bundle": {"sha256": sha(out.read_bytes()), "bytes": out.stat().st_size, "files": len(files),
                                 "unpacked_bytes": sum(len(d) for d, _ in files.values()),
                                 "numpy_wheel_sha256": NUMPY_WHEEL_SHA256},
                      "binaries": pins}, indent=1))


if __name__ == "__main__":
    if len(sys.argv) != 5:
        sys.exit(__doc__)
    main(*sys.argv[1:])

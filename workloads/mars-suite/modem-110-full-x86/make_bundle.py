#!/usr/bin/env python3
"""Build the worker bundle ZIP for job.yaml and print the pins it needs. Standard library only.

Usage: python3 -I make_bundle.py [--job JOB_DIR] MODEM_SRC BUILD_DIR NUMPY_WHEEL OUT.zip
JOB_DIR     the job whose limits.tsv the bundle carries (default: this directory)
            and, if it has its own modem_commit.txt, whose pin files too (limits.PIN_FILES)
MODEM_SRC   the pinned mARScom-modem tree (modem_commit.txt): a git checkout, or `git archive COMMIT | tar -x`
BUILD_DIR   the x86_64 build tree: bM/bin/{modem_tx_wav,m110a_rx,m110d_tx,m110d_rx,m110_lan}, dsp/{appc_tx,appc_rx}
            and conformance/m110d_chan (README "Build the bundle"); each must be an x86-64 ELF
NUMPY_WHEEL numpy-2.1.3-cp312-cp312-manylinux_2_17_x86_64.manylinux2014_x86_64.whl, whose SHA-256 is pinned
            below (pip download numpy==2.1.3 --no-deps --only-binary=:all: --platform manylinux_2_17_x86_64
            --python-version 3.12); any other file is refused
The bundle holds conformance/ (without the committed records and findings), the two sources the runner hashes for
its simulator version, the station tools the stream path imports under tools/ (live_110a.py and live_110d.py, which
stream_rx.py imports, and the modules they import: modem_payload.py and content_check.py), the eight binaries under build/,
the wheel's files under pylib/ (without numpy/**/tests/),
and this directory's full_task.py, verify_full.py, modem_commit.txt, rows.txt, row_table.tsv and limits.tsv at the
root; limits.tsv is JOB_DIR's, the modem commit and row tables are those of its pin (limits.pin_dir), the scripts this
directory's. Entries are sorted with a fixed timestamp and modes, so the same inputs give the same ZIP. It prints
bundle.sha256, the sizes, build.binaries and build.static_only: the values job.yaml pins.
"""
import hashlib, json, re, subprocess, sys, zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import limits as L

BINARIES = ("bM/bin/modem_tx_wav", "bM/bin/m110a_rx", "bM/bin/m110d_tx", "bM/bin/m110d_rx", "bM/bin/m110_lan",
            "dsp/appc_tx", "dsp/appc_rx", "conformance/m110d_chan")
SOURCES = ("third_party/m110-modem/m110d_chan/main.cpp", "third_party/m110-modem/src/channel/appe_channel.h")
TOOLS = ("tools/live_110a.py", "tools/live_110d.py", "tools/modem_payload.py", "tools/content_check.py")   # stream_rx.py imports
                                                                                    # the first two; they import the others
SKIP = ("conformance/records/", "conformance/findings/")
ROOT_FILES = ("full_task.py", "verify_full.py", "modem_commit.txt", "rows.txt", "row_table.tsv", "limits.tsv")
STAMP = (1980, 1, 1, 0, 0, 0)
NUMPY_WHEEL = "numpy-2.1.3-cp312-cp312-manylinux_2_17_x86_64.manylinux2014_x86_64.whl"
NUMPY_WHEEL_SHA256 = "2312b2aa89e1f43ecea6da6ea9a810d06aae08321609d8dc0d0eda6d946a541b"
# the controller's rule for a bundle member name (x86_slot: plain components, no hidden or empty part)
MEMBER = re.compile(r"[A-Za-z0-9_+-][A-Za-z0-9._+-]*(/[A-Za-z0-9_+-][A-Za-z0-9._+-]*)*")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def elf_static_x86_64(data, name):
    """True when `data` is a static x86-64 ELF executable (no PT_INTERP); refuse any other machine or class."""
    assert data[:4] == b"\x7fELF" and data[4] == 2 and data[5] == 1, f"{name} is not a little-endian ELF64"
    assert int.from_bytes(data[18:20], "little") == 62, f"{name} is not an x86-64 ELF"
    phoff, phentsize, phnum = (int.from_bytes(data[o:o + n], "little") for o, n in ((32, 8), (54, 2), (56, 2)))
    return all(int.from_bytes(data[phoff + i * phentsize:phoff + i * phentsize + 4], "little") != 3
               for i in range(phnum))


def wheel_files(wheel):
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


def source_files(src, job=HERE):
    """conformance/ and the two simulator sources of the pinned tree, as names relative to its root."""
    if (src / ".git").exists():
        head = subprocess.check_output(["git", "-C", str(src), "rev-parse", "HEAD"]).decode().strip()
        want = L.commit(job)
        assert head == want, f"{src} is at {head}, modem_commit.txt pins {want}"
        names = subprocess.check_output(["git", "-C", str(src), "ls-files", "-z", "conformance", *SOURCES, *TOOLS]).decode().split("\0")
    else:                                                # an extracted `git archive`: every file is tracked
        names = [str(p.relative_to(src)) for p in sorted((src / "conformance").rglob("*")) if p.is_file()]
        names += list(SOURCES) + list(TOOLS)
    return [n for n in names if n and "__pycache__" not in n and not n.startswith(SKIP)]


def main(src, build, wheel, out, job=HERE):
    src, build, out = Path(src).resolve(), Path(build).resolve(), Path(out)
    files = {}                      # name in the ZIP -> (bytes, mode)
    for name in source_files(src, job):
        files[name] = ((src / name).read_bytes(), 0o644)
    for name in (*SOURCES, *TOOLS):
        assert name in files, name
    pins, static = {}, True
    for b in BINARIES:
        data = (build / b).read_bytes()
        static &= elf_static_x86_64(data, b)
        files["build/" + b] = (data, 0o755)
        pins["build/" + b] = sha(data)
    for name in ROOT_FILES:
        where = job if name == "limits.tsv" else L.pin_dir(job) if name in L.PIN_FILES else HERE
        files[name] = ((where / name).read_bytes(), 0o644)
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
                      "static_only": static, "binaries": pins}, indent=1))


if __name__ == "__main__":
    job, args = L.job_argument(sys.argv[1:])
    if len(args) != 4:
        sys.exit(__doc__)
    main(*args, job=job)

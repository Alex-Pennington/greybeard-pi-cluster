#!/usr/bin/env python3
"""Build the worker bundle ZIP and print the pins job.yaml needs. Standard library only.

Usage: python3 -I make_bundle.py MODEM_SRC BUILD_DIR NUMPY_WHEEL OUT.zip
MODEM_SRC   git checkout of mARScom-modem at modem_commit.txt with modem.patch applied (build.sh)
BUILD_DIR   bM/bin/{modem_tx_wav,m110a_rx,m110_lan} and conformance/m110d_chan, static, one architecture
NUMPY_WHEEL the pinned NumPy 2.1.3 wheel of that architecture; any other file is refused
The bundle holds the modem's conformance/ (without its committed records and findings), the two sources its runner
hashes, the station tools its stream path imports, the four binaries under build/, the wheel under pylib/ (without
tests), ../m110a-screen's task, verifier, filter, patch and commit pin, this directory's screen_lib.py (the
confirmation plan, in the place of the screening run's) and plan.json written from its plan().
Entries are sorted with a fixed timestamp and modes, so the same inputs give the same ZIP.
"""
import hashlib, json, re, subprocess, sys, zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(HERE))
import screen_lib as S

BINARIES = ("bM/bin/modem_tx_wav", "bM/bin/m110a_rx", "bM/bin/m110_lan", "conformance/m110d_chan")
SOURCES = ("third_party/m110-modem/m110d_chan/main.cpp", "third_party/m110-modem/src/channel/appe_channel.h")
TOOLS = ("tools/live_110a.py", "tools/live_110d.py", "tools/modem_payload.py", "tools/content_check.py")
SKIP = ("conformance/records/", "conformance/findings/")
SHARED = HERE.parent / "m110a-screen"
SHARED_FILES = ("screen_task.py", "verify_screen.py", "kaiser.txt", "modem.patch", "modem_commit.txt")
STAMP = (1980, 1, 1, 0, 0, 0)
# The two pinned wheels, as published on PyPI: ELF machine number -> (file name, SHA-256); as ../receiver-timing.
WHEELS = {62: ("numpy-2.1.3-cp312-cp312-manylinux_2_17_x86_64.manylinux2014_x86_64.whl",
               "2312b2aa89e1f43ecea6da6ea9a810d06aae08321609d8dc0d0eda6d946a541b"),
          183: ("numpy-2.1.3-cp313-cp313-manylinux_2_17_aarch64.manylinux2014_aarch64.whl",
                "c181ba05ce8299c7aa3125c27b9c2167bca4a4445b7ce73d5febc411ca692e43")}
MEMBER = re.compile(r"[A-Za-z0-9_+-][A-Za-z0-9._+-]*(/[A-Za-z0-9_+-][A-Za-z0-9._+-]*)*")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def elf(data, name):
    """(machine number, static) of an ELF64 executable."""
    assert data[:4] == b"\x7fELF" and data[4] == 2 and data[5] == 1, f"{name} is not a little-endian ELF64"
    phoff, phentsize, phnum = (int.from_bytes(data[o:o + n], "little") for o, n in ((32, 8), (54, 2), (56, 2)))
    static = all(int.from_bytes(data[phoff + i * phentsize:phoff + i * phentsize + 4], "little") != 3 for i in range(phnum))
    return int.from_bytes(data[18:20], "little"), static


def main(src, build, wheel, out):
    src, build, wheel, out = Path(src).resolve(), Path(build).resolve(), Path(wheel), Path(out)
    head = subprocess.check_output(["git", "-C", str(src), "rev-parse", "HEAD"]).decode().strip()
    want = (SHARED / "modem_commit.txt").read_text().strip()
    assert head == want, f"{src} is at {head}, modem_commit.txt pins {want}"
    names = subprocess.check_output(["git", "-C", str(src), "ls-files", "-z", "conformance", *SOURCES, *TOOLS]).decode().split("\0")
    files = {n: ((src / n).read_bytes(), 0o644) for n in names if n and "__pycache__" not in n and not n.startswith(SKIP)}
    for name in (*SOURCES, *TOOLS):
        assert name in files, name
    pins, machines = {}, set()
    for b in BINARIES:
        data = (build / b).read_bytes()
        machine, static = elf(data, b)
        assert static, f"{b} is not static"
        machines.add(machine)
        files["build/" + b] = (data, 0o755)
        pins["build/" + b] = sha(data)
    assert len(machines) == 1 and machines <= set(WHEELS), machines
    machine = machines.pop()
    wheel_name, wheel_sha = WHEELS[machine]
    assert wheel.name == wheel_name and sha(wheel.read_bytes()) == wheel_sha, f"{wheel.name} is not the pinned wheel"
    with zipfile.ZipFile(wheel) as z:
        for info in z.infolist():
            parts = info.filename.split("/")
            if info.is_dir() or (parts[0] == "numpy" and "tests" in parts[:-1]):
                continue
            name = "pylib/" + info.filename
            files[name] = (z.read(info), 0o755 if name.endswith(".so") or ".so." in name else 0o644)
    for name in SHARED_FILES:
        files[name] = ((SHARED / name).read_bytes(), 0o644)
    files["screen_lib.py"] = ((HERE / "screen_lib.py").read_bytes(), 0o644)
    files["plan.json"] = (S.encode(S.plan()), 0o644)
    for name in files:
        assert MEMBER.fullmatch(name), f"{name!r} is not a valid bundle name"
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for name in sorted(files):
            data, mode = files[name]
            info = zipfile.ZipInfo(name, STAMP)
            info.compress_type, info.external_attr = zipfile.ZIP_DEFLATED, mode << 16
            z.writestr(info, data, compresslevel=9)
    print(json.dumps({"bundle": {"sha256": sha(out.read_bytes()), "bytes": out.stat().st_size, "files": len(files),
                                 "unpacked_bytes": sum(len(d) for d, _ in files.values()), "numpy_wheel_sha256": wheel_sha},
                      "architecture": {62: "x86_64", 183: "arm64"}[machine], "plan_sha256": sha(files["plan.json"][0]), "patch_sha256": sha(files["modem.patch"][0]),
                      "binaries": pins}, indent=1))


if __name__ == "__main__":
    if len(sys.argv) != 5:
        sys.exit(__doc__)
    main(*sys.argv[1:])

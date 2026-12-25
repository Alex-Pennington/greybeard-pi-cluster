#!/usr/bin/env python3
"""Build the worker bundle ZIP and print the pins job.yaml needs. Standard library only.

Usage: python3 -I make_bundle.py JOB_NAME MODEM_SRC BUILD_DIR OUT.zip
MODEM_SRC   git checkout of mARScom-modem at modem_commit.txt, unmodified
BUILD_DIR   appc_sim, appc_tx and appc_rx, static, aarch64
Entries are sorted with a fixed timestamp and modes, so the same inputs give the same ZIP.
"""
import json, subprocess, sys, zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(HERE))
import appc_gate_lib as G

BINARIES = ("appc_sim", "appc_tx", "appc_rx")
ROOT_FILES = ("gate_task.py", "appc_gate_lib.py", "verify_gate.py", "merge.py", "modem_commit.txt")
STAMP = (1980, 1, 1, 0, 0, 0)
REFERENCE = "third_party/m110b-appc/results/heldout2"


def elf(data, name):
    """(machine number, static) of an ELF64 executable."""
    assert data[:4] == b"\x7fELF" and data[4] == 2 and data[5] == 1, f"{name} is not a little-endian ELF64"
    phoff, phentsize, phnum = (int.from_bytes(data[o:o + n], "little") for o, n in ((32, 8), (54, 2), (56, 2)))
    static = all(int.from_bytes(data[phoff + i * phentsize:phoff + i * phentsize + 4], "little") != 3 for i in range(phnum))
    return int.from_bytes(data[18:20], "little"), static


def reference(src):
    """The committed held-out set 2 lines of the repeated points, records and point lines."""
    want = {(m, c, s) for c, m, s in G.REPEAT}
    out = []
    for kind in ("records", "points"):
        for line in (src / f"{REFERENCE}_{kind}.jsonl").read_text().splitlines():
            x = json.loads(line)
            if (x["mode"], x["channel"], x.get("snr", x.get("snr_db"))) in want:
                out.append(line)
    assert sum(l.startswith('{"mode"') for l in out) == len(G.REPEAT), "a repeated point is not in the reference"
    return "".join(l + "\n" for l in out).encode()


def main(job, src, build, out):
    src, build, out = Path(src).resolve(), Path(build).resolve(), Path(out)
    head = subprocess.check_output(["git", "-C", str(src), "rev-parse", "HEAD"]).decode().strip()
    want = (HERE / "modem_commit.txt").read_text().strip()
    assert head == want, f"{src} is at {head}, modem_commit.txt pins {want}"
    assert not subprocess.check_output(["git", "-C", str(src), "status", "--porcelain"]), f"{src} is modified"
    files, pins = {}, {}
    for b in BINARIES:
        data = (build / b).read_bytes()
        machine, static = elf(data, b)
        assert static and machine == 183, f"{b} is not a static aarch64 binary"
        files["build/" + b] = (data, 0o755)
        pins["build/" + b] = G.sha(data)
    for name in ROOT_FILES:
        files[name] = ((HERE / name).read_bytes(), 0o644)
    plan = G.plan(G.JOBS[job], G.costs())
    files["plan.json"] = (G.encode(plan), 0o644)
    if G.JOBS[job] == "gate1":
        files["repeat_ref.jsonl"] = (reference(src), 0o644)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for name in sorted(files):
            data, mode = files[name]
            info = zipfile.ZipInfo(name, STAMP)
            info.compress_type, info.external_attr = zipfile.ZIP_DEFLATED, mode << 16
            z.writestr(info, data, compresslevel=9)
    print(json.dumps({"bundle": {"sha256": G.sha(out.read_bytes()), "bytes": out.stat().st_size,
                                 "unpacked_bytes": sum(len(d) for d, _ in files.values())},
                      "plan_sha256": G.sha(files["plan.json"][0]), "tasks": len(plan), "binaries": pins}, indent=1))


if __name__ == "__main__":
    if len(sys.argv) != 5:
        sys.exit(__doc__)
    main(*sys.argv[1:])

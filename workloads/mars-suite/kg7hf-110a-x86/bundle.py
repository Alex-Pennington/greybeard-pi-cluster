"""Assemble the x86_64 worker ZIP and check it against job.yaml."""
import csv
import hashlib
import io
import json
import os
from pathlib import Path
import re
import runpy
import subprocess
import sys
import zipfile

import yaml

HERE = Path(__file__).resolve().parent
PACKET = HERE.parent / "kg7hf-110a-matrix/packet.py"
pins = runpy.run_path(str(PACKET))
require = pins["require"]
WHEEL = "numpy-2.2.6-cp312-cp312-manylinux_2_17_x86_64.manylinux2014_x86_64.whl"
NUMPY_SHA256 = "fd83c01228a688733f1ded5201c678f0c53ecc1006ffbc404db9f7a899ac6249"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def check_glibc(path):
    """Check required symbol versions without executing the target."""
    report = subprocess.check_output(["readelf", "--wide", "--version-info", path],
                                     env=dict(os.environ, LC_ALL="C"), text=True)
    names = re.findall(r"Name: GLIBC_(\S+)", report)
    require(names and all(re.fullmatch(r"\d+(?:\.\d+)+", s) for s in names),
            f"unexpected glibc versions in {path.name}")
    highest = max(tuple(map(int, s.split("."))) for s in names)
    require(highest <= (2, 39), f"{path.name} requires a newer glibc than Ubuntu 24.04")
    print(path.name, "GLIBC_" + ".".join(map(str, highest)))


def assemble(archive, build, design, wheel, dest):
    require(pins["digest"](archive) == pins["ARCHIVE"], "archive hash")
    numpy = wheel.read_bytes()
    require(wheel.name == WHEEL and sha(numpy) == NUMPY_SHA256, "wrong NumPy wheel")
    with zipfile.ZipFile(archive) as z:
        files = {name: z.read("110a-matrix-extension/" + src) for name, src in (
            ("matrix.py", "reproduce/matrix.py"), ("COPYING", "reproduce/COPYING"),
            ("cases.csv", "data/cases.csv"), ("design/base-cases.csv", "reproduce/base-cases.csv"),
            ("design/rules.json", "reproduce/rules.json"))}
    files["design/rules.json"] = files["design/rules.json"].replace(b"\r\n", b"\n")
    files["design/rules.sha256"] = (sha(files["design/rules.json"]) + "\n").encode()
    for name in ("base-cases.csv", "rules.json", "rules.sha256"):
        require(files["design/" + name] == (design / name).read_bytes(), "design mismatch")
    rows = list(csv.DictReader(io.StringIO(files["design/base-cases.csv"].decode())))
    bases = [(r["base"], int(r["seed"])) for r in rows]
    require(len(bases) == len({k for k, _ in bases}) == 792, "base count")
    cases = list(csv.DictReader(io.StringIO(files["cases.csv"].decode())))
    tasks = [(f"{base}.{tx}.{sim}", seed) for base, seed in bases
             for tx in ("kg7hf", "greybeard") for sim in ("pathsim", "signal_lab", "hfchansim")]
    require(len(cases) == 4752 and {(r["replay_id"], int(r["seed"])) for r in cases} == set(tasks)
            and all(r["replay_id"] == ".".join((r["base"], r["tx"], r["sim"])) for r in cases),
            "replay IDs or seeds")
    for key in {r["payload_sha256"] for r in rows}:
        payload = (design / "payloads" / (key + ".bin")).read_bytes()
        require(sha(payload) == key, "payload mismatch")
        files["design/payloads/" + key + ".bin"] = payload
    files["packet.py"] = PACKET.read_bytes()
    files["replay.py"] = (HERE / "replay.py").read_bytes()
    files["numpy.whl"] = numpy
    files["numpy.json"] = json.dumps(dict(numpy_version="2.2.6", numpy_wheel_sha256=NUMPY_SHA256)).encode()
    files["build.json"] = (build / "build.json").read_bytes()
    files["build-signal-lab.json"] = (build / "build-signal-lab.json").read_bytes()
    info = json.loads(files["build.json"])
    lab = json.loads(files["build-signal-lab.json"])
    require(info["sources"] == pins["PINS"] and info["versions"]["target"] == "x86_64-linux-gnu"
            and lab["source"] == "kg7hf/waveform-generator@" + pins["PINS"]["kg7hf/waveform-generator"],
            "build identity")
    require(len(info["sha256"]) == 6 and set(lab["sha256"]) == {"signal_lab_render"},
            "build manifests must describe six tools plus Signal Lab")
    patch = "signal-lab-spool.patch"
    files[patch] = (HERE / patch).read_bytes()
    require(lab["spool_patch"]["file"] == patch and lab["spool_patch"]["sha256"] == sha(files[patch]),
            "wrong Signal Lab spool patch")
    wave = build / "src/waveform-generator"
    for name in ("COPYRIGHT", "THIRD_PARTY_NOTICES.md",
                 "patches/pathsim-b5fa9ae-gcc14-cli-hilbert-onset-seed-paths-truth.notice.md",
                 "third_party/pathsim/COPYING"):
        files["notices/" + name] = (wave / name).read_bytes()
    header = (wave / "third_party/pathsim/cxxopts.h").read_bytes()
    files["notices/cxxopts.txt"] = header.split(b"*/", 1)[0] + b"*/\n"
    binaries = {}
    for name, digest in (info["sha256"] | lab["sha256"]).items():
        require(Path(name).name == name, "binary path")
        data = (build / "bin" / name).read_bytes()
        require(sha(data) == digest and data[:6] == b"\x7fELF\x02\x01" and data[18:20] == b">\0",
                "binary hash or architecture")
        check_glibc(build / "bin" / name)
        binaries["bin/" + name] = digest
        files["bin/" + name] = data
    require(len(binaries) == 7, "binary count")
    with zipfile.ZipFile(dest, "x") as z:
        for name in sorted(files):
            z.writestr(zipfile.ZipInfo(name), files[name])
    return tasks, binaries, pins["digest"](dest)


if __name__ == "__main__":
    tasks, binaries, digest = assemble(*map(Path, sys.argv[1:]))
    spec = yaml.safe_load((HERE / "job.yaml").read_text())
    require(tasks == [(t["id"], t["seed"]) for t in spec["tasks"]], "task list")
    require(binaries == spec["build"]["binaries"] and digest == spec["bundle"]["sha256"],
            "build differs from review pins")
    print(len(tasks), "replay IDs,", len(binaries), "executables, SHA-256", digest)

"""Assemble and check the private review bundle against job.yaml."""
import csv
import hashlib
import io
import json
from pathlib import Path
import runpy
import sys
import zipfile

import yaml

HERE = Path(__file__).resolve().parent
PACKET = HERE.parent / "kg7hf-110a-matrix/packet.py"
pins = runpy.run_path(str(PACKET))
require = pins["require"]


def sha(data):
    return hashlib.sha256(data).hexdigest()


def assemble(archive, build, design, dest):
    require(pins["digest"](archive) == pins["ARCHIVE"], "archive hash")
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
    tasks = [(r["base"], int(r["seed"])) for r in rows]
    require(len(tasks) == len({k for k, _ in tasks}) == 792, "task count")
    for key in {r["payload_sha256"] for r in rows}:
        payload = (design / "payloads" / (key + ".bin")).read_bytes()
        require(sha(payload) == key, "payload mismatch")
        files["design/payloads/" + key + ".bin"] = payload
    files["packet.py"] = PACKET.read_bytes()
    files["replay.py"] = (HERE / "replay.py").read_bytes()
    info = json.loads((build / "build.json").read_text())
    lab = json.loads((build / "build-signal-lab.json").read_text())
    require(info["sources"] == pins["PINS"] and info["versions"]["target"] == "x86_64-linux-gnu"
            and lab["source"] == "kg7hf/waveform-generator@" + pins["PINS"]["kg7hf/waveform-generator"],
            "build identity")
    binaries = {}
    for name, digest in (info["sha256"] | lab["sha256"]).items():
        require(Path(name).name == name, "binary path")
        data = (build / "bin" / name).read_bytes()
        require(sha(data) == digest and data[:6] == b"\x7fELF\x02\x01" and data[18:20] == b">\0",
                "binary hash or architecture")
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
    print(len(tasks), "bases,", len(binaries), "executables, SHA-256", digest)

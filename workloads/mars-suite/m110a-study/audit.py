"""Check the four version-2 declarations and any supplied ZIPs, without registration."""

import argparse
from collections import Counter
import json
from pathlib import Path
import sys
import zipfile

HERE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path[:0] = [str(HERE), str(HERE.parents[2] / "provision")]
import general_job
from plan import KAT, PINS, coverage, indexed, ledger, observations, require, sha
from provider_runtime import RUNTIME
from package import BINS, SHARED, check_executable, manifest


def inspect(folder, spec, tasks, lane, arch, plan, offsets):
    path = folder / (spec["job_name"] + ".zip")
    require(sha(path.read_bytes()) == spec["bundle"]["sha256"], "bundle hash")
    with zipfile.ZipFile(path) as z:
        general_job.check_zip(z, 512 << 20)
        lock = json.loads(z.read("lock.json"))
        require((lock["arch"], lock["lane"]) == (arch, lane), "bundle identity")
        require(
            lock["pin"] == PINS["modem"]["commit"]
            and lock["observer"] == PINS["modem"]["observer"]
            and lock["experiment"] == PINS["modem"]["experiment"],
            "revision",
        )
        require(z.read("plan.jsonl") == plan and z.read("offsets.json") == offsets, "index")
        require(
            set(z.namelist()) == set(lock["files"]) | set(lock["runtime"]) | {"lock.json"},
            "manifest coverage",
        )
        require(
            all(sha(z.read(k)) == v for k, v in (lock["files"] | lock["runtime"]).items()),
            "member hash",
        )
        if lane == "reference":
            require(
                all(lock["files"].get(k) == v for k, v in RUNTIME.items()), "reference runtime hashes"
            )
        else:
            require("external.py" not in z.namelist(), "private runtime")
        for key in set(SHARED) - (set(RUNTIME) if lane == "reference" else set()):
            require(z.read(key) == (HERE / key).read_bytes(), "stale helper " + key)
        require(
            z.read("matrix.py")
            and sha(z.read("matrix.py")) == PINS["paul"]["member_sha256"]["reproduce/matrix.py"],
            "renderer",
        )
        if lane == "reference":
            require(
                lock["provider"] == PINS["brain_reference"]["linux_" + arch], "private reference lock"
            )
        else:
            require(
                "provider" not in lock and "bin/reference" not in z.namelist(), "reference isolation"
            )
        for key, digest in spec["build"]["binaries"].items():
            blob = z.read(key)
            require(lock["files"][key] == sha(blob) == digest, "executable digest")
            check_executable(blob, arch)
        for r in tasks:
            if r.get("published"):
                require(
                    sha(z.read("samples/" + r["id"] + ".wav")) == r["reference"], "published source"
                )
            if r["panel"] in ("H", "T"):
                h = r["payload_sha256"]
                require(lock["files"]["payloads/" + h + ".bin"] == h, "historical payload")
    print("  ZIP verified", path.name, path.stat().st_size)


def audit(archive, public, licensed):
    rows = ledger(archive)
    data, index = indexed(rows)
    planned = coverage(rows)
    total = 0
    for arch, suffix in [("arm64", "arm64"), ("x86_64", "x86")]:
        counts = Counter()
        for lane, pre, artifacts in [("public", "", public), ("reference", "ref-", licensed)]:
            job = "m110a-study-" + pre + suffix
            raw = (HERE.parent / job / "job.yaml").read_bytes()
            spec = general_job.load(raw)
            binaries = spec["build"]["binaries"]
            names = BINS | ({"reference"} if pre else set())
            require(set(binaries) == {"bin/" + key for key in names}, "executable coverage")
            tasks = [r for r in rows if observations(r, lane)]
            require(
                raw == manifest(job, arch, spec["bundle"]["sha256"], binaries, tasks, bool(pre), False),
                "generated job differs",
            )
            require(tasks[0]["id"] == KAT and spec["smoke"]["task"] == KAT, "smoke")
            for task, r in zip(spec["tasks"], tasks, strict=True):
                require((task["id"], task["seed"]) == (r["id"], r["seed"]), "task assignment")
                if r["id"] != KAT:
                    counts.update((v, r["panel"], p) for p, v in observations(r, lane))
            print(job, sha(raw), len(tasks) - 1, "primary tasks + qualification", flush=True)
            if artifacts:
                inspect(artifacts, spec, tasks, lane, arch, data, index)
        require(counts == planned, "missing panel")
        require(
            all(counts["stock", "H", p] == 4752 for p in ("MF", "ML", "KF", "KL", "BF", "BL")),
            "baseline",
        )
        total += sum(counts.values())
    require(total == 593144, "total")
    print("All four manifests verified.", total, "observations, ledger", sha(data))


if __name__ == "__main__":
    a = argparse.ArgumentParser(description=__doc__)
    a.add_argument("archive", type=Path, help="verified extracted 110a-matrix-extension directory")
    a.add_argument("--public", type=Path)
    a.add_argument("--licensed", type=Path)
    args = a.parse_args()
    audit(args.archive, args.public, args.licensed)

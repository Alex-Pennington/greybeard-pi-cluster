"""Build or verify only the two split public M110A jobs for #31."""

import argparse
import contextlib
import io
import sys
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(HERE))
import package
from parts import parts
from plan import KAT, indexed, ledger, observations, require, sha

TARGETS = (("arm64", "m110a-study-arm64"), ("x86_64", "m110a-study-x86"))


def partition(rows):
    recipes, tasks = [], []
    total = 0
    for row in rows:
        pairs = observations(row, "public")
        if not pairs:
            continue
        group = parts(row, "public")
        require([p for _, ps in group for p in ps] == pairs, "observation partition")
        recipes.append(row)
        tasks.extend(dict(id=key, seed=row["seed"]) for key, _ in group)
        if row["id"] != KAT:
            total += len(pairs)
    require(len(recipes) == 13146 and recipes[0]["id"] == KAT, "public inputs")
    require(len(tasks) == len({r["id"] for r in tasks}) == 26620, "public assignments")
    require(total == 216170, "public observations")
    return recipes, tasks


def manifest(name, arch, digest, binaries, tasks):
    spec = package.manifest(name, arch, digest, binaries, tasks, False, False)
    old = b"$STUDY/package.py"
    require(spec.count(old) == 1, "public build entry")
    return spec.replace(old, b"$STUDY/public_jobs.py")


def build(dest, generate):
    require(not dest.resolve().is_relative_to(HERE.parents[2]), "use a non-repository destination")
    rows = ledger(package.ARCHIVE)
    _, tasks = partition(rows)
    # Extend the input list only in this public build and restore it on exit.
    original = package.SHARED
    try:
        package.SHARED = original + ("parts.py",)
        for arch, job in TARGETS:
            # The common packer counts unsplit recipes. Report the actual
            # task and bundle totals below once the partition is applied.
            with contextlib.redirect_stdout(io.StringIO()):
                name, _ = package.assemble(rows, arch, dest)
            require(job == name, "public package")
            path = dest / (name + ".zip")
            with zipfile.ZipFile(path) as z:
                binaries = {"bin/" + k: sha(z.read("bin/" + k)) for k in sorted(package.BINS)}
                require(z.read("parts.py") == (HERE / "parts.py").read_bytes(), "partition source")
            spec = manifest(name, arch, sha(path.read_bytes()), binaries, tasks)
            if not generate:
                require(spec == (HERE.parent / job / "job.yaml").read_bytes(), "public job pin")
            target = dest / job / "job.yaml"
            target.parent.mkdir(exist_ok=True)
            target.write_bytes(spec)
            print(name, "ZIP", sha(path.read_bytes()))
            print(name, len(tasks) - 1, "primary tasks plus qualification, manifest", sha(spec))
    finally:
        package.SHARED = original


def audit_jobs(archive, folder):
    from audit import general_job, inspect

    rows = ledger(archive)
    recipes, tasks = partition(rows)
    data, index = indexed(rows)
    for arch, name in TARGETS:
        raw = (HERE.parent / name / "job.yaml").read_bytes()
        spec = general_job.load(raw)
        binaries = spec["build"]["binaries"]
        require(set(binaries) == {"bin/" + key for key in package.BINS}, "public executable coverage")
        require(raw == manifest(name, arch, spec["bundle"]["sha256"], binaries, tasks), "public job")
        require(spec["smoke"]["task"] == KAT, "smoke")
        require(
            [(t["id"], t["seed"]) for t in spec["tasks"]] == [(t["id"], t["seed"]) for t in tasks],
            "public assignment order",
        )
        if folder:
            inspect(folder, spec, recipes, "public", arch, data, index)
            with zipfile.ZipFile(folder / (name + ".zip")) as z:
                require(z.read("parts.py") == (HERE / "parts.py").read_bytes(), "partition source")
        print(name, sha(raw), "26619 primary tasks, 216170 observations, ledger", sha(data))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "directory", type=Path, nargs="?", help="output directory or existing ZIPs for audit"
    )
    parser.add_argument(
        "--audit", type=Path, metavar="ARCHIVE", help="check against the original matrix"
    )
    parser.add_argument("--generate", action="store_true", help="emit review candidates outside Git")
    args = parser.parse_args()
    if args.audit:
        require(not args.generate, "cannot generate during verification")
        audit_jobs(args.audit, args.directory)
    else:
        require(args.directory is not None, "expected a build destination")
        build(args.directory, args.generate)

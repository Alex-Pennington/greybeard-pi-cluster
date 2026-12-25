"""Pin the candidate, build the bundles and write or audit the four job files.

  up_package.py repin COMMIT [--bundles DIR]   the one command that sets the candidate pin: writes
                                               up_pins.json and the four job.yaml. With --bundles it
                                               takes the ZIP and executable hashes from DIR/<job>.zip
                                               of every lane found there; a lane without a ZIP keeps
                                               zero hashes and stays marked PENDING
  up_package.py fetch                          (builder, online) the candidate's source at the pin
  up_package.py compile ARCH                   (builder, offline) candidate m110a_rx and m110_lan
  up_package.py build OUT --study-zips DIR [--lane public|reference]
                                               (builder, offline) overlay on the registered study ZIPs
  up_package.py audit [--bundles DIR] [--plan plan.jsonl]

A bundle is the registered study bundle of the same lane and architecture, every member checked
against that bundle's own lock, plus the files of this directory and the two candidate
executables. No study executable is recompiled, so the stock and study arms run the binaries the
finished study ran. The reference lane is built by the same command from the two registered
reference ZIPs on an authorized host; this file reads no provider source.
"""

import argparse
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(HERE))
import upgrade
from upgrade import KAT, LANES, encode, require, sha

SUITE = HERE.parent
ROOT = Path.cwd().resolve()
ARCHES = (("arm64", "aarch64-linux-gnu-", 183), ("x86_64", "", 62))
OVERLAY = ("upgrade.py", "candidate.py", "up_score.py", "up_worker.py", "up_verify.py", "up_pins.json",
           "up_arms.csv", "up_points.csv", "up_groups.csv", "up_coverage.csv")
CANDIDATE = {"candidate_rx": "m110a_rx", "candidate_lan": "m110_lan"}
ZERO40, ZERO64 = "0" * 40, "0" * 64
# Planning figures (upgrade.estimate): about the 90th percentile of a task on each class.
EXPECTED = {("public", "arm64"): 300, ("public", "x86_64"): 180,
            ("reference", "arm64"): 330, ("reference", "x86_64"): 220}


def pins():
    return json.loads((HERE / "up_pins.json").read_text())


def job_name(lane, arch):
    return pins()["jobs"][lane][arch]


def study_job(lane, arch):
    import yaml

    name = pins()["study"][lane][arch]
    return name, yaml.safe_load((SUITE / name / "job.yaml").read_bytes())


def tasks(lane, arch, rows=None):
    rows = upgrade.all_rows(upgrade.offline_rows()) if rows is None else rows
    return [dict(id=task, seed=row["seed"]) for task, row, _ in upgrade.assignments(rows, lane, arch)]


def check_executable(blob, machine):
    require(blob[:6] == b"\x7fELF\x02\x01" and int.from_bytes(blob[18:20], "little") == machine,
            "wrong executable architecture")
    start = int.from_bytes(blob[32:40], "little")
    size, num = (int.from_bytes(blob[x:x + 2], "little") for x in (54, 56))
    require(size == 56 and num and start + num * size <= len(blob)
            and all(int.from_bytes(blob[i:i + 4], "little") != 3
                    for i in range(start, start + num * size, size)), "expected a static executable")


def manifest(lane, arch, commit, digest, candidate_bins):
    """The job file. Zero hashes mean the pin or the bundle is still pending; the loader accepts
    the file and staging refuses it, so a pending job cannot run."""
    import yaml

    x86 = arch == "x86_64"
    name = job_name(lane, arch)
    base_name, base = study_job(lane, arch)
    binaries = dict(base["build"]["binaries"])
    binaries.update({"bin/" + k: candidate_bins.get(k, ZERO64) for k in sorted(CANDIDATE)})
    command = ("Build the toolchain stage of m110a-study/Dockerfile, then m110a-upgrade/Dockerfile: "
               "up_package.py build /out --study-zips /study, an overlay on " + base_name
               + " " + base["bundle"]["sha256"] + " with candidate " + commit)
    if lane == "reference":
        command = ("On an authorized host: python3 -I up_package.py build OUT --lane reference "
                   "--study-zips REGISTERED_REFERENCE_ZIPS, an overlay on " + base_name + " "
                   + base["bundle"]["sha256"] + " with candidate " + commit)
    before = dict(
        schema_version=2, project="mars-suite", job_name=name,
        source=dict(repository="https://github.com/" + pins()["candidate"]["repo"], git_commit=commit,
                    working_directory="."),
        bundle=dict(sha256=digest),
        build=dict(architecture=arch, command=command, binaries=binaries),
        target=dict(architecture=arch,
                    os="Ubuntu 24.04 LTS x86_64" if x86 else "Raspberry Pi OS Lite 64-bit Trixie",
                    dependencies=["CPython " + ("3.12" if x86 else "3.13"),
                                  "bundled NumPy 2.2.6 and static native tools",
                                  "local DTE over loopback only for ML"]))
    before["network"] = "loopback"
    if x86:
        before["build"]["static_only"] = True
    args = ["/usr/bin/python3", "-I"]
    tokens = ["{task_id}", "{seed}", "{attempt_dir}"]
    after = dict(
        commands=dict(probe=dict(argv=args + ["up_worker.py", *tokens, "{work_dir}"], exit_codes=[0])),
        smoke=dict(task=KAT, boards=1, expect_exit=0),
        verifier=dict(argv=args + ["up_verify.py", *tokens, "{exit}"], accept_exit=[0],
                      timeout_seconds=60, memory_mib=256),
        resources=dict(cpus=1, peak_ram_mib=512, scratch_mib=320, timeout_seconds=3600, output_mib=8,
                       min_available_mib=640, expected_seconds=EXPECTED[lane, arch]),
        outputs=["input.json (recipe, hashes, runtime and board)",
                 "observations.jsonl (one receiver's evidence and outcome per line)",
                 "receipt.sha256 (input.json concatenated with observations.jsonl)"],
        constraints=dict(offline=True, physical_rf=False, privileged_access=False))
    head = ""
    if ZERO40 == commit or ZERO64 in (digest, *binaries.values()):
        head = ("# PENDING PIN. The zero hashes below stand for the candidate commit, its two executables\n"
                "# and the bundle. Written by ../m110a-upgrade/up_package.py repin; do not edit by hand.\n")
    listed = "".join(f"  - {{id: {t['id']}, group: probe, seed: {t['seed']}}}\n" for t in tasks(lane, arch))
    return (head + yaml.safe_dump(before, sort_keys=False) + "tasks:\n" + listed
            + yaml.safe_dump(after, sort_keys=False)).encode()


def read_bundle(path):
    with zipfile.ZipFile(path) as z:
        lock = json.loads(z.read("lock.json"))
        bins = {k: lock["files"]["bin/" + k] for k in CANDIDATE}
    return sha(path.read_bytes()), lock, bins


def repin(commit, bundles):
    require(re.fullmatch("[0-9a-f]{40}", commit) is not None, "a full 40-hex commit")
    p = pins()
    p["candidate"]["commit"] = commit
    p["candidate"]["status"] = (
        "PLACEHOLDER: the upgrade has no final commit yet. Set it with up_package.py repin, never by hand."
        if commit == ZERO40 else "pinned by up_package.py repin")
    (HERE / "up_pins.json").write_text(json.dumps(p, indent=2) + "\n")
    for lane in LANES:
        for arch, _, _ in ARCHES:
            name = job_name(lane, arch)
            digest, bins = ZERO64, {}
            zip_path = bundles / (name + ".zip") if bundles else None
            if zip_path and zip_path.is_file():
                digest, lock, bins = read_bundle(zip_path)
                require(lock["candidate"] == commit and (lock["arch"], lock["lane"]) == (arch, lane),
                        "bundle of another pin: " + name)
            spec = manifest(lane, arch, commit, digest, bins)
            target = SUITE / name / "job.yaml"
            target.parent.mkdir(exist_ok=True)
            target.write_bytes(spec)
            print(name, "job.yaml", sha(spec), "bundle", digest if digest != ZERO64 else "PENDING")


def fetch():
    """Online builder step: third_party/m110-modem of the candidate commit into sources/upgrade."""
    p = pins()["candidate"]
    require(p["commit"] != ZERO40, "the candidate is not pinned")
    repo = ROOT / "sources/upgrade.git"
    repo.mkdir(parents=True)
    run = lambda *a: subprocess.run(list(map(str, a)), check=True, cwd=repo)
    run("git", "init", "-q", "--bare")
    run("git", "fetch", "--no-tags", "--depth=1", "https://github.com/" + p["repo"] + ".git", p["commit"])
    got = subprocess.check_output(["git", "rev-parse", "FETCH_HEAD"], cwd=repo, text=True).strip()
    require(got == p["commit"], "fetched another commit")
    raw = subprocess.check_output(["git", "archive", p["commit"] + ":third_party/m110-modem"], cwd=repo)
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as tree:
        tree.extractall(ROOT / "sources/upgrade", filter="data")


def compile_candidate(arch, jobs):
    """The study's compile.py recipe for its own modem builds, for the two candidate targets."""
    cross, machine = {a: (c, m) for a, c, m in ARCHES}[arch]
    out = ROOT / "upgrade" / arch
    (out / "bin").mkdir(parents=True, exist_ok=True)
    os.environ.update(SOURCE_DATE_EPOCH="1780000000", LC_ALL="C", TZ="UTC")
    flags = f"-ffile-prefix-map={ROOT}=/study -ffp-contract=off -fno-fast-math"
    args = ["-G", "Ninja", "-DCMAKE_BUILD_TYPE=Release", "-DCMAKE_FIND_USE_PACKAGE_REGISTRY=OFF",
            "-DCMAKE_FIND_USE_SYSTEM_PACKAGE_REGISTRY=OFF", f"-DCMAKE_C_COMPILER={cross}gcc",
            f"-DCMAKE_CXX_COMPILER={cross}g++", "-DCMAKE_EXE_LINKER_FLAGS=-static",
            "-DCMAKE_C_FLAGS=" + flags, "-DCMAKE_CXX_FLAGS=" + flags]
    if cross:
        args += ["-DCMAKE_SYSTEM_NAME=Linux", "-DCMAKE_SYSTEM_PROCESSOR=aarch64"]
    run = lambda *a: subprocess.run(list(map(str, a)), check=True)
    run("cmake", "-S", ROOT / "sources/upgrade", "-B", out / "cmake", *args)
    run("cmake", "--build", out / "cmake", "--parallel", jobs, "--target", *CANDIDATE.values())
    record = dict(arch=arch, commit=pins()["candidate"]["commit"], flags=flags.replace(str(ROOT), "<build-root>"),
                  binaries={})
    for name, target in CANDIDATE.items():
        (exe,) = (p for p in (out / "cmake").rglob(target) if p.is_file() and os.access(p, os.X_OK))
        run(cross + "strip", "--strip-all", "-o", out / "bin" / name, exe)
        blob = (out / "bin" / name).read_bytes()
        check_executable(blob, machine)
        record["binaries"][name] = sha(blob)
    (out / "build.json").write_text(json.dumps(record, indent=2) + "\n")
    print(arch, record["binaries"])


def same_plan(raw):
    """The offline ledger selects exactly the rows of the pinned plan.jsonl, with their seeds."""
    require(sha(raw) == pins()["study"]["plan_sha256"], "study plan.jsonl")
    real = {r["id"]: r for r in map(json.loads, raw.splitlines())}
    for lane in LANES:
        for row in upgrade.selected(upgrade.offline_rows(), lane):
            r = real[row["id"]]
            keys = set(row) - ({"payload_sha256"} if row["panel"] == "T" else set())
            require(all(r.get(k) == row[k] for k in keys) and set(r) - {"published", "reference",
                    "reference_clean", "watch"} <= set(row), "ledger row " + row["id"])
    return real


def assemble(lane, arch, study_zips, candidate_dir, dest):
    machine = {a: m for a, _, m in ARCHES}[arch]
    commit = pins()["candidate"]["commit"]
    require(commit != ZERO40, "the candidate is not pinned")
    base_name, base = study_job(lane, arch)
    raw = (study_zips / (base_name + ".zip")).read_bytes()
    require(sha(raw) == base["bundle"]["sha256"], "not the registered study bundle " + base_name)
    files = {}
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        old = json.loads(z.read("lock.json"))
        members = old["files"] | old["runtime"]
        require(set(z.namelist()) == set(members) | {"lock.json"} and (old["arch"], old["lane"]) == (arch, lane),
                "study bundle members")
        for key, digest in members.items():
            files[key] = z.read(key)
            require(sha(files[key]) == digest, "study member " + key)
        files["study-lock.json"] = z.read("lock.json")
    same_plan(files["plan.jsonl"])
    require(("bin/reference" in files) == (lane == "reference") == ("external.py" in files), "lane boundary")
    for key in OVERLAY:
        require(key not in files, "overlay would replace a study member: " + key)
        files[key] = (HERE / key).read_bytes()
    record = json.loads((candidate_dir / arch / "build.json").read_bytes())
    require(record["commit"] == commit and record["arch"] == arch, "candidate build record")
    for name in CANDIDATE:
        blob = (candidate_dir / arch / "bin" / name).read_bytes()
        require(sha(blob) == record["binaries"][name], "candidate binary " + name)
        check_executable(blob, machine)
        files["bin/" + name] = blob
    lock = dict(design=upgrade.DESIGN, candidate=commit, arch=arch, lane=lane,
                study=dict(job=base_name, bundle=base["bundle"]["sha256"], lock=sha(files["study-lock.json"]),
                           pin=old["pin"], observer=old["observer"], experiment=old["experiment"]),
                candidate_build=record,
                files={k: sha(v) for k, v in files.items() if not k.startswith("pylib/")},
                runtime={k: sha(v) for k, v in files.items() if k.startswith("pylib/")})
    require(set(lock["runtime"]) == set(old["runtime"]), "runtime members")
    files["lock.json"] = encode(lock)
    name = job_name(lane, arch)
    dest.mkdir(exist_ok=True, parents=True)
    require(sum(map(len, files.values())) <= 512 << 20, "bundle exceeds intake limit")
    runnable = {k for k in files if k.startswith("bin/") or ".so." in k or k.endswith(".so")}
    with zipfile.ZipFile(dest / (name + ".zip"), "w") as z:
        for key, data in sorted(files.items()):
            require(len(key) <= 160 and re.fullmatch(r"[a-zA-Z0-9_][-a-zA-Z0-9_./+]*", key)
                    and ".." not in key.split("/"), "member path " + key)
            entry = zipfile.ZipInfo(key, (1980, 1, 1, 0, 0, 0))
            entry.create_system = 3
            entry.external_attr = (0o100755 if key in runnable else 0o100644) << 16
            z.writestr(entry, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=6)
    digest = sha((dest / (name + ".zip")).read_bytes())
    print(name, digest, len(tasks(lane, arch)) - 1, "tasks plus qualification")
    return name, digest


def audit(bundles, plan_file):
    """Loader, task list, counts and, when given, the real ledger and the built ZIPs."""
    sys.path.insert(0, str(HERE.parents[2] / "provision"))
    import general_job

    rows = upgrade.all_rows(upgrade.offline_rows())
    upgrade.coverage(rows)
    if plan_file:
        same_plan(plan_file.read_bytes())
        print("offline ledger equals the pinned plan.jsonl on every selected row")
    commit = pins()["candidate"]["commit"]
    for lane in LANES:
        for arch, _, machine in ARCHES:
            want = tasks(lane, arch, rows)
            require(len(want) == len({t["id"] for t in want}) and want[0]["id"] == KAT, "task identities")
            name = job_name(lane, arch)
            raw = (SUITE / name / "job.yaml").read_bytes()
            spec = general_job.load(raw)
            bins = {k: spec["build"]["binaries"]["bin/" + k] for k in CANDIDATE}
            require(raw == manifest(lane, arch, commit, spec["bundle"]["sha256"],
                                    {k: v for k, v in bins.items() if v != ZERO64}), "generated job differs: " + name)
            require([(t["id"], t["seed"]) for t in spec["tasks"]] == [(t["id"], t["seed"]) for t in want]
                    and spec["smoke"]["task"] == KAT, "task assignment")
            pending = ZERO40 == commit or ZERO64 in (spec["bundle"]["sha256"], *bins.values())
            state = "PENDING PIN" if pending else "pinned"
            zip_path = bundles / (name + ".zip") if bundles else None
            if zip_path and zip_path.is_file():
                digest, lock, built = read_bundle(zip_path)
                require(not pending and digest == spec["bundle"]["sha256"] and built == bins
                        and lock["candidate"] == commit, "bundle differs from its job file")
                with zipfile.ZipFile(zip_path) as z:
                    general_job.check_zip(z, 512 << 20)
                    require(set(z.namelist()) == set(lock["files"]) | set(lock["runtime"]) | {"lock.json"}
                            and all(sha(z.read(k)) == v for k, v in (lock["files"] | lock["runtime"]).items()),
                            "bundle members")
                    require(all(z.read(k) == (HERE / k).read_bytes() for k in OVERLAY), "stale overlay")
                    for key, digest in spec["build"]["binaries"].items():
                        require(lock["files"][key] == digest, "executable digest " + key)
                        check_executable(z.read(key), machine)
                state += ", ZIP verified"
            print(name, sha(raw), len(want) - 1, "tasks plus qualification,", state)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("repin")
    s.add_argument("commit")
    s.add_argument("--bundles", type=Path)
    sub.add_parser("fetch")
    s = sub.add_parser("compile")
    s.add_argument("arch", choices=["arm64", "x86_64"])
    s.add_argument("--jobs", type=int, default=3)
    s = sub.add_parser("build")
    s.add_argument("output", type=Path)
    s.add_argument("--study-zips", type=Path, required=True)
    s.add_argument("--candidate", type=Path, default=ROOT / "upgrade")
    s.add_argument("--lane", choices=LANES, default="public")
    s = sub.add_parser("audit")
    s.add_argument("--bundles", type=Path)
    s.add_argument("--plan", type=Path)
    a = p.parse_args()
    if a.cmd == "repin":
        repin(a.commit, a.bundles)
    elif a.cmd == "fetch":
        fetch()
    elif a.cmd == "compile":
        compile_candidate(a.arch, a.jobs)
    elif a.cmd == "build":
        require(not a.output.resolve().is_relative_to(HERE.parents[2]), "use a non-repository destination")
        if a.lane == "reference":
            os.umask(0o077)
        for arch, _, _ in ARCHES:
            assemble(a.lane, arch, a.study_zips, a.candidate, a.output)
    else:
        audit(a.bundles, a.plan)


if __name__ == "__main__":
    main()

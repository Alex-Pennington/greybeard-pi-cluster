"""Build and verify two pinned handoffs. The licensed lane is always a separate build."""

import argparse
import json
import os
import re
import sys
import zipfile
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from provider_runtime import checked_files
from plan import KAT, PINS, encode, indexed, ledger, observations, payload, require, sha

ROOT = Path.cwd().resolve()
ARCHIVE = ROOT / "archive" / PINS["paul"]["root"]
MODEM = ROOT / "sources/mARScom-modem"
WG = ROOT / "sources/waveform-generator"
BINS = set(
    "m110a_rx observed_lan study_rx study_lan current_tx m110d_chan modem_tx_wav "
    "hfchansim pathsim_chain signal_lab_render m110_app_decode m110_tx_to_pcm".split()
)
SHARED = (
    "plan.py",
    "render.py",
    "receivers.py",
    "score.py",
    "worker.py",
    "verify.py",
    "pins.json",
    "coverage.csv",
    "profiles.csv",
    "techniques.csv",
    "kaiser.txt",
    "kg-clock.patch",
    "arm_compile.py",
    "freeze.py",
)
SMOKE = "qualification"


def check_executable(b, arch):
    require(
        b[:6] == b"\x7fELF\x02\x01"
        and int.from_bytes(b[18:20], "little") == (62 if arch == "x86_64" else 183),
        "wrong executable architecture",
    )
    start = int.from_bytes(b[32:40], "little")
    size, num = (int.from_bytes(b[x : x + 2], "little") for x in (54, 56))
    require(
        size == 56
        and num
        and start + num * size <= len(b)
        and all(
            int.from_bytes(b[i : i + 4], "little") != 3 for i in range(start, start + num * size, size)
        ),
        "expected a static executable",
    )


def add_ref(files, provider, arch):
    # This path must be on an authorized private builder. No provider content
    # enters the default images, repo, source diff or public bundles.
    d = provider / arch
    record = json.loads((d / "build.json").read_bytes())
    binary = (d / "reference").read_bytes()
    require(
        record == PINS["brain_reference"]["linux_" + arch]
        and record["architecture"] == arch
        and record["reference_sha256"] == sha(binary)
        and record["tx_hz"] == record["rx_hz"] == 9600
        and record["abi"] == "cm110s-msb32-v1"
        and re.fullmatch("[0-9a-f]{64}", record["revision"])
        and record["adapter_sha256"] == sha((provider / "reference.cpp").read_bytes()),
        "reference provenance",
    )
    check_executable(binary, arch)
    require(sha(binary) not in {sha(files["bin/" + x]) for x in BINS}, "substituted reference")
    files.update(checked_files(provider))
    files["bin/reference"] = binary
    return record


def base_files(rows):
    files = {name: (HERE / name).read_bytes() for name in SHARED}
    files["plan.jsonl"], files["offsets.json"] = indexed(rows)
    files["matrix.py"] = (ARCHIVE / "reproduce/matrix.py").read_bytes()
    files["COPYING"] = (ARCHIVE / "reproduce/COPYING").read_bytes()
    files["notices/modem.txt"] = (MODEM / "LICENSE").read_bytes()
    files["notices/core.txt"] = (ROOT / "sources/modem-core/COPYING").read_bytes()
    files["notices/legacy.txt"] = (
        ROOT / "sources/greybeard-ale-public/third_party/m110-modem/LICENSE"
    ).read_bytes()
    for name in (
        "COPYRIGHT",
        "THIRD_PARTY_NOTICES.md",
        "third_party/pathsim/COPYING",
        "patches/pathsim-b5fa9ae-gcc14-cli-hilbert-onset-seed-paths-truth.notice.md",
    ):
        files["notices/" + name] = (WG / name).read_bytes()
    files["notices/cxxopts.txt"] = (WG / "third_party/pathsim/cxxopts.h").read_bytes().split(b"*/", 1)[
        0
    ] + b"*/\n"
    files["signal-lab-spool.patch"] = (
        HERE.parent / "kg7hf-110a-x86/signal-lab-spool.patch"
    ).read_bytes()
    for name in (
        "conformance/runner_lib.py",
        "conformance/progress_lib.py",
        "conformance/stream_rx.py",
        "tools/live_110a.py",
        "tools/content_check.py",
        "tools/modem_payload.py",
    ):
        files[name] = (MODEM / name).read_bytes()
    for row in rows:
        if row.get("published"):
            files["samples/" + row["id"] + ".wav"] = (
                ARCHIVE / "samples" / row["replay_id"] / "rx.wav"
            ).read_bytes()
        if row["panel"] in ("H", "T"):
            name = "payloads/" + row["payload_sha256"] + ".bin"
            if name not in files:
                files[name] = payload(row, ROOT / "design")
    require(len([p for p in files if p.startswith("payloads/")]) == 22, "historical payloads")
    return files


def wheel(files, arch):
    folder = Path("/wheels") if arch == "x86_64" else ROOT / "wheels-arm"
    (w,) = folder.glob("numpy-*.whl")
    require(sha(w.read_bytes()) == PINS["numpy"][arch], "NumPy wheel")
    with zipfile.ZipFile(w) as z:
        for entry in z.infolist():
            if entry.is_dir() or "tests" in entry.filename.split("/")[:-1]:
                continue
            files["pylib/" + entry.filename] = z.read(entry)


def assemble(rows, arch, dest, provider=None, frozen=None):
    lane = "reference" if provider else "public"
    suffix = "x86" if arch == "x86_64" else "arm64"
    name = "m110a-study-" + ("ref-" if provider else "") + suffix
    out = ROOT / "build" / arch
    build = json.loads((out / "build.json").read_bytes())
    require(build["arch"] == arch, "build identity")
    files = base_files(rows)
    for binary in sorted(BINS):
        blob = (out / "bin" / binary).read_bytes()
        require(sha(blob) == build["binaries"][binary], "unexpected binary " + binary)
        check_executable(blob, arch)
        files["bin/" + binary] = blob
    lock = dict(
        pin=PINS["modem"]["commit"],
        observer=PINS["modem"]["observer"],
        experiment=PINS["modem"]["experiment"],
        arch=arch,
        lane=lane,
        tools=build["tools"],
        flags=build["flags"],
        numpy=PINS["numpy"][arch],
    )
    if provider:
        lock["provider"] = add_ref(files, provider, arch)
    tasks = [r for r in rows if observations(r, lane)]
    if frozen:
        index = json.loads((frozen / "index.json").read_bytes())
        require(
            index["ledger"] == sha(files["plan.jsonl"])
            and re.fullmatch("[a-z0-9-]{1,32}", index["label"]),
            "fixed ledger",
        )
        name += "-" + index["label"]
        lock["frozen"] = index["inputs"]
        tasks = [r for r in tasks if r["id"] == KAT or r["id"] in lock["frozen"]]
        require(1 < len(tasks) == 1 + len(lock["frozen"]), "fixed task set")
        for key, info in lock["frozen"].items():
            wav = (frozen / (key + ".wav")).read_bytes()
            require(sha(wav) == info["wav"], "fixed audio")
            files["frozen/" + key + ".wav"] = wav
    lock["files"] = {key: sha(val) for key, val in files.items()}
    wheel(files, arch)
    # The controller checks the complete ZIP. The worker also checks all native
    # shared libraries and bundled Python sources before importing NumPy.
    lock["runtime"] = {k: sha(b) for k, b in files.items() if k.startswith("pylib/")}
    files["lock.json"] = encode(lock)
    binaries = {k: v for k, v in lock["files"].items() if k.startswith("bin/")}
    dest.mkdir(exist_ok=True, parents=True)
    zip_path = dest / (name + ".zip")
    require(sum(map(len, files.values())) <= 512 << 20, "bundle exceeds intake limit")
    with zipfile.ZipFile(zip_path, "w") as z:
        for key, data in sorted(files.items()):
            require(
                len(key) <= 160
                and re.fullmatch(r"[a-zA-Z0-9_][-a-zA-Z0-9_./+]*", key)
                and ".." not in key.split("/"),
                "member path " + key,
            )
            entry = zipfile.ZipInfo(key, (1980, 1, 1, 0, 0, 0))
            entry.create_system = 3
            runnable = key in binaries or ".so." in key or key.endswith(".so")
            entry.external_attr = (0o100755 if runnable else 0o100644) << 16
            z.writestr(entry, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=6)
    digest = sha(zip_path.read_bytes())
    print(name, len(tasks), "tasks,", len(binaries), "executables,", digest, flush=True)
    return name, manifest(name, arch, digest, binaries, tasks, bool(provider), bool(frozen))


def manifest(name, arch, digest, binaries, rows, private, fixed):
    x86 = arch == "x86_64"
    build = (
        'Build the toolchain stage in m110a-study/Dockerfile, then python3 -I "$STUDY/package.py" /out'
    )
    if private:
        build += " --provider PROVIDER (licensed input, see reference build instructions)"
    build += " using experiment " + PINS["modem"]["experiment"]
    if fixed:
        build += " --frozen FROZEN"
    # #30 measured 558 and 1,049 s on heavy public x86 tasks.
    # The separate reference declarations retain their existing pins pending private review.
    estimate = (240 if x86 else 420) if private else (900 if x86 else 1000)
    before = dict(
        schema_version=2,
        project="mars-suite",
        job_name=name,
        source=dict(
            repository="https://github.com/" + PINS["modem"]["repo"],
            git_commit=PINS["modem"]["commit"],
            working_directory=".",
        ),
        bundle=dict(sha256=digest),
        build=dict(architecture=arch, command=build, binaries=binaries),
        target=dict(
            architecture=arch,
            os="Ubuntu 24.04 LTS x86_64" if x86 else "Raspberry Pi OS Lite 64-bit Trixie",
            dependencies=[
                "CPython " + ("3.12" if x86 else "3.13"),
                "bundled NumPy 2.2.6 and static native tools",
                "local DTE over loopback only for ML",
            ],
        ),
    )
    if x86 or not private:
        before["network"] = "loopback"
        before["build"]["static_only"] = True
    args = ["/usr/bin/python3", "-I"]
    tokens = ["{task_id}", "{seed}", "{attempt_dir}"]
    after = dict(
        commands=dict(probe=dict(argv=args + ["worker.py", *tokens, "{work_dir}"], exit_codes=[0])),
        smoke=dict(task=SMOKE, boards=1, expect_exit=0),
        verifier=dict(
            argv=args + ["verify.py", *tokens, "{exit}"],
            accept_exit=[0],
            timeout_seconds=60,
            memory_mib=256,
        ),
        resources=dict(
            cpus=1,
            peak_ram_mib=1024 if x86 else 576,
            scratch_mib=320,
            timeout_seconds=3600,
            output_mib=8,
            min_available_mib=704,
            expected_seconds=estimate,
        ),
        outputs=[
            "input.json (recipe, hashes and runtime)",
            "observations.jsonl (delivery, timing and scores)",
            "receipt.sha256 (input.json concatenated with observations.jsonl)",
        ],
        constraints=dict(offline=True, physical_rf=False, privileged_access=False),
    )
    tasks = "".join(f"  - {{id: {r['id']}, group: probe, seed: {r['seed']}}}\n" for r in rows)
    return (
        yaml.safe_dump(before, sort_keys=False)
        + "tasks:\n"
        + tasks
        + yaml.safe_dump(after, sort_keys=False)
    ).encode()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("output", type=Path)
    p.add_argument("--provider", type=Path)
    p.add_argument("--frozen", type=Path)
    p.add_argument(
        "--generate", action="store_true", help="emit review candidates outside the checkout"
    )
    a = p.parse_args()
    require(not a.output.resolve().is_relative_to(HERE.parents[2]), "use a non-repository destination")
    if a.provider:
        os.umask(0o077)
    rows = ledger(ARCHIVE)
    for arch in ("arm64", "x86_64"):
        name, spec = assemble(rows, arch, a.output, a.provider, a.frozen)
        target = a.output / name / "job.yaml"
        target.parent.mkdir(exist_ok=True)
        target.write_bytes(spec)
        if not (a.generate or a.frozen):
            require(
                spec == (HERE.parent / name / "job.yaml").read_bytes(),
                "manifest or bundle pin differs for " + name,
            )


if __name__ == "__main__":
    main()

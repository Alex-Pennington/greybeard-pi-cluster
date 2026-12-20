"""Reviewed dispatcher for #5. The issue supplies no commands, targets or paths."""
from collections import Counter
import contextlib
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile
import time
import zipfile

from inventory import POOL, ROOT, atomic
from power_window import power_ok

HERE = Path(__file__).resolve().parent
WORKLOAD = "mars-suite/kg7hf-110a-matrix"
PACKAGE = ROOT / "workloads" / WORKLOAD
PIN = "de0fa373af0550082f7e31a969fac7a8bbe3c3d5"
SMOKE = "B-75S-awgn--6-70003.kg7hf.signal_lab"
REVIEWED = {
    "packet.py": "0fa170bb074242cb6c5d8f2f7bde9acb21ac98eb74dc040ce6501b672c53f0ec",
    "reference.csv": "c883118ed591bdd908965de1a2c9b8b650f7f2a2c7feaa424445693f526aa9bf",
    "job.yaml": "5358731f2ca683dc598a096f3abe28be27708a73399e17769b9212f61a43a760",
    "build.py": "97ef2b304c84e8840140619f3604d29256545d69a7c47a408cd6f880b1bcfc42",
}
BINARIES = {
    "m110_app_decode": "49510afa6eeea769c6552dc033c48a6d4b7e21af5fa07a0b3c5a89b1354bbd37",
    "stream_vs_whole": "b9ee3de8df376b7ca0c501485331bd8f5b4f966d10e0f183636b3bec0870868e",
}
BUNDLE_SHA = "52e1fc3940cb05d8dc6d6ae08b89c8ebf7d5ceab3f8d43f26d3030b84828a8d9"
MIB = 1 << 20


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def digest(file):
    return hashlib.sha256(file.read_bytes()).hexdigest()


def packet():
    for file, sha in REVIEWED.items():
        require(digest(PACKAGE / file) == sha, "Unreviewed replay package")
    spec = importlib.util.spec_from_file_location("kg7hf_packet", PACKAGE / "packet.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    require(set(module.TOOLS.values()) == set(BINARIES), "Unexpected tools")
    return module


def stage(archive, build):
    """Produce an immutable bundle from the pinned ZIP and two reviewed ARM64 ELFs."""
    pkg = packet()
    target = POOL / "workloads" / WORKLOAD
    target.mkdir(parents=True, mode=0o700, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target) as tmp:
        work = Path(tmp)
        pkg.stage(archive, work / "stage")
        inputs = work / "stage/110a-matrix-extension"
        files = {"packet.py": PACKAGE / "packet.py", "reference.csv": PACKAGE / "reference.csv",
                 "inputs/data/cases.csv": inputs / "data/cases.csv",
                 "build/build.json": build / "build.json"}
        for row in pkg.references(inputs):
            for name in ("rx.wav", "payload.bin"):
                path = Path("samples") / row["replay_id"] / name
                files["inputs/" + str(path)] = inputs / path
            require(all("--profile" not in args for args in pkg.commands(row["mode"]).values()),
                    "Profiling is unavailable for this ARM64 build")
        info = json.loads(files["build/build.json"].read_bytes())
        require(info["sources"] == pkg.PINS and info["versions"]["target"] == "aarch64-linux-gnu",
                "Wrong source pins or target")
        for name, sha in BINARIES.items():
            binary = build / "bin" / name
            require(digest(binary) == info["sha256"][name] == sha, "Unreviewed receiver")
            files["build/bin/" + name] = binary
        bundle = work / "bundle.zip"
        with zipfile.ZipFile(bundle, "x") as z:
            for name, file in sorted(files.items()):
                z.writestr(zipfile.ZipInfo(name), file.read_bytes(), compress_type=zipfile.ZIP_DEFLATED)
        sha = digest(bundle)
        require(sha == BUNDLE_SHA and bundle.stat().st_size < 16 * MIB, "Unexpected issue 5 bundle")
        dest = target / (sha + ".zip")
        if not dest.exists():
            os.link(bundle, dest)
        require(digest(dest) == sha, "Conflicting bundle")
        atomic(target / "current", sha)
        return sha


def artifact():
    root = POOL / "workloads" / WORKLOAD
    sha = (root / "current").read_text()
    require(sha == BUNDLE_SHA, "Invalid artifact identity")
    bundle = root / (sha + ".zip")
    require(digest(bundle) == sha, "Modified replay bundle")
    return sha, bundle


def fingerprint(policy):
    packet()
    sha, _ = artifact()
    h = hashlib.sha256((policy + sha + PIN).encode())
    for name in ("kg7hf.py", "kg7hf.yml", "kg7hf_worker.py", "manage.py", "spool.py",
                 "verify.yml", "worker_health.py", "campaign.py"):
        h.update(hashlib.sha256((HERE / name).read_bytes()).digest())
    return h.hexdigest()


def assignments(names, cases):
    require(len(names) == len(set(names)) and len(names) >= 8 and len(cases) == len(set(cases)) == 8,
            "Need distinct workers and eight distinct cases")
    return {name: cases[i % 8] for i, name in enumerate(sorted(names))}


def check_metrics(row, name, case, facts):
    require(all(row[key] == val for key, val in dict(name=name, case=case, sha=BUNDLE_SHA,
                arch="aarch64", boot=facts["boot"], kernel=facts["kernel"], python=facts["python"]).items()),
            "Worker or assignment changed")
    require("error" not in row and type(row["exit"]) is int and row["exit"] in (0, 1)
            and len(row["affinity"]) == 1 and row["affinity"][0] in range(4)
            and 0 < row["rss_kib"] < 512 * 1024 and 0 < row["child_hwm_kib"] < 512 * 1024
            and row["rss_samples"] > 0 and 0 < row["seconds"] < 1200
            and 0 < row["cpu_seconds"] <= row["seconds"] + 1
            and 0 < row["output_bytes"] < 16 * MIB
            and 0 < row["staged_bytes"] < row["scratch_bytes"] < 64 * MIB
            and len(row["samples"]) >= 2, "Missing measurements or budget exceeded")
    for point in row["samples"]:
        require(power_ok(point) and 0 < point["temp"] < 75000
                and point["swap"] == 0 and point["available"] > 131072, "Bad operating sample")


def unpack(receipt, dest, case):
    # The controller never extracts worker-selected paths, even for a pinned host.
    names = {"metrics.json", "runner.log", "out/report.json"}
    for file in ("rx.wav", "payload.bin", "decoded.whole.bin", "decoded.stream.bin",
                 "paul.json", "paul.out", "paul.err", "alex.json", "alex.out", "alex.err"):
        names.add("out/" + case + "/" + file)
    require(receipt.stat().st_size <= 16 * MIB, "Oversize receipt")
    with zipfile.ZipFile(receipt) as z:
        require(len(z.namelist()) == len(names) and set(z.namelist()) == names
                and all(f.compress_type == zipfile.ZIP_STORED for f in z.infolist())
                and sum(f.file_size for f in z.infolist()) < 16 * MIB, "Receipt file set")
        dest.mkdir()
        for name in names:
            path = dest / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(z.read(name))
    return json.loads((dest / "metrics.json").read_bytes())


def verify(pkg, source, phase, name, case, facts):
    dest = phase / name
    row = unpack(phase / (name + ".zip"), dest, case)
    check_metrics(row, name, case, facts)
    out = dest / "out"
    require(sum(f.stat().st_size for f in out.rglob("*") if f.is_file()) == row["output_bytes"],
            "Incorrect output size")
    with contextlib.redirect_stdout(io.StringIO()):
        verdict = pkg.replay(source / "inputs", source / "build", out, verify=True, case=case)
    require(verdict == row["exit"], "Attempt verdict changed")
    records = json.loads((out / "report.json").read_bytes())["records"]
    require(len(records) == 2 and all(item["case"] == case for item in records), "Unpaired result")
    # Compare actual decoded bytes as well as the complete reference fields and exits.
    decoded = pkg.fields((out / case / "paul.out").read_text(), "payload_hex",
                         records[0]["stats"]["acquired"]).get("payload_hex", "")
    signature = dict(results=[{k: rec[k] for k in ("stats", "details", "exit", "differences")}
                              for rec in records], kg7hf=hashlib.sha256(bytes.fromhex(decoded)).hexdigest(),
                     whole=digest(out / case / "decoded.whole.bin"),
                     stream=digest(out / case / "decoded.stream.bin"))
    return row, records, signature


def measurements(rows):
    points = [point for row in rows for point in row["samples"]]
    return dict(boards=len(rows), peaks=dict(
        temperature_c=max(p["temp"] for p in points) / 1000,
        swap_kib=max(p["swap"] for p in points),
        scratch_bytes=max(r["scratch_bytes"] for r in rows),
        output_bytes=max(r["output_bytes"] for r in rows),
        group_rss_kib=max(r["rss_kib"] for r in rows),
        child_hwm_kib=max(r["child_hwm_kib"] for r in rows)),
        minimum_available_kib=min(p["available"] for p in points),
        historical_workers=sum(any(p["flags"] != "throttled=0x0" for p in r["samples"]) for r in rows),
        seconds={key: dict(min=min(values), median=statistics.median(values), max=max(values),
                           sum=sum(values)) for key in ("seconds", "cpu_seconds")
                 for values in [[r[key] for r in rows]]})


def phase(root, label, jobs, state, audit, bundle, pkg, signatures):
    from campaign import compare
    from manage import play
    folder = root / label
    folder.mkdir()
    names = sorted(jobs)
    start = time.monotonic()
    before, qualified = audit(names)
    require(names == qualified, "Preflight rejected")
    tasks = {}
    for name in names:
        facts = json.loads((before / (name + ".json")).read_bytes())
        require(all(facts[k] == state[name][1][k] for k in
                    ("boot", "card", "machine", "serial", "kernel", "python")), "Identity changed")
        tasks[name] = dict(case=jobs[name], boot=facts["boot"])
    plan = folder / "plan"
    atomic(plan, json.dumps(dict(replay_bundle=str(bundle), replay_sha=BUNDLE_SHA, assignments=tasks)))
    atomic(folder / "before", str(before))
    ok = play("kg7hf", names, folder, ("-e", "@" + str(plan)))
    after, healthy = audit(names)
    atomic(folder / "after", str(after))
    delta = compare(before, after, names)
    require(healthy == names and sorted(ok) == names, "Incomplete or unhealthy replay")
    rows, accepted, copies = [], {}, Counter()
    for name in names:
        case = jobs[name]
        row, records, signature = verify(pkg, root / "source", folder, name, case, state[name][1])
        require(signatures.setdefault(case, signature) == signature, "Conflicting decoded repeats")
        rows.append(row)
        copies[case] += 1
        accepted.setdefault(case, (name, records))
    results = dict(resources=measurements(rows), copies=dict(copies), network_delta=delta,
                   total_seconds=time.monotonic() - start,
                   play_seconds=float((folder / "finish").read_text()) - float((folder / "start").read_text()))
    atomic(folder / "verified", json.dumps(results))
    return results, accepted


def totals(accepted):
    pairs = [records for name, records in accepted.values()]
    return dict(kg7hf=sum(pair[0]["stats"]["exact"] for pair in pairs),
                greybeard_whole=sum(pair[1]["stats"]["whole_exact"] for pair in pairs),
                greybeard_stream=sum(pair[1]["stats"]["stream_exact"] for pair in pairs))


def validate(summary):
    count = summary["scheduled_workers"]
    copies = summary["copies"]
    cases = [row["replay_id"] for row in reference_rows()]
    require(summary["workload"] == WORKLOAD and summary["package"] == PIN
            and summary["bundle_sha256"] == BUNDLE_SHA and summary["accepted"] == len(cases) == 8
            and summary["records"] == 16 and summary["missing"] == 0
            and summary["verified_records"] == 2 * count and 0 <= summary["different_records"] <= 16
            and count == summary["resources"]["boards"] and count >= 8
            and set(copies) == set(cases) and sum(copies.values()) == count
            and all(type(n) is int and n > 0 for n in copies.values())
            and max(copies.values()) - min(copies.values()) <= 1
            and len(summary["qualification"]) == 2
            and all(p["copies"] == {SMOKE: 1} for p in summary["qualification"]),
            "Insufficient paired acceptance evidence")


def reference_rows():
    import csv
    with (PACKAGE / "reference.csv").open() as source:
        return list(csv.DictReader(source))


def submit(state, audit, folder_name):
    pkg = packet()
    _, bundle = artifact()
    require(Path(folder_name).name == folder_name and folder_name not in ("", ".", ".."),
            "Invalid request path")
    root = POOL / "jobs" / folder_name
    root.mkdir(mode=0o700, parents=True)
    names = sorted(k for k, (s, _) in state.items() if s == "ready")
    require(len(names) >= 8 and len(names) == len(state), "Need the full ready inventory")
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    atomic(root / "context", json.dumps(dict(started=time.time(), revision=revision,
           controller="Ansible", package=PIN, bundle_sha256=BUNDLE_SHA, binaries=BINARIES)))
    atomic(POOL / "latest-replay", str(root))
    start = time.monotonic()
    os.link(bundle, root / "bundle.zip")
    # This exact, reviewed bundle is also the source for controller verification.
    require(digest(root / "bundle.zip") == BUNDLE_SHA, "Bundle changed")
    with zipfile.ZipFile(root / "bundle.zip") as z:
        z.extractall(root / "source")
    cases = [r["replay_id"] for r in pkg.references(root / "source/inputs")]
    signatures, pilots = {}, []
    for i, name in enumerate(names[:2]):
        report, _ = phase(root, f"qualification-{i+1}", {name: SMOKE}, state, audit,
                          bundle, pkg, signatures)
        pilots.append(report)
    runs, accepted = phase(root, "fleet", assignments(names, cases), state, audit,
                           bundle, pkg, signatures)
    require(set(accepted) == set(cases), "Incomplete matrix")
    winners = root / "accepted"
    winners.mkdir()
    for case, (name, records) in accepted.items():
        os.link(root / "fleet" / (name + ".zip"), winners / (case + ".zip"))
    different = sum(bool(rec["differences"]) for _, pair in accepted.values() for rec in pair)
    final = dict(workload=WORKLOAD, package=PIN, bundle_sha256=BUNDLE_SHA, qualification=pilots,
                 scheduled_workers=len(names), accepted=len(accepted), records=2 * len(accepted),
                 missing=len(cases) - len(accepted), verified_records=2 * len(names),
                 different_records=different, exact=totals(accepted), **runs,
                 request_seconds=time.monotonic() - start)
    validate(final)
    atomic(root / "summary", json.dumps(final, sort_keys=True, allow_nan=False))
    return final


if __name__ == "__main__":
    os.umask(0o077)
    if len(sys.argv) != 4 or sys.argv[1] != "stage":
        sys.exit("usage: kg7hf.py stage MATRIX.zip BUILD")
    print(stage(Path(sys.argv[2]), Path(sys.argv[3])))

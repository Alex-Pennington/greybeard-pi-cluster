"""Controller transport and evidence for the submitted KG7HF matrix, issue 6."""
import collections
import csv
import functools
import hashlib
import io
import json
import math
import os
from pathlib import Path
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
import zipfile

from inventory import POOL, ROOT, atomic
from power_window import power_ok
import kg7hf

HERE = Path(__file__).resolve().parent
WORKLOAD = "mars-suite/kg7hf-110a-matrix-full"
STORE = POOL / "workloads" / WORKLOAD
WHEEL = "numpy-2.2.6-cp313-cp313-manylinux_2_17_aarch64.manylinux2014_aarch64.whl"
ARCHIVE = "28e6700e1703f8ec82040e75abbbaf1edbedbf6d4470a26dd4ae0a27086a679f"
REFERENCE = "d98ceb94ee681c6c2ad145146eff33e09b1a708b59bb4d5f3436a03471641198"
BUNDLE = "b7e8c619168498a8060781cfbfd6d2c5008cca662c305e75ba8dff1a9742cdae"
BINS = {
    **kg7hf.BINARIES,
    "hfchansim": "24e64c4e41fc16b03fd726e4468f2cd7a57119206d074b28a27ea2f1a3ad5af5",
    "m110_tx_to_pcm": "44ef3acb35cbf8742c722ee0f6f01de200a15c92f8df7d0d36fbea227a71fff4",
    "modem_tx_wav": "75c3d380af44754be6b293ae43906a279e63fc60d5260a415401a5d9f38f1fb8",
    "pathsim_chain": "6fca1cb6a5f4899b55c23a12e19c64c6c17d0a6560e9f965aff4f4ff826f6a9c",
    "signal_lab_render": "41490d04b67bf7b135f92aebe1421841e80748c013f8c1bfcf363b33c280f852",
}
PINS = {
    "matrix.py": "c4278156921e0853006595e502fdfed9d180f7c957fa3768e4a87c4530cac0b6",
    "numpy.whl": "f92729c95468a2f4f15e9bb94c432a9229d0d50de67304399627a943201baa2f",
    "run/base-cases.csv": "5fe6a9c1e15c69831b5f1c520d54c400b58728f0360fbd1823bc793eee69039e",
    "run/rules.json": "b22989a55681cf41ad1bb2b394673b18d1b8d4cd19b881cae056c9b1adc9f9b0",
    **{"bin/" + name: sha for name, sha in BINS.items()},
}
ARMS = tuple(tx + "." + sim for tx in ("kg7hf", "greybeard")
             for sim in ("pathsim", "signal_lab", "hfchansim"))
OUTCOMES = ("paul_exact", "alex_whole_exact", "alex_stream_exact")
CORE = "base stratum label mode rate interleave condition delay_ms spread_hz target_snr_db seed tx sim"
MIB = 1 << 20
require = kg7hf.require
digest = kg7hf.digest


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def references(path):
    require(digest(path) == REFERENCE, "Historical table mismatch")
    with path.open() as source:
        rows = list(csv.DictReader(source))
    index = {r["replay_id"]: r for r in rows}
    bases = {r["base"] for r in rows}
    require(len(bases) == 792 and len(rows) == len(index) == 4752
            and all(re.fullmatch(r"[A-Za-z0-9.+-]+", b) for b in bases)
            and set(index) == {b + "." + a for b in bases for a in ARMS}
            and len({r["render_sha256"] for r in rows}) == 4752, "Incomplete reference")
    return index


def stage(archive, work):
    """Accept only the supplied design, reviewed ARM64 builds and exact wheel."""
    require(digest(archive) == ARCHIVE, "Matrix ZIP mismatch")
    with zipfile.ZipFile(archive) as z:
        prefix = "110a-matrix-extension/"
        script = z.read(prefix + "reproduce/matrix.py")
        baseline = z.read(prefix + "data/cases.csv")
        require(z.read(prefix + "reproduce/rules.json").replace(b"\r\n", b"\n")
                == (work / "design/rules.json").read_bytes(), "Rule drift")
    files = {"matrix.py": script, "numpy.whl": (work / "wheels" / WHEEL).read_bytes()}
    for name in ("base-cases.csv", "rules.json", "rules.sha256"):
        files["run/" + name] = (work / "design" / name).read_bytes()
    require(files["run/rules.sha256"].decode().strip() == PINS["run/rules.json"], "Rule pin")
    for name in BINS:
        files["bin/" + name] = (work / "build/bin" / name).read_bytes()
    require(all(sha(files[k]) == v for k, v in PINS.items()), "Unreviewed package")
    STORE.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=STORE) as tmp:
        folder = Path(tmp)
        table = folder / "cases.csv"
        table.write_bytes(baseline)
        for key in {r["payload_sha256"] for r in references(table).values()}:
            raw = (work / "design/payloads" / (key + ".bin")).read_bytes()
            require(sha(raw) == key, "Payload mismatch")
            files["run/payloads/" + key + ".bin"] = raw
        bundle = folder / "matrix.zip"
        with zipfile.ZipFile(bundle, "x") as z:
            for name, data in sorted(files.items()):
                z.writestr(zipfile.ZipInfo(name), data, compress_type=zipfile.ZIP_DEFLATED)
        release = digest(bundle)
        require(release == BUNDLE, "Unreviewed transport digest " + release)
        for source in (table, bundle):
            dest = STORE / source.name
            if not dest.exists():
                os.link(source, dest)
            require(digest(dest) == digest(source), "Stored artifact changed")
    return release


def fingerprint(policy):
    require(digest(STORE / "matrix.zip") == BUNDLE and digest(STORE / "cases.csv") == REFERENCE,
            "Staged matrix changed")
    h = hashlib.sha256((policy + BUNDLE + REFERENCE).encode())
    for filename in ("matrix_job.py", "matrix_worker.py", "matrix.yml", "manage.py",
                     "spool.py", "power_window.py", "kg7hf.py", "verify.yml", "worker_health.py"):
        h.update(hashlib.sha256((HERE / filename).read_bytes()).digest())
    return h.hexdigest()


def log_receivers(log, row, payload):
    """Recount both receiver records from the unmodified harness's raw log."""
    commands = re.findall(r"^\$ (\w+) .*?\nexit (\d+) seconds ([\d.]+)", log, re.M)
    channel = {"signal_lab": "signal_lab_render", "pathsim": "pathsim_chain",
               "hfchansim": "hfchansim"}[row["sim"]]
    require([name for name, _, _ in commands] == [channel, "m110_app_decode", "stream_vs_whole"]
            and commands[0][1] == "0" and "--profile" not in log, "Tool identities")
    summaries = re.findall(r"^\s*summary decoded_bursts=(\d+) exact_payloads=(\d+) ", log, re.M)
    require(len(summaries) == 1, "KG7HF summary")
    acquired, exact = map(int, summaries[0])
    verdicts = re.findall(r"^\s*exact_payload=(yes|no)\b", log, re.M)
    eom = re.findall(r"^\s*eom=(found|not-found)\b", log, re.M)
    hexes = re.findall(r"^\s*payload_hex=([0-9a-f]*)\s*$", log, re.M)
    data = bytes.fromhex(hexes[0]) if hexes else b""
    require(acquired in (0, 1) and len(verdicts) == len(eom) == acquired
            and len(hexes) <= acquired and exact == int(verdicts == ["yes"])
            and int(commands[1][1]) == 1 - exact and data.hex() == row["paul_hex"]
            and (not exact or data == payload), "KG7HF payload or exit")
    values = dict(paul_acquired=acquired, paul_exact=exact, paul_bytes_exact=int(data == payload),
                  paul_eom=int(eom == ["found"]), paul_bytes=len(data))
    lines = [s.split() for s in log.splitlines() if s.strip().startswith("file=rx.wav ")]
    require(len(lines) == 1, "Greybeard summary")
    pairs = [word.split("=", 1) for word in lines[0] if "=" in word]
    fields = dict(pairs)
    require(len(fields) == len(pairs) and fields["same"] in ("0", "1")
            and int(commands[2][1]) == 1 - int(fields["same"]), "Greybeard exit")
    for k in ("whole_exact", "stream_exact", "whole_ok", "stream_ok", "same", "whole_eom",
              "stream_eom", "whole_bytes", "stream_bytes", "mode", "whole_q"):
        values["alex_" + k] = fields[k]
    for mode in ("whole", "stream"):
        require(fields[mode + "_exact"] in ("0", "1")
                and (fields[mode + "_exact"] == "0" or
                     (int(fields[mode + "_bytes"]) == len(payload)
                      and fields[mode + "_hash"] == receiver_hash(payload))), "Exact delivery")
    require(all(str(row[key]) == str(value) for key, value in values.items()), "Receiver log drift")


@functools.lru_cache(maxsize=32)
def receiver_hash(data):
    # Same byte fingerprint as the submitter-approved fixed-file verifier.
    return kg7hf.packet().receiver_hash(data)


def check_zip(z):
    files = z.infolist()
    require(1 <= len(files) <= 80 and len(set(z.namelist())) == len(files)
            and sum(i.file_size for i in files) < 64 * MIB
            and all(i.file_size < 8 * MIB and not i.is_dir() and not Path(i.filename).is_absolute()
                    and ".." not in Path(i.filename).parts for i in files), "Unbounded evidence")


def metrics(row, spec):
    require(not row.get("failure") and row["bundle"] == BUNDLE and row["arch"] == "aarch64"
            and all(row[k] == v for k, v in spec.items()) and row["exit"] == 0,
            "Wrong boot, assignment or runtime")
    require(len(row["affinity"]) == 1 and row["affinity"][0] in range(4)
            and 0 < row["rss_kib"] < 512 * 1024 and 0 < row["wall"] < 900
            and 0 < row["cpu_seconds"] <= row["wall"] + 1 and row["polls"] > 0
            and len(row["samples"]) >= 2, "Resource or time limit")
    for s in row["samples"]:
        require(power_ok(s) and 0 < s["temp"] < 75000 and s["available"] > 131072
                and s["carrier"] == 1 and s["swap"] == 0, "Operating limits")
    require(all(row["before"][k] <= row["after"][k] for k in
                ("rx_errors", "tx_errors", "tx_dropped", "rx_dropped", "collisions")), "Link reset")


def verify(path, spec, refs):
    require(path.stat().st_size < 64 * MIB, "Oversize evidence")
    with zipfile.ZipFile(path) as z:
        check_zip(z)
        info = json.loads(z.read("metrics.json"))
        metrics(info, spec)
        require(b"MATRIX-DONE" in z.read("runner.log"), "Runner incomplete")
        rows = [json.loads(s) for s in z.read("run/records.jsonl").splitlines()]
        ids = {spec["base"] + "." + arm for arm in ARMS}
        require(len(rows) == 6 and {r["replay_id"] for r in rows} == ids, "Missing or duplicate arm")
        for r in rows:
            key = r["replay_id"]
            ref = refs[key]
            require(all(str(r[k] if r[k] is not None else "") == ref[k] for k in CORE.split())
                    and all(r.get(k) == "ok" for k in ("render_status", "paul_status", "alex_status"))
                    and "runner_error" not in r and r["payload_sha256"] == ref["payload_sha256"],
                    "Invalid record")
            dest = "run/cases/" + key + "/"
            payload = z.read(dest + "payload.bin")
            wav = z.read(dest + "rx.wav")
            require(sha(payload) == ref["payload_sha256"] and sha(wav) == r["render_sha256"]
                    and len(wav) == r["total_frames"] * 2 + 44 and wav[:4] == b"RIFF", "Input evidence")
            clean = r["tx"] + "-" + r["mode"] + "-" + r["payload_sha256"][:16]
            prefix = "run/clean/" + clean + "/"
            meta = json.loads(z.read(prefix + "clean.json"))
            require(clean == r["clean_key"] == meta["key"]
                    and all(meta[k] == r[k] for k in ("tx", "mode", "clean16_sha256",
                                                      "payload_sha256", "active_frames", "total_frames"))
                    and sha(z.read(prefix + "clean16.wav")) == r["clean16_sha256"]
                    and z.read(prefix + "payload.bin") == payload
                    and b"\nexit 0 seconds " in z.read(prefix + "tools.log"), "Transmitter evidence")
            log_receivers(z.read(dest + "tools.log").decode(), r, payload)
            require(all(k in r for k in ref), "Missing reference field")
    return info, rows


def aggregate(records):
    return {k: sum(int(r[k]) for r in records) for k in OUTCOMES}


def differences(row, ref):
    changes = {}
    for k in ref:
        observed = "" if row[k] is None else str(row[k])
        # Compare the submitted table at its published precision, including whole_q.
        if ref[k] != observed:
            changes[k] = [ref[k], observed]
    return changes


def summarize(root, refs, receipts, records, extra):
    require(len(records) == 4752 and {r["replay_id"] for r in records} == set(refs)
            and len(receipts) == 792, "Unreconciled matrix")
    changes = collections.Counter()
    delivery = collections.Counter()
    groups = collections.defaultdict(list)
    comparisons = []
    for r in sorted(records, key=lambda a: a["replay_id"]):
        key = r["replay_id"]
        diff = differences(r, refs[key])
        changes.update(diff.keys())
        same = "render_sha256" not in diff
        delivery["identical" if same else "different"] += 1
        if any(k in diff for k in OUTCOMES):
            delivery["changed_same" if same else "changed_other"] += 1
        if any(k.startswith(("paul_", "alex_")) for k in diff):
            delivery["receiver_delta_same" if same else "receiver_delta_other"] += 1
        group = (r["stratum"], r["condition"], r["tx"], r["sim"])
        groups[group].append(r)
        comparisons.append(dict(replay_id=key, differences=diff))
    totals = []
    for group, rows in sorted(groups.items()):
        totals.append(dict(group=group, count=len(rows), observed=aggregate(rows),
                           historical=aggregate([refs[r["replay_id"]] for r in rows])))
    for name, entries in (("records.jsonl", records), ("differences.jsonl", comparisons)):
        atomic(root / name, "".join(json.dumps(r, sort_keys=True) + "\n" for r in entries))
    samples = [p for r in receipts for p in r["samples"]]
    return dict(workload=WORKLOAD, bundle=BUNDLE, reference=REFERENCE, accepted=4752,
                bases=len(receipts), records=9504, missing=0, invalid=0,
                scheduled_workers=len({r["name"] for r in receipts}), exact=aggregate(records),
                historical=aggregate(list(refs.values())), changed_fields=dict(changes),
                delivery=dict(delivery), groups=totals,
                different_ids=sum(bool(c["differences"]) for c in comparisons),
                workers_with_history=len({r["name"] for r in receipts
                                          if any(s["flags"] != "throttled=0x0" for s in r["samples"])}),
                peak_c=max(p["temp"] for p in samples) / 1000, sample_count=len(samples),
                min_available_kib=min(p["available"] for p in samples),
                peak_rss_kib=max(r["rss_kib"] for r in receipts),
                peak_scratch_bytes=max(r["scratch_bytes"] for r in receipts),
                cpu_seconds=sum(r["cpu_seconds"] for r in receipts),
                worker_seconds=sum(r["wall"] for r in receipts),
                median_seconds=statistics.median(r["seconds"] for r in records),
                slowest_seconds=max(r["seconds"] for r in records), **extra)


def validate(summary):
    require(summary["workload"] == WORKLOAD and summary["bundle"] == BUNDLE
            and summary["reference"] == REFERENCE and summary["accepted"] == 4752
            and summary["bases"] == 792 and summary["records"] == 9504
            and summary["invalid"] == summary["missing"] == 0 and summary["scheduled_workers"] >= 2
            and sum(group["count"] for group in summary["groups"]) == 4752
            and len({tuple(g["group"]) for g in summary["groups"]}) == 18
            and all(sum(g["observed"][k] for g in summary["groups"]) == summary["exact"][k]
                    for k in OUTCOMES), "Insufficient matrix evidence")


def ordering(refs):
    # Keep similar durations in the same wave. Start with the submitted example.
    frames = collections.Counter()
    for r in refs.values():
        frames[r["base"]] += int(r["total_frames"])
    first = ["B-2400S-poor-+16-70000", "A-75L-60000"]
    return first + [b for b in sorted(frames, key=lambda b: (-frames[b], b)) if b not in first]


def wave_plan(pending, names, previous, sequence):
    limit = (1, 4, 16)[sequence] if sequence < 3 else 80
    free = sorted(names)
    placements = {}
    for base in pending[:limit]:
        if not free:
            break
        name = min(free, key=lambda n: (n in previous.get(base, set()), n))
        placements[name] = base
        free.remove(name)
    return placements


def read(path):
    return json.loads(path.read_bytes())


def inputs(name, base, facts):
    return dict(name=name, boot=facts["boot"], base=base, python=facts["python"],
                kernel=facts["kernel"], model=facts["model"])


def options(root, assignments, cleanup=False):
    token = sha(str(root).encode())[:32]
    return dict(ticket=token, assignments=assignments, artifact=BUNDLE, bundle=str(STORE / "matrix.zip"),
                action="cleanup" if cleanup else "reserve")


def cleanup(root, names, play):
    if names:
        folder = Path(tempfile.mkdtemp(prefix="cleanup-", dir=root))
        assignments = {n: dict(boot="-", base="-") for n in names}
        atomic(folder / "plan", json.dumps(options(root, assignments, True)))
        ok = play("matrix", sorted(names), folder, ("-e", "@" + str(folder / "plan")))
        return len(names - set(ok))
    return 0


def reconcile_wave(root, folder, refs):
    assignments = read(folder / "plan")["assignments"]
    result = {"accepted": [], "failed": {}, "peaks": {}, "wall": []}
    for name, spec in assignments.items():
        base = spec["base"]
        file = folder / (name + ".zip")
        try:
            info, _ = verify(file, spec, refs)
        except (ValueError, OSError, RuntimeError, zipfile.BadZipFile, KeyError, TypeError, IndexError) as exc:
            result["failed"][name] = [type(exc).__name__, str(exc)[:140]]
            continue
        dest = root / "accepted" / (base + ".zip")
        if not dest.exists():
            os.link(file, dest)
        require(os.path.samefile(file, dest), "Conflicting accepted base")
        result["accepted"].append(base)
        result["wall"].append(info["wall"])
        for k, v in (("rss_kib", info["rss_kib"]), ("scratch_bytes", info["scratch_bytes"]),
                     ("temperature_c", max(p["temp"] for p in info["samples"]) / 1000)):
            result["peaks"][k] = max(v, result["peaks"].get(k, 0))
    atomic(folder / "checked", json.dumps(result))
    return result


def complete(root, refs, audit, waves, used):
    from campaign import compare
    from manage import play
    unconfirmed = cleanup(root, used, play)
    after, healthy = audit(sorted(used))
    atomic(root / "after", str(after))
    before = Path((root / "before").read_text())
    stable = [n for n in healthy if (before / (n + ".json")).is_file()
              and read(before / (n + ".json"))["boot"] == read(after / (n + ".json"))["boot"]]
    delta = compare(before, after, stable)
    receipts, records = [], []
    for folder in waves:
        plan = read(folder / "plan")["assignments"]
        for name, spec in plan.items():
            case = spec["base"]
            if case not in read(folder / "checked")["accepted"]:
                continue
            source = root / "accepted" / (case + ".zip")
            require(os.path.samefile(source, folder / (name + ".zip")), "Evidence link changed")
            info, rows = verify(source, spec, refs)
            receipts.append(info)
            records.extend(rows)
    ctx = read(root / "context")
    out = summarize(root, refs, receipts, records, dict(
        seconds=time.time() - ctx["started"], waves=len(waves),
        failed_attempts=sum(len(read(f / "checked")["failed"]) for f in waves),
        network_delta=delta, stable_workers=len(stable), postflight_workers=len(healthy),
        unconfirmed_cleanup=unconfirmed))
    validate(out)
    atomic(root / "summary", json.dumps(out, sort_keys=True, allow_nan=False))
    return out


def submit(state, audit, folder_name):
    """Execute one managed wave, yielding for reconciliation and power recovery."""
    from manage import play
    require(Path(folder_name).name == folder_name and folder_name not in ("", ".", ".."),
            "Invalid request path")
    root = POOL / "jobs" / folder_name
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    (root / "accepted").mkdir(exist_ok=True)
    refs = references(STORE / "cases.csv")
    available = {name for name, (s, _) in state.items() if s == "ready"}
    require(shutil.disk_usage(root).free >= 20 * 2**30, "Controller storage low")
    if not (root / "context").exists():
        before, passed = audit(sorted(available))
        available.intersection_update(passed)
        require(len(available) >= 2, "Matrix requires at least two admitted Pis")
        revision = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
        atomic(root / "before", str(before))
        atomic(root / "context", json.dumps(dict(started=time.time(), revision=revision, binaries=BINS,
               archive=ARCHIVE, bundle=BUNDLE, reference=REFERENCE, workers=sorted(available))))
        atomic(POOL / "latest-matrix", str(root))
    context = read(root / "context")
    available.intersection_update(context["workers"])
    require(context["bundle"] == BUNDLE, "Transport changed")
    waves = sorted(q.parent for q in root.glob("wave-*/plan"))
    attempted, previous, used = collections.Counter(), collections.defaultdict(set), set()
    for folder in waves:
        if not (folder / "checked").exists():
            reconcile_wave(root, folder, refs)
        for name, spec in read(folder / "plan")["assignments"].items():
            attempted[spec["base"]] += 1
            previous[spec["base"]].add(name)
            used.add(name)
    accepted = {p.stem for p in (root / "accepted").glob("*.zip")}
    pending = [base for base in ordering(refs) if base not in accepted]
    if not pending:
        return complete(root, refs, audit, waves, used)
    if any(attempted[b] >= 3 for b in pending):
        cleanup(root, used, play)
        raise ValueError("Repeated invalid evidence, retained for review")
    if not available:
        return None
    # Complete the first cases before expanding the original Ansible play.
    step = 0 if not accepted else 1 if len(accepted) < 5 else 2 if len(accepted) < 21 else 3
    tasks = wave_plan(pending, available, previous, step)
    folder = root / f"wave-{len(waves):04d}"
    folder.mkdir(exist_ok=True)
    specs = {n: inputs(n, b, state[n][1]) for n, b in tasks.items()}
    atomic(folder / "plan", json.dumps(options(root, specs)))
    atomic(root / "progress", json.dumps(dict(completed_bases=len(accepted), wave=len(waves)+1,
                                             assigned=len(tasks), total=792)))
    play("matrix", sorted(tasks), folder, ("-e", "@" + str(folder / "plan")))
    result = reconcile_wave(root, folder, refs)
    done = len(accepted) + len(result["accepted"])
    atomic(root / "progress", json.dumps(dict(completed_bases=done, wave=len(waves)+1,
                                             assigned=0, total=792, last_peaks=result["peaks"],
                                             last_failed=len(result["failed"]))))
    if not result["accepted"] and len(result["failed"]) > 1:
        cleanup(root, used | set(tasks), play)
        raise ValueError("Whole wave failed")
    return None


if __name__ == "__main__":
    os.umask(0o077)
    if len(sys.argv) != 4 or sys.argv[1] != "stage":
        sys.exit("usage: matrix_job.py stage MATRIX.zip PRIVATE_BUILD_DIRECTORY")
    print(stage(Path(sys.argv[2]), Path(sys.argv[3])))

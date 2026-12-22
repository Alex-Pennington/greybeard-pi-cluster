"""Read accepted receipts and reproduce the M110A paired comparison. Does not run a modem."""

import argparse
import csv
import gzip
import json
import math
from collections import Counter, defaultdict
from pathlib import Path
import sqlite3
import sys
import tempfile
import zipfile

HERE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(HERE))
import numpy as np
import yaml
from plan import KAT, PINS, WATCH, encode, indexed, ledger, observations, require, sha
from provider_runtime import verifier
import outcomes

ARCH = ("arm64", "x86_64")
PATHS = ("MF", "ML")
TX = ("kg7hf", "mars", "brain")
CELLS = (("1200S", 10), ("1200S", 13), ("2400S", 16), ("2400S", 20))
BASE_FIELDS = ["paul_exact", "alex_whole_exact", "alex_stream_exact"]
EXPECTED = {
    ("A", "fading"): [1856, 423, 424],
    ("B", "fading"): [1411, 691, 691],
    ("B", "white"): [1406, 1423, 1422],
}
PARENTS = {
    r["variant"]: r["parent"]
    for r in csv.DictReader((HERE / "techniques.csv").read_text().splitlines())
}
ENDPOINTS = [
    "bytes_exact",
    "payload_exact",
    "strict_exact",
    "timely_exact",
    "acquired",
    "eom",
    "accepted",
    "accepted_wrong",
    "false_complete",
    "possible_false_complete",
    "wrong_delivered",
    "progressive",
]
LIVE = ("ML", "KL", "BL")


def baseline(root):
    b = (root / "data/cases.csv").read_bytes()
    require(sha(b) == PINS["paul"]["member_sha256"]["data/cases.csv"], "historical CSV checksum")
    old = {r["replay_id"]: r for r in csv.DictReader(b.decode("utf-8-sig").splitlines())}
    counts = defaultdict(Counter)
    for r in old.values():
        require(r["render_status"] == r["paul_status"] == r["alex_status"] == "ok", "baseline status")
        counts[r["stratum"], r["condition"]].update({k: int(r[k]) for k in BASE_FIELDS})
    require(
        len(old) == 4752 and {k: [c[f] for f in BASE_FIELDS] for k, c in counts.items()} == EXPECTED,
        "baseline subtotals",
    )
    require(
        {k for k, x in old.items() if x["alex_whole_exact"] != x["alex_stream_exact"]}
        == {k for k, v in WATCH.items() if v.startswith("legacy-")},
        "historical disagreements",
    )
    return old


def quantiles(values):
    return [float(x) for x in np.percentile(values, [50, 95, 99], method="linear")] if values else None


def interval(d, iterations=50000):
    """Reset to the same stream for every contrast, preserving all four cell draws."""
    require(d.shape == (4, 160, 3), "strata")
    good = np.isfinite(d)
    changes = int(np.sum(np.any((d != 0) & good, axis=2)))
    summary = {
        "paired": int(good.sum()),
        "missing": int((~good).sum()),
        "gain": int(np.sum(d == 1)),
        "loss": int(np.sum(d == -1)),
        "discordant_blocks": changes,
        "min_pp": float(np.where(good, d, -1).mean() * 100),
        "max_pp": float(np.where(good, d, 1).mean() * 100),
        "complete_pair_pp": float(np.mean(d[good]) * 100) if good.any() else None,
        "verdict_eligible": False,
    }
    if not good.all():
        return summary
    blocks = d.mean(axis=2)
    rng = np.random.Generator(np.random.PCG64(410501))
    estimates = []
    for pos in range(0, iterations, 512):
        n = min(512, iterations - pos)
        draw = rng.integers(0, 160, size=(n, 4, 160))
        estimates.extend(blocks[np.arange(4)[None, :, None], draw].mean(axis=(1, 2)) * 100)
    left, right = np.percentile(estimates, [0.625, 99.375], method="linear")
    summary.update(
        estimate_pp=float(d.mean() * 100),
        interval_pp=[float(left), float(right)],
        by_transmitter_pp=dict(zip(TX, (d.mean(axis=(0, 1)) * 100).tolist())),
        by_cell_pp={f"{m} {snr} dB": float(part.mean() * 100) for (m, snr), part in zip(CELLS, d)},
        verdict_eligible=bool(changes >= 20 and right > left),
    )
    return summary


def signature(records):
    # Timing is stochastic. Keep timing eligibility and deadline differences as conflicts.
    keys = ENDPOINTS + [
        "delivered_sha256",
        "mode",
        "bytes",
        "messages",
        "ordered",
        "candidate_active",
        "timing_valid",
    ]
    return sha(
        encode(
            [
                (
                    r["profile"],
                    r["variant"],
                    r["input"],
                    {k: r["score"][k] for k in keys},
                    r["data"].get("clock", {}).get("fallback"),
                )
                for r in records
            ]
        )
    )


def receipt(path):
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
        require(
            len(names) == len(set(names))
            and len(names) <= 20000
            and sum(x.file_size for x in z.infolist()) <= 9 << 20,
            "receipt ZIP limits",
        )
        metrics = json.loads(z.read("metrics.json"))
        require(
            z.read("attempt/exit").strip() == b"0"
            and metrics["exit"] == 0
            and not metrics.get("failure"),
            "incomplete or failed attempt",
        )
        return (
            metrics,
            z.read("attempt/input.json"),
            z.read("attempt/observations.jsonl"),
            z.read("attempt/receipt.sha256").decode(),
        )


def fields(ob, header):
    d = ob["data"]
    scores = ob["score"]
    m = header["master"]
    clock = d.get("clock", {})
    machine = header["runtime"]["cpu"]
    costs = d["cost"]
    # Retain every scored message hash. Full received octets stay in the private evidence.
    return dict(
        scores,
        wav=m["wav"],
        pcm=m["pcm"],
        clean=m.get("clean16_sha256"),
        input=ob["input"],
        payload=m["payload_sha256"],
        authority=m["authority"],
        frames=m["frames"],
        cpu_class=sha(encode(machine)),
        cpu_s=costs["child_cpu_s"],
        rss_kib=costs["child_peak_kib"],
        wall_s=costs["wall_s"],
        cpu_per_audio_s=48000 * costs["child_cpu_s"] / m["frames"],
        dropped=clock.get("drops"),
        fallback=clock.get("fallback"),
        stalls=clock.get("stalls"),
        wake_us=clock.get("wake_us"),
        worst_lag_us=clock.get("worst_us"),
        starved=clock.get("starved"),
        start_s=next((x["start_s"] for x in d["messages"] if "start_s" in x), None),
        cut=next(iter(d.get("cuts", [])), None),
        route=json.dumps([x.get("route") for x in d["messages"] if x.get("route")]),
        gates=json.dumps(d.get("markers", {}), sort_keys=True),
        fits=json.dumps(d.get("fits", [])),
        before_cut=m.get("before_cut_pcm"),
    )


def ingest(db, archive, accepted, plan, rawplan, temp, problems, impl):
    """Use the pinned definitions. Never extract code or import from a returned archive."""
    with zipfile.ZipFile(archive) as z:
        names = z.namelist()
        require(
            len(names) == len(set(names)) and sum(i.file_size for i in z.infolist()) <= 512 << 20,
            "bundle size",
        )
        raw = z.read("lock.json")
        lock = json.loads(raw)
        arch, lane = lock["arch"], lock["lane"]
        require(
            arch in ARCH and lane in ("public", "reference") and "frozen" not in lock, "primary only"
        )
        require(
            lane == "public"
            or hasattr(impl, "__file__")
            and Path(impl.__file__).resolve().parent != HERE,
            "reference analysis needs --provider",
        )
        name = (
            "m110a-study-"
            + ("ref-" if lane == "reference" else "")
            + ("x86" if arch == "x86_64" else "arm64")
        )
        job = yaml.safe_load((HERE.parent / name / "job.yaml").read_bytes())
        require(
            job["bundle"]["sha256"] == sha(archive.read_bytes()) and z.read("plan.jsonl") == rawplan,
            "unmatched bundle",
        )
        for item in names:
            if item.startswith("payloads/"):
                rawpayload = z.read(item)
                require(item == "payloads/" + sha(rawpayload) + ".bin", "payload digest")
                (temp / item).write_bytes(rawpayload)
    stats = Counter()
    seen = set()
    require(accepted.is_dir(), "expected an accepted receipt directory")
    for f in sorted(accepted.rglob("*.zip")):
        stats["attempts"] += 1
        task = None
        try:
            metrics, head, data, digest = receipt(f)
            task = metrics["task"]
            require(
                isinstance(task, str) and task in plan and observations(plan[task], lane),
                "unknown task",
            )
            r = plan[task]
            prefix = "../work/" if arch == "x86_64" else "../"
            expected = [
                "/usr/bin/python3",
                "-I",
                "worker.py",
                task,
                str(r["seed"]),
                prefix + "attempt",
                prefix + "scratch",
            ]
            require(
                metrics["argv"] == expected
                and metrics["key"] == sha(task.encode())[:32]
                and isinstance(metrics["name"], str)
                and metrics["name"]
                and metrics["boot"]
                and metrics["polls"] > 0
                and len(metrics["samples"]) >= 2
                and 0 <= metrics["output_bytes"] <= job["resources"]["output_mib"] << 20
                and metrics["network"] == "loopback"
                and (
                    "cpu_seconds" not in metrics
                    or (
                        type(metrics["cpu_seconds"]) in (int, float)
                        and 0 <= metrics["cpu_seconds"]
                        and (
                            isinstance(metrics["cpu_seconds"], int)
                            or math.isfinite(metrics["cpu_seconds"])
                        )
                    )
                ),
                "runner assignment",
            )
            require(
                metrics["arch"] == ("aarch64" if arch == "arm64" else arch)
                and metrics["bundle"] == job["bundle"]["sha256"]
                and len(metrics["affinity"]) == 1
                and 0 < metrics["rss_kib"] <= 1024 * job["resources"]["peak_ram_mib"]
                and 0 < metrics["wall"] <= job["resources"]["timeout_seconds"],
                "runner evidence",
            )
            h, obs = impl.validated(
                temp, task, r["seed"], head, data, digest, cached=(sha(raw), lock, plan)
            )
            require(h["task"] == task, "assignment")
            canonical = outcomes.digest(h, obs)
            # Hold timing eligibility changes even when the canonical deliveries match.
            sig = sha(encode([canonical, signature(obs)]))
            rows = {x["profile"] + "/" + x["variant"]: fields(x, h) for x in obs}
        except (
            ValueError,
            TypeError,
            IndexError,
            KeyError,
            AttributeError,
            UnicodeError,
            zipfile.BadZipFile,
            OSError,
        ) as e:
            stats["invalid"] += 1
            key = task if isinstance(task, str) and task in plan else None
            problems.writerow([arch, lane, key or "", f.name, "invalid", type(e).__name__])
            if key is not None:
                db.execute(
                    "insert or ignore into results values (?,?,?,?,?,?,?)",
                    (arch, lane, key, "invalid", None, None, None),
                )
            continue
        prior = db.execute(
            "select state,sig from results where arch=? and lane=? and task=?", (arch, lane, task)
        ).fetchone()
        if prior and prior[0] != "invalid":
            stats["duplicates"] += 1
            if prior[1] == sig and prior[0] != "conflict":
                problems.writerow([arch, lane, task, f.name, "duplicate", sig])
            else:
                stats["conflicts"] += 1
                problems.writerow([arch, lane, task, f.name, "conflict", sig])
                db.execute(
                    "update results set state='conflict' where arch=? and lane=? and task=?",
                    (arch, lane, task),
                )
            continue
        db.execute(
            "insert or replace into results values (?,?,?,?,?,?,?)",
            (
                arch,
                lane,
                task,
                "verified",
                sig,
                encode(rows),
                encode(
                    dict(
                        outcomes.select(metrics, "wall rss_kib output_bytes cpu_seconds"),
                        outcome_sha256=canonical,
                    )
                ),
            ),
        )
        seen.add(task)
        stats["verified_tasks"] += 1
        if len(seen) % 512 == 0:
            db.commit()
    db.commit()
    verified = {
        task: json.loads(meta)["outcome_sha256"]
        for task, meta in db.execute(
            "select task,metrics from results where arch=? and lane=? and state='verified'",
            (arch, lane),
        )
    }
    assigned = {t for t, row in plan.items() if observations(row, lane)}
    summary = outcomes.export(
        temp.parent, arch, lane, job["bundle"]["sha256"], assigned, verified, stats
    )
    return arch, lane, dict(stats, outcomes=summary)


def pair(a, b):
    if a is None or b is None:
        return "unknown"
    return {
        (True, True): "both_exact",
        (True, False): "loss",
        (False, True): "gain",
        (False, False): "both_missed",
    }[a, b]


def axes(r):
    point = r.get("point", "")
    return {
        "panel": r["panel"],
        "family": (point[:1] or "-") + "-" + r["condition"],
        "transmitter": r["tx"],
        "simulator": r["sim"],
        "mode": r["mode"],
        "rate": r["mode"][:-1],
        "interleave": r["mode"][-1:],
        "label": point,
        "condition": r["condition"],
        "snr_db": r["target_snr_db"],
        "delay_ms": r["delay_ms"],
        "spread_hz": r["spread_hz"],
    }


def stream(path, columns):
    out = gzip.open(path, "wt", encoding="utf-8", newline="")
    w = csv.writer(out)
    w.writerow(columns)
    return out, w


def limits(row):
    return {
        "payload": row.get("payload_exact"),
        "end": row.get("eom"),
        "bytes": row.get("bytes"),
        "delivered": row.get("delivered_sha256"),
        "mode": row.get("mode"),
        "acquired": row.get("acquired"),
    }


def compare(rows, old, db, out, stats):
    coverage = Counter()
    totals = defaultdict(Counter)
    controls = Counter()
    watch = {}
    resources = defaultdict(lambda: defaultdict(list))
    offsets = defaultdict(list)
    primary = {(z, a, p): np.full((4, 160, 3), np.nan) for z in "VX" for a in ARCH for p in PATHS}
    holds = Counter()
    interaction = Counter()
    disagreements = Counter()
    deltas = defaultdict(Counter)
    rtimes = defaultdict(Counter)
    cols = ["arch", "panel", "replay_id", "profile", "variant"]
    file_missing, missing = stream(out / "unavailable.csv.gz", cols + ["status"])
    file_raw, raw = stream(out / "verified.csv.gz", cols + ["evidence_json"])
    file_changes, changes = stream(
        out / "changes.csv.gz",
        [
            "arch",
            "panel",
            "replay_id",
            "direction",
            "input_relation",
            "outcome",
            "observed_differences",
        ],
    )

    def delta(r, arch, key, x, y, relation, endpoint="payload_exact"):
        result = pair(x.get(endpoint), y.get(endpoint))
        base = (arch, r["panel"], key, relation)
        for k, v in axes(r).items():
            deltas[(*base, k, v)][result] += 1
        if result in ("gain", "loss"):
            changed = [
                q
                for q in (
                    "payload",
                    "clean",
                    "wav",
                    "input",
                    "acquired",
                    "mode",
                    "cut",
                    "start_s",
                    "eom",
                    "quality",
                    "accepted",
                    "route",
                    "delivered_sha256",
                    "bytes",
                    "timely_exact",
                )
                if q in x and q in y and x[q] != y[q]
            ]
            changes.writerow(
                [arch, r["panel"], r["replay_id"], key, relation, result, ",".join(changed)]
            )
        return result

    for r in rows:
        data = {}
        rid = r["replay_id"]
        panel = r["panel"]
        for arch in ARCH:
            for lane in ("public", "reference"):
                assigned = observations(r, lane)
                if not assigned:
                    continue
                entry = db.execute(
                    "select state,records,metrics from results where arch=? and lane=? and task=?",
                    (arch, lane, r["id"]),
                ).fetchone()
                state = entry[0] if entry else ("missing" if (arch, lane) in stats else "not_supplied")
                usable = state == "verified"
                if r["id"] == KAT:
                    if not usable:
                        holds["missing qualification"] += 1
                    continue
                if usable:
                    ob = json.loads(entry[1])
                    met = json.loads(entry[2])
                    t = rtimes[arch, lane]
                    t["task_seconds"] += met["wall"]
                    if met.get("cpu_seconds") is not None:
                        t["cpu_seconds"] += met["cpu_seconds"]
                        t["cpu_reports"] += 1
                    t["max_rss_kib"] = max(t["max_rss_kib"], met["rss_kib"])
                    t["output_bytes"] += met["output_bytes"] or 0
                for p, v in assigned:
                    ident = [arch, panel, rid, p, v]
                    coverage[arch, panel, p, v, state] += 1
                    if not usable:
                        missing.writerow(ident + [state])
                        continue
                    d = ob[p + "/" + v]
                    data[arch, p, v] = d
                    raw.writerow(ident + [encode(d).decode().strip()])
                    total = totals[arch, panel, p, v]
                    total["valid"] += 1
                    for k in ENDPOINTS:
                        total[k + "_" + str(d[k])] += 1
                    if rid in WATCH and v == "stock":
                        watch.setdefault(rid, {})[arch + "/" + p] = limits(d)
                    if panel == "O":
                        offsets[arch, p, v, r["block_id"], r["tx"]].append((r["cut_samples"], d))
                    if v in ("stock", "short"):
                        for k in (
                            "wall_s",
                            "cpu_s",
                            "rss_kib",
                            "cpu_per_audio_s",
                            "first_us",
                            "finish_delta_us",
                        ):
                            if d[k] is not None and (not k.endswith("_us") or d["timing_valid"]):
                                resources[arch, d["cpu_class"], panel, p, v][k].append(d[k])
                    if panel == "H" and v == "stock":
                        h = old[rid]
                        same = d["wav"] == h["render_sha256"]
                        controls[arch, p, "same_wav" if same else "changed_wav"] += 1
                        controls[
                            arch,
                            p,
                            "clean_unavailable"
                            if not d["clean"]
                            else (
                                "same_clean" if d["clean"] == h["clean16_sha256"] else "changed_clean"
                            ),
                        ] += 1
                        rel = "same_wav" if same else "changed_wav"
                        keys = {
                            "KF": [("paul_exact", "strict_exact"), ("paul_bytes_exact", "bytes_exact")],
                            "MF": [("alex_whole_exact", "bytes_exact")],
                            "ML": [("alex_stream_exact", "bytes_exact")],
                        }
                        for k, measure in keys.get(p, []):
                            hist = {
                                measure: bool(int(h[k])),
                                "wav": h["render_sha256"],
                                "clean": h["clean16_sha256"],
                            }
                            delta(r, arch, k + " -> " + p, hist, d, rel, measure)
                        if p in keys:
                            prefix = {"MF": "alex_whole", "ML": "alex_stream", "KF": "paul"}[p]
                            fields = ["eom", "bytes"] + (["acquired"] if p == "KF" else [])
                            for field in fields:
                                val = h[prefix + "_" + field]
                                if val and d[field] is not None:
                                    controls[
                                        arch,
                                        p,
                                        rel
                                        + "_"
                                        + field
                                        + ("_same" if int(val) == d[field] else "_changed"),
                                    ] += 1
                            if p == "MF" and h["alex_whole_q"] and d["quality"] is not None:
                                controls[arch, p, rel + "_quality_pairs"] += 1
                                controls[arch, p, rel + "_quality_delta_sum"] += d["quality"] - float(
                                    h["alex_whole_q"]
                                )
        if r["id"] == KAT:
            continue
        for (arch, p, v), y in data.items():
            if arch == "x86_64" and ("arm64", p, v) in data:
                x = data["arm64", p, v]
                rel = (
                    "changed_master"
                    if x["pcm"] != y["pcm"]
                    else "changed_adapter"
                    if x["input"] != y["input"]
                    else "same_native"
                )
                delta(r, "both", p + "/" + v + " arm64 -> x86_64", x, y, rel)
                if rel != "same_native":
                    disagreements[panel, "cross_arch", rel] += 1
                if panel in "VX" and v == "stock" and rel != "same_native":
                    holds["unmatched primary native inputs"] += 1
            if v == "stock":
                continue
            parent = PARENTS[v]
            x = data[arch, p, parent]
            require(x["input"] == y["input"] and x["pcm"] == y["pcm"], "unpaired treatment")
            event = delta(r, arch, p + " " + parent + " -> " + v, x, y, "same_native")
            if v == "joint" and panel != "N":
                a, b, c = (data[arch, p, other] for other in ("split", "damp", "short"))
                interaction[arch, p, panel, "sum"] += (
                    int(y["payload_exact"])
                    - int(a["payload_exact"])
                    - int(b["payload_exact"])
                    + int(c["payload_exact"])
                )
                interaction[arch, p, panel, "pairs"] += 1
            if v != "short":
                continue
            if panel in "VX":
                cell = CELLS.index((r["mode"], int(r["target_snr_db"])))
                i = int(r["block_id"][1:])
                require(i // 160 == cell, "cell vs locked block")
                primary[panel, arch, p][cell, i % 160, TX.index(r["tx"])] = int(
                    y["payload_exact"]
                ) - int(x["payload_exact"])
                if event == "gain" and not y["candidate_active"]:
                    holds["unverified activation on gain"] += 1
                if p == "ML" and event == "gain" and y["timely_exact"] is not True:
                    holds["unproved live gain"] += 1
            if panel == "C" and event == "loss":
                holds["clean loss"] += 1
            if panel in "NC" and y["accepted_wrong"] and not x["accepted_wrong"]:
                holds["new false acceptance"] += 1
            if (
                panel in "VXL"
                and y["wrong_delivered"]
                and y["accepted"] is not False
                and not x["wrong_delivered"]
            ):
                holds["investigate new unflagged wrong bytes"] += 1
            if (
                panel != "N"
                and r["mode"] not in ("600S", "1200S", "2400S")
                and any(x[k] != y[k] for k in ("delivered_sha256", "eom"))
            ):
                holds["non-target regression check"] += 1
            if p == "ML":
                if y["dropped"] > x["dropped"] or y["fallback"] > x["fallback"]:
                    holds["added drop or fallback"] += 1
                if panel in "VXL" and (not y["timing_valid"] or not x["timing_valid"]):
                    holds["incomplete live timing"] += 1
                if x["timely_exact"] is True and y["timely_exact"] is not True:
                    holds["timely delivery loss"] += 1
                if panel == "L" and (y["backlog_growth"] or 0) > 0:
                    holds["growing station backlog"] += 1
        for arch in ARCH:
            for a, b in [
                ("KF", "MF"),
                ("BF", "MF"),
                ("KL", "ML"),
                ("BL", "ML"),
                ("KF", "KL"),
                ("BF", "BL"),
                ("MF", "ML"),
            ]:
                x = data.get((arch, a, "stock"))
                y = data.get((arch, b, "stock"))
                if not x or not y:
                    continue
                rel = "shared_master" if x["pcm"] == y["pcm"] else "changed_master"
                if rel == "changed_master":
                    disagreements[panel, arch, "between_lanes"] += 1
                    holds["lane master mismatch"] += 1
                delta(r, arch, a + " -> " + b, x, y, rel)
    for f in (file_missing, file_raw, file_changes):
        f.close()

    def table(name, head, items):
        with (out / (name + ".csv")).open("w", newline="") as f:
            w = csv.writer(f)
            w.writerow(head)
            w.writerows(items)

    table(
        "coverage",
        ["arch", "panel", "profile", "variant", "status", "n"],
        [(*k, v) for k, v in sorted(coverage.items())],
    )
    table(
        "counts",
        ["arch", "panel", "profile", "variant", "field", "n"],
        [(*k, m, n) for k, c in sorted(totals.items()) for m, n in sorted(c.items())],
    )
    table(
        "historical",
        ["arch", "profile", "field", "value"],
        [(*k, v) for k, v in sorted(controls.items())],
    )
    table(
        "interaction",
        ["arch", "profile", "panel", "field", "value"],
        [(*k, v) for k, v in sorted(interaction.items())],
    )
    table(
        "input_differences",
        ["panel", "direction", "kind", "count"],
        [(*k, v) for k, v in sorted(disagreements.items())],
    )
    table(
        "attempt_resources",
        ["arch", "lane", "metric", "value"],
        [(*k, m, n) for k, c in sorted(rtimes.items()) for m, n in sorted(c.items())],
    )
    outcomes = ["both_exact", "gain", "loss", "both_missed", "unknown"]
    table(
        "pairs",
        ["arch", "panel", "direction", "inputs", "slice", "value", *outcomes, "net"],
        [
            (*k, *[c[s] for s in outcomes], c["gain"] - c["loss"])
            for k, c in sorted(deltas.items(), key=lambda x: str(x[0]))
        ],
    )
    timing = []
    for k, series in sorted(resources.items()):
        for field, values in series.items():
            q = quantiles(values)
            timing.append((*k, field, len(values), *q))
            if k[-1] == "short" and field in ("cpu_per_audio_s", "rss_kib"):
                other = resources.get((*k[:-1], "stock"), {}).get(field, [])
                if other and q[1] > 1.25 * quantiles(other)[1]:
                    holds["p95 cost review"] += 1
    table(
        "resources",
        ["arch", "hardware", "panel", "profile", "variant", "metric", "n", "p50", "p95", "p99"],
        timing,
    )
    jitter = []
    for k, parts in sorted(offsets.items()):
        ds = [d for j, d in sorted(parts)]
        qualities = [d["quality"] for d in ds if d["quality"] is not None]
        jitter.append(
            (
                *k,
                len(ds),
                len(set(d["before_cut"] for d in ds)) == 1,
                sum(int(d["payload_exact"]) for d in ds),
                sum(limits(a) != limits(b) for a, b in zip(ds, ds[1:])),
                max(qualities) - min(qualities) if qualities else None,
            )
        )
    table(
        "offsets",
        [
            "arch",
            "profile",
            "variant",
            "block",
            "tx",
            "available",
            "one_original",
            "exact",
            "adjacent_flips",
            "quality_range",
        ],
        jitter,
    )
    summary = {z + "/" + a + "/" + p: interval(values) for (z, a, p), values in primary.items()}
    for a in ARCH:
        for p in PATHS:
            s = summary["V/" + a + "/" + p]
            x = summary["X/" + a + "/" + p]
            if (
                not s["verdict_eligible"]
                or s["estimate_pp"] < 5
                or s["interval_pp"][0] <= 0
                or min(s["by_transmitter_pp"].values()) < 0
            ):
                holds["V threshold or evidence"] += 1
            if x["missing"] or x["estimate_pp"] <= 0:
                holds["X transfer or evidence"] += 1
            d = deltas.get(
                (a, "H", p + " stock -> short", "same_native", "condition", "white"), Counter()
            )
            if d["loss"] - d["gain"] > 14.4:
                holds["white-noise regression"] += 1
    require(sum(coverage.values()) == 593144, "denominator")
    n = sum(v for k, v in coverage.items() if k[-1] == "verified")
    if n < 593144:
        holds["incomplete observation ledger"] = 593144 - n
    return dict(
        observations=n,
        planned=593144,
        attempts={"/".join(k): v for k, v in stats.items()},
        watched={k: watch.get(k, {}) for k in WATCH},
        primary=summary,
        holds=dict(holds),
        decision="hold"
        if holds
        else "eligible for engineering review subject to outcome-lock and guard audits",
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("archive", type=Path)
    p.add_argument("out", type=Path)
    p.add_argument(
        "--lane",
        nargs=2,
        metavar=("BUNDLE_ZIP", "ACCEPTED_DIR"),
        action="append",
        type=Path,
        required=True,
    )
    p.add_argument(
        "--provider", type=Path, help="Locally approved provider directory for reference analysis"
    )
    a = p.parse_args()
    impl = verifier(a.provider)
    require(np.__version__ == "2.2.6", "pinned NumPy")
    rows = ledger(a.archive)
    plan = {r["id"]: r for r in rows}
    raw = indexed(rows)[0]
    old = baseline(a.archive)
    a.out.mkdir(mode=0o700, parents=True)
    stats = {}
    with tempfile.TemporaryDirectory(dir=a.out) as tmp:
        base = Path(tmp)
        (base / "payloads").mkdir()
        db = sqlite3.connect(base / "receipts.sqlite")
        db.execute(
            "create table results (arch,lane,task,state,sig,records,metrics,primary key(arch,lane,task))"
        )
        with (a.out / "invalid-or-duplicate.csv").open("w", newline="") as f:
            errors = csv.writer(f)
            errors.writerow(["arch", "lane", "task", "file", "state", "detail"])
            for package, folder in a.lane:
                arch, lane, s = ingest(db, package, folder, plan, raw, base, errors, impl)
                require((arch, lane) not in stats, "duplicate lane input")
                stats[arch, lane] = s
        summary = compare(rows, old, db, a.out, stats)
        db.close()
    (a.out / "report.json").write_text(
        json.dumps(summary, indent=2, sort_keys=True, allow_nan=False) + "\n"
    )
    print(summary["observations"], "of", summary["planned"], summary["decision"])


if __name__ == "__main__":
    main()

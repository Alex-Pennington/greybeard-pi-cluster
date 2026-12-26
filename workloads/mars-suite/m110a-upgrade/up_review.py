"""Read accepted receipts of the upgrade check and judge the upgrade's five goals.

  up_review.py OUT --lane BUNDLE.zip RECEIPTS [--lane ...] [--provider DIR]

BUNDLE.zip is the registered bundle a lane ran; RECEIPTS holds that lane's accepted attempts,
either the controller's receipt ZIPs (metrics.json, attempt/...) at any depth or plain folders
TASK/attempt/. Give every lane and architecture that ran. --provider is the authorized provider
kit, needed to re-score the reference lane; without it that lane is counted and not read.

Every receipt is verified again with up_verify.validated() against the bundle's lock and ledger.
The parts of a split task (ID-a, ID-b) are joined on their input: both must carry the same
master and receiver input digests, or the input is held as a conflict. Nothing missing is read
as a miss or a pass: a goal that lacks data is OPEN. PROTOCOL.md defines every figure.
"""

import argparse
import csv
import importlib.util
import json
import shutil
import sys
import tempfile
import zipfile
from collections import Counter, defaultdict
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import upgrade
from upgrade import KAT, NAMED, REPEAT, SHORT, require, sha

OWN = ("MF", "ML")
CELLS = (("1200S", 10), ("1200S", 13), ("2400S", 16), ("2400S", 20))
TX = ("kg7hf", "mars", "brain")
FIELDS = ("payload_exact", "accepted", "complete", "wrong_delivered", "accepted_wrong", "false_complete",
          "timely_exact")
# Goal (ii): where the study saw each target accepted wrong.
TARGETS = {"V-Q543.kg7hf.m110d_chan": ("MF",), "V-Q401.mars.m110d_chan": ("ML",),
           "T-B-1200S-awgn-+4-70001.brain.hfchansim": ("MF", "ML")}


def study_interval():
    """The study's own bootstrap (m110a-study/review.py interval): 50,000 replicates, PCG64 seed
    410501, 160 blocks per cell, 0.625th and 99.375th percentiles."""
    path = HERE.parent / "m110a-study" / "review.py"
    spec = importlib.util.spec_from_file_location("study_review", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.interval


def use_scorer(provider):
    """The byte scorer a lane's worker used: the study's public score.py, or the provider's (with
    its external.py) for the licensed lane, after the study's own digest check of the provider
    files. up_score.outcome() imports `score` when it is called."""
    folder = HERE.parent / "m110a-study"
    if provider is not None:
        import provider_runtime          # the study's: pins the provider's five runtime files

        provider_runtime.checked_files(provider)
        folder = provider.resolve() / "runtime"
    for name in ("score", "external"):
        sys.modules.pop(name, None)
    for name in ("external", "score"):
        if (folder / (name + ".py")).is_file():
            spec = importlib.util.spec_from_file_location(name, folder / (name + ".py"))
            module = importlib.util.module_from_spec(spec)
            sys.modules[name] = module
            spec.loader.exec_module(module)


def attempts(folder):
    """(task, input.json, observations.jsonl, receipt.sha256, metrics or None) of each attempt."""
    for f in sorted(folder.rglob("*.zip")):
        try:
            with zipfile.ZipFile(f) as z:
                require(sum(x.file_size for x in z.infolist()) <= 24 << 20, "receipt ZIP size")
                metrics = json.loads(z.read("metrics.json"))
                require(z.read("attempt/exit").strip() == b"0" and metrics["exit"] == 0
                        and not metrics.get("failure"), "failed attempt")
                yield (metrics["task"], z.read("attempt/input.json"), z.read("attempt/observations.jsonl"),
                       z.read("attempt/receipt.sha256").decode(), metrics, None)
        except Exception as error:
            yield f.name, None, None, None, None, f"{type(error).__name__}: {error}"
    for d in sorted(p.parent for p in folder.rglob("attempt/receipt.sha256")):
        try:
            code = (d / "exit").read_text().strip() if (d / "exit").is_file() else "0"
            require(code == "0", "failed attempt")
            yield (d.parent.name, (d / "input.json").read_bytes(), (d / "observations.jsonl").read_bytes(),
                   (d / "receipt.sha256").read_text(), None, None)
        except Exception as error:
            yield d.parent.name, None, None, None, None, f"{type(error).__name__}: {error}"


def ingest(bundle, receipts, temp, provider, problems):
    """Verified records of one lane: {input id: {(profile, arm): flat record}}."""
    import up_verify

    with zipfile.ZipFile(bundle) as z:
        raw = z.read("lock.json")
        lock = json.loads(raw)
        arch, lane = lock["arch"], lock["lane"]
        folder = temp / f"{arch}-{lane}"
        folder.mkdir()
        for name in z.namelist():        # data only: no code from a bundle or a receipt is imported
            if name in ("lock.json", "plan.jsonl", "offsets.json", "pins.json") or name.startswith("payloads/"):
                (folder / name).parent.mkdir(exist_ok=True)
                (folder / name).write_bytes(z.read(name))
    require(lock["design"] == upgrade.DESIGN and lock["candidate"] == upgrade.PINS["candidate"]["commit"],
            "bundle of another pin")
    rows = {r["id"]: r for r in map(json.loads, (folder / "plan.jsonl").read_bytes().splitlines())}
    rows.update({r["id"]: r for r in upgrade.extra_rows()})
    todo = {task: row for task, row, _ in upgrade.assignments(upgrade.all_rows(
        [rows[r["id"]] for r in upgrade.offline_rows()]), lane, arch)}
    stats, seen, inputs = Counter(expected=len(todo) - 1), {}, defaultdict(dict)
    if lane == "reference" and provider is None:
        stats["not_read_no_provider"] = sum(1 for _ in attempts(receipts))
        return arch, lane, stats, inputs, rows
    use_scorer(provider if lane == "reference" else None)
    cached = (sha(raw), lock)
    for task, head, data, digest, metrics, error in attempts(receipts):
        stats["attempts"] += 1
        try:
            require(error is None, error)
            require(task in todo, "unknown task")
            header, records = up_verify.validated(folder, task, todo[task]["seed"], head, data, digest,
                                                  cached=cached)
        except Exception as error:
            stats["invalid"] += 1
            problems.append((arch, lane, task, "invalid", f"{type(error).__name__}: {str(error)[:120]}"))
            continue
        mark = sha(data)
        if task in seen:
            # Timing differs between honest repeats; the decisions must not.
            if seen[task] != decisions(records):
                stats["conflict"] += 1
                problems.append((arch, lane, task, "conflict", "two accepted attempts decide differently"))
            else:
                stats["duplicate"] += 1
            continue
        seen[task] = decisions(records)
        if task == KAT:
            stats["qualification"] += 1
            continue
        stats["tasks"] += 1
        key = task.partition("-")[0]
        ident = (header["master"]["wav"], header["master"]["pcm"])
        slot = inputs[key]
        if slot.setdefault("ident", ident) != ident:
            slot["conflict"] = True
            problems.append((arch, lane, task, "conflict", "the parts of this input rendered different audio"))
        slot.setdefault("header", header)
        for r in records:
            if slot.get("inputs", {}).setdefault(r["profile"], r["input"]) != r["input"]:
                slot["conflict"] = True
            slot.setdefault("inputs", {})[r["profile"]] = r["input"]
            slot.setdefault("obs", {})[r["profile"], r["arm"]] = flat(r, header, metrics)
    stats["missing_tasks"] = len(set(todo) - set(seen) - {KAT})
    for t in sorted(set(todo) - set(seen))[:200]:
        problems.append((arch, lane, t, "missing", "no accepted receipt"))
    return arch, lane, stats, inputs, rows


def decisions(records):
    out = []
    for r in records:
        s = r["outcome"]["score"] or {}
        out.append((r["profile"], r["arm"], r["input"], r["outcome"]["status"],
                    {k: s.get(k) for k in ("payload_exact", "accepted", "complete", "delivered_sha256", "mode")}))
    return sha(upgrade.encode(out))


def flat(r, header, metrics):
    o, s = r["outcome"], r["outcome"]["score"] or {}
    cost = r["data"].get("cost") or {}
    seconds = header["master"]["frames"] / 48000
    cpu = header["runtime"].get("cpu") or {}
    d = dict(status=o["status"], reason=o["reason"], attribution=o["attribution"], lag=o["lag"],
             cpu_s=cost.get("child_cpu_s"), wall_s=cost.get("wall_s"), rss_kib=cost.get("child_peak_kib"),
             cpu_per_audio_s=cost["child_cpu_s"] / seconds if "child_cpu_s" in cost else None,
             audio_s=seconds, host=header["runtime"].get("board") or cpu.get("model name")
             or "/".join(filter(None, (cpu.get("CPU implementer"), cpu.get("CPU part")))) or "unknown",
             bytes=s.get("bytes"),
             timing_valid=s.get("timing_valid"), finish_delta_us=s.get("finish_delta_us"),
             backlog_growth=s.get("backlog_growth"), mode=s.get("mode"))
    d.update({k: s.get(k) for k in FIELDS})
    return d


def study_arm(row):
    return "short" if row["mode"] in SHORT else "repeat" if row["mode"] in REPEAT else None


def pct(values, q):
    v = sorted(x for x in values if x is not None)
    if not v:
        return None
    k = (len(v) - 1) * q
    lo = int(k)
    return v[lo] + (v[min(lo + 1, len(v) - 1)] - v[lo]) * (k - lo)


def review(lanes, provider, out):
    out.mkdir(parents=True)
    problems, report = [], dict(design=upgrade.DESIGN, candidate=upgrade.PINS["candidate"]["commit"], lanes=[])
    data = defaultdict(dict)        # arch -> input id -> slot
    rows = {}
    with tempfile.TemporaryDirectory() as tmp:
        for bundle, receipts in lanes:
            arch, lane, stats, inputs, plan_rows = ingest(bundle, receipts, Path(tmp), provider, problems)
            report["lanes"].append(dict(arch=arch, lane=lane, bundle=sha(bundle.read_bytes()), **stats))
            rows.update(plan_rows)
            for key, slot in inputs.items():
                if slot.get("conflict"):
                    continue
                have = data[arch].setdefault(key, dict(obs={}, header=slot["header"]))
                have["obs"].update(slot["obs"])
    tables = defaultdict(Counter)
    pairs = defaultdict(Counter)
    lists = defaultdict(list)
    costs = defaultdict(lambda: defaultdict(list))
    live = defaultdict(lambda: defaultdict(list))
    paths = defaultdict(Counter)
    primary = {}
    goals = {}
    for arch in sorted(data):
        for key, slot in sorted(data[arch].items()):
            row, obs = rows[key], slot["obs"]
            groups = upgrade.groups(row)
            cond = row["condition"]
            for (p, arm), d in obs.items():
                t = tables[arch, p, arm]
                t["n"] += 1
                t[d["status"]] += 1
                if d["status"] != "scored":
                    lists["not_scored"].append((arch, key, row["replay_id"], p, arm, d["status"], d["reason"]))
                    continue
                for k in FIELDS:
                    t[k] += d[k] is True
                for g in groups:
                    tg = tables[arch, p, arm, g]
                    tg["n"] += 1
                    for k in FIELDS:
                        tg[k] += d[k] is True
                cls = (arch, d["host"], p, arm, "short" if row["mode"] in SHORT else "repeat"
                       if row["mode"] in REPEAT else "null" if row["stimulus"] == "null" else "other")
                costs[cls]["cpu_per_audio_s"].append(d["cpu_per_audio_s"])
                costs[cls]["rss_kib"].append(d["rss_kib"])
                if p in ("ML", "KL", "BL") and d["timing_valid"]:
                    costs[cls]["finish_delta_s"].append(None if d["finish_delta_us"] is None
                                                        else d["finish_delta_us"] / 1e6)
                if p in OWN and arm != "stock" and d["bytes"]:
                    a = d["attribution"]
                    paths[arch, p, arm, study_arm(row) or "other"][a["path"]] += 1
                    target = study_arm(row) is not None
                    wanted = ("live",) if p == "ML" else ("file",)
                    if arm == "off" and not a["in_scope"]:
                        lists["off_not_off"].append((arch, key, row["replay_id"], p, arm, a["path"], a["modes"]))
                    elif arm != "off" and target and (a["path"] not in wanted or not a["in_scope"]):
                        lists["unattributed_delivery"].append((arch, key, row["replay_id"], p, arm, a["path"],
                                                               a["modes"]))
            sa = study_arm(row)
            for p in OWN:
                for name, x, y in (("cand-stock", "stock", "cand"), ("cand-study", sa, "cand"),
                                   ("study-stock", "stock", sa), ("off-stock", "stock", "off")):
                    a, b = obs.get((p, x)), obs.get((p, y))
                    if x is None or y is None or a is None or b is None:
                        continue
                    c = pairs[arch, p, name]
                    if a["status"] != "scored" or b["status"] != "scored":
                        c["unscored_pair"] += 1
                        continue
                    c["pairs"] += 1
                    if row["stimulus"] == "positive":
                        c["at_risk"] += a["payload_exact"] is True
                        event = int(b["payload_exact"] is True) - int(a["payload_exact"] is True)
                        c["gain" if event > 0 else "loss" if event < 0 else "same"] += 1
                        if event:
                            lists["exact_changes"].append((arch, key, row["replay_id"], row["mode"], cond, p, name,
                                                           "gain" if event > 0 else "loss",
                                                           (b["attribution"] or {}).get("path")))
                        if event > 0 and name == "cand-stock" and sa and (b["attribution"] or {}).get("path") not in (
                                "live", "file"):
                            lists["gain_without_activation"].append((arch, key, row["replay_id"], p))
                    for k in ("accepted_wrong", "false_complete", "wrong_delivered"):
                        c[k + "_before"] += a[k] is True
                        c[k + "_after"] += b[k] is True
                        if b[k] is True and a[k] is not True:
                            c[k + "_new"] += 1
                            lists["new_" + k].append((arch, key, row["replay_id"], row["mode"], cond, p, name))
                    # On time is shown only with a valid pacing clock. The reference arm must have
                    # one; a later arm that loses it where the reference kept it has lost the delivery.
                    if p == "ML" and a["timing_valid"] and row["stimulus"] == "positive":
                        c["timely_pairs"] += 1
                        c["timely_before"] += a["timely_exact"] is True
                        c["timely_after"] += b["timely_exact"] is True
                        c["untimed_after"] += not b["timing_valid"]
                        if a["timely_exact"] is True and b["timely_exact"] is not True:
                            c["timely_loss"] += 1
                            lists["timely_loss"].append((arch, key, row["replay_id"], row["mode"], cond, name,
                                                         b["timing_valid"], b["finish_delta_us"]))
                    if row["panel"] in ("V", "X") and name in ("cand-stock", "study-stock", "cand-study"):
                        import numpy as np

                        cell = CELLS.index((row["mode"], int(row["target_snr_db"])))
                        i = int(row["block_id"][1:])
                        grid = primary.setdefault((row["panel"], arch, p, name), np.full((4, 160, 3), np.nan))
                        grid[cell, i % 160, TX.index(row["tx"])] = (int(b["payload_exact"] is True)
                                                                    - int(a["payload_exact"] is True))
            if row["panel"] == "L":
                for arm in upgrade.ORDER:
                    d = obs.get(("ML", arm))
                    if d is None or d["status"] != "scored":
                        continue
                    k = live[arch, arm]
                    k["n"].append(1)
                    k["timing_valid"].append(int(bool(d["timing_valid"])))
                    k["timely"].append(int(d["timely_exact"] is True))
                    k["exact"].append(int(d["payload_exact"] is True))
                    if d["timing_valid"]:
                        k["finish_delta_s"].append(None if d["finish_delta_us"] is None else d["finish_delta_us"] / 1e6)
                        k["backlog_growing"].append(int((d["backlog_growth"] or 0) > 0))
                        if d["lag"]:
                            k["lag_growth_s"].append((d["lag"]["last"] - d["lag"]["first"]) / 48000)
                            k["lag_max_s"].append(d["lag"]["max"] / 48000)
                    if row["mode"] == "2400S" and row["condition"] == "clean":
                        k["long_2400S_n"].append(1)
                        k["long_2400S_timely"].append(int(d["timely_exact"] is True))
                        k["long_2400S_untimed"].append(int(not d["timing_valid"]))
                        stock = obs.get(("ML", "stock"))
                        clock_kept = bool(stock and stock["status"] == "scored" and stock["timing_valid"])
                        if d["timely_exact"] is not True and arm == "cand":
                            # Late, or without a valid clock where stock had one: a fault. Without a
                            # valid clock on both: the host, not the receiver; the goal stays open.
                            kind = "late" if d["timing_valid"] or clock_kept else "untimed"
                            lists["long_2400S_" + kind].append((arch, key, row["replay_id"], d["timing_valid"],
                                                                d["finish_delta_us"]))
    # The locked decision rule of the study's PROTOCOL.md, for the candidate against stock.
    locked = {}
    if primary:
        interval = study_interval()
        for (panel, arch, p, name), grid in sorted(primary.items()):
            locked[f"{panel} {arch} {p} {name}"] = interval(grid)
    verdicts = {}
    for name in ("cand-stock", "study-stock"):
        checks, complete = [], True
        for arch in ("arm64", "x86_64"):
            for p in OWN:
                v, x = locked.get(f"V {arch} {p} {name}"), locked.get(f"X {arch} {p} {name}")
                if not v or not x or "estimate_pp" not in v or "estimate_pp" not in x:
                    complete = False
                    continue
                checks.append(v["estimate_pp"] >= 5 and v["interval_pp"][0] > 0 and v["verdict_eligible"]
                              and min(v["by_transmitter_pp"].values()) >= 0 and x["estimate_pp"] > 0)
        verdicts[name] = ("OPEN: a path, architecture or transmitter is missing" if not complete
                          else "MET" if all(checks) else "NOT MET")
    # The five goals. FAIL needs evidence; missing evidence is OPEN.
    for arch in sorted(data):
        def c(p, name):
            return pairs[arch, p, name]

        g = {}
        have = all(c(p, "cand-study")["pairs"] for p in OWN)
        loss = sum(c(p, "cand-study")["loss"] for p in OWN)
        risk = {p: c(p, "cand-study")["at_risk"] for p in OWN}
        g["i no exact delivery lost against the study arm"] = dict(
            verdict="FAIL" if loss else "PASS" if have else "OPEN", losses=loss, study_exact_pairs=risk,
            upper_95_loss_rate={p: (3 / n if n else None) for p, n in risk.items()},
            sized_for_1_in_500=all(n >= 1498 for n in risk.values()))
        after = sum(c(p, "cand-stock")["accepted_wrong_after"] for p in OWN)
        before = sum(c(p, "cand-stock")["accepted_wrong_before"] for p in OWN)
        targets, seen_targets = {}, True
        for rid, profiles in TARGETS.items():
            key = next((k for k, r in rows.items() if r["replay_id"] == rid), None)
            for p in profiles:
                d = data[arch].get(key, {}).get("obs", {}).get((p, "cand"))
                targets[f"{rid} {p}"] = None if d is None or d["status"] != "scored" else d["accepted_wrong"] is True
                seen_targets &= targets[f"{rid} {p}"] is not None
        g["ii accepted wrong no more than stock, and the three targets clear"] = dict(
            verdict="FAIL" if after > before or any(targets.values())
            else "PASS" if seen_targets and c("MF", "cand-stock")["pairs"] else "OPEN",
            accepted_wrong_stock=before, accepted_wrong_candidate=after, targets_accepted_wrong=targets)
        cut = {(p, arm): tables[arch, p, arm, "cutoff"] for p in OWN for arm in ("stock", "cand")}
        n = cut["ML", "cand"]["n"]
        limit = max(cut["MF", "stock"]["false_complete"], n // 50)
        g["iii cut-off transmissions accepted as complete: near zero, as MF"] = dict(
            verdict="OPEN" if not n else "PASS" if cut["ML", "cand"]["false_complete"] <= limit else "FAIL",
            inputs=n, limit=limit, **{f"{p}_{arm}": t["false_complete"] for (p, arm), t in cut.items()})
        k = live[arch, "cand"]
        late = len([x for x in lists["long_2400S_late"] if x[0] == arch])
        untimed = len([x for x in lists["long_2400S_untimed"] if x[0] == arch])
        timely = c("ML", "cand-stock")
        g["iv on-time delivery not lost against stock; long 2400S on time"] = dict(
            verdict="FAIL" if timely["timely_loss"] or late
            else "OPEN" if not timely["timely_pairs"] or not k["long_2400S_n"] or untimed else "PASS",
            decides="arm64 (the Pi boards); x86_64 is reported beside it", timely_pairs=timely["timely_pairs"],
            timely_stock=timely["timely_before"], timely_candidate=timely["timely_after"],
            timely_lost=timely["timely_loss"], candidate_without_valid_clock=timely["untimed_after"],
            long_2400S=sum(k["long_2400S_n"]), long_2400S_on_time=sum(k["long_2400S_timely"]),
            long_2400S_late=late, long_2400S_without_valid_clock_on_both=untimed)
        elsewhere = sum(c(p, "cand-stock")["loss"] for p in OWN)
        null_new = sum(c(p, "cand-stock")[k2] for p in OWN for k2 in ("false_complete_new", "wrong_delivered_new"))
        bad = sum(tables[arch, p, "cand"][s] for p in OWN for s in ("failed", "unscored", "skipped"))
        g["v no new failure elsewhere"] = dict(
            verdict="FAIL" if elsewhere or null_new or bad else "PASS" if c("MF", "cand-stock")["pairs"] else "OPEN",
            exact_lost_against_stock=elsewhere, new_false_complete_or_wrong_delivery=null_new,
            candidate_observations_not_scored=bad,
            unattributed_candidate_deliveries=len([x for x in lists["unattributed_delivery"]
                                                   if x[0] == arch and x[4] == "cand"]),
            off_arm_with_technique_markers=len([x for x in lists["off_not_off"] if x[0] == arch]))
        # PASS is a statement about the whole check: both lanes, each task accepted once.
        mine = [x for x in report["lanes"] if x["arch"] == arch]
        whole = ({x["lane"] for x in mine} == set(upgrade.LANES)
                 and not any(x.get("missing_tasks", 1) or x.get("conflict") or x.get("not_read_no_provider")
                             for x in mine))
        for v in g.values():
            v["complete_run"] = whole
            if v["verdict"] == "PASS" and not whole:
                v["verdict"] = "OPEN"
                v["note"] = "no fault seen in the receipts given; a lane or a task is missing"
            v["scope"] = ("every selected input" if arch == "arm64"
                          else "cross-check: the named, locked, timing and cut-off groups")
        goals[arch] = g
    # ARM64 holds the whole matrix and decides. x86_64 repeats the named, locked, timing and
    # cut-off groups: it can fail a goal, and a goal passes only when it does not contradict ARM64.
    overall = {}
    for name in goals.get("arm64", goals.get("x86_64", {})):
        both = [goals.get(a, {}).get(name, {}).get("verdict", "OPEN") for a in upgrade.ARCHES]
        overall[name] = "FAIL" if "FAIL" in both else "PASS" if both == ["PASS", "PASS"] else "OPEN"
    for key in sorted(set(data.get("arm64", {})) & set(data.get("x86_64", {}))):
        for p in OWN:
            a, b = (data[x][key]["obs"].get((p, "cand")) for x in upgrade.ARCHES)
            if a and b and a["status"] == b["status"] == "scored":
                tables["both", p, "cand"]["n"] += 1
                if (a["payload_exact"], a["accepted"]) != (b["payload_exact"], b["accepted"]):
                    lists["architectures_differ"].append(("both", key, rows[key]["replay_id"], p, a["payload_exact"],
                                                          a["accepted"], b["payload_exact"], b["accepted"]))
    report.update(
        overall=overall, compared_on_both_architectures={p: tables["both", p, "cand"]["n"] for p in OWN},
        goals=goals, locked_rule=dict(verdict=verdicts, contrasts=locked),
        pairs={" ".join(k): dict(v) for k, v in sorted(pairs.items())},
        panel_L={" ".join(k): {name: (sum(v) if name in ("n", "timing_valid", "timely", "exact", "backlog_growing",
                                                         "long_2400S_n", "long_2400S_timely", "long_2400S_untimed")
                                      else dict(p50=pct(v, 0.5), p95=pct(v, 0.95), max=pct(v, 1.0)))
                               for name, v in sorted(val.items())} for k, val in sorted(live.items())},
        delivery_paths={" ".join(k): dict(v) for k, v in sorted(paths.items())},
        counts={k: len(v) for k, v in sorted(lists.items())}, problems=len(problems))
    (out / "report.json").write_text(json.dumps(report, indent=1, sort_keys=True) + "\n")

    def table(name, head, items):
        with (out / name).open("w", newline="") as f:
            w = csv.writer(f)
            w.writerow(head)
            w.writerows(items)

    table("arms.csv", ["arch", "profile", "arm", "group", "n", *FIELDS, "failed", "unscored", "skipped"],
          [[*k, *([""] if len(k) == 3 else []), v["n"], *(v[f] for f in FIELDS), v["failed"], v["unscored"],
            v["skipped"]] for k, v in sorted(((k, v) for k, v in tables.items() if k[0] != "both"), key=lambda x: tuple(map(str, x[0])))])
    table("costs.csv", ["arch", "host", "profile", "arm", "modes", "n", "cpu_per_audio_s_p50", "cpu_per_audio_s_p95",
                        "delay_after_end_s_p50", "delay_after_end_s_p95", "delay_after_end_s_max", "peak_rss_mib_max"],
          [[*k, len(v["cpu_per_audio_s"]), pct(v["cpu_per_audio_s"], .5), pct(v["cpu_per_audio_s"], .95),
            pct(v["finish_delta_s"], .5), pct(v["finish_delta_s"], .95), pct(v["finish_delta_s"], 1),
            (pct(v["rss_kib"], 1) or 0) / 1024] for k, v in sorted(costs.items())])
    table("problems.csv", ["arch", "lane", "task", "kind", "detail"], problems)
    for name, items in sorted(lists.items()):
        table(name + ".csv", ["arch", "input", "replay_id", "..."], items)
    for arch, g in goals.items():
        for name, v in g.items():
            print(arch, v["verdict"], "-", name)
    for name, v in overall.items():
        print("overall", v, "-", name)
    print("locked V/X rule:", verdicts)
    return report


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("output", type=Path)
    ap.add_argument("--lane", nargs=2, action="append", required=True, type=Path, metavar=("BUNDLE", "RECEIPTS"))
    ap.add_argument("--provider", type=Path)
    a = ap.parse_args()
    review(a.lane, a.provider, a.output)

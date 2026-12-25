#!/usr/bin/env python3
"""Rebuild the modem's results files from accepted attempts, and summarize the timings. Standard library only.

    python3 -I merge.py BUNDLE_DIR OUT_DIR DIR [DIR ...]

BUNDLE_DIR is the job's unpacked bundle (plan.json, repeat_ref.jsonl). DIR holds receipts (*.zip, the request's
accepted/ folder) or unpacked attempts (any result.json below it). Every task of the plan must be there exactly once,
and every planned trial exactly once; anything missing, doubled or extra ends the run with an error.

OUT_DIR gets <set>_records.jsonl and <set>_points.jsonl in the format of the modem's results/ (records in seed order
within a point), timing.tsv, and summary.txt. A point that ran as one appc_sim line is that line. A split point is
summed from its parts: every field is exact except payload_ber, which is the parts' figures (three digits each)
weighted by their payload bits, so it can differ by one in the last digit. summary.txt names every such point.
"""
import io, json, statistics, sys, zipfile
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import appc_gate_lib as G

FRAMES = {"US": 1, "VS": 3, "S": 9, "M": 18, "L": 36, "VL": 72}
MASK = (1 << 64) - 1


class MergeError(Exception):
    pass


def payload_length(mode, seed):
    """The payload bytes of one trial, as appc_sim.cpp draws them (dsp.cpp: splitmix64 and xorshift128+)."""
    z = (seed * 7919 + 17) & MASK
    state = []
    for _ in range(2):
        z = (z + 0x9E3779B97F4A7C15) & MASK
        r = ((z ^ (z >> 30)) * 0xBF58476D1CE4E5B9) & MASK
        r = ((r ^ (r >> 27)) * 0x94D049BB133111EB) & MASK
        state.append(r ^ (r >> 31))
    uniform = ((((state[0] + state[1]) & MASK) >> 32) + 0.5) / 4294967296.0
    rate = int(mode.rstrip("USVMLS"))
    block = rate * 12 // 100 * FRAMES[mode[len(str(rate)):]]
    most = max(1, (block * 3 // 2 - 32) // 8)
    return int(most * (0.8 + 0.4 * uniform))


def key(x):
    return x["mode"], x["channel"], x["snr"]


def point_line(point, parts):
    """The point line of a whole point from the (item, row) of its parts, and whether payload_ber is approximate."""
    if len(parts) == 1:
        return parts[0][1]["point"], False
    ps = [json.loads(row["point"]) for _, row in parts]
    total = {k: sum(p[k] for p in ps) for k in ("trials", "detected", "mode_ok", "exact", "clean", "clean_exact", "wrong_pass")}
    bits = [8 * sum(payload_length(item["mode"], item["seed"] + i) for i in range(item["trials"])) for item, _ in parts]
    ber = sum(p["payload_ber"] * b for p, b in zip(ps, bits)) / sum(bits)
    n = total["trials"]
    line = ('{"mode":"%s","channel":"%s","snr_db":%d,"trials":%d,"detected":%d,"mode_ok":%d,"exact":%d,"clean":%d,'
            '"clean_exact":%d,"wrong_pass":%d,"exact_per_1000":%.1f,"wrong_pass_per_1000":%.1f,"payload_ber":%.2e,'
            '"worst_raw_ber_exact":%.4f,"best_raw_ber_failed":%.4f,"seeds":"%d-%d"}') % (
        point["mode"], point["channel"], point["snr"], n, total["detected"], total["mode_ok"], total["exact"],
        total["clean"], total["clean_exact"], total["wrong_pass"], 1000.0 * total["exact"] / n,
        1000.0 * total["wrong_pass"] / n, ber, max(p["worst_raw_ber_exact"] for p in ps),
        min(p["best_raw_ber_failed"] for p in ps), point["seed"], point["seed"] + n - 1)
    return line, ber != 0


def read(dirs):
    """Every result.json under the directories and receipt zips."""
    for base in map(Path, dirs):
        for f in sorted(base.rglob("*.zip")) if base.is_dir() else [base]:
            with zipfile.ZipFile(io.BytesIO(f.read_bytes())) as z:
                if "attempt/result.json" in z.namelist():
                    yield json.loads(z.read("attempt/result.json"))
        for f in sorted(base.rglob("result.json")) if base.is_dir() else []:
            yield json.loads(f.read_bytes())


def collect(plan, results, plan_sha256):
    """{task id: result}, each planned task exactly once."""
    got = {}
    for r in results:
        task = r["task_id"]
        if task not in plan:
            raise MergeError(f"extra task {task}")
        if task in got:
            raise MergeError(f"task {task} is there twice")
        if r["plan_sha256"] != plan_sha256:
            raise MergeError(f"task {task} ran another plan")
        if [x["item"] for x in r["items"]] != plan[task]["items"]:
            raise MergeError(f"task {task}: items differ from the plan")
        got[task] = r
    missing = [t for t in plan if t not in got]
    if missing:
        raise MergeError(f"{len(missing)} tasks are missing, the first {missing[0]}")
    return got


def sets(plan, got):
    """{set: {(mode, channel, snr): [(item, row)]}} in plan order, the smoke task left out."""
    out = {}
    for task, t in plan.items():
        if task == G.SMOKE:
            continue
        for item, row in zip(t["items"], got[task]["items"]):
            if "trials" in item:
                out.setdefault(item["set"], {}).setdefault(key(item), []).append((item, row))
    return out


def rebuild(name, points):
    """(record lines, point lines, approximate points) of one set, checked trial by trial."""
    planned = {key(p): p for p in G.sim_points(name)}
    if set(points) != set(planned):
        raise MergeError(f"{name}: points differ from the plan: {sorted(set(planned) ^ set(points))[:3]}")
    records, lines, approximate = [], [], []
    for k, point in planned.items():
        parts = sorted(points[k], key=lambda x: x[0]["seed"])
        seeds = [item["seed"] + i for item, _ in parts for i in range(item["trials"])]
        if seeds != list(range(point["seed"], point["seed"] + point["trials"])):
            raise MergeError(f"{name} {k}: trials are missing or doubled")
        for item, row in parts:
            found = [(json.loads(l), l) for l in row["records"].splitlines()]
            own = sorted((r["seed"], l) for r, l in found if (r["mode"], r["channel"], r["snr"]) == k)
            numbers = [s for s, _ in own]
            if (len(own) != len(found) or len(set(numbers)) != len(numbers) or len(own) != json.loads(row["point"])["detected"]
                    or any(not item["seed"] <= s < item["seed"] + item["trials"] for s in numbers)):
                raise MergeError(f"{name} {k}: records missing, doubled or extra")
            records += [l for _, l in own]
        line, approx = point_line(point, parts)
        lines.append(line)
        if approx:
            approximate.append("%s %s %s %d" % (name, *k))
    return records, lines, approximate


def compare(records, lines, reference):
    """What differs between the repeated points and the modem's committed held-out set 2."""
    def index(rows):
        out = {}
        for line in rows:
            x = json.loads(line)
            out["record" if "rec" in x else "point", x["mode"], x["channel"], x.get("snr", x.get("snr_db")), x.get("seed")] = x
        return out
    ours, theirs = index(records + lines), index(reference)
    differ = []
    for k in sorted(set(ours) | set(theirs), key=str):
        a, b = ours.get(k), theirs.get(k)
        if a != b:
            fields = "absent here" if a is None else "absent in the reference" if b is None else \
                ",".join(sorted(f for f in set(a) | set(b) if a.get(f) != b.get(f)))
            differ.append("%s %s %s %s seed %s: %s" % (*k, fields))
    return len(theirs), differ


def timings(plan, got):
    rows = ["mode\tchannel\tsnr\tseed\taudio_s\tcpu_s\twall_s\tpeak_kib\tbursts\tclean\tmachine"]
    cells = {}
    for task, t in plan.items():
        if task == G.SMOKE:
            continue
        for item, row in zip(t["items"], got[task]["items"]):
            if "seconds" not in item:
                continue
            audio = json.loads(row["tx"])["seconds"]
            end = json.loads(row["rx"].splitlines()[-1])
            rows.append("\t".join(map(str, (item["mode"], item["channel"], item["snr"], item["seed"], audio, row["cpu_s"],
                                            row["wall_s"], row["peak_kib"], end["bursts"], end["clean"],
                                            got[task]["host"]["machine"]))))
            cells.setdefault((item["mode"], item["channel"], item["snr"]), []).append(
                (row["cpu_s"] / audio, row["wall_s"] / audio, row["peak_kib"]))
    table = ["mode\tchannel\tsnr\truns\tcpu_per_s_median\tcpu_per_s_max\twall_per_s_max\tpeak_mib"]
    for k, v in cells.items():
        table.append("%s\t%s\t%d\t%d\t%.3f\t%.3f\t%.3f\t%.1f" % (*k, len(v), statistics.median(x[0] for x in v),
                     max(x[0] for x in v), max(x[1] for x in v), max(x[2] for x in v) / 1024))
    return rows, table


def main(bundle, out, *dirs):
    bundle, out = Path(bundle), Path(out)
    raw = (bundle / "plan.json").read_bytes()
    plan = json.loads(raw)
    got = collect(plan, read(dirs), G.sha(raw))
    out.mkdir(parents=True, exist_ok=True)
    notes = [f"{len(got)} tasks, modem {got[G.SMOKE]['modem_commit']}"]
    for name, points in sets(plan, got).items():
        records, lines, approximate = rebuild(name, points)
        (out / f"{name}_records.jsonl").write_text("".join(l + "\n" for l in records))
        (out / f"{name}_points.jsonl").write_text("".join(l + "\n" for l in lines))
        trials = sum(json.loads(l)["trials"] for l in lines)
        wrong = sum(json.loads(l)["wrong_pass"] for l in lines)
        notes.append(f"{name}: {len(lines)} points, {trials} trials, {len(records)} detected, {wrong} wrong passes")
        notes += [f"payload_ber approximate (split point): {p}" for p in approximate]
        if name == "repeat":
            n, differ = compare(records, lines, (bundle / "repeat_ref.jsonl").read_text().splitlines())
            notes.append(f"repeat: {n} reference lines, {len(differ)} differ from the modem's committed held-out set 2")
            notes += [f"MISMATCH {d}" for d in differ]
    rows, table = timings(plan, got)
    if len(rows) > 1:
        (out / "timing.tsv").write_text("\n".join(rows) + "\n")
        (out / "timing_summary.tsv").write_text("\n".join(table) + "\n")
        notes.append(f"timing: {len(rows) - 1} measurements, see timing_summary.tsv")
    (out / "summary.txt").write_text("\n".join(notes) + "\n")
    print("\n".join(notes))


if __name__ == "__main__":
    if len(sys.argv) < 4:
        sys.exit(__doc__)
    try:
        main(*sys.argv[1:])
    except MergeError as e:
        sys.exit(f"merge: {e}")

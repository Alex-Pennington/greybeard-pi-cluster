#!/usr/bin/env python3
"""Accept or reject one finished attempt of an Appendix C gate task. Standard library only, read-only.

    /usr/bin/python3 -I verify_gate.py --task-id ID --seed N --attempt-dir DIR --exit CODE

Exit 0 accepts, 1 rejects with the reason on stderr. A valid miss or wrong pass is accepted, and so is a record that
differs from the modem's committed one: this checks that the result is of this task and of the bundle beside this
file (plan, modem commit, three binaries), that its receipt covers it, that it holds the planned items in order, and
that every point line agrees with the record lines recomputed from scratch. The smoke task also has a known answer.
"""
import argparse, json, math, re, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(HERE))
import appc_gate_lib as G

BIN = {name: f"build/{name}" for name in ("appc_sim", "appc_tx", "appc_rx")}
SMOKE_WALL_S = 120
HEX64 = re.compile(r"[0-9a-f]{64}")
KEYS = {"schema", "task_id", "seed", "modem_commit", "plan_sha256", "binaries", "items", "host", "task_wall_s",
        "peak_bound_kib"}
COST = {"cpu_s", "wall_s", "peak_kib", "floor_kib"}
RECORD = {"rec", "mode", "channel", "snr", "seed", "exact", "eom", "min_snr", "max_raw", "max_soft", "pass2",
          "probe_err", "probes", "blocks", "clean", "variant", "settled"}
POINT = {"mode", "channel", "snr_db", "trials", "detected", "mode_ok", "exact", "clean", "clean_exact", "wrong_pass",
         "exact_per_1000", "wrong_pass_per_1000", "payload_ber", "worst_raw_ber_exact", "best_raw_ber_failed", "seeds"}


class Reject(Exception):
    pass


def need(ok, why):
    if not ok:
        raise Reject(why)


def number(v, low=0.0, high=1e9):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and low <= v <= high


def count(v, high=10**9):
    return isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= high


def check_sim(item, row):
    who = f"{item['set']} {item['mode']} {item['channel']} {item['snr']}"
    need(set(row) == {"item", "point", "records"} | COST, f"{who}: keys")
    first, n = item["seed"], item["trials"]
    records, seen = [], set()
    for line in row["records"].splitlines():
        r = json.loads(line)
        need(set(r) == RECORD and r["rec"] == 1, f"{who}: record fields")
        need((r["mode"], r["channel"], r["snr"]) == (item["mode"], item["channel"], item["snr"]), f"{who}: another point's record")
        need(count(r["seed"]) and first <= r["seed"] < first + n and r["seed"] not in seen, f"{who}: record seed")
        seen.add(r["seed"])
        need(all(r[k] in (0, 1) for k in ("exact", "eom", "clean", "pass2", "settled")), f"{who}: record flags")
        need(all(number(r[k]) for k in ("max_raw", "max_soft")) and number(r["min_snr"], -1e3, 1e3)
             and all(count(r[k]) for k in ("probe_err", "probes", "blocks", "variant")), f"{who}: record numbers")
        need(not r["exact"] or r["eom"], f"{who}: exact without EOM")
        records.append(r)
    p = json.loads(row["point"])
    need(set(p) == POINT, f"{who}: point fields")
    need((p["mode"], p["channel"], p["snr_db"]) == (item["mode"], item["channel"], item["snr"]), f"{who}: another point")
    need(p["trials"] == n and p["seeds"] == f"{first}-{first + n - 1}", f"{who}: trials and seeds")
    need(p["detected"] == len(records) <= n, f"{who}: detected does not match the records")
    need(count(p["mode_ok"]) and p["mode_ok"] <= len(records), f"{who}: mode_ok")
    exact = [r for r in records if r["exact"]]
    want = dict(exact=len(exact), clean=sum(r["clean"] for r in records), clean_exact=sum(r["clean"] for r in exact),
                wrong_pass=sum(r["clean"] for r in records if not r["exact"]))
    for k, v in want.items():
        need(p[k] == v, f"{who}: {k} does not match the records")
    need(f'"exact_per_1000":{1000.0 * len(exact) / n:.1f},"wrong_pass_per_1000":{1000.0 * want["wrong_pass"] / n:.1f},'
         in row["point"], f"{who}: per-1000 figures")
    worst = max([r["max_raw"] for r in exact], default=0.0)
    best = min([r["max_raw"] for r in records if not r["exact"]] + [1.0])
    need(abs(p["worst_raw_ber_exact"] - worst) < 0.000101 and abs(p["best_raw_ber_failed"] - best) < 0.000101,
         f"{who}: raw BER bounds do not match the records")
    need(number(p["payload_ber"], 0, 1) and (len(exact) < n or p["payload_ber"] == 0), f"{who}: payload_ber")


def check_timing(item, row):
    who = f"timing {item['mode']} {item['channel']} {item['snr']} {item['seed']}"
    need(set(row) == {"item", "tx", "audio_sha256", "rx"} | COST, f"{who}: keys")
    need(HEX64.fullmatch(row["audio_sha256"]), f"{who}: audio digest")
    tx = json.loads(row["tx"])
    need(tx["type"] == "tx" and tx["mode"] == item["mode"] and tx["bytes"] == G.payload_bytes(item), f"{who}: signal")
    need(number(tx["seconds"], item["seconds"], 2 * item["seconds"] + 30), f"{who}: audio length")
    lines = [json.loads(line) for line in row["rx"].splitlines()]
    need(lines and lines[-1]["type"] == "summary" and all(b["type"] == "burst" for b in lines[:-1]), f"{who}: receiver output")
    end = lines[-1]
    need(end["sample_rate"] == G.OUT_RATE and abs(end["duration_s"] - tx["seconds"]) < 0.01, f"{who}: another signal")
    need(end["bursts"] == len(lines) - 1 and end["clean"] == sum(b["clean"] for b in lines[:-1]), f"{who}: burst count")
    need(number(row["cpu_s"], 0.001) and number(row["wall_s"], 0.001) and count(row["peak_kib"])
         and count(row["floor_kib"]), f"{who}: cost")
    return lines


def verify(a):
    need(a.exit == 0, f"exit {a.exit}: no result")
    attempt = Path(a.attempt_dir)
    for name in ("result.json", "receipt.sha256"):
        f = attempt / name
        need(f.is_file() and not f.is_symlink(), f"{name} is missing")
    raw = (attempt / "result.json").read_bytes()
    need(len(raw) < 4 << 20, "result.json is too large")
    need((attempt / "receipt.sha256").read_text() == G.sha(raw) + "\n", "the receipt does not cover result.json")

    def refuse(name):
        raise Reject(f"result.json holds {name}")
    r = json.loads(raw, parse_constant=refuse)
    need(isinstance(r, dict) and set(r) == KEYS, "result.json has other keys")
    need(raw == G.encode(r), "result.json is not in canonical form")
    plan_raw = (HERE / "plan.json").read_bytes()
    plan = json.loads(plan_raw)
    need(a.task_id in plan, "the task is not in the plan")
    task = plan[a.task_id]
    need(G.task_seed(task) == a.seed, "the seed is not the task's")
    want = dict(schema=G.SCHEMA, task_id=a.task_id, seed=a.seed, plan_sha256=G.sha(plan_raw),
                modem_commit=(HERE / "modem_commit.txt").read_text().strip(),
                binaries={k: G.sha((HERE / v).read_bytes()) for k, v in BIN.items()})
    for k, v in want.items():
        need(r[k] == v, f"{k} is not this task's or this bundle's")
    need(number(r["task_wall_s"]) and count(r["peak_bound_kib"]) and isinstance(r["host"], dict), "host, memory and wall time")
    rows = r["items"]
    need(isinstance(rows, list) and [x.get("item") for x in rows if isinstance(x, dict)] == task["items"],
         "the items are not the planned ones, in order")
    heard = []
    for item, row in zip(task["items"], rows):
        if "seconds" in item:
            heard = check_timing(item, row)
        else:
            check_sim(item, row)
    if a.task_id == G.SMOKE:
        # A board slower than the job file's limits assume fails here, so the other tasks are not handed out.
        need(r["task_wall_s"] <= SMOKE_WALL_S, f"smoke: {r['task_wall_s']} s is over {SMOKE_WALL_S} s; the job's time limits do not hold")
        p = json.loads(rows[0]["point"])
        need(p["detected"] == p["exact"] == p["clean"] == p["trials"] == 2, "smoke: the simulation point is not exact and clean")
        need(len(heard) == 2 and heard[0]["mode"] == "3200S" and heard[0]["eom"] and heard[0]["clean"],
             "smoke: appc_rx did not decode one clean burst")


def main(argv):
    p = argparse.ArgumentParser()
    p.add_argument("--task-id", required=True)
    p.add_argument("--attempt-dir", required=True)
    p.add_argument("--seed", required=True, type=int)
    p.add_argument("--exit", required=True, type=int)
    a = p.parse_args(argv)
    try:
        verify(a)
    except Reject as e:
        print(f"reject: {e}", file=sys.stderr)
        return 1
    except (ValueError, KeyError, TypeError, OSError, AttributeError, IndexError) as e:
        print(f"reject: malformed result ({type(e).__name__}: {e})", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

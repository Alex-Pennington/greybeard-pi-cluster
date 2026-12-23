#!/usr/bin/env python3
"""Accept or reject one finished receiver-timing attempt. Standard library only, read-only.

    /usr/bin/python3 -I verify_timing.py --task-id ID --row ROW --channel clean|poor --seconds S --seed N
                                         --guard-mib M --attempt-dir DIR --exit CODE [--smoke ID]

Exit 0 accepts, 1 rejects with the reason on stderr. A measurement is accepted whatever the receiver decoded; this
checks that it belongs to the task and to the bundle beside this file: task parameters, modem commit, the SHA-256 of
the receiver binary, the host's architecture, and that timing.json agrees with the runner's own record. The smoke
task also has a known answer: a clean signal must decode without an error.
"""
import argparse, hashlib, json, math, re, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
RECEIVERS = {"m110_lan": "build/bM/bin/m110_lan", "appc_rx": "build/dsp/appc_rx", "m110d_rx": "build/bM/bin/m110d_rx"}
MACHINES = {62: "x86_64", 183: "aarch64"}
HEX64 = re.compile(r"[0-9a-f]{64}")


class Reject(Exception):
    pass


def need(ok, why):
    if not ok:
        raise Reject(why)


def positive(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v > 0


def count(v):
    return isinstance(v, int) and not isinstance(v, bool) and v >= 0


def family(row):
    return "appc_rx" if "-C-" in row else "m110d_rx" if "-D-" in row else "m110_lan"


def load(path):
    def refuse(name):
        raise Reject(f"{path.name} holds {name}")
    need(path.is_file() and not path.is_symlink(), f"{path.name} is missing")
    data = json.loads(path.read_text(), parse_constant=refuse)
    need(isinstance(data, dict), f"{path.name} is not an object")
    return data


def close(a, b):
    return abs(a - b) <= 0.01


def verify(a):
    need(a.exit == 0, f"exit {a.exit}: no measurement")
    attempt = Path(a.attempt_dir)
    t = load(attempt / "timing.json")
    want = dict(schema="receiver-timing/1", task_id=a.task_id, row=a.row, channel=a.channel, seconds=a.seconds, seed=a.seed,
                guard_mib=a.guard_mib, modem_commit=(HERE / "modem_commit.txt").read_text().strip(), receiver=family(a.row))
    for key, value in want.items():
        need(type(t.get(key)) is type(value) and t[key] == value, f"{key} {t.get(key)!r} is not {value!r}")
    binary = (HERE / RECEIVERS[t["receiver"]]).read_bytes()
    need(t.get("receiver_sha256") == hashlib.sha256(binary).hexdigest(), "receiver_sha256 is not the bundled receiver's")
    machine = MACHINES[int.from_bytes(binary[18:20], "little")]
    need((t.get("host") or {}).get("machine") == machine, f"host is not {machine}")

    runs = t.get("receiver_runs")
    need(isinstance(runs, list) and runs, "no receiver run")
    for r in runs:
        need(r["tool"] == t["receiver"], f"a run of {r['tool']!r}")
        need(positive(r["cpu_s"]) and positive(r["wall_s"]) and positive(r["peak_mib"]), "a run without time or memory")
        need(r["cpu_s"] <= r["wall_s"] * 1.05 + 1, "more processor time than one CPU gives")
        need(r["peak_source"] in ("maxrss", "vmhwm", "upper-bound"), "peak_source")
    need(close(t["cpu_s"], sum(r["cpu_s"] for r in runs)) and close(t["wall_s"], sum(r["wall_s"] for r in runs))
         and t["peak_mib"] == max(r["peak_mib"] for r in runs), "the totals are not those of the receiver runs")

    records = sorted((attempt / "records").glob("*")) if (attempt / "records").is_dir() else []
    if t.get("outcome") == "receiver-failed":
        need(not records, "a failed receiver with a runner record")
        need(any(r["exit"] != 0 for r in runs) and t.get("bit_exact") is False, "a failed receiver that ended well")
    else:
        need(t.get("outcome") == "decoded" and len(records) == 1, "expected exactly one runner record")
        r = load(records[0])
        need(r.get("row_id") == a.row and r.get("rx_path") == "stream", "the runner's record is of another row or path")
        need(r["modem"]["commit"] == want["modem_commit"], "the runner's record is of another modem commit")
        need(r["seeds"]["data"] == a.seed and r["seeds"]["channel"] == (None if a.channel == "clean" else a.seed),
             "the runner's record has other seeds")
        need((r.get("precheck") is not None) == (a.channel == "clean"), "the runner's record is of another channel")
        need(r["bits_sent"] == r["rate_bps"] * a.seconds // 8 * 8, "the runner's record has another length")
        need(positive(t["signal_s"]) and t["signal_s"] == r["duration"]["signal_s"] and t["signal_s"] >= a.seconds, "signal_s")
        for mine, theirs in (("bits", r["bits_sent"]), ("bit_errors", r["bit_errors"]), ("acquired", r["receiver"]["acquired"]),
                             ("received_sha256", r["received_sha256"])):
            need(t[mine] == theirs, f"{mine} differs from the runner's record")
        need(count(t["bit_errors"]) and HEX64.fullmatch(t["received_sha256"]), "bit_errors or received_sha256")
        al = r["alignment"]
        exact = r["receiver"]["acquired"] is True and r["bit_errors"] == al["missing_bits"] == al["extra_bits"] == 0
        need(t["bit_exact"] is exact, "bit_exact differs from the runner's record")
    need(a.task_id != a.smoke or t["bit_exact"] is True, "the smoke task did not decode its clean signal without error")
    return f"accept: {a.task_id} {t['outcome']} cpu={t['cpu_s']}s peak={t['peak_mib']}MiB bit_exact={t['bit_exact']}"


def main(argv):
    p = argparse.ArgumentParser()
    for name in ("--task-id", "--row", "--channel", "--attempt-dir"):
        p.add_argument(name, required=True)
    for name in ("--seconds", "--seed", "--guard-mib", "--exit"):
        p.add_argument(name, required=True, type=int)
    p.add_argument("--smoke")
    a = p.parse_args(argv)
    try:
        print(verify(a))
    except Reject as e:
        print(f"reject: {a.task_id}: {e}", file=sys.stderr)
        return 1
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        print(f"reject: {a.task_id}: malformed input ({type(e).__name__}: {e})", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

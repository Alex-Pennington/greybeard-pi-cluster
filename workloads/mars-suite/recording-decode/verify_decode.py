#!/usr/bin/env python3
"""Accept or reject one finished demonstration attempt. Standard library only, read-only. Runs from the bundle's root.

    python3 -I verify_decode.py --task-id ID --mode M --seed N --attempt-dir DIR --exit CODE [--smoke ID]

Exit 0 accepts, 1 rejects with the reason on stderr. A decode is accepted whatever it found. This checks that the
records are of this task and of the bundle beside this file, and counts again: it makes the known data from its seeds,
compares it with the received bits in the record and requires every count to be the same. The smoke task must also have
decoded all four bursts without an error.
"""
import argparse, hashlib, json, math, re, sys
sys.dont_write_bytecode = True
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import modes, record

MACHINES = {62: "x86_64", 183: "aarch64"}
TOOL = {"serial": "m110_lan", "appc": "appc_rx", "appd": "m110d_rx"}
FILES = {"clean.txt", "noisy.txt", "demo.json"}


def need(ok, why):
    if not ok:
        raise record.BadRecord(why)


def number(text, low, high=math.inf):
    v = float(text)
    return math.isfinite(v) and low <= v <= high


def verify(a):
    need(a.exit == 0, f"exit {a.exit}: no records")
    attempt = Path(a.attempt_dir)
    for name in FILES:
        need((attempt / name).is_file() and not (attempt / name).is_symlink(), f"{name} is missing")
    demo = json.loads((attempt / "demo.json").read_text())
    row, req = modes.requirement(a.mode, HERE / "conformance" / "tables")
    want = dict(task_id=a.task_id, mode=a.mode, seed=a.seed, requirement_row=row, requirement_db=req,
                snr_db=req + modes.ABOVE_DB, offset_hz=modes.OFFSET_HZ, clock_ppm=modes.CLOCK_PPM, gain_db=0)
    for key, value in want.items():
        need(demo.get(key) == value, f"demo.json: {key} {demo.get(key)!r} is not {value!r}")
    kind = modes.receiver(a.mode)
    binary = (HERE / record.RECEIVERS[kind]).read_bytes()
    head = dict(task_id=a.task_id, receiver=TOOL[kind], receiver_sha256=hashlib.sha256(binary).hexdigest(),
                modem_commit=(HERE / "modem_commit.txt").read_text().strip(), expected_mode=modes.tool_name(a.mode),
                machine=MACHINES[int.from_bytes(binary[18:20], "little")])
    said = []
    for name, plan in modes.plan(a.mode, a.seed).items():
        facts = record.read((attempt / (name + ".txt")).read_text())
        for key, value in dict(head, segment=name, known=plan["known"]).items():
            need(facts[key] == value, f"{name}: {key} is not {str(value)[:80]}")
        made = demo["segments"][name]
        need(re.fullmatch(r"[0-9a-f]{64}", facts["input_sha256"]) and facts["input_sha256"] == made["sha256"],
             f"{name}: the record is of another recording than demo.json")
        length = float(facts["length_s"])
        need(length == made["length_s"] and number(facts["signal_s"], 1, length), f"{name}: length_s or signal_s")
        need(number(facts["cpu_s"], 0.001, 36000) and number(facts["peak_mib"], 1, 4096)
             and facts["peak_source"] in ("maxrss", "vmhwm", "upper-bound"), f"{name}: processor time or memory")
        for b in facts["bursts"]:
            times = [float(b[k]) for k in ("start_s", "end_s") if b[k] != "unknown"]
            need(b["eom"] in ("yes", "no") and b["rx"] and times == sorted(times) and all(0 <= t <= length + 3 for t in times),
                 f"{name}: a burst's times, EOM or quality lines")
        need(a.task_id != a.smoke or record.exact(facts), f"{name}: the smoke task did not decode without an error")
        c = record.counts(facts)
        said.append("%s %d/%d bursts, %d of %d bits wrong, %d missing" % (name, c["found"], c["sent_bursts"], c["wrong"],
                                                                       c["sent"], c["missing"]))
    return f"accept: {a.task_id}: " + "; ".join(said)


def main(argv):
    p = argparse.ArgumentParser()
    for name in ("--task-id", "--mode", "--attempt-dir"):
        p.add_argument(name, required=True)
    for name in ("--seed", "--exit"):
        p.add_argument(name, required=True, type=int)
    p.add_argument("--smoke")
    a = p.parse_args(argv)
    try:
        print(verify(a))
    except record.BadRecord as e:
        print(f"reject: {a.task_id}: {e}", file=sys.stderr)
        return 1
    except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError) as e:
        print(f"reject: {a.task_id}: malformed input ({type(e).__name__}: {e})", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

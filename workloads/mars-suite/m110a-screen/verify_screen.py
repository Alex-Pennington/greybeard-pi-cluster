#!/usr/bin/env python3
"""Accept or reject one finished screening attempt. Standard library only, read-only.

    /usr/bin/python3 -I verify_screen.py --task-id ID --seed N --attempt-dir DIR --exit CODE

Exit 0 accepts, 1 rejects with the reason on stderr. A valid miss is accepted: this checks that the result is
of this task and of the bundle beside this file (plan, modem commit, patch, the four binaries), that its
receipt covers it, that it holds exactly the planned observations in order, and that every `exact` agrees
with the delivered bytes' digest and length. The smoke task also has a known answer: a clean 64-byte 2400S
message, exact in every cell, the study cells showing their equalizer's marker, in at most 110 s.
"""
import argparse, json, math, re, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(HERE))
import screen_lib as S

BIN = {"modem_tx_wav": "build/bM/bin/modem_tx_wav", "m110a_rx": "build/bM/bin/m110a_rx",
       "m110_lan": "build/bM/bin/m110_lan", "m110d_chan": "build/conformance/m110d_chan"}
SMOKE_WALL_S = 110
HEX64 = re.compile(r"[0-9a-f]{64}")
KEYS = {"schema", "design", "task_id", "seed", "input", "modem_commit", "patch_sha256", "plan_sha256", "binaries",
        "payload_sha256", "signal", "observations", "host", "task_wall_s", "peak_bound_kib"}


class Reject(Exception):
    pass


def need(ok, why):
    if not ok:
        raise Reject(why)


def number(v, low=0.0, high=1e7):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and low <= v <= high


def count(v, high=10**9):
    return isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= high


def verify(a):
    need(a.exit == 0, f"exit {a.exit}: no result")
    attempt = Path(a.attempt_dir)
    for name in ("result.json", "receipt.sha256"):
        f = attempt / name
        need(f.is_file() and not f.is_symlink(), f"{name} is missing")
    raw = (attempt / "result.json").read_bytes()
    need(len(raw) < 1 << 20, "result.json is too large")
    need((attempt / "receipt.sha256").read_text() == S.sha(raw) + "\n", "the receipt does not cover result.json")

    def refuse(name):
        raise Reject(f"result.json holds {name}")
    r = json.loads(raw, parse_constant=refuse)
    need(isinstance(r, dict) and set(r) == KEYS, "result.json has other keys")
    need(raw == S.encode(r), "result.json is not in canonical form")
    plan_raw = (HERE / "plan.json").read_bytes()
    plan = json.loads(plan_raw)
    need(a.task_id in plan, "the task is not in the plan")
    t = plan[a.task_id]
    msg = S.payload(t["payload_seed"], t["bytes"])
    want = dict(schema=S.SCHEMA, design=S.DESIGN, task_id=a.task_id, seed=a.seed, input=t["input"],
                modem_commit=(HERE / "modem_commit.txt").read_text().strip(),
                patch_sha256=S.sha((HERE / "modem.patch").read_bytes()), plan_sha256=S.sha(plan_raw),
                binaries={k: S.sha((HERE / p).read_bytes()) for k, p in BIN.items()}, payload_sha256=S.sha(msg))
    need(t["channel_seed"] == a.seed, "the seed is not the task's")
    for k, v in want.items():
        need(r[k] == v, f"{k} is not this task's or this bundle's")
    sig = r["signal"]
    need(isinstance(sig, dict) and all(isinstance(sig.get(k), str) and HEX64.fullmatch(sig[k])
                                       for k in ("clean_sha256", "audio_sha256")), "signal digests")
    need(count(sig.get("frames"), 180 * 48000) and sig["frames"] > 0 and number(sig.get("audio_s"), 0.1, 180)
         and abs(sig["audio_s"] - sig["frames"] / 48000) < 0.001, "signal length")
    need((sig["clean_sha256"] == sig["audio_sha256"]) == (t["kind"] == "clean"), "clean and channel audio")
    need(("channel" in sig) == (t["kind"] != "clean"), "channel record")
    if t["kind"] != "clean":
        ch = sig["channel"]
        need(isinstance(ch, dict) and ch.get("paths") == ("2" if t["kind"] == "fading" else "0")
             and number(float(ch.get("snr_db", "nan")), -30, 60) and float(ch["snr_db"]) == t["snr_db"], "channel settings")
    need(number(r["task_wall_s"]) and count(r["peak_bound_kib"]) and isinstance(r["host"], dict), "host, memory and wall time")
    obs = r["observations"]
    need(isinstance(obs, list) and [[o.get("profile"), o.get("cell")] for o in obs if isinstance(o, dict)]
         == t["observations"], "the observations are not the planned ones, in order")
    for o in obs:
        who = f"{o['profile']} {o['cell']}"
        need(isinstance(o.get("delivered_sha256"), str) and HEX64.fullmatch(o["delivered_sha256"])
             and count(o.get("delivered_bytes"), 1 << 20), f"{who}: delivery")
        need(isinstance(o.get("exact"), bool) and
             o["exact"] == (o["delivered_sha256"] == S.sha(msg) and o["delivered_bytes"] == len(msg)), f"{who}: exact")
        need((o["delivered_bytes"] == 0) == (o["delivered_sha256"] == S.sha(b"")), f"{who}: empty delivery")
        need(number(o.get("cpu_s")) and number(o.get("wall_s")) and count(o.get("peak_kib")) and count(o.get("messages"), 10**4),
             f"{who}: cost")
        need(isinstance(o.get("complete"), bool) and o.get("accepted") in (True, False, None)
             and (o.get("quality") is None or number(o["quality"], -1e6, 1e6))
             and (o.get("mode") is None or isinstance(o["mode"], str) and re.fullmatch(r"[A-Za-z0-9]{2,8}", o["mode"])),
             f"{who}: verdict fields")
        need(isinstance(o.get("markers"), list) and all(isinstance(m, str) and re.fullmatch(r"\w+ \d+ \d+", m)
                                                        for m in o["markers"]) and count(o.get("fallbacks")), f"{who}: markers")
        need(o["cell"] != "stock" or not o["markers"], f"{who}: a stock receiver shows a study marker")
    if a.task_id == S.SMOKE:
        # The job file's timeout assumes a board is at most 8 times slower than the CI runner, which ran this task
        # in 13.7 s. A slower board fails the smoke task here, so the other tasks are not handed out.
        need(r["task_wall_s"] <= SMOKE_WALL_S, f"smoke: {r['task_wall_s']} s is over {SMOKE_WALL_S} s; the job's time limits do not hold")
        for o in obs:
            who = f"{o['profile']} {o['cell']}"
            need(o["exact"] and o["complete"] and o["mode"] == "2400S", f"smoke: {who} is not exact")
            if o["cell"] != "stock":
                need(o["markers"] == [("file" if o["profile"] == "MF" else "block") + " 2400 30"] and o["fallbacks"] == 0,
                     f"smoke: {who} did not run the short-interleaver equalizer")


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
    except (ValueError, KeyError, TypeError, OSError, AttributeError) as e:
        print(f"reject: malformed result ({type(e).__name__}: {e})", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

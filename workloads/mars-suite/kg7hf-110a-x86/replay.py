"""Offline x86_64 matrix task and independent receipt checks."""
import csv
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import re
import runpy
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parent
packet = runpy.run_path(str(ROOT / "packet.py"))
require = packet["require"]
SMOKE = "B-2400S-poor-+16-70000"
CHANNELS = {"signal_lab": "signal_lab_render", "hfchansim": "hfchansim", "pathsim": "pathsim_chain"}
CORE = "base stratum label mode rate interleave condition delay_ms spread_hz target_snr_db seed tx sim payload_sha256"


def references(base, seed):
    with (ROOT / "cases.csv").open() as f:
        rows = [r for r in csv.DictReader(f) if r["base"] == base]
    require(len(rows) == 6 and all(r["seed"] == seed for r in rows), "unknown base or wrong seed")
    return {r["replay_id"]: r for r in rows}


def check_log(log, row, payload):
    calls = re.findall(r"^\$ (\w+) .*?\nexit (\d+) seconds ", log, re.M)
    require([c[0] for c in calls] == [CHANNELS[row["sim"]], "m110_app_decode", "stream_vs_whole"]
            and calls[0][1] == "0" and "--profile" not in log, "tools or channel exit")
    stats, _ = packet["kg7hf"](log, int(calls[1][1]), payload)
    require(all(row["paul_" + k] == v for k, v in stats.items())
            and row["paul_hex"] == packet["fields"](log, "payload_hex", stats["acquired"]).get("payload_hex", ""),
            "KG7HF log mismatch")
    s = packet["fields"](log, "file")
    require(s["file"] == "rx.wav" and s["same"] in ("0", "1")
            and int(calls[2][1]) == 1 - int(s["same"]) and math.isfinite(float(s["whole_q"])),
            "Greybeard summary")
    for key in "whole_exact stream_exact whole_bytes stream_bytes whole_eom stream_eom whole_ok stream_ok same mode whole_q".split():
        require(str(row["alex_" + key]) == s[key], "Greybeard log mismatch " + key)
    for mode in ("whole", "stream"):
        require(all(s[mode + k] in ("0", "1") for k in ("_exact", "_ok", "_eom"))
                and int(s[mode + "_bytes"]) >= 0, "Greybeard fields")
        if s[mode + "_exact"] == "1":
            require(int(s[mode + "_bytes"]) == len(payload)
                    and s[mode + "_hash"] == packet["receiver_hash"](payload), "Greybeard payload")


def verify(out, refs):
    rows = [json.loads(line) for line in (out / "records.jsonl").read_text().splitlines()]
    require(len(rows) == 6 and {r["replay_id"] for r in rows} == set(refs), "missing or duplicate arm")
    for r in rows:
        key = r["replay_id"]
        ref = refs[key]
        require(ref.keys() <= r.keys() and "runner_error" not in r
                and all(r[k] == "ok" for k in ("render_status", "paul_status", "alex_status"))
                and all(str(r[k] if r[k] is not None else "") == ref[k] for k in CORE.split()),
                "invalid record " + key)
        payload = (ROOT / "design/payloads" / (ref["payload_sha256"] + ".bin")).read_bytes()
        require(hashlib.sha256(payload).hexdigest() == ref["payload_sha256"], "payload digest")
        for field in ("clean16_sha256", "render_sha256"):
            require(re.fullmatch("[0-9a-f]{64}", r[field]), "invalid digest")
        check_log((out / (key + ".log")).read_text(), r, payload)
        if ref["base"] == SMOKE:
            require((r["paul_exact"], r["alex_whole_exact"], r["alex_stream_exact"]) == (1, 0, 0),
                    "smoke verdict")


def run(base, out, scratch, refs):
    require(platform.machine() == "x86_64" and sys.platform == "linux", "requires Linux x86_64")
    work = scratch / "run"
    shutil.copytree(ROOT / "design", work)
    subprocess.run([sys.executable, "-I", "-B", ROOT / "matrix.py", "run", "--tools", ROOT / "bin",
                    "--out", work, "--select", base, "--jobs", "1"], check=True,
                   env=dict(os.environ, OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1"))
    rows = [json.loads(s) for s in (work / "records.jsonl").read_text().splitlines()]
    for r in rows:
        key = r["replay_id"]
        require(key in refs and r["payload_sha256"] == refs[key]["payload_sha256"], "wrong case")
        case = work / "cases" / key
        clean = r["tx"] + "-" + r["mode"] + "-" + r["payload_sha256"][:16]
        require(r["clean_key"] == clean and r["tx"] == refs[key]["tx"] and r["mode"] == refs[key]["mode"],
                "wrong clean key")
        for path, field in ((case / "rx.wav", "render_sha256"), (case / "payload.bin", "payload_sha256"),
                            (work / "clean" / clean / "clean16.wav", "clean16_sha256")):
            require(packet["digest"](path) == r[field], "input hash mismatch")
        shutil.copyfile(case / "tools.log", out / (key + ".log"))
    shutil.copyfile(work / "records.jsonl", out / "records.jsonl")
    verify(out, refs)


if __name__ == "__main__":
    action, base, seed, dest, arg = sys.argv[1:]
    refs = references(base, seed)
    if action == "run":
        run(base, Path(dest), Path(arg), refs)
    else:
        require(action == "verify" and arg == "0", "worker exit")
        verify(Path(dest), refs)

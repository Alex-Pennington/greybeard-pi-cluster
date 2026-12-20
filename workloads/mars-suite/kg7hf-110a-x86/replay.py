"""Offline x86_64 matrix task and independent receipt checks."""
import csv
import hashlib
import io
import json
import math
import os
from pathlib import Path
import platform
import re
import runpy
import shutil
import sys
import zipfile

ROOT = Path(__file__).resolve().parent
packet = runpy.run_path(str(ROOT / "packet.py"))
require = packet["require"]
SMOKE = "B-2400S-poor-+16-70000"
CHANNELS = {"signal_lab": "signal_lab_render", "hfchansim": "hfchansim", "pathsim": "pathsim_chain"}
CORE = "base stratum label mode rate interleave condition delay_ms spread_hz target_snr_db seed tx sim payload_sha256"
NUMPY = json.loads((ROOT / "numpy.json").read_text())


def load_runtime(scratch):
    """Import the exact CPython 3.12 wheel in this attempt, independently of site-packages."""
    require(sys.platform == "linux" and platform.machine() == "x86_64"
            and sys.implementation.name == "cpython" and sys.version_info[:2] == (3, 12)
            and sys.flags.isolated, "requires python3.12 -I on Linux x86_64")
    wheel = (ROOT / "numpy.whl").read_bytes()
    require(hashlib.sha256(wheel).hexdigest() == NUMPY["numpy_wheel_sha256"], "NumPy wheel hash")
    lib = (scratch / "pylib").resolve()
    lib.mkdir()
    with zipfile.ZipFile(io.BytesIO(wheel)) as z:
        z.extractall(lib)
    os.environ.update(OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1", MKL_NUM_THREADS="1")
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(lib))
    import numpy as np
    require(Path(np.__file__).resolve() == lib / "numpy/__init__.py"
            and np.__version__ == NUMPY["numpy_version"], "wrong NumPy import")
    models = {line.split(":", 1)[1].strip() for line in Path("/proc/cpuinfo").read_text().splitlines()
              if line.startswith("model name") and ":" in line}
    require(len(models) == 1 and all(models), "missing or ambiguous CPU model")
    return dict(numpy_version=np.__version__, numpy_wheel_sha256=NUMPY["numpy_wheel_sha256"],
                python_version=platform.python_version(), cpu_model=models.pop())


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
    cpu, python = rows[0]["cpu_model"], rows[0]["python_version"]
    require(re.fullmatch(r"[ -~]{1,192}", cpu) and cpu.strip()
            and re.fullmatch(r"3\.12\.\d+", python), "invalid worker runtime")
    for r in rows:
        key = r["replay_id"]
        ref = refs[key]
        require(r["cpu_model"] == cpu and r["python_version"] == python
                and all(r[k] == v for k, v in NUMPY.items()), "worker runtime mismatch")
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
    runtime = load_runtime(scratch)
    work = scratch / "run"
    shutil.copytree(ROOT / "design", work)
    # copytree also copies the mode from a potentially read-only bundle.
    work.chmod(0o700)
    # Run the unmodified script in the interpreter that just verified and imported NumPy.
    original = sys.argv
    try:
        sys.argv = [str(ROOT / "matrix.py"), "run", "--tools", str(ROOT / "bin"),
                    "--out", str(work), "--select", base, "--jobs", "1"]
        runpy.run_path(sys.argv[0], run_name="__main__")
    finally:
        sys.argv = original
    rows = [json.loads(s) for s in (work / "records.jsonl").read_text().splitlines()]
    for r in rows:
        key = r["replay_id"]
        require(key in refs and r["payload_sha256"] == refs[key]["payload_sha256"], "wrong case")
        case = work / "cases" / key
        if (case / "tools.log").is_file():
            shutil.copyfile(case / "tools.log", out / (key + ".log"))
        require(r.get("render_status") == "ok" and "runner_error" not in r,
                f"{key}: {r.get('runner_error') or r.get('render_error') or 'invalid render'}")
        clean = r["tx"] + "-" + r["mode"] + "-" + r["payload_sha256"][:16]
        require(r["clean_key"] == clean and r["tx"] == refs[key]["tx"] and r["mode"] == refs[key]["mode"],
                "wrong clean key")
        for path, field in ((case / "rx.wav", "render_sha256"), (case / "payload.bin", "payload_sha256"),
                            (work / "clean" / clean / "clean16.wav", "clean16_sha256")):
            require(packet["digest"](path) == r[field], "input hash mismatch")
    with (out / "records.jsonl").open("x") as records:
        for row in rows:
            print(json.dumps(row | runtime), file=records)
    verify(out, refs)


if __name__ == "__main__":
    action, base, seed, dest, arg = sys.argv[1:]
    refs = references(base, seed)
    if action == "run":
        run(base, Path(dest), Path(arg), refs)
    else:
        require(action == "verify" and arg == "0", "worker exit")
        verify(Path(dest), refs)

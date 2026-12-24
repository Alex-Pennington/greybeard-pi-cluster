"""TEMPORARY: a synthetic recording from the real transmitters through cut, pack and decode. e2e_tmp.py ARCH BUNDLE_DIR WORK"""
import hashlib, json, os, threading, resource, subprocess, sys, time, zipfile
from pathlib import Path
HERE = Path(__file__).resolve().parent
arch, B, W = sys.argv[1], Path(sys.argv[2]).resolve(), Path(sys.argv[3]).resolve()
W.mkdir(parents=True)
sys.path[:0] = [str(HERE), str(B / "conformance"), str(B / "pylib"), str(B)]
import numpy as np, runner_lib as R, record, wave
sys.path.insert(0, str(HERE)); import test_cut
FS = 48000; t = R.Tools(B / "build")

def burst(receiver, mode, seed, size):
    (W / "in.bin").write_bytes(record.known_bytes(seed, size))
    tx, sig = W / "tx.wav", W / "sig.wav"
    if receiver == "serial": cmd = [t.require("modem_tx_wav"), "--mode", mode, W / "in.bin", tx]
    elif receiver == "appc": cmd = [t.require("appc_tx"), "--mode", mode, "--out-rate", 9600, "--in", W / "in.bin", "--out", tx]
    else: cmd = [t.require("m110d_tx"), "--wid", mode[1:-1], "--interleaver", mode[-1].lower(), "--rate", 9600, "--in", W / "in.bin", "-o", tx]
    r = R._run(cmd); assert r.returncode == 0, r.stderr
    R.convert_wav(tx, sig, FS); w = R.Wav(sig); x = w.read(0, w.n); on = np.flatnonzero(x)
    return x[on[0]:on[-1] + 1].astype(float)

plan = [("serial", "600S", 11, 900), ("appc", "3200S", 12, 4000), ("appd", "D3S", 13, 600), ("serial", "2400S", 14, 3600), ("serial", "75S", 15, 100), ("appd", "D3S", 16, 9000), ("serial", "300S", 17, 9000)]
parts, at, sent, truth = [np.zeros(5 * FS)], 5.0, [], []
for i, (rx, mode, seed, size) in enumerate(plan):
    x = burst(rx, mode, seed, size); n = len(x) / FS
    sent.append(dict(start=round(at + (2, -2, 1.5)[i % 3], 2), length_s=round(n, 2), receiver=rx, mode=mode, seed=seed, bytes=size)); truth.append((at, n))
    parts += [x * 0.3, np.zeros(6 * FS)]; at += n + 6
x = np.concatenate(parts); x = (x + np.random.default_rng(3).normal(0, 0.02 * np.abs(x).max(), len(x))).astype("<i2")
print("RECORDING", len(x) / FS, "s", truth)
(W / "rec").mkdir()
test_cut.record(W / "rec", x, splits=[s for s in (truth[0][0] + 3, truth[3][0] + 2, truth[5][0] + 60)], origin=12345)
(W / "sent.jsonl").write_text("".join(json.dumps(s) + "\n" for s in sent))
run = lambda *a: subprocess.run([sys.executable, "-B", *map(str, a)], check=True, env=dict(os.environ, PYTHONPATH=str(B / "pylib")))
run(HERE / "cut.py", W / "rec/rec", W / "cut", "--schedule", W / "sent.jsonl")
print((W / "cut/arm64.txt").read_text(), (W / "cut/x86.txt").read_text())
if arch == "x86": (W / "cut/x86.txt").write_text((W / "cut/arm64.txt").read_text())
with zipfile.ZipFile(W / "decoder.zip", "w", zipfile.ZIP_DEFLATED) as z:
    for p in sorted(B.rglob("*")):
        if p.is_file() and "__pycache__" not in str(p): z.write(p, p.relative_to(B))
h = hashlib.sha256((W / "decoder.zip").read_bytes()).hexdigest()
run(HERE / "pack.py", arch, W / "cut", W / "decoder.zip", W / "jobs", "--decoder-sha256", h, "--commit", "0" * 40)
sys.path.insert(0, str(B)); import ci_run
bad = 0
for job in sorted((W / "jobs").iterdir()):
    spec = json.loads("\n".join((job / "job.yaml").read_text().split("\n")[3:]))
    b = job / "bundle"; zipfile.ZipFile(job / "bundle.zip").extractall(b)
    for n in spec["build"]["binaries"]: (b / n).chmod(0o755)
    for task in spec["tasks"]:
        a = job / "attempt" / task["id"].replace("/", "_"); a.mkdir(parents=True); s = job / "scratch"
        v = {"task_id": task["id"], "seed": task["seed"], "group": task["group"], "attempt_dir": a, "work_dir": s, "exit": 0, **{"param." + k: x for k, x in task["params"].items()}}
        def fill(argv):
            for k, x in v.items(): argv = [w.replace("{%s}" % k, str(x)) for w in argv]
            return [sys.executable if w == "/usr/bin/python3" else w for w in argv]
        lim = task.get("resources", spec["resources"])
        peak, going = [0], [True]
        def poll():
            while going[0]:
                try: peak[0] = max(peak[0], sum(p.stat().st_size for p in s.rglob("*") if p.is_file()) / 2**20)
                except OSError: pass
                time.sleep(0.05)
        th = threading.Thread(target=poll, daemon=True); th.start()
        code, wall, rss, space = ci_run.watch(fill(spec["commands"][task["group"]]["argv"]), b, a / "runner.log", lim["peak_ram_mib"] + 256)
        going[0] = False; th.join()
        disk = sum(p.stat().st_size for p in s.rglob("*") if p.is_file()) / 2**20
        big = sorted(((round(p.stat().st_size / 2**20, 1), str(p.relative_to(s))) for p in s.rglob("*") if p.is_file()), reverse=True)[:4]
        subprocess.run(["rm", "-rf", s]); (a / "exit").write_text("0\n")
        ok = subprocess.run(fill(spec["verifier"]["argv"]), cwd=b, capture_output=True, text=True)
        text = (a / "decode.txt").read_text() if (a / "decode.txt").exists() else ""
        print(f"E2E {arch} {task['id']} exit {code} wall {wall:.1f} rss {rss:.0f}/{lim['peak_ram_mib']} space {space:.0f} scratch peak {peak[0]:.1f} left {disk:.1f} {big} verify {ok.returncode} {ok.stderr.strip()} ::", text.split("\ntotal\n")[-1].replace("\n", " "), flush=True)
        if code or ok.returncode: bad = 1; print((a / "runner.log").read_text()[-1500:])
        elif text and "wrong 0 missing 0 extra 0" not in text.split("\ntotal\n")[-1].replace("\n", " "): bad = 1; print("NOT EXACT")
sys.exit(bad)

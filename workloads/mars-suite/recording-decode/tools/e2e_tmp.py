"""TEMPORARY: receiver memory by mode and length. e2e_tmp.py ARCH BUNDLE_DIR WORK MODES"""
import json, os, subprocess, sys
from pathlib import Path
HERE = Path(__file__).resolve().parent
B, W = Path(sys.argv[2]).resolve(), Path(sys.argv[3]).resolve(); W.mkdir(parents=True)
sys.path[:0] = [str(HERE), str(B / "conformance"), str(B / "pylib"), str(B)]
import numpy as np, runner_lib as R, record, modes, cut, ci_run
t = R.Tools(B / "build")
for mode, lengths in (m.split(":") for m in sys.argv[4].split(",")):
    kind, (n, il), name = modes.receiver(mode), modes.split(mode), modes.tool_name(mode)
    for sec in map(int, lengths.split("/")):
        size = modes.bps(mode) * sec // 8
        (W / "in.bin").write_bytes(record.known_bytes(5, size))
        if kind == "serial": cmd = [t.require("modem_tx_wav"), "--mode", name, W / "in.bin", W / "tx.wav"]
        elif kind == "appc": cmd = [t.require("appc_tx"), "--mode", name, "--out-rate", 9600, "--in", W / "in.bin", "--out", W / "tx.wav"]
        else: cmd = [t.require("m110d_tx"), "--wid", n, "--interleaver", dict(U="us", S="s", M="m", L="l")[il], "--rate", 9600, "--in", W / "in.bin", "-o", W / "tx.wav"]
        r = R._run(cmd); assert r.returncode == 0, r.stderr
        R.convert_wav(W / "tx.wav", W / "sig.wav", 48000); w = R.Wav(W / "sig.wav"); x = w.read(0, w.n) * 0.3
        x = np.concatenate([np.zeros(72000), x, np.zeros(72000)]); x = (x + np.random.default_rng(3).normal(0, 0.02 * np.abs(x).max(), len(x))).astype("<i2")
        cut.write_segment(W, "seg-000001", x, {"schema": "recording-segment/1", "receiver": kind, "mode": name, "known": [dict(generator="conformance", seed=5, bytes=size)], "signal_s": 1.0})
        code, wall, rss, space, files = ci_run.watch([sys.executable, "-I", "decode_task.py", "--segment", str(W / "seg-000001.wav"), "--task-id", "m", "--out", str(W / "d.txt"), "--work-dir", str(W / "s")], B, W / "log", 3000, W / "s")
        subprocess.run(["rm", "-rf", W / "s"])
        f = record.read((W / "d.txt").read_text()) if code == 0 else None
        print("MEM", mode, round(len(x) / 48000), "s", "peak", f and f["peak_mib"], "rss", round(rss), "space", round(space), "cpu", f and f["cpu_s"], "wall", round(wall, 1), "exact", f and record.exact(f), flush=True)

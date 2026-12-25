#!/usr/bin/env python3
"""One screening task: make one synthetic MIL-STD-188-110A signal, then decode it with each assigned receiver
path and equalizer cell. Standard library, the bundle's NumPy and the modem's own conformance code.

    /usr/bin/python3 -I screen_task.py --task-id ID --seed N --attempt-dir DIR --work-dir DIR

Signal: SHAKE256 payload -> modem_tx_wav (48 kHz) -> 9.6 kHz -> m110d_chan -> 48 kHz, as the first study's
V panel (m110a-study/render.py). Receivers: MF is m110a_rx on 96 kHz analytic IQ; ML is m110_lan, the station
receiver, fed 48 kHz PCM as fast as it reads, its delivery read through the Appendix A DTE on loopback. Each
gets M110_STUDY and nothing else: no payload, mode or channel setting.

Each observation runs in a forked child: cpu_s is the receiver process's user + system time, peak_kib its peak
resident memory. cpu_s compares cells on one
board; it is not a real-time figure for any machine.
Written to the attempt directory: result.json and receipt.sha256.
Exit 0: every observation ran, whatever was decoded. Any other exit: no result.
"""
import argparse, json, math, os, platform, re, resource, subprocess, sys, time, traceback, wave
sys.dont_write_bytecode = True
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path[:0] = [str(ROOT), str(ROOT / "conformance"), str(ROOT / "pylib")]
for _name in ("OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "OMP_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
    os.environ[_name] = "1"
import screen_lib as S

BIN = {"modem_tx_wav": "build/bM/bin/modem_tx_wav", "m110a_rx": "build/bM/bin/m110a_rx",
       "m110_lan": "build/bM/bin/m110_lan", "m110d_chan": "build/conformance/m110d_chan"}
RECEIVER = {"MF": "m110a_rx", "ML": "m110_lan"}


def need(ok, what):
    if not ok:
        raise RuntimeError(what)


def run(name, *args, cwd):
    p = subprocess.run([str(ROOT / BIN[name]), *map(str, args)], cwd=cwd, capture_output=True, text=True, timeout=600)
    need(p.returncode == 0, f"{name} exit {p.returncode}: {p.stderr[-300:]}")
    return p.stdout + p.stderr


def read_wav(path, rate):
    with wave.open(str(path), "rb") as w:
        need((w.getframerate(), w.getnchannels(), w.getsampwidth()) == (rate, 1, 2), f"{path.name} format")
        import numpy as np
        return np.frombuffer(w.readframes(w.getnframes()), "<i2")


def write_wav(path, x, rate):
    with wave.open(str(path), "wb") as w:
        w.setparams((1, 2, rate, 0, "NONE", "not compressed"))
        w.writeframes(x.astype("<i2").tobytes())


def resample(x, up):
    """48 kHz <-> 9.6 kHz with the first study's pinned 161-tap filter (kaiser.txt)."""
    import numpy as np
    taps = np.array([float.fromhex(s) for s in (ROOT / "kaiser.txt").read_text().splitlines()])
    need(len(taps) == 161, "filter")
    if up:
        v = np.zeros(5 * len(x))
        v[::5] = x
        y = np.convolve(v, taps * 5, "same")
    else:
        y = np.convolve(x.astype(np.float64), taps, "same")[::5]
    q = np.rint(y)
    need(np.isfinite(q).all() and q.min() >= -32768 and q.max() <= 32767, "converter overflow")
    return q.astype("<i2")


def render(t, msg, work):
    """The received audio of the task's input, and what describes it."""
    (work / "in.bin").write_bytes(msg)
    text = run("modem_tx_wav", "--mode", t["mode"], "in.bin", "clean.wav", cwd=work)
    clean = read_wav(work / "clean.wav", 48000)
    meta = dict(clean_sha256=S.sha(clean.tobytes()), tx=text.strip().splitlines()[-1])
    if t["kind"] == "clean":
        rx = clean
    else:
        write_wav(work / "lo.wav", resample(clean, False), 9600)
        paths = ["--preset", "awgn"]
        if t["kind"] == "fading":
            paths = ["--path", f"0:0:{t['spread_hz']}", "--path", f"{t['delay_ms']}:0:{t['spread_hz']}"]
        # -6 dB: the simulator otherwise peaks at -1 dBFS, which the interpolation back to 48 kHz can exceed
        text = run("m110d_chan", "--seed", t["channel_seed"], "--snr", t["snr_db"], "--noise-bw", 3000, "--gain", -6,
                   *paths, "lo.wav", "hi.wav", cwd=work)
        f = dict(line.split("=", 1) for line in text.splitlines() if "=" in line)
        need(f["clipped"] == "0" and int(f["seed"]) == t["channel_seed"] and float(f["noise_bw_hz"]) == 3000
             and int(f["paths"]) == (2 if t["kind"] == "fading" else 0), "channel settings")
        meta["channel"] = {k: f[k] for k in ("preset", "paths", "snr_db", "active_s", "signal_power_dbfs")}
        rx = resample(read_wav(work / "hi.wav", 9600), True)[:len(clean)]
    write_wav(work / "audio.wav", rx, 48000)
    meta.update(audio_sha256=S.sha(rx.astype("<i2").tobytes()), frames=int(len(rx)), audio_s=round(len(rx) / 48000, 3))
    return meta


def diagnostics(log):
    """The study build's own lines: which equalizer ran, how many passes, over what span."""
    out = dict(markers=sorted(set(re.findall(r"^study (\w+ \d+ \d+)$", log, re.M))),
               fallbacks=len(re.findall(r"^observer fallback \d+$", log, re.M)))
    rows = [list(map(int, r)) for r in re.findall(r"^passes (\d+) (\d+) (\d+) (\d+) (\d+)$", log, re.M)]
    if rows:
        blocks, passes, spans, span_sum, solves = (sum(r[i] for r in rows) for i in range(5))
        out.update(blocks=blocks, passes=passes, mean_span=round(span_sum / spans, 2) if spans else None, solves=solves)
    return out


def in_child(fn):
    """Run fn in a forked child and wait for it; True if it returned."""
    child = os.fork()
    if not child:
        try:
            fn()
        except BaseException:
            traceback.print_exc()
            os._exit(2)
        os._exit(0)
    return os.waitpid(child, 0)[1] == 0


def mf(work):
    """The recording receiver on the IQ of audio.wav. The IQ is written by a child that has exited before the
    receiver starts, so the two are never resident together. Returns the messages, the log, and the receiver's own
    CPU seconds and peak resident kB."""
    def write_iq():
        import runner_lib as R
        with open(work / "iq.bin", "wb") as f:
            for block in R.iq_blocks(work / "audio.wav"):
                f.write(block)
    need(in_child(write_iq), "the IQ could not be made")
    feeder = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    with open(work / "iq.bin", "rb") as si, open(work / "rx.out", "wb") as so, open(work / "rx.err", "wb") as se:
        p = subprocess.Popen([str(ROOT / BIN["m110a_rx"]), "--format", "cf32", "--rate", "96000", "--offset", "10000",
                              "--dial", "0", "--max-secs", "180", "-"], cwd=work, stdin=si, stdout=so, stderr=se)
        _, status, ru = os.wait4(p.pid, 0)
    p.returncode = os.waitstatus_to_exitcode(status)
    (work / "iq.bin").unlink()
    cost = dict(cpu_s=ru.ru_utime + ru.ru_stime, peak_kib=int(ru.ru_maxrss), beside_kib=int(max(feeder, ru.ru_maxrss)))
    need(p.returncode in (0, 1), f"m110a_rx exit {p.returncode}")
    text, log = (work / "rx.out").read_text(errors="replace"), (work / "rx.err").read_text(errors="replace")
    heads = [dict(re.findall(r"(?:^|\s)([a-z0-9_]+)=(\S+)", h)) for h in re.findall(r"^msg=.*$", text, re.M)]
    bodies = re.findall(r"^  hex=([0-9a-fA-F]*)$", text, re.M)
    need(len(heads) == len(bodies), "recording message count")
    msgs = [dict(data=bytes.fromhex(b), mode=h["mode"], complete=h["eom"] == "1", accepted=h["success"] == "1",
                 quality=h["quality_db"]) for h, b in zip(heads, bodies)]
    return msgs, log, cost


class Tools:
    def require(self, name):
        return ROOT / BIN[name]


def ml(work):
    import stream_rx
    timing = {}
    got, st, _ = stream_rx.receive_serial(Tools(), work / "audio.wav", work, timing)
    log = (work / "lan" / "modem.log").read_text(errors="replace")
    msgs = []
    if st.get("acquired"):
        msgs.append(dict(data=got.read_bytes(), mode=st.get("mode_decoded"), complete=bool(st.get("eom")),
                         accepted={"accepted": True, "quality-rejected": False}.get(st.get("modem_verdict")),
                         quality=st.get("quality_db")))
    return msgs, log, dict(lan_messages=st.get("messages"), bursts_seen=st.get("bursts_seen"), verdict=st.get("modem_verdict"))


def observe(profile, cell, work, out):
    """In a forked child: run one receiver and write what it delivered and what it cost."""
    os.environ.pop("M110_STUDY", None)
    if cell != "stock":
        os.environ["M110_STUDY"] = cell
    began = time.monotonic()
    extra = {}
    if profile == "MF":
        msgs, log, cost = mf(work)
    else:
        msgs, log, extra = ml(work)
        u = resource.getrusage(resource.RUSAGE_CHILDREN)       # the live receiver runs beside this process
        cost = dict(cpu_s=u.ru_utime + u.ru_stime, peak_kib=int(u.ru_maxrss), beside_kib=int(u.ru_maxrss))
    # what was resident at once at most: this process and the largest process it ran
    bound = int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss + cost["beside_kib"])
    best = max(msgs, key=lambda m: len(m["data"]), default=None)      # the first of the longest, as the modem's runner
    rec = dict(profile=profile, cell=cell, messages=len(msgs), cpu_s=round(cost["cpu_s"], 3),
               peak_kib=cost["peak_kib"], bound_kib=bound, wall_s=round(time.monotonic() - began, 3), **diagnostics(log), **extra)
    if best is None:
        rec.update(delivered_bytes=0, delivered_sha256=S.sha(b""), mode=None, complete=False, accepted=None, quality=None)
    else:
        q = best["quality"]
        try:
            q = float(q) if q is not None and math.isfinite(float(q)) else None
        except ValueError:
            q = None
        rec.update(delivered_bytes=len(best["data"]), delivered_sha256=S.sha(best["data"]), mode=best["mode"],
                   complete=best["complete"], accepted=best["accepted"], quality=q)
    out.write_bytes(S.encode(rec))


def one(profile, cell, work, i):
    scratch = work / f"o{i:02d}"
    scratch.mkdir()
    for name in ("audio.wav",):
        os.link(work / name, scratch / name)
    out = scratch / "reading.json"
    need(in_child(lambda: observe(profile, cell, scratch, out)) and out.is_file(), f"{profile} {cell}: receiver or harness failed")
    rec = json.loads(out.read_bytes())
    import shutil
    shutil.rmtree(scratch, ignore_errors=True)
    return rec


def host():
    def text(p):
        try:
            return Path(p).read_text()
        except OSError:
            return ""
    cpu = [l.split(":", 1)[1].strip() for l in text("/proc/cpuinfo").splitlines() if l.startswith(("model name", "Model"))]
    model = text("/proc/device-tree/model").strip("\0\n ") or (cpu[0] if cpu else "")
    return dict(machine=platform.machine(), model=model[:80], python=platform.python_version())


def main(argv):
    p = argparse.ArgumentParser()
    for name in ("--task-id", "--attempt-dir", "--work-dir"):
        p.add_argument(name, required=True)
    p.add_argument("--seed", required=True, type=int)
    a = p.parse_args(argv)
    plan = json.loads((ROOT / "plan.json").read_bytes())
    need(a.task_id in plan, "unknown task")
    t = plan[a.task_id]
    need(t["channel_seed"] == a.seed, "task seed")
    attempt, work = Path(a.attempt_dir).resolve(), Path(a.work_dir).resolve() / "case"
    work.mkdir(parents=True)
    began = time.monotonic()
    msg = S.payload(t["payload_seed"], t["bytes"])
    # Rendered in a child, as each observation is: NumPy and the audio arrays never sit in this process, so the
    # task's memory is this small process plus one child at a time.
    def make():
        meta = render(t, msg, work)
        meta["bound_kib"] = int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss + resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss)
        (work / "meta.json").write_bytes(S.encode(meta))
    need(in_child(make), "the signal could not be made")
    meta = json.loads((work / "meta.json").read_bytes())
    render_kib = meta.pop("bound_kib")
    binaries = {name: S.sha((ROOT / path).read_bytes()) for name, path in BIN.items()}
    rows = []
    for i, (profile, cell) in enumerate(t["observations"]):
        rec = one(profile, cell, work, i)
        rec["exact"] = rec["delivered_sha256"] == S.sha(msg) and rec["delivered_bytes"] == len(msg)
        rows.append(rec)
    with wave.open(str(work / "audio.wav"), "rb") as w:
        need(S.sha(w.readframes(w.getnframes())) == meta["audio_sha256"], "a receiver changed the audio")
    result = dict(schema=S.SCHEMA, design=S.DESIGN, task_id=a.task_id, seed=a.seed, input=t["input"],
                  modem_commit=(ROOT / "modem_commit.txt").read_text().strip(),
                  patch_sha256=S.sha((ROOT / "modem.patch").read_bytes()),
                  plan_sha256=S.sha((ROOT / "plan.json").read_bytes()), binaries=binaries,
                  payload_sha256=S.sha(msg), signal=meta, observations=rows, host=host(),
                  # this process plus the largest of its children, each with the largest process it ran beside it
                  peak_bound_kib=int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
                                     + max([render_kib] + [r.pop("bound_kib") for r in rows])),
                  task_wall_s=round(time.monotonic() - began, 1))
    data = S.encode(result)
    (attempt / "result.json").write_bytes(data)
    (attempt / "receipt.sha256").write_text(S.sha(data) + "\n")
    print(json.dumps(dict(task_id=a.task_id, exact=sum(r["exact"] for r in rows), observations=len(rows),
                          wall_s=result["task_wall_s"])))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

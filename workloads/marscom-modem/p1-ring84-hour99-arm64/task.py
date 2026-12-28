"""One segment of the P1 ring comparison: 60 s of the 2047 pattern in one mode, sent once, through the channel
simulator, and received by the baseline and the candidate live receiver from the same file.

    python3 -I task.py --mode 600S --segment 7 --seed 840607 --attempt-dir OUT --work-dir WORK

The data are those of greybeard-radioberry docs/HOURS_99.md (the 2047 pattern, its bit order per family). The signal is the
baseline transmitter at 9,600 Hz. The channel is the modem's conformance simulator m110d_chan, called through the runner's
own run_m110d_chan (which refuses a clipped run), with the figures of the HOURS_99.md bench cable: one path, 20 Hz offset,
50 ppm clock error, 40 dB in 3 kHz, seeded by the task. The player's own filter of that cable is not applied. Each
receiver is fed 48 kHz by the modem's conformance/stream_rx.py, as tools/hours_decode.py feeds it.

Exit 0: both receivers were run and result.json says what they delivered, right or wrong. Exit 3: the stream path could
not set itself up (ports, the Appendix A DTE); the attempt holds no measurement and is tried again.
"""
import argparse
import ctypes
import json
import os
import resource
import signal
import subprocess
import sys
import time
import zipfile
import zlib
from pathlib import Path

HERE = Path(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [str(HERE), str(HERE / "conformance")]
sys.dont_write_bytecode = True

import hour99 as H  # noqa: E402

FS = 9600                  # bench_set.FS, and the conformance runner's simulator rate
CHANNEL = ["--snr", str(H.SNR_DB), "--noise-bw", "3000", "--preset", "awgn", "--foff", "20", "--ppm", "50"]
SETUP_FAULTS = ("would not start", "did not come up")


class Children:
    """Every process this task starts is killed and waited for when the task ends, however it ends, and each dies with the
    task (PR_SET_PDEATHSIG) if the task is killed. The modem's runner starts its receivers itself and leaves them behind
    when feeding them raises; subprocess.Popen is wrapped here so that none of them is missed."""
    PR_SET_PDEATHSIG = 1
    started = []
    _popen = subprocess.Popen

    @classmethod
    def _die_with_parent(cls):
        ctypes.CDLL(None, use_errno=True).prctl(cls.PR_SET_PDEATHSIG, signal.SIGKILL)

    @classmethod
    def install(cls):
        outer = cls

        class Popen(outer._popen):
            def __init__(self, *args, **kw):
                if kw.get("preexec_fn") is None:        # live_110a.Modem sets its own, which does the same
                    kw["preexec_fn"] = outer._die_with_parent
                super().__init__(*args, **kw)
                outer.started.append(self)

        subprocess.Popen = Popen
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))   # so that the finally path runs

    @classmethod
    def reap(cls):
        """Kill and wait for every child still running. Returns how many had to be killed."""
        killed = 0
        for p in cls.started:
            if p.poll() is None:
                killed += 1
                try:
                    p.kill()
                except OSError:
                    pass
            try:
                p.wait(timeout=30)
            except subprocess.TimeoutExpired:
                pass
            for pipe in (p.stdin, p.stdout, p.stderr):
                try:
                    pipe and pipe.close()
                except OSError:
                    pass
        cls.started.clear()
        return killed


def unpack_numpy(work):
    """The bundle's NumPy wheel, unpacked into the work directory without its tests, and put first on the path."""
    (wheel,) = sorted(HERE.glob("numpy-*.whl"))
    lib = work / "pylib"
    with zipfile.ZipFile(wheel) as z:
        for info in z.infolist():
            parts = info.filename.split("/")
            if not info.is_dir() and not (parts[0] == "numpy" and "tests" in parts[:-1]):
                z.extract(info, lib)
    sys.path.insert(0, str(lib))


def make_signal(R, mode, data, work, seed):
    """The transmitter of the baseline at 9,600 Hz, as bench_set.py and the conformance runner make it, then the modem's
    channel simulator with the figures of the HOURS_99.md bench cable, then 48 kHz for the stream receivers."""
    kind, (n, il) = H.receiver(mode), H.split(mode)
    tools = R.Tools(HERE / "build-base")
    raw, low, chan, out = (work / x for x in ("tx.wav", "low.wav", "chan.wav", "cable.wav"))
    (work / "in.bin").write_bytes(data)
    cmd = {"serial": ["modem_tx_wav", "--mode", mode, work / "in.bin", raw],
           "appc": ["appc_tx", "--mode", H.tool_name(mode), "--out-rate", FS, "--in", work / "in.bin", "--out", raw],
           "appd": ["m110d_tx", "--wid", n, "--interleaver", dict(U="us", S="s", M="m", L="l").get(il), "--rate", FS,
                    "--in", work / "in.bin", "-o", raw]}[kind]
    r = R._run([tools.require(cmd[0]), *cmd[1:]])
    if r.returncode:
        raise SystemExit(f"{mode}: {cmd[0]} exit {r.returncode}: {r.stderr[-300:]}")
    R.convert_wav(raw, low, FS, remove_src=True)
    command, reported = R.run_m110d_chan(tools, CHANNEL, seed, low, chan)
    R.convert_wav(chan, out, 48000, remove_src=True)
    low.unlink()
    return out, [str(x) if i else "m110d_chan" for i, x in enumerate(command)], reported


def receive(R, stream_rx, mode, arm, audio, work, sent):
    tools = R.Tools(HERE / f"build-{arm}")
    before, began = resource.getrusage(resource.RUSAGE_CHILDREN), time.monotonic()
    rec = dict(binary=H.sha256(tools.require(dict(serial="m110_lan", appc="appc_rx", appd="m110d_rx")[H.receiver(mode)])
                               .read_bytes()), failed=None)
    got = b""
    (work / arm).mkdir(parents=True)
    try:
        path, status, _ = stream_rx.receive_stream(dict(family=H.receiver(mode)), tools, audio, work / arm, {})
        got = Path(path).read_bytes()
        rec.update(found=H.found_mode(H.receiver(mode), status.get("mode_decoded")), messages=status["messages"],
                   eom=bool(status["eom"]))
    except R.RunError as e:
        if any(f in str(e) for f in SETUP_FAULTS):
            raise SystemExit(3)
        rec.update(failed=str(e)[-400:], found="none", messages=0, eom=False)
    after = resource.getrusage(resource.RUSAGE_CHILDREN)
    rec.update(H.errors(sent, got), got_sha256=H.sha256(got), got_bytes=len(got),
               cpu_s=round(after.ru_utime + after.ru_stime - before.ru_utime - before.ru_stime, 3),
               wall_s=round(time.monotonic() - began, 3), maxrss_kib=after.ru_maxrss)
    rec["exact"] = H.exact(mode, rec)
    return rec, got


def main():
    p = argparse.ArgumentParser()
    for name in ("--mode", "--segment", "--seed", "--attempt-dir", "--work-dir"):
        p.add_argument(name, required=True)
    a = p.parse_args()
    mode, segment, seed = a.mode, int(a.segment), int(a.seed)
    if mode not in H.MODES or not 0 <= segment < H.SEGMENTS or seed != H.seed(mode, segment):
        sys.exit(f"not a task of this job: {mode} {segment} {seed}")
    Children.install()
    try:
        return run(mode, segment, seed, Path(a.attempt_dir), Path(a.work_dir))
    finally:
        Children.reap()


def run(mode, segment, seed, attempt, work):
    attempt.mkdir(parents=True, exist_ok=True)
    work.mkdir(parents=True, exist_ok=True)
    unpack_numpy(work)
    import runner_lib as R
    import stream_rx
    data = H.payload(mode, segment)
    start = H.phase(mode, segment)
    t0 = time.monotonic()
    audio, chan_cmd, chan_out = make_signal(R, mode, data, work, seed)
    made_s = round(time.monotonic() - t0, 3)
    result = dict(schema="p1-ring84-segment/1", mode=mode, segment=segment, seed=seed, phase=start, bytes=len(data),
                  segment_s=H.SEGMENT_S, payload_sha256=H.sha256(data), channel=dict(command=chan_cmd, reported=chan_out),
                  input_sha256=H.sha256(audio.read_bytes()), input_bytes=audio.stat().st_size, make_s=made_s,
                  order=list(H.ARMS) if seed % 2 == 0 else list(H.ARMS[::-1]), arms={})
    for arm in result["order"]:
        rec, got = receive(R, stream_rx, mode, arm, audio, work, data)
        result["arms"][arm] = rec
        (attempt / f"got-{arm}.z").write_bytes(zlib.compress(got, 9))
    b, c = result["arms"]["base"], result["arms"]["cand"]
    keys = ("got_sha256", "found", "messages", "eom", "failed")
    result["identical"] = all(b[k] == c[k] for k in keys)
    with open(HERE / "pins.json") as f:
        result["pins"] = json.load(f)["commits"]
    (attempt / "result.json").write_text(json.dumps(result, indent=1, sort_keys=True) + "\n")
    print(json.dumps(dict(mode=mode, segment=segment, identical=result["identical"],
                          exact={k: v["exact"] for k, v in result["arms"].items()})))
    return 0


if __name__ == "__main__":
    sys.exit(main())

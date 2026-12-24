#!/usr/bin/env python3
"""One demonstration task: make two synthetic recordings of one mode, then decode each with decode_task.py.

    python3 -I demo_task.py --task-id ID --mode M --seed N --attempt-dir DIR --work-dir DIR

clean    two bursts with silence around and between them, nothing else
noisy    two other bursts with noise 10 dB above the mode's requirement in the bundle's table, 20 Hz offset and 50 ppm
         clock error
Written to the attempt directory: clean.txt and noisy.txt (one record per segment) and demo.json (how they were made).
Exit 0: both records were written, whatever was decoded. Exit 2: not so. No program outside the bundle is started: an
x86 slot refuses it, python3 included, so the steps are forked. --offset-hz, --clock-ppm, --gain-db
and --snr-db change the noisy segment and --blind leaves out what was sent, for checks in CI; the verifier accepts only
a task made without them.
"""
import argparse, hashlib, json, math, os, signal, sys, time, traceback
sys.dont_write_bytecode = True
from pathlib import Path

try:
    ROOT = Path(__file__).resolve().parent
except NameError:
    ROOT = Path(sys.argv[0]).resolve().parent
sys.path.insert(0, str(ROOT))
import modes, record

FS = 9600                                             # the rate the conformance runner simulates at


def make(a):
    """Write both segments and demo.json."""
    sys.path[:0] = [str(ROOT / "conformance"), str(ROOT / "pylib")]
    import runner_lib as R
    np, tools, work = R.np, R.Tools(ROOT / "build"), Path(a.work_dir)
    kind, (n, il) = modes.receiver(a.mode), modes.split(a.mode)
    row, need = modes.requirement(a.mode, R.TABLES)
    about = dict(task_id=a.task_id, mode=a.mode, seed=a.seed, requirement_row=row, requirement_db=need,
                 snr_db=need + modes.ABOVE_DB if a.snr_db is None else a.snr_db, offset_hz=a.offset_hz, clock_ppm=a.clock_ppm, gain_db=a.gain_db, segments={})

    def burst(k):
        data, wav, sig = work / "in.bin", work / "tx.wav", work / "sig.wav"
        data.write_bytes(record.known_bytes(k["seed"], k["bytes"]))
        if kind == "serial":
            cmd = [tools.require("modem_tx_wav"), "--mode", a.mode, data, wav]
        elif kind == "appc":
            cmd = [tools.require("appc_tx"), "--mode", modes.tool_name(a.mode), "--out-rate", FS, "--in", data, "--out", wav]
        else:
            cmd = [tools.require("m110d_tx"), "--wid", n, "--interleaver", dict(U="us", S="s", M="m", L="l")[il],
                   "--rate", FS, "--in", data, "-o", wav]
        r = R._run(cmd)
        if r.returncode:
            raise R.RunError(f"{Path(cmd[0]).name} exit {r.returncode}: {r.stderr[-300:]}")
        R.convert_wav(wav, sig, FS)
        w = R.Wav(sig)
        x = w.read(0, w.n)
        on = np.flatnonzero(x)
        return x[on[0]:on[-1] + 1]
    for name, s in modes.plan(a.mode, a.seed).items():
        xs = [burst(k) for k in s["known"]]
        lead, gap = np.zeros(modes.LEAD_S * FS, "<i2"), np.zeros(modes.GAP_S * FS, "<i2")
        made = R.WavWriter(work / "made.wav", FS)
        for x in (lead, xs[0], gap, xs[1], lead):
            made.write(x)
        made.close()
        source, info = work / "made.wav", {}
        if s["noisy"]:
            # The simulator takes the signal's power over everything from the first burst to the last, the silent gap
            # included, which would put the noise 0.2 to 2 dB too low. Ask for that much less.
            energy = sum(float((x.astype(float) ** 2).sum()) for x in xs)
            on = sum(map(len, xs))
            low = 10 * math.log10((on + len(gap)) / on)
            args = ["--snr", f"{about['snr_db'] - low:.3f}", "--noise-bw", "3000", "--preset", "awgn", "--foff",
                    f"{a.offset_hz:g}", "--ppm", f"{a.clock_ppm:g}"] + (["--gain", f"{a.gain_db:g}"] if a.gain_db else [])
            _, kv = R.run_m110d_chan(tools, args, s["chseed"], source, work / "chan.wav")
            source = work / "chan.wav"
            level = 10 * math.log10(energy / on / 32768 ** 2)
            stated = float(kv["signal_power_dbfs"]) + low
            info = dict(simulator_snr_db=float(kv["snr_db"]), burst_dbfs=round(level, 2), simulator_burst_dbfs=round(stated, 2))
            if abs(level - stated) > 0.25:
                raise R.RunError(f"the simulator puts the bursts at {stated:.2f} dBFS, they are at {level:.2f}")
        wav = work / (name + ".wav")
        samples = R.convert_wav(source, wav, 48000)
        signal = sum(map(len, xs)) / FS
        wav.with_suffix(".json").write_text(json.dumps(dict(schema=record.SEGMENT_SCHEMA, receiver=kind, mode=modes.tool_name(a.mode),
                                                            known=None if a.blind else s["known"], signal_s=round(signal, 3)), indent=1) + "\n")
        about["segments"][name] = dict(sha256=hashlib.sha256(wav.read_bytes()).hexdigest(), length_s=round(samples / 48000, 3), **info)
    for name in ("in.bin", "tx.wav", "sig.wav", "made.wav", "chan.wav"):
        (work / name).unlink(missing_ok=True)
    (Path(a.attempt_dir) / "demo.json").write_text(json.dumps(about, indent=1) + "\n")


def step(call):
    """Run call() in a forked child. Returns its exit code, or minus the signal that ended it, as subprocess does."""
    sys.stdout.flush()
    sys.stderr.flush()
    pid = os.fork()
    if pid:
        return os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])
    code = 1
    try:
        try:
            code = call()
        except SystemExit as e:
            code = 0 if e.code is None else e.code
        if type(code) is not int or not 0 <= code <= 255:
            print(f"the step ended with {code!r}", file=sys.stderr)
            code = 1
    except BaseException:
        code = 1
        traceback.print_exc()
    finally:                                          # never back into the parent's code
        try:
            sys.stdout.flush()
            sys.stderr.flush()
        except BaseException:
            code = code or 1
        os._exit(code)


def decode(args):
    import decode_task                                # in the child: it replaces os.waitpid and subprocess.Popen
    return decode_task.main(args)


def main(argv):
    p = argparse.ArgumentParser()
    for name in ("--task-id", "--attempt-dir", "--work-dir"):
        p.add_argument(name, required=True)
    p.add_argument("--mode", required=True, choices=modes.MODES)
    p.add_argument("--seed", required=True, type=int)
    p.add_argument("--offset-hz", type=float, default=modes.OFFSET_HZ)
    p.add_argument("--clock-ppm", type=float, default=modes.CLOCK_PPM)
    p.add_argument("--gain-db", type=float, default=0)
    p.add_argument("--snr-db", type=float)
    p.add_argument("--blind", action="store_true")
    p.add_argument("--make", action="store_true", help=argparse.SUPPRESS)
    a = p.parse_args(argv)
    a.attempt_dir, a.work_dir = os.path.abspath(a.attempt_dir), os.path.abspath(a.work_dir)
    if a.make:
        make(a)
        return 0
    for d in (a.attempt_dir, a.work_dir):
        os.makedirs(d, exist_ok=True)
    # Making and decoding are processes of their own: each decode is measured apart from the work before it, and it
    # does what the command for a real recording does. This process stays small, because its children start as copies.
    steps = [("make", lambda: main([*argv, "--make"]))]
    for name in ("clean", "noisy"):
        args = ["--segment", f"{a.work_dir}/{name}.wav", "--task-id", a.task_id, "--out", f"{a.attempt_dir}/{name}.txt",
                "--work-dir", f"{a.work_dir}/{name}"]
        steps.append((name, lambda args=args: decode(args)))
    for name, call in steps:
        began = time.monotonic()
        code = step(call)
        how = f"exit {code}" if code >= 0 else f"killed by signal {-code} ({signal.strsignal(-code)})"
        print(f"{name}: {how}, {time.monotonic() - began:.1f} s", flush=True)
        if code:
            return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

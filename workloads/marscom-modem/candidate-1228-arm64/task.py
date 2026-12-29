"""One task of the merge-candidate job. plan.py says what each task id is.

    python3 -I task.py --task-id ID --seed N --attempt-dir OUT --work-dir WORK

Writes OUT/result.json with what the programs printed or delivered, right or wrong; verify.py judges it. Exits non-zero
only when the task itself could not run (a transmitter or the channel simulator failed, a time limit passed).
"""
import argparse
import ctypes
import json
import os
import signal
import subprocess
import sys
import time
import wave
from pathlib import Path

HERE = Path(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, str(HERE))
sys.dont_write_bytecode = True

import plan as P  # noqa: E402

DEADLINE = time.monotonic() + 3400


def run(argv, feed=None, ok=(0,)):
    left = DEADLINE - time.monotonic()
    p = subprocess.run([str(a) for a in argv], input=feed, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=left)
    if ok is not None and p.returncode not in ok:
        raise RuntimeError(f"{Path(str(argv[0])).name} exit {p.returncode}: {p.stderr[-300:]!r}")
    return p


def pcm(path):
    with wave.open(str(path)) as w:
        assert w.getnchannels() == 1 and w.getsampwidth() == 2
        return w.getframerate(), w.readframes(w.getnframes())


def end_descendants():
    """Kill and wait for every process still below this one. As a subreaper it inherits those whose parent died."""
    me = str(os.getpid())
    while True:
        for stat in Path("/proc").glob("[0-9]*/stat"):
            try:
                if stat.read_text().rsplit(")", 1)[1].split()[1] == me:
                    os.kill(int(stat.parent.name), signal.SIGKILL)
            except (OSError, IndexError):
                pass
        try:
            while os.waitpid(-1, os.WNOHANG)[0]:
                pass
        except ChildProcessError:
            return
        time.sleep(0.01)


def contained(argv, cwd, limit):
    """Run a test program. On every path, also a time limit or a failed test, nothing it started outlives the call."""
    if ctypes.CDLL(None, use_errno=True).prctl(36, 1, 0, 0, 0):      # PR_SET_CHILD_SUBREAPER
        raise OSError(ctypes.get_errno(), "prctl")
    log = Path(cwd) / "test.log"        # a file: a server left behind would hold a pipe open
    try:
        with open(log, "wb") as f:
            status = subprocess.Popen(argv, cwd=cwd, stdin=subprocess.DEVNULL, stdout=f,
                                      stderr=subprocess.STDOUT).wait(timeout=limit)
    finally:
        end_descendants()
    return status, log.read_bytes().decode("utf-8", "replace")


def program(name):
    """A unit test or test_m75: its exit status and everything it printed."""
    argv = [a.format(here=HERE, work=Path.cwd()) for a in P.UNIT[name][0]]
    if argv[0] == "python":
        argv = [sys.executable, "-I", "-B", *argv[1:]]
    status, text = contained(argv, Path.cwd(), DEADLINE - time.monotonic())
    print(text[-4000:])
    return dict(status=status, out=text[-P.OUT_MAX:])


def edge(mode, size, cut, channel, seed):
    """One 75 bps transmission, its end cut, then 2 s of digital silence; both arms, whole and streaming."""
    Path("in").write_bytes(P.payload(size, seed))
    run([HERE / "bin/modem_tx_wav", "--mode", mode, "--lead", "0.5", "--tail", "0", "in", "tx.wav"])
    said, wav = [], "tx.wav"
    if channel:
        p = run([HERE / "bin/m110d_chan", *P.CHANNEL, "--seed", seed, "tx.wav", "chan.wav"])
        said, wav = p.stdout.decode().splitlines(), "chan.wav"
    fs, frames = pcm(wav)
    assert fs == 48000
    frames = frames[:len(frames) - 2 * cut]
    for f in ("tx.wav", "chan.wav"):
        Path(f).unlink(missing_ok=True)
    with open("audio.s16", "wb") as f:
        f.write(frames)
        f.write(bytes(2 * fs * P.SILENCE_S))
    audio = Path("audio.s16").read_bytes()
    out = dict(input_sha256=P.sha256(audio), signal_samples=len(frames) // 2, samples=len(audio) // 2,
               channel=[x for x in said if x.startswith(("snr_db=", "seed=", "clipped="))], arms={})
    del audio, frames
    for arm in P.ARMS:
        rows = out["arms"][arm] = {}
        for how in ("whole", "stream"):
            p = run([HERE / arm / "m75_edge", how, "audio.s16"], ok=None)
            last = p.stdout.decode("utf-8", "replace").rstrip("\n").split("\n")[-1].split(" ")
            if p.returncode or len(last) != 6 or last[0] != "EDGE":
                rows[how] = dict(status=p.returncode, error=p.stderr[-300:].decode("utf-8", "replace"))
                continue
            rows[how] = dict(status=0, success=int(last[1]), eom=int(last[2]), excised_frames=int(last[3]),
                             peak_rss_kib=int(last[4]), hex="" if last[5] == "-" else last[5])
    print(json.dumps({a: {h: {k: v for k, v in r.items() if k != "hex"} for h, r in rows.items()}
                      for a, rows in out["arms"].items()}))
    return out


def main():
    p = argparse.ArgumentParser()
    for name in ("--task-id", "--seed", "--attempt-dir", "--work-dir"):
        p.add_argument(name, required=True)
    a = p.parse_args()
    seed = int(a.seed)
    if P.TASKS.get(a.task_id, (None, None))[1] != seed:
        sys.exit(f"not a task of this job: {a.task_id} {seed}")
    attempt, work = Path(a.attempt_dir).resolve(), Path(a.work_dir).resolve()
    attempt.mkdir(parents=True, exist_ok=True)
    work.mkdir(parents=True, exist_ok=True)
    os.chdir(work)
    kind = a.task_id.split("/", 1)[0]
    out = dict(task=a.task_id, seed=seed)
    if kind != "edge":
        out.update(program(a.task_id))
    else:
        out.update(edge(*P.EDGE_BY_ID[a.task_id]))
    (attempt / "result.json").write_text(json.dumps(out, indent=1, sort_keys=True) + "\n")


if __name__ == "__main__":
    main()

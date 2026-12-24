#!/usr/bin/env python3
"""Decode a segment that came as the task's private input. Standard library only. pack.py puts it at the bundle's root.

    python3 -I open_segment.py --input FILE --segment seg-000001 --task-id ID --out RECORD.txt --work-dir DIR

FILE is one WAV with its description behind the samples (seal, below), so one input file is the whole segment. It gets
the names decode_task.py expects by a hard link: a board has no memory for a second copy.
"""
import argparse, json, os, sys
sys.dont_write_bytecode = True
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CHUNK = b"gbsg"             # RIFF: a reader skips a chunk it does not know


def seal(wav, meta, salt):
    """A WAV of a 44-byte header and samples, with the description and a random salt behind them. The job file is
    public and names the SHA-256: without the salt, whoever has the recording could recognise it there."""
    text = json.dumps(dict(segment=meta, salt=salt), sort_keys=True).encode()
    text += b" " * (len(text) % 2)
    out = wav + CHUNK + len(text).to_bytes(4, "little") + text
    return out[:4] + (len(out) - 8).to_bytes(4, "little") + out[8:]


def description(path):
    with open(path, "rb") as f:
        head = f.read(44)
        f.seek(44 + int.from_bytes(head[40:44], "little"))
        tail = f.read(1 << 20)
    if head[:4] != b"RIFF" or head[36:40] != b"data" or tail[:4] != CHUNK or len(tail) != 8 + int.from_bytes(tail[4:8], "little"):
        raise ValueError("the input is not a sealed segment")
    return json.loads(tail[8:])["segment"]


def main(argv):
    p = argparse.ArgumentParser()
    for name in ("--input", "--segment", "--task-id", "--out", "--work-dir"):
        p.add_argument(name, required=True)
    a = p.parse_args(argv)
    out, work = Path(a.out).resolve(), Path(a.work_dir).resolve()
    work.mkdir(parents=True, exist_ok=True)
    wav = work / (a.segment + ".wav")
    try:
        meta = description(a.input)
        os.link(a.input, wav)
        wav.with_suffix(".json").write_text(json.dumps(meta))
    except (OSError, ValueError, KeyError) as e:
        print(f"no record: {type(e).__name__}", file=sys.stderr)
        return 2
    sys.path.insert(0, str(ROOT))
    import decode_task
    return decode_task.main(["--segment", str(wav), "--task-id", a.task_id, "--out", str(out), "--work-dir", str(work / "decode")])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

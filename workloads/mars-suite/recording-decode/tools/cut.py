#!/usr/bin/env python3
"""Join a recording's rolling WAV files, check them and cut them into one segment per burst. Needs NumPy.

    python3 -B cut.py PREFIX OUT --schedule SENT.jsonl
    python3 -B cut.py PREFIX OUT --receiver serial|appc|appd [--mode MODE]        burst times from the level

PREFIX is the path up to the file number: DIR/NAME for DIR/NAME-00000.wav, each with its NAME-00000.wav.json.
OUT is a new folder. It gets segments/ (NAME.wav and NAME.json), arm64.txt and x86.txt (the segments for each node
type) and PRIVATE-map.jsonl, which says where each segment comes from. The map never leaves that folder.
signal_s of a segment is the length of its bursts without the quiet around them.

A schedule has one JSON object per line and burst, in the order sent:
    {"start": "2030-01-01T00:00:00Z", "length_s": 60, "receiver": "serial", "mode": "600S", "seed": 1, "bytes": 4000}
start is UTC, or a number: seconds after the first sample of the recording. It may be 2 s off. length_s is the whole
burst, preamble to end. mode may be null; seed and bytes may be null together when the data is not known.

Exit 0: every burst is in a segment. 3: segments were written but something was left out. 1: nothing usable.
"""
import argparse, datetime, hashlib, json, os, re, sys, wave
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import limits

RATE = limits.RATE
HOP = RATE // 20                   # one level value per 50 ms
FPS = RATE // HOP
SLACK = 2 * RATE                   # how far a schedule may be off
QUIET = RATE                       # kept on both sides of a burst where there is any
PAD = RATE // 10                   # added to an edge found in the level
BAND = (300, 3300)                 # Hz


class Bad(Exception):
    pass


def need(ok, why):
    if not ok:
        raise Bad(why)


def warn(text):
    print("WARNING: " + text, file=sys.stderr)


# --- the recording ---------------------------------------------------------------------------------------------------

def gap_entry(g):
    """(position, length) of one gap of a sidecar: a pair, or an object with one known name for each."""
    if isinstance(g, dict):
        at = [g[k] for k in ("sample", "position", "first_sample", "at", "start") if k in g]
        size = [g[k] for k in ("length", "samples", "missing", "count") if k in g]
        g = (at + size) if len(at) == len(size) == 1 else None
    need(isinstance(g, (list, tuple)) and len(g) == 2 and all(type(x) is int and x >= 0 for x in g),
         "a sidecar names a gap in a form this tool does not know")
    return g


class Recording:
    """The files as one stretch of samples, position 0 at the first one. What is missing reads as zero."""

    def __init__(self, prefix):
        prefix = Path(prefix)
        paths = sorted(p for p in prefix.parent.glob("*.wav")
                       if re.fullmatch(re.escape(prefix.name) + r"-\d{5,}\.wav", p.name))
        need(paths, f"no {prefix}-00000.wav or later. For .cs16 or .cs24_32 make the WAV first with the recorder's tool")
        self.name, self.files, self.gaps = prefix.name, [], []
        for p in paths:
            side = Path(str(p) + ".json")
            need(side.is_file(), f"{p.name} has no sidecar {side.name}")
            s = json.loads(side.read_text())
            missing = {"first_sample", "samples", "sha256", "start_utc"} - set(s)
            need(not missing, f"{side.name} lacks {', '.join(sorted(missing))}")
            with open(p, "rb") as f:
                digest = hashlib.file_digest(f, "sha256").hexdigest()
            need(digest == s["sha256"], f"{p.name}: SHA-256 differs from its sidecar. The file is damaged or not the one recorded")
            with wave.open(str(p)) as w:
                need((w.getframerate(), w.getsampwidth(), w.getnchannels()) == (RATE, 2, 1), f"{p.name} is not 48 kHz 16-bit mono")
                need(w.getnframes() == s["samples"], f"{p.name} holds {w.getnframes()} samples, its sidecar says {s['samples']}")
            self.files.append(dict(path=p, first=s["first_sample"], n=s["samples"], side=s))
        self.files.sort(key=lambda f: f["first"])
        self.origin = self.files[0]["first"]
        end = 0
        for f in self.files:
            f["at"] = f["first"] - self.origin
            need(f["at"] >= end, f"{f['path'].name} overlaps the file before it by {end - f['at']} samples")
            if f["at"] > end:
                self.gaps.append((end, f["at"]))
                warn(f"{f['at'] - end} samples are missing before {f['path'].name}")
            end = f["at"] + f["n"]
            for g in f["side"].get("gaps") or []:
                at, size = gap_entry(g)
                # The position may count from the start of the recording or of the file. Mark every reading that fits.
                marks = {x for x in (at - self.origin, f["at"] + at) if f["at"] <= x <= end}
                need(marks, f"{f['path'].name}: its sidecar names a gap outside the file")
                self.gaps += [(x, x + max(size, 1)) for x in marks]
        self.total = end
        start = self.files[0]["side"]["start_utc"]
        self.utc = float(start) if type(start) in (int, float) else utc(start)

    def read(self, a, b):
        out = np.zeros(b - a, "<i2")
        for f in self.files:
            lo, hi = max(a, f["at"]), min(b, f["at"] + f["n"])
            if lo < hi:
                with wave.open(str(f["path"])) as w:
                    w.setpos(lo - f["at"])
                    out[lo - a:hi - a] = np.frombuffer(w.readframes(hi - lo), "<i2")
        return out

    def gaps_in(self, a, b):
        return sorted((max(x, a), min(y, b)) for x, y in self.gaps if x < b and y > a)


def utc(text):
    t = datetime.datetime.fromisoformat(text)
    return (t if t.tzinfo else t.replace(tzinfo=datetime.timezone.utc)).timestamp()


# --- the level -------------------------------------------------------------------------------------------------------

def levels(rec):
    """In-band power per 50 ms, in units of one 16-bit step squared, and which values hold no missing samples."""
    window = np.hanning(HOP + 1)[:-1]
    low, high = (f * HOP // RATE for f in BAND)
    scale, out, block = 2 / (HOP * np.sum(window ** 2)), [], 1200 * HOP
    for a in range(0, rec.total, block):
        x = rec.read(a, min(a + block, rec.total)).astype(float)
        x = np.pad(x, (0, -len(x) % HOP)).reshape(-1, HOP)
        out.append(np.sum(np.abs(np.fft.rfft(x * window, axis=1)[:, low:high]) ** 2, axis=1) * scale)
    power, whole = np.concatenate(out), np.ones(-(-rec.total // HOP), bool)
    for a, b in rec.gaps:
        whole[a // HOP:-(-b // HOP)] = False
    return power, whole


def decibel(power):
    return 10 * np.log10(power + 1)             # one step squared: a digitally silent cable is a floor too


def runs(mask):
    edges = np.flatnonzero(np.diff(np.concatenate(([0], mask.astype(int), [0]))))
    return list(zip(edges[::2].tolist(), edges[1::2].tolist()))


def from_level(rec, power, whole, threshold, join_s):
    """[(from, to)] of every burst that stands out of the quietest tenth of the recording."""
    level = decibel(np.convolve(power, np.ones(5) / 5, "same"))
    need(whole.any(), "the recording holds nothing but gaps")
    floor = np.percentile(level[whole], 10)
    found = []
    for a, b in runs(level > floor + threshold / 2):        # out to half the threshold, so a soft edge stays in
        if level[a:b].max() <= floor + threshold:
            continue
        # A short pause is a fade, and a short gap was recorded inside a burst: one burst.
        if found and whole[found[-1][1]:a].sum() <= join_s * FPS and a - found[-1][1] <= 10 * FPS:
            found[-1][1] = b
        else:
            found.append([a, b])
    short = [r for r in found if r[1] - r[0] < FPS]
    if short:
        warn(f"{len(short)} signals shorter than 1 s left out as clicks")
    return [(a * HOP, min(b * HOP, rec.total)) for a, b in found if b - a >= FPS]


def edges(rec, level, a, b):
    """The burst's own edges, when the level shows both within 2 s of the schedule and they fit its length."""
    half, reach = FPS // 2, 2 * FPS + 2
    fa, fb = round(a / HOP), round(b / HOP)
    if fa - reach - half < 0 or fb + reach + half > len(level) or fb - fa < half:
        return None
    if any(rec.gaps_in((f - reach - half) * HOP, (f + reach + half) * HOP) for f in (fa, fb)):
        return None
    total = np.concatenate(([0], np.cumsum(level)))

    def rise(at):                                # level of the half second after minus that of the half second before
        t = np.arange(at - reach, at + reach + 1)
        return (total[t + half] - 2 * total[t] + total[t - half]) / half
    up, down = rise(fa), -rise(fb)
    ups, downs = np.flatnonzero(up > 4), np.flatnonzero(down > 4)
    if not len(ups) or not len(downs):
        return None
    # The first rise and the last fall: a fade inside the burst cannot move them inward.
    first, last = int(ups[0]), int(downs[-1])
    first += int(np.argmax(up[first:first + half]))
    low = max(0, last - half + 1)
    last = low + int(np.argmax(down[low:last + 1]))
    s, e = (fa - reach + first) * HOP, (fb - reach + last) * HOP
    short = (b - a) - (e - s)
    if abs(short) > RATE // 2:
        return None
    # Believe them only if every half second inside is louder than the second just outside each edge. Else a fade at one
    # end and a neighbour at the other can pass for a burst of the right length.
    i, j, mean = s // HOP, e // HOP, (total[half:] - total[:-half]) / half
    outside = max(mean[max(i - FPS, 0):i - half].max(initial=-np.inf), mean[j + 1:j + half + 1].max(initial=-np.inf))
    if mean[i + 1:j - half].min(initial=np.inf) < outside + 3:
        return None
    # Found shorter than it was sent: one edge lies further out, and nothing says which one.
    return s - PAD - max(short, 0), e + PAD + max(short, 0)


# --- the schedule ----------------------------------------------------------------------------------------------------

def read_schedule(path, rec):
    out, keys = [], {"start", "length_s", "receiver", "mode", "seed", "bytes"}
    for n, line in enumerate(Path(path).read_text().splitlines(), 1):
        if not line.strip():
            continue
        where = f"schedule line {n}"
        try:
            s = json.loads(line)
            need(isinstance(s, dict) and set(s) == keys, f"{where}: needs exactly {', '.join(sorted(keys))}")
            limits.class_of(s["receiver"], s["mode"])
            at = s["start"] if type(s["start"]) in (int, float) else utc(s["start"]) - rec.utc
        except (ValueError, TypeError) as e:
            raise Bad(f"{where}: {e}") from None
        need(type(s["length_s"]) in (int, float) and s["length_s"] > 0, f"{where}: length_s")
        need(all(type(s[k]) is int and s[k] >= low for k, low in (("seed", 0), ("bytes", 1))) or s["seed"] is s["bytes"] is None,
             f"{where}: seed and bytes are whole numbers, or both null")
        a = round(at * RATE)
        out.append(dict(s, line=n, a=a, b=a + round(s["length_s"] * RATE)))
    need(out, "the schedule is empty")
    for p, q in zip(out, out[1:]):               # each time may be 2 s off, so two may seem to overlap by 4 s
        need(p["b"] - q["a"] <= 2 * SLACK, f"schedule lines {p['line']} and {q['line']} overlap by more than 4 s, or are not in the order sent")
    return out


def from_schedule(rec, power, sent):
    """Give each scheduled burst lo and hi: it lies surely between them. Returns those inside the recording."""
    level, inside = decibel(power), []
    for s in sent:
        if s["a"] - SLACK >= rec.total or s["b"] + SLACK <= 0:
            s["left_out"] = "outside the recording"
            continue
        found = edges(rec, level, s["a"], s["b"])
        s["seen"] = found is not None
        s["lo"], s["hi"] = found or (s["a"] - SLACK, s["b"] + SLACK)
        inside.append(s)
    # Edges that reach into another burst's stretch may be that burst's own: do not believe them.
    doubt = True
    while doubt:
        doubt = [s for s in inside if s["seen"] and any(o is not s and o["lo"] < s["hi"] and s["lo"] < o["hi"] for o in inside)]
        for s in doubt:
            s.update(seen=False, lo=s["a"] - SLACK, hi=s["b"] + SLACK)
    unseen = sum(not s["seen"] for s in inside)
    if unseen:
        warn(f"{unseen} of {len(inside)} scheduled bursts do not show both edges in the level. They are cut with 2 s "
             "more on each side" + (". NONE shows: check the clocks and the schedule" if unseen == len(inside) else ""))
    return inside


# --- the segments ----------------------------------------------------------------------------------------------------

def grouped(bursts):
    """Bursts with less than the quiet between their bounds cannot be parted safely: they share a segment."""
    groups = []
    for s in bursts:
        if groups and max(p["hi"] for p in groups[-1]) + QUIET > s["lo"]:
            groups[-1].append(s)
        else:
            groups.append([s])
    return groups


def place(seconds, classes):
    """The node type for a segment that must be right for every class in it, or None."""
    return next((n for n in ("arm64", "x86") if all(seconds <= limits.longest_s(n, c) for c in classes)), None)


def write_segment(folder, name, samples, meta):
    with wave.open(str(folder / (name + ".wav")), "wb") as w:
        w.setparams((1, 2, RATE, 0, "NONE", ""))
        w.writeframes(samples.tobytes())
    (folder / (name + ".json")).write_text(json.dumps(meta) + "\n")


def cut(rec, bursts, out, number=1):
    """Write the segments, the lists and the map. Returns (segments written, bursts left out)."""
    groups, lists, rows, left = grouped(bursts), dict(arm64=[], x86=[]), [], 0
    (out / "segments").mkdir(mode=0o700)
    for group in groups:
        lo, hi = min(s["lo"] for s in group), max(s["hi"] for s in group)
        a, b = max(0, lo - QUIET), min(rec.total, hi + QUIET)
        seconds, receivers = (b - a) / RATE, {s["receiver"] for s in group}
        gaps, partial = rec.gaps_in(a, b), lo < 0 or hi > rec.total or any(s.get("cut_off") for s in group)
        row = dict(segment=None, node=None, recording=rec.name, first_sample=rec.origin + a, samples=b - a,
                   start_utc=datetime.datetime.fromtimestamp(rec.utc + a / RATE, datetime.timezone.utc).isoformat(),
                   files=[f["path"].name for f in rec.files if f["at"] < b and f["at"] + f["n"] > a],
                   gaps=[[x - a, y - x] for x, y in gaps], at_recording_edge=partial,
                   bursts=[{k: s.get(k) for k in ("line", "start", "length_s", "seen")} for s in group])
        rows.append(row)
        node = place(seconds, [limits.class_of(s["receiver"], s["mode"]) for s in group])
        at = f"the signal at {a / RATE:.1f} s of the recording, {seconds:.1f} s long,"
        if len(receivers) > 1:
            row["left_out"] = "bursts for different receivers are too close to part"
        elif node is None:
            row["left_out"] = "too long for every node type"
        if "left_out" in row:
            warn(f"LEFT OUT: {at} {row['left_out']}")
            left += len(group)
            continue
        name = f"seg-{number:06d}"
        number += 1
        modes = {s["mode"] for s in group}
        known = [dict(generator="conformance", seed=s["seed"], bytes=s["bytes"]) for s in group]
        write_segment(out / "segments", name, rec.read(a, b), {
            "schema": "recording-segment/1", "receiver": group[0]["receiver"],
            "mode": modes.pop() if len(modes) == 1 else None,
            "known": None if any(s["seed"] is None for s in group) else known,
            "signal_s": round(sum(s["length_s"] for s in group), 3)})
        row.update(segment=name, node=node)
        if gaps:
            warn(f"RECORDING GAP in {name}: {len(gaps)} places, {sum(y - x for x, y in gaps)} samples. Its errors are not the receiver's alone")
        if partial:
            warn(f"{name} may be cut off by the start or end of the recording")
        lists[node].append(name + (" gap" if gaps else "") + (" edge" if partial else ""))
    for node, names in lists.items():
        (out / (node + ".txt")).write_text("".join(n + "\n" for n in names))
        print(f"{node}: {len(names)} segments")
    (out / "PRIVATE-map.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    return sum(map(len, lists.values())), left


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("prefix")
    p.add_argument("out", type=Path)
    p.add_argument("--schedule", type=Path)
    p.add_argument("--receiver", choices=("serial", "appc", "appd"))
    p.add_argument("--mode")
    p.add_argument("--first", type=int, default=1, help="number of the first segment")
    p.add_argument("--threshold-db", type=float, default=6.0, help="without a schedule: a burst is this far above the floor")
    p.add_argument("--join-s", type=float, default=2.0, help="without a schedule: a shorter pause is a fade")
    o = p.parse_args(argv)
    os.umask(0o077)
    try:
        need(bool(o.schedule) != bool(o.receiver), "give either --schedule or --receiver")
        need(not (o.schedule and o.mode), "--mode goes with --receiver")
        if o.receiver:
            limits.class_of(o.receiver, o.mode)
        rec = Recording(o.prefix)
        print(f"{len(rec.files)} files, {rec.total / RATE:.1f} s, {len(rec.gaps)} gaps, every SHA-256 as recorded")
        power, whole = levels(rec)
        if o.schedule:
            sent = read_schedule(o.schedule, rec)
            bursts = from_schedule(rec, power, sent)
        else:
            found = from_level(rec, power, whole, o.threshold_db, o.join_s)
            sent = bursts = [dict(lo=a, hi=b, receiver=o.receiver, mode=o.mode, seed=None, bytes=None, length_s=(b - a) / RATE,
                                  cut_off=a == 0 or b == rec.total)
                             for a, b in found]
        outside = sum("left_out" in s for s in sent)
        if outside:
            warn(f"LEFT OUT: {outside} scheduled bursts lie outside the recording")
        need(bursts, "no burst found: the recording is noise alone, or a signal without a quiet moment. Nothing was written"
             if not o.schedule else "no scheduled burst lies in the recording. Nothing was written")
        o.out.mkdir(mode=0o700, parents=True, exist_ok=False)
        done, left = cut(rec, bursts, o.out, o.first)
    except (Bad, ValueError, OSError, wave.Error, EOFError) as e:
        print(f"FAILED: {e}", file=sys.stderr)
        return 1
    if left or outside:
        print(f"INCOMPLETE: {left + outside} bursts are in no segment", file=sys.stderr)
    return 1 if not done else 3 if left or outside else 0


if __name__ == "__main__":
    sys.exit(main())

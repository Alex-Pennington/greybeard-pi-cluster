"""Case list, arms and task parts of the M110A upgrade check. No signal or receiver runs here.

Every input is a row of the finished study's ledger (m110a-study/plan.py), with its ID and seed
unchanged, or one of the ten 4800 bps rows of panel S defined below. Selection is by rule, and
up_groups.csv and up_coverage.csv hold the counts these rules must give.
"""

import csv
import hashlib
import itertools as it
import json
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
for folder in (HERE, HERE.parent / "m110a-study"):   # flat in a bundle, a sibling in the checkout
    if (folder / "plan.py").is_file() and str(folder) not in sys.path:
        sys.path.append(str(folder))
import plan  # noqa: E402  the study's own ledger code
from plan import KAT, encode, require, sha  # noqa: E402,F401

PINS = json.loads((HERE / "up_pins.json").read_text())
DESIGN = PINS["design"]
SHORT = ("600S", "1200S", "2400S")              # the study's `short` technique
REPEAT = ("150S", "300S", "150L", "300L")       # the study's `repeat` technique (150L, 300L: live only)
LANES = ("public", "reference")
ARCHES = ("arm64", "x86_64")
# x86_64 is a cross-check of the Pi lanes, not the whole matrix: an input runs there only when it
# is in one of these groups. ARM64 runs every selected input.
X86_GROUPS = ("named", "locked", "timing", "cutoff")
ORDER = ("stock", "short", "repeat", "cand", "off")
SIMS = ("pathsim", "signal_lab", "hfchansim")

# Group 1. Every case the study's thread names, with the reason. Brain transmissions run in the
# reference lane; the others also get BF and BL there, so that all six profiles see them.
NAMED = {
    "V-Q543.kg7hf.m110d_chan": "accepted wrong by MF short (512 bytes, 1 bit error); stock did not accept",
    "V-Q401.mars.m110d_chan": "accepted wrong by ML short: 360 of 512 bytes accepted as complete",
    "T-B-1200S-awgn-+4-70001.brain.hfchansim": "accepted wrong by MF and ML short (512 wrong bytes); stock exact",
    "D-D048.mars.m110d_chan": "KG7HF exact, mARScom short not (2400S, 18 dB, 2 ms, 1 Hz)",
    "D-D048.kg7hf.m110d_chan": "KG7HF exact, mARScom short not (2400S, 18 dB, 2 ms, 1 Hz)",
    "D-D272.brain.m110d_chan": "short decoded exactly and did not accept",
    "D-D277.brain.m110d_chan": "short decoded exactly and did not accept",
    "D-D279.brain.m110d_chan": "short decoded exactly and did not accept",
    "D-D416.kg7hf.m110d_chan": "short decoded exactly and did not accept",
    "D-D416.mars.m110d_chan": "short decoded exactly and did not accept",
    "D-D416.brain.m110d_chan": "short decoded exactly and did not accept",
}
ACCEPTED_WRONG = tuple(it.islice(NAMED, 3))      # the three targets of goal (ii)
# KG7HF's live receiver ran at the CPU until the 900 s limit on this base (h4585, t4584). KL is
# not assigned on any input of it. No input of it is selected either; the rule stays as a guard.
HANG = ("B-75S-awgn--6-70002", "pathsim")


def points():
    return list(csv.DictReader((HERE / "up_points.csv").read_text().splitlines()))


def extension():
    """Panel S: 4800 bps, which no panel of the study transmits. Fresh seeds, the study's recipes."""
    rows = []
    cells = [("clean", "none", "", "", ""), ("white", "m110d_chan", "", "", "20.0"),
             ("white", "m110d_chan", "", "", "20.0"), ("fading", "m110d_chan", "2.0", "0.5", "30.0"),
             ("fading", "m110d_chan", "2.0", "0.5", "30.0")]
    # The mARScom transmitter only: the KG7HF transmitter tool of the study bundle refuses 4800 short.
    for i, (cond, sim, delay, spread, snr) in enumerate(cells * 2):
        rows.append(dict(
            replay_id=f"S-S{i:03}.mars.{sim}", panel="S", block_id=f"S{i:03}", tx="mars", sim=sim,
            mode="4800S", payload_bytes=512, condition=cond, delay_ms=delay, spread_hz=spread,
            target_snr_db=snr, payload_seed=170000 + i, channel_seed="" if cond == "clean" else 270000 + i,
            cut_samples=0, point="", stimulus="positive", detail=""))
    return rows


def finish(rows):
    """IDs and types exactly as plan.ledger() gives them. Rows are numbered within their panel."""
    counts = Counter()
    for row in rows:
        label = row["panel"].lower()
        row.setdefault("id", f"{label}{counts[label]:04}")
        counts[label] += 1
        for key in ("payload_bytes", "payload_seed", "channel_seed", "cut_samples"):
            row[key] = int(row[key] or 0)
        for key in ("delay_ms", "spread_hz", "target_snr_db"):
            row[key] = float(row[key]) if row.get(key) else None
        row["seed"] = row["channel_seed"] or row["payload_seed"]
        if "payload_sha256" not in row:
            msg = ("m110a-c4-v1/payload/" + str(row["payload_seed"])).encode()
            row["payload_sha256"] = sha(hashlib.shake_256(msg).digest(row["payload_bytes"]))
    return rows


def extra_rows():
    return finish(extension())


def offline_rows():
    """The study ledger without Paul Decker's archive: every panel but H, whose row order (and so
    whose IDs) only the archive holds. T rows carry no payload digest here; nothing below reads it.
    The packager compares the IDs, replay IDs and seeds selected from this with the pinned
    plan.jsonl of the registered study bundle."""
    b = {}
    for p in points():
        seeds = range(60000, 60024) if p["point"].startswith("A-") else range(70000, 70010)
        for s in seeds:
            b[f"{p['point']}-{s}"] = dict(p, base=f"{p['point']}-{s}", seed=str(s), payload_sha256=None)
    require(len(b) == 792, "base cases")
    rows = []
    for base, tx, sim in it.product(sorted(b), ["mars", "brain"], SIMS):
        m = b[base]
        rows.append(dict(
            panel="T", replay_id=f"T-{base}.{tx}.{sim}", tx=tx, sim=sim, block_id=base,
            **{k: m[k] for k in ("mode", "condition", "payload_bytes", "payload_sha256", "delay_ms",
                                 "spread_hz", "target_snr_db")},
            channel_seed=m["seed"], payload_seed=m["seed"], cut_samples=0, point=m["point"],
            stimulus="positive"))
    rows.extend(plan.new_cases(b))
    kat = dict(id=KAT, replay_id="KAT-2400S", block_id="KAT", panel="K", tx="kg7hf", sim="none",
               mode="2400S", condition="clean", payload_bytes=64, payload_seed=990001, channel_seed="",
               cut_samples=0, stimulus="positive")
    return finish([kat] + rows)


def groups(row):
    """Every group of the README an input belongs to, in the README's order."""
    g, panel, mode = [], row["panel"], row["mode"]
    if row["replay_id"] in NAMED:
        g.append("named")
    if panel in ("V", "X"):
        g.append("locked")
    if panel == "L":
        g.append("timing")
    if panel == "N":
        g.append("cutoff" if row["stimulus"] == "truncated" else "nosignal")
    if panel == "D":
        g.append("sanity" if mode.startswith("75") else "coverage")
    if panel == "T":
        stratum_b = row["block_id"].startswith("B-")
        first = stratum_b and int(row["block_id"].rsplit("-", 1)[1]) <= 70003
        if (row["block_id"], row["sim"]) == HANG:
            pass
        elif mode in SHORT or mode in ("150S", "300S"):
            g.append("coverage")
        elif first:
            g.append("sanity" if mode.startswith("75") else "coverage")
        if g and stratum_b:
            g.append("payload-b")
    if panel == "S":
        g.append("sanity")
    return g


def arms(row):
    """mARScom arms on one input. The study arm is the technique that acts on the input's mode."""
    if row["id"] == KAT:
        return ["stock", "short", "cand", "off"]
    if row["stimulus"] == "null":
        return ["stock", "short", "repeat", "cand", "off"]
    if row["mode"] in SHORT:
        return ["stock", "short", "cand", "off"]
    if row["mode"] in REPEAT:
        return ["stock", "repeat", "cand", "off"]
    return ["stock", "cand"]            # no technique acts on the mode: `off` would repeat `cand`


def in_scope(row, arch):
    require(arch in ARCHES, "unknown architecture")
    return arch == "arm64" or any(g in X86_GROUPS for g in groups(row))


def observations(row, lane, arch="arm64"):
    """Ordered (profile, arm) pairs. The lanes part at the licensed reference boundary, as in the study."""
    require(lane in LANES, "unknown lane")
    if row["id"] == KAT:
        if lane == "reference":
            return [("BF", "stock"), ("BL", "stock"), ("MF", "cand"), ("ML", "cand")]
        return [("KF", "stock"), ("KL", "stock")] + [(p, a) for a in arms(row) for p in ("MF", "ML")]
    if not groups(row) or not in_scope(row, arch):
        return []
    obs = []
    if (lane == "reference") == (row["tx"] == "brain"):
        obs.append(("KF", "stock"))
        if (row["block_id"], row["sim"]) != HANG:
            obs.append(("KL", "stock"))
        for a in arms(row):
            obs.extend([("MF", a), ("ML", a)])
    if lane == "reference" and (row["tx"] == "brain" or row["replay_id"] in NAMED):
        obs.extend([("BF", "stock"), ("BL", "stock")])
    return obs


def audio_seconds(row):
    """Planning figure only: the master's length from the mode and payload. Not used by any check."""
    if row["stimulus"] == "null":
        return 10.0
    rate, long = int(row["mode"][:-1]), row["mode"].endswith("L")
    block = 4.8 if long else 0.6
    return 1.0 + block + row["payload_bytes"] * 8 / rate + block


def parts(row, lane, arch="arm64"):
    """The observations of each worker task. A task with 15 s of audio or more is split in two so that
    no task holds more than three paced receivers of it. Each part renders the whole input from the
    same seed; no audio or receiver state is divided."""
    pairs = observations(row, lane, arch)
    if not pairs:
        return []
    key = row["id"]
    late = [x for x in pairs if x[1] in ("cand", "off") or x[0] in ("BF", "BL")]
    if key == KAT or audio_seconds(row) < 15 or len(late) in (0, len(pairs)):
        return [(key, pairs)]
    return [(key + "-a", [x for x in pairs if x not in late]), (key + "-b", late)]


def selected(rows, lane, arch="arm64"):
    out = [r for r in rows if observations(r, lane, arch)]
    require(out and out[0]["id"] == KAT, "qualification first")
    return out


def assignments(rows, lane, arch="arm64"):
    return [(task, row, pairs) for row in selected(rows, lane, arch) for task, pairs in parts(row, lane, arch)]


def estimate(row, pairs, arch):
    """Planning figure only: seconds for one task. A paced receiver costs the audio, the 2 s of
    zeros after it and about 6 s to start and settle. The CPU factors for arm64 are the study's
    Pi 4 medians per audio second, rounded up; x86_64 is taken at a third of them."""
    a = audio_seconds(row)
    k = 1.0 if arch == "arm64" else 0.35
    total = k * (12 + 0.6 * a)                           # interpreter, NumPy, render, adapters
    for p, arm in pairs:
        if p in ("ML", "KL", "BL"):
            total += a + 8
        elif p == "MF":
            total += k * (2 + a * (0.4 if arm == "stock" else 1.2))
        else:
            total += k * (2 + a * (3.0 if row["mode"].startswith("75") else 1.0))
    return total


def task_row(task_id, seed, folder=HERE):
    """The ledger row of a task ID, only through the pinned plan.jsonl or panel S. No aliases."""
    key, _, part = task_id.partition("-")
    require(part in ("", "a", "b"), "task part")
    extra = {r["id"]: r for r in extra_rows()}
    row = extra[key] if key in extra else plan.get_row(key, seed, folder)
    require(row["id"] == key and str(row["seed"]) == str(seed), "task identity and seed")
    return row


def task(task_id, seed, lane, folder=HERE, arch="arm64"):
    row = task_row(task_id, seed, folder)
    for name, pairs in parts(row, lane, arch):
        if name == task_id:
            return row, pairs
    raise ValueError("unassigned task")


def payload(row, folder=HERE):
    return plan.payload(row, folder)


def coverage(rows, check=True):
    """(arch, lane, panel, profile, arm) -> observations, (arch, lane, group) -> inputs and
    (arch, lane) -> tasks, checked against the two CSV files beside this module."""
    cells, inputs, tasks = Counter(), Counter(), Counter()
    for arch in ARCHES:
        for lane in LANES:
            for row in selected(rows, lane, arch)[1:]:
                cells.update((arch, lane, row["panel"], p, a) for p, a in observations(row, lane, arch))
                inputs.update((arch, lane, g) for g in groups(row))
                inputs[arch, lane, "all"] += 1
                tasks[arch, lane] += len(parts(row, lane, arch))
    if check:
        want = {(r["arch"], r["lane"], r["panel"], r["profile"], r["arm"]): int(r["planned"])
                for r in csv.DictReader((HERE / "up_coverage.csv").read_text().splitlines())}
        require(dict(cells) == want, "up_coverage.csv")
        table = list(csv.DictReader((HERE / "up_groups.csv").read_text().splitlines()))
        want = {(arch, lane, r["group"]): int(r[lane + ("" if arch == "arm64" else "_x86")])
                for arch in ARCHES for lane in LANES for r in table}
        require(dict(inputs) == {k: v for k, v in want.items() if v}, "up_groups.csv")
    return cells, inputs, tasks


def all_rows(rows):
    """The study rows followed by panel S."""
    return list(rows) + extra_rows()


if __name__ == "__main__":
    rows = all_rows(offline_rows())
    cells, inputs, tasks = coverage(rows, "--write" not in sys.argv)
    for arch in ARCHES:
        for lane in LANES:
            obs = sum(v for k, v in cells.items() if k[:2] == (arch, lane))
            secs = sorted(estimate(r, p, arch) for _, r, p in assignments(rows, lane, arch)[1:])
            print("%s %s: %d inputs, %d tasks plus qualification, %d observations; estimate %.0f core-hours, "
                  "median task %.0f s, p90 %.0f s, longest %.0f s"
                  % (arch, lane, inputs[arch, lane, "all"], tasks[arch, lane], obs, sum(secs) / 3600,
                     secs[len(secs) // 2], secs[int(len(secs) * 0.9)], secs[-1]))
            print("   " + ", ".join("%s %d" % (g, inputs[arch, lane, g]) for g in
                                    ("named", "locked", "timing", "cutoff", "nosignal", "coverage", "payload-b", "sanity")))
    if "--write" in sys.argv:
        lines = ["arch,lane,panel,profile,arm,planned"]
        lines += ["%s,%s,%s,%s,%s,%d" % (*k, v) for k, v in sorted(cells.items())]
        (HERE / "up_coverage.csv").write_text("\n".join(lines) + "\n")

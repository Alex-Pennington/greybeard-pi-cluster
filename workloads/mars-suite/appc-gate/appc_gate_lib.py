"""The plan of the Appendix C gate jobs: simulation points, timing measurements and tasks. Standard library only.

A simulation point is one `appc_sim --records` line: mode, channel, SNR, first seed and trial count, run with the
options of the modem's results/run_calib.sh and run_heldout.sh. Trial t of a run uses seed0 + t for its payload,
channel and noise (appc_sim.cpp), so a point split by seed range gives the same trials as one run. A timing
measurement is one `appc_tx --channel` WAV decoded by one `appc_rx` run.

A job is a list of items; tasks pack items in order until the projected Pi 4 time reaches the target. The cost table
(cost.tsv) holds CI-runner seconds per trial or measurement. A point is split only when its projection is above the
split limit: the point line's payload_ber cannot be rebuilt from parts, so splitting is the exception.
"""
import hashlib, json
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCHEMA = "appc-gate/1"
JOBS = {"appc-gate-arm64": "gate1", "appc-gate2-arm64": "gate2"}
RATES = ("3200", "4800", "6400", "8000", "9600")
MODES10 = [r + i for i in ("S", "L") for r in RATES]                 # the order of run_calib.sh
MODES_OTHER = [r + i for i in ("US", "VS", "M", "VL") for r in RATES]
MODES30 = [r + i for i in ("US", "VS", "S", "M", "L", "VL") for r in RATES]
CHANNELS = ("awgn", "good", "moderate", "poor")
SNR_FULL = tuple(range(3, 34, 3))
SNR_HELD = (9, 15, 21, 27, 33)

# set name: (channels, modes, SNRs, first seed, trials), in the run scripts' loop order: channel, mode, SNR.
SETS = {
    "calib": (CHANNELS, MODES10, SNR_FULL, 1, 30),
    "heldout1": (CHANNELS, MODES10, SNR_HELD, 100001, 100),
    "calib_other": (CHANNELS, MODES_OTHER, SNR_FULL, 1, 30),
    "heldout3": (CHANNELS, MODES10, SNR_HELD, 300001, 100),
    "heldout4": (("good", "moderate", "poor"), MODES30, tuple(range(9, 34, 3)), 400001, 100),
}
# Points of the modem's committed held-out set 2 (made on another machine), run again and compared record by record.
REPEAT = (("awgn", "3200S", 9), ("good", "4800L", 15), ("moderate", "6400S", 21), ("moderate", "8000L", 27),
          ("poor", "9600S", 27), ("poor", "9600L", 33), ("poor", "3200L", 27), ("poor", "8000S", 33))
REPEAT_SEED, REPEAT_TRIALS = 200001, 100

TIMING_CHANNELS = ("awgn", "good", "moderate", "poor")          # awgn is the reference
TIMING_SNRS = (21, 27, 33)
TIMING_SEEDS = tuple(range(500001, 500009))
TIMING_SECONDS = 60
OUT_RATE = 48000                                                # the rate the stations record at

SMOKE = "smoke"
SMOKE_SIM = dict(set="smoke", channel="awgn", mode="3200S", snr=33, seed=900001, trials=2)
SMOKE_TIMING = dict(set="smoke", channel="awgn", mode="3200S", snr=33, seed=900001, seconds=5)

PI_FACTOR = 5.5             # Pi 4 CPU seconds per hosted arm64 runner second: measured 4.0 to 5.0, with a margin
TARGET_S = 900              # projected Pi seconds of a task
SPLIT_ABOVE_S = 1500        # a point projected above this is split into seed ranges
SIM_OVERHEAD_S = 1.0        # projected Pi seconds of one appc_sim start and its task bookkeeping
JOB_SETS = {"gate1": ("calib", "heldout1", "calib_other", "repeat", "timing"), "gate2": ("heldout3", "heldout4")}


def sim_points(name):
    """The points of a set, as dicts, in the order of the modem's run scripts."""
    if name == "repeat":
        return [dict(set=name, channel=c, mode=m, snr=s, seed=REPEAT_SEED, trials=REPEAT_TRIALS) for c, m, s in REPEAT]
    channels, modes, snrs, seed, trials = SETS[name]
    return [dict(set=name, channel=c, mode=m, snr=s, seed=seed, trials=trials)
            for c in channels for m in modes for s in snrs]


def timing_items():
    return [dict(set="timing", channel=c, mode=m, snr=s, seed=k, seconds=TIMING_SECONDS)
            for c in TIMING_CHANNELS for m in MODES10 for s in TIMING_SNRS for k in TIMING_SEEDS]


def costs(path=HERE / "cost.tsv"):
    """{("sim", mode, channel, snr) or ("rx", ...): runner CPU seconds per trial or measurement}. A sim point is
    measured on two trials only, so it is taken as the larger of its own figure and the mean of it and the points
    3 dB either side."""
    raw = {}
    for line in Path(path).read_text().splitlines():
        if line and not line.startswith("#"):
            kind, mode, channel, snr, seconds = line.split("\t")[:5]
            raw[kind, mode, channel, int(snr)] = float(seconds)
    out = dict(raw)
    for (kind, mode, channel, snr), own in raw.items():
        if kind == "sim":
            near = [raw[k] for k in ((kind, mode, channel, snr - 3), (kind, mode, channel, snr), (kind, mode, channel, snr + 3))
                    if k in raw]
            out[kind, mode, channel, snr] = max(own, sum(near) / len(near))
    return out


def projected(item, table):
    """Projected Pi 4 seconds of one item."""
    key = (item["mode"], item["channel"], item["snr"])
    if "trials" in item:
        return SIM_OVERHEAD_S + PI_FACTOR * item["trials"] * table[("sim", *key)]
    return SIM_OVERHEAD_S + PI_FACTOR * table[("rx", *key)] * item["seconds"] / TIMING_SECONDS


def split(point, table):
    """The point, or its seed ranges when it is projected above SPLIT_ABOVE_S."""
    total = projected(point, table)
    if total <= SPLIT_ABOVE_S:
        return [point]
    parts = int(-(-total // TARGET_S))
    n, extra, seed, out = point["trials"] // parts, point["trials"] % parts, point["seed"], []
    for i in range(parts):
        take = n + (i < extra)
        if take:
            out.append(dict(point, seed=seed, trials=take))
            seed += take
    return out


def pack(items, table):
    """Items in order, grouped into tasks of at most TARGET_S projected (an item above it stays alone)."""
    tasks, current, total = [], [], 0.0
    for item in items:
        cost = projected(item, table)
        if current and total + cost > TARGET_S:
            tasks.append(current)
            current, total = [], 0.0
        current.append(item)
        total += cost
    if current:
        tasks.append(current)
    return tasks


def plan(job, table):
    """{task id: {"kind": "sim"|"timing"|"smoke", "items": [...]}}."""
    out = {SMOKE: dict(kind=SMOKE, items=[SMOKE_SIM, SMOKE_TIMING])}
    for name in JOB_SETS[job]:
        items = timing_items() if name == "timing" else [p for q in sim_points(name) for p in split(q, table)]
        for i, group in enumerate(pack(items, table)):
            out[f"{name}/{i:04d}"] = dict(kind="timing" if name == "timing" else "sim", items=group)
    return out


def task_seed(task):
    return task["items"][0]["seed"]


def sim_argv(item):
    """The appc_sim options of the modem's run scripts, for one point or seed range."""
    return ["--modes", item["mode"], "--channels", item["channel"], "--snr", str(item["snr"]), "--trials",
            str(item["trials"]), "--seed", str(item["seed"]), "--threads", "1", "--records"]


def payload_bytes(item):
    return int(item["mode"].rstrip("SL")) * item["seconds"] // 8


def sha(data):
    return hashlib.sha256(data).hexdigest()


def encode(x):
    return (json.dumps(x, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode()

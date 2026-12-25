"""The plan of m110a-c5 phase B: the confirmation run. Standard library only.

Same task, verifier, patch and modem commit as ../m110a-screen (the bundle takes them from there; this file
takes the place of its screen_lib.py). What differs is here: new seeds, a fixed set of cells, more inputs.
Nothing here runs a receiver.
"""
import hashlib, json

DESIGN = "m110a-c5-b1"
SCHEMA = "m110a-screen/1"          # the result format is the screening run's
SMOKE = "smoke"
# Table B of the first study (m110a-c4-v1, PROTOCOL.md): white-noise and fading SNR in 3 kHz per rate.
# long: payload bytes of a message about 32 s on air.
MODES = {"600S": dict(bytes=512, long=2400, white=(1, 3), fading=(7, 10)),
         "1200S": dict(bytes=1024, long=4800, white=(4, 6), fading=(10, 13)),
         "2400S": dict(bytes=2048, long=9600, white=(8, 10), fading=(16, 20))}
# The candidate is wide span with six passes. The live path already keeps the wide span, so its four-pass form
# is `short` itself. The d50 cells are watched for accepted-but-wrong deliveries; this run cannot adopt them.
CELLS = {"MF": ("stock", "short", "short+wide+p6", "short+wide", "short+wide+p6+d50"),
         "ML": ("stock", "short", "short+p6", "short+p6+d50")}
ROLES = {"MF": dict(base="short", candidate="short+wide+p6", four="short+wide", watched="short+wide+p6+d50"),
         "ML": dict(base="short", candidate="short+p6", four="short", watched="short+p6+d50")}


def conditions(mode):
    """(name, kind, delay ms, two-sigma Doppler Hz, SNR dB, seeds, payload bytes) for one mode."""
    m = MODES[mode]
    lo, hi = m["fading"]
    n = m["bytes"]
    return [("clean", "clean", None, None, None, 20, n),
            ("awgn-lo", "white", None, None, m["white"][0], 160, n),
            ("awgn-hi", "white", None, None, m["white"][1], 160, n),
            # the screening run's fading rows
            ("f2ms2hz-lo", "fading", 2.0, 2.0, lo, 60, n),
            ("f2ms2hz-hi", "fading", 2.0, 2.0, hi, 60, n),
            ("f2ms1hz-lo", "fading", 2.0, 1.0, lo, 60, n),
            ("f5ms2hz-hi", "fading", 5.0, 2.0, hi, 60, n),
            ("f0p5ms1hz-hi", "fading", 0.5, 1.0, hi, 60, n),
            # delays the screening run never saw
            ("f1ms2hz-hi", "fading", 1.0, 2.0, hi, 60, n),
            ("f3ms1hz-hi", "fading", 3.0, 1.0, hi, 60, n),
            # about 32 s on air: many interleaver blocks
            ("long-f2ms2hz-hi", "fading", 2.0, 2.0, hi, 20, m["long"]),
            ("long-awgn-lo", "white", None, None, m["white"][0], 20, m["long"])]


def observations():
    return [[p, c] for p in ("MF", "ML") for c in CELLS[p]]


def inputs():
    rows, n = [], 0
    for mode in MODES:
        for name, kind, delay, spread, snr, seeds, size in conditions(mode):
            for rep in range(seeds):
                rows.append(dict(input=f"{mode}/{name}/{rep:03d}", mode=mode, condition=name, kind=kind,
                                 delay_ms=delay, spread_hz=spread, snr_db=snr, bytes=size,
                                 payload_seed=520000 + n, channel_seed=620000 + n))
                n += 1
    return rows


def plan():
    """{task id: task}. One task per input; a long message is three tasks of three observations, which all
    render the same audio (the summary compares the audio digests)."""
    obs = observations()
    tasks = {SMOKE: dict(input="smoke", mode="2400S", condition="clean", kind="clean", delay_ms=None, spread_hz=None,
                         snr_db=None, bytes=64, payload_seed=990002, channel_seed=990002, observations=obs)}
    for row in inputs():
        if row["condition"].startswith("long-"):
            for i in range(0, len(obs), 3):
                tasks[f"{row['input']}/p{i // 3}"] = dict(row, observations=obs[i:i + 3])
        else:
            tasks[row["input"]] = dict(row, observations=obs)
    return tasks


def payload(seed, size):
    return hashlib.shake_256(f"{DESIGN}/payload/{seed}".encode()).digest(size)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def encode(x):
    return (json.dumps(x, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode()


if __name__ == "__main__":
    p = plan()
    print(len(inputs()), "inputs,", len(observations()), "observations each,", len(p), "tasks,",
          sum(len(t["observations"]) for t in p.values()), "observations")

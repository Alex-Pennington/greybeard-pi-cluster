"""The screening plan of m110a-c5 phase A: inputs, equalizer cells and tasks. Standard library only.

Every task is one input (one transmitted message through one channel realisation) and a fixed list of
observations, each a receiver path and an equalizer cell. Nothing here runs a receiver.
"""
import hashlib, itertools, json

DESIGN = "m110a-c5-a1"
SCHEMA = "m110a-screen/1"
SMOKE = "smoke"
# Table B of the first study (m110a-c4-v1, PROTOCOL.md): white-noise and fading SNR in 3 kHz per rate.
MODES = {"600S": dict(bytes=512, white=(1, 3), fading=(7, 10)),
         "1200S": dict(bytes=1024, white=(4, 6), fading=(10, 13)),
         "2400S": dict(bytes=2048, white=(8, 10), fading=(16, 20))}
SEEDS = 24                # fresh seed pairs per noisy condition
CLEAN_SEEDS = 4


def conditions(mode):
    """(name, kind, delay ms, two-sigma Doppler Hz, SNR dB, seeds) for one mode. 2 ms at 2 Hz are the first
    study's V points. 5 ms is the longest delay of MIL-STD-188-110A Table XX; it and 0.5 ms are there so that
    a span rule fitted to 2 ms shows its cost."""
    m = MODES[mode]
    lo, hi = m["fading"]
    return [("clean", "clean", None, None, None, CLEAN_SEEDS),
            ("awgn-lo", "white", None, None, m["white"][0], SEEDS),
            ("awgn-hi", "white", None, None, m["white"][1], SEEDS),
            ("f2ms2hz-lo", "fading", 2.0, 2.0, lo, SEEDS),
            ("f2ms2hz-hi", "fading", 2.0, 2.0, hi, SEEDS),
            ("f2ms1hz-lo", "fading", 2.0, 1.0, lo, SEEDS),
            ("f5ms2hz-hi", "fading", 5.0, 2.0, hi, SEEDS),
            ("f0p5ms1hz-hi", "fading", 0.5, 1.0, hi, SEEDS)]


def cells(profile):
    """The equalizer cells of one receiver path, as M110_STUDY values, in a fixed order. `short` is the first
    study's candidate; every other cell adds flags to it. The grid is the factors that can change delivery:
    span (`wide` exists on the recording path only: the live path already keeps that span), passes and the
    noise diagonal. Three more cells, one flag each, record what the cheaper forms cost in delivery."""
    spans = ("", "wide") if profile == "MF" else ("",)
    out = ["+".join(["short"] + [f for f in flags if f])
           for flags in itertools.product(spans, ("", "p6"), ("", "d50", "d25"))]
    return out + ["short+p2", "short+track", "short+avg"]


FLAGS = {"wide", "p2", "p6", "track", "avg", "d50", "d25"}


def observations():
    """(profile, cell) of every observation of one input: stock first, then the grid."""
    obs = [("MF", "stock"), ("ML", "stock")]
    for profile in ("MF", "ML"):
        obs.extend((profile, c) for c in cells(profile))
    return obs


PART = 9          # observations per task: the first study's split size after its one-hour finding


def inputs():
    rows, n = [], 0
    for mode in MODES:
        for name, kind, delay, spread, snr, seeds in conditions(mode):
            for rep in range(seeds):
                rows.append(dict(input=f"{mode}/{name}/{rep:02d}", mode=mode, condition=name, kind=kind,
                                 delay_ms=delay, spread_hz=spread, snr_db=snr, bytes=MODES[mode]["bytes"],
                                 payload_seed=510000 + n, channel_seed=610000 + n))
                n += 1
    return rows


def plan():
    """{task id: task}. A task holds its input and its observations; the parts of one input share the input,
    so each part renders the same audio (the verifier and the summary compare the audio digests)."""
    obs = observations()
    tasks = {SMOKE: dict(input="smoke", mode="2400S", condition="clean", kind="clean", delay_ms=None, spread_hz=None,
                         snr_db=None, bytes=64, payload_seed=990001, channel_seed=990001,
                         observations=[["MF", "stock"], ["ML", "stock"], ["MF", "short"], ["ML", "short"],
                                       ["MF", "short+wide+p6+d50"], ["ML", "short+p6+d50"]])}
    for row in inputs():
        for i in range(0, len(obs), PART):
            tasks[f"{row['input']}/p{i // PART:02d}"] = dict(row, observations=[list(o) for o in obs[i:i + PART]])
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

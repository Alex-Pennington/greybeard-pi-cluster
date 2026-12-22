"""Make one master, in isolation, before opening any receiver."""

import hashlib
import math
import shutil
import wave

import numpy as np
import matrix
import runner_lib as recording
from plan import HERE, require, sha

TAPS = np.array([float.fromhex(s) for s in (HERE / "kaiser.txt").read_text().splitlines()])
require(len(TAPS) == 161 and abs(sum(TAPS) - 1) < 1e-12, "FIR coefficients")
TOOLS = HERE / "bin"


def quantize(x):
    q = np.rint(x)
    require(np.isfinite(q).all() and q.min() >= -32768 and q.max() <= 32767, "converter overflow")
    return q.astype("<i2")


def resample(x, up):
    if up:
        v = np.zeros(5 * len(x))
        v[::5] = x
        return quantize(np.convolve(v, TAPS * 5, "same"))
    return quantize(np.convolve(x.astype(np.float64), TAPS, "same")[::5])


def guard(r):
    n = 480000
    if r["condition"] == "silence":
        return np.zeros(n, "<i2")
    rng = np.random.Generator(np.random.PCG64(r["channel_seed"]))
    a = np.fft.rfft(rng.standard_normal(n))
    f = np.fft.rfftfreq(n, 1 / 48000)
    a[(f < 300) | (f > 3300)] = 0
    x = np.fft.irfft(a, n)
    x *= 0.025 / np.sqrt(np.mean(x * x))
    if r["condition"] == "tone_noise":
        hz = int(r["detail"].removesuffix("Hz"))
        x += math.sqrt(2) * 0.025 * np.sin(2 * np.pi * (hz * np.arange(n) / 48000 + rng.random()))
    return quantize(x * 32768)


def modern(run, clean, r, work):
    x, bits = matrix.read_wav(clean / "clean16.wav")
    require(bits == 16, "clean format")
    low = resample(x, False)
    with wave.open(str(work / "lo.wav"), "wb") as w:
        w.setparams((1, 2, 9600, 0, "NONE", "not compressed"))
        w.writeframes(low.tobytes())
    paths = ["--preset", "awgn"]
    if r["condition"] == "fading":
        hz = r["spread_hz"]
        paths = ["--path", f"0:0:{hz}", "--path", f"{r['delay_ms']}:0:{hz}"]
    _, text, _ = run(
        "m110d_chan",
        "--seed",
        r["channel_seed"],
        "--snr",
        r["target_snr_db"],
        "--noise-bw",
        3000,
        *paths,
        "lo.wav",
        "hi.wav",
    )
    fields = dict(line.split("=", 1) for line in text.splitlines() if "=" in line)
    require(
        fields["clipped"] == "0"
        and int(fields["seed"]) == r["channel_seed"]
        and float(fields["noise_bw_hz"]) == 3000,
        "channel settings",
    )
    with wave.open(str(work / "hi.wav"), "rb") as w:
        require(
            (w.getframerate(), w.getnchannels(), w.getsampwidth()) == (9600, 1, 2), "channel format"
        )
        y = np.frombuffer(w.readframes(w.getnframes()), "<i2")
    require(len(y) == len(low), "channel length")
    return resample(y, True)[: len(x)], dict(
        channel=fields,
        input_9600=sha(low.tobytes()),
        output_9600=sha(y.tobytes()),
        fir=sha(TAPS.astype("<f8").tobytes()),
    )


def make_clean(r, msg, work):
    # Use the public archive's normalizer, pad and active interval for every transmitter.
    require(r["tx"] in ("kg7hf", "greybeard", "mars"), "unsupported public transmitter")
    base = matrix.Runner

    class TxRunner(base):
        def __call__(self, name, *opts, **kw):
            if name == "modem_tx_wav" and r["tx"] == "mars":
                name = "current_tx"
            return super().__call__(name, *opts, **kw)

    (work / "clean").mkdir()
    src = work / "in.bin"
    src.write_bytes(msg)
    matrix.Runner = TxRunner
    try:
        d, meta = matrix.clean_source(TOOLS, work, r["tx"], r["mode"], src, {})
    finally:
        matrix.Runner = base
    require(meta["payload_sha256"] == r["payload_sha256"], "clean payload")
    return d, meta


def truncate(x, r, meta):
    # Nominal frames from the detected active start, before EOM, pad or flush.
    rate = int(r["mode"][:-1])
    frame = 9600 if rate == 75 else 960 if rate == 2400 else 800
    preamble = 9600 * (3 if r["mode"].endswith("S") else 24)
    body = r["payload_bytes"] * 8
    half = (body * 48000 // (2 * rate * frame)) * frame
    cut = 24000 + preamble + half
    require(0 < half < body * 48000 / rate and cut < 24000 + meta["active_frames"], "cut")
    x[cut:] = 0
    return dict(cut_at=cut, cut_frame=frame, cut_origin="nominal-from-active-start")


def master(r, msg, work, frozen=None):
    file = work / "audio.wav"
    meta = {}
    if frozen:
        frozen_file = HERE / "frozen" / (r["id"] + ".wav")
        require(sha(frozen_file.read_bytes()) == frozen["wav"], "fixed replay input")
        shutil.copyfile(frozen_file, file)
        meta.update(frozen["metadata"], authority="frozen")
    elif r.get("published"):
        shutil.copyfile(HERE / "samples" / (r["id"] + ".wav"), file)
        require(sha(file.read_bytes()) == r["published"], "Paul sample")
        meta.update(authority="published", clean16_sha256=None)
    elif r["tx"] == "none":
        matrix.write_wav16(file, guard(r))
        meta.update(authority="synthetic", clean16_sha256=None)
    else:
        clean, info = make_clean(r, msg, work)
        meta.update(info, authority="regenerated")
        with (work / "render.log").open("w") as log:
            run = matrix.Runner(TOOLS, work, log)
            if r["sim"] == "none":
                rx, bits = matrix.read_wav(clean / "clean16.wav")
                require(bits == 16, "clean WAV")
                details = truncate(rx, r, info) if r["stimulus"] == "truncated" else {}
            elif r["sim"] == "m110d_chan":
                rx, details = modern(run, clean, r, work)
            else:
                require(r["sim"] in ("signal_lab", "pathsim", "hfchansim"), "simulator")
                cfg = dict(r, seed=r["channel_seed"], base=r["block_id"])
                rx, details = matrix.render(run, cfg, r["sim"], clean, info, work)
        meta.update(details)
        if r["sim"] != "none":
            meta.update(matrix.measure(rx, info["active_frames"]))
        meta["before_cut_pcm"] = sha(rx.astype("<i2").tobytes())
        matrix.write_wav16(file, rx[r["cut_samples"] :])
    rx, bits = matrix.read_wav(file)
    require(bits == 16 and 0 < len(rx) <= 180 * 48000, "master format and duration")
    pcm = rx.astype("<i2").tobytes()
    wav = sha(file.read_bytes())
    meta.update(
        wav=wav,
        pcm=sha(pcm),
        frames=len(rx),
        rail=int(np.sum((rx == 32767) | (rx == -32768))),
        payload_sha256=sha(msg),
        embedded_eom=msg.find(bytes.fromhex("d2a6a54d")),
    )
    if r["panel"] == "H":
        meta["historical"] = "identical" if wav == r["reference"] else "different-file"
    return file, pcm, meta


def adapters(file, pcm, profiles, work):
    require(set(profiles) <= {"MF", "ML", "KF", "KL"}, "unsupported public receiver")
    hashes = {}
    if "MF" in profiles:
        digest = hashlib.sha256()
        n = 0
        with (work / "iq.cf32").open("wb") as iq:
            for block in recording.iq_blocks(file):
                iq.write(block)
                digest.update(block)
                n += len(block)
        require(n == 8 * len(pcm), "analytic IQ length")
        hashes["MF"] = digest.hexdigest()
    for p in ("KF", "KL", "ML"):
        if p in profiles:
            hashes[p] = sha(pcm)
    return hashes

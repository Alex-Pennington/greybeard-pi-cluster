#!/usr/bin/env python3
"""cut.py on synthetic recordings: 8-PSK bursts at 1800 Hz in noise, never a real signal.  python3 -B test_cut.py"""
import contextlib, hashlib, io, json, sys, tempfile, unittest, wave
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cut, limits

RATE = 48000
T0 = "2030-01-01T00:00:00+00:00"


def psk(seconds, rng, fade_hz=0.0):
    n = round(seconds * RATE)
    phase = np.repeat(rng.integers(0, 8, n // 20 + 1), 20)[:n] * np.pi / 4       # 2400 baud
    t = np.arange(n) / RATE
    gain = np.abs(np.sin(np.pi * fade_hz * t + 0.6)) if fade_hz else 1.0         # down to nothing, fade_hz times a second
    return 4000 * gain * np.cos(2 * np.pi * 1800 * t + phase)


def signal(seconds, bursts, noise=60.0, seed=1, fade_hz=0.0):
    """bursts: (start, length) in seconds."""
    rng = np.random.default_rng(seed)
    x = rng.normal(0, noise, round(seconds * RATE)) if noise else np.zeros(round(seconds * RATE))
    for start, length in bursts:
        a, s = round(start * RATE), psk(length, rng, fade_hz)
        x[a:a + len(s)] += s
    return x.astype("<i2")


def record(folder, x, splits=(), origin=0, drop=(), gaps=None):
    """Rolling files as the recorder names them. splits: seconds; drop: file numbers that never got written."""
    at = [0, *(round(s * RATE) for s in splits), len(x)]
    for i, (a, b) in enumerate(zip(at, at[1:])):
        if i in drop:
            continue
        p = Path(folder) / f"rec-{i:05d}.wav"
        with wave.open(str(p), "wb") as w:
            w.setparams((1, 2, RATE, 0, "NONE", ""))
            w.writeframes(x[a:b].tobytes())
        side = dict(first_sample=origin + a, samples=b - a, sha256=hashlib.sha256(p.read_bytes()).hexdigest(),
                    gaps=(gaps or {}).get(i, []), start_utc=T0)
        Path(str(p) + ".json").write_text(json.dumps(side))
    return Path(folder) / "rec"


def line(start, length, mode="600S", receiver="serial", seed=7, size=1000):
    return dict(start=start, length_s=length, receiver=receiver, mode=mode, seed=seed, bytes=size)


class Cut(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def run_cut(self, prefix, *args, schedule=None):
        out = self.dir / "out"
        if schedule is not None:
            (self.dir / "sent.jsonl").write_text("".join(json.dumps(s) + "\n" for s in schedule))
            args = (*args, "--schedule", str(self.dir / "sent.jsonl"))
        with contextlib.redirect_stderr(io.StringIO()) as err, contextlib.redirect_stdout(io.StringIO()):
            code = cut.main([str(prefix), str(out), *args])
        segs = []
        if out.exists():
            for r in map(json.loads, (out / "PRIVATE-map.jsonl").read_text().splitlines()):
                if r["segment"]:
                    r["meta"] = json.loads((out / "segments" / (r["segment"] + ".json")).read_text())
                    with wave.open(str(out / "segments" / (r["segment"] + ".wav"))) as w:
                        self.assertEqual((w.getframerate(), w.getsampwidth(), w.getnchannels()), (RATE, 2, 1))
                        r["pcm"] = np.frombuffer(w.readframes(w.getnframes()), "<i2")
                    segs.append(r)
        return code, segs, err.getvalue()

    def holds(self, seg, x, burst, origin=0, quiet=1.0):
        """The segment is an unchanged stretch of x with the whole burst and that much quiet on both sides."""
        a = seg["first_sample"] - origin
        self.assertTrue(np.array_equal(seg["pcm"], x[a:a + seg["samples"]]))
        self.assertLessEqual(a, (burst[0] - quiet) * RATE)
        self.assertGreaterEqual(a + seg["samples"], (sum(burst) + quiet) * RATE)
        self.assertEqual(set(seg["meta"]), {"schema", "receiver", "mode", "known", "signal_s"})
        self.assertAlmostEqual(seg["meta"]["signal_s"], sum(b["length_s"] for b in seg["bursts"]), 3)
        self.assertLess(seg["meta"]["signal_s"], seg["samples"] / RATE)

    def test_level_finds_every_burst(self):
        bursts = [(5, 8), (20, 3), (30.5, 12)]
        for noise, fade in ((60, 0), (0, 0), (300, 0), (60, 1.0)):
            with self.subTest(noise=noise, fade=fade), tempfile.TemporaryDirectory(dir=self.dir) as d:
                x = signal(50, bursts, noise, fade_hz=fade)
                self.dir = Path(d)
                code, segs, _ = self.run_cut(record(d, x), "--receiver", "serial", "--mode", "600S")
                self.assertEqual((code, len(segs)), (0, 3))
                for seg, b in zip(segs, bursts):
                    self.holds(seg, x, b)
                    self.assertLess(seg["samples"], (b[1] + 3.5) * RATE)
                    self.assertIsNone(seg["meta"]["known"])
            self.dir = self.dir.parent

    def test_schedule_two_seconds_wrong(self):
        bursts = [(6, 8), (18, 3), (24, 12)]
        for noise, off in ((60, (2, -2, 2)), (60, (-2, 2, -1.3)), (60, (0, 0, 0))):
            with self.subTest(off=off), tempfile.TemporaryDirectory(dir=self.dir) as d:
                x = signal(45, bursts, noise)
                self.dir = Path(d)
                sent = [line(a + o, n, seed=i) for i, ((a, n), o) in enumerate(zip(bursts, off))]
                code, segs, err = self.run_cut(record(d, x), schedule=sent)
                self.assertEqual((code, len(segs), err), (0, 3, ""))
                for i, (seg, b) in enumerate(zip(segs, bursts)):
                    self.holds(seg, x, b)
                    self.assertLess(seg["samples"], (b[1] + 2.5) * RATE)
                    self.assertEqual(seg["meta"]["known"], [dict(generator="conformance", seed=i, bytes=1000)])
            self.dir = self.dir.parent

    def test_utc_schedule(self):
        x = signal(20, [(5, 8)])
        code, segs, _ = self.run_cut(record(self.dir, x), schedule=[line("2030-01-01T00:00:06Z", 8)])
        self.assertEqual((code, len(segs)), (0, 1))
        self.holds(segs[0], x, (5, 8))

    def test_burst_too_weak_to_see_is_cut_wide(self):
        x = signal(40, [(10, 8)], noise=30000 / 4)
        code, segs, err = self.run_cut(record(self.dir, x), schedule=[line(12, 8)])
        self.assertEqual((code, len(segs)), (0, 1))
        self.holds(segs[0], x, (10, 8))
        self.assertIn("NONE shows", err)

    def test_fading_never_moves_an_edge_inward(self):
        for seed in range(12):
            with self.subTest(seed=seed), tempfile.TemporaryDirectory(dir=self.dir) as d:
                x = signal(40, [(10, 14)], seed=seed, fade_hz=0.2 + seed / 10)
                self.dir = Path(d)
                _, segs, _ = self.run_cut(record(d, x), schedule=[line(10 + (seed % 5 - 2), 14)])
                self.holds(segs[0], x, (10, 14))
            self.dir = self.dir.parent

    def test_a_neighbour_is_not_taken_for_a_faded_burst(self):
        x = signal(30, [(10, 2), (12.5, 2)], noise=300)
        x[10 * RATE:12 * RATE] = x[5 * RATE:7 * RATE]        # the first is lost in the noise, the second as long
        code, segs, err = self.run_cut(record(self.dir, x), schedule=[line(11, 2, seed=0), line(13.5, 2, seed=1)])
        self.assertEqual((code, len(segs)), (0, 1))
        for b in ((10, 2), (12.5, 2)):
            self.holds(segs[0], x, b)
        self.assertIn("do not show both edges", err)

    def test_static_fades_and_wrong_times_together(self):
        rng = np.random.default_rng(1)
        for n in range(60):
            bursts, at = [], rng.uniform(3, 6)
            for _ in range(4):
                bursts.append((at, rng.uniform(1.5, 12)))
                at += bursts[-1][1] + rng.choice([0.5, 1.5, 3, 6])
            x = signal(at + 5, bursts, rng.choice([0, 100, 1000, 2500, 6000]), n, rng.choice([0, 0.15, 0.5, 2]))
            for _ in range(rng.integers(0, 4)):
                a = rng.integers(0, len(x) - 20000)
                x[a:a + rng.integers(500, 20000)] = rng.integers(-9000, 9000)
            sent = [line(a + rng.uniform(-2, 2), length, seed=i) for i, (a, length) in enumerate(bursts)]
            with self.subTest(n=n), tempfile.TemporaryDirectory(dir=self.dir) as d:
                self.dir = Path(d)
                try:
                    code, segs, _ = self.run_cut(record(d, x, splits=sorted(rng.uniform(1, at, 3))), schedule=sent)
                finally:
                    self.dir = self.dir.parent
                self.assertEqual((code, [b["line"] for s in segs for b in s["bursts"]]), (0, [1, 2, 3, 4]))
                for s in segs:
                    for b in s["bursts"]:
                        self.holds(s, x, bursts[b["line"] - 1], quiet=0)

    def test_close_bursts(self):
        for second, count in ((15.4, 2), (14.6, 1)):            # 1.4 s and 0.6 s after the first one's end
            with self.subTest(second=second), tempfile.TemporaryDirectory(dir=self.dir) as d:
                x = signal(40, [(8, 6), (second, 6)])
                self.dir = Path(d)
                code, segs, _ = self.run_cut(record(d, x), schedule=[line(8, 6), line(second, 6)])
                self.assertEqual((code, len(segs)), (0, count))
                self.holds(segs[0], x, (8, 6))
                self.holds(segs[-1], x, (second, 6))
                if count == 2:                                  # nothing of its neighbour
                    self.assertLessEqual(segs[0]["first_sample"] + segs[0]["samples"], second * RATE)
            self.dir = self.dir.parent

    def test_close_bursts_too_weak_to_part_share_a_segment(self):
        x = signal(40, [(8, 6), (16, 6)], noise=7500)
        code, segs, _ = self.run_cut(record(self.dir, x), schedule=[line(8, 6, seed=1), line(16, 6, seed=2)])
        self.assertEqual((code, len(segs)), (0, 1))
        self.holds(segs[0], x, (8, 14))
        self.assertEqual([k["seed"] for k in segs[0]["meta"]["known"]], [1, 2])

    def test_close_bursts_for_two_receivers_are_left_out(self):
        x = signal(40, [(8, 6), (16, 6)], noise=7500)
        code, segs, err = self.run_cut(record(self.dir, x), schedule=[line(8, 6), line(16, 6, "3200VL", "appc")])
        self.assertEqual((code, segs), (1, []))
        self.assertIn("LEFT OUT", err)

    def test_file_boundary_inside_a_burst(self):
        x = signal(40, [(8, 10), (25, 6)])
        code, segs, err = self.run_cut(record(self.dir, x, splits=(12.34, 13, 30), origin=987654), "--receiver", "serial")
        self.assertEqual((code, len(segs), err), (0, 2, ""))
        self.holds(segs[0], x, (8, 10), origin=987654)
        self.assertEqual(segs[0]["files"], ["rec-00000.wav", "rec-00001.wav", "rec-00002.wav"])

    def test_gap_named_by_the_recorder(self):
        x = signal(40, [(8, 10), (25, 6)])
        x[10 * RATE:10 * RATE + 4800] = 0
        for form in ([10 * RATE, 4800], dict(sample=10 * RATE, length=4800)):
            for args in (dict(schedule=[line(8, 10), line(25, 6)]), {}):
                with self.subTest(form=form, args=args), tempfile.TemporaryDirectory(dir=self.dir) as d:
                    self.dir = Path(d)
                    code, segs, err = self.run_cut(record(d, x, gaps={0: [form]}), *(() if args else ("--receiver", "serial")), **args)
                    self.assertEqual((code, len(segs)), (0, 2))
                    self.holds(segs[0], x, (8, 10))
                    self.assertIn("RECORDING GAP in seg-000001", err)
                    self.assertNotIn("seg-000002", err)
                    self.assertEqual((self.dir / "out/arm64.txt").read_text(), "seg-000001 gap\nseg-000002\n")
                    self.assertTrue(segs[0]["gaps"])
                self.dir = self.dir.parent

    def test_gap_from_a_missing_file(self):
        x = signal(40, [(8, 10), (25, 6)])
        prefix = record(self.dir, x, splits=(12, 13), drop=(1,))
        x[12 * RATE:13 * RATE] = 0
        code, segs, err = self.run_cut(prefix, "--receiver", "serial")
        self.assertEqual((code, len(segs)), (0, 2))
        self.holds(segs[0], x, (8, 10))
        self.assertIn("48000 samples are missing before rec-00002.wav", err)
        self.assertIn("RECORDING GAP in seg-000001", err)

    def test_wrong_input_is_refused(self):
        x = signal(20, [(5, 8)])
        prefix = record(self.dir, x, splits=(10,), gaps={1: [dict(where=3)]})
        self.assertIn("does not know", self.run_cut(prefix, "--receiver", "serial")[2])
        prefix = record(self.dir, x, splits=(10,))
        with open(str(prefix) + "-00001.wav", "r+b") as f:
            f.seek(1000)
            f.write(b"\x55\xaa")
        code, segs, err = self.run_cut(prefix, "--receiver", "serial")
        self.assertEqual((code, segs), (1, []))
        self.assertIn("rec-00001.wav: SHA-256 differs", err)
        self.assertFalse((self.dir / "out").exists())
        Path(str(prefix) + "-00001.wav.json").unlink()
        self.assertIn("no sidecar", self.run_cut(prefix, "--receiver", "serial")[2])
        self.assertIn("make the WAV first", self.run_cut(self.dir / "other", "--receiver", "serial")[2])

    def test_noise_only(self):
        prefix = record(self.dir, signal(120, []))
        code, segs, err = self.run_cut(prefix, "--receiver", "serial")
        self.assertEqual((code, segs), (1, []))
        self.assertIn("no burst found", err)
        self.assertFalse((self.dir / "out").exists())

    def test_node_by_length(self):
        x = signal(200, [(10, 150), (180, 8)])
        code, segs, _ = self.run_cut(record(self.dir, x), schedule=[line(10, 150, "75S"), line(180, 8, "75S")])
        self.assertEqual((code, [s["node"] for s in segs]), (0, ["x86", "arm64"]))
        self.assertEqual((self.dir / "out/x86.txt").read_text(), "seg-000001\n")
        long, short = "300 to 2400 bps, long", "300 to 2400 bps, short"
        for seconds, classes, node in ((1000, [long], "arm64"), (1000, [short], "x86"), (1300, [long], "x86"), (1500, [long], None),
                                       (1390, ["App D"], "arm64"), (1500, ["App D"], None), (1340, ["4800 bps"], None), (100, ["75 bps", "4800 bps"], "arm64")):
            self.assertEqual(cut.place(seconds, classes), node)

    def test_too_long_for_every_node_is_left_out_loudly(self):
        old = limits.X86_FILE
        self.addCleanup(setattr, limits, "X86_FILE", old)
        limits.X86_FILE = 130 * 2 * RATE
        x = signal(200, [(10, 150), (180, 8)])
        code, segs, err = self.run_cut(record(self.dir, x), schedule=[line(10, 150, "75S"), line(180, 8, "75S")])
        self.assertEqual((code, len(segs)), (3, 1))
        self.holds(segs[0], x, (180, 8))
        self.assertIn("too long for every node type", err)
        self.assertIn("INCOMPLETE: 1 bursts", err)

    def test_modes(self):
        for receiver, mode, cls in (("serial", "600S", "300 to 2400 bps, short"), ("serial", "2400L", "300 to 2400 bps, long"),
                                    ("serial", None, "75 bps"), ("serial", "4800S", "4800 bps"), ("appc", "4800S", "App C"),
                                    ("appc", "12800US", "App C"), ("appd", "D3S", "App D"), ("appd", "D13L", "App D")):
            self.assertEqual(limits.class_of(receiver, mode), cls)
        for receiver, mode in (("serial", "3200VL"), ("appc", "600S"), ("appd", "600S"), ("appd", "D14S"), ("serial", "600VL"), ("fm", None)):
            self.assertRaises(ValueError, limits.class_of, receiver, mode)

    def test_schedule_mistakes(self):
        prefix = record(self.dir, signal(20, [(5, 8)]))
        for bad, why in (([line(5, 8), line(8, 3)], "overlap"), ([line(5, 8) | {"note": 1}], "exactly"), ([line(5, 8, "9S")], "not one of"),
                         ([line(5, 8, seed=None)], "both null"), ([line(500, 8)], "no scheduled burst")):
            code, _, err = self.run_cut(prefix, schedule=bad)
            self.assertEqual(code, 1)
            self.assertIn(why, err)
        code, segs, err = self.run_cut(prefix, schedule=[line(5, 8), line(500, 8)])
        self.assertEqual((code, len(segs)), (3, 1))


if __name__ == "__main__":
    unittest.main()

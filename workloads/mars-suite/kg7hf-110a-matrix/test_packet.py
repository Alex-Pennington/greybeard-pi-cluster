"""Small deterministic parser controls. No binaries or archive required."""
from pathlib import Path
import tempfile
import unittest

from packet import counts, greybeard, inputs, kg7hf, receiver_hash

GOOD = """  payload_hex=4142
  eom=found eom_bit_errors=0
  exact_payload=yes expected_bytes=2 received_bytes=2 bit_errors=0 compared_bits=16 missing_bytes=0
summary decoded_bursts=1 exact_payloads=1 required_exact_payloads=1 audio_quality=pass
"""
MISS = "summary decoded_bursts=0 exact_payloads=0 required_exact_payloads=1 audio_quality=pass"


class Controls(unittest.TestCase):
    def test_delivery_and_miss(self):
        self.assertEqual(kg7hf(GOOD, 0, b"AB")[0]["exact"], 1)
        self.assertEqual(kg7hf(MISS, 1, b"AB")[1]["missing"], 2)
        self.assertEqual(counts(b"AXY", b"AB"), dict(mismatches=1, extra=1, missing=0))

    def test_kg7hf_failures(self):
        for text, rc in [(GOOD, -9), (MISS, 0), (GOOD + GOOD, 0), ("", 0),
                         (GOOD.replace("received_bytes=2", "received_bytes=3"), 0),
                         (GOOD.replace("4142", "4143"), 0)]:
            with self.subTest(rc=rc, text=text), self.assertRaises(ValueError):
                kg7hf(text, rc, b"AB")

    def test_greybeard_agreement_is_independent_of_delivery(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            line = "file=rx.wav same=1 whole_q=1.15 mode=8"
            for path in ("whole", "stream"):
                (folder / f"decoded.{path}.bin").write_bytes(b"AX")
                line += (f" {path}_bytes=2 {path}_exact=0 {path}_ok=0"
                         f" {path}_eom=1 {path}_hash={receiver_hash(b'AX')}")
            stats, details = greybeard(line, 0, b"AB", folder)
            self.assertEqual(stats["whole_exact"], 0)
            self.assertEqual(details["stream"]["mismatches"], 1)
            for text, rc in [(line, 1), (line.replace("whole_exact=0", "whole_exact=1"), 0),
                             (line.replace("stream_bytes=2", "stream_bytes=3"), 0),
                             (line.replace("rx.wav", "other.wav"), 0), (GOOD, 0)]:
                with self.subTest(text=text), self.assertRaises(ValueError):
                    greybeard(text, rc, b"AB", folder)

    def test_wrong_input(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "rx.wav").write_bytes(b"X")
            with self.assertRaises(ValueError):
                inputs(Path(tmp), {"wav_size": "1", "render_sha256": "0" * 64})


if __name__ == "__main__":
    unittest.main()

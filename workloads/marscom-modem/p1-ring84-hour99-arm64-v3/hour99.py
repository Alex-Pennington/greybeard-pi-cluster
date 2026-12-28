"""Modes, segment plan, test pattern and scoring of the P1 ring comparison. Standard library only: the task and the verifier
both import it, and the verifier runs on the controller without NumPy.

The 99 modes are those of greybeard-pi-cluster 19fd35c8f00a3be7ee7ef8d773c66b6ce8e73d20
workloads/mars-suite/recording-decode/modes.py, the list that greybeard-radioberry docs/HOURS_99.md makes its hours from.
The pattern and the bit order are those of greybeard-radioberry tools/bench_set.py (HOURS_99.md, "The signals").
"""
import hashlib

SERIAL = [f"{rate}{il}" for rate in (75, 150, 300, 600, 1200, 2400) for il in "SL"] + ["4800S"]
APPC = [f"C{rate}{il}" for rate in (3200, 4800, 6400, 8000, 9600) for il in ("US", "VS", "S", "M", "L", "VL")] + ["C12800US"]
APPD = [f"D{wid}{il}" for wid in range(14) for il in "USML" if (wid, il) != (0, "U")]
MODES = SERIAL + APPC + APPD
WID_BPS = (75, 150, 300, 600, 1200, 1600, 3200, 4800, 6400, 8000, 9600, 12000, 16000, 2400)

SEGMENT_S = 60            # seconds of data in one transmission
SEGMENTS = 60             # transmissions per mode: 3,600 s of data in all
SEED_BASE = 840000        # task seed = SEED_BASE + 100 * mode index + segment
SNR_DB = 40               # the bench cable of HOURS_99.md, "What the live receivers do with a whole hour"
ARMS = ("base", "cand")
PERIOD = 2047             # bytes after which the byte stream of the 2047-bit pattern repeats


def receiver(mode):
    return dict(C="appc", D="appd").get(mode[0], "serial")


def tool_name(mode):
    return mode.removeprefix("C")


def split(mode):
    body = mode.lstrip("CD")
    digits = body.rstrip("USMLV")
    return int(digits), body[len(digits):]


def bps(mode):
    n = split(mode)[0]
    return WID_BPS[n] if receiver(mode) == "appd" else n


def order(mode):
    """The bit sent first in each byte: Appendix D sends the highest, the others the lowest (bench_set.py)."""
    return "big" if receiver(mode) == "appd" else "little"


def seed(mode, segment):
    return SEED_BASE + 100 * MODES.index(mode) + segment


def segment_bytes(mode):
    return bps(mode) * SEGMENT_S // 8


def phase(mode, segment):
    """Byte offset into the repeating pattern where this segment starts: the data runs on unbroken from segment to segment."""
    return segment * segment_bytes(mode) % PERIOD


def _period_bits():
    """One period of the O.153 2^11-1 pattern in time order: 11 stages, all ones, output stage 11, stages 9 and 11 fed back."""
    state, bits = 0x7FF, []
    for _ in range(2047):
        bits.append(state >> 10)
        state = (state << 1 | (state >> 10 ^ state >> 8) & 1) & 0x7FF
    return bits


def _period_bytes(bit_order):
    bits = _period_bits() * 8                                   # 8 x 2047 bits = 2047 bytes
    out = bytearray()
    for i in range(0, len(bits), 8):
        b = bits[i:i + 8]
        if bit_order == "little":
            b = b[::-1]
        out.append(int("".join(map(str, b)), 2))
    return bytes(out)


def payload(mode, segment):
    """The bytes given to the transmitter for one segment."""
    whole = _period_bytes(order(mode))
    start, count = phase(mode, segment), segment_bytes(mode)
    reps = (start + count) // PERIOD + 1
    return (whole * reps)[start:start + count]


def found_mode(kind, decoded):
    """The receiver's name for the mode, as hours_decode.py maps it."""
    mode = decoded or "none"
    if kind == "appd" and mode.startswith("WID"):
        wid, _, interleaver = mode[3:].partition(" ")
        mode = f"D{wid}{interleaver[:1].upper()}"
    return mode


def errors(sent, got):
    """Positional count, as the modem runner's count_errors_stream: missing and extra bits are errors."""
    m = min(len(sent), len(got))
    wrong = bin(int.from_bytes(sent[:m], "big") ^ int.from_bytes(got[:m], "big")).count("1") if m else 0
    missing, extra = (len(sent) - m) * 8, (len(got) - m) * 8
    return dict(bits_sent=8 * len(sent), delivered_bits=8 * len(got), wrong=wrong, missing=missing, extra=extra,
                bit_errors=wrong + missing + extra)


def exact(mode, arm):
    """hours_decode.py's rule: the right mode, one message, the end of message and every bit right."""
    return (arm.get("failed") is None and arm["found"] == tool_name(mode) and arm["messages"] == 1 and arm["eom"]
            and arm["bit_errors"] == 0)


def sha256(data):
    return hashlib.sha256(data).hexdigest()


FAILED_MAX = 400        # characters of an arm's `failed` message: task.py keeps the last 400 of the error text
SAME_KEYS = ("got_sha256", "found", "messages", "eom", "failed")


def same_arms(b, c):
    """The task's own rule for its `identical` flag: the arms agree on every key, a failure message included."""
    return all(b[k] == c[k] for k in SAME_KEYS)


def segment_verdict(r):
    """The verdict of one accepted segment, recomputed from its two arms and never from the task's `identical` flag.

    failed     both arms failed: there is no comparison, and the flag may say identical because the two messages agree
    differs    the arms are not the same, which includes exactly one arm failed (a crash in one arm is a finding)
    identical  neither arm failed and the arms agree on every key
    """
    b, c = r["arms"]["base"], r["arms"]["cand"]
    if b["failed"] is not None and c["failed"] is not None:
        return "failed"
    return "identical" if same_arms(b, c) else "differs"

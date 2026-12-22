"""Receiver probes. No expected bytes or channel settings are passed to a receiver."""

import math
import os
import re
import select
import struct
import subprocess
import threading
import time
from collections import Counter
from contextlib import contextmanager

import matrix
import stream_rx
from plan import HERE, require

BIN = HERE / "bin"


def fields(s):
    return dict(re.findall(r"(?:^|\s)([a-z0-9_]+)=(\S+)", s))


def run(work, exe, *args, stdin=None, timeout=900):
    p = subprocess.run(
        [BIN / exe, *map(str, args)],
        cwd=work,
        stdin=stdin or subprocess.DEVNULL,
        capture_output=True,
        timeout=timeout,
    )
    require(p.returncode in (0, 1), f"{exe} failed ({p.returncode})")
    return p.stdout.decode(errors="replace"), p.stderr.decode(errors="replace"), p.returncode


def markers(text):
    hits = Counter(re.findall(r"^study (\w+ \d+ \d+)$", text, re.M))
    return dict(hits)


def fit_stats(text):
    # One row per active MMSE instance. Unsupported measurements stay empty.
    groups = re.findall(r"^fit (\d+) (\d+) (\d+) (\d+) (\d+) (\d+) (\S+)$", text, re.M)
    return [[*map(int, row[:6]), float(row[6])] for row in groups]


def mf(work, stock):
    with (work / "iq.cf32").open("rb") as iq:
        text, log, rc = run(
            work,
            "m110a_rx" if stock else "study_rx",
            "--format",
            "cf32",
            "--rate",
            96000,
            "--offset",
            10000,
            "--dial",
            0,
            "--max-secs",
            180,
            "-",
            stdin=iq,
        )
    summary = re.findall(r"(\d+) preamble\(s\) found, (\d+) decoded with success", log)
    require(len(summary) == 1, "recording summary")
    acquired, accepted = map(int, summary[0])
    headers = re.findall(r"^msg=.*$", text, re.M)
    payloads = re.findall(r"^  hex=([0-9a-fA-F]*)$", text, re.M)
    require(len(headers) == len(payloads), "recording message count")
    messages = []
    for i, (head, data) in enumerate(zip(headers, payloads), 1):
        h = fields(head)
        require(int(h["msg"]) == i and int(h["bytes"]) == len(bytes.fromhex(data)), "recording framing")
        quality = float(h["quality_db"])
        messages.append(
            dict(
                data=data.lower(),
                mode=h["mode"],
                start_s=float(h["start_s"]),
                quality=quality if math.isfinite(quality) else None,
                block_quality=h["block_quality_db"],
                complete=h["eom"] == "1",
                accepted=h["success"] == "1",
                eom=h["eom"] == "1",
                eom_source="receiver",
                hits=int(h["preamble_hits"]),
                metric=h["acq_metric"],
            )
        )
    require(
        accepted == sum(m["accepted"] for m in messages) and rc == int(not accepted), "recording exit"
    )
    return dict(
        messages=messages, acquired=acquired, markers=markers(log), fits=fit_stats(log), exit_code=rc
    )


def kg(work, low, long_record, live):
    if live:
        flags = ["--receiver", "live", "--cw-cancel"]
    else:
        flags = [
            "--single-burst",
            *(matrix.PAUL_75 if low else matrix.PAUL_SISO),
            "--maximum-payload-octets",
            "16384" if long_record else "4096",
        ]
    text, log, rc = run(work, "m110_app_decode", "audio.wav", *flags)
    summary = re.findall(r"^summary decoded_bursts=.*$", text, re.M)
    require(len(summary) == 1 and fields(summary[0]).get("audio_quality") == "pass", "KG7HF summary")
    count = int(fields(summary[0])["decoded_bursts"])
    starts = list(map(fields, re.findall(r"^burst=\d+ start=.*$", text, re.M)))
    bodies = re.findall(r"^  payload_hex=([a-fA-F0-9]*)$", text, re.M)
    ends = re.findall(r"^  eom=(found|not-found) eom_bit_errors=(\d+)$", text, re.M)
    require(count == len(starts) == len(ends) and (live or count <= 1), "KG7HF bursts")
    require(len(bodies) == count and rc in (0, 1), "KG7HF payloads")
    messages = []
    result = dict(messages=messages, acquired=count, markers={}, exit_code=rc, settings=flags)
    if live:
        lines = re.findall(r"^live_summary .*$", text, re.M)
        require(len(lines) == 1, "KG7HF live summary")
        live_summary = {k: int(v) for k, v in fields(lines[0]).items()}
        require(live_summary["bursts"] == count, "live burst count")
        result["native"] = live_summary
        records = re.findall(r"^pace (\d+) (\d+) (\d+) (\d+) (\d+) (\d+)$", log, re.M)
        require(len(records) == 1, "KG7HF clock trace")
        blocks, wall, stalls, late, starvation, wake = map(int, records[0])
        result["clock"] = dict(
            blocks=blocks,
            supplied=240 * blocks,
            wall_us=wall,
            stalls=stalls,
            worst_us=late,
            starved=starvation,
            wake_us=wake,
            drops=0,
            settled=bool(live_summary["settled"]),
            fallback=False,
        )
        chunks = [
            list(map(int, s)) for s in re.findall(r"^dte (\d+) (\d+) (\d+) (\d+) (\d+)$", log, re.M)
        ]
        close = [list(map(int, s)) for s in re.findall(r"^close (\d+) (\d+)$", log, re.M)]
        routes = list(map(fields, re.findall(r"^burst=\d+ close .*$", text, re.M)))
        selections = list(map(fields, re.findall(r"^  selection=.*$", text, re.M)))
        require(count == len(routes) == len(selections) == len(close), "live closure count")
        require(
            {int(s["sequence"]) for s in starts} == {k for k, _ in close}
            and all(c[0] in dict(close) for c in chunks),
            "live event identities",
        )
        starts = [{int(a["sequence"]): a for a in starts}[i] for i, _ in close]
    for i, (start, data, (status, errors)) in enumerate(zip(starts, bodies, ends)):
        rate, il = start["mode"].split("/")
        eom = status == "found"
        m = dict(
            mode=rate + il[0].upper(),
            data=data.lower(),
            complete=eom,
            eom=eom,
            eom_source="receiver",
            eom_bit_errors=int(errors),
            accepted=None,
            quality=None,
            start_s=float(start["start"]),
            correlation=start["correlation"],
        )
        if live:
            sid, closed = close[i]
            require(int(routes[i]["sequence"]) == sid, "KG7HF close order")
            events = [c[1:] for c in chunks if c[0] == sid]
            require(sum(c[2] for c in events) == len(bytes.fromhex(data)), "KG7HF callback length")
            m.update(
                sequence=sid,
                chunks=events,
                close_us=closed,
                route=routes[i]["route"],
                selection=selections[i]["selection"],
                deferred=bool(events and all(c[3] for c in events)),
            )
        messages.append(m)
    return result


@contextmanager
def technique(v):
    previous = os.environ.pop("M110_STUDY", None)
    if v != "stock":
        os.environ["M110_STUDY"] = v
    try:
        yield
    finally:
        os.environ.pop("M110_STUDY", None)
        if previous is not None:
            os.environ["M110_STUDY"] = previous


class Clock:
    """Measure producer wake delay separately from blocked writes and accumulated lag."""

    def __init__(self, rate):
        self.rate = rate
        self.start = self.last = time.monotonic_ns()
        self.sent = 0
        self.stats = dict(
            blocks=0,
            stalls=0,
            worst_us=0,
            starved=0,
            wake_us=0,
            drops=0,
            max_write_us=0,
            settled=True,
            fallback=False,
        )

    def us(self):
        return (time.monotonic_ns() - self.start) // 1000

    def write(self, pcm, target):
        n = len(pcm) // 2
        ready = time.monotonic_ns()
        ideal = self.start + (self.sent + n) * 10**9 // self.rate
        due = max(ideal, self.last + n * 10**9 // self.rate - 100000)
        if ready < due:
            time.sleep((due - ready) / 1e9)
        self.last = time.monotonic_ns()
        wake = (self.last - max(ready, due)) // 1000
        s = self.stats
        s["wake_us"] = max(s["wake_us"], wake)
        s["starved"] += int(wake > 10000)
        s["stalls"] += int(ready > due + 10000000)
        require(target.write(pcm) == len(pcm), "short write")
        target.flush()
        end = time.monotonic_ns()
        s["max_write_us"] = max(s["max_write_us"], (end - self.last) // 1000)
        s["worst_us"] = max(s["worst_us"], (end - ideal) // 1000)
        self.sent += n
        s["blocks"] += 1

    def finish(self):
        return dict(self.stats, supplied=self.sent, wall_us=self.us())


def ml(work, pcm, stock):
    # Use the station's actual host and Appendix A client. Feed the child directly
    # at 480 frames every 10 ms. Preserve every delivery, including partial bursts.
    L = stream_rx._live("live_110a")
    exe = "observed_lan" if stock else "study_lan"
    log = work / "modem.log"
    for attempt in range(5):
        log.write_bytes(b"")
        port = stream_rx._free_base()
        modem = L.Modem(str(BIN / exe), port, str(work), rx_110d=False)
        time.sleep(0.3)
        if modem.p.poll() is None:
            break
        modem.stop()
    else:
        raise RuntimeError("station host did not start")
    dte = L.Dte(port)
    messages, errors = [], []
    current = None
    clock = None
    fed = threading.Event()
    thread = None

    def feed():
        try:
            for i in range(0, len(pcm), 960):
                clock.write(pcm[i : i + 960], modem.p.stdin)
            for _ in range(200):
                clock.write(bytes(960), modem.p.stdin)
        except Exception as e:
            errors.append(e)
        finally:
            try:
                modem.p.stdin.close()
            except OSError as e:
                errors.append(e)
            fed.set()

    last = time.monotonic()

    def poll():
        nonlocal current, last
        require(modem.p.poll() is None, "station host exited early")
        if select.select([dte.sock], [], [], 0.05)[0]:
            for cmd, p in dte.read():
                if cmd not in (L.C_CARRIER, L.C_DATA_TRANSFER):
                    continue
                last = time.monotonic()
                now = clock.us() if clock else 0
                if cmd == L.C_CARRIER:
                    require(len(p) >= 9, "short carrier packet")
                    state, rate, bf = struct.unpack_from("!BII", p)
                    if state == 1:
                        require(current is None, "overlapping carrier opens")
                        current = dict(
                            data="",
                            mode=L.mode_of(rate, bf)[0],
                            carrier_us=now,
                            rate=rate,
                            blocking=bf,
                            chunks=[],
                            packets=[],
                            complete=False,
                            eom=None,
                            eom_source="unavailable",
                            accepted=None,
                            quality=None,
                        )
                        messages.append(current)
                    elif current is not None:
                        current["close_us"] = now
                        current = None
                else:
                    require(current is not None and len(p) >= 13, "unframed transfer")
                    order, ident, data = p[0], bytes(p[1:13]), p[13:]
                    current["chunks"].append([now, clock.sent, len(data), order])
                    current["packets"].append(ident.hex())
                    current["data"] += data.hex()
                    if order in (L.ORDER_FIRST_AND_LAST, L.ORDER_LAST):
                        current["complete"] = True
        dte.keepalive()

    try:
        deadline = time.monotonic() + stream_rx.SETUP_S
        while not dte.up:
            require(time.monotonic() < deadline, "DTE handshake timeout")
            if dte.sock is None:
                try:
                    dte.connect()
                except OSError:
                    dte.close()
                    time.sleep(0.2)
                    continue
            poll()
        clock = Clock(48000)
        thread = threading.Thread(target=feed, daemon=True)
        thread.start()
        deadline = time.monotonic() + 600 + len(pcm) / 96000
        while True:
            require(time.monotonic() < deadline, "station settle timeout")
            poll()
            if fed.is_set():
                require(not errors, "incomplete station input")
                if (
                    current is None
                    and time.monotonic() - last >= stream_rx.QUIET_S
                    and b"input ended" in log.read_bytes()
                ):
                    break
        for m in messages:
            if m["packets"]:
                result = modem.result(bytes.fromhex(m["packets"][-1]))
                m.update(
                    verdict=result[0],
                    quality=result[1],
                    accepted=None if result[0] == L.MISSING_VERDICT else result[0] == "accepted",
                )
    finally:
        dte.close()
        modem.stop()
        if thread is not None:
            thread.join(2)
    text = log.read_text(errors="replace")
    reads = re.findall(r"^observer read (\d+)$", text, re.M)
    require(reads == [str(len(pcm) // 2 + 96000)], "station sample count")
    ends = [
        list(map(int, e)) for e in re.findall(r"^observer end (\d+) (\d+) (\d+) (\d+)$", text, re.M)
    ]
    cuts = [int(x) for x in re.findall(r"^observer cut (\d+)$", text, re.M)]
    forced = re.findall(r"^observer forced (\d+)$", text, re.M)
    fallbacks = re.findall(r"^observer fallback (\d+)$", text, re.M)
    drops = text.count("(dropped)") + text.count("burst dropped")
    if len(messages) == len(ends) == 1 and not forced and not drops:
        messages[0].update(eom=bool(ends[0][2]), eom_source="stream-finish")
    blocks = [
        list(map(int, row))
        for row in re.findall(r"^observer block (\d+) (\d+) (\d+) (\d+) (\d+) (\d+) (\d+)$", text, re.M)
    ]
    s = clock.finish()
    s.update(drops=drops + modem.dropped_blocks, fallback=bool(fallbacks or forced))
    preambles = text.count("rx: preamble sync at")
    return dict(
        messages=messages,
        acquired=max(len(messages), preambles),
        markers=markers(text),
        clock=s,
        ends=ends,
        blocks=blocks,
        fits=fit_stats(text),
        cuts=cuts,
        forced=len(forced),
        fallbacks=len(fallbacks),
        read_samples=int(reads[0]),
        preambles=preambles,
    )

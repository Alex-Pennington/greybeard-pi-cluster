#!/usr/bin/env python3
"""Decode one recorded segment with the station's live receiver and write one text record. Runs from the bundle's root.

    python3 -I decode_task.py --segment NAME.wav --task-id ID --out RECORD.txt --work-dir DIR

NAME.json beside the WAV describes it (recording-segment/1, README.md). The receiver is driven by the unmodified
receive functions of the bundle's conformance/stream_rx.py. Those return the longest burst only, so this script listens
in on the station's classes they use and keeps every burst. timing_task.py (../receiver-timing) measures the receiver.
Exit 0: a record was written, whatever was decoded. Exit 2: no record (bad input, or the receiver did not run).
"""
import argparse, hashlib, json, os, platform, re, subprocess, sys
sys.dont_write_bytecode = True
from pathlib import Path

try:
    ROOT = Path(__file__).resolve().parent
except NameError:                                     # a runner that execs the source without __file__
    ROOT = Path(sys.argv[0]).resolve().parent
sys.path[:0] = [str(ROOT), str(ROOT / "conformance"), str(ROOT / "pylib")]
import record

TOOL = {"serial": "m110_lan", "appc": "appc_rx", "appd": "m110d_rx"}
FINAL = re.compile(r"rx: burst (\d+) \(([\d.]+)-([\d.]+) s of input\)")
FAILED = re.compile(r"rx: burst of [\d.]+ s not decoded")        # names no burst: it is the oldest one still open


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for piece in iter(lambda: f.read(1 << 20), b""):
            h.update(piece)
    return h.hexdigest()


def serial(S, R, tools, wav):
    """m110_lan over its data socket. The bits, EOM and mode come from the socket; the log has the times and quality."""
    L, taps, verdicts = S._live("live_110a"), [], {}

    class Bursts(S._Bursts):
        def __init__(self, live):
            super().__init__(live)
            taps.append(self)
    ask = L.Modem.result

    def result(modem, wanted):
        """The modem gives each burst's verdict once and in order; stream_rx asks for one burst's only."""
        if not verdicts:
            for b in everything():
                if b["packet_id"]:
                    verdicts[b["packet_id"]] = ask(modem, b["packet_id"])
        return verdicts[wanted]

    def everything():
        return taps[-1].done + ([taps[-1].cur] if taps[-1].cur else [])
    S._Bursts, L.Modem.result = Bursts, result
    S.receive_serial(tools, wav, Path("."), {})
    got = everything()
    groups, unread = read_log(Path("lan/modem.log").read_text(errors="replace").splitlines())
    if len(groups) != len(got):
        raise R.RunError(f"m110_lan announced {len(got)} bursts on its socket and {len(groups)} in its log")
    out = []
    for b, (start, end, lines) in zip(got, groups):
        verdict, quality, special, _ = verdicts.get(b["packet_id"], (None,) * 4)
        lines.append(f"verdict={verdict} quality_db={quality}")
        out.append(dict(start_s=start, end_s=end, mode=special or L.mode_of(b["rate"], b["bf"])[0] or "unknown",
                        eom="yes" if b["last"] else "no", rx=lines, data=bytes(b["data"])))
    return out, unread


def read_log(lines):
    """The log lines of each decoded burst, as (start, end, lines), and those of bursts found but never announced as
    received. The search for the next burst runs ahead of the decoder, so the lines of two bursts are mixed: a line
    that names a burst is that burst's, and a preamble report belongs to the next burst whose decode ends."""
    named, order, final, pending, carriers = {}, [], {}, [], 0
    for line in lines:
        n, failed = re.search(r"\bburst (\d+)\b", line), FAILED.search(line)
        if failed:
            n = next(([None, n] for n in order if n not in final), None)
        if line.startswith("[RX PREAMBLE]"):
            pending.append(line)
        elif "rx: carrier detected" in line:
            carriers += 1
        elif n:
            n = int(n[1])
            if n not in named:
                named[n] = []
                order.append(n)
            named[n].append(line)
            if failed or FINAL.search(line):
                named[n] += pending
                final[n] = carriers > 0
                pending, carriers = [], 0
    read, unread = [], []
    for n in order:
        text = "\n".join(named[n])
        sync, end, whole = re.search(r"preamble sync at ([\d.]+) s", text), re.search(r"ends at ([\d.]+) s", text), FINAL.search(text)
        if final.get(n):
            read.append((sync[1] if sync else whole[2] if whole else "unknown",
                         end[1] if end else whole[3] if whole else "unknown", named[n]))
        else:
            unread.append(named[n])
    return read, unread


def appc(S, R, tools, wav):
    """appc_rx: one JSON line per burst, and a payload file for each burst it calls clean."""
    rows, run = [], R._run_to

    def run_to(cmd, out, blocks=None):
        answer = run(cmd, out, blocks)
        for line in Path(out).read_text(errors="replace").splitlines():
            if line.startswith("{") and json.loads(line).get("type") == "burst":
                rows.append((line, json.loads(line)))
        for i, (line, b) in enumerate(rows):          # receive_appc deletes the files
            rows[i] = line, b, Path(b["payload_file"]).read_bytes() if b.get("payload_file") else b""
        return answer
    R._run_to = run_to
    S.receive_appc(tools, wav, Path("."), {})
    return [dict(start_s=b["start_s"], end_s=b["end_s"], mode=b["mode"], eom="yes" if b.get("eom") else "no", rx=[line],
                 data=data) for line, b, data in rows], []


def appd(S, R, tools, wav):
    """m110d_rx: one block of KEY=VALUE lines per burst. The payload is its text= line, kept as bits, not as a line."""
    L, reports = S._live("live_110d"), []             # puts the bundle's tools/ on the path
    from modem_payload import unescape_110d

    class Output(L.ModemOutput):
        def read(self, chunk):
            for report in super().read(chunk):
                reports.append(dict(report[0]))
                yield report
    L.ModemOutput = Output
    S.receive_appd(tools, wav, Path("."), {})
    out, unread = [], []
    for m in reports:
        lines = [f"{k}={v}" for k, v in m.items() if k != "text"]
        if m.get("acquired") != "1" or m.get("wid_checksum") != "ok":            # stream_rx's rule for a burst
            unread.append(lines)
            continue
        data = unescape_110d(m["text"]) if m.get("payload") == "decoded" and m.get("text") is not None else b""
        out.append(dict(start_s=m.get("stream_start_s", "unknown"), end_s=m.get("stream_end_s", "unknown"),
                        mode=f"D{m['wid']}{m['interleaver'][:1].upper()}", eom="yes" if m.get("eom") == "1" else "no",
                        rx=lines, data=data))
    return out, unread


def main(argv):
    p = argparse.ArgumentParser()
    for name in ("--segment", "--task-id", "--out", "--work-dir"):
        p.add_argument(name, required=True)
    a = p.parse_args(argv)
    wav, out = Path(a.segment).resolve(), Path(a.out).resolve()
    try:
        meta = record.check_segment(json.loads(wav.with_suffix(".json").read_text()))
    except (OSError, ValueError, record.BadRecord) as e:
        print(f"no record: {e}", file=sys.stderr)
        return 2
    kind = meta["receiver"]
    import timing_task as T
    os.waitpid, subprocess.Popen = T._waitpid, T.Popen              # before the runner is imported
    import runner_lib as R, stream_rx as S
    Path(a.work_dir).mkdir(parents=True, exist_ok=True)
    os.chdir(a.work_dir)                              # relative paths, so that no line of a receiver names a real one
    try:
        w = R.Wav(wav)
        if w.fs != S.STREAM_RATE:
            raise R.RunError(f"the segment is {w.fs} Hz, not {S.STREAM_RATE}")
        bursts, unread = dict(serial=serial, appc=appc, appd=appd)[kind](S, R, R.Tools(ROOT / "build"), wav)
    except R.RunError as e:
        print(f"no record: {e}", file=sys.stderr)
        return 2
    runs = [r for r in map(T.finished, T.RUNS) if r]
    if not runs:
        print("no record: the receiver was not measured", file=sys.stderr)
        return 2
    top = max(runs, key=lambda r: r["peak_mib"])
    text = record.write(dict(
        task_id=a.task_id, segment=wav.stem, input_sha256=sha256(wav), receiver=TOOL[kind],
        receiver_sha256=sha256(ROOT / record.RECEIVERS[kind]), modem_commit=(ROOT / "modem_commit.txt").read_text().strip(),
        machine=platform.machine(), expected_mode=meta["mode"] or "none", signal_s=meta["signal_s"],
        length_s=round(w.n / w.fs, 3), known=meta["known"], bursts=bursts, unread=unread,
        cpu_s=round(sum(r["cpu_s"] for r in runs), 2), peak_mib=top["peak_mib"], peak_source=top["peak_source"]))
    record.read(text)                                 # refuses a record that would not read back
    out.write_text(text)
    c = record.counts(record.read(text))
    print(f"{a.task_id} {wav.stem}: " + " ".join(f"{k}={v}" for k, v in c.items()))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

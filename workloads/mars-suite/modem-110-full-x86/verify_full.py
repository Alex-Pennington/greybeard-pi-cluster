#!/usr/bin/env python3
"""Accept or reject one finished modem-110-full-x86 attempt. Standard library only, read-only.

  verify_full.py --task-id ID --seed S --attempt-dir DIR --exit CODE

ID is `conformance/ROW/dSEEDcSEED` (the file decoders) or `conformance/ROW__stream/dSEEDcSEED` (the live stream
receivers). DIR is one attempt's directory: DIR/records/ holds the runner's one record and DIR/exit its exit
status, which must equal --exit. Exit 0 = accepted, 1 = rejected (the reason is on stderr). Only the exit status
counts. The verifier opens no file for writing, makes no temp file and uses no network.

What it binds, none of it read from the record: the row, rate, kind, BER limit, row SNR, family and full
duration come from row_table.tsv (the pinned table resolution), the modem commit from modem_commit.txt and the
memory guard from limits.tsv, all in the bundle beside this file. The receive path comes from the task ID: a
file task needs the file record (named ROW__conformance__dScS.json, no `rx_path` or `rx_path` "file", no
`rx_stream`, the file decoder in `mode_run.rx_tool`), a stream task the stream record (named
ROW__conformance__dScS__stream.json, `rx_path` "stream", `rx_stream`, the live receiver in `mode_run.rx_tool` and
`modem.rx_command`). Every record of both paths carries the one commit in modem_commit.txt, so the 182 records
of a run are on one modem commit. The record must be a conformance record
(`record_class` conformance, `conformance` true, `duration.full_length` true, no override) of the whole row
at the dispatched seed, made on an x86_64 host (mARScom-modem#32). The verdict is derived from the runner's scoring rules (runner_lib.py: BER rows,
acquired and errors at most floor(max_ber x bits); sync rows, acquired, EOM and no missing or extra bits) and
must equal the recorded one. A run error (exit 2) or a gap (exit 3) is never accepted. A `fail` result
(exit 1) is accepted: it is a finished conformance result, not a run fault.
"""
import argparse, json, math, re, sys
from decimal import Decimal
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCHEMA = "mARScom-conformance-record/1"
REPO = "Alex-Pennington/mARScom-modem"
SMOKE_TASK = "conformance/110D-D-wid10L-doppler-shift-p75/d1c1"
SMOKE_ANSWER = {"bit_errors": None,      # not enforced: at modem a5ab69c this row gave 20 errors and received_sha256
                "received_sha256": None}  # e6d7476d62e35fd64e14e7babf139c5c1a56a6459d4339908cc32d9cc3bc5e04 (the Gangleri
                                          # shakedown's answer, reproduced); m110d_rx changed on the way to the pin, and a
                                          # full-length row is not run off the cluster, so the first cluster smoke sets both
HEX64 = re.compile(r"^[0-9a-f]{64}$")
TASK = re.compile(r"^conformance/([0-9A-Za-z_-]+)/d([0-9]+)c([0-9]+)$")
STREAM_SUFFIX = "__stream"
# The receiver each family runs on each path, as the pinned runner's record names it (mode_run.rx_tool, and the
# first word of modem.rx_command), and the flag its stream command line carries (conformance/README.md).
RX_TOOL = {("serial", "file"): "m110a_rx", ("serial", "stream"): "m110_lan",
           ("appc", "file"): "appc_rx", ("appc", "stream"): "appc_rx",
           ("appd", "file"): "m110d_rx", ("appd", "stream"): "m110d_rx"}
STREAM_FLAG = {"serial": "--rx-fast", "appc": "--stream-48k", "appd": "--stream"}


class Reject(Exception):
    pass


def need(cond, msg):
    if not cond:
        raise Reject(msg)


def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def walk_finite(v, path="record"):
    if isinstance(v, float):
        need(math.isfinite(v), f"{path} is not finite")
    elif isinstance(v, dict):
        for k, x in v.items():
            walk_finite(x, f"{path}.{k}")
    elif isinstance(v, list):
        for i, x in enumerate(v):
            walk_finite(x, f"{path}[{i}]")


def no_const(name):
    raise Reject(f"record holds the non-JSON constant {name}")


def load_table():
    t = {}
    for line in (HERE / "row_table.tsv").read_text().splitlines():
        rid, rate, kind, mb, snr, fam, dur = line.split("\t")
        t[rid] = dict(rate=int(rate), kind=kind, max_ber=None if mb == "-" else float(mb), snr=int(snr),
                      family=fam, duration=int(dur))
    return t


def load_limits():
    """{task: dict} from limits.tsv: a task is a row (file path) or row__stream (stream path)."""
    lines = (HERE / "limits.tsv").read_text().splitlines()
    head = lines[0].split("\t")
    return {l.split("\t")[0]: dict(zip(head, l.split("\t"))) for l in lines[1:]}


def pass_line_errors(max_ber, bits):
    """The runner's floor(max_ber x bits) in exact decimal (runner_lib.pass_line_errors)."""
    if max_ber is None:
        return None
    return int((Decimal(repr(float(max_ber))) * Decimal(int(bits))).to_integral_value(rounding="ROUND_FLOOR"))


def verify(task_id, seed, attempt_dir, exit_arg):
    m = TASK.match(task_id)
    need(m is not None, f"task id {task_id!r} is not conformance/ROW/dSEEDcSEED")
    task = m.group(1)
    stream = task.endswith(STREAM_SUFFIX)
    row = task[:-len(STREAM_SUFFIX)] if stream else task
    path = "stream" if stream else "file"
    need(is_int(seed) and int(m.group(2)) == seed == int(m.group(3)), f"task id {task_id!r} does not carry seed {seed}")
    need(row in (HERE / "rows.txt").read_text().split("\n"), f"row {row!r} is not in rows.txt")
    t, lim = load_table()[row], load_limits()[task]
    need(lim["row"] == row and lim["rx_path"] == path, f"limits.tsv row {task!r} is not {row!r} on the {path} path")
    commit = (HERE / "modem_commit.txt").read_text().strip()
    d = Path(attempt_dir)
    need(d.is_dir(), f"attempt directory {d} is missing")
    ex = d / "exit"
    need(ex.is_file(), "no exit file: the task is incomplete")
    txt = ex.read_text().strip()
    need(re.fullmatch(r"[0-9]+", txt) is not None, f"exit file holds {txt!r}, not an exit status")
    code = int(txt)
    need(is_int(exit_arg) and code == exit_arg, f"exit file {code} differs from the worker's exit {exit_arg}")
    need(code in (0, 1), f"exit status {code}: run error or gap, no valid result")
    rd = d / "records"
    need(rd.is_dir(), "no records directory: the task is incomplete")
    name = f"{row}__conformance__d{seed}c{seed}{STREAM_SUFFIX if stream else ''}.json"
    found = sorted(p.name for p in rd.iterdir())
    need(found == [name], f"expected exactly the record {name}, found {found}")
    need((rd / name).is_file(), f"{name} is not a regular file")
    r = json.loads((rd / name).read_text(), parse_constant=no_const)
    need(isinstance(r, dict), "record is not an object")
    walk_finite(r)
    need(r.get("schema") == SCHEMA, f"schema {r.get('schema')!r}")
    mo = r.get("modem")
    need(isinstance(mo, dict) and mo.get("repository") == REPO, f"modem.repository {(mo or {}).get('repository')!r}")
    need(mo.get("commit") == commit, f"modem.commit {mo.get('commit')!r} is not the pinned {commit}")
    need(mo.get("tree_dirty") is False, "modem.tree_dirty is not false")
    need(r.get("row_id") == row, f"row_id {r.get('row_id')!r} is not {row}")
    if stream:
        need(r.get("rx_path") == "stream", f"rx_path {r.get('rx_path')!r} is not 'stream' on a stream task")
        need(isinstance(r.get("rx_stream"), dict), "stream record lacks rx_stream")
    else:
        need(r.get("rx_path") in (None, "file"), f"rx_path {r.get('rx_path')!r} on a file task")
        need("rx_stream" not in r, "file record carries rx_stream")
    tool = RX_TOOL[(t["family"], path)]
    mr, cmd = r.get("mode_run"), (mo.get("rx_command"))
    need(isinstance(mr, dict) and mr.get("rx_tool") == tool, f"mode_run.rx_tool {(mr or {}).get('rx_tool')!r} is not {tool}")
    need(isinstance(cmd, list) and cmd and all(isinstance(c, str) for c in cmd) and Path(cmd[0]).name == tool,
         f"modem.rx_command {cmd!r} does not run {tool}")
    has = STREAM_FLAG[t["family"]] in cmd
    need(has == stream, f"modem.rx_command {'lacks' if stream else 'carries'} {STREAM_FLAG[t['family']]}: not the {path} receiver")
    need(r.get("record_class") == "conformance" and r.get("conformance") is True,
         "record is not a conformance record (record_class conformance, conformance true)")
    need(r.get("run_status") == "complete", f"run_status {r.get('run_status')!r}")
    need(r.get("result") in ("pass", "fail"), f"result {r.get('result')!r}")
    need(code == (0 if r["result"] == "pass" else 1), f"exit {code} does not match result {r['result']}")
    s = r.get("seeds")
    need(isinstance(s, dict) and s.get("data") == seed and s.get("channel") == seed
         and is_int(s.get("data")) and is_int(s.get("channel")), f"seeds {s!r} are not data {seed}, channel {seed}")
    need(r.get("rate_bps") == t["rate"] and is_int(r.get("rate_bps")), f"rate_bps {r.get('rate_bps')!r} is not the table's {t['rate']}")
    need(r.get("kind") == t["kind"], f"kind {r.get('kind')!r} is not the table's {t['kind']}")
    want_bits = (t["rate"] * t["duration"]) // 8 * 8
    bits, errs = r.get("bits_sent"), r.get("bit_errors")
    need(is_int(bits) and bits == want_bits, f"bits_sent {bits!r} is not {want_bits} ({t['duration']} s at {t['rate']} bps)")
    need(is_int(errs) and errs >= 0, f"bit_errors {errs!r} is not a non-negative integer")
    dur, data = r.get("duration"), r.get("data")
    need(isinstance(dur, dict) and isinstance(data, dict), "record lacks duration or data")
    need(dur.get("override") is None and dur.get("full_length") is True, "duration is not the row's full length")
    need(dur.get("full_bits") == t["rate"] * t["duration"], f"duration.full_bits {dur.get('full_bits')!r} is not the table's")
    need(is_num(dur.get("signal_s")) and dur["signal_s"] >= t["duration"], f"duration.signal_s {dur.get('signal_s')!r}")
    need(data.get("bits") == bits, "data.bits differs from bits_sent")
    need(isinstance(data.get("sha256"), str) and HEX64.match(data["sha256"]), "data.sha256 missing or malformed")
    rsha = r.get("received_sha256")
    need(isinstance(rsha, str) and HEX64.match(rsha), "received_sha256 missing or malformed")
    al, rx, pl = r.get("alignment"), r.get("receiver"), r.get("pass_line")
    need(isinstance(al, dict) and isinstance(rx, dict) and isinstance(pl, dict), "record lacks alignment, receiver or pass_line")
    for k in ("delivered_bits", "missing_bits", "extra_bits"):
        need(is_int(al.get(k)) and al[k] >= 0, f"alignment.{k} {al.get(k)!r}")
    need(isinstance(rx.get("acquired"), bool) and isinstance(rx.get("eom"), bool), "receiver.acquired or eom missing")
    dlv, mis, ext = al["delivered_bits"], al["missing_bits"], al["extra_bits"]
    need(mis == max(0, bits - dlv) and ext == max(0, dlv - bits), "alignment disagrees with the counts")
    need(errs >= mis + ext, "bit_errors is below missing plus extra bits")
    need(errs <= bits + ext, f"bit_errors {errs} is above bits_sent {bits} plus extra bits {ext}")
    limit_mb = float(lim["peak_ram_mib"])
    mem = (r.get("run_time") or {}).get("memory")
    need(isinstance(mem, dict), "run_time.memory missing")
    peak = mem.get("peak_mb")
    need(is_num(peak) and 0 < peak <= limit_mb, f"peak memory {peak!r} MiB missing or over {limit_mb:g}")
    need(mem.get("limit_mb") == limit_mb, f"memory guard limit_mb {mem.get('limit_mb')!r} is not the declared {limit_mb:g}")
    host = (r.get("run_time") or {}).get("host_type")
    need(isinstance(host, dict) and host.get("machine") == "x86_64",
         f"run_time.host_type.machine {(host or {}).get('machine')!r} is not x86_64: results are x86-only (mARScom-modem#32)")
    need((r.get("simulator") or {}).get("name") == "m110d_chan", "simulator is not m110d_chan")
    need((r.get("channel") or {}).get("model") != "none", "record has no channel")
    need(r.get("precheck") is None, "conformance record carries a precheck block")
    if t["kind"] == "sync":
        need(pl.get("max_errors") is None and pl.get("max_ber") is None, "sync row has a BER pass line")
        met = rx["acquired"] and rx["eom"] and mis == 0 and ext == 0
    else:
        maxe = pass_line_errors(t["max_ber"], bits)
        need(pl.get("max_ber") == t["max_ber"] and pl.get("max_errors") == maxe,
             f"pass_line {pl.get('max_ber')!r}/{pl.get('max_errors')!r} is not the table's {t['max_ber']}/{maxe}")
        met = rx["acquired"] and errs <= maxe
    derived = "pass" if met else "fail"
    need(r["result"] == derived, f"recorded result {r['result']} disagrees with the result {derived} derived from acquisition, counts and the pass line")
    if task_id == SMOKE_TASK:
        need(r["result"] == "pass", "the smoke task must pass")
        for k, v in SMOKE_ANSWER.items():
            if v is not None:
                need(r[k] == v, f"smoke {k} {r[k]!r} is not the known answer {v!r}")
    return (f"accept: {task_id} path={path} bits={bits} errors={errs} result={r['result']} exit={code} "
            f"peak_mib={peak} received_sha256={rsha[:12]}")


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--task-id", required=True)
    p.add_argument("--seed", required=True, type=int)
    p.add_argument("--attempt-dir", required=True)
    p.add_argument("--exit", required=True, type=int)
    a = p.parse_args(argv)
    try:
        print(verify(a.task_id, a.seed, a.attempt_dir, a.exit))
    except Reject as e:
        print(f"reject: {a.task_id}: {e}", file=sys.stderr)
        return 1
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        print(f"reject: {a.task_id}: unreadable or malformed input ({type(e).__name__}: {e})", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

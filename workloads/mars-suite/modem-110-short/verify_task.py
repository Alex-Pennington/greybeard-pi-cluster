#!/usr/bin/env python3
"""Accept or reject one finished modem-110-short attempt. Standard library only.

  verify_task.py --group GROUP --row ROW --data-seed D --chan-seed C --attempt-dir DIR
                 [--commit SHA] [--max-rss-mb MB] [--expect-received-sha256 HEX] [--expect-bit-errors N] [--legacy-reference]

The caller states the task it dispatched; the record has to say the same. DIR is one attempt's own
directory: DIR/records/ holds the runner's --out output and DIR/exit holds the process exit status.
Exit 0 = accepted. Exit 1 = rejected (the reason is on stderr). Never prints a verdict for a task
it was not asked about.

The verifier only reads: it opens no file for writing, makes no temp file and uses no network, so it runs
as `/usr/bin/python3 -I verify_task.py ...` in the controller's read-only sandbox. Only its exit status counts.

Groups: smoke, zero, knownbad, short (see README "Run one task"), and selfcheck (modem-110-peak only: the runner's
stored-vector numerics check, `conformance/selfcheck.py`, which writes no record: exit 0 and a log ending
"selfcheck OK").
--legacy-reference accepts the records committed in mARScom-modem conformance/records, which were
written before the memory guard existed: it makes run_time.memory optional (checked when present).
Pass the revision those records carry with --commit.
"""
import argparse, json, math, re, sys
from decimal import Decimal
from pathlib import Path

HERE = Path(__file__).resolve().parent
PINNED_COMMIT = "740c967b4dd440868e94ef1a6abdf7fb9bcecabb"
MAX_RSS_MB = 448          # the default memory figure: job.yaml peak_ram_mib, run_line.py --max-rss-mb (--max-rss-mb overrides)
SCHEMA = "mARScom-conformance-record/1"
REPO = "Alex-Pennington/mARScom-modem"
SMOKE_ROW = "110B-C-3200VL-awgn"
ZERO_SECONDS = 30
BAD_OFFSETS_DB, BAD_FLOOR_DB = (10, 20, 30), -10   # runner_lib.py BAD_OFFSETS_DB, BAD_FLOOR_DB
HEX64 = re.compile(r"^[0-9a-f]{64}$")
ROWRE = re.compile(r"^[0-9A-Za-z_-]+$")
RECORD_CLASS = {"smoke": "precheck-zero", "zero": "precheck-zero",
                "knownbad": "precheck-known-bad", "short": "short-run"}
PRECHECK_KIND = {"smoke": "zero", "zero": "zero", "knownbad": "known-bad"}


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
    """row_table.tsv: the pinned table resolution (rate, kind, max_ber, snr_db) per runnable row."""
    t = {}
    for line in (HERE / "row_table.tsv").read_text().splitlines():
        rid, rate, kind, mb, snr = line.split("\t")
        t[rid] = (int(rate), kind, None if mb == "-" else float(mb), int(snr))
    return t


def known_bad_steps(snr_row, kind):
    """The SNRs the known-bad pre-check may try, in order (runner_lib.known_bad_steps with no explicit
    offset): 10, 20 and 30 dB under the row, or from the floor for a sync row or a row at 40 dB or more."""
    if kind == "sync" or snr_row >= 40:
        return [BAD_FLOOR_DB - (o - BAD_OFFSETS_DB[0]) for o in BAD_OFFSETS_DB]
    return [snr_row - o for o in BAD_OFFSETS_DB]


def check_known_bad_steps(pc, tkind, tmax_ber, tsnr, bits, errs, rslt, legacy_reference, ext=0):
    """Bind the stepped known-bad block to the table: every step at the row SNR less its offset, the
    steps the runner's ladder gives in order and stopping at the first failing step, each verdict derived
    from the step's bit errors against the row's BER limit, satisfied exactly when the last step fails."""
    want = known_bad_steps(tsnr, tkind)
    need(pc.get("snr_row_db") == tsnr, f"precheck.snr_row_db {pc.get('snr_row_db')!r} is not the table's {tsnr}")
    steps = pc.get("steps")
    if steps is None and legacy_reference:
        # records written before the stepped pre-check: one step, 10 dB under (or at the floor)
        need(pc.get("snr_used_db") == want[0], f"known-bad SNR {pc.get('snr_used_db')!r} is not {want[0]}")
        return
    need(isinstance(steps, list) and steps, "precheck.steps missing or empty")
    need(len(steps) <= len(want), f"precheck.steps has {len(steps)} steps, the ladder has {len(want)}")
    maxe = pass_line_errors(tmax_ber, bits) if tkind != "sync" else None
    for i, st in enumerate(steps):
        need(isinstance(st, dict), f"precheck.steps[{i}] is not an object")
        need(is_num(st.get("snr_db")) and is_num(st.get("offset_db")), f"precheck.steps[{i}] SNR or offset missing or not finite")
        need(st["snr_db"] == want[i], f"step {i} SNR {st['snr_db']} is not the ladder's {want[i]}")
        need(st["offset_db"] == tsnr - want[i],
             f"step {i} offset {st['offset_db']} is not the row SNR {tsnr} less step SNR {want[i]}, {tsnr - want[i]}")
        e = st.get("bit_errors")
        top = bits + ext if i == len(steps) - 1 else bits     # the last step is the record: errors may include extra bits
        need(is_int(e) and 0 <= e <= top, f"step {i} bit_errors {e!r} is not an integer in 0..{top}")
        need(st.get("result") in ("pass", "fail"), f"step {i} result {st.get('result')!r}")
        if maxe is not None:
            derived = "pass" if e <= maxe else "fail"
            need(st["result"] == derived, f"step {i} result {st['result']} disagrees with its {e} errors against the limit {maxe}: {derived}")
        last = i == len(steps) - 1
        if not last:
            need(st["result"] == "pass", f"step {i} failed but steps follow it: the ladder stops at the first failing step")
    end = steps[-1]
    if end["result"] == "pass":
        need(len(steps) == len(want), f"the ladder stopped after step {len(steps) - 1}, which passed, with steps left")
    need(pc.get("satisfied") == (end["result"] == "fail"), "precheck.satisfied disagrees with the last step")
    need(pc.get("snr_used_db") == end["snr_db"], f"precheck.snr_used_db {pc.get('snr_used_db')!r} is not the last step's {end['snr_db']}")
    need(pc.get("offset_db") == end["offset_db"], f"precheck.offset_db {pc.get('offset_db')!r} is not the last step's {end['offset_db']}")
    need(end["bit_errors"] == errs, f"last step bit_errors {end['bit_errors']} differs from the record's {errs}")
    need(end["result"] == rslt, f"last step result {end['result']} differs from the record's {rslt}")


def pass_line_errors(max_ber, bits):
    """The runner's floor(max_ber x bits) in exact decimal (runner_lib.pass_line_errors)."""
    if max_ber is None:
        return None
    return int((Decimal(repr(float(max_ber))) * Decimal(int(bits))).to_integral_value(rounding="ROUND_FLOOR"))


def short_seconds(row):
    return 300 if row.split("-")[1] in ("C", "D") else 60


def expected_seconds(group, row):
    return short_seconds(row) if group == "short" else ZERO_SECONDS


def read_attempt(attempt_dir, group, row, data_seed, chan_seed):
    """Return (record_path, exit_code) after checking the attempt directory layout."""
    d = Path(attempt_dir)
    need(d.is_dir(), f"attempt directory {d} is missing")
    ex = d / "exit"
    need(ex.is_file(), "no exit file: the task is incomplete")
    txt = ex.read_text().strip()
    need(re.fullmatch(r"[0-9]+", txt) is not None, f"exit file holds {txt!r}, not an exit status")
    code = int(txt)
    rd = d / "records"
    need(rd.is_dir(), "no records directory: the task is incomplete")
    name = f"{row}__{RECORD_CLASS[group]}__d{data_seed}c{chan_seed}.json"
    found = sorted(p.name for p in rd.iterdir())
    need(name in found, f"expected record {name} is absent (found {found})")
    need(found == [name], f"extra files beside {name}: {[f for f in found if f != name]}")
    need((rd / name).is_file(), f"{name} is not a regular file")
    return rd / name, code


SELFCHECK_ROW = "selfcheck"


def verify_selfcheck(row, attempt_dir):
    """conformance/selfcheck.py takes no arguments and writes nothing: the attempt is its exit status (0 only when
    every stored-vector check passed) and runner.log, whose last line is `selfcheck OK ...`."""
    need(row == SELFCHECK_ROW, f"the selfcheck task's row is {SELFCHECK_ROW!r}")
    d = Path(attempt_dir)
    need(d.is_dir(), f"attempt directory {d} is missing")
    ex = d / "exit"
    need(ex.is_file(), "no exit file: the task is incomplete")
    txt = ex.read_text().strip()
    need(re.fullmatch(r"[0-9]+", txt) is not None, f"exit file holds {txt!r}, not an exit status")
    need(int(txt) == 0, f"selfcheck exit status {txt}: a stored-vector check failed or could not run")
    rd = d / "records"
    need(not rd.exists() or (rd.is_dir() and not any(rd.iterdir())), "selfcheck wrote a record")
    log = d / "runner.log"
    need(log.is_file(), "no runner.log: the selfcheck verdict is missing")
    lines = [l for l in log.read_text(errors="replace").splitlines() if l.strip()]
    need(lines and lines[-1].startswith("selfcheck OK"), "runner.log does not end with 'selfcheck OK'")
    need(not any(l.startswith("FAIL") for l in lines), "runner.log holds a FAIL line")
    return f"accept: selfcheck exit=0 {lines[-1][:120]}"


def verify(group, row, data_seed, chan_seed, attempt_dir, commit=PINNED_COMMIT, max_rss_mb=MAX_RSS_MB,
           expect_received_sha256=None, legacy_reference=False, expect_bit_errors=None):
    """Return a one-line summary, or raise Reject."""
    if group == "selfcheck":
        return verify_selfcheck(row, attempt_dir)
    need(group in RECORD_CLASS, f"unknown group {group!r}")
    need(ROWRE.match(row) is not None, f"row {row!r} is not a plain row name")
    rows = (HERE / "rows.txt").read_text().split("\n")
    need(row in rows, f"row {row!r} is not in rows.txt")
    table = load_table()
    need(row in table, f"row {row!r} is not in row_table.tsv")
    trate, tkind, tmax_ber, tsnr = table[row]
    if group == "smoke":
        need(row == SMOKE_ROW, f"smoke runs {SMOKE_ROW} only")
    need(is_int(data_seed) and is_int(chan_seed), "seeds must be integers")
    path, code = read_attempt(attempt_dir, group, row, data_seed, chan_seed)
    # exit status first: 2 (run error) and 3 (gap) never carry a result
    need(code in (0, 1), f"exit status {code}: run error or gap, no valid result")
    r = json.loads(path.read_text(), parse_constant=no_const)
    need(isinstance(r, dict), "record is not an object")
    walk_finite(r)
    need(r.get("schema") == SCHEMA, f"schema {r.get('schema')!r}")
    m = r.get("modem")
    need(isinstance(m, dict), "record lacks modem")
    need(m.get("repository") == REPO, f"modem.repository {m.get('repository')!r}")
    # A worker bundle has no .git. The task argv names the pin (--modem-commit) and skips git (--no-git-metadata),
    # so the runner writes exactly that commit and tree_dirty false. Any other commit, or none, is rejected.
    need(m.get("commit") == commit, f"modem.commit {m.get('commit')!r} is not the pinned {commit}")
    need(m.get("tree_dirty") is False, "modem.tree_dirty is not false")
    need(r.get("row_id") == row, f"row_id {r.get('row_id')!r} is not {row}")
    need(r.get("record_class") == RECORD_CLASS[group],
         f"record_class {r.get('record_class')!r} is not {RECORD_CLASS[group]}")
    need(r.get("conformance") is False, "conformance is not false: a short or pre-check run is not a conformance record")
    need(r.get("run_status") == "complete", f"run_status {r.get('run_status')!r}")
    need(r.get("result") in ("pass", "fail"), f"result {r.get('result')!r}")
    # seeds: channel seed is null for zero impairment
    s = r.get("seeds")
    need(isinstance(s, dict), "record lacks seeds")
    need(s.get("data") == data_seed and is_int(s.get("data")), f"seeds.data {s.get('data')!r} is not {data_seed}")
    need("channel" in s, "seeds.channel is absent: it must be present, null for zero impairment")
    want_chan = None if PRECHECK_KIND.get(group) == "zero" else chan_seed
    need(s.get("channel") == want_chan and (want_chan is None or is_int(s.get("channel"))),
         f"seeds.channel {s.get('channel')!r} is not {want_chan!r}")
    # duration and bit counts
    rate = trate     # bound to the pinned table, never read from the record
    need(r.get("rate_bps") == rate and is_int(r.get("rate_bps")), f"rate_bps {r.get('rate_bps')!r} is not the table's {rate}")
    need(r.get("kind") == tkind, f"kind {r.get('kind')!r} is not the table's {tkind}")
    secs = expected_seconds(group, row)
    want_bits = (int(rate * secs) // 8) * 8
    bits, errs = r.get("bits_sent"), r.get("bit_errors")
    need(is_int(bits) and bits > 0, f"bits_sent {bits!r} is not a positive integer")
    need(bits == want_bits, f"bits_sent {bits} is not {want_bits} ({secs} s at {rate} bps)")
    need(is_int(errs) and errs >= 0, f"bit_errors {errs!r} is not a non-negative integer")
    dur, data = r.get("duration"), r.get("data")
    need(isinstance(dur, dict) and isinstance(data, dict), "record lacks duration or data")
    allowed = {f"--seconds {secs}.0", f"--seconds {secs}"}
    if legacy_reference:
        allowed.add(f"pre-check default {secs} s")
    need(dur.get("override") in allowed, f"duration.override {dur.get('override')!r} is not for {secs} s")
    need(dur.get("full_length") is False, "duration.full_length is not false")
    need(is_num(dur.get("signal_s")) and dur["signal_s"] >= secs, f"duration.signal_s {dur.get('signal_s')!r}")
    need(data.get("bits") == bits, "data.bits differs from bits_sent")
    need(isinstance(data.get("sha256"), str) and HEX64.match(data["sha256"]), "data.sha256 missing or malformed")
    rsha = r.get("received_sha256")
    need(isinstance(rsha, str) and HEX64.match(rsha), "received_sha256 (receive digest) missing or malformed")
    if expect_received_sha256 is not None:
        need(rsha == expect_received_sha256, "received_sha256 differs from the earlier attempt's")
    al, rx, pl = r.get("alignment"), r.get("receiver"), r.get("pass_line")
    need(isinstance(al, dict) and isinstance(rx, dict) and isinstance(pl, dict), "record lacks alignment, receiver or pass_line")
    for k in ("delivered_bits", "missing_bits", "extra_bits"):
        need(is_int(al.get(k)) and al[k] >= 0, f"alignment.{k} {al.get(k)!r}")
    need(isinstance(rx.get("acquired"), bool), "receiver.acquired missing")
    need(isinstance(rx.get("eom"), bool), "receiver.eom missing")
    dlv, mis, ext = al["delivered_bits"], al["missing_bits"], al["extra_bits"]
    need(mis == max(0, bits - dlv) and ext == max(0, dlv - bits),
         f"alignment disagrees with the counts: delivered {dlv}, sent {bits}, missing {mis}, extra {ext}")
    need(errs >= mis + ext, "bit_errors is below missing plus extra bits")
    # the runner counts wrong + missing + extra bits (runner_lib.py L257): at most bits_sent plus the extra bits
    need(errs <= bits + ext, f"bit_errors {errs} is above bits_sent {bits} plus extra bits {ext}")
    if expect_bit_errors is not None:
        need(errs == expect_bit_errors, f"bit_errors {errs} differs from the earlier attempt's {expect_bit_errors}")
    # memory guard
    mem = (r.get("run_time") or {}).get("memory")
    if mem is None and legacy_reference:
        peak = None
    else:
        need(isinstance(mem, dict), "run_time.memory missing")
        peak = mem.get("peak_mb")
        need(is_num(peak) and 0 < peak <= max_rss_mb, f"peak memory {peak!r} MB missing or over {max_rss_mb}")
        need(mem.get("limit_mb") == max_rss_mb, f"memory guard limit_mb {mem.get('limit_mb')!r} is not {max_rss_mb}")
    # simulator and channel
    if PRECHECK_KIND.get(group) == "zero":
        need(r.get("simulator") is None, "zero-impairment record names a simulator")
        need((r.get("channel") or {}).get("model") == "none", "zero-impairment record has a channel")
    else:
        need((r.get("simulator") or {}).get("name") == "m110d_chan", "simulator is not m110d_chan")
    # pre-check block and exit-to-verdict mapping
    pc = r.get("precheck")
    if group == "short":
        need(pc is None, "short record carries a precheck block")
        need(code == (0 if r["result"] == "pass" else 1), f"exit {code} does not match result {r['result']}")
        if r["result"] == "pass" and pl.get("max_errors") is not None:
            need(errs <= pl["max_errors"], "result pass but bit_errors exceeds pass_line.max_errors")
    else:
        kind = PRECHECK_KIND[group]
        need(isinstance(pc, dict), "record lacks the precheck block")
        need(pc.get("kind") == kind, f"precheck.kind {pc.get('kind')!r} is not {kind}")
        exp = "pass" if kind == "zero" else "fail"
        need(pc.get("expected") == exp, f"precheck.expected {pc.get('expected')!r} is not {exp}")
        need(isinstance(pc.get("satisfied"), bool), "precheck.satisfied missing")
        need(pc["satisfied"] == (r["result"] == exp), "precheck.satisfied disagrees with result")
        if kind == "known-bad":
            check_known_bad_steps(pc, tkind, tmax_ber, tsnr, bits, errs, r["result"], legacy_reference, ext)
        need(pc["satisfied"] is True, f"precheck not satisfied (result {r['result']})")
        need(code == 0, f"exit {code} but the pre-check is satisfied: exit 0 required")
        snr_row, snr_used = pc.get("snr_row_db"), pc.get("snr_used_db")
        need(is_num(snr_row) and is_num(snr_used), "precheck SNR values missing or not finite")
        if kind == "zero":
            need(snr_used == snr_row, "zero pre-check changed the SNR")
            need(errs == 0, f"zero pre-check has {errs} bit errors")
            need(al["missing_bits"] == 0 and rx["acquired"] is True, "zero pre-check did not acquire the full message")
        else:
            pass    # the stepped block was bound to the table above
        if group == "smoke":
            need(bits == 96000 and errs == 0, f"smoke answer is 96000 bits and 0 errors, got {bits} and {errs}")
    # verdict derived from the runner's scoring rules (runner_lib.py L1038-1063), not read from the record
    if group in ("smoke", "zero"):
        need(pl.get("max_errors") == 0 and pl.get("max_ber") == 0, "zero pre-check pass line is not 0 errors")
        met = rx["acquired"] and errs == 0 and mis == 0
    elif tkind == "sync":
        need(pl.get("max_errors") is None and pl.get("max_ber") is None, "sync row has a BER pass line")
        met = rx["acquired"] and rx["eom"] and mis == 0 and ext == 0
    else:
        maxe = pass_line_errors(tmax_ber, bits)
        need(pl.get("max_ber") == tmax_ber and pl.get("max_errors") == maxe,
             f"pass_line {pl.get('max_ber')!r}/{pl.get('max_errors')!r} is not the table's {tmax_ber}/{maxe}")
        met = rx["acquired"] and errs <= maxe
    derived = "pass" if met else "fail"
    need(r["result"] == derived, f"recorded result {r['result']} disagrees with the result {derived} derived from acquisition, counts and the pass line")
    return (f"accept: {group} {row} d{data_seed}c{chan_seed} bits={bits} errors={errs} exit={code} "
            f"peak_mb={peak} received_sha256={rsha[:12]}")


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--group", required=True, choices=sorted(RECORD_CLASS) + ["selfcheck"])
    p.add_argument("--row", required=True)
    p.add_argument("--data-seed", required=True, type=int)
    p.add_argument("--chan-seed", required=True, type=int)
    p.add_argument("--attempt-dir", required=True)
    p.add_argument("--commit", default=PINNED_COMMIT)
    p.add_argument("--max-rss-mb", type=float, default=MAX_RSS_MB)
    p.add_argument("--expect-received-sha256")
    p.add_argument("--expect-bit-errors", type=int)
    p.add_argument("--legacy-reference", action="store_true")
    a = p.parse_args(argv)
    try:
        print(verify(a.group, a.row, a.data_seed, a.chan_seed, a.attempt_dir, a.commit, a.max_rss_mb,
                     a.expect_received_sha256, a.legacy_reference, a.expect_bit_errors))
    except Reject as e:
        print(f"reject: {a.group} {a.row}: {e}", file=sys.stderr)
        return 1
    except (OSError, ValueError, KeyError, TypeError) as e:
        print(f"reject: {a.group} {a.row}: unreadable or malformed record ({type(e).__name__}: {e})", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

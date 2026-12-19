"""Validate one uninterrupted diagnostic soak, including the strict network gate."""
import math

if __package__:
    from .ethernet import checked_mbps
else:
    from ethernet import checked_mbps


def check(ok, reason):
    if not ok:
        raise ValueError(reason)


def assess(rows, *, partial=False):
    """Check chronological records without accepting a partial or restarted run."""
    check(bool(rows), "empty trace")
    first, last = rows[0], rows[-1]
    check(first['phase'] == 'running' and first['elapsed'] == first['batches'] ==
          first['samples'] == 0, "missing start")
    check(first['observe_rx'] is True and first['workers'] == 4 and
          first['duration'] == 86400, "wrong campaign")
    check(last['phase'] in (('running', 'review', 'passed') if partial else ('review', 'passed')),
          "missing successful compute endpoint")
    baseline = first['baseline']
    link_mbps = checked_mbps(baseline)
    net = baseline['net']
    check(baseline['alerts'] == []
          and baseline['watchdog'] == 'active' and baseline['ntp'] == 'yes'
          and baseline['system'] == 'running' and baseline['zram'], "invalid initial health")
    check({'rx_dropped','rx_errors','tx_errors','rx_crc_errors','tx_dropped'} <= net.keys(),
          "missing network counters")
    drops = []
    backing = []
    watch = first.get('observe_writeback', False)
    original = list(map(int, baseline['zram'].split()))
    if watch:
        expected = {'pswpin', 'pswpout', 'oom_kill', 'failed_read', 'failed_write'}
        check(len(original)==3 and set(first['initial_paging'])==expected, "incomplete paging evidence")
    max_gap = 0
    prior = first
    for i, r in enumerate(rows):
        terminal = i == len(rows)-1 and r['phase'] != 'running'
        check(terminal or r['phase'] == 'running', "premature terminal record")
        for k in ('start', 'code', 'python', 'duration', 'workers', 'baseline', 'observe_rx'):
            check(r[k] == first[k], "identity or configuration change")
        check(all(math.isfinite(r[k]) for k in ('temp_C','peak_C','elapsed','utc',
                                                 'available_KiB','min_KiB')), "nonfinite value")
        for key in ('samples', 'batches', 'rx_delta'):
            check(type(r[key]) == int and r[key] >= 0, "invalid count")
        check(r['temp_C'] <= r['peak_C'] < 75 and r['peak_C'] >= prior['peak_C']
              and 131072 < r['min_KiB'] <= r['available_KiB']
              and r['min_KiB'] <= prior['min_KiB'], "temperature or memory guard")
        gap = r['elapsed'] - prior['elapsed']
        max_gap = max(max_gap, gap)
        check(0 <= gap <= 125, "checkpoint gap")
        check(r['utc'] >= prior['utc'], "wall clock moved backwards")
        if i:
            same = terminal and gap == 0
            check(all(r[k] == prior[k] if same else r[k] > prior[k]
                      for k in ('batches', 'samples')), "stalled or regressed")
        latest = r['latest']
        actual = latest['net']['rx_dropped']
        allowed = dict(baseline, net=dict(net, rx_dropped=actual))
        check(r.get('observe_writeback', False) == watch, "writeback policy changed")
        if watch:
            check(r['paging'] == first['initial_paging'] == r['initial_paging'],
                  "paging, OOM or zram error")
            allowed['zram'] = latest['zram']
            bd = list(map(int, latest['zram'].split()))
            prev = list(map(int, prior['latest']['zram'].split())) if i else original
            check(len(bd)==3 and bd[1]==original[1] and
                  bd[2]==r['last_writes'] and bd[2]>=prev[2], "zram evidence inconsistent")
            if bd != prev:
                backing.append([prior['elapsed'],r['elapsed'],bd[2]-prev[2]])
            check(r['backing_changed'] == bool(backing), "writeback classification")
        check(latest == allowed,
              "health or non-RX-drop counter changed")
        check(actual == r['rx_last'] == net['rx_dropped'] + r['rx_delta']
              and r['rx_delta'] >= prior['rx_delta'], "RX accounting mismatch")
        if r['rx_delta'] > prior['rx_delta']:
            drops.append([prior['elapsed'], r['elapsed'], r['rx_delta']-prior['rx_delta']])
        prior = r
    if last['phase'] != 'running':
        check(last['elapsed'] >= 86400 and last['bits'] == last['batches']*6400000,
              "incomplete duration or bit count")
        check(last['phase'] == ('review' if last['rx_delta'] or backing else 'passed'), "wrong verdict")
    diagnostics = {}
    unavailable = []
    for key in ('rx_packets','tx_packets','rx_missed_errors','rx_fifo_errors','rx_nohandler',
                'backlog_drops','time_squeeze','rbuf_err_cnt','mdf_err_cnt','rx_over_errors',
                'rx_frame_errors'):
        series = [r['diagnostics'].get(key) for r in rows]
        if (any(type(v) != int or v < 0 for v in series)
                or any(b < a for a,b in zip(series, series[1:]))):
            unavailable.append(key)
        else:
            diagnostics[key] = series[-1] - series[0]
    return dict(link_mbps=link_mbps, phase=last['phase'], seconds=last['elapsed'], batches=last['batches'],
                bits=last['batches']*6400000, samples=last['samples'], checkpoints=len(rows),
                max_gap=round(max_gap,3), peak_C=last['peak_C'], min_KiB=last['min_KiB'],
                rx_dropped=last['rx_delta'], drops=drops, deltas=diagnostics,
                missing_or_reset=unavailable, backing=backing,
                writes_4KiB=sum(b[2] for b in backing), paging_checked=watch)


def describe(summary):
    phase = summary['phase']
    if phase == 'running':
        prefix = 'Running. No final verdict.'
    elif phase == 'review':
        prefix = ('Compute completed. Review required. '
                  f"{summary['rx_dropped']} additional receive drops. {summary['writes_4KiB']} backing writes in 4 KiB units. Strict gate failed.")
    else:
        prefix = 'Passed the compute and original network checks.'
    return (f"{prefix} {summary['seconds']} seconds, {summary['batches']} verified batches, "
            f"{summary['bits']} repeated synthetic bits, {summary['peak_C']} C peak, "
            f"{summary['min_KiB']} KiB minimum available memory.")

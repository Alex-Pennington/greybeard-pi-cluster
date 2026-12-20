import json
import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import collect_endurance as collector
from endurance_evidence import assess
from soak_report import hourly, render


def trace():
    net = dict(rx_dropped=11, rx_errors=0, rx_crc_errors=0, tx_errors=0, tx_dropped=0)
    base = dict(net=net, speed=1000, watchdog='active', ntp='yes', system='running',
                zram='0 0 0', alerts=[], carrier=1)
    rows = []
    for i in range(1441):
        delta = 3 if i > 21 else 0
        rows.append(dict(start=500, utc=500+60*i, elapsed=60*i, phase='running', code='test',
                         python='3', duration=86400, workers=4, batches=15*i, samples=30*i,
                         temp_C=55, peak_C=60, available_KiB=700000, min_KiB=690000,
                         observe_rx=True, rx_last=11+delta, rx_delta=delta, baseline=base,
                         latest=dict(base, net=dict(net, rx_dropped=11+delta)),
                         diagnostics=dict(rx_packets=40*i)))
    rows.append(dict(rows[-1], phase='review', bits=rows[-1]['batches']*6400000))
    return rows


class Evidence(unittest.TestCase):
    def test_operator_stop_is_a_separate_record(self):
        rows = trace()[:10]
        raw = b''.join(json.dumps(row).encode()+b'\n' for row in rows)
        marker = dict(confirmed=rows[-1]['utc']+30, operator_requested=True, soak='inactive')
        summary = dict(phase='stopped_by_operator', source_verified=True,
                       sha256=hashlib.sha256(raw).hexdigest(), stop_time=marker['confirmed'])
        html = render(raw, (marker, summary))
        self.assertIn('Stopped by operator', html)
        self.assertNotIn('In progress', html)
        self.assertRaises(ValueError, render, raw+b' ', (marker, summary))
        self.assertRaises(ValueError, render, raw, (dict(marker, soak='active'), summary))
        with tempfile.TemporaryDirectory() as folder, patch.object(collector, 'LOCAL', Path(folder)), \
                patch.object(collector, 'fetch') as request:
            name = 'endurance-20261219-b'
            out = Path(folder)/name
            out.mkdir()
            (out/'operator-stop.json').write_text(json.dumps(marker))
            self.assertRaises(ValueError, collector.snapshot, name)
            self.assertRaises(ValueError, collector.main, name)
            request.assert_not_called()

    def test_report(self):
        rows = trace()
        table = list(hourly(rows))
        self.assertEqual(len(table), 24)
        self.assertEqual(sum(r[1] for r in table), rows[-1]['batches'])
        self.assertEqual(sum(r[-1] for r in table), 3)
        for end, label in ((-1, 'In progress'), (len(rows), 'network review required')):
            html = render(b'\n'.join(json.dumps(row).encode() for row in rows[:end]))
            self.assertIn(label, html)
            self.assertNotIn('src=', html)
            self.assertIn('24:00:00', html)

    def test_review(self):
        rows = trace()
        result = assess(rows)
        self.assertEqual(result['rx_dropped'], 3)
        self.assertEqual(result['drops'], [[1260,1320,3]])
        self.assertEqual(result['deltas']['rx_packets'], 57600)
        self.assertIn('rx_fifo_errors', result['missing_or_reset'])
        self.assertIn('Strict gate failed', collector.report(rows))

    def test_scheduled_writeback_and_no_paging(self):
        rows = trace()
        vm = dict(pswpin=0, pswpout=0, oom_kill=0, failed_read=0, failed_write=0)
        for i, row in enumerate(rows):
            change = i >= 100
            row.update(initial_paging=vm, paging=vm.copy(), observe_writeback=True,
                       backing_changed=change, last_writes=int(change),
                       rx_delta=0, rx_last=11, latest=dict(row['baseline'],
                       zram='1 0 1' if change else '0 0 0'))
        result = assess(rows)
        self.assertEqual(result['writes_4KiB'], 1)
        self.assertEqual(result['rx_dropped'], 0)
        self.assertIn('Strict gate failed', collector.report(rows))
        rows[-1]['phase'] = 'passed'
        self.assertRaises(ValueError, assess, rows)
        rows[-1]['phase'] = 'review'
        for field in vm:
            rows[9]['paging'][field] = 1
            self.assertRaises(ValueError, assess, rows)
            rows[9]['paging'][field] = 0
        rows[101]['latest']['zram'] = '1 1 1'
        self.assertRaises(ValueError, assess, rows)

    def test_failed_trace_invalidates_progress_view(self):
        self.assertIn('stopped early', render(b'{"phase":"failed"}'))

    def test_no_new_rx_drops(self):
        rows = trace()
        for row in rows:
            row.update(rx_last=11, rx_delta=0, latest=row['baseline'])
        rows[-1]['phase'] = 'passed'
        self.assertTrue(collector.report(rows).startswith('Passed'))

    def test_fault_or_gap(self):
        for change in (dict(code='other'), dict(phase='failed'), dict(samples=0), dict(peak_C=76),
                       dict(min_KiB=131072), dict(rx_last=10), dict(rx_delta=-1),
                       dict(temp_C=float('nan')), dict(elapsed=-1), dict(start=501)):
            with self.subTest(change=change):
                rows = trace()
                rows[12].update(change)
                self.assertRaises(ValueError, assess, rows)
        rows = trace()
        rows[100]['latest']['net']['rx_crc_errors'] = 1
        self.assertRaises(ValueError, assess, rows)
        rows = trace()
        del rows[50:52]
        self.assertRaises(ValueError, assess, rows)

    def test_no_false_success(self):
        rows = trace()
        rows[-1]['phase'] = 'passed'
        self.assertRaises(ValueError, assess, rows)
        self.assertRaises(ValueError, assess, rows[:-1])
        self.assertEqual(assess(rows[:-1], partial=True)['phase'], 'running')

    def test_private_snapshot_rejects_rewrite(self):
        records = trace()[:3]
        raw = b''.join(json.dumps(row).encode()+b'\n' for row in records)
        with tempfile.TemporaryDirectory() as folder, patch.object(collector,'LOCAL',Path(folder)), \
                patch.object(collector,'fetch',return_value=raw+b'{"start":'), \
                patch.object(collector.time,'time',return_value=622), patch('builtins.print'):
            name = 'endurance-20261219'
            self.assertEqual(collector.snapshot(name), 0)
            out = Path(folder)/name
            self.assertEqual((out/'trace.partial').read_bytes(),raw)
            self.assertFalse((out/'report.txt').exists())
            collector.fetch.return_value = raw.splitlines()[0]+b'\n'
            self.assertRaises(ValueError, collector.snapshot, name)
            self.assertEqual((out/'trace.partial').read_bytes(),raw)


if __name__ == '__main__':
    unittest.main()

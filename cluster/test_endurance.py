import unittest
from collect_endurance import report


class Endurance(unittest.TestCase):
    def setUp(self):
        self.rows = [dict(phase='running',start=1,elapsed=60*i,batches=i*15,
                          code='test',baseline={"speed":1000},latest={"speed":1000},peak_C=55,min_KiB=700000)
                     for i in range(1441)]
        last = self.rows[-1]
        last.update(phase='passed',bits=last['batches']*6400000)

    def test_full(self):
        self.assertTrue(report(self.rows).startswith('Passed'))

    def test_early(self):
        self.rows[-1]['elapsed'] -= 1
        self.assertRaises(ValueError, report, self.rows)

    def test_missing(self):
        del self.rows[2:6]
        self.assertRaises(ValueError, report, self.rows)

    def test_heat(self):
        self.rows[25]['peak_C'] = 75
        self.assertRaises(ValueError, report, self.rows)

    def test_interrupted(self):
        self.rows[-1]['phase'] = 'failed'
        self.assertFalse(report(self.rows).startswith('Passed'))

import unittest
import health
import rehearse


class Readiness(unittest.TestCase):
    def test_streams(self):
        tasks = list(rehearse.tasks())
        self.assertEqual(tasks, list(rehearse.tasks()))
        self.assertEqual(len({t['id'] for t in tasks}), 1024)
        streams = {k for t in tasks for k in t['streams'].values()}
        self.assertEqual(len(streams), 2048)
        self.assertTrue(streams.isdisjoint({k for t in rehearse.pilot.tasks() for k in t['streams'].values()}))

    def test_health(self):
        job = dict(id='a', state='done', workers=4, completed=64)
        data = dict(jobs=[job], temp_C=45, available_KiB=500000)
        self.assertFalse(health.summarize(data)['alerts'])
        job['completed'] = 63
        self.assertIn('invalid_record', health.summarize(data)['alerts'])
        job['state'] = 'failed'
        self.assertIn('failed_jobs', health.summarize(data)['alerts'])
        data.update(temp_C=75, jobs=[job,job])
        self.assertIn('health_limit', health.summarize(data)['alerts'])
        self.assertIn('queue_invariant', health.summarize(data)['alerts'])


if __name__ == '__main__':
    unittest.main()

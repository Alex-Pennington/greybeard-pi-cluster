from pathlib import Path
import json, tempfile, unittest, concurrent.futures
import pilot
class Test(unittest.TestCase):
    def test_recovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)/'r'
            def run(action,*args):
                pilot.main([action,root,*args])
            run('init')
            with self.assertRaises(ValueError):
                run('check')
            with concurrent.futures.ThreadPoolExecutor(4) as pool:
                list(pool.map(lambda i:run('run',i),[12]*4))
            path=root/'12.json'
            self.assertEqual(json.loads(path.read_bytes())['errors'],0)
            bad=json.loads(path.read_bytes())
            bad['errors']=1
            with self.assertRaises(ValueError):
                pilot.publish(path,bad)
            self.assertEqual(json.loads(path.read_bytes())['errors'],0)
            (root/'manifest.json').write_text('{}')
            with self.assertRaises(ValueError):
                run('run',1)
    def test_seeds(self):
        self.assertEqual(len({v for t in pilot.tasks() for v in t['streams'].values()}),128)
if __name__=='__main__':
    unittest.main()

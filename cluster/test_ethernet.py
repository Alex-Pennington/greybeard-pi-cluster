"""All link fixtures run offline. No lookup, login or remote execution."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from ethernet import add_link_option, checked_mbps, with_link
from endurance_evidence import assess
from test_soak_evidence import trace

ROOT = Path(__file__).resolve().parents[1]


class EthernetProfile(unittest.TestCase):
    def test_cli_default_and_opt_in(self):
        parser = argparse.ArgumentParser()
        add_link_option(parser)
        self.assertEqual(parser.parse_args([]).expected_mbps, 1000)
        self.assertEqual(parser.parse_args(['--expected-mbps','100']).expected_mbps, 100)

    def test_port_health(self):
        with patch.object(Path, 'read_text', return_value='Full\n'):
            for rate in (100, 1000):
                record = with_link(dict(speed=rate), rate)
                self.assertEqual(checked_mbps(record), rate)
            for speed in (10, 0, -1, 100, None):
                self.assertRaises(ValueError, with_link, dict(speed=speed), 1000)
            self.assertRaises(ValueError, with_link, dict(speed=1000), 100)
            self.assertRaises(ValueError, with_link, dict(speed=10), 10)
        with patch.object(Path, 'read_text', return_value='half\n'):
            self.assertRaises(ValueError, with_link, dict(speed=100), 100)

    def test_legacy(self):
        self.assertEqual(checked_mbps({'speed':1000}), 1000)
        self.assertRaises(ValueError, checked_mbps, {'speed':100})
        self.assertRaises(ValueError, checked_mbps, {'speed':100,'expected_mbps':100})

    def test_long_link(self):
        rows = trace()
        for row in rows:
            for key in ('baseline','latest'):
                row[key].update(expected_mbps=100, speed=100, duplex='full')
        result = assess(rows)
        self.assertEqual(result['link_mbps'], 100)
        self.assertEqual(result['phase'], 'review')
        rows[600]['latest']['speed'] = 10
        self.assertRaises(ValueError, assess, rows)

    def test_legacy_and_mixed_short_pairs(self):
        with patch.object(sys, "path", [str(ROOT), *sys.path]):
            from compare_station import verify
        with tempfile.TemporaryDirectory() as temp:
            fn, soak = [Path(temp)/name for name in ('fn','soak')]
            def fixture(link, functional):
                record = dict(alerts=[], system='running', watchdog='active', ntp='yes',
                              zram='0 0 0', carrier=1, net={}, **link)
                rows = [dict(start=record, health=[42,700000])]
                if functional:
                    rows += [dict(storage_MiB=8)]
                    rows += [dict(workers=i, seconds=1, errors=[0]) for i in range(1,5)]
                rows += [dict(end=record, seconds=300, batches=10, errors=[0], health=[50,650000])]
                path = fn if functional else soak
                path.write_text(''.join(json.dumps(r)+'\n' for r in rows))
            for functional in (True,False):
                fixture(dict(speed=1000),functional)
            self.assertEqual(verify(fn,soak)['link_mbps'],1000)
            link = dict(expected_mbps=100,speed=100,duplex='full')
            fixture(link,True)
            self.assertRaises(ValueError,verify,fn,soak)
            fixture(link,False)
            self.assertEqual(verify(fn,soak)['link_mbps'],100)
            fixture(dict(link, duplex='half'),False)
            self.assertRaises(ValueError,verify,fn,soak)

    def test_wrapper_packages_and_forwards_profile(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            for f in ('check_station.sh','station_check.py','soak_check.py',
                      'cluster/ethernet.py','reference/pilot.py','reference/audit.py'):
                (base/f).parent.mkdir(exist_ok=True)
                shutil.copy(ROOT/f, base/f)
            # A fake executable inspects only the archive and two final arguments.
            fake = base/'ssh'
            fake.write_text("""#!/bin/bash
set -e
tar -tf - | grep -x 'ethernet.py' >/dev/null
printf '%s %s' "${@: -2}" > forwarded
""")
            fake.chmod(0o700)
            env = dict(os.environ, PATH=temp+os.pathsep+os.environ['PATH'])
            for mode,args,want in [('functional',[],'1000'),('soak',['--expected-mbps','100'],'100'),
                                   ('soak',['--expected-mbps','10'],None)]:
                result = subprocess.run(['bash','check_station.sh',mode,'user@test.invalid',
                                         'station_check.py','soak_check.py',*args],
                                        cwd=base,env=env,capture_output=True)
                if want is None:
                    self.assertEqual(result.returncode,2)
                    self.assertFalse((base/'forwarded').exists())
                else:
                    self.assertEqual(result.returncode,0,result.stderr)
                    self.assertEqual((base/'forwarded').read_text(),'--expected-mbps '+want)
                    (base/'forwarded').unlink()


if __name__=='__main__':
    unittest.main()

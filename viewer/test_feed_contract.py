"""Run the producer's output through the site's own validator, when the site's repo is present.

The receiver (alphaapp/cluster.py on the site's cluster-watch branch) is read with git into the
ignored local/contract directory at test time. It is never committed here. Without that repo or
file the tests skip with a reason.
"""
import importlib.util
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import public_feed as feed
import test_public_feed as helpers
import test_public_feed_v2 as v2

SITE = Path.home() / "greybeard-marscomap"
REFS = ("origin/feat/cluster-watch", "feat/cluster-watch")
CACHE = HERE.parent / "local" / "contract"


def load_receiver(refs=REFS, name="site_cluster.py"):
    if not (SITE / ".git").exists():
        return None, "the site repository is not present"
    for ref in refs:
        done = subprocess.run(["git", "-C", str(SITE), "show", ref + ":alphaapp/cluster.py"],
                              capture_output=True, timeout=30)
        if done.returncode == 0:
            CACHE.mkdir(parents=True, exist_ok=True)
            target = CACHE / name
            target.write_bytes(done.stdout)
            spec = importlib.util.spec_from_file_location(name[:-3], target)
            module = importlib.util.module_from_spec(spec)
            try:
                spec.loader.exec_module(module)
            except Exception as error:  # needs app context or other imports
                return None, "the receiver does not import on its own (%s)" % type(error).__name__
            return module, ""
    return None, "alphaapp/cluster.py is on none of %s" % ", ".join(refs)


SITE_MODULE, WHY = load_receiver()
REFS_V2 = ("origin/feat/cluster-watch-v2", "feat/cluster-watch-v2")
SITE_V2, WHY_V2 = load_receiver(REFS_V2, "site_cluster_v2.py")
if SITE_V2 is not None and "dispatch" not in Path(CACHE / "site_cluster_v2.py").read_text():
    SITE_V2, WHY_V2 = None, "the site's cluster.py on %s has no version 2 yet" % " or ".join(REFS_V2)


@unittest.skipIf(SITE_MODULE is None, WHY)
class ContractTest(unittest.TestCase):
    def accepts(self, body, now):
        site = SITE_MODULE
        site.validate(site.parse(body), now)
        db = sqlite3.connect(":memory:")
        site.ensure(db)
        self.assertEqual(site.ingest(db, body, now), (True, json.loads(body)["seq"]))
        self.assertEqual(site.ingest(db, body, now)[0], False)

    def test_fixture(self):
        self.accepts(helpers.FIXTURE.read_bytes(), helpers.NOW)

    def test_producer_output(self):
        doc = feed.project(helpers.local(), helpers.NOW)
        body = json.dumps(doc, separators=(",", ":"), allow_nan=False, sort_keys=True).encode() + b"\n"
        self.assertEqual(feed.decode(body, helpers.NOW), doc)
        self.accepts(body, helpers.NOW)

    def test_producer_job_states(self):
        for job in (None, "synthetic", "replay"):
            data = helpers.local()
            if job is None:
                data["job"] = None
                data["waves"] = []
                data["queue"].update(running=0, queued=0, completed=0, failed=0)
            elif job == "synthetic":
                data["job"].update(issue=None, unit="tasks", waveforms=None, records=None)
            else:
                data["job"].update(issue=5, unit="cases", waveforms=data["job"]["completed"],
                                   records=data["job"]["completed"] * 2)
                data["waves"] = []
            doc = feed.project(data, helpers.NOW)
            self.accepts(json.dumps(doc, separators=(",", ":"), sort_keys=True).encode(), helpers.NOW)


@unittest.skipIf(SITE_V2 is None, WHY_V2)
class ContractV2Test(unittest.TestCase):
    """Version 2 bodies through the site's own validator, once its branch carries version 2."""

    def accepts(self, body, now):
        site = SITE_V2
        site.validate(site.parse(body), now)
        db = sqlite3.connect(":memory:")
        site.ensure(db)
        self.assertEqual(site.ingest(db, body, now), (True, json.loads(body)["seq"]))

    def test_fixture(self):
        self.accepts(v2.FIXTURE.read_bytes(), v2.NOW)

    def test_producer_states(self):
        completed = v2.completed_matrix()
        empty = v2.viewer()
        empty.update(job=None, waves=[], recent=[], queue=dict(queued=0, running=0, completed=0, failed=0))
        for data, running in ((v2.viewer(), True), (v2.viewer(), False), (completed, True), (empty, True)):
            doc = feed.project_v2(data, v2.NOW, lambda: running)
            self.accepts(v2.body_of(doc), v2.NOW)


if __name__ == "__main__":
    unittest.main()

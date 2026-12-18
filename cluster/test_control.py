import unittest
import control
from control import pilot


class Verification(unittest.TestCase):
    def setUp(self):
        tasks = list(pilot.tasks())
        manifest = dict(tasks=tasks, code_sha256=pilot.build())
        mid = pilot.digest(pilot.canonical(manifest))
        self.data = dict(state=dict(id="test", state="done"), manifest=manifest,
                         rows=[dict(task=t, errors=round(t["bits"]*pilot.expected(t)),
                                    flags=["throttled=0x0"]*2, manifest=mid) for t in tasks])

    def test_complete(self):
        self.assertEqual(control.verify(self.data, "test")[0], 0)

    def test_missing(self):
        self.data["rows"].pop()
        self.assertRaises(ValueError, control.verify, self.data, "test")

    def test_corrupt(self):
        self.data["rows"][0]["errors"] = 1
        self.assertRaises(ValueError, control.verify, self.data, "test")

    def test_flags(self):
        self.data["rows"][0]["flags"][1] = None
        self.assertRaises(ValueError, control.verify, self.data, "test")


if __name__ == "__main__":
    unittest.main()

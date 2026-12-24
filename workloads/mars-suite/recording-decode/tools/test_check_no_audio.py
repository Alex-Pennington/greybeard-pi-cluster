#!/usr/bin/env python3
"""check_no_audio.py in throwaway repositories.  python3 -B test_check_no_audio.py"""
import contextlib, gzip, io, os, subprocess, sys, tempfile, unittest, wave, zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_no_audio as C


def wav():
    f = io.BytesIO()
    with wave.open(f, "wb") as w:
        w.setparams((1, 2, 48000, 0, "NONE", ""))
        w.writeframes(bytes(64))
    return f.getvalue()


def zipped(name, data):
    f = io.BytesIO()
    with zipfile.ZipFile(f, "w") as z:
        z.writestr(name, data)
    return f.getvalue()


class Check(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(tmp.name)
        self.git("init", "-q", "-b", "main")
        self.commit({"old.wav": b"was here before", "a.txt": b"text"})
        self.git("switch", "-qc", "work")

    def git(self, *args):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false", *args],
                       check=True, capture_output=True)

    def commit(self, files, remove=()):
        for name, data in files.items():
            Path(name).parent.mkdir(parents=True, exist_ok=True)
            Path(name).write_bytes(data)
        for name in remove:
            Path(name).unlink()
        self.git("add", "-A", "-f")
        self.git("commit", "-qm", "x")

    def verdict(self):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            return C.main(["main", "HEAD"]), out.getvalue()

    def test_plain_files_pass(self):
        self.commit({"b.py": b"RIFF", "empty": b"", "sub/f.zip": zipped("x.txt", b"RIFFxxxxWAV"), "g.gz": gzip.compress(b"text"),
                     "wav.md": b"about .wav files", "a.txt": b"changed"})
        code, out = self.verdict()
        self.assertEqual(code, 0, out)
        self.assertIn("6 files read, 0 refused", out)

    def test_each_disguise(self):
        for name, data in (("a b/\u00fc.WAV", b""), ("x.iq", b"1"), ("x.cs16", b"1"), ("x.cs24_32", b"1"), ("notes.txt", wav()),
                           ("x.bin", b"RF64\xff\xff\xff\xffWAVEds64"), ("fixture.zip", zipped("inner.dat", wav())),
                           ("other.zip", zipped("x.cs16", b"1")), ("y.gz", gzip.compress(wav())), ("broken.zip", b"PK\x03\x04junk")):
            with self.subTest(name=name):
                self.commit({name: data})
                code, out = self.verdict()
                self.assertEqual(code, 1)
                self.assertIn("1 refused", out)
                self.git("reset", "-q", "--hard", "main")

    def test_deleted_later_and_merged(self):
        self.commit({"x.txt": wav()})
        self.commit({"y.txt": b"y"}, remove=["x.txt"])
        self.assertEqual(self.verdict()[0], 1)
        self.git("switch", "-q", "main")
        self.commit({"m.txt": b"m"})
        self.git("merge", "-q", "--no-ff", "-m", "merge", "work")          # as GitHub checks a pull request out
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(C.main(["HEAD^1", "HEAD"]), 1)


if __name__ == "__main__":
    unittest.main()

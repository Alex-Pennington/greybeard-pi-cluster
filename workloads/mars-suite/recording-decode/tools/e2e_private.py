#!/usr/bin/env python3
"""Segments as private inputs, from pack.py to the verifier, with the reviewed arm64 decoder. For CI, on arm64.

    GREYBEARD_ANSIBLE=.../ansible-playbook python3 -B e2e_private.py DECODER.zip

Synthetic recordings of one mode of each receiver, packed as a real batch, staged in a private store and decoded by the
real play and worker on two stand-in boards (provision/test_private_input.py says what stands in). Each result must
verify and hold every bit, and no slot, evidence folder or Ansible folder may hold a piece of a recording afterwards.
"""
import json, subprocess, sys, unittest, zipfile
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent), str(HERE.parents[3] / "provision")]
import general_job as job
import pack, record
import test_private_input as T

DECODER = Path(sys.argv.pop(1)).resolve()
MODES = ("600S", "C3200S", "D3S")
NAME = "mars-suite/recording-segments-arm64-1"


class Decode(T.Board):
    available = 900000
    launch, log = T.Play.launch, T.Play.log
    count = 0

    def test_a_batch(self):
        self.home = self.root / "ansible-home"
        self.home.mkdir()
        bundle, cut = self.root / "decoder", self.root / "cut"
        (cut / "segments").mkdir(parents=True)
        with zipfile.ZipFile(DECODER) as z:
            z.extractall(bundle)
        for p in (bundle / "build").rglob("*"):
            p.chmod(0o755)
        pieces, listed = [], []
        for i, mode in enumerate(MODES):
            work = self.root / ("make-" + mode)
            work.mkdir()
            subprocess.run([sys.executable, "-I", "demo_task.py", "--task-id", "make", "--mode", mode, "--seed", str(i + 1), "--make",
                            "--attempt-dir", str(work), "--work-dir", str(work)], cwd=bundle, check=True)
            for j, kind in enumerate(("clean", "noisy")):
                name = "seg-%06d" % (2 * i + j + 1)
                raw = (work / (kind + ".wav")).read_bytes()
                (cut / "segments" / (name + ".wav")).write_bytes(raw)
                (cut / "segments" / (name + ".json")).write_bytes((work / (kind + ".json")).read_bytes())
                listed.append(name)
                middle = next(k for k in range(len(raw) // 3, len(raw), 64) if len(set(raw[k:k + 64])) > 20)
                pieces.append(raw[middle:middle + 64])
        (cut / "arm64.txt").write_text("\n".join(listed) + "\n")
        self.assertEqual(pack.main(["arm64", str(cut), str(DECODER), str(self.root / "out"),
                                    "--decoder-sha256", job.digest(DECODER), "--commit", "0" * 40]), 0)
        made = self.root / "out" / NAME.split("/")[1]
        raw = (made / "job.yaml").read_bytes()
        folder = self.root / "workloads" / NAME
        folder.mkdir(parents=True)
        (folder / "job.yaml").write_bytes(raw)
        job.REGISTRY[NAME] = job.sha(raw)
        job.stage(NAME, made / "bundle.zip")
        self.assertEqual(job.stage_inputs(NAME, sorted(map(str, (made / "inputs").iterdir()))), 0)
        self.bundle = job.bundle_path(NAME, job.approved(NAME)[0])
        spec = job.approved(NAME)[0]
        job.require_inputs(spec)
        stage = self.root / "stage"
        stage.mkdir()

        def judge(dirs, spec):
            argv = json.loads((dirs["attempt"] / "argv.json").read_text())
            (dirs["attempt"] / "argv.json").unlink()
            return subprocess.run([w.replace("/verify/attempt", str(dirs["attempt"])) for w in argv], cwd=dirs["bundle"]).returncode
        tasks, facts, waves = list(spec["tasks"]), {}, []
        while tasks:
            plan = {n: job.assignment(n, t, spec, dict(boot=self.boot)) for n, t in zip(T.BOARDS, tasks)}
            tasks = tasks[len(plan):]
            wave, plan, play = self.launch(spec, NAME, plan)
            code = play.wait(600)
            waves.append(wave)
            for board, row in plan.items():
                with zipfile.ZipFile(wave / (board + ".zip")) as z:
                    log = z.read("attempt/runner.log").decode(errors="replace")[-1500:]
                    seen = json.loads(z.read("metrics.json"))
                    print(row["task"], seen.get("reason"), "%.1f s" % seen.get("wall", 0), seen.get("rss_kib", 0) // 1024, "MiB", flush=True)
                    if "attempt/decode.txt" in z.namelist():
                        facts[row["task"]] = record.read(z.read("attempt/decode.txt").decode())
                with patch.object(job, "STAGE", stage), patch.object(job, "sandbox", judge):
                    self.assertIsNotNone(job.verify(wave / (board + ".zip"), row, spec, self.bundle), log)
            self.assertEqual(code, 0, self.log(wave)[-3000:])
            for slot in self.slots().values():
                self.assertEqual([p.name for p in slot.iterdir()], ["bundle.zip"])
        self.assertEqual(sorted(facts), ["seg/%06d" % n for n in range(1, len(listed) + 1)])
        for task, read in facts.items():
            self.assertTrue(record.exact(read), (task, record.counts(read)))
        for place in (*waves, self.home, *self.slots().values()):
            for path in place.rglob("*"):
                if path.is_file():
                    blobs = [path.read_bytes()]
                    if zipfile.is_zipfile(path):
                        with zipfile.ZipFile(path) as z:
                            blobs += [z.read(n) for n in z.namelist()]
                    self.assertFalse(any(piece in blob for piece in pieces for blob in blobs), path)
        self.assertEqual(job.delete_inputs([NAME]), len(listed))


if __name__ == "__main__":
    unittest.main()

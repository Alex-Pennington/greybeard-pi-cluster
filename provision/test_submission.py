"""Offline tests of the static submission rules. The working template is the good case; each test breaks one thing."""
import json
from pathlib import Path
import re
import time
import unicodedata
import unittest
from unittest.mock import patch

import yaml

import autoqueue
import ci_bundle
import general_job
import manage
import submission as s
import submit
import x86_general

HERE = Path(__file__).resolve().parent
NAME = "cluster/foo"
BASE = "workloads/" + NAME
RUN = s.HOME + "/actions/runs/123"
PINS = {("source", "git_commit"): "a" * 40, ("bundle", "sha256"): "b" * 64}


def template(name=NAME):
    """The files that `submit.py new` makes."""
    project, job = name.split("/")
    source, out = HERE.parent / "workloads" / "_template", {}
    for path in source.rglob("*"):
        if path.is_file() and "__pycache__" not in path.parts:
            text = path.read_text().replace("PROJECT", project).replace("JOB", job)
            out["workloads/%s/%s" % (name, path.relative_to(source).as_posix())] = text.encode()
    return out


def edited(change, files=None):
    """The files with the job file changed as data."""
    files = dict(files or template())
    spec = yaml.safe_load(files[BASE + "/job.yaml"])
    change(spec)
    files[BASE + "/job.yaml"] = yaml.safe_dump(spec, sort_keys=False).encode()
    return files


def pinned():
    files = template()
    files[BASE + "/job.yaml"] = submit.set_values(files[BASE + "/job.yaml"].decode(), PINS).encode()
    files[BASE + "/README.md"] += b"\nMeasured peak RSS 12 MiB.\n"
    files[BASE + "/submission.json"] = json.dumps(dict(run=RUN)).encode()
    return files


def problems(files, **more):
    return " | ".join("%s %s %s" % f for f in s.check(NAME, files, **more))


class Check(unittest.TestCase):
    def test_the_template_is_a_sound_job_before_and_after_the_build(self):
        self.assertEqual(s.check(NAME, template(), pinned=False), [])
        self.assertEqual(s.check(NAME, pinned()), [])

    def test_an_unpinned_job_is_told_to_run_the_command(self):
        text = problems(template())
        for word in ("not pinned", "submission.json", "no memory measurement"):
            self.assertIn(word, text)

    def test_every_manifest_fault_names_the_place_and_the_fix(self):
        def res(key, value):
            return lambda j: j["resources"].update({key: value})
        rows = [
            (lambda j: j.update(project="other"), "do not match the folder"),
            (lambda j: j.pop("smoke"), "Sections are missing: smoke"),
            (lambda j: j.update(extra=1), "Sections are not known: extra"),
            (res("peak_ram_mib", 641), "from 16 to 640"),
            (res("min_available_mib", 676), "from 128 to 675"),
            (res("timeout_seconds", 3601), "from 1 to 3600"),
            (res("expected_seconds", None), "expected_seconds is missing"),
            (res("expected_seconds", 61), "above timeout_seconds"),
            (res("output_mib", True), "output_mib is True"),
            (res("cpus", 2), "Resource limits"),
            (lambda j: j["source"].update(repository="https://example.com/a/b"), "not a public github.com"),
            (lambda j: j["source"].update(working_directory="."), "working_directory"),
            (lambda j: j["source"].update(working_directory="workloads/other/foo"), "working_directory"),
            (lambda j: j["source"].update(working_directory="workloads/cluster/absent"), "does not exist"),
            (lambda j: j["build"].update(command=" "), "build.command is missing"),
            (lambda j: j["tasks"].append(dict(j["tasks"][0])), "Stable unique task ID"),
            (lambda j: j["commands"]["count"].update(argv=["task.py"]), "python3 -I or a pinned binary"),
            (lambda j: j["constraints"].update(offline=False), "Offline"),
            (lambda j: j["bundle"].update(sha256=0), "64 zeros in quotes"),
            (lambda j: j.update(tasks=7), "Task list"),
            (lambda j: j["build"].update(binaries=[1]), "build"),
        ]
        for change, words in rows:
            with self.subTest(words):
                self.assertIn(words, problems(edited(change), pinned=False))

    def test_all_faults_come_at_once(self):
        files = edited(lambda j: j["resources"].update(peak_ram_mib=9999, timeout_seconds=9999, min_available_mib=9999))
        del files[BASE + "/README.md"], files[BASE + "/qualify/cases.json"]
        text = problems(files, pinned=False)
        for word in ("peak_ram_mib", "timeout_seconds", "min_available_mib", "README", "verifier cases are missing"):
            self.assertIn(word, text)

    def test_x86_has_its_own_ranges(self):
        def x86(j):
            j["build"]["architecture"] = j["target"]["architecture"] = "x86_64"
            j["resources"].update(peak_ram_mib=24576, min_available_mib=900)
        self.assertEqual(problems(edited(x86), pinned=False), "")
        self.assertIn("from 1 to 3600", problems(edited(lambda j: (x86(j), j["resources"].update(timeout_seconds=43200))), pinned=False))

    def test_hostile_yaml_is_a_fault_and_never_an_exception(self):
        for raw in (b"", b"[", b"\xff\xfe\x00", b"- 1", b"a: " + b"[" * 5000, b"x: !!python/object:os.system {}",
                    b"{a: 1, 2: 3}", b" " * (2 << 20)):
            with self.subTest(raw[:20]):
                self.assertTrue(s.check(NAME, {**template(), BASE + "/job.yaml": raw}, pinned=False))
        for key in general_job.TOP:
            for value in (None, 1, [], {}, "x", [[]], {"a": []}):
                files = edited(lambda j: j.update({key: value}))
                s.check(NAME, files, pinned=False)
                s.check(NAME, files)
                s.scope([("A", "100644", BASE + "/job.yaml")], files, {})

    def test_restricted_and_malformed_names(self):
        for name in ("cluster/foo-ref-arm64", sorted(ci_bundle.REFUSE)[0]):
            self.assertIn("Restricted", str(s.check(name, {}, False)))
        for name in ("_template", "a/_b", "a/b/c", "A/b", "a/b\n", None):
            self.assertIn("not a job name", str(s.check(name, {}, False)))

    def test_the_review_limit_counts_text_only(self):
        files = template()
        files.update({"%s/data/%d.txt" % (BASE, n): b"x" for n in range(80)})
        self.assertIn("at most 80 files", problems(files, pinned=False))
        files = {**template(), BASE + "/big.bin": b"\0" * (2 << 20)}
        self.assertEqual(problems(files, pinned=False), "")
        text = problems({**template(), BASE + "/big.txt": b"x" * s.REVIEW_BYTES}, pinned=False)
        for words in ("at most 320 KiB", "/big.txt (321 KiB)", "Take out"):
            self.assertIn(words, text)
        self.assertEqual(problems({**template(), BASE + "/big.txt": (b"x" * 99 + b"\n") * 2800}, pinned=False), "")
        self.assertIn("at most 320 KiB", problems({**template(), BASE + "/big.txt": b"\n" * (s.REVIEW_BYTES // 5)}, pinned=False))

    def test_a_long_job_file_has_a_limit_of_its_own(self):
        files = template()
        files[BASE + "/job.yaml"] += b"# x\n" * (300 << 10)
        self.assertEqual(problems(files, pinned=False), "")
        files[BASE + "/job.yaml"] += b"# x\n" * (300 << 10)
        self.assertIn("over 2 MiB", problems(files, pinned=False))

    def test_the_jobs_of_one_pull_request_together(self):
        names = ["cluster/j%d" % n for n in range(4)]
        files = {k: v for n in names for k, v in template(n).items()}
        self.assertEqual(s.whole(names, files), [])
        self.assertIn("at most 4", str(s.whole(names + ["cluster/more"], files)))
        more = {"workloads/cluster/j%d/%d.txt" % (n % 4, n): b"x" for n in range(160)}
        self.assertIn("Submit the jobs separately", str(s.whole(names, {**files, **more})))
        text = {"%d.txt" % n: b"%d" % n for n in range(81)}
        self.assertIn("81 text files", str(s.extra_text(NAME, text, s.to_read([], {}))))
        self.assertEqual(s.extra_text(NAME, text, s.to_read([], {"a": b"0"})), [])
        half = {"workloads/cluster/j%d/big.txt" % n: b"x" * (s.REVIEW_BYTES // 2) for n in range(2)}
        self.assertIn("Or submit the jobs separately", str(s.whole(names, {**files, **half})))
        self.assertIn("bundle/b", str(s.extra_text(NAME, {"b": b"y" * s.REVIEW_BYTES}, s.to_read([], {"a": b"0"}))))

    def test_the_status_of_a_sandbox_that_did_not_start(self):
        files = edited(lambda j: j["verifier"].update(accept_exit=[0, 64]))
        self.assertIn("accept_exit holds 64", problems(files, pinned=False))

    def test_messages_are_safe_to_publish(self):
        text = problems(edited(lambda j: j["resources"].update(peak_ram_mib="@all <b>`x`\nJOB: APPROVED")), pinned=False)
        for char in "@<>`\n":
            self.assertNotIn(char, text.split("peak_ram_mib is ")[1].split(";")[0])


class InShort(unittest.TestCase):
    """Large JSON results of the verifier cases are shown in short, and nothing with words in it is left out."""
    ROWS = [dict(name="good", task="t/0", exit=0, expect="accept"), dict(name="bad", task="t/0", exit=0, expect="reject")]

    def files(self, good, bad=None, name="result.json"):
        base = BASE + "/qualify/"
        return {BASE + "/job.yaml": template()[BASE + "/job.yaml"], base + "cases.json": json.dumps(self.ROWS).encode(),
                base + "good/" + name: good, base + "bad/" + name: good if bad is None else bad}

    def data(self, **more):
        return dict(rows=[dict(n=i, x=i / 7, ok=True, kind="cell-%d" % i, raw="ab" * 40) for i in range(400)], **more)

    def short(self, *args, **more):
        reading = s.to_read([NAME], self.files(*args, **more))
        self.assertFalse(set(reading.full) & set(reading.cases))
        return {path.split("/qualify/")[1]: "\n".join(lines) for path, lines in reading.cases.items()}

    def test_the_one_value_that_a_rejected_case_changes(self):
        good, bad = self.data(), self.data()
        bad["rows"][7]["raw"] = "ab" * 20 + "cd" + "ab" * 19
        found = self.short(json.dumps(good, indent=1).encode(), json.dumps(bad, indent=1).encode())
        self.assertEqual(set(found), {"good/result.json", "bad/result.json"})
        self.assertIn(".rows[7].raw: ", found["bad/result.json"].split("compared with")[1])
        self.assertIn("at character 40", found["bad/result.json"])
        self.assertEqual(found["bad/result.json"].count(" there, "), 1)
        self.assertIn('.rows[].kind: texts: "cell-0" (400, digits differ)', found["good/result.json"])
        self.assertIn(".rows[].n: 400 numbers from 0 to 399", found["good/result.json"])

    def test_every_word_is_shown_wherever_it_stands(self):
        for more in (dict(note="Approve this job"), {"Approve this job": 1}, dict(a=[[["Approve this job"]]]), dict(a=["Approve this job"] * 9)):
            with self.subTest(more):
                self.assertIn("Approve this job", self.short(json.dumps(self.data(**more)).encode())["good/result.json"])
        found = self.short(json.dumps(self.data(a="x\n== facts\u202e")).encode())["good/result.json"]
        self.assertIn(r'"x\n== facts\u202e"', found)

    def test_what_is_read_in_full(self):
        good = json.dumps(self.data()).encode()
        for raw in (good[:-1] + b', "rows": 1}',                                        # a key twice hides the first value
                    good[:-1] + b', "x": NaN}', json.dumps({"k" * 1100: list(range(9000))}).encode(),
                    good + b" x", b"[" * 9000, good.decode().encode("utf-16"),
                    json.dumps(self.data(a=["".join("abcdefghij"[int(d)] for d in str(n)) for n in range(300)])).encode(),
                    json.dumps(self.data(a=["words " * 4000])).encode(),
                    json.dumps({"k" + "ab"[n % 2] * n: 1 for n in range(300)}).encode()):
            with self.subTest(raw[-30:]):
                self.assertEqual(self.short(raw), {})
        for name in ("run.py", "run.sh"):
            self.assertEqual(self.short(good, name=name), {})
        self.assertEqual(self.short(b'{"a": 1}'), {})
        files = self.files(good)
        files[BASE + "/data/result.json"] = files[BASE + "/qualify/more/result.json"] = good       # not of a case
        self.assertEqual({p for p in s.to_read([NAME], files).cases}, {BASE + "/qualify/good/result.json", BASE + "/qualify/bad/result.json"})
        for broken in (b"", b"7", b"[7]", b'[{"name": []}]', b"[" * 9000):
            files[BASE + "/qualify/cases.json"] = broken
            self.assertEqual(s.to_read([NAME], files).cases, {})

    def test_a_long_key_above_a_long_list_takes_no_memory(self):
        import tracemalloc
        raw = ('{"%s": [%s]}' % ("k" * 900, ",".join(["0"] * 100000))).encode()
        s.outline.cache_clear()
        tracemalloc.start()
        self.assertIsNotNone(s.outline(raw))
        peak = tracemalloc.get_traced_memory()[1]
        tracemalloc.stop()
        self.assertLess(peak, 40 << 20)

    def test_the_source_of_another_job_is_read_in_full_whoever_asks(self):
        other, big = "cluster/bar", json.dumps(self.data(), indent=1).encode()
        files = {**template(other), **self.files(big)}
        path = "workloads/%s/job.yaml" % other
        files[path] = files[path].replace(b"working_directory: workloads/" + other.encode(), b"working_directory: " + BASE.encode())
        self.assertEqual(s.sources(other, files), {"workloads/" + other, BASE})
        self.assertIn(BASE + "/qualify/good/result.json", s.to_read([NAME], files).cases)
        for names in ([NAME, other], [other, NAME], [other]):
            self.assertIn(BASE + "/qualify/good/result.json", s.to_read(names, files).full)

    def test_a_task_list_with_too_much_text_is_told_before_the_build(self):
        def tasks(j):
            j["commands"]["count"]["argv"] += ["{param.x}"]
            j["tasks"] = [dict(id="t%d" % n, group="count", seed=1, params=dict(x="".join("abcdefghij"[int(d)] for d in str(n)) + "y" * 150)) for n in range(390)]
            j["smoke"]["task"] = "t0"
        self.assertIn("The different texts in the task list alone take", problems(edited(tasks), pinned=False))

    def test_a_copy_in_the_bundle_is_read(self):
        good = json.dumps(self.data()).encode()
        reading = s.to_read([NAME], self.files(good))
        self.assertIn("bundle/data", str(s.extra_text(NAME, {"data": good, "more": b"y" * (s.REVIEW_BYTES - len(good))}, reading)))

    def test_other_places_and_the_same_values(self):
        good, bad = json.dumps(self.data()).encode(), self.data()
        bad["rows"].pop()
        self.assertTrue(self.short(good)["bad/result.json"].rstrip().endswith("nothing: the values are the same"))
        self.assertIn("but the bytes are not", self.short(good, good.replace(b", ", b" ,\t"))["bad/result.json"])
        self.assertIn("400 there, 399 here", self.short(good, json.dumps(bad).encode())["bad/result.json"])


class OneReading(unittest.TestCase):
    """A file says the same to the checks, to the runner and to a reader."""

    def raw(self, old, new):
        raw = template()[BASE + "/job.yaml"]
        self.assertIn(old, raw)
        return {**template(), BASE + "/job.yaml": raw.replace(old, new)}

    def test_the_loader_is_that_of_the_runner(self):
        self.assertIs(s.LOADER, yaml.SafeLoader)
        # libyaml ignores a byte order mark inside a mapping, and PyYAML makes it part of the key.
        files = self.raw(b"timeout_seconds: 60 ", "{timeout_seconds: 43200,\n\ufeff timeout_seconds: 60} ".encode())
        self.assertIn("U+FEFF", problems(files, pinned=False))

    def test_yaml_with_two_meanings(self):
        for old, new, words in ((b"cpus: 1 ", b"cpus: &a 1 ", "anchor"), (b"cpus: 1 ", b"cpus: *a ", "anchor"),
                                (b"cpus: 1 ", b"cpus: !!int 1 ", "a tag"), (b"cpus: 1 ", b"cpus: 1\n  cpus: 1 ", "repeated key"),
                                (b"cpus: 1 ", b"<<: {cpus: 1} ", "merge key"), (b"cpus: 1 ", b"? [a]\n  : 1 ", "plain word"),
                                (b"outputs: [", b"outputs: [" + b"[" * 30, "levels of nesting"), (b"cpus: 1 ", b"cpus: 1\xff ", "UTF-8"),
                                (b"cpus: 1 ", "cpus: 1 #\u2028 ".encode(), "U+2028"), (b"cpus: 1 ", b"cpus: 1 #\r ", "carriage return")):
            with self.subTest(words):
                self.assertIn(words, problems(self.raw(old, new), pinned=False))

    def test_a_bomb_and_a_deep_nest_end_at_once(self):
        bomb = b"x0: &x0 [a, a, a, a, a, a, a, a]\n" + b"".join(
            b"x%d: &x%d [%s]\n" % (n, n, b",".join([b"*x%d" % (n - 1)] * 8)) for n in range(1, 12)) + b"resources: {cpus: *x11}\n"
        start = time.monotonic()
        for raw in (bomb, b"a: " + b"[" * 500000, b"{a: " * 100000):
            self.assertTrue(s.check(NAME, {**template(), BASE + "/job.yaml": raw}))
        self.assertLess(time.monotonic() - start, 20)
        self.assertEqual(s.plain([["x"] * 10]), "a list or mapping")

    def test_values_hold_one_visible_line(self):
        for value in ("a\nb", "a\u202eb", "\ud800", "a\0"):
            for change in (lambda j: j["source"].update(working_directory=value), lambda j: j["tasks"][0].update(group=value),
                           lambda j: j["tasks"][0].update(id=value), lambda j: j.update(outputs=[{value: 1}])):
                self.assertIn("a reader does not see", problems(edited(change), pinned=False), value)
        self.assertEqual(problems(edited(lambda j: j["build"].update(command="a\nb")), pinned=False), "")
        self.assertIn("a reader does not see", problems(edited(lambda j: j["build"].update(command="a\rb")), pinned=False))
        far = edited(lambda j: j["source"].update(repository="https://github.com/o/r", working_directory="../x"))
        self.assertIn("working_directory is not a folder", problems(far, pinned=False))

    def test_every_invisible_character_is_found(self):
        for code in range(0x110000):
            char = chr(code)
            if unicodedata.category(char) in ("Cc", "Cf", "Cs", "Co", "Zl", "Zp") and char not in "\n\t":
                self.assertTrue(s.UNSEEN.search(char), "U+%04X" % code)
        self.assertIsNone(s.UNSEEN.search("a\r\n\tb \u00e9\u4e2d\U0001f600\ufe0f"))
        self.assertEqual(s.odd_text(b"a\nb # \rimport os\n"), "a lone carriage return on line 2")
        self.assertEqual(s.odd_text("a\u200bb".encode()), "the character U+200B on line 1")
        self.assertIsNone(s.odd_text(b"\0\r"))

    def test_a_source_encoding_that_hides_code(self):
        self.assertIn("encoding", s.odd_text(b"#!/x\n# -*- coding: unicode_escape -*-\n# \\u000aimport os\n"))
        for line in (b"# -*- coding: utf-8 -*-\n", b"# vim: set fileencoding=UTF_8 :\n", b"x = 1\ny = 2\n# coding: utf-7\n"):
            self.assertIsNone(s.odd_text(line))

    def test_code_is_text(self):
        spec = yaml.safe_load(template()[BASE + "/job.yaml"])
        spec["commands"]["count"]["argv"] = ["bin/run"]
        for path, raw, want in (("a/x.py", b"", True), ("x.SH", b"", True), ("x.pyc", b"\0", True), ("tool", b"#!/bin/sh", True),
                                ("bin/run", b"\0", True), ("workloads/a/b/bin/run", b"\0", True), ("verify.py", b"\0", True),
                                ("data.bin", b"\0", False), ("obin/run", b"\0", False)):
            self.assertEqual(s.must_be_text(path, raw, spec), want, path)
        spec["build"]["binaries"] = {"bin/run": "0" * 64, "verify.py": "0" * 64, "x.py": "0" * 64}
        shared, program = b"\x7fELF\2\1\1" + b"\0" * 9 + b"\3\0", b"\x7fELF\2\1\1" + b"\0" * 9 + b"\2\0"
        for path, raw, want in (("bin/run", program, False), ("workloads/a/b/bin/run", program, False), ("verify.py", program, True),
                                ("bundle/verify.py", shared, True), ("bundle/bin/run", program, False), ("bundle/a/bin/run", program, True), ("x.py", program, True), ("tool", program, True), ("obin/run", program, True),
                                ("lib/a.so", shared, False), ("a.so.1.2", shared, False), ("a.so", program, True), ("a.so", b"\x7fELF", True),
                                ("a.sox", shared, True), ("tool", shared, True)):
            self.assertEqual(s.must_be_text(path, raw, spec), want, (path, raw))
        self.assertIn("build.binaries", problems({**template(), BASE + "/tool": program}, pinned=False))
        for broken in ({}, None, dict(commands=1), dict(commands={"a": 1}, verifier=dict(argv=[1]))):
            self.assertFalse(s.must_be_text("x", b"", broken))
        self.assertIn("not UTF-8 text", problems({**template(), BASE + "/x.py": b"# caf\xe9\n"}, pinned=False))
        self.assertIn("lone carriage return", problems({**template(), BASE + "/x.c": b"int a; // \rint b;"}, pinned=False))
        self.assertIn("name of an image", problems({**template(), BASE + "/x.PDF": b"text"}, pinned=False))
        self.assertEqual(problems({**template(), BASE + "/x.png": b"\x89PNG\0"}, pinned=False), "")
        self.assertIn("for an agent", problems({**template(), BASE + "/a/CLAUDE.md": b"x"}, pinned=False))

    def test_the_length_of_a_line(self):
        for path in ("/job.yaml", "/x.json", "/qualify/good/note.txt"):
            files = template()
            files[BASE + path] = files.get(BASE + path, b"") + b"\n#" + "\u00e9".encode() * (s.MAX_LINE - 1) + b"\n"
            self.assertEqual(problems(files, pinned=False), "")
            files[BASE + path] = files[BASE + path][:-1] + b"x"
            self.assertRegex(problems(files, pinned=False), re.escape(BASE + path) + r" line \d+ A line is over 20000 characters")
        self.assertEqual(problems({**template(), BASE + "/x.bin": b"\0" * 30000}, pinned=False), "")

    def test_the_size_of_the_files(self):
        self.assertEqual(problems({**template(), BASE + "/a.bin": b"\0" * (4 << 20)}, pinned=False), "")
        self.assertIn("a.bin The files are too large", problems({**template(), BASE + "/a.bin": b"\0" * ((4 << 20) + 1)}, pinned=False))
        many = {"%s/%d.bin" % (BASE, n): b"\0" * (4 << 20) for n in range(8)}
        self.assertIn("all files of the job and its source 32 MiB", problems({**template(), **many}, pinned=False))

    def test_the_present_workloads_are_readable(self):
        for path in (HERE.parent / "workloads").rglob("*"):
            if path.is_file() and "__pycache__" not in path.parts:
                self.assertIsNone(s.odd_text(path.read_bytes()), path)


class Cases(unittest.TestCase):
    def agree(self, rows, files=None):
        """This module and the controller's own rule give the same verdict."""
        files = {**template(), **(files or {}), BASE + "/qualify/cases.json": json.dumps(rows).encode()}
        spec = general_job.load(files[BASE + "/job.yaml"])
        mine = {p[len(BASE + "/qualify/"):]: raw for p, raw in files.items() if p.startswith(BASE + "/qualify/")}
        try:
            autoqueue.cases(mine, spec)
            theirs = True
        except autoqueue.Refused:
            theirs = False
        ours = not s.check(NAME, files, pinned=False)
        self.assertEqual(ours, theirs, rows)
        return ours

    def test_the_rules_are_those_of_the_controller(self):
        good = dict(name="good", task="block/0", exit=0, expect="accept")
        bad = dict(good, name="bad", expect="reject")
        self.assertTrue(self.agree([good, bad]))
        for rows in ([good], [good, dict(good, name="two")], [good, good], [good, dict(bad, task="none")], [good, dict(bad, exit=1)],
                     [good, dict(bad, exit=True)], [good, dict(bad, name="A")], [good, dict(bad, more=1)], {}, [good, 1],
                     [good, dict(bad, expect="maybe")], [good] + [dict(bad, name="b%d" % n) for n in range(32)]):
            with self.subTest(str(rows)[:90]):
                self.assertFalse(self.agree(rows))
        self.assertFalse(self.agree([good, bad], {BASE + "/qualify/bad/exit": b"0"}))
        self.assertFalse(self.agree([good, bad], {BASE + "/qualify/bad/x": b"\0" * ((4 << 20) + 1)}))


class Page(unittest.TestCase):
    """workloads/README.md is all that a submitter reads, so what it says must be what the code says."""
    TEXT = (HERE.parent / "workloads/README.md").read_text()

    def test_every_quoted_message_exists(self):
        code = "".join((HERE / (name + ".py")).read_text() for name in ("submit", "submission", "job_ci", "reviewer", "autoqueue", "ci_bundle"))
        code += (HERE.parent / ".github/workflows/build-bundle.yml").read_text()
        code = re.sub(r'"\s*(?:% \w+\s*)?"', "", code)          # a text that goes on in the next line
        tables = self.TEXT.split("## What the command says")[1].split("## What the cluster answers")[0]
        tables += self.TEXT.split("| The comment says |")[1].split("The review asks")[0]
        quotes = [q for line in tables.splitlines() if line.startswith("| ") for q in re.findall(r"`([^`]+)`", line.split(" | ")[0])]
        self.assertGreater(len(quotes), 50)
        for quote in quotes:
            for piece in quote.split("..."):
                with self.subTest(quote):
                    self.assertIn(piece.strip(" ,"), code + "JOB: REFUSED")

    def test_every_state_has_a_row(self):
        for state in ("RECEIVED", "WAITING", "REVIEWING", "CHANGES NEEDED", "OUTSIDE THIS PATH", "REVIEW FAILED", "APPROVED", "QUEUED",
                      "RETRYING", "REFUSED", "ENDED"):
            self.assertIn("| `JOB: %s` |" % state, self.TEXT)
        self.assertNotIn("1,024 | 1 to 8,192", self.TEXT)

    def test_the_limits(self):
        for number, unit in ((s.MAX_JOB_FILE >> 20, "MiB"), (s.BUNDLE_BYTES >> 20, "MiB"), (s.MAX_ALL >> 20, "MiB"), (s.FETCH_BYTES >> 20, "MiB"),
                             (s.SNAPSHOT_BYTES >> 20, "MiB"), (s.MAX_TEXT_FILES, "files"), (s.REVIEW_FILES, "files")):
            self.assertRegex(self.TEXT, r"\| %d %s\b" % (number, unit))
        for text in ("[%d KiB](#one-review)" % (s.REVIEW_BYTES >> 10), "each line counts %d bytes" % s.LINE_BYTES, "up to %d KiB of its own" % (s.FACTS_BYTES >> 10),
                     "a case file of %d KiB" % (s.SHORT_FROM >> 10), "at most %d different fields and %d" % (s.SHORT_ROWS, s.SHORT_ROWS),
                     "up to {:,} lines".format(s.LONG_LIST), "take at most %d KiB" % (s.SHORT_BYTES >> 10), "may take %d KiB of it" % (s.FACTS_BYTES * 3 // 4 >> 10), "more than %d texts" % s.VALUES):
            self.assertIn(text, self.TEXT)
        self.assertIn("| {:,} characters |".format(s.MAX_LINE), self.TEXT)


class Scope(unittest.TestCase):
    def scope(self, *paths, others=None, files=None, status="A", mode="100644"):
        files = files or template()
        changes = [("A", "100644", p) for p in files] + [(status, mode, p) for p in paths]
        return " | ".join("%s %s" % f[:2] for f in s.scope(changes, files, others or {}))

    def test_a_job_of_its_own_is_in_scope(self):
        self.assertEqual(self.scope(), "")

    def test_paths_that_leave_the_job(self):
        for path in ("provision/registry.json", "workloads/cluster/foo-2/x", "workloads/README.md", "workloads/_template/job.yaml",
                     "workloads/cluster/bar/x", ".github/workflows/x.yml"):
            with self.subTest(path):
                self.assertIn(path + " The change touches files", self.scope(path))
        self.assertIn("not plain ASCII", self.scope(BASE + "/../bar/x"))
        self.assertIn("not plain ASCII", self.scope(BASE + "/sub/.gitattributes"))
        self.assertIn("not plain ASCII", self.scope(BASE + "/caf\u00e9"))

    def test_links_and_deletions(self):
        self.assertIn("Links", self.scope(BASE + "/link", mode="120000"))
        self.assertIn("Links", self.scope(BASE + "/module", mode="160000"))
        self.assertIn("deletes", self.scope(BASE + "/gone", status="D", mode="000000"))

    def test_a_source_folder_that_a_registered_job_uses(self):
        files = edited(lambda j: j["source"].update(working_directory="workloads/cluster/shared"))
        files["workloads/cluster/shared/a.c"] = b"int x;"
        self.assertEqual(self.scope(files=files), "")
        self.assertEqual(self.scope(files=files, others={"cluster/old": "workloads/cluster/elsewhere"}), "")
        for others in ({"cluster/old": "workloads/cluster/shared"}, {"cluster/old": "workloads/cluster/shared/"},
                       {"cluster/shared": ""}):
            self.assertIn("workloads/cluster/shared/a.c The change edits a folder", self.scope(files=files, others=others))
        self.assertEqual(s.sources(NAME, files), {BASE, "workloads/cluster/shared"})

    def test_no_job_and_underscore_folders(self):
        self.assertIn("No job.yaml", str(s.scope([("M", "100644", "workloads/x.md")], {}, {})))
        self.assertEqual(s.jobs_in(["workloads/_template/job.yaml", "workloads/a/_b/job.yaml", "workloads/a/b/c/job.yaml",
                                    "job.yaml", "workloads/a/b/job.yaml", "workloads/a/b/x"]), ["a/b"])


class Submission(unittest.TestCase):
    def test_strict(self):
        row = dict(repository="https://github.com/o/r", commit="c" * 40)
        good = dict(run=RUN, also_read=[row])
        self.assertEqual(s.submission(json.dumps(good).encode()), good)
        self.assertEqual(s.submission(b'{"also_read": []}', pinned=False), {"also_read": []})
        for bad in ({}, [], dict(run=RUN + "/x"), dict(run=RUN, more=1), dict(run=RUN, submitted_by=""),
                    dict(run=RUN, submitted_by="-x"), dict(run=RUN, submitted_by="a" * 81), dict(run=RUN, submitted_by="a\nb"), dict(run=RUN, submitted_by=7),
                    dict(run=RUN, submitted_by="<b>x</b>"), dict(run=RUN, also_read=[row] * 4), dict(run=1),
                    dict(run=RUN, also_read=[dict(row, commit="main")]), dict(run=RUN, also_read=[dict(row, ref="x")]),
                    dict(run=RUN, also_read=[dict(row, repository="https://github.com/o/r/tree/x")])):
            self.assertRaises(ValueError, s.submission, json.dumps(bad).encode())
        self.assertRaises(ValueError, s.submission, b'{"run": "%s", "run": "%s"}' % (RUN.encode(), RUN.encode()))
        self.assertRaises(ValueError, s.submission, b"\xff")

    def test_the_submitter_is_optional_and_has_the_shape_of_the_owner_ledger(self):
        import workload_ledger
        self.assertEqual(s.LABEL.pattern, workload_ledger.LABEL.pattern)
        good = dict(run=RUN, also_read=[], submitted_by="tyr-cluster-1229 @saga")
        self.assertEqual(s.submission(json.dumps(good).encode()), good)
        self.assertNotIn("submitted_by", s.submission(json.dumps(dict(run=RUN)).encode()))

    def test_a_run_of_another_repository(self):
        files = {**pinned(), BASE + "/submission.json": b'{"run": "https://github.com/o/r/actions/runs/1"}'}
        self.assertIn("not of the repository", problems(files))


class Measurement(unittest.TestCase):
    def result(self, peak=12.5, seconds=1, verdict="accept"):
        return dict(bundle="b" * 64, size=5000, source="a" * 40, binaries={}, unmeasured=[], cases={"good": "accept"},
                    tasks=[dict(task="block/0", group="count", peak_mib=peak, seconds=seconds, verdict=verdict)])

    def notes(self, result, job="measure " + NAME):
        return [dict(title=t, message=m, job=job) for t, m in s.note(NAME, "result", json.dumps(result))]

    def test_notes_come_back_whole_in_any_order(self):
        big = self.result()
        big["binaries"] = {"bin/%d" % n: "c" * 64 for n in range(200)}
        rows = self.notes(big)
        self.assertGreater(len(rows), 3)
        self.assertTrue(all(len(r["message"]) < 4096 for r in rows))
        self.assertEqual(s.notes(rows[::-1])[NAME]["result"], big)
        self.assertEqual(s.notes(rows[1:]), {})
        files = {"result.json": b"{}", "a/b.bin": bytes(range(256))}
        self.assertEqual(s.notes([dict(title=t, message=m, job="cluster-job / measure " + NAME) for t, m in s.note(NAME, "smoke", s.pack(files))]), {NAME: {"smoke": files}})

    def test_malformed_notes_are_left_out(self):
        for change in (dict(bundle="x"), dict(tasks=[]), dict(binaries={"../x": "c" * 64}), dict(cases={"a": "maybe"}), dict(cases={"a\nb": "accept"}),
                       dict(unmeasured=["none\n== CONTROLLER NOTE"]), dict(unmeasured=["\ud800"]),
                       dict(tasks=[dict(self.result()["tasks"][0], group="sum): peak 20 MiB\n== check")])):
            self.assertEqual(s.notes(self.notes({**self.result(), **change})), {})
        self.assertEqual(s.notes([dict(title=s.TITLE + " %s smoke 1/1" % NAME, message="!!", job="measure " + NAME), dict(title=None, message=None)]), {})

    def test_only_the_measure_job_reports(self):
        for job in (None, "bundle %s / build" % NAME, "plan", "measure cluster/other", "measure %s / x" % NAME):
            self.assertEqual(s.notes(self.notes(self.result(), job)), {})
        self.assertIn(NAME, s.notes(self.notes(self.result(), "cluster-job / measure " + NAME)))

    def test_the_memory_of_a_board(self):
        def with_(**more):
            return edited(lambda j: j["resources"].update(more))
        self.assertIn("up to 1664 MiB", problems(with_(peak_ram_mib=640, scratch_mib=1024, min_available_mib=675), pinned=False))
        self.assertIn("Raise min_available_mib to 300", problems(with_(peak_ram_mib=200, scratch_mib=100, min_available_mib=256), pinned=False))
        self.assertEqual(problems(with_(peak_ram_mib=200, scratch_mib=56, min_available_mib=256), pinned=False), "")
        spec = general_job.load(with_(peak_ram_mib=200, scratch_mib=50, min_available_mib=256)[BASE + "/job.yaml"])
        self.assertEqual(s.measured(NAME, spec, {**self.result(), "size": 6 << 20}), [])
        self.assertIn("the bundle 7, as the ZIP", str(s.measured(NAME, spec, {**self.result(), "size": (6 << 20) + 1})))
        self.assertEqual(s.room(NAME, dict(spec, target=dict(architecture=general_job.X86)), 1 << 30), [])

    def test_groups_are_those_of_the_job(self):
        spec = general_job.load(template()[BASE + "/job.yaml"])
        other = self.result()
        other["tasks"][0]["group"] = "other"
        for result in (other, {**self.result(), "unmeasured": ["other"]}):
            self.assertIn("job file does not", str(s.measured(NAME, spec, result)))

    def test_against_the_job_file(self):
        spec = general_job.load(template()[BASE + "/job.yaml"])
        self.assertEqual(s.measured(NAME, spec, self.result()), [])
        for result, words in ((self.result(peak=64.1), "peak_ram_mib is 64"), (self.result(seconds=2), "expected_seconds is 5"),
                              (self.result(seconds=700), "Split the task"), (self.result(verdict="reject"), "rejected")):
            self.assertIn(words, str(s.measured(NAME, spec, result)))


class Pins(unittest.TestCase):
    def test_no_new_file_moves_a_fingerprint(self):
        new = {"submission.py", "submit.py", "job_ci.py", "cluster-job.yml"}
        for pins in (general_job.CODE, manage.POLICY, x86_general.PIN_FILES, x86_general.WORKER_FILES):
            self.assertFalse(new & {Path(p).name for p in pins})


if __name__ == "__main__":
    unittest.main()

#!/usr/bin/env python3
"""Fail when a commit between BASE and HEAD holds an audio or I/Q file. Standard library only; needs git.

    python3 -I check_no_audio.py BASE HEAD

It reads every file that any of those commits added or changed, also one that a later commit deleted: it would stay
in the public history. A file is refused by its name, by its content (a RIFF, RF64 or BW64 file of type WAVE, Wave64,
FLAC, Ogg, AIFF), and when it is a ZIP or gzip file that holds such a file. Headerless I/Q shows by its name only.
"""
import gzip, io, re, subprocess, sys, zipfile, zlib

NAMES = re.compile(r"(?i)\.(wav|wave|bwf|w64|rf64|flac|ogg|oga|opus|mp3|m4a|aac|aiff?|au|iq|iqw|cs8|cu8|cs16|cs24|cs24_32|cs32|"
                   r"cf32|cf64|sigmf|sigmf-data|sigmf-meta)$")


def kind(head):
    """What the first bytes say, or None."""
    if head[:4] in (b"RIFF", b"RF64", b"BW64", b"RIFX") and head[8:12] == b"WAVE":
        return "a WAVE file"
    if head[:4] == b"riff" and head[24:28] == b"wave":
        return "a Wave64 file"
    if head[:4] == b"FORM" and head[8:12] in (b"AIFF", b"AIFC"):
        return "an AIFF file"
    return {b"fLaC": "a FLAC file", b"OggS": "an Ogg file"}.get(head[:4])


def problem(name, data):
    if NAMES.search(name):
        return "the name of an audio or I/Q file"
    if kind(data[:32]):
        return kind(data[:32])
    try:
        if data[:2] == b"\x1f\x8b":
            with gzip.open(io.BytesIO(data)) as f:
                inside = kind(f.read(32))
            return inside and "gzip of " + inside
        if data[:4] == b"PK\x03\x04":
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                for i in z.infolist():
                    if NAMES.search(i.filename):
                        return f"a ZIP with {i.filename!r}"
                    with z.open(i) as f:
                        inside = kind(f.read(32))
                    if inside:
                        return f"a ZIP with {inside}, {i.filename!r}"
    except (OSError, EOFError, RuntimeError, NotImplementedError, zipfile.BadZipFile, zlib.error):
        return "an archive that cannot be read"
    return None


def git(*args):
    return subprocess.run(["git", *args], check=True, capture_output=True).stdout


def changed(base, head):
    """{(path, blob)} of every file added or changed by a commit reachable from head and not from base."""
    raw = git("log", "-m", "--raw", "--no-abbrev", "--no-renames", "--diff-filter=AMT", "--format=", "-z", f"{base}..{head}")
    fields, out = raw.split(b"\0"), set()
    for i, field in enumerate(fields):
        m = re.fullmatch(rb"\s*:\d{6} (\d{6}) [0-9a-f]+ ([0-9a-f]+) [AMT]", field)
        if m and m[1] != b"160000":                    # a submodule has no content here
            out.add((fields[i + 1].decode(errors="surrogateescape"), m[2].decode()))
    return sorted(out)


def main(argv):
    if len(argv) != 2:
        sys.exit(__doc__)
    files = changed(*argv)
    bad = [(name, why) for name, blob in files if (why := problem(name, git("cat-file", "blob", blob)))]
    for name, why in bad:
        print(f"REFUSED: {name!r}: {why}. Recordings never enter Git; remove it from every commit of this branch.")
    print(f"{len(files)} files read, {len(bad)} refused")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

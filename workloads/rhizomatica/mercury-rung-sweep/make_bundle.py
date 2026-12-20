"""Build from a clean archive of the reviewed Mercury revision, offline."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import zipfile

HERE = Path(__file__).resolve().parent
BUILD = HERE / ".build"
COMMIT = "227497082532743d5bc92a8451bf09cd171b6b4a"
TOOLCHAIN = {
    "gcc-13-aarch64-linux-gnu": "13.3.0-6ubuntu2~24.04.2cross1",
    "libgcc-13-dev-arm64-cross": "13.3.0-6ubuntu2~24.04.2cross1",
    "binutils-aarch64-linux-gnu": "2.42-4ubuntu2.12",
    "libc6-dev-arm64-cross": "2.39-0ubuntu8cross1",
}


def compile_sweep(native=False):
    prefix = "" if native else "aarch64-linux-gnu-"
    if not native:
        for name, version in TOOLCHAIN.items():
            installed = subprocess.check_output(
                ["dpkg-query", "-W", "-f=${Version}", name], text=True)
            if installed != version:
                raise ValueError(f"need {name}={version}")
    with tempfile.TemporaryDirectory(dir=BUILD) as tmp:
        archive = subprocess.check_output(["git", "-C", BUILD / "mercury", "archive", COMMIT])
        subprocess.run(["tar", "-x"], input=archive, cwd=tmp, check=True)
        flags = r'-O2 -std=gnu11 -pthread -D_GNU_SOURCE -ffp-contract=off -DGIT_HASH=\"22749708\"'
        opts = ["make", "-s", "-j4", "CC=" + prefix + "gcc-13", "AR=" + prefix + "ar",
                "FREEDV_FFTW=0", "COMMON_CFLAGS=" + flags, "LDFLAGS=-static -s"]
        for directory, target in (("modem/freedv", "libfreedvdata.a"), ("utils", "rung_sweep")):
            subprocess.run([*opts, "-C", directory, target], cwd=tmp, check=True,
                           env={"PATH": "/usr/bin:/bin", "LANG": "C", "TMPDIR": tmp},
                           stdout=sys.stderr)
        return (Path(tmp) / "utils/rung_sweep").read_bytes()


def bundle(dest):
    binary = compile_sweep()
    if binary[:4] != b"\x7fELF" or binary[18:20] != b"\xb7\0":
        raise ValueError("expected ARM64 ELF")
    files = {"rung_sweep": binary}
    for name in ("run.py", "verify.py", "reference.txt"):
        files[name] = (HERE / name).read_bytes()
    with zipfile.ZipFile(dest, "w") as z:
        for name, data in sorted(files.items()):
            entry = zipfile.ZipInfo(name)
            entry.create_system = 3
            entry.external_attr = (0o100755 if name == "rung_sweep" else 0o100644) << 16
            z.writestr(entry, data)
    return dict(sha256=hashlib.sha256(dest.read_bytes()).hexdigest(),
                binaries={"rung_sweep": hashlib.sha256(binary).hexdigest()},
                size=dest.stat().st_size, unpacked=sum(map(len, files.values())))


if __name__ == "__main__":
    if sys.argv[1:] == ["--native"]:
        exe = BUILD / "rung_sweep.native"
        exe.write_bytes(compile_sweep(native=True))
        exe.chmod(0o755)
    elif len(sys.argv) == 1:
        print(json.dumps(bundle(BUILD / "bundle.zip")))
    else:
        sys.exit("usage: make_bundle.py [--native]")

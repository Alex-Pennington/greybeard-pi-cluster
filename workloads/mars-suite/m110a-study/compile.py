"""Rebuild the Linux tools in a prepared, private build directory."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess

HERE = Path(__file__).resolve().parent
ROOT = Path.cwd().resolve()
SRC = ROOT / "sources"
MODEM = SRC / "mARScom-modem/third_party/m110-modem"
WG = SRC / "waveform-generator"


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run(*args):
    subprocess.run(list(map(str, args)), check=True)


def compile_tools(arch, jobs, parts):
    out = ROOT / "build" / arch
    prefix, tools = out / "prefix", out / "bin"
    tools.mkdir(exist_ok=True, parents=True)
    cross = "aarch64-linux-gnu-" if arch == "arm64" else ""
    os.environ.update(SOURCE_DATE_EPOCH="1780000000", LC_ALL="C", TZ="UTC")
    cc = cross + "gcc"
    cpp = cross + "g++"
    flags = f"-ffile-prefix-map={ROOT}=/study -ffp-contract=off -fno-fast-math"
    args = [
        "-G",
        "Ninja",
        "-DCMAKE_BUILD_TYPE=Release",
        "-DCMAKE_FIND_USE_PACKAGE_REGISTRY=OFF",
        "-DCMAKE_FIND_USE_SYSTEM_PACKAGE_REGISTRY=OFF",
        f"-DCMAKE_C_COMPILER={cc}",
        f"-DCMAKE_CXX_COMPILER={cpp}",
        "-DCMAKE_EXE_LINKER_FLAGS=-static",
        "-DCMAKE_C_FLAGS=" + flags,
        "-DCMAKE_CXX_FLAGS=" + flags,
    ]
    if cross:
        args.extend(["-DCMAKE_SYSTEM_NAME=Linux", "-DCMAKE_SYSTEM_PROCESSOR=aarch64"])

    def build(name, source, targets, *options, rename=None):
        b = out / name
        run("cmake", "-S", source, "-B", b, *args, *options)
        run(
            "cmake",
            "--build",
            b,
            "--parallel",
            jobs,
            *(["--target", *targets] if targets else []),
        )
        for target in targets:
            (exe,) = (p for p in b.rglob(target) if p.is_file())
            dest = tools / (rename or {}).get(target, target)
            run(cross + "strip", "--strip-all", "-o", dest, exe)
            dest.chmod(0o755)
            machine = int.from_bytes(dest.read_bytes()[18:20], "little")
            if machine != (183 if cross else 62) or "INTERP" in subprocess.check_output(
                [cross + "readelf", "-l", dest], text=True
            ):
                raise ValueError(f"Expected a static {arch} executable for {target}")
            print(dest.name, sha(dest), flush=True)

    if "stock" in parts:
        build(
            "stock",
            MODEM,
            ["m110a_rx", "m110_lan", "modem_tx_wav", "m110d_chan"],
            rename={"modem_tx_wav": "current_tx"},
        )
    if "render" in parts:
        build(
            "old",
            SRC / "greybeard-ale-public/third_party/m110-modem",
            ["modem_tx_wav", "hfchansim"],
        )
        tc = out / "host.cmake"
        tc.write_text("# Compilers set by CMake flags.\n")
        build(
            "channel",
            WG / "channel-sim",
            ["pathsim_chain"],
            f"-DCMAKE_TOOLCHAIN_FILE={tc}",
        )
        build(
            "signal",
            WG,
            ["signal_lab_render"],
            "-DWFG_TARGET=host",
            "-DBUILD_TESTING=ON",
            "-DWFG_ENABLE_ENCODER_PLUGINS=OFF",
        )
    if "kg" in parts:
        build(
            "core",
            SRC / "modem-core",
            [],
            "-DMODEM_BUILD_TESTS=OFF",
            "-DMODEM_ARTICLE_DATA=OFF",
            "-DM110_BODY_RECEIVER_CIR_ENGINE=ON",
            "-DM110_CW_TONE_CANCELLER=ON",
            "-DM110_RECEIVE_BAND_LIMIT=ON",
            f"-DCMAKE_INSTALL_PREFIX={prefix}",
        )
        run("cmake", "--install", out / "core")
        (config,) = prefix.rglob("ModemCoreConfig.cmake")
        build(
            "workspace",
            SRC / "modem-workspace",
            ["m110_app_decode", "m110_tx_to_pcm"],
            f"-DCMAKE_PREFIX_PATH={prefix}",
            f"-DModemCore_DIR={config.parent}",
            f"-DWAVEFORM_GENERATOR_SOURCE={WG}",
            f"-DPATHSIM_CHAIN={tools / 'pathsim_chain'}",
            *(
                [f"-DCMAKE_CXX_COMPILER_LAUNCHER=python3;{HERE}/arm_compile.py"]
                if cross
                else []
            ),
        )
    if "experiment" in parts:
        run(
            cpp,
            "-std=c++17",
            "-O2",
            "-static",
            "-I" + str(SRC / "candidate/src"),
            SRC / "geometry.cpp",
            "-o",
            out / "geometry",
        )
        if not cross:
            run(out / "geometry")
        build(
            "observed",
            SRC / "observed",
            ["m110_lan"],
            rename={"m110_lan": "observed_lan"},
        )
        build(
            "candidate",
            SRC / "candidate",
            ["m110a_rx", "m110_lan"],
            rename={"m110a_rx": "study_rx", "m110_lan": "study_lan"},
        )
    info = {
        "arch": arch,
        "flags": flags.replace(str(ROOT), "<build-root>"),
        "tools": {
            x: subprocess.check_output([x, "--version"], text=True).splitlines()[0]
            for x in [cc, cpp, "cmake", "ninja", cross + "ld"]
        },
        "binaries": {p.name: sha(p) for p in sorted(tools.iterdir())},
    }
    (out / "build.json").write_text(json.dumps(info, indent=2) + "\n")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("arch", choices=["x86_64", "arm64"])
    p.add_argument("--jobs", type=int, default=3)
    p.add_argument(
        "--parts",
        nargs="+",
        default=["stock", "render", "kg", "experiment"],
        choices=["stock", "render", "kg", "experiment"],
    )
    a = p.parse_args()
    compile_tools(a.arch, a.jobs, a.parts)

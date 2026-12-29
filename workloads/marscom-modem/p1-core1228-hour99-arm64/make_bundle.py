"""Pack the bundle and pins.json with a fixed order and fixed times, so two builds give the same ZIP. Standard library only.

    python3 -I make_bundle.py WORK JOB_DIR OUT.zip BASE CAND

The modem's Python comes from the baseline checkout, which build.sh leaves checked out last; the candidate changes no
Python file. Binaries: build-base/ holds the transmitters, the channel simulator and the receivers of the baseline, build-cand/ the receivers of the
candidate. The NumPy wheel goes in whole, as greybeard-pi-cluster's matrix jobs ship it, so its
sources are not bundle text. pins.json names both commits, every binary's SHA-256 and which receivers differ between the arms.
"""
import hashlib
import json
import subprocess
import sys
import zipfile
from pathlib import Path

STAMP = (1980, 1, 1, 0, 0, 0)
WHEEL = ("numpy-2.1.3-cp313-cp313-manylinux_2_17_aarch64.manylinux2014_aarch64.whl",
         "c181ba05ce8299c7aa3125c27b9c2167bca4a4445b7ce73d5febc411ca692e43")
MODEM_FILES = ("conformance/runner_lib.py", "conformance/stream_rx.py", "conformance/progress_lib.py",
               "tools/live_110a.py", "tools/live_110d.py", "tools/modem_payload.py")
JOB_FILES = ("task.py", "verify.py", "hour99.py")
RECEIVERS = {"m110_lan": "bM/bin/m110_lan", "appc_rx": "dsp/appc_rx", "m110d_rx": "bM/bin/m110d_rx"}
TRANSMITTERS = {"modem_tx_wav": "bM/bin/modem_tx_wav", "appc_tx": "dsp/appc_tx", "m110d_tx": "bM/bin/m110d_tx",
                "m110d_chan": "conformance/m110d_chan"}


def sha(data):
    return hashlib.sha256(data).hexdigest()


def static_arm64(data, name):
    assert data[:6] == b"\x7fELF\x02\x01", f"{name} is not a little-endian ELF64"
    assert int.from_bytes(data[18:20], "little") == 183, f"{name} is not arm64"
    off, size, count = (int.from_bytes(data[o:o + n], "little") for o, n in ((32, 8), (54, 2), (56, 2)))
    assert all(int.from_bytes(data[off + i * size:off + i * size + 4], "little") != 3 for i in range(count)), \
        f"{name} is not static"


def main(work, job, out, base, cand):
    work, job = Path(work), Path(job)
    head = subprocess.check_output(["git", "-C", str(work / "modem"), "rev-parse", "HEAD"]).decode().strip()
    assert head == base, f"the modem checkout is at {head}, not the baseline"
    files, pins = {}, {"base": {}, "cand": {}}
    for name in MODEM_FILES:
        files[name] = ((work / "modem" / name).read_bytes(), 0o644)
    for name in JOB_FILES:
        files[name] = ((job / name).read_bytes(), 0o644)
    for arm, table in (("base", {**TRANSMITTERS, **RECEIVERS}), ("cand", RECEIVERS)):
        for tool, rel in table.items():
            data = (work / f"out-{arm}" / rel).read_bytes()
            static_arm64(data, f"{arm}/{tool}")
            files[f"build-{arm}/{rel}"] = (data, 0o755)
            pins[arm][tool] = sha(data)
    wheel = work / "wheel" / WHEEL[0]
    data = wheel.read_bytes()
    assert sha(data) == WHEEL[1], "NumPy wheel is not the pinned one"
    files[WHEEL[0]] = (data, 0o644)              # one file; the task unpacks it into its work directory
    differ = sorted(t for t in RECEIVERS if pins["base"][t] != pins["cand"][t])
    # The candidate changes code of the serial and Appendix C receivers. The Appendix D receiver is the determinism control.
    assert differ == ["appc_rx", "m110_lan"], \
        f"receivers that differ between the arms: {differ}; expected appc_rx and m110_lan, with m110d_rx identical"
    manifest = {"commits": {"modem_base": base, "modem_cand": cand, "numpy_wheel_sha256": WHEEL[1]},
                "candidate_cxxflags": "", "binaries": pins, "receivers_differ": differ}
    files["pins.json"] = ((json.dumps(manifest, indent=1, sort_keys=True) + "\n").encode(), 0o644)
    with zipfile.ZipFile(out, "w") as z:
        for name in sorted(files):
            info = zipfile.ZipInfo(name, STAMP)
            info.compress_type, info.external_attr = zipfile.ZIP_DEFLATED, files[name][1] << 16
            z.writestr(info, files[name][0], compresslevel=9)
    print(json.dumps(manifest, indent=1, sort_keys=True))


if __name__ == "__main__":
    if len(sys.argv) != 6:
        sys.exit(__doc__)
    main(*sys.argv[1:])

"""The one place that knows how each mARScom arm is started. up_arms.csv is the table.

The upgrade's command line is read from its own documents (third_party/m110-modem/docs/
m110a-mmse-stream.md "Trace", m110a-poor-channel.md "Short interleaver under the MMSE equaliser",
110d-appa-lan.md): `--trace` / `--rx-trace` print the `study ...` and `observer ...` lines on
stderr and change no decision; `--short-dfe` / `--rx-short-dfe` and `--repeat-dfe` /
`--rx-repeat-dfe` give the short modes back to the DFE. Confirm the table at pin time (README,
"To confirm at pin time"); the qualification task fails when it is wrong.

The study's receivers.mf() and receivers.ml() run unchanged. Only the executable, its extra
arguments and M110_STUDY are set here, in the short-lived child that holds one observation.
"""

import csv
import os
import subprocess
from pathlib import Path

HERE = Path(__file__).resolve().parent
ARMS = {
    (r["arm"], r["profile"]): dict(exe=r["executable"], argv=r["argv"].split(), env=r["env"])
    for r in csv.DictReader((HERE / "up_arms.csv").read_text().splitlines())
}
PROFILES = ("MF", "ML")


def executable(profile, arm):
    """The bundle member an observation's `binary` digest names."""
    if profile in PROFILES:
        return ARMS[arm, profile]["exe"]
    return {"KF": "m110_app_decode", "KL": "m110_app_decode", "BF": "reference", "BL": "reference"}[profile]


class Spawn:
    """What tools/live_110a.py sees as `subprocess`: the arm's executable and arguments replace
    the name receivers.ml() chose. Everything else is the real module."""

    def __init__(self, path, argv):
        self.path, self.argv = str(path), list(argv)

    def __getattr__(self, name):
        return getattr(subprocess, name)

    def Popen(self, argv, **kw):
        return subprocess.Popen([self.path, *argv[1:], *self.argv], **kw)


def receive(profile, arm, work, pcm):
    """Call in the child process of one observation. Returns the study's raw receiver evidence."""
    import receivers
    import stream_rx

    spec = ARMS[arm, profile]
    os.environ.pop("M110_STUDY", None)
    if spec["env"]:
        key, _, value = spec["env"].partition("=")
        os.environ[key] = value
    if profile == "MF":
        plain = receivers.run

        def run(folder, exe, *args, **kw):
            if exe in ("m110a_rx", "study_rx"):
                return plain(folder, spec["exe"], *spec["argv"], *args, **kw)
            return plain(folder, exe, *args, **kw)

        receivers.run = run
        return receivers.mf(work, True)
    live = stream_rx._live("live_110a")
    live.subprocess = Spawn(receivers.BIN / spec["exe"], spec["argv"])
    return receivers.ml(work, pcm, True)

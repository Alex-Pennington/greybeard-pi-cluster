"""Write job.yaml: 99 modes x 60 segments, one task each. Standard library only.

    python3 -I gen_job.py > job.yaml

Groups put the task that GitHub measures first: 75L segment 1 (the receiver whose memory grows fastest, and an odd seed,
so the candidate-first order is measured too) for "slow", 4800S (the most processor time) for "serial", C9600VL and D12L
for the two appendices. The resources are those the measurement
set; submit.py checks them against it. Pins in the header stay zeros for submit.py to write.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hour99 as H  # noqa: E402

JOB = "p1-ring84-hour99-arm64-v3"
SMOKE = ("2400S", 0)        # its own group, so that the measurement also runs 4800S, the first task of "serial"
FIRST = {"slow": ("75L", 1), "serial": ("4800S", 0), "appc": ("C9600VL", 0), "appd": ("D12L", 0)}
# peak_ram_mib is 448, raised from 320 for v3 on the owner's ruling of 2026-12-28 ("Raise limit, rerun"). In v2 four
# segments (75L/11, 75L/27, 75L/30, 75S/43) went over 320 in both arms: the baseline modem's 75 bps canceller buffer adds
# about 88 MiB, and the process tree peaks at 340 to 351 MiB. See findings-75L-memory.md.
RESOURCES = dict(cpus=1, peak_ram_mib=448, scratch_mib=128, timeout_seconds=3600, output_mib=2, min_available_mib=675,
                 expected_seconds=1800)


def group(mode, seg=None):
    if (mode, seg) == SMOKE:
        return "smoke"
    if mode in ("75S", "75L"):
        return "slow"
    return H.receiver(mode)


def ordered():
    """{group: [(mode, segment), ...]} with the measured task first."""
    by = {}
    for seg in range(H.SEGMENTS):
        for mode in H.MODES:
            by.setdefault(group(mode, seg), []).append((mode, seg))
    for g, first in FIRST.items():
        by[g].remove(first)
        by[g].insert(0, first)
    return by


def main():
    w = sys.stdout.write
    w(f"""# Review manifest, never a shell script. Written by gen_job.py; do not edit by hand.
schema_version: 2
project: marscom-modem
job_name: {JOB}
source:
  repository: https://github.com/Alex-Pennington/greybeard-pi-cluster
  git_commit: "0000000000000000000000000000000000000000"
  working_directory: workloads/marscom-modem/{JOB}
bundle:
  sha256: "0000000000000000000000000000000000000000000000000000000000000000"
build:
  architecture: arm64
  command: bash workloads/marscom-modem/{JOB}/build.sh
  binaries:
""")
    for arm, tools in (("base", ("bM/bin/modem_tx_wav", "dsp/appc_tx", "bM/bin/m110d_tx", "conformance/m110d_chan",
                                 "bM/bin/m110_lan", "dsp/appc_rx", "bM/bin/m110d_rx")), ("cand", ("bM/bin/m110_lan", "dsp/appc_rx", "bM/bin/m110d_rx"))):
        for t in tools:
            w(f'    build-{arm}/{t}: "{"0" * 64}"\n')
    w("""target:
  architecture: arm64
  os: Raspberry Pi OS Lite 64-bit Trixie
  dependencies:
  - the system's Python 3.13
  - NumPy 2.1.3, its wheel bundled whole and unpacked by the task into work_dir
  - every binary is static
network: loopback
tasks:
""")
    for g, tasks in ordered().items():
        for mode, seg in tasks:
            w(f"  - {{id: seg/{mode}/{seg:02d}, group: {g}, seed: {H.seed(mode, seg)}, params: {{mode: {mode}, seg: {seg}}}}}\n")
    w("commands:\n")
    for g in ("smoke", *FIRST):
        w(f"""  {g}:
    argv: [/usr/bin/python3, -I, task.py, --mode, "{{param.mode}}", --segment, "{{param.seg}}", --seed, "{{seed}}",
           --attempt-dir, "{{attempt_dir}}", --work-dir, "{{work_dir}}"]
    exit_codes: [0]
""")
    w("""smoke:
  task: seg/2400S/00
  boards: 1
  expect_exit: 0
verifier:
  argv: [/usr/bin/python3, -I, verify.py, --mode, "{param.mode}", --segment, "{param.seg}", --seed, "{seed}",
         --attempt-dir, "{attempt_dir}", --exit, "{exit}"]
  accept_exit: [0]
  timeout_seconds: 120
  memory_mib: 256
resources:
""")
    for k, v in RESOURCES.items():
        w(f"  {k}: {v}\n")
    w("""outputs: [result.json, got-base.z, got-cand.z]
constraints:
  offline: true
  physical_rf: false
  privileged_access: false
""")


if __name__ == "__main__":
    main()

"""The tasks of the merge-candidate job: what each runs and what it must show. The task and the verifier both import it."""
import hashlib
import random

ARMS = ("candidate", "control")
SILENCE_S = 2                       # digital zeros appended to each 75 bps recording, as conformance/stream_rx.py appends
CHANNEL = ["--snr", "40", "--noise-bw", "3000", "--preset", "awgn", "--foff", "20", "--ppm", "50"]
OUT_MAX = 100_000                   # characters of a program's output that a result keeps
RATE_BPS = {"75S": 75, "75L": 75}

# 75 bps inputs: (mode, payload bytes, samples cut from the end of the signal, channel on, seed). A payload of 530 to
# 578 bytes is 57 to 62 s of data. A cut of 2000 to 8900 samples stops the transmitter inside the flush bits, so the
# whole message is still on the air.
EDGE = [
    # inputs on which an x86 build of the control excises a frame
    ("75L", 562, 4000, True, 11), ("75L", 562, 2000, True, 43), ("75L", 562, 3900, False, 11),
    ("75S", 530, 8900, False, 530), ("75S", 533, 8900, False, 533),
    ("75S", 575, 8900, False, 575), ("75S", 578, 8900, False, 578),
    # the same 75S stops through the channel simulator
    ("75S", 530, 8900, True, 530), ("75S", 533, 8900, True, 533),
    ("75S", 575, 8900, True, 575), ("75S", 578, 8900, True, 578),
    # the transmitter's own ramp down, then silence
    ("75S", 562, 0, True, 11), ("75S", 562, 0, True, 27), ("75S", 562, 0, True, 43),
    ("75L", 562, 0, True, 11), ("75L", 562, 0, True, 27), ("75L", 562, 0, True, 30),
]


def edge_id(mode, size, cut, channel, seed):
    return f"edge/{mode}/{size}/cut{cut}/{'chan' if channel else 'clean'}/{seed}"


def payload(size, seed):
    return random.Random(seed).randbytes(size)


def sha256(data):
    return hashlib.sha256(data).hexdigest()


# Each compiled test: how it is started, the line its output must hold once, and how many lines must say PASS.
# A None line means that the test prints nothing when it passes.
# name: (argv, line, pass_lines)
UNIT = {
    "unit/appc_quick": (["{here}/bin/appc_test", "--quick"],
                        "loopback 16/16 modes exact and clean; 0 failures total", 0),
    "unit/test_late_start": (["{here}/bin/test_late_start"], "50/50 late-start cases passed", 50),
    "unit/test_signal_end": (["{here}/bin/test_signal_end"], "34/34 signal-end cases passed", 34),
    "unit/appd_interop_quick": (["python", "{here}/interop.py", "--tx", "{here}/bin/m110d_tx", "--rx",
                                 "{here}/bin/m110d_rx", "--subset", "quick", "--jobs", "1", "--work", "{work}/interop"],
                                "interop: PASS (0 failing)", 2),
    "unit/test_preamble_frames": (["{here}/bin/test_preamble_frames"], "Passed: 7  Failed: 0", 7),
    "unit/test_multipath_acq": (["{here}/bin/test_multipath_acq"], "8 passed, 0 failed", 8),
    "unit/test_grid_step": (["{here}/bin/test_grid_step"], "12/12 grid-step cases passed", 12),
    "unit/test_dfe_context": (["{here}/bin/test_dfe_context"], "11 passed, 0 failed", 11),
    "unit/test_table_xi_modes": (["{here}/bin/test_table_xi_modes"], "10/10 Table XI / Harris code cases passed", 10),
    "unit/test_block_gate": (["{here}/bin/test_block_gate"], "test_block_gate: 20 passed, 0 failed", 20),
    "unit/test_modem_tx": (["{here}/bin/test_modem_tx"], "test_modem_tx: all passed", 0),
    "unit/test_iq_loopback": (["{here}/bin/test_iq_loopback"], "=== Results: 13 passed, 0 failed ===", 13),
    "unit/test_iq_file_source": (["{here}/bin/test_iq_file_source"], "--- Results: 11 passed, 0 failed ---", 11),
    "unit/test_sample_source": (["{here}/bin/test_sample_source"], "Passed: 10", 10),
    "unit/test_serial_acquisition": (["{here}/bin/test_serial_acquisition"],
                                     "[RX] grid step at data frame 20 (data +0.333333 s): -3 symbols (-1.25 ms)", 0),
    "unit/test_appd_preamble": (["{here}/bin/test_appd_preamble"], None, 0),
    "unit/test_melp_synth": (["{here}/bin/test_melp_synth"], "all checks passed", 0),
    "unit/melp_synth_cli": (["{here}/bin/melp_synth", "{here}/fixed.params", "{work}/melp_synth_cli.wav"],
                            "melp_synth: 8 frames, 180 samples/frame, 1440 samples", 0),
    "unit/test_stanag4591_tables": (["{here}/bin/test_stanag4591_tables"], "test_stanag4591_tables: all passed", 0),
    "unit/test_appa_proto": (["{here}/bin/test_appa_proto"], "24/24 Appendix A protocol checks passed", 24),
    "unit/appa_rx_block_errors": (["python", "{here}/test_rx_block_errors.py", "{here}/bin/rx_block_errors"], "OK", 0),
    "unit/appa": (["{here}/bin/s5066_appa_test"], "s5066_appa_test: all 61 checks passed", 0),
    "unit/channel": (["{here}/bin/bench_channel", "8000000", "1"], "8000000 S/s:", 0),
    "m75test/default": (["{here}/bin/test_m75"], "70/70 75 bps cases passed", 70),
}
# Lines test_m75 must also hold: the cases that the repair added, which count excised frames.
M75_EDGE_CASES = [f"75S {what}, {how}: excised frames {n}" for what, n in
                  (("burst into zeros", 0), ("zeros into burst", 0)) for how in ("whole", "stream")]


def build_tasks():
    tasks = {name: ("m75" if name.startswith("m75") else
                    "slow" if name in ("unit/appc_quick", "unit/test_late_start", "unit/test_signal_end") else "unit", 0)
             for name in UNIT}
    for row in EDGE:
        tasks[edge_id(*row)] = ("edge", row[4])
    return tasks


TASKS = build_tasks()               # task id: (group, seed)
EDGE_BY_ID = {edge_id(*row): row for row in EDGE}

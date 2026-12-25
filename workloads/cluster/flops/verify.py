#!/usr/bin/env python3
"""Accept or reject one finished flops attempt. Standard library only, read-only.

    /usr/bin/python3 -I verify.py --task-id ID --variant portable|tuned --seed N --attempt-dir DIR --exit CODE
                                  [--smoke ID]

Exit 0 accepts, 1 rejects with the reason on stderr. It checks that flops.json belongs to the task and to the
bundle beside this file (architecture, source hash, build flags), that every kernel ran with the expected size
and operation count, and that every result is right: residuals within their limits, each summary value within
its tolerance of the reference, and for the portable variant the checksum equal to the reference bit for bit
(the two libm kernels excepted). Timing is never judged: any positive times are accepted, as long as the
figures derived from them agree with them. A tuned task on a CPU without the build's instruction set is a
valid observation with no kernels. The smoke task must be measured.
"""
import argparse, hashlib, json, math, re, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SOURCES = ("flops.c", "kernels.c", "kernels.h")
MACHINES = {62: "x86_64", 183: "aarch64"}
REPS = 7
PORTABLE = "-O2 -fno-fast-math -ffp-contract=off"
FLAGS = {("x86_64", "portable"): PORTABLE, ("x86_64", "tuned"): "-O3 -march=x86-64-v2 -ffp-contract=fast",
         ("aarch64", "portable"): PORTABLE, ("aarch64", "tuned"): "-O3 -mcpu=cortex-a72 -ffp-contract=fast"}
HEX16 = re.compile(r"[0-9a-f]{16}")


def lu_ops(n):
    """Factor: n - 1 reciprocals, n (n - 1) / 2 scalings, 2 k^2 for k < n. Solve: 2 n (n - 1) + n."""
    return (n - 1) + n * (n - 1) // 2 + (n - 1) * n * (2 * n - 1) // 3 + 2 * n * (n - 1) + n


def chol_ops(n):
    """Factor 4 n (n - 1) (n - 2) / 3 + 3 n (n - 1) + 2 n, two triangular solves 8 n (n - 1) + 4 n."""
    return 4 * n * (n - 1) * (n - 2) // 3 + 3 * n * (n - 1) + 2 * n + 8 * n * (n - 1) + 4 * n


def fft_ops(n):
    """A forward and an inverse transform, each n / 2 log2(n) butterflies of 10 operations."""
    return 10 * n * (n.bit_length() - 1)


# name: unit, n, iterations per repeat, operations per iteration, checksum of the portable build (None where libm
# decides), summary value, its relative tolerance, residual limit (None where there is no residual).
KERNELS = {
    "lu_d_1000": ("flops", 1000, 1, lu_ops(1000), "cec10def3823c993", 999.99999999999386, 1e-9, 100.0),
    "lu_d_100": ("flops", 100, 300, lu_ops(100), "8b4915da93fccdb5", 99.999999999998622, 1e-9, 100.0),
    "fir_cf_64": ("flops", 64, 100, 8 * 64 * 4096, "0e00a50e1aacd318", 6066.551000964595, 1e-5, 1e-4),
    "chol_cd_33": ("flops", 33, 4000, chol_ops(33), "66538219c7f08fdd", 0.43665505887349615, 1e-9, 100.0),
    "fft_cf_1024": ("flops", 1024, 2000, fft_ops(1024), "c6327e67fc41cf80", 0.99999993347309468, 1e-5, 1e-4),
    "fft_cd_1024": ("flops", 1024, 2000, fft_ops(1024), "96ae95d52c150ad7", 1.0000000000000007, 1e-12, 1e-12),
    "fft_cf_65536": ("flops", 65536, 20, fft_ops(65536), "91716e6005ff2ca8", 0.99999993439620771, 1e-5, 1e-4),
    "fft_cd_65536": ("flops", 65536, 20, fft_ops(65536), "a229d4d86c1d25dc", 1.0000000000000222, 1e-12, 1e-12),
    "trans_d": ("calls", 2048, 500, 4 * 2048, None, 3727.4603921532889, 1e-9, None),
    "trans_f": ("calls", 2048, 500, 4 * 2048, None, 3727.4604076743126, 1e-5, None),
    "triad_d": ("bytes", 1 << 22, 10, 24 * (1 << 22), "cfd0b56ce9222325", 1876426752.0, 0.0, 0.0),
}


class Reject(Exception):
    pass


def need(ok, why):
    if not ok:
        raise Reject(why)


def number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def close(a, b, rel):
    return number(a) and abs(a - b) <= rel * abs(b)


def load(path):
    def refuse(name):
        raise Reject(f"{path.name} holds {name}")
    need(path.is_file() and not path.is_symlink(), f"{path.name} is missing")
    need(path.stat().st_size <= 1 << 20, f"{path.name} is too large")
    try:
        data = json.loads(path.read_text(), parse_constant=refuse)
    except ValueError:
        raise Reject(f"{path.name} is not JSON") from None
    need(isinstance(data, dict), f"{path.name} is not an object")
    return data


def bundle():
    """The architecture of the bundled binary and the hash of the bundled sources."""
    binary = (HERE / "build" / "flops").read_bytes()
    return (MACHINES[int.from_bytes(binary[18:20], "little")],
            hashlib.sha256(b"".join((HERE / name).read_bytes() for name in SOURCES)).hexdigest())


def kernel(k, name, variant):
    unit, n, iters, ops, checksum, value, tolerance, limit = KERNELS[name]
    need(isinstance(k, dict) and k.get("name") == name, f"kernel {name} is missing or out of order")
    for key, want in (("unit", unit), ("n", n), ("iters", iters), ("ops", ops)):
        need(type(k.get(key)) is type(want) and k[key] == want, f"{name}: {key} {k.get(key)!r} is not {want!r}")
    times = k.get("reps_s")
    need(isinstance(times, list) and len(times) == REPS and all(number(t) and t > 0 for t in times),
         f"{name}: reps_s is not {REPS} positive times")
    ordered = sorted(times)
    for key, want in (("min_s", ordered[0]), ("median_s", ordered[REPS // 2]), ("max_s", ordered[-1])):
        need(close(k.get(key), want, 1e-6), f"{name}: {key} is not that of reps_s")
    for key, seconds in (("rate_best", ordered[0]), ("rate_median", ordered[REPS // 2])):
        need(close(k.get(key), ops * iters / seconds, 1e-6), f"{name}: {key} is not operations over time")
    need(number(k.get("cv")) and k["cv"] >= 0, f"{name}: cv")
    need(k.get("ok") is True, f"{name}: the program's own check failed")
    need(isinstance(k.get("hash"), str) and HEX16.fullmatch(k["hash"]), f"{name}: hash")
    need(close(k.get("value"), value, tolerance), f"{name}: value {k.get('value')!r} is not {value!r}")
    if limit is None:
        need(k.get("residual") is None, f"{name}: an unexpected residual")
    else:
        need(number(k.get("residual")) and 0 <= k["residual"] <= limit, f"{name}: residual {k.get('residual')!r}")
    if variant == "portable" and checksum is not None:
        need(k["hash"] == checksum, f"{name}: checksum {k['hash']} is not {checksum}")


def verify(a):
    need(a.exit == 0, f"exit {a.exit}: no measurement")
    t = load(Path(a.attempt_dir) / "flops.json")
    want = dict(schema="flops/1", task_id=a.task_id, variant=a.variant, seed=a.seed, reps=REPS, iters_percent=100)
    for key, value in want.items():
        need(type(t.get(key)) is type(value) and t[key] == value, f"{key} {t.get(key)!r} is not {value!r}")
    machine, source = bundle()
    build, host = t.get("build"), t.get("host")
    need(isinstance(build, dict) and isinstance(host, dict), "build or host is missing")
    need(build.get("arch") == machine and host.get("machine") == machine, f"the build or the host is not {machine}")
    need(build.get("source_sha256") == source, "source_sha256 is not that of the bundled sources")
    need(build.get("flags") == FLAGS[machine, a.variant] and build.get("harness_flags") == PORTABLE,
         "the build flags are not this variant's")
    kernels = t.get("kernels")
    need(isinstance(kernels, list), "kernels is not a list")
    if t.get("outcome") == "unsupported-cpu":
        need(a.variant == "tuned" and not kernels, "only a tuned task may find its CPU unsupported, with no kernels")
        need(a.task_id != a.smoke, "the smoke task must be measured")
        return "unsupported-cpu"
    need(t.get("outcome") == "measured", f"outcome {t.get('outcome')!r}")
    need(len(kernels) == len(KERNELS), f"{len(kernels)} kernels, not {len(KERNELS)}")
    for k, name in zip(kernels, KERNELS):
        kernel(k, name, a.variant)
    return "measured"


def main(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument("--task-id", required=True)
    p.add_argument("--variant", required=True, choices=("portable", "tuned"))
    p.add_argument("--seed", type=int, required=True)
    p.add_argument("--attempt-dir", required=True)
    p.add_argument("--exit", type=int, required=True)
    p.add_argument("--smoke", default="")
    a = p.parse_args(argv)
    try:
        print("accepted:", verify(a))
    except Reject as why:
        print("rejected:", why, file=sys.stderr)
        return 1
    except (KeyError, TypeError, ValueError, OSError) as why:
        print("rejected: malformed attempt:", repr(why), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

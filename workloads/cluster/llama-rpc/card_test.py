#!/usr/bin/env python3
"""Cold load of one board-sized server whose cache lies on a slow disk.

Cache files that are not on the disk yet count against the server's memory limit. A board has 440 MiB of weights, a limit of
512 MiB and a slow card. Here: 432 MiB of weights (18 tensors) under 496 MiB, 8 MiB less room than a board, for the larger
work buffers of the real model. The data comes over loopback, so faster than over 100 Mb/s.
Usage, as root on a hosted runner: card_test.py --bin DIR --model MODEL.gguf --work DIR --card MOUNTED_SLOW_DISK
"""
import argparse
import pathlib
import re
import sys
import threading
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import loopback_test as lt  # noqa: E402

WEIGHTS, LIMIT = 432, 496
OVERRIDE = rf"blk\.[0-5]\.ffn_(gate|up|down)_exps\.weight=RPC0[127.0.0.1:{lt.PORT}]"


def load(args, name, properties, rounds):
    for turn in range(rounds):
        cache = f"{name}-{turn}"
        folder = args.card / cache
        folder.mkdir()
        (args.work / cache).mkdir(parents=True)
        (args.work / cache / "s00").symlink_to(folder)
        servers = lt.Servers(args, cache, 1, limits={0: LIMIT}, extra=properties)
        stat = pathlib.Path(f"/sys/fs/cgroup/system.slice/{servers.units[0]}.service/memory.stat")
        dirty, stop = [0], threading.Event()

        def sample():
            while not stop.wait(0.1):
                try:
                    text = stat.read_text()
                    dirty.append(sum(int(re.search(rf"^{k} (\d+)", text, re.M)[1]) for k in ("file_dirty", "file_writeback")))
                except (OSError, TypeError):
                    pass

        thread = threading.Thread(target=sample)
        thread.start()
        client = lt.Coordinator(args, "llama-server-moe", f"{cache}.log", extra=[
            "--rpc", f"127.0.0.1:{lt.PORT}", "--override-tensor", OVERRIDE, "--verbosity", "4"])
        seconds = client.ready()
        ended = servers.ended()
        began = time.monotonic()
        lt.sh("sync")
        flush = time.monotonic() - began
        stop.set()
        thread.join()
        peak = servers.peak_mib()[0]
        client.stop()
        servers.stop()
        lt.check(f"{name}, round {turn + 1}", seconds is not None and not ended,
                 f"load {seconds and round(seconds, 1)} s, then {flush:.1f} s until the cache was on the disk; "
                 f"unwritten cache at most {max(dirty) / lt.MIB:.1f} MiB; VmHWM {peak:.1f} MiB; ended: {ended}"
                 + (f"; last kill: {lt.last_oom()}" if ended else ""))
        lt.sh("rm", "-r", str(folder))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    for name in ("--bin", "--model", "--work", "--card"):
        parser.add_argument(name, type=pathlib.Path, required=True)
    args = parser.parse_args()
    args.bin, args.model, args.work, args.card = (p.resolve() for p in (args.bin, args.model, args.work, args.card))
    began = time.monotonic()
    lt.sh("dd", "if=/dev/zero", f"of={args.card}/speed", "bs=1M", "count=100", "conv=fsync")
    rate = 100 / (time.monotonic() - began)
    print(f"the slow disk writes {rate:.1f} MiB/s", flush=True)
    if rate > 13:
        raise SystemExit("the disk is not slow, the test would show nothing")
    lt.sh("rm", f"{args.card}/speed")
    load(args, "plain-unit", (), 3)
    # two settings of the unit that could help if the first fails: throttle before the limit, or write back per unit
    load(args, "MemoryHigh", ("-p", f"MemoryHigh={LIMIT - 24}M"), 2)
    load(args, "IOAccounting", ("-p", "IOAccounting=yes"), 2)
    raise SystemExit(not all(passed for _, passed in lt.results))


if __name__ == "__main__":
    main()

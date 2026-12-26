#!/usr/bin/env python3
"""Cold load of one board-sized server whose cache lies on a slow disk.

Cache files that are not on the disk yet count against the server's memory limit. A board has 440 MiB of weights, a limit of
512 MiB and a slow card. Here: 432 MiB of weights (18 tensors) under 496 MiB, 8 MiB less room than a board, for the larger
work buffers of the real model. --net N relays the data to the server at N Mbit/s; 0 is loopback, faster than any board's link.
Usage, as root on a hosted runner: card_test.py --bin DIR --model MODEL.gguf --work DIR --card MOUNTED_SLOW_DISK [--net MBIT]
"""
import argparse
import pathlib
import re
import socket
import sys
import threading
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import loopback_test as lt  # noqa: E402

WEIGHTS, LIMIT = 432, 496
OVERRIDE = rf"blk\.[0-5]\.ffn_(gate|up|down)_exps\.weight=RPC0[127.0.0.1:{lt.PORT + 100}]"


def relay(mbit):
    """Listen on PORT + 100 and pass bytes on to the server on PORT, towards it at no more than mbit Mbit/s."""
    def pump(source, sink, rate):
        due = time.monotonic()
        try:
            while data := source.recv(16384):
                if rate:
                    due = max(due, time.monotonic() - 0.05) + len(data) / rate
                    time.sleep(max(0, due - time.monotonic()))
                sink.sendall(data)
        except OSError:
            pass
        for end in (source, sink):
            try:
                end.shutdown(socket.SHUT_RDWR)      # a server that dies must be seen by the client
            except OSError:
                pass

    listener = socket.socket()
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 262144)
    listener.bind(("127.0.0.1", lt.PORT + 100))
    listener.listen()

    def accept():
        while True:
            client = listener.accept()[0]
            server = socket.create_connection(("127.0.0.1", lt.PORT))
            for end in (client, server):
                end.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            threading.Thread(target=pump, args=(client, server, mbit * 1e6 / 8), daemon=True).start()
            threading.Thread(target=pump, args=(server, client, 0), daemon=True).start()

    threading.Thread(target=accept, daemon=True).start()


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
            "--rpc", f"127.0.0.1:{lt.PORT + 100}", "--override-tensor", OVERRIDE, "--verbosity", "4"])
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
                 f"load {seconds and round(seconds, 1)} s ({WEIGHTS / seconds if seconds else 0:.2f} MiB/s), then {flush:.1f} s until the cache was on the disk; "
                 f"unwritten cache at most {max(dirty) / lt.MIB:.1f} MiB; VmHWM {peak:.1f} MiB; ended: {ended}"
                 + (f"; last kill: {lt.last_oom()}" if ended else ""))
        lt.sh("rm", "-r", str(folder))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    for name in ("--bin", "--model", "--work", "--card"):
        parser.add_argument(name, type=pathlib.Path, required=True)
    parser.add_argument("--net", type=float, default=0)
    args = parser.parse_args()
    relay(args.net)
    args.bin, args.model, args.work, args.card = (p.resolve() for p in (args.bin, args.model, args.work, args.card))
    began = time.monotonic()
    lt.sh("dd", "if=/dev/zero", f"of={args.card}/speed", "bs=1M", "count=100", "conv=fsync")
    rate = 100 / (time.monotonic() - began)
    print(f"the slow disk writes {rate:.1f} MiB/s", flush=True)
    if rate > 13:
        raise SystemExit("the disk is not slow, the test would show nothing")
    lt.sh("rm", f"{args.card}/speed")
    load(args, f"net-{args.net:g}", (), 2)
    raise SystemExit(not all(passed for _, passed in lt.results))


if __name__ == "__main__":
    main()

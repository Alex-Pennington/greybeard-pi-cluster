#!/usr/bin/env python3
"""Loopback test of the patched coordinator: 72 stock ggml-rpc-servers against llama-server-moe.

For a GitHub-hosted runner, as root (memory limits through systemd-run, reading the servers' memory). Not for a host
with other work. Standard library only.
Usage: loopback_test.py --bin DIR --model MODEL.gguf --work DIR
"""
import argparse
import collections
import json
import mmap
import pathlib
import random
import re
import shutil
import struct
import subprocess
import time
import urllib.error
import urllib.request

MIB = 1024 * 1024
BLOCKS, SERVERS, PORT, HTTP = 48, 72, 21000, 20999     # ports below the kernel's ephemeral range
WEIGHTS_MIB, SLACK_MIB, LIMIT_MIB = 48, 40, 48 + 72    # the real board: 440 MiB of weights under 512, so 72 to spare
REQUESTS, WARMUP = 450, 50                            # the endurance run, and the requests before its first reading
results = []


def check(name, passed, detail):
    results.append((name, bool(passed)))
    print(f"{'PASS' if passed else 'FAIL'}  {name}: {detail}", flush=True)


def sh(*command):
    return subprocess.run(command, check=True, capture_output=True, text=True).stdout


def placement(blocks=BLOCKS):
    """Server number of each expert tensor. Per pair of blocks: gate and up of each, then the two downs."""
    where = {}
    for i in range(blocks):
        base = i // 2 * 3
        where[f"blk.{i}.ffn_gate_exps.weight"] = where[f"blk.{i}.ffn_up_exps.weight"] = base + i % 2
        where[f"blk.{i}.ffn_down_exps.weight"] = base + 2
    return where


def overrides(blocks):
    parts = []
    for i in range(blocks):
        base = i // 2 * 3
        parts.append(rf"blk\.{i}\.ffn_(gate|up)_exps\.weight=RPC0[127.0.0.1:{PORT + base + i % 2}]")
        parts.append(rf"blk\.{i}\.ffn_down_exps\.weight=RPC0[127.0.0.1:{PORT + base + 2}]")
    return ",".join(parts)


def gguf_tensors(path):
    """name -> (absolute offset, bytes) of the F16 tensors of a file from make_test_model.py."""
    sizes = {0: 1, 1: 1, 7: 1, 2: 2, 3: 2, 4: 4, 5: 4, 6: 4, 10: 8, 11: 8, 12: 8}
    with open(path, "rb") as f:
        def u(fmt):
            return struct.unpack("<" + fmt, f.read(struct.calcsize("<" + fmt)))
        def text():
            return f.read(u("Q")[0]).decode()
        def skip(kind):
            if kind == 8:
                text()
            elif kind == 9:
                inner, count = u("IQ")
                for _ in range(count):
                    skip(inner)
            else:
                f.seek(sizes[kind], 1)
        assert f.read(4) == b"GGUF"
        _, n_tensors, n_pairs = u("IQQ")
        for _ in range(n_pairs):
            text()
            skip(u("I")[0])
        found = {}
        for _ in range(n_tensors):
            name = text()
            shape = u(f"{u('I')[0]}Q")
            kind, offset = u("IQ")
            count = 1
            for n in shape:
                count *= n
            if kind == 1:
                found[name] = (offset, count * 2)
        start = -(-f.tell() // 32) * 32
    return {name: (start + offset, size) for name, (offset, size) in found.items()}


class Servers:
    """Stock RPC servers, each in its own unit with a hard memory limit and its own cache folder."""

    def __init__(self, args, cache, count=SERVERS, limits=None, extra=()):
        self.units = []
        for i in range(count):
            folder = args.work / cache / f"s{i:02d}"
            folder.mkdir(parents=True, exist_ok=True)
            limit = (limits or {}).get(i, LIMIT_MIB)
            unit = f"llama-rpc-test-{i:02d}"
            subprocess.run(["systemctl", "reset-failed", unit], capture_output=True)
            sh("systemd-run", f"--unit={unit}", "-p", f"MemoryMax={limit}M", "-p", "MemorySwapMax=0", *extra,
               "-p", f"StandardOutput=append:{folder}/log", "-p", f"StandardError=append:{folder}/log",
               f"--setenv=LLAMA_CACHE={folder}", str(args.bin / "ggml-rpc-server"),
               "--host", "127.0.0.1", "--port", str(PORT + i), "--threads", "1", "--cache")
            self.units.append(unit)
        time.sleep(2)
        self.pids = [int(sh("systemctl", "show", "-p", "MainPID", "--value", u)) for u in self.units]
        held = {pathlib.Path(f"/sys/fs/cgroup/system.slice/{u}.service/memory.max").read_text().strip() for u in self.units}
        self.limits_held = limits is not None or held == {str(LIMIT_MIB * MIB)}

    def peak_mib(self):
        peaks = []
        for pid in self.pids:
            path = pathlib.Path(f"/proc/{pid}/status")
            found = re.search(r"VmHWM:\s+(\d+)", path.read_text()) if path.exists() else None
            peaks.append(int(found[1]) / 1024 if found else float("inf"))    # a server that ended has failed
        return peaks

    def rss_mib(self):
        return [int(re.search(r"VmRSS:\s+(\d+)", pathlib.Path(f"/proc/{pid}/status").read_text())[1]) / 1024 for pid in self.pids]

    def ended(self):
        """How each server that is no longer running ended, from systemd."""
        ends = {}
        for unit in self.units:
            shown = sh("systemctl", "show", "-p", "ActiveState,Result,ExecMainCode,ExecMainStatus,MemoryPeak", unit)
            if "ActiveState=active" not in shown:
                ends[unit] = " ".join(shown.split())
        return ends

    def oom_kills(self):
        total = 0
        for unit in self.units:
            path = pathlib.Path(f"/sys/fs/cgroup/system.slice/{unit}.service/memory.events")
            total += int(re.search(r"oom_kill (\d+)", path.read_text())[1]) if path.exists() else 1
        return total

    def stop(self):
        subprocess.run(["systemctl", "stop", *self.units], check=False, capture_output=True)


def drop_cache(args, cache):
    for folder in (args.work / cache).glob("s*/rpc"):
        shutil.rmtree(folder)


def last_oom():
    """What the kernel counted at the last kill under a memory limit."""
    text = sh("dmesg")
    found = re.findall(r"\] ((?:anon|file|file_dirty|file_writeback|kernel) \d+)", text[text.rfind("Memory cgroup stats for"):])
    return ", ".join(f"{k} {int(v) / MIB:.1f} MiB" for k, v in (x.split() for x in found))


def cache_files(args, cache):
    return {str(p): p.stat().st_mtime_ns for p in (args.work / cache).glob("s*/rpc/*")}


class Coordinator:
    def __init__(self, args, binary, log, count=0, blocks=BLOCKS, extra=(), env=()):
        command = [str(args.bin / binary), "--model", str(args.model)]
        if count:
            command += ["--rpc", ",".join(f"127.0.0.1:{PORT + i}" for i in range(count)),
                        "--override-tensor", overrides(blocks)]
        command += ["--n-gpu-layers", "0", "--load-mode", "mmap", "--no-repack", "--no-op-offload", "--fit", "off",
                    "--ctx-size", "2048", "--batch-size", "64", "--ubatch-size", "64", "--parallel", "1",
                    "--threads", "3", "--host", "127.0.0.1", "--port", str(HTTP), *extra]
        self.log = args.work / log
        self.started = time.monotonic()
        self.process = subprocess.Popen(command, stdout=self.log.open("wb"), stderr=subprocess.STDOUT,
                                        env={"PATH": "/usr/bin:/bin", "HOME": str(args.work), **dict(env)})

    def ready(self, timeout=900):
        """Seconds until the model is loaded, or None if the process ended first."""
        while time.monotonic() - self.started < timeout:
            if self.process.poll() is not None:
                return None
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{HTTP}/health", timeout=5) as reply:
                    if reply.status == 200:
                        return time.monotonic() - self.started
            except (urllib.error.URLError, OSError):
                pass
            time.sleep(0.25)
        raise TimeoutError(self.log)

    def complete(self, prompt, tokens, probs=10):
        body = {"prompt": prompt, "n_predict": tokens, "temperature": 0, "n_probs": probs, "cache_prompt": False,
                "ignore_eos": True, "return_tokens": True}
        request = urllib.request.Request(f"http://127.0.0.1:{HTTP}/completion", json.dumps(body).encode(),
                                         {"Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=900) as reply:
            return json.load(reply)

    def text(self):
        return self.log.read_text(errors="replace")

    def stop(self):
        if self.process.poll() is None:
            self.process.terminate()
        return self.process.wait(timeout=120)


def essence(reply):
    """What must be identical: the tokens, and every reported log probability to the last bit."""
    return [(p["id"], p["logprob"], [(t["id"], t["logprob"]) for t in p["top_logprobs"]])
            for p in reply["completion_probabilities"]]


def compare(name, reference, reply):
    want, got = essence(reference), essence(reply)
    first = next((i for i, (a, b) in enumerate(zip(want, got)) if a != b), None)
    same = want == got and reference["tokens"] == reply["tokens"] and len(got) >= 32
    # the server reports no logprobs for a token that ends inside a UTF-8 character
    check(name, same, f"{len(reply['tokens'])} tokens, {len(set(reply['tokens']))} distinct, prompt {reply['tokens_evaluated']} tokens; "
          f"logprobs for {len(got)} of them, {sum(len(p[2]) for p in got)} values" + ("" if first is None else f"; FIRST DIFFERENCE at token {first}: {want[first]} {got[first]}"))


def verify_memory(name, args, servers):
    """Find every expert tensor in its server's memory and compare each byte with the model file."""
    tensors, by_server = gguf_tensors(args.model), collections.defaultdict(list)
    for tensor, server in placement().items():
        by_server[server].append(tensor)
    good, bad = 0, []
    with open(args.model, "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as model:
        for server, names in sorted(by_server.items()):
            pid = servers.pids[server]
            blobs = []
            with open(f"/proc/{pid}/mem", "rb", buffering=0) as mem:
                for line in pathlib.Path(f"/proc/{pid}/maps").read_text().splitlines():
                    low, high = (int(x, 16) for x in line.split()[0].split("-"))
                    if "rw" in line.split()[1] and high - low >= 24 * MIB:
                        mem.seek(low)
                        blob = bytearray()
                        while len(blob) < high - low:
                            part = mem.read(high - low - len(blob))
                            if not part:
                                break
                            blob += part
                        blobs.append(blob)
            for tensor in names:
                offset, size = tensors[tensor]
                want = model[offset:offset + size]
                if any(blob.find(want) >= 0 for blob in blobs):
                    good += 1
                else:
                    bad.append(tensor)
    check(name, not bad and good == 3 * BLOCKS, f"{good} of {3 * BLOCKS} expert tensors byte-identical in the servers' memory"
          + (f", wrong or missing: {bad[:6]}" if bad else ""))


def check_memory(name, servers):
    peaks = servers.peak_mib()
    check(name, max(peaks) <= WEIGHTS_MIB + SLACK_MIB and servers.oom_kills() == 0 and servers.limits_held,
          f"VmHWM {min(peaks):.1f} to {max(peaks):.1f} MiB for {WEIGHTS_MIB} MiB of weights (at most {WEIGHTS_MIB + SLACK_MIB}); "
          f"MemoryMax {LIMIT_MIB} MiB held by the kernel: {servers.limits_held}; oom kills {servers.oom_kills()}; ended: {servers.ended()}")


def loopback_bytes():
    line = next(x for x in pathlib.Path("/proc/net/dev").read_text().splitlines() if x.strip().startswith("lo:"))
    return int(line.split(":")[1].split()[0])


def per_token_bytes(coordinator, prompt):
    counts = []
    for tokens in (8, 40):
        before = loopback_bytes()
        coordinator.complete(prompt[:4], tokens, probs=0)
        counts.append(loopback_bytes() - before)
    return (counts[1] - counts[0]) / 32


def commands(text):
    return collections.Counter(re.findall(r"\[work\] (\w+) \(in:", text))


def profile(coordinator, prompt, count):
    """Commands per token as the difference between two generations, and the last one-token graph."""
    seen = []
    for tokens in (8, 40):
        start = coordinator.log.stat().st_size
        coordinator.complete(prompt[:4], tokens, probs=0)
        time.sleep(1)
        with coordinator.log.open("rb") as f:
            f.seek(start)
            seen.append(commands(f.read().decode(errors="replace")))
    per_token = {k: (seen[1][k] - seen[0][k]) / 32 for k in sorted(seen[1])}
    text = coordinator.text()
    graph = text[text.rfind("## SPLIT #0:"):]
    print(f"\n--- profile with {count} servers ---")
    print("commands per token:", json.dumps(per_token))
    print("commands of the 8 token request:", dict(seen[0]))
    print("commands of the whole run:", dict(commands(text)))
    print("reserve:", re.findall(r"reserve took [^\n]+", text))
    print("graphs reused:", re.findall(r"graphs reused = *\d+", text)[-1:])
    splits = re.findall(r"## SPLIT #(\d+): (\S+) # (\d+) inputs", graph)
    print("splits of the last graph:", len(splits), "on RPC servers:", sum("RPC" in s[1] for s in splits))
    print(f"SUPPORTS_OP_BATCH per server: {commands(text)['SUPPORTS_OP_BATCH'] / count:.2f}, "
          f"SUPPORTS_OP per server: {commands(text)['SUPPORTS_OP'] / count:.2f}")
    return graph


def show_block(graph, block):
    """Print the splits that hold this block's experts, with the inputs each one receives."""
    print(f"\n--- splits of block {block} on RPC servers ---")
    for part in graph.split("## SPLIT #")[1:]:
        lines = part.splitlines()
        if "RPC" not in lines[0].split("#")[0] or not re.search(rf"ffn_moe_(up|down)-{block} ", part):
            continue
        print("SPLIT #" + lines[0])
        for line in lines[1:]:
            node = re.search(r"node #\s*\d+ \(\s*(\S+)\):\s+(\S+) \(\s*(\S+)\)", line)
            if node:
                print(f"    {node[1]:<12} {node[2]:<28} {node[3]}")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    for name in ("--bin", "--model", "--work"):
        parser.add_argument(name, type=pathlib.Path, required=True)
    args = parser.parse_args()
    args.bin, args.model, args.work = args.bin.resolve(), args.model.resolve(), args.work.resolve()
    args.work.mkdir(parents=True, exist_ok=True)
    prompt = [random.Random(1).randrange(256) for _ in range(100)]
    pieces = 3 * BLOCKS * 2

    # the reference: the stock binary, no RPC
    local = Coordinator(args, "llama-server", "local.log")
    print(f"local load {local.ready():.1f} s", flush=True)
    reference = local.complete(prompt, 48)
    print("reference tokens:", reference["tokens"])
    lengths = random.Random(2)
    asked = [[lengths.randrange(256) for _ in range(lengths.randint(1, 200))] for _ in range(REQUESTS)]
    answers = [local.complete(tokens, 4) for tokens in asked]
    local.stop()

    # (d) the stock binary cannot use more than 15 servers
    for count in (16, SERVERS):
        servers = Servers(args, "cache-stock", count)
        stock = Coordinator(args, "llama-server", f"stock-{count}.log", count, blocks=count // 3 * 2)
        ready, code = stock.ready(), stock.stop()
        text = stock.text()
        check(f"d: the stock llama-server aborts with {count} servers", ready is None and code != 0 and "GGML_SCHED_MAX_BACKENDS" in text,
              f"exit {code}, " + (re.findall(r"GGML_ASSERT[^\n]+", text) or ["no assertion in the log"])[0])
        running = [x for x in servers.peak_mib() if x != float("inf")]
        print(f"      whole-tensor uploads: {len(running)} of {count} servers still running, VmHWM up to {max(running, default=0):.1f} MiB; "
              f"last kill: {last_oom()}")
        servers.stop()
    drop_cache(args, "cache-stock")

    # cold
    servers = Servers(args, "cache")
    cold = Coordinator(args, "llama-server-moe", "cold.log", SERVERS, extra=["--verbosity", "4"])
    seconds = cold.ready()
    check("the patched llama-server loads on 72 servers", seconds is not None, f"{seconds and round(seconds, 1)} s cold")
    if seconds is None:
        print(cold.text()[-6000:], servers.ended())
        raise SystemExit(1)
    print("     ", re.findall(r"upload_mapped_data: [^\n]+", cold.text()))
    compare("a: cold, identical to the local run", reference, cold.complete(prompt, 48))
    verify_memory("a: cold, weights", args, servers)
    print(f"bytes on loopback per token, both directions, with TCP headers: {per_token_bytes(cold, prompt):.0f}")
    check_memory("c: cold, server memory", servers)
    files = cache_files(args, "cache")
    check("b: every piece was cached", len(files) == pieces, f"{len(files)} cache files of {pieces} pieces")
    cold.stop()
    servers.stop()

    # warm, with the debug output that the counts come from
    servers = Servers(args, "cache")
    debug = {"GGML_SCHED_DEBUG": "2", "GGML_RPC_DEBUG": "2"}.items()
    warm = Coordinator(args, "llama-server-moe", "warm.log", SERVERS, extra=["--verbosity", "5"], env=debug)
    print(f"\nwarm load {warm.ready():.1f} s, with debug output")
    compare("b: warm, identical to the local run", reference, warm.complete(prompt, 48))
    verify_memory("b: warm, weights", args, servers)
    text = warm.text()
    hits, misses = text.count("cache: hit"), text.count("cache: miss")
    check("b: warm, every weight piece is a cache hit", hits == pieces and misses == 0 and cache_files(args, "cache") == files,
          f"{hits} hits, {misses} misses, cache files unchanged: {cache_files(args, 'cache') == files}")
    show_block(profile(warm, prompt, SERVERS), 1)
    graphs = [float(n) * (1024 if unit == "MiB" else 1) for n, unit in re.findall(r"serialized graph: ([\d.]+) (KiB|MiB)", warm.text())]
    check("graph messages do not grow with block depth", graphs and max(graphs) < 16,
          f"{len(graphs)} graphs, sizes in KiB: {dict(collections.Counter(graphs))}")
    check_memory("c: warm, server memory", servers)
    print("compute buffers:", collections.Counter(re.findall(r"RPC\S+ compute buffer size = +([\d.]+ MiB)", text)))
    warm.stop()
    servers.stop()

    # endurance: every request brings new graphs, and the servers keep them until both sides clear their cache at 1024
    servers = Servers(args, "cache")
    long = Coordinator(args, "llama-server-moe", "long.log", SERVERS, extra=["--verbosity", "5"], env={"GGML_RPC_DEBUG": "1"}.items())
    long.ready()
    wrong, readings = [], []
    for i, (tokens, answer) in enumerate(zip(asked, answers), 1):
        reply = long.complete(tokens, 4)
        if reply["tokens"] != answer["tokens"] or essence(reply) != essence(answer):
            wrong.append(i)
        if i % WARMUP == 0:
            readings.append(servers.rss_mib())
            print(f"      after {i} requests: server VmRSS {min(readings[-1]):.1f} to {max(readings[-1]):.1f} MiB", flush=True)
    text = long.text()
    clears, sent = text.count("clearing graph cache"), text.count("reuse: no")
    check("endurance: every answer identical to the local run", not wrong,
          f"{REQUESTS} requests of 1 to 200 prompt tokens, {len(wrong)} differ {wrong[:5]}")
    check("endurance: the graph caches were cleared and stayed in step", clears >= SERVERS and not wrong,
          f"{clears} clears, {sent / 96 / REQUESTS:.2f} new graphs per server and request")
    growth = max((b - a) / (REQUESTS - WARMUP) for a, b in zip(readings[0], readings[-1]))
    check("endurance: 500 requests fit in 40 MiB", growth * 500 <= 40 and not servers.ended(),
          f"largest growth of a server {growth * 1024:.2f} KiB per request, {growth * 500:.1f} MiB for 500; "
          f"MemoryMax {LIMIT_MIB} MiB held: {servers.limits_held}; ended: {servers.ended()}")
    check_memory("endurance: server memory", servers)
    long.stop()
    servers.stop()

    # fewer servers, for the growth of the round trips
    servers = Servers(args, "cache", 15)
    few = Coordinator(args, "llama-server-moe", "few.log", 15, blocks=10, extra=["--verbosity", "5"], env=debug)
    few.ready()
    profile(few, prompt, 15)
    few.stop()
    servers.stop()

    # one upload at a time must give the same model
    servers = Servers(args, "cache")
    single = Coordinator(args, "llama-server-moe", "single.log", SERVERS, extra=["--verbosity", "4"], env={"LLAMA_RPC_UPLOADS": "1"}.items())
    single.ready()
    check("LLAMA_RPC_UPLOADS=1 takes the original path", "upload_mapped_data" not in single.text(), "no parallel upload in the log")
    compare("one upload at a time, identical to the local run", reference, single.complete(prompt, 48))
    single.stop()
    servers.stop()

    # a slow card: cache files leave memory only as fast as they are written. 8 MiB less room than above, for the larger
    # work buffers of the real model. A measurement, and a failure if any server is killed
    slow = 48 + 64
    servers = Servers(args, "cache-slow", limits=dict.fromkeys(range(SERVERS), slow),
                      extra=("-p", f"IOWriteBandwidthMax={args.work} 10M"))
    card = Coordinator(args, "llama-server-moe", "slow.log", SERVERS, extra=["--verbosity", "4"])
    seconds = card.ready()
    ended = servers.ended()
    check("cold load with cache writes at 10 MB/s", seconds is not None and not ended,
          f"{seconds and round(seconds, 1)} s, MemoryMax {slow} MiB, {len(ended)} servers killed"
          + (f", last kill: {last_oom()}" if ended else f", VmHWM up to {max(servers.peak_mib()):.1f} MiB"))
    print("     ", re.findall(r"upload_mapped_data: [^\n]+", card.text()))
    if seconds is not None:
        compare("slow card, identical to the local run", reference, card.complete(prompt, 48))
    card.stop()
    servers.stop()
    drop_cache(args, "cache-slow")

    # a server that dies during the upload must fail the load
    servers = Servers(args, "cache-oom", limits={40: 30})
    broken = Coordinator(args, "llama-server-moe", "broken.log", SERVERS)
    ready, code = broken.ready(), broken.stop()
    check("a server killed during the upload fails the load", ready is None and code != 0, f"exit {code}; ended: {servers.ended()}")
    servers.stop()
    drop_cache(args, "cache-oom")

    # an error inside an upload thread must fail the load: one infinity in one expert tensor. Last: it edits the model
    with open(args.model, "r+b") as f:
        f.seek(gguf_tensors(args.model)["blk.30.ffn_up_exps.weight"][0] + 20 * MIB)
        f.write(b"\x00\x7c")
    servers = Servers(args, "cache")
    invalid = Coordinator(args, "llama-server-moe", "invalid.log", SERVERS, extra=["--check-tensors"])
    ready, code = invalid.ready(), invalid.stop()
    check("an error in an upload thread fails the load", ready is None and code != 0 and "has invalid data" in invalid.text(),
          f"exit {code}, " + (re.findall(r"[^\n]*has invalid data[^\n]*", invalid.text()) or ["no message"])[-1].strip())
    servers.stop()

    failed = [name for name, passed in results if not passed]
    print(f"\n{len(results) - len(failed)} of {len(results)} checks passed" + (f"; failed: {failed}" if failed else ""))
    raise SystemExit(bool(failed))


if __name__ == "__main__":
    main()

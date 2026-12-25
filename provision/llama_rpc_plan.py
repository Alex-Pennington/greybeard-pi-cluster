"""Size a GGUF model against the llama.cpp RPC window and build the coordinator's arguments.

Pure arithmetic, standard library only, no network. Three uses:

    python3 -I llama_rpc_plan.py summarize MODEL.gguf > summary.json     # on the host that holds the model
    ./fleet llama-rpc plan --summary summary.json                         # on the controller
    python3 -I llama_rpc_plan.py experts SUMMARY.json MODEL_PATH --extra ADDRESS:PORT:MIB ...    # no boards

llama.cpp at the pinned commit places whole layers. With `-ngl K` it offloads the last K-1 blocks and the
output layer, in order, and item k of those K goes to the first device whose cumulative share of
`--tensor-split` exceeds k/K (src/llama-model.cpp, load_tensors). So a split of whole item counts is exact.
The key/value cache of an offloaded block lives on that block's device, and so does its work buffer.

A mixture-of-experts model has a second plan (`plan --experts`) for a patched coordinator that accepts more
servers: only the blk.N.ffn_{gate,up,down}_exps weights leave the coordinator, placed by exact name with
--override-tensor. The caches stay on the coordinator.
"""
import argparse
import ipaddress
import json
import math
import os
from pathlib import Path
import re
import shlex
import struct

MAX_RPC_DEVICES = 15        # GGML_SCHED_MAX_BACKENDS is 16 and the coordinator's CPU takes the last place.
MEMORY_MAX_MIB = 512        # llama_rpc_control.MEMORY_MAX
FILL = 0.70                 # Share of a worker's limit given to weights and cache; the rest is work buffers.
BATCHES = (64, 128)
SHARE_MIB = 448             # Expert plan: the weights a board may hold of its 512 MiB.
MAX_SERVERS = 95            # What the patched coordinator accepts.
EXPERTS = ("gate", "up", "down")
# GGUF tensor type: (bytes, elements) of one block. F32, F16, Q4_0, Q4_1, Q5_0, Q5_1, Q8_0, Q2_K to Q6_K, BF16.
TYPE_BYTES = {0: (4, 1), 1: (2, 1), 2: (18, 32), 3: (20, 32), 6: (22, 32), 7: (24, 32), 8: (34, 32),
              10: (84, 256), 11: (110, 256), 12: (144, 256), 13: (176, 256), 14: (210, 256), 30: (2, 1)}
SCALARS = {0: "<B", 1: "<b", 2: "<H", 3: "<h", 4: "<I", 5: "<i", 6: "<f", 7: "<?", 10: "<Q", 11: "<q", 12: "<d"}
# The output matrix stays on the coordinator: on a model with a large vocabulary it alone would fill a board.
KEEP_LOCAL = (r"output\.weight=CPU", r"token_embd\.weight=CPU")


class Unfit(ValueError):
    """The model or the request does not fit the window."""


def _scalar(fp, kind):
    fmt = SCALARS[kind]
    return struct.unpack(fmt, fp.read(struct.calcsize(fmt)))[0]


def _string(fp):
    length = _scalar(fp, 10)
    if length > 1 << 24:
        raise Unfit("not a GGUF file this reader accepts")
    return fp.read(length).decode("utf-8", "replace")


def _value(fp, kind):
    if kind == 8:
        return _string(fp)
    if kind == 9:
        inner, count = _scalar(fp, 4), _scalar(fp, 10)
        if inner in SCALARS and inner != 7:             # A long numeric array: skip it unread.
            fp.seek(count * struct.calcsize(SCALARS[inner]), os.SEEK_CUR)
            return None
        for _ in range(count):
            _value(fp, inner)
        return None
    if kind not in SCALARS:
        raise Unfit("unknown GGUF value type")
    return _scalar(fp, kind)


def _tensor(fp):
    """One tensor's name, offset and exact size from its dimensions and type, or None for an unknown type."""
    name = _string(fp)
    count = _scalar(fp, 4)
    if count > 4:
        raise Unfit("not a GGUF file this reader accepts")
    dims = [_scalar(fp, 10) for _ in range(count)]
    kind, offset = _scalar(fp, 4), _scalar(fp, 10)
    size, block = TYPE_BYTES.get(kind, (None, 1))
    exact = math.prod(dims) // block * size if size and dims and not dims[0] % block else None
    return offset, name, exact


def summarize(path):
    """The sizes a plan needs, from the header of one GGUF file: nothing of the weights is read."""
    path = Path(path)
    size = path.stat().st_size
    with path.open("rb") as fp:
        if fp.read(4) != b"GGUF" or _scalar(fp, 4) not in (2, 3):
            raise Unfit("not a GGUF version 2 or 3 file")
        tensors, pairs = _scalar(fp, 10), _scalar(fp, 10)
        if tensors > 1 << 20 or pairs > 1 << 20:
            raise Unfit("not a GGUF file this reader accepts")
        meta = {}
        for _ in range(pairs):
            key = _string(fp)
            meta[key] = _value(fp, _scalar(fp, 4))
        infos, exact = [], {}
        for _ in range(tensors):
            offset, name, exact[name] = _tensor(fp)
            infos.append((offset, name))
        align = meta.get("general.alignment") or 32
        start = -(-fp.tell() // align) * align
    if (meta.get("split.count") or 1) > 1:
        raise Unfit("a split GGUF: merge it into one file first (llama-gguf-split --merge)")
    arch = meta.get("general.architecture")
    layers, embd = meta.get("%s.block_count" % arch), meta.get("%s.embedding_length" % arch)
    heads = meta.get("%s.attention.head_count" % arch)
    if not all(isinstance(v, int) and v > 0 for v in (layers, embd, heads)):
        raise Unfit("the file does not state its block count, width and head count")
    kv_heads = meta.get("%s.attention.head_count_kv" % arch) or heads
    infos.sort()
    ends = [offset for offset, _ in infos[1:]] + [size - start]
    blocks, output, tied, rest, embedding = [0] * layers, 0, True, 0, 0
    for (offset, name), end in zip(infos, ends):
        nbytes = end - offset
        block = re.match(r"blk\.(\d+)\.", name)
        if block and int(block[1]) < layers:
            blocks[int(block[1])] += nbytes
        elif name == "output.weight":
            output, tied = nbytes, False
        else:
            rest += nbytes
            if name == "token_embd.weight":
                embedding = nbytes
    # Expert weights are placed one by one, so their sizes are exact: a gap to the next offset holds padding.
    experts = [[exact.get("blk.%d.ffn_%s_exps.weight" % (i, part)) for part in EXPERTS] for i in range(layers)]
    if not any(map(any, experts)):
        experts = []
    # A model without output.weight reuses the token embedding, which is already counted in the rest.
    return dict(name=str(meta.get("general.name") or path.name)[:80], file_bytes=size, layers=layers,
                block_bytes=blocks, output_bytes=output, tied_output=tied, embedding_bytes=embedding,
                other_bytes=rest, expert_bytes=experts,     # [gate, up, down] of each block, or empty.
                kv_bytes_per_token=4 * embd * kv_heads // heads)    # K and V, 16-bit floats, one block


def _sizes(context, batch):
    if batch not in BATCHES:
        raise Unfit("the prompt batch is 64 or 128")
    if not 256 <= context <= 8192:
        raise Unfit("the context is 256 to 8192 tokens")


def plan(summary, endpoints, context=2048, batch=64, model="MODEL.gguf", fill=FILL):
    """Place as many trailing blocks as fit on the workers, a whole number on each, and return the
    coordinator's command line with what stays on the coordinator."""
    _sizes(context, batch)
    if not 1 <= len(endpoints) <= MAX_RPC_DEVICES:
        raise Unfit("llama.cpp at the pinned commit takes 1 to %d RPC servers" % MAX_RPC_DEVICES)
    budget = int(MEMORY_MAX_MIB * 2**20 * fill)
    cache = summary["kv_bytes_per_token"] * context
    costs = [size + cache for size in summary["block_bytes"]]
    if max(costs) > budget:
        raise Unfit("one block with its cache needs %d MiB and a worker's share is %d MiB"
                    % (-(-max(costs) // 2**20), budget // 2**20))
    counts, used = [0] * len(endpoints), [0] * len(endpoints)
    worker = len(endpoints) - 1
    counts[worker] = 1                      # The output layer: its matrix is kept on the coordinator.
    for cost in reversed(costs):            # From the last block back, filling the last worker first.
        while worker >= 0 and used[worker] + cost > budget:
            worker -= 1
        if worker < 0:
            break
        counts[worker] += 1
        used[worker] += cost
    first = next(i for i, count in enumerate(counts) if count)      # Workers before it got nothing.
    counts, used, endpoints = counts[first:], used[first:], list(endpoints)[first:]
    offloaded = sum(counts) - 1
    kept = summary["layers"] - offloaded
    local = sum(summary["block_bytes"][:kept]) + kept * cache + summary["other_bytes"] + summary["output_bytes"]
    argv = ["llama-server", "--model", model, "--rpc", ",".join(endpoints),
            "--n-gpu-layers", str(sum(counts)), "--tensor-split", ",".join(map(str, counts)),
            "--ctx-size", str(context), "--batch-size", str(batch), "--ubatch-size", str(batch),
            "--parallel", "1", "--host", "127.0.0.1"]
    argv += ["--override-tensor", ",".join(KEEP_LOCAL)]     # Given twice, llama.cpp keeps only the last.
    return dict(argv=argv, workers=len(counts), blocks_on_workers=offloaded, blocks_on_coordinator=kept,
                per_worker_items=counts, per_worker_mib=[-(-u // 2**20) for u in used],
                worker_share_mib=budget // 2**20, coordinator_mib=-(-local // 2**20),
                all_blocks_offloaded=kept == 0)


def extra_server(text):
    """ADDRESS:PORT:MIB of a server that is not a board: (endpoint, bytes it may hold)."""
    found = re.fullmatch(r"([0-9.]+):([0-9]{1,5}):([0-9]{1,7})", text)
    try:
        address = ipaddress.IPv4Address(found[1])
    except (TypeError, ValueError):
        raise Unfit("an extra server is ADDRESS:PORT:MIB") from None
    if not address.is_private or address.is_loopback or not 0 < int(found[2]) < 65536 or not int(found[3]):
        raise Unfit("an extra server has a private LAN address, a port and a size in MiB")
    return "%s:%d" % (address, int(found[2])), int(found[3]) * 2**20


def expert_items(sizes):
    """The mode and what each board takes, in board order. Board k's item never depends on how many boards
    there are, so a window that grows keeps every earlier board's tensors and its cached files.

    pairs: three boards for two blocks: gate and up of i, gate and up of i+1, both downs.
    single: one tensor a board, gate, up, down of block 0, then of block 1. Chosen once for the model, from
    its largest tensors."""
    share = SHARE_MIB * 2**20
    gate, up, down = (max(block[part] for block in sizes) for part in range(3))
    if max(gate, up, down) > share:
        raise Unfit("an expert tensor needs %d MiB and a board's share is %d MiB"
                    % (-(-max(gate, up, down) // 2**20), SHARE_MIB))
    if gate + up > share or 2 * down > share:
        return "single", [[(i, part)] for i in range(len(sizes)) for part in EXPERTS]
    items = []
    for first in range(0, len(sizes), 2):
        blocks = range(first, min(first + 2, len(sizes)))
        items += [[(i, "gate"), (i, "up")] for i in blocks]
        items.append([(i, "down") for i in blocks])
    return "pairs", items


def patterns(endpoint, tensors):
    """--override-tensor entries, each anchored to exact tensor names, gate and up of one block together."""
    blocks = {}
    for block, part in tensors:
        blocks.setdefault(block, []).append(part)
    out = []
    for block, parts in blocks.items():
        if parts[:2] == ["gate", "up"]:
            parts = ["(gate|up)"] + parts[2:]
        out += [r"^blk\.%d\.ffn_%s_exps\.weight$=RPC0[%s]" % (block, part, endpoint) for part in parts]
    return out


PATCHED_ONLY = ("Safe only with the patched coordinator, llama-server-moe, which sends weights in 11 MiB pieces. "
                "The stock llama-server would make a board's server hold about 660 MiB under its 512 MiB limit.")


def plan_experts(summary, endpoints, context=2048, batch=64, model="MODEL.gguf", extra=()):
    """Expert weights on the boards, then on the extra servers, and the rest on the coordinator.
    endpoints are the boards in window order, or none when there are extra servers; extra is
    (endpoint, bytes) pairs."""
    _sizes(context, batch)
    listed = list(endpoints) + [endpoint for endpoint, _ in extra]
    if not listed or len(listed) > MAX_SERVERS:
        raise Unfit("an expert plan takes 1 to %d RPC servers" % MAX_SERVERS)
    if len(set(listed)) != len(listed):
        raise Unfit("a server is listed twice")
    sizes = summary.get("expert_bytes")
    if not sizes or len(sizes) != summary["layers"] or not all(all(block) for block in sizes):
        raise Unfit("the summary does not size the expert tensors of every block; run summarize again")
    mode, items = expert_items(sizes) if endpoints else ("extras", [])      # A board's share binds only boards.

    def size(tensor):
        return sizes[tensor[0]][EXPERTS.index(tensor[1])]

    boards = list(zip(endpoints, items))
    held = {tensor for _, tensors in boards for tensor in tensors}
    rest = [(i, part) for i in range(len(sizes)) for part in EXPERTS if (i, part) not in held]
    others, room = [(endpoint, []) for endpoint, _ in extra], [most for _, most in extra]
    for tensor in rest:                     # Whole tensors, each to the first extra server with room.
        for index, left in enumerate(room):
            if size(tensor) <= left:
                others[index][1].append(tensor)
                room[index] -= size(tensor)
                break
    servers = boards + [server for server in others if server[1]]
    if not servers:
        raise Unfit("no expert tensor fits an extra server")
    per_board = [sum(map(size, tensors)) for _, tensors in boards]
    per_extra = [sum(map(size, tensors)) for _, tensors in others]
    weights = sum(summary["block_bytes"]) + summary["other_bytes"] + summary["output_bytes"]
    local = weights - sum(per_board) - sum(per_extra)
    cache = summary["kv_bytes_per_token"] * context * summary["layers"]
    tensors_boards = sum(len(tensors) for _, tensors in boards)
    tensors_extra = sum(len(tensors) for _, tensors in others)
    argv = ["llama-server-moe", "--model", model, "--rpc", ",".join(endpoint for endpoint, _ in servers),
            "--n-gpu-layers", "0",
            "--override-tensor", ",".join(p for server in servers for p in patterns(*server)),
            "--load-mode", "mmap", "--no-repack", "--no-op-offload", "--fit", "off",
            "--ctx-size", str(context), "--batch-size", str(batch), "--ubatch-size", str(batch),
            "--parallel", "1", "--host", "127.0.0.1"]
    mib = lambda nbytes: -(-nbytes // 2**20)
    return dict(argv=argv, mode=mode, boards=len(endpoints), boards_used=len(boards),
                board_share_mib=SHARE_MIB, per_board_mib=[mib(n) for n in per_board],
                blocks_on_boards=len({block for block, _ in held}), tensors_on_boards=tensors_boards,
                extra_mib=[mib(n) for n in per_extra], tensors_on_extras=tensors_extra,
                tensors_on_coordinator=3 * len(sizes) - tensors_boards - tensors_extra,
                coordinator_weights_mib=mib(local), coordinator_mib=mib(local + cache))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("summarize").add_argument("gguf", metavar="MODEL.gguf")
    experts = sub.add_parser("experts", help="the expert plan on extra servers alone: no window, no fleet state")
    experts.add_argument("summary", type=Path)
    experts.add_argument("model", help="the model's path on the coordinator")
    experts.add_argument("--extra", action="extend", nargs="+", required=True, metavar="ADDRESS:PORT:MIB")
    experts.add_argument("--context", type=int, default=2048)
    experts.add_argument("--batch", type=int, default=64, choices=BATCHES)
    args = parser.parse_args(argv)
    try:
        if args.action == "summarize":
            print(json.dumps(summarize(args.gguf)))
            return
        result = plan_experts(json.loads(args.summary.read_text()), [], args.context, args.batch, args.model,
                              [extra_server(text) for text in args.extra])
    except (Unfit, OSError, struct.error, KeyError, TypeError, json.JSONDecodeError) as error:
        raise SystemExit("%s: %s" % ("Not summarized" if args.action == "summarize" else "No plan", error)) from None
    print(json.dumps({key: value for key, value in result.items() if key != "argv"}, sort_keys=True))
    print(PATCHED_ONLY)
    print(shlex.join(result["argv"]))


if __name__ == "__main__":
    main()

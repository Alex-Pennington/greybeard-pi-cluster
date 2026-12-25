"""Size a GGUF model against the llama.cpp RPC window and build the coordinator's arguments.

Pure arithmetic, standard library only, no network. Two uses:

    python3 -I llama_rpc_plan.py summarize MODEL.gguf > summary.json     # on the host that holds the model
    ./fleet llama-rpc plan --summary summary.json                         # on the controller

llama.cpp at the pinned commit places whole layers. With `-ngl K` it offloads the last K-1 blocks and the
output layer, in order, and item k of those K goes to the first device whose cumulative share of
`--tensor-split` exceeds k/K (src/llama-model.cpp, load_tensors). So a split of whole item counts is exact.
The key/value cache of an offloaded block lives on that block's device, and so does its work buffer.
"""
import json
import os
from pathlib import Path
import re
import struct
import sys

MAX_RPC_DEVICES = 15        # GGML_SCHED_MAX_BACKENDS is 16 and the coordinator's CPU takes the last place.
MEMORY_MAX_MIB = 512        # llama_rpc_control.MEMORY_MAX
FILL = 0.70                 # Share of a worker's limit given to weights and cache; the rest is work buffers.
BATCHES = (64, 128)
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
        infos = []
        for _ in range(tensors):
            name = _string(fp)
            fp.seek(8 * _scalar(fp, 4) + 4, os.SEEK_CUR)        # dimensions and type
            infos.append((_scalar(fp, 10), name))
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
    # A model without output.weight reuses the token embedding, which is already counted in the rest.
    return dict(name=str(meta.get("general.name") or path.name)[:80], file_bytes=size, layers=layers,
                block_bytes=blocks, output_bytes=output, tied_output=tied, embedding_bytes=embedding,
                other_bytes=rest,
                kv_bytes_per_token=4 * embd * kv_heads // heads)    # K and V, 16-bit floats, one block


def plan(summary, endpoints, context=2048, batch=64, model="MODEL.gguf", fill=FILL):
    """Place as many trailing blocks as fit on the workers, a whole number on each, and return the
    coordinator's command line with what stays on the coordinator."""
    if batch not in BATCHES:
        raise Unfit("the prompt batch is 64 or 128")
    if not 256 <= context <= 8192:
        raise Unfit("the context is 256 to 8192 tokens")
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


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] != "summarize":
        raise SystemExit("Usage: llama_rpc_plan.py summarize MODEL.gguf")
    try:
        print(json.dumps(summarize(sys.argv[2])))
    except (Unfit, OSError, struct.error, KeyError) as error:
        raise SystemExit("Not summarized: %s" % error) from None

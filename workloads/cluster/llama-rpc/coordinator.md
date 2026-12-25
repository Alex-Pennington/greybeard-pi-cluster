# The patched coordinator for a mixture-of-experts window

The coordinator keeps a model's attention, norms, router and output, and up to 72 boards each hold two expert tensors. Only `llama-server` on the x86-64 coordinator is patched. The boards run the pinned, unpatched `ggml-rpc-server`, and the wire protocol is unchanged.

[`coordinator.patch`](coordinator.patch) applies to the commit in [`llama_commit.txt`](llama_commit.txt).

| Change | Why |
|---|---|
| `GGML_SCHED_MAX_BACKENDS` and `llama_max_devices()` are 96, not 16 | The stock binary aborts with more than 15 servers. |
| A cacheable weight goes out in pieces of 11 MiB | The server holds each cached message whole, beside the weights. Two 220 MiB tensors would need about 660 MiB under a 512 MiB limit. |
| Uploads to different servers run in parallel | The stock loader fills one board after another. |
| A graph goes out without the operations of other backends | The stock client sends a board the history of every earlier block, up to 964 KiB for the last one, and the server keeps every graph it receives, up to 1024. |

**Pieces.** The last piece takes the remainder, so it is 11 to 22 MiB. Every piece is over the 10 MiB below which the server caches nothing. A tensor under 22 MiB goes whole, as before. Cache files written by a stock `llama-server` for tensors of 22 MiB or more are not used and stay on the card.

**Parallel uploads.** `LLAMA_RPC_UPLOADS` is the number of servers loaded at a time: 10 by default, which fills a 1 Gb/s link with boards of 100 Mb/s. `1` gives the stock order, one server after another. `--verbosity 4` logs the time and the amount. It applies only with `--load-mode mmap`. Any failed upload ends the load: a lost server aborts the process, and an error in an upload thread is reported as a failed load.

## Options

    llama-server-moe --model MODEL.gguf --rpc ADDRESS:PORT,... --n-gpu-layers 0 \
      --override-tensor 'blk\.0\.ffn_(gate|up)_exps\.weight=RPC0[ADDRESS:PORT],...' \
      --load-mode mmap --no-repack --no-op-offload --fit off \
      --ctx-size 2048 --batch-size 64 --ubatch-size 64 --parallel 1

`--rpc` comes before `--override-tensor`, which knows only servers already named. Every buffer type is `RPC0[...]`, because each server has one device. For blocks `i` and `i+1`, three boards hold gate and up of `i`, gate and up of `i+1`, and down of both.

## Limits

- At most 95 servers.
- **A truncated cache file loads as wrong weights with no error.** The stock server loads whatever a cache file holds and does not check its length. A full card, or a server killed while it writes, can leave one. After either, delete that board's cache before the next load.
- With `--n-gpu-layers 0` llama.cpp reads the whole model file into the page cache before the first upload, even when the file is larger than memory. The upload then reads it again.

- A server's memory rises over the first requests and then stays level: it keeps the graphs it gets until both sides clear their cache at 1024. In the loopback test the highest was 10.7 MiB above its value after 50 requests, and did not change from request 150 to 450.
- Cache files that are not on the card yet count against the server's memory limit. See the slow-disk test below before giving a board less than 64 MiB of room.

## Build and test

[`coordinator_build.sh`](coordinator_build.sh) builds the patched and the stock binaries. The [workflow](../../../.github/workflows/llama-rpc.yml) builds the patched one twice, compares the bytes and keeps it as the artifact `llama-rpc-moe-x86-64`, with a stock x86-64 `ggml-rpc-server` and `SHA256SUMS`. They need AVX2, FMA and F16C.

[`loopback_test.py`](loopback_test.py) then runs 72 stock servers on the hosted runner, each under a memory limit, with a random model of the same shape from [`make_test_model.py`](make_test_model.py). It compares tokens and log probabilities with a local run, cold and warm, and every expert tensor in the servers' memory with the file. It is loopback on x86: it shows correctness and memory, not speed, and not a Pi.

[`card_test.py`](card_test.py) loads one server cold with 432 MiB of weights under a limit of 496 MiB, its cache on a disk held to a card's speed. At 11.8 MiB/s seven of seven loads passed: the kernel slowed the server to the disk's speed and did not kill it.

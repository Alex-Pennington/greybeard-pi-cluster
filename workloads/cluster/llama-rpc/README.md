# llama-rpc: a llama.cpp RPC inference window on Pi boards

## Question and scope

Can a few healthy Pi 4 boards (1 GB, no swap, 100 Mb/s) each serve some layers of a language model to a coordinator over [llama.cpp's RPC backend](https://github.com/ggml-org/llama.cpp/tree/54fa06524ec8853ea2cc82958872346e0e01a293/tools/rpc), without disturbing fleet health or the batch queue?

This is an opt-in maintenance state, started and ended by hand with [`./fleet llama-rpc`](../../../MANAGEMENT.md#llama-rpc). It is **not a queued workload**: there is no `job.yaml` here, on purpose. The [general runner's contract](../../_template/job.yaml) is one offline CPU task of at most an hour that returns a receipt. An RPC server is a long-lived network service on every core with no receipt, so it cannot be registered, queued, soaked or autoqueued. Request by Alex, 2026-12-25.

**Answer (2026-12-25): it works, and it is slower than the coordinator alone.** The [pilot](#pilot) ran clean on 4 and then 13 boards. An 8B model generated 0.78 tokens/s with 13 boards serving 26 of its 32 blocks, and 2.9 tokens/s on the coordinator by itself. The chain pays only for a model the coordinator cannot hold. **An 80B model then ran with [70 boards](#seventy-boards) holding 97 % of its expert weights: 0.79 tokens/s, against 9.0 to 10.8 on one idle x86 host.** Only the figures in the pilot section are Pi figures; the rest is from an x86 machine or emulation and says so.

## What the audit found

The pinned source and a build of it were read and run before anything was written. Several assumptions of the request do not hold.

| Assumed | Found at the pinned commit | Effect |
|---|---|---|
| The server is `rpc-server` and takes a memory limit | The target and binary are `ggml-rpc-server`. Its only options are `-t/--threads`, `-d/--device`, `-H/--host`, `-p/--port` and `-c/--cache` ([help text](#verified-flags)). There is no memory option. Its CPU device reports all physical memory as free. | The limit must come from the cgroup, and the coordinator must be told how many layers each server gets. |
| Each board enforces `MemoryMax=512M` | The boards [have no memory cgroup controller](../../../MANAGEMENT.md#no-swap) ([readiness](../../../READINESS.md)). systemd would accept the property and the kernel would not hold it. | **`start` refuses a board without the controller.** Alex approved enabling it on the pilot boards (2026-12-25): [`./fleet maintain BOARD cgroup-memory-on`](../../../MANAGEMENT.md#llama-rpc), a reboot and a release, one board at a time. It works on 15 of 15 boards. |
| 36 to 42 boards, or 77 to 80, in one chain | `GGML_SCHED_MAX_BACKENDS` is 16 and the coordinator's CPU takes one place. Run here: 15 servers work, a 16th aborts llama.cpp (`GGML_ASSERT(n_backends <= GGML_SCHED_MAX_BACKENDS)`). `--tensor-split` also takes 16 entries at most. | **A window with the stock coordinator is 1 to 15 boards.** The [patched coordinator](coordinator.md) takes up to 95 servers for a mixture-of-experts model. |
| A 32B model at Q4_K_M across the boards | Layers are placed whole. Such a model has about 64 blocks of about 300 MiB, so a board holds one, and 15 boards hold 15. The other 49 blocks, about 15 GB, stay on the coordinator. | Not possible with 15 boards of 512 MiB and a Pi coordinator. What fits is a model whose blocks fit about 5 GiB in all: 7B to 8B at Q4_K_M nearly (30 of 32 blocks of 140 MiB on 15 boards), smaller models fully. A 70B model is further out of reach. |
| The key/value cache stays on the coordinator | The cache of an offloaded block lives on that block's server. Keeping it on the coordinator (`--no-kv-offload`) would move it over the network at every step. | The plan budgets each board's cache with its blocks. |
| Pipeline parallelism is a choice at build time | `-DGGML_RPC=ON` is the only switch. llama.cpp divides a model between RPC servers by layers and has no other mode. | Nothing to choose. |
| `TCP_NODELAY` may need setting | It is set on both ends: `set_no_delay` on the accepted socket and on the connecting one (`ggml/src/ggml-rpc/transport.cpp`, lines 994 to 1054). | Nothing to add. |
| The three network settings lower latency | `net.ipv4.tcp_low_latency` has done nothing since Linux 4.14. `rmem_max` and `wmem_max` only cap a buffer size a program asks for, and llama.cpp never asks (`SO_RCVBUF` and `SO_SNDBUF` do not occur in its RPC code). | They are set at `start` and restored at `stop` as requested. Expect no effect from them. |
| The cache avoids re-sending the model | Only weight tensors over 10 MiB are cached (`HASH_THRESHOLD`). In the loopback run below 68 % of a server's weights were cached. A tiny test model has no such tensor: its cold and warm loads are the same. | Pilot with a model that has tensors over 10 MiB, or the cache test shows nothing. |
| The output layer is on the coordinator | With any offload the output layer goes to the last server. On a model with a large vocabulary that matrix alone is over 400 MiB. | The plan keeps it on the coordinator with `--override-tensor`. Checked in the loopback run. |

The protocol has no authentication and the server prints a warning when bound to anything but loopback. The unit therefore accepts packets from the coordinator's address only (`IPAddressDeny=any`, `IPAddressAllow=`). Proven on a board: another LAN host timed out on the port and reached SSH on the same board. The filter refuses the board itself as well, so `start` reads the kernel's socket table to see the server listening.

## Build

`build.sh` builds the one pinned commit in [`llama_commit.txt`](llama_commit.txt), `54fa06524ec8853ea2cc82958872346e0e01a293` (ggml-org/llama.cpp, 2026-12-25), for ARMv8-A and a Cortex-A72:

    cmake -DCMAKE_BUILD_TYPE=Release \
      -DCMAKE_C_FLAGS="-mtune=cortex-a72 -ffile-prefix-map=..." -DCMAKE_CXX_FLAGS="(the same)" \
      -DGGML_RPC=ON -DGGML_NATIVE=OFF -DGGML_CPU_ARM_ARCH=armv8-a+crc -DGGML_OPENMP=OFF -DGGML_STATIC=ON \
      -DCMAKE_EXE_LINKER_FLAGS="-static -Wl,--build-id=none" \
      -DBUILD_SHARED_LIBS=OFF -DLLAMA_OPENSSL=OFF -DLLAMA_BUILD_TESTS=OFF -DLLAMA_BUILD_EXAMPLES=OFF \
      -DLLAMA_BUILD_SERVER=OFF
    cmake --build ... --target ggml-rpc-server

`GGML_NATIVE=OFF` with `armv8-a+crc` is what a Cortex-A72 has: no dot product, no half-precision arithmetic. `GGML_STATIC=ON` alone left the binary dynamic, so the link flag is explicit. The result is one static file of about 4 MB that needs nothing from the board's image.

The [llama-rpc workflow](../../../.github/workflows/llama-rpc.yml) builds it twice natively on GitHub's `ubuntu-24.04-arm` runner, requires the same bytes and keeps the binary as an artifact. [`rpc_server_sha256.txt`](rpc_server_sha256.txt) pins that build: `16dca84007175885d0f1eb0fa7e5e025fb152004fb537bd862ef362bc2972a47`, from [run 51811475372](https://github.com/Alex-Pennington/greybeard-pi-cluster/actions/runs/51811475372) (gcc 13.3.0, cmake 3.31.6), where the idle server held 3.8 MiB resident. Its artifact is kept 30 days. `start` refuses when the file holds no hash, or when the protected copy on the controller has another one. A cross build with `CROSS=aarch64-linux-gnu-` checks the recipe only: built twice here with gcc 13.2, same bytes both times, and `--help` ran under `qemu-aarch64 -cpu cortex-a72`. A cross build is never what the pin names.

<a id="verified-flags"></a>
## Verified flags

`ggml-rpc-server --help`, the same text from the x86 build and the ARM64 build under emulation:

    options:
      -h, --help                       show this help message and exit
      -t, --threads N                  number of threads for the CPU device (default: 2)
      -d, --device <dev1,dev2,...>     comma-separated list of devices
      -H, --host HOST                  host to bind to (default: 127.0.0.1)
      -p, --port PORT                  port to bind to (default: 50052)
      -c, --cache                      enable local file cache

The cache folder is `$LLAMA_CACHE/rpc`. A board runs:

    ggml-rpc-server --host BOARD_ADDRESS --port 50052 --threads 3 --cache

Three threads leave a core for SSH, the check-in and the kernel, and lower the supply load of four busy cores. Coordinator options used by the plan, each read in `common/arg.cpp`: `--rpc`, `--n-gpu-layers`, `--tensor-split`, `--ctx-size`, `--batch-size`, `--ubatch-size`, `--override-tensor`.

## What runs on a board

`start` runs the server as the transient unit `greybeard-llama-rpc` (`systemd-run`), through the [protected root play](../../../MANAGEMENT.md#llama-rpc):

- `MemoryMax=512M`, `MemorySwapMax=0`, `OOMPolicy=stop`, `TasksMax=32`, `RuntimeMaxSec=43200`, `Restart=no`. After launch the script reads `memory.max` of the unit's own cgroup and stops the unit unless the kernel holds 536,870,912 there.
- `DynamicUser=yes` with `StateDirectory=greybeard-llama-rpc`, so the cache is `/var/lib/greybeard-llama-rpc/rpc` on the card. `ProtectSystem=strict`, `ProtectHome=yes`, `NoNewPrivileges=yes`.
- It refuses, before any change: no memory controller, any swap configured, any power or throttle flag, 70 °C or more, less than 640 MiB available (512 for the unit and the 128 MiB health floor), a binary that is not the pinned one, less than 2 GiB free on the card.
- The three network settings are saved to `/run/greybeard-llama-rpc/sysctl.json` and set. `stop` writes the saved values back and checks them.

A board is admitted only when it is `ready`, has no power history on this boot, is not admitted by [power tolerance](../../../COMMISSIONING.md#tolerate-historical-under-voltage-on-a-named-board), and is in no unfinished wave. Issue 2's idle threshold was 579 MiB available; a board between 579 and 640 MiB is left out here.

## Plan for the coordinator

The coordinator is the development Pi or the management host, never a worker. The fleet commands never connect to it: `plan` prints a command for the operator to run there.

    python3 -I provision/llama_rpc_plan.py summarize MODEL.gguf > summary.json     # where the model is
    ./fleet llama-rpc plan --summary summary.json --model /path/on/coordinator/MODEL.gguf

`summarize` reads the header of one GGUF file and nothing of the weights. `plan` gives each board whole blocks up to 70 % of its limit (358 MiB) for weights and cache, and leaves the rest for work buffers. It prints `--rpc` with the window's boards, `--n-gpu-layers`, a `--tensor-split` of whole counts (exact at this commit: item `k` of `K` goes to the first server whose cumulative share exceeds `k/K`), `--batch-size` and `--ubatch-size` of 64 (or 128), `--ctx-size 2048`, and the two overrides that keep the output matrix local. It also prints what stays on the coordinator, in MiB. Check that against the coordinator's memory before starting.

One board that stops answering stalls the chain. `plan` refuses unless every server is running. Run one model per window.

## Loopback run

One x86 machine, four servers on loopback, `Llama-3.2-3B-Instruct-Q4_K_M.gguf` (2.0 GB, 28 blocks of 61 MiB), the command `plan` printed, eight tokens. **Not a Pi, not Ethernet, no cgroup.**

| Server | Items | Plan, MiB | Peak RSS cold, MiB | Peak RSS warm, MiB | Cache on disk, MiB |
|---|---:|---:|---:|---:|---:|
| 1 | 5 | 318 | 318 | 326 | 208 |
| 2 | 5 | 325 | 330 | 332 | 214 |
| 3 | 5 | 324 | 329 | 331 | 214 |
| 4 | 5 blocks and the output layer | 345 | 351 | 354 | 233 |

- The plan's figure was within 9 MiB of the measured peak on each server, under the 512 MiB limit by at least 158 MiB.
- Load time was 4.9 s cold and 3.2 s warm. Loopback hides the network: at 100 Mb/s a cold load would send about 305 MiB to each board, near 30 s a board at line rate, and a warm one about a third of that. That is arithmetic, not a measurement.
- 20 blocks went to the servers and 8 stayed local, as planned. A second run with 15 servers passed and one with 16 aborted.

## Memory and run time

The unit's limit is 512 MiB, enforced by the kernel or the unit does not start. The window ends itself after 12 hours. Token rates are in the [pilot](#pilot): every token crosses every board in turn, so more boards add memory, not speed.

<a id="pilot"></a>
## Pilot

Run on 2026-12-25 on Pi 4 boards with 1 GB, each on a **100 Mb/s** link, beside a running batch job on the other boards. Coordinator: the management host (x86, 6 cores), `llama-server` of the same commit, three threads, `nice 10`, context 2048, batch 64, one greedy completion of a 12-token prompt.

| | 3B, 4 boards | 8B, 13 boards |
|---|---:|---:|
| Model | Llama 3.2 3B Instruct Q4_K_M | Llama 3.1 8B Instruct Q4_K_M |
| Blocks on boards, on the coordinator | 20, 8 | 26, 6 |
| Load, cold cache | 110 s | 319 s |
| Load, warm cache | 27 and 28 s | 57 and 64 s |
| Tokens/s, with `status` sampled every 5 s | 2.1, 2.1, 2.0 | 0.65, 0.50 |
| Tokens/s, nothing else asked of the coordinator | not measured | **0.79, 0.78** |
| Tokens/s, coordinator alone, same model | not measured | **2.9, 2.9** |
| Prompt tokens/s, chain; coordinator alone | 3.0; not measured | 1.1; 8 to 10 |

`status` runs Ansible on the coordinator's own host and slowed it, so compare only the unsampled rows. That host was busy with other work throughout.

| Measurement | Pass | 4 boards | 13 boards |
|---|---|---|---|
| `memory_controller` after `cgroup-memory-on` and the reboot | true | 4 of 4 | 15 of 15 prepared |
| `limit_mib` | 512.0 | yes | yes |
| `anon_mib`, the memory the kernel cannot drop | under 512 | 320 to 347 (plan 318 to 345) | 258 to 296 (plan 251 to 281) |
| `oom_kills` | 0 | 0 | 0 |
| `unit_swap_bytes`, `swap_total_kib` | 0 and 0 | yes | yes |
| `flags` during generation | `throttled=0x0` | every sample | every sample |
| `temp_c` during generation | under 70 | 45.8 at most | 39.4 at most |
| Another host on the port | refused | timed out | not repeated |
| After `stop`: unit gone, settings restored, drains removed | yes | yes | yes |

`peak_mib` reached 512 on some boards and is no test: the kernel counts the file cache of the tensors written to the card, and drops it at the limit. Read `anon_mib` and `oom_kills`.

Two of the 15 prepared boards had swap from the image, so `start` refused the window and it was opened with the other 13. They were left as found.

**Next measurement:** the same runs with the bank on 1000 Mb/s links. `status` prints `link_mbps`, so each result names its link. On 2026-12-25 all 80 boards ran at 100 Mb/s: each can do 1000, and no switch port they were on offered it. Once some are on gigabit ports, the bank can be chosen from the boards that read 1000. Until `manage.valid()` accepts 1000, such a board is held and `start` refuses it.

Steps, to run it again:

1. Prepare a board that lacks the controller, one at a time, as in [MANAGEMENT.md](../../../MANAGEMENT.md#llama-rpc). Check `./fleet maintain BOARD swap-status`.
2. `./fleet drain-pi`, `./fleet llama-rpc start --coordinator ADDRESS --count 2`, `./fleet resume-pi`. The window's boards carry their own drains, so the lane can run on beside them. Four boards at most without `--beyond-pilot`.
3. `./fleet llama-rpc plan ...` and run the printed command on the coordinator with a model that has tensors over 10 MiB. `llama-server` is the artifact `llama-server-x86-64` of the [workflow](../../../.github/workflows/llama-rpc.yml).
4. `./fleet llama-rpc status` during a load. Measure token rates without it.
5. `./fleet llama-rpc stop`, `./fleet status`. `stop` waits for the running Pi tasks.

<a id="seventy-boards"></a>
## One 80B model on 70 boards

Run on 2026-12-25 and 26. Request by Alex: one big model across all the boards that qualify. Model: Qwen3-Next-80B-A3B-Instruct, Q3_K_S, 34.6 GB, 48 blocks. Each board held two expert tensors, 440 MiB. The coordinator kept everything else. [Patched `llama-server`](coordinator.md) `2212d252...`, context 2048, one greedy 64-token completion of an 11-token prompt, three times.

**It works and it is slow.** More boards made it slower.

| Coordinator | Boards | Expert tensors on boards, of 144 | Load | Tokens/s | Prompt tokens/s |
|---|---:|---:|---:|---:|---:|
| Saga, i5-8600, 3 threads, 7 to 9 GB limit | 0 | 0 | 39 s | 1.8, 2.2, 1.9 | 0.9 to 1.1 |
| Saga | 1 | 2 | 80 s cold | 2.4, 2.6, 2.6 | 1.5 to 1.6 |
| Saga | 16 | 32 | 645 s cold | 1.9, 1.9 | 1.5 to 1.7 |
| Saga | 32 | 64 | 1,344 s cold | 1.4, 1.4 | 1.4 to 1.6 |
| Saga | 70 | 140 | 1,626 s, 32 boards warm and 38 cold | 0.79, 0.79 | 1.0 |
| Saga | 70 | 140 | 111 s warm | 0.77, 0.77 | 1.0 |
| Munin, i7-9700, 8 threads, idle | 70 | 140 | 77 s warm | 0.86, 0.78 | 0.8 to 1.0 |
| **Munin** | **0** | **0** | **15 s** | **9.0, 10.8** | 11 to 21 |

For 16, 32 and 70 boards on Saga the table leaves out the first completion, during which `watch` sampled the boards over the same link: 1.65, 1.13 and 0.53 tokens/s. Saga ran the controller and other work, held to 3 threads, and reads a model larger than its memory from disk, so it is no match for Munin. Compare rows with the same coordinator.

| Health, all windows | Result |
|---|---|
| Boards | 70 of 80 qualified: 5 left out for a power flag on this boot, 3 held, 2 admitted only by tolerance |
| Preparation | 55 boards got the memory controller (3 alone, then groups of 8), 3 lost their swap. None failed. |
| Power flags, OOM kills | none in 228 samples. Power in watts was not measured. |
| Highest temperature | 36.5 °C |
| Highest `anon_mib` | 451.6 of 512. `peak_mib` touched the limit: file cache, which the kernel drops. |
| After `stop` | every board restored and released, caches removed |

**The answers.** Every run gave coherent text. With 1 and 16 boards the 64 tokens equal Saga's. With 32 and 70 boards they part from it at token 29, where two words were nearly tied (log probability -0.631 and -0.760).

- 70 boards, checked: every tensor was loaded onto the boards again and read back from the cards. All 2,800 pieces, 30.8 GB, equal the model file. The same question on that data gave the same tokens and probabilities as the two earlier 70-board runs. The difference from Saga alone is therefore arithmetic, not bad data.
- 32 boards, **not checked**: a fault in the session's own script purged the caches of the timed runs before they were read back.

**The network.** Everything sent to the boards shares one 100 Mb/s path. Saga's port runs at 1000 Mb/s and sent 97 to 99 Mbit/s in total to 32 or 70 loading boards. Traffic to Munin counts against the same total: 98 + 1 with both from Saga, 79 + 19 with Munin fed by Gangleri. The link was not traced to a cable or switch, and traffic between two boards was not measured. Munin's and Gangleri's own ports also run at 100 Mb/s.

- A cold load therefore takes about 40 s per added board.
- While generating, Saga sent only 11 to 14 Mbit/s. The time per token goes into waiting for the boards and the round trips, about 27 ms per block, not into bandwidth. A faster switch should shorten loads about tenfold and generation much less. That is reasoning, not a measurement.
- Other traffic on that path hurts: during a file copy the same window made 0.12 tokens/s.

**Not run.** Q4_K_M: at 100 Mb/s it needs over an hour to reach Munin and about 35 minutes more to reach the boards. A comparison across four x86 hosts: not scheduled, and Munin alone already holds the whole model.

**For the next window**

- `start` reads the last check-in for free memory. After a `stop`, wait 130 s or it refuses boards that are already idle.
- `watch` allows 60 s a sample. On a link filled by a cold load of 70 boards it missed 1 to 3 healthy boards at a time, and a board missed twice in a row ends the window. These runs used the same code with 180 s.
- The model file stays on Munin, `/scratch/llm80/Q3_K_S.gguf`.

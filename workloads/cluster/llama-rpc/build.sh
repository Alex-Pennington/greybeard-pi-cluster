#!/usr/bin/env bash
# Build ggml-rpc-server (llama.cpp's RPC server) for a Pi 4: ARMv8-A, Cortex-A72, static, CPU only.
# Writes $OUT/ggml-rpc-server and $OUT/rpc_server_sha256.txt. Needs git, cmake, a C++17 compiler with
# static glibc, and network access to github.com for the one pinned commit in llama_commit.txt.
# Usage, natively on arm64 (Ubuntu 24.04, gcc 13.3):   OUT=DIR bash build.sh
# Cross build, to check the recipe only:                 CROSS=aarch64-linux-gnu- OUT=DIR bash build.sh
set -euo pipefail
cd "$(dirname "$0")"
commit="$(cat llama_commit.txt)"
out="$(mkdir -p "$OUT" && cd "$OUT" && pwd)"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
git init -q "$work/src"
git -C "$work/src" fetch -q --depth 1 https://github.com/ggml-org/llama.cpp "$commit"
git -C "$work/src" checkout -q --detach FETCH_HEAD
[ "$(git -C "$work/src" rev-parse HEAD)" = "$commit" ]
cross=()
if [ -n "${CROSS:-}" ]; then
  cross=(-DCMAKE_SYSTEM_NAME=Linux -DCMAKE_SYSTEM_PROCESSOR=aarch64
         -DCMAKE_C_COMPILER="${CROSS}gcc" -DCMAKE_CXX_COMPILER="${CROSS}g++")
fi
# GGML_RPC=ON           the RPC backend and its server. Layers are split across servers (a pipeline);
#                       llama.cpp has no other way to divide a model between RPC servers.
# GGML_NATIVE=OFF       never the build host's CPU. armv8-a+crc is what a Cortex-A72 has: no dotprod, no fp16.
# GGML_OPENMP=OFF       the server's own thread pool, so the static binary needs no libgomp on the board.
# -static               one file, no library from the board's image. (GGML_STATIC alone left it dynamic.)
# file-prefix-map       no build path in the binary, so two builds of the same commit are the same bytes.
flags="-mtune=cortex-a72 -ffile-prefix-map=$work=."
cmake -S "$work/src" -B "$work/build" "${cross[@]}" \
  -DCMAKE_BUILD_TYPE=Release -DCMAKE_C_FLAGS="$flags" -DCMAKE_CXX_FLAGS="$flags" \
  -DGGML_RPC=ON -DGGML_NATIVE=OFF -DGGML_CPU_ARM_ARCH=armv8-a+crc -DGGML_OPENMP=OFF -DGGML_STATIC=ON \
  -DCMAKE_EXE_LINKER_FLAGS="-static -Wl,--build-id=none" \
  -DBUILD_SHARED_LIBS=OFF -DLLAMA_OPENSSL=OFF -DLLAMA_BUILD_TESTS=OFF -DLLAMA_BUILD_EXAMPLES=OFF \
  -DLLAMA_BUILD_SERVER=OFF > "$work/configure.log" 2>&1 \
  || { tail -n 40 "$work/configure.log" >&2; exit 1; }
cmake --build "$work/build" --target ggml-rpc-server -j "$(nproc)" > "$work/build.log" 2>&1 \
  || { tail -n 40 "$work/build.log" >&2; exit 1; }
"${CROSS:-}strip" --strip-all -o "$out/ggml-rpc-server" "$work/build/bin/ggml-rpc-server"
(cd "$out" && sha256sum ggml-rpc-server | cut -d' ' -f1 | tee rpc_server_sha256.txt)

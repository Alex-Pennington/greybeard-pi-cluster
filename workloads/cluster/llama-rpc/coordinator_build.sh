#!/usr/bin/env bash
# Build the x86-64 side of the MoE window from the one pinned commit in llama_commit.txt:
#   $OUT/llama-server         stock llama-server, unpatched
#   $OUT/ggml-rpc-server      stock ggml-rpc-server, unpatched, fully static
#   $OUT/llama-server-moe     llama-server with coordinator.patch: the coordinator of the MoE window
#   $OUT/SHA256SUMS
# PATCHED_ONLY=1 builds only the last one, in a tree that never held the stock build, to compare the bytes.
# Without the web UI: llama.cpp would download its latest one, unpinned, and put it in the binary.
# For any x86-64 CPU with AVX2, FMA and F16C. Needs git, cmake, a C++17 compiler and github.com.
# Usage (Ubuntu 24.04, gcc 13.3):   OUT=DIR bash coordinator_build.sh
set -euo pipefail
cd "$(dirname "$0")"
here="$PWD"
commit="$(cat llama_commit.txt)"
out="$(mkdir -p "$OUT" && cd "$OUT" && pwd)"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
git init -q "$work/src"
git -C "$work/src" fetch -q --depth 1 https://github.com/ggml-org/llama.cpp "$commit"
git -C "$work/src" checkout -q --detach FETCH_HEAD
[ "$(git -C "$work/src" rev-parse HEAD)" = "$commit" ]

configure() { # build folder, linker flags
  local flags="-ffile-prefix-map=$work=."
  cmake -S "$work/src" -B "$1" -DCMAKE_BUILD_TYPE=Release -DCMAKE_C_FLAGS="$flags" -DCMAKE_CXX_FLAGS="$flags" \
    -DGGML_RPC=ON -DGGML_NATIVE=OFF -DGGML_AVX2=ON -DGGML_FMA=ON -DGGML_F16C=ON -DGGML_OPENMP=OFF \
    -DBUILD_SHARED_LIBS=OFF -DCMAKE_EXE_LINKER_FLAGS="$2 -Wl,--build-id=none" \
    -DLLAMA_USE_PREBUILT_UI=OFF -DLLAMA_OPENSSL=OFF -DLLAMA_BUILD_TESTS=OFF -DLLAMA_BUILD_EXAMPLES=OFF > "$work/log" 2>&1 \
    || { tail -n 40 "$work/log" >&2; exit 1; }
}
build() { # build folder, target, output name
  cmake --build "$1" --target "$2" -j "$(nproc)" > "$work/log" 2>&1 || { tail -n 60 "$work/log" >&2; exit 1; }
  strip --strip-all -o "$out/$3" "$1/bin/$2"
}

if [ -z "${PATCHED_ONLY:-}" ]; then
  configure "$work/static" "-static"
  build "$work/static" ggml-rpc-server ggml-rpc-server
  configure "$work/build" "-static-libgcc -static-libstdc++"
  build "$work/build" llama-server llama-server
fi
git -C "$work/src" apply "$here/coordinator.patch"
configure "$work/build" "-static-libgcc -static-libstdc++"
build "$work/build" llama-server llama-server-moe
(cd "$out" && sha256sum -- * > "$work/sums" && mv "$work/sums" SHA256SUMS && cat SHA256SUMS)

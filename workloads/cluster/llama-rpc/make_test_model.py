#!/usr/bin/env python3
"""Write a small random GGUF with the shape of Qwen3-Next-80B-A3B: 48 blocks, the same tensor names, 512 experts.

Every expert tensor is 24 MiB of F16, so it is uploaded in two pieces (11 and 13 MiB). About 3.5 GiB in all.
The weights are seeded: the same seed gives the same bytes. The model is noise and says nothing about quality.
Usage: make_test_model.py OUT.gguf [--seed N]. Standard library only.
"""
import argparse
import hashlib
import math
import random
import struct
from array import array

BLOCKS, EMBD, VOCAB, EXPERTS, USED, FF = 48, 256, 512, 512, 10, 96
HEADS, HEADS_KV, KEY = 4, 2, 64                       # as in the real model, HEADS * KEY is the inner width
STATE, K_HEADS, V_HEADS, CONV = 32, 4, 8, 4
F32, F16, ALIGN = 0, 1, 32
U32_T, F32_T, STR_T, ARR_T, I32_T = 4, 6, 8, 9, 5

# high byte of an F16: random sign and top mantissa bits, exponent 2^-5 or 2^-4. So 1/32 <= |w| < 1/8, never inf or nan
HIGH = bytes((b & 0x80) | ((10 + (b >> 2 & 1)) << 2) | (b & 3) for b in range(256))


def tensors():
    """(name, type, shape), innermost dimension first, as GGUF stores it."""
    key_dim, value_dim = STATE * K_HEADS, STATE * V_HEADS
    yield "token_embd.weight", F16, (EMBD, VOCAB)
    yield "output_norm.weight", F32, (EMBD,)
    yield "output.weight", F16, (EMBD, VOCAB)
    for i in range(BLOCKS):
        block = [("attn_norm.weight", F32, (EMBD,)), ("post_attention_norm.weight", F32, (EMBD,))]
        if i % 4 == 3:
            block += [("attn_q.weight", F16, (EMBD, HEADS * KEY * 2)), ("attn_k.weight", F16, (EMBD, HEADS_KV * KEY)),
                      ("attn_v.weight", F16, (EMBD, HEADS_KV * KEY)), ("attn_output.weight", F16, (HEADS * KEY, EMBD)),
                      ("attn_q_norm.weight", F32, (KEY,)), ("attn_k_norm.weight", F32, (KEY,))]
        else:
            block += [("attn_qkv.weight", F16, (EMBD, key_dim * 2 + value_dim)), ("attn_gate.weight", F16, (EMBD, value_dim)),
                      ("ssm_conv1d.weight", F32, (CONV, key_dim * 2 + value_dim)), ("ssm_dt.bias", F32, (V_HEADS,)),
                      ("ssm_a", F32, (V_HEADS,)), ("ssm_ba.weight", F16, (EMBD, V_HEADS * 2)),
                      ("ssm_norm.weight", F32, (STATE,)), ("ssm_out.weight", F16, (value_dim, EMBD))]
        block += [("ffn_gate_inp.weight", F32, (EMBD, EXPERTS)), ("ffn_gate_exps.weight", F16, (EMBD, FF, EXPERTS)),
                  ("ffn_up_exps.weight", F16, (EMBD, FF, EXPERTS)), ("ffn_down_exps.weight", F16, (FF, EMBD, EXPERTS)),
                  ("ffn_gate_inp_shexp.weight", F32, (EMBD,)), ("ffn_gate_shexp.weight", F16, (EMBD, FF)),
                  ("ffn_up_shexp.weight", F16, (EMBD, FF)), ("ffn_down_shexp.weight", F16, (FF, EMBD))]
        for name, kind, shape in block:
            yield f"blk.{i}.{name}", kind, shape


def nbytes(kind, shape):
    return math.prod(shape) * (2 if kind == F16 else 4)


def data(seed, name, kind, shape):
    rng = random.Random(f"{seed}:{name}")
    count = math.prod(shape)
    if kind == F16:
        raw = bytearray(rng.randbytes(count * 2))
        raw[1::2] = raw[1::2].translate(HIGH)
        return raw
    centre = 1.0 if "norm" in name else 0.0
    return array("f", (centre + rng.uniform(-0.12, 0.12) for _ in range(count))).tobytes()


def string(text):
    raw = text.encode()
    return struct.pack("<Q", len(raw)) + raw


def metadata():
    a = "qwen3next."
    yield "general.architecture", STR_T, "qwen3next"
    yield "general.name", STR_T, "random-qwen3next-test"
    for key, value in (("block_count", BLOCKS), ("context_length", 4096), ("embedding_length", EMBD),
                       ("feed_forward_length", 512), ("attention.head_count", HEADS), ("attention.head_count_kv", HEADS_KV),
                       ("attention.key_length", KEY), ("attention.value_length", KEY), ("expert_count", EXPERTS),
                       ("expert_used_count", USED), ("expert_feed_forward_length", FF),
                       ("expert_shared_feed_forward_length", FF), ("ssm.conv_kernel", CONV), ("ssm.state_size", STATE),
                       ("ssm.group_count", K_HEADS), ("ssm.time_step_rank", V_HEADS), ("ssm.inner_size", STATE * V_HEADS),
                       ("rope.dimension_count", KEY // 4)):
        yield a + key, U32_T, value
    yield a + "rope.freq_base", F32_T, 1e7
    yield a + "attention.layer_norm_rms_epsilon", F32_T, 1e-6
    # the 256 byte tokens of a GPT-2 vocabulary, then filler
    plain = [*range(33, 127), *range(161, 173), *range(174, 256)]
    extra = iter(range(256, 512))
    tokens = [chr(b if b in plain else next(extra)) for b in range(256)]
    tokens += [f"<t{i}>" for i in range(256, VOCAB)]
    yield "tokenizer.ggml.model", STR_T, "gpt2"
    yield "tokenizer.ggml.pre", STR_T, "qwen2"
    yield "tokenizer.ggml.tokens", ARR_T, (STR_T, tokens)
    yield "tokenizer.ggml.token_type", ARR_T, (I32_T, [1] * VOCAB)
    yield "tokenizer.ggml.merges", ARR_T, (STR_T, ["a b"])
    yield "tokenizer.ggml.eos_token_id", U32_T, VOCAB - 1


def encode(kind, value):
    if kind == STR_T:
        return string(value)
    if kind == ARR_T:
        inner, items = value
        return struct.pack("<IQ", inner, len(items)) + b"".join(encode(inner, x) for x in items)
    return struct.pack({U32_T: "<I", I32_T: "<i", F32_T: "<f"}[kind], value)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("out")
    parser.add_argument("--seed", type=int, default=80)
    args = parser.parse_args()
    listed, pairs = list(tensors()), list(metadata())
    head = b"GGUF" + struct.pack("<IQQ", 3, len(listed), len(pairs))
    head += b"".join(string(key) + struct.pack("<I", kind) + encode(kind, value) for key, kind, value in pairs)
    offset = 0
    for name, kind, shape in listed:
        head += string(name) + struct.pack(f"<I{len(shape)}QIQ", len(shape), *shape, kind, offset)
        offset += -(-nbytes(kind, shape) // ALIGN) * ALIGN
    digest = hashlib.sha256()
    with open(args.out, "wb") as out:
        def write(raw):
            raw = bytes(raw) + bytes(-len(raw) % ALIGN)
            out.write(raw)
            digest.update(raw)
        write(head)
        for name, kind, shape in listed:
            write(data(args.seed, name, kind, shape))
        print(f"{args.out}: {out.tell()} bytes, {len(listed)} tensors, seed {args.seed}, sha256 {digest.hexdigest()}")


if __name__ == "__main__":
    main()

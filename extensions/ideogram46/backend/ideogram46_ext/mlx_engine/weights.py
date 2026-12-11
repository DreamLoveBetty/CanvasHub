"""Weight loading and ComfyUI INT8 ConvRot -> BF16 dequantization for MLX."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import mlx.core as mx
import numpy as np

_HADAMARD_CACHE: dict[int, mx.array] = {}


def build_regular_hadamard(size: int = 256) -> mx.array:
    """Build normalized symmetric orthogonal regular Hadamard matrix (ConvRot) in float32."""
    if size in _HADAMARD_CACHE:
        return _HADAMARD_CACHE[size]
    if size < 4 or (size & (size - 1)) != 0:
        raise ValueError(f"Hadamard size must be a power of 4, got {size}")
    tmp = size
    while tmp > 1:
        if tmp % 4 != 0:
            raise ValueError(f"Regular Hadamard size must be a power of 4, got {size}")
        tmp //= 4

    h4 = mx.array(
        [[1, 1, 1, -1], [1, 1, -1, 1], [1, -1, 1, 1], [-1, 1, 1, 1]],
        dtype=mx.float32,
    )
    h = h4
    cur = 4
    while cur < size:
        h = mx.kron(h, h4)
        cur *= 4
    h_norm = h / (size ** 0.5)

    ortho_err = float(mx.abs(h_norm @ h_norm.T - mx.eye(size, dtype=mx.float32)).max().item())
    if ortho_err >= 1e-5:
        raise RuntimeError(f"Hadamard matrix failed orthogonality check: err={ortho_err}")
    mx.eval(h_norm)
    _HADAMARD_CACHE[size] = h_norm
    return h_norm


def dequantize_int8_convrot(
    q: mx.array,
    scale: mx.array,
    convrot: bool,
    group_size: int = 256,
    out_dtype: mx.Dtype = mx.bfloat16,
) -> mx.array:
    """Dequantize an INT8 weight matrix (plus inverse block-Hadamard rotation if convrot=True)."""
    q_f32 = q.astype(mx.float32)
    s_f32 = scale.astype(mx.float32)
    if s_f32.ndim == 1 and q_f32.ndim >= 2 and s_f32.shape[0] == q_f32.shape[0]:
        s_f32 = s_f32[:, None]
    w = q_f32 * s_f32

    if convrot:
        if w.ndim != 2:
            raise ValueError(f"Expected 2D weight for convrot dequantization, got {w.shape}")
        out_f, in_f = w.shape
        if in_f % group_size != 0:
            raise ValueError(f"in_features={in_f} not divisible by group_size={group_size}")
        h = build_regular_hadamard(group_size)
        n_groups = in_f // group_size
        w = (w.reshape(out_f, n_groups, group_size) @ h.T).reshape(out_f, in_f)

    return w.astype(out_dtype)


def _decode_comfy_quant(cq_arr: mx.array) -> dict[str, Any]:
    raw_bytes = bytes(np.asarray(cq_arr.astype(mx.uint8)).tobytes())
    return json.loads(raw_bytes.decode("utf-8"))


def load_comfy_qwen3vl_text_weights(
    int8_path: str | Path,
    out_dtype: mx.Dtype = mx.bfloat16,
) -> tuple[dict[str, mx.array], dict[str, int]]:
    """Load ComfyUI qwen3vl_8b_int8_convrot.safetensors text backbone (skipping visual & lm_head)."""
    raw: dict[str, mx.array] = mx.load(str(int8_path))  # type: ignore[assignment]
    key_set = set(raw.keys())
    out: dict[str, mx.array] = {}
    stats = {"quantized_convrot": 0, "quantized_plain": 0, "unquantized": 0}
    pending_eval: list[mx.array] = []

    for k in raw:
        if k.endswith(".weight_scale") or k.endswith(".comfy_quant"):
            continue
        if k == "lm_head.weight" or k.startswith("model.visual."):
            continue
        if not k.startswith("model."):
            raise KeyError(f"Unexpected Qwen3-VL key in {int8_path}: {k}")

        dst_key = k[len("model.") :]
        prefix = k[: -len(".weight")] if k.endswith(".weight") else None
        cq_key = f"{prefix}.comfy_quant" if prefix else None
        sc_key = f"{prefix}.weight_scale" if prefix else None

        if cq_key and cq_key in key_set:
            cq = _decode_comfy_quant(raw[cq_key])
            if cq.get("format") != "int8_tensorwise":
                raise ValueError(f"Unsupported comfy_quant format for {k}: {cq}")
            if not (sc_key and sc_key in key_set):
                raise KeyError(f"Missing weight_scale for {k}")
            convrot = bool(cq.get("convrot", False))
            group_size = int(cq.get("convrot_groupsize", 256))
            w = dequantize_int8_convrot(
                raw[k],
                raw[sc_key],
                convrot=convrot,
                group_size=group_size,
                out_dtype=out_dtype,
            )
            stats["quantized_convrot" if convrot else "quantized_plain"] += 1
        else:
            t = raw[k]
            w = t.astype(out_dtype) if mx.issubdtype(t.dtype, mx.floating) else t
            stats["unquantized"] += 1

        out[dst_key] = w
        pending_eval.append(w)
        if len(pending_eval) >= 24:
            mx.eval(*pending_eval)
            pending_eval.clear()

    if pending_eval:
        mx.eval(*pending_eval)
        pending_eval.clear()

    return out, stats


def load_comfy_dit_weights(
    dit_path: str | Path,
    out_dtype: mx.Dtype = mx.bfloat16,
) -> dict[str, mx.array]:
    """Load ComfyUI ideogram_4.6_bf16.safetensors weights."""
    raw: dict[str, mx.array] = mx.load(str(dit_path))  # type: ignore[assignment]
    out: dict[str, mx.array] = {}
    for k, v in raw.items():
        if v.dtype == out_dtype or not mx.issubdtype(v.dtype, mx.floating):
            out[k] = v
        else:
            out[k] = v.astype(out_dtype)
    return out


def load_comfy_vae_weights(
    vae_path: str | Path,
    out_dtype: mx.Dtype = mx.bfloat16,
) -> dict[str, mx.array]:
    """Load ComfyUI flux2-vae.safetensors and convert 4D Conv2d weights from OIHW to MLX OHWI."""
    raw: dict[str, mx.array] = mx.load(str(vae_path))  # type: ignore[assignment]
    out: dict[str, mx.array] = {}
    for k, v in raw.items():
        if k.startswith("bn."):
            continue
        if v.ndim == 4 and k.endswith(".weight"):
            v = v.transpose(0, 2, 3, 1)
        if mx.issubdtype(v.dtype, mx.floating):
            v = v.astype(out_dtype)
        out[k] = v
    return out

"""Pure MLX BF16 Qwen3-VL-8B text encoder for Ideogram 4.6 conditioning."""

from __future__ import annotations

from dataclasses import dataclass

import mlx.core as mx
import mlx.nn as nn

QWEN3_VL_ACTIVATION_LAYERS = (0, 3, 6, 9, 12, 15, 18, 21, 24, 27, 30, 33, 35)


@dataclass
class Qwen3VLTextConfig:
    vocab_size: int = 151936
    hidden_size: int = 4096
    intermediate_size: int = 12288
    num_hidden_layers: int = 36
    num_attention_heads: int = 32
    num_key_value_heads: int = 8
    head_dim: int = 128
    rms_norm_eps: float = 1e-6
    rope_theta: float = 5_000_000.0


def _rotate_half(x: mx.array) -> mx.array:
    half = x.shape[-1] // 2
    return mx.concatenate((-x[..., half:], x[..., :half]), axis=-1)


class Qwen3VLTextAttention(nn.Module):
    def __init__(self, cfg: Qwen3VLTextConfig) -> None:
        super().__init__()
        self.n_heads = cfg.num_attention_heads
        self.n_kv_heads = cfg.num_key_value_heads
        self.head_dim = cfg.head_dim
        self.scale = cfg.head_dim ** -0.5

        self.q_proj = nn.Linear(cfg.hidden_size, self.n_heads * self.head_dim, bias=False)
        self.k_proj = nn.Linear(cfg.hidden_size, self.n_kv_heads * self.head_dim, bias=False)
        self.v_proj = nn.Linear(cfg.hidden_size, self.n_kv_heads * self.head_dim, bias=False)
        self.o_proj = nn.Linear(self.n_heads * self.head_dim, cfg.hidden_size, bias=False)

        self.q_norm = nn.RMSNorm(self.head_dim, eps=cfg.rms_norm_eps)
        self.k_norm = nn.RMSNorm(self.head_dim, eps=cfg.rms_norm_eps)

    def __call__(
        self,
        x: mx.array,
        cos: mx.array,
        sin: mx.array,
        mask: str | mx.array | None,
    ) -> mx.array:
        b, l, _ = x.shape
        q = self.q_norm(self.q_proj(x).reshape(b, l, self.n_heads, self.head_dim)).transpose(0, 2, 1, 3)
        k = self.k_norm(self.k_proj(x).reshape(b, l, self.n_kv_heads, self.head_dim)).transpose(0, 2, 1, 3)
        v = self.v_proj(x).reshape(b, l, self.n_kv_heads, self.head_dim).transpose(0, 2, 1, 3)

        # cos, sin: (1, 1, l, head_dim)
        q = (q * cos) + (_rotate_half(q) * sin)
        k = (k * cos) + (_rotate_half(k) * sin)

        out = mx.fast.scaled_dot_product_attention(q, k, v, scale=self.scale, mask=mask)
        out = out.transpose(0, 2, 1, 3).reshape(b, l, -1)
        return self.o_proj(out)


class Qwen3VLTextMLP(nn.Module):
    def __init__(self, cfg: Qwen3VLTextConfig) -> None:
        super().__init__()
        self.gate_proj = nn.Linear(cfg.hidden_size, cfg.intermediate_size, bias=False)
        self.up_proj = nn.Linear(cfg.hidden_size, cfg.intermediate_size, bias=False)
        self.down_proj = nn.Linear(cfg.intermediate_size, cfg.hidden_size, bias=False)

    def __call__(self, x: mx.array) -> mx.array:
        return self.down_proj(nn.silu(self.gate_proj(x)) * self.up_proj(x))


class Qwen3VLTextDecoderLayer(nn.Module):
    def __init__(self, cfg: Qwen3VLTextConfig) -> None:
        super().__init__()
        self.self_attn = Qwen3VLTextAttention(cfg)
        self.mlp = Qwen3VLTextMLP(cfg)
        self.input_layernorm = nn.RMSNorm(cfg.hidden_size, eps=cfg.rms_norm_eps)
        self.post_attention_layernorm = nn.RMSNorm(cfg.hidden_size, eps=cfg.rms_norm_eps)

    def __call__(
        self,
        x: mx.array,
        cos: mx.array,
        sin: mx.array,
        mask: str | mx.array | None,
    ) -> mx.array:
        h = x + self.self_attn(self.input_layernorm(x), cos=cos, sin=sin, mask=mask)
        return h + self.mlp(self.post_attention_layernorm(h))


class Qwen3VLTextModel(nn.Module):
    """Language backbone matching transformers Qwen3VLTextModel activation taps."""

    def __init__(self, cfg: Qwen3VLTextConfig | None = None) -> None:
        super().__init__()
        cfg = cfg or Qwen3VLTextConfig()
        self.config = cfg
        self.embed_tokens = nn.Embedding(cfg.vocab_size, cfg.hidden_size)
        self.layers = [Qwen3VLTextDecoderLayer(cfg) for _ in range(cfg.num_hidden_layers)]
        self.norm = nn.RMSNorm(cfg.hidden_size, eps=cfg.rms_norm_eps)

    def _compute_text_rope(self, seq_len: int, dtype: mx.Dtype) -> tuple[mx.array, mx.array]:
        head_dim = self.config.head_dim
        inv_freq = 1.0 / (
            float(self.config.rope_theta) ** (mx.arange(0, head_dim, 2, dtype=mx.float32) / float(head_dim))
        )
        pos = mx.arange(seq_len, dtype=mx.float32)
        freqs = pos[:, None] * inv_freq[None, :]
        emb = mx.concatenate((freqs, freqs), axis=-1)
        cos = mx.cos(emb).astype(dtype)[None, None, :, :]
        sin = mx.sin(emb).astype(dtype)[None, None, :, :]
        return cos, sin

    def encode_unpadded_text(self, token_ids: mx.array) -> mx.array:
        """Encode (1, L_text) unpadded text tokens -> (1, L_text, 4096 * 13) float32."""
        if token_ids.ndim != 2 or token_ids.shape[0] != 1:
            raise ValueError(f"Expected shape (1, L_text), got {token_ids.shape}")
        seq_len = token_ids.shape[1]
        h = self.embed_tokens(token_ids)
        cos, sin = self._compute_text_rope(seq_len, dtype=h.dtype)
        mask: str | None = "causal" if seq_len > 1 else None

        tap_set = set(QWEN3_VL_ACTIVATION_LAYERS)
        captured: dict[int, mx.array] = {}
        for idx, layer in enumerate(self.layers):
            h = layer(h, cos=cos, sin=sin, mask=mask)
            if idx in tap_set:
                captured[idx] = h

        selected = [captured[i] for i in QWEN3_VL_ACTIVATION_LAYERS]
        stacked = mx.stack(selected, axis=0)  # (13, 1, L_text, 4096)
        stacked = stacked.transpose(1, 2, 3, 0).reshape(1, seq_len, -1)
        return stacked.astype(mx.float32)

"""MLX BF16 port of Ideogram 4.6-dev flow-matching DiT transformer."""

from __future__ import annotations

import math
from dataclasses import dataclass

import mlx.core as mx
import mlx.nn as nn

LLM_TOKEN_INDICATOR = 3
OUTPUT_IMAGE_INDICATOR = 2
INPUT_IMAGE_LATENT_INDICATOR = 5


class _Buf:
    """Container for non-parameter tensor buffers excluded from nn.Module.parameters()."""

    def __init__(self, **kwargs) -> None:
        for k, v in kwargs.items():
            setattr(self, k, v)


@dataclass
class Ideogram4_6Config:
    emb_dim: int = 4608
    num_layers: int = 34
    num_heads: int = 18
    intermediate_size: int = 12288
    adanln_dim: int = 512

    in_channels: int = 128
    ref_in_channels: int = 512
    llm_features_dim: int = 4096 * 13

    rope_theta: int = 5_000_000
    mrope_section: tuple[int, ...] = (24, 20, 20)
    norm_eps: float = 1e-5


def _rotate_half(x: mx.array) -> mx.array:
    half = x.shape[-1] // 2
    return mx.concatenate((-x[..., half:], x[..., :half]), axis=-1)


def _apply_rotary_pos_emb(
    q: mx.array,
    k: mx.array,
    cos: mx.array,
    sin: mx.array,
) -> tuple[mx.array, mx.array]:
    # q, k: (B, num_heads, L, head_dim); cos, sin: (B, L, head_dim)
    cos = cos[:, None, :, :]
    sin = sin[:, None, :, :]
    return (q * cos) + (_rotate_half(q) * sin), (k * cos) + (_rotate_half(k) * sin)


class Ideogram4_6MRoPE(nn.Module):
    """3D interleaved MRoPE computed strictly in float32."""

    def __init__(self, head_dim: int, base: int, mrope_section: tuple[int, ...]) -> None:
        super().__init__()
        self.head_dim = head_dim
        self.mrope_section = tuple(mrope_section)
        inv_freq_size = head_dim // 2
        inv_freq = 1.0 / (
            float(base) ** (mx.arange(0, head_dim, 2, dtype=mx.float32) / float(head_dim))
        )
        h_mask = [False] * inv_freq_size
        w_mask = [False] * inv_freq_size
        for i in range(1, self.mrope_section[1] * 3, 3):
            h_mask[i] = True
        for i in range(2, self.mrope_section[2] * 3, 3):
            w_mask[i] = True
        self._buf = _Buf(
            inv_freq=inv_freq,
            h_mask=mx.array(h_mask, dtype=mx.bool_),
            w_mask=mx.array(w_mask, dtype=mx.bool_),
        )

    def __call__(self, position_ids: mx.array) -> tuple[mx.array, mx.array]:
        # position_ids: (B, L, 3)
        pos = position_ids.transpose(2, 0, 1).astype(mx.float32)  # (3, B, L)
        freqs = pos[:, :, :, None] * self._buf.inv_freq[None, None, None, :]  # (3, B, L, D/2)
        freqs_t = mx.where(self._buf.h_mask[None, None, :], freqs[1], freqs[0])
        freqs_t = mx.where(self._buf.w_mask[None, None, :], freqs[2], freqs_t)
        emb = mx.concatenate((freqs_t, freqs_t), axis=-1)
        return mx.cos(emb), mx.sin(emb)


class Ideogram4_6RMSNorm(nn.Module):
    def __init__(self, dim: int, eps: float = 1e-6) -> None:
        super().__init__()
        self.weight = mx.ones((dim,), dtype=mx.float32)
        self.eps = eps

    def __call__(self, x: mx.array) -> mx.array:
        return mx.fast.rms_norm(x, self.weight, self.eps)


class Ideogram4_6Attention(nn.Module):
    def __init__(self, hidden_size: int, num_heads: int, eps: float = 1e-5) -> None:
        super().__init__()
        assert hidden_size % num_heads == 0
        self.hidden_size = hidden_size
        self.num_heads = num_heads
        self.head_dim = hidden_size // num_heads
        self.scale = self.head_dim ** -0.5

        self.qkv = nn.Linear(hidden_size, hidden_size * 3, bias=False)
        self.norm_q = Ideogram4_6RMSNorm(self.head_dim, eps=eps)
        self.norm_k = Ideogram4_6RMSNorm(self.head_dim, eps=eps)
        self.o = nn.Linear(hidden_size, hidden_size, bias=False)

    def __call__(
        self,
        x: mx.array,
        attn_mask: mx.array | None,
        cos: mx.array,
        sin: mx.array,
    ) -> mx.array:
        batch_size, seq_len, _ = x.shape
        qkv = self.qkv(x).reshape(batch_size, seq_len, 3, self.num_heads, self.head_dim)
        q = self.norm_q(qkv[:, :, 0, :, :]).transpose(0, 2, 1, 3)
        k = self.norm_k(qkv[:, :, 1, :, :]).transpose(0, 2, 1, 3)
        v = qkv[:, :, 2, :, :].transpose(0, 2, 1, 3)

        q, k = _apply_rotary_pos_emb(q, k, cos, sin)
        out = mx.fast.scaled_dot_product_attention(q, k, v, scale=self.scale, mask=attn_mask)
        out = out.transpose(0, 2, 1, 3).reshape(batch_size, seq_len, self.hidden_size)
        return self.o(out)


class Ideogram4_6MLP(nn.Module):
    def __init__(self, dim: int, hidden_dim: int) -> None:
        super().__init__()
        self.w1 = nn.Linear(dim, hidden_dim, bias=False)
        self.w2 = nn.Linear(hidden_dim, dim, bias=False)
        self.w3 = nn.Linear(dim, hidden_dim, bias=False)

    def __call__(self, x: mx.array) -> mx.array:
        return self.w2(nn.silu(self.w1(x)) * self.w3(x))


class Ideogram4_6TransformerBlock(nn.Module):
    def __init__(
        self,
        hidden_size: int,
        intermediate_size: int,
        num_heads: int,
        norm_eps: float,
        adanln_dim: int,
    ) -> None:
        super().__init__()
        self.attention = Ideogram4_6Attention(hidden_size, num_heads, eps=1e-5)
        self.feed_forward = Ideogram4_6MLP(hidden_size, intermediate_size)

        self.attention_norm1 = Ideogram4_6RMSNorm(hidden_size, eps=norm_eps)
        self.ffn_norm1 = Ideogram4_6RMSNorm(hidden_size, eps=norm_eps)
        self.attention_norm2 = Ideogram4_6RMSNorm(hidden_size, eps=norm_eps)
        self.ffn_norm2 = Ideogram4_6RMSNorm(hidden_size, eps=norm_eps)

        self.adaln_modulation = nn.Linear(adanln_dim, 4 * hidden_size, bias=True)

    def __call__(
        self,
        x: mx.array,
        attn_mask: mx.array | None,
        cos: mx.array,
        sin: mx.array,
        adaln_input: mx.array,
    ) -> mx.array:
        mod = self.adaln_modulation(adaln_input)
        scale_msa, gate_msa, scale_mlp, gate_mlp = mx.split(mod, 4, axis=-1)
        gate_msa = mx.tanh(gate_msa)
        gate_mlp = mx.tanh(gate_mlp)
        scale_msa = 1.0 + scale_msa
        scale_mlp = 1.0 + scale_mlp

        attn_out = self.attention(
            self.attention_norm1(x) * scale_msa,
            attn_mask=attn_mask,
            cos=cos,
            sin=sin,
        )
        x = x + gate_msa * self.attention_norm2(attn_out)
        x = x + gate_mlp * self.ffn_norm2(
            self.feed_forward(self.ffn_norm1(x) * scale_mlp)
        )
        return x


def _sinusoidal_embedding(t: mx.array, dim: int, scale: float = 1e4) -> mx.array:
    t = t.astype(mx.float32)
    half = dim // 2
    freq_step = math.log(scale) / float(half - 1)
    freq = mx.exp(mx.arange(half, dtype=mx.float32) * (-freq_step))
    emb = t[..., None] * freq
    return mx.concatenate((mx.sin(emb), mx.cos(emb)), axis=-1)


class Ideogram4_6EmbedScalar(nn.Module):
    def __init__(self, dim: int, input_range: tuple[float, float]) -> None:
        super().__init__()
        self.dim = dim
        self.range_min, self.range_max = input_range
        self.mlp_in = nn.Linear(dim, dim, bias=True)
        self.mlp_out = nn.Linear(dim, dim, bias=True)

    def __call__(self, x: mx.array) -> mx.array:
        x_f32 = x.astype(mx.float32)
        scaled = 1e4 * (x_f32 - self.range_min) / (self.range_max - self.range_min)
        emb = _sinusoidal_embedding(scaled, self.dim).astype(self.mlp_in.weight.dtype)
        return self.mlp_out(nn.silu(self.mlp_in(emb)))


class Ideogram4_6FinalLayer(nn.Module):
    def __init__(self, hidden_size: int, out_channels: int, adanln_dim: int) -> None:
        super().__init__()
        self.linear = nn.Linear(hidden_size, out_channels, bias=True)
        self.adaln_modulation = nn.Linear(adanln_dim, hidden_size, bias=True)

    def __call__(self, x: mx.array, c: mx.array) -> mx.array:
        scale = 1.0 + self.adaln_modulation(nn.silu(c))
        normed = mx.fast.layer_norm(x, weight=None, bias=None, eps=1e-6)
        return self.linear(normed * scale)


class Ideogram4_6Transformer(nn.Module):
    def __init__(self, config: Ideogram4_6Config) -> None:
        super().__init__()
        self.config = config
        head_dim = config.emb_dim // config.num_heads

        self.input_proj = nn.Linear(config.in_channels, config.emb_dim, bias=True)
        self.ref_latent_proj = nn.Linear(config.ref_in_channels, config.emb_dim, bias=True)
        self.llm_cond_norm = Ideogram4_6RMSNorm(config.llm_features_dim, eps=1e-6)
        self.llm_cond_proj = nn.Linear(config.llm_features_dim, config.emb_dim, bias=True)
        self.t_embedding = Ideogram4_6EmbedScalar(config.emb_dim, input_range=(0.0, 1.0))
        self.adaln_proj = nn.Linear(config.emb_dim, config.adanln_dim, bias=True)

        self.embed_image_indicator = nn.Embedding(2, config.emb_dim)
        self.reference_latent_indicator = nn.Embedding(2, config.emb_dim)

        self.rotary_emb = Ideogram4_6MRoPE(
            head_dim=head_dim,
            base=config.rope_theta,
            mrope_section=config.mrope_section,
        )

        self.layers = [
            Ideogram4_6TransformerBlock(
                hidden_size=config.emb_dim,
                intermediate_size=config.intermediate_size,
                num_heads=config.num_heads,
                norm_eps=config.norm_eps,
                adanln_dim=config.adanln_dim,
            )
            for _ in range(config.num_layers)
        ]

        self.final_layer = Ideogram4_6FinalLayer(
            hidden_size=config.emb_dim,
            out_channels=config.in_channels,
            adanln_dim=config.adanln_dim,
        )

    def encode_static_conditioning(
        self,
        *,
        llm_features: mx.array,
        ref_latents: mx.array,
        position_ids: mx.array,
        segment_ids: mx.array,
        indicator: mx.array,
        all_single_segment: bool = False,
    ) -> dict[str, mx.array | None]:
        """Precompute timestep-invariant embeddings, rotary angles, and masks once per generation."""
        param_dtype = self.input_proj.weight.dtype
        ind = indicator.astype(mx.int32)

        llm_token_mask = (ind == LLM_TOKEN_INDICATOR).astype(param_dtype)[..., None]
        output_image_mask = (ind == OUTPUT_IMAGE_INDICATOR).astype(param_dtype)[..., None]
        ref_latent_mask = (ind == INPUT_IMAGE_LATENT_INDICATOR).astype(param_dtype)[..., None]

        llm_feat = self.llm_cond_norm(llm_features.astype(param_dtype) * llm_token_mask)
        llm_feat = self.llm_cond_proj(llm_feat) * llm_token_mask

        ref_emb = self.ref_latent_proj(ref_latents.astype(param_dtype) * ref_latent_mask) * ref_latent_mask

        img_ind_emb = self.embed_image_indicator((ind == OUTPUT_IMAGE_INDICATOR).astype(mx.int32))
        ref_ind_emb = self.reference_latent_indicator(
            (ind == INPUT_IMAGE_LATENT_INDICATOR).astype(mx.int32)
        )
        static_h = llm_feat + ref_emb + img_ind_emb + ref_ind_emb

        cos, sin = self.rotary_emb(position_ids)
        cos = cos.astype(param_dtype)
        sin = sin.astype(param_dtype)

        if all_single_segment:
            attn_mask = None
        else:
            attn_mask = segment_ids[:, None, :, None] == segment_ids[:, None, None, :]

        return {
            "static_h": static_h,
            "output_image_mask": output_image_mask,
            "cos": cos,
            "sin": sin,
            "attn_mask": attn_mask,
        }

    def forward_with_static(
        self,
        *,
        x: mx.array,
        t: mx.array,
        static_cond: dict[str, mx.array | None],
    ) -> mx.array:
        param_dtype = self.input_proj.weight.dtype
        out_mask = static_cond["output_image_mask"]
        static_h = static_cond["static_h"]
        cos = static_cond["cos"]
        sin = static_cond["sin"]
        attn_mask = static_cond["attn_mask"]
        assert out_mask is not None and static_h is not None and cos is not None and sin is not None

        x_in = x.astype(param_dtype) * out_mask
        x_proj = self.input_proj(x_in) * out_mask

        t_cond = self.t_embedding(t.astype(param_dtype))
        if t.ndim == 1:
            t_cond = t_cond[:, None, :]
        adaln_input = nn.silu(self.adaln_proj(t_cond))

        h = x_proj + static_h
        for layer in self.layers:
            h = layer(h, attn_mask=attn_mask, cos=cos, sin=sin, adaln_input=adaln_input)
        out = self.final_layer(h, c=adaln_input)
        return out.astype(mx.float32)

    def __call__(
        self,
        *,
        llm_features: mx.array,
        x: mx.array,
        ref_latents: mx.array,
        t: mx.array,
        position_ids: mx.array,
        segment_ids: mx.array,
        indicator: mx.array,
        all_single_segment: bool = False,
    ) -> mx.array:
        static_cond = self.encode_static_conditioning(
            llm_features=llm_features,
            ref_latents=ref_latents,
            position_ids=position_ids,
            segment_ids=segment_ids,
            indicator=indicator,
            all_single_segment=all_single_segment,
        )
        return self.forward_with_static(x=x, t=t, static_cond=static_cond)

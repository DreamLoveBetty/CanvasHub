"""Pure MLX BF16 inference pipeline for Ideogram 4.6-dev (no PyTorch dependency)."""

from __future__ import annotations

import math
import statistics
import time
import warnings
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional, Sequence

import cv2
import mlx.core as mx
import numpy as np
from PIL import Image
from transformers import AutoTokenizer

from .dit import (
    INPUT_IMAGE_LATENT_INDICATOR,
    LLM_TOKEN_INDICATOR,
    OUTPUT_IMAGE_INDICATOR,
    Ideogram4_6Config,
    Ideogram4_6Transformer,
)
from .text_encoder import QWEN3_VL_ACTIVATION_LAYERS, Qwen3VLTextConfig, Qwen3VLTextModel
from .vae import AutoEncoder, AutoEncoderParams
from .weights import load_comfy_dit_weights, load_comfy_qwen3vl_text_weights, load_comfy_vae_weights

IMAGE_POSITION_OFFSET = 65536
SEQUENCE_PADDING_INDICATOR = -1

# Exact per-slot latent statistics matching ideogram4.latent_norm (patch_size=2, ae_channels=32 -> 128)
LATENT_SHIFT: tuple[float, ...] = (
    0.01984364, 0.10149707, 0.29689495, 0.27188619, -0.21445648, -0.15979549, 0.05021099, -0.15083604,
    -0.15360136, -0.20131799, 0.01922352, 0.0622626, 0.10140969, -0.06739428, 0.3758261, -0.233712,
    0.35164491, -0.02590912, -0.0271935, -0.10833897, -0.1476848, -0.01130957, -0.2298372, 0.23526423,
    -0.10893522, 0.11957631, 0.04047799, 0.3134589, -0.17225064, -0.18646109, -0.34691978, -0.03571246,
    0.02583857, 0.10190072, 0.28402294, 0.26952152, -0.21634675, -0.17938656, 0.04358909, -0.15007621,
    -0.1548502, -0.18971131, 0.02710861, 0.05609494, 0.10697846, -0.06854968, 0.38167698, -0.24269937,
    0.35705471, -0.03063305, -0.02946109, -0.11244286, -0.14336038, -0.01362137, -0.21863696, 0.23228983,
    -0.11739769, 0.11693044, 0.02563311, 0.31356594, -0.17420591, -0.19006285, -0.34905377, -0.04025005,
    0.01924137, 0.07652984, 0.2995608, 0.2628057, -0.22011674, -0.12715361, 0.04879879, -0.14075719,
    -0.15935895, -0.2123584, 0.01974813, 0.05523547, 0.10011992, -0.06428964, 0.37781868, -0.21491644,
    0.34254215, -0.03153528, -0.0310082, -0.10761415, -0.14730405, -0.02475182, -0.2285588, 0.2515081,
    -0.10445128, 0.12446, 0.07062869, 0.30880162, -0.18016875, -0.18869164, -0.34533499, -0.0129177,
    0.02578168, 0.07993659, 0.28642181, 0.26038408, -0.22459419, -0.14820155, 0.04059549, -0.14043529,
    -0.16111187, -0.2020305, 0.02602069, 0.04852717, 0.10432153, -0.06309942, 0.38402443, -0.22397003,
    0.34814481, -0.03774432, -0.03381438, -0.11245691, -0.14128767, -0.02853208, -0.21752016, 0.24872463,
    -0.11399775, 0.1222687, 0.05620835, 0.309178, -0.18065738, -0.19401479, -0.34495114, -0.01760592,
)

LATENT_SCALE: tuple[float, ...] = (
    1.63933691, 1.70204478, 1.73642566, 1.90004803, 1.6675316, 1.69059584, 1.56853198, 1.62314944,
    1.89106626, 1.58086668, 1.60822129, 1.60962993, 1.63322129, 1.56074359, 1.73419528, 1.7919265,
    1.64040632, 1.66802808, 1.60390303, 1.75480492, 1.63187587, 1.64334594, 1.61722884, 1.60146046,
    1.63459219, 1.55291476, 1.68771497, 1.68415657, 1.78966054, 1.66631641, 1.65626686, 1.65976433,
    1.63487607, 1.69513249, 1.72933756, 1.91310663, 1.67035057, 1.72286863, 1.56719251, 1.61934825,
    1.88628859, 1.56911539, 1.59455129, 1.60829869, 1.62470611, 1.56052853, 1.73677003, 1.77563606,
    1.63732541, 1.66370527, 1.59508952, 1.75153949, 1.63029275, 1.64517667, 1.61659342, 1.59722044,
    1.64103121, 1.5408531, 1.68610394, 1.67772755, 1.78998563, 1.66621713, 1.65458955, 1.66041308,
    1.64710857, 1.68163503, 1.74000294, 1.92784786, 1.67411194, 1.67395548, 1.57406532, 1.62199356,
    1.87618195, 1.5584375, 1.57438785, 1.61711053, 1.63094305, 1.55644029, 1.73124302, 1.80666627,
    1.6463621, 1.65932006, 1.60816188, 1.75682671, 1.64695873, 1.63121722, 1.61380832, 1.60478651,
    1.63396035, 1.53505068, 1.65534289, 1.67132281, 1.80317197, 1.6767314, 1.65700938, 1.68426259,
    1.65339716, 1.67540638, 1.73298504, 1.94067348, 1.67893609, 1.70635117, 1.5730906, 1.61928553,
    1.87148809, 1.56244866, 1.56697152, 1.61584394, 1.62759496, 1.55480378, 1.73484107, 1.79055143,
    1.64688773, 1.66121492, 1.60135887, 1.75254572, 1.64798332, 1.62989921, 1.61381592, 1.60792883,
    1.63939668, 1.53075757, 1.65371318, 1.66801185, 1.80029087, 1.67591476, 1.65655173, 1.68533454,
)

_NORM_DIST = statistics.NormalDist()


@dataclass(frozen=True)
class LogitNormalSchedule:
    mean: float
    std: float = 1.0
    logsnr_min: float = -15.0
    logsnr_max: float = 18.0

    def eval_scalar(self, t: float) -> float:
        t_min = 1.0 / (1.0 + math.exp(0.5 * self.logsnr_max))
        t_max = 1.0 / (1.0 + math.exp(0.5 * self.logsnr_min))
        if t <= 0.0:
            val = 1.0
        elif t >= 1.0:
            val = 0.0
        else:
            z = _NORM_DIST.inv_cdf(t)
            y = self.mean + self.std * z
            if y >= 0:
                expit = 1.0 / (1.0 + math.exp(-y))
            else:
                ey = math.exp(y)
                expit = ey / (1.0 + ey)
            val = 1.0 - expit
        val = max(t_min, min(t_max, val))
        # Match float32 rounding of PyTorch LogitNormalSchedule
        return float(np.float32(val))


def get_schedule_for_resolution(
    image_resolution: tuple[int, int],
    known_resolution: tuple[int, int] = (512, 512),
    known_mean: float = 1.25,
    std: float = 2.25,
    alpha: float = 0.25,
) -> LogitNormalSchedule:
    num_pixels = image_resolution[0] * image_resolution[1]
    known_pixels = known_resolution[0] * known_resolution[1]
    mean = known_mean + alpha * math.log(num_pixels / known_pixels)
    return LogitNormalSchedule(mean=mean, std=std)


def make_step_intervals(num_steps: int) -> list[float]:
    return [float(np.float32(i / num_steps)) for i in range(num_steps + 1)]


def diff_snapback(
    output: Image.Image,
    reference: Image.Image,
    mask: Image.Image | None = None,
    *,
    change_thr: float = 15.0,
    blur: float = 8.0,
    feather: float = 60.0,
    shade_match: bool = True,
) -> Image.Image:
    """Restore unchanged pixels from reference using Gaussian diff mask + LAB shade matching."""
    out = np.asarray(output.convert("RGB"), np.float32)
    ref_img = reference.convert("RGB")
    if ref_img.size != output.size:
        ref_img = ref_img.resize(output.size, Image.Resampling.LANCZOS)
    ref = np.asarray(ref_img, np.float32)

    d = np.abs(out - ref).mean(-1)
    if blur > 0:
        d = cv2.GaussianBlur(d, (0, 0), blur)
    core = d >= change_thr
    if mask is not None:
        m = mask.convert("L")
        if m.size != output.size:
            m = m.resize(output.size, Image.Resampling.NEAREST)
        core = core | (np.asarray(m) > 127)
    core_u8 = core.astype(np.uint8)

    if feather > 0:
        dist = cv2.distanceTransform(1 - core_u8, cv2.DIST_L2, 5)
        a = np.clip(1.0 - dist / feather, 0.0, 1.0)
        a = a * a * (3 - 2 * a)
    else:
        a = core_u8.astype(np.float32)

    if shade_match and core_u8.any():
        ksz = 2 * max(int(round(feather)), 1) + 1
        ring = cv2.dilate(
            core_u8, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (ksz, ksz))
        ).astype(bool) & ~core_u8.astype(bool)
        if ring.sum() > 50:
            lo_lab = cv2.cvtColor(out.astype(np.uint8).astype(np.float32) / 255.0, cv2.COLOR_RGB2LAB)
            lr_lab = cv2.cvtColor(ref.astype(np.uint8).astype(np.float32) / 255.0, cv2.COLOR_RGB2LAB)
            for c in range(3):
                lo_lab[..., c] += float(lr_lab[..., c][ring].mean() - lo_lab[..., c][ring].mean())
            rgb = cv2.cvtColor(lo_lab, cv2.COLOR_LAB2RGB)
            out = np.asarray((rgb.clip(0, 1) * 255).round().astype(np.uint8), np.float32)

    a = a[..., None]
    res = ref * (1 - a) + out * a
    return Image.fromarray(res.clip(0, 255).astype(np.uint8))


class GenerationCancelled(Exception):
    """Raised when an active generation is cancelled by caller."""


@dataclass
class Ideogram4_6PipelineConfig:
    patch_size: int = 2
    reference_patch_size: int = 4
    ae_scale_factor: int = 8
    max_text_tokens: int = 2048
    max_reference_tokens: int = 20480
    max_reference_pixels: int = 4096 * 4096
    min_image_side: int = 256
    max_image_side: int = 8192
    max_image_pixels: int = 4096 * 4096
    max_aspect_ratio: float = 6.0


class MlxIdeogram4_6Pipeline:
    """Pure MLX BF16 pipeline for Ideogram 4.6-dev (no step caching, 12-step default)."""

    def __init__(
        self,
        transformer: Ideogram4_6Transformer,
        text_encoder: Qwen3VLTextModel,
        tokenizer,
        autoencoder: AutoEncoder,
        config: Ideogram4_6PipelineConfig | None = None,
        dtype: mx.Dtype = mx.bfloat16,
    ) -> None:
        self.transformer = transformer
        self.text_encoder = text_encoder
        self.tokenizer = tokenizer
        self.autoencoder = autoencoder
        self.config = config or Ideogram4_6PipelineConfig()
        self.dtype = dtype
        self.latent_shift = mx.array(LATENT_SHIFT, dtype=mx.float32)
        self.latent_scale = mx.array(LATENT_SCALE, dtype=mx.float32)

    @classmethod
    def from_comfy_weights(
        cls,
        comfy_dir: str | Path,
        tokenizer_dir: str | Path,
        *,
        dtype: mx.Dtype = mx.bfloat16,
    ) -> tuple["MlxIdeogram4_6Pipeline", dict]:
        comfy_root = Path(comfy_dir)
        timings: dict = {}

        t0 = time.monotonic()
        dit_weights = load_comfy_dit_weights(
            comfy_root / "diffusion_models" / "ideogram_4.6_bf16.safetensors", out_dtype=dtype
        )
        transformer = Ideogram4_6Transformer(Ideogram4_6Config())
        transformer.load_weights(list(dit_weights.items()), strict=True)
        mx.eval(transformer.parameters())
        dit_count = len(dit_weights)
        del dit_weights
        timings["dit_load_seconds"] = round(time.monotonic() - t0, 3)
        timings["dit_tensors"] = dit_count

        t1 = time.monotonic()
        vae_weights = load_comfy_vae_weights(
            comfy_root / "vae" / "flux2-vae.safetensors", out_dtype=dtype
        )
        vae = AutoEncoder(AutoEncoderParams())
        vae.load_weights(list(vae_weights.items()), strict=True)
        mx.eval(vae.parameters())
        vae_count = len(vae_weights)
        del vae_weights
        timings["vae_load_seconds"] = round(time.monotonic() - t1, 3)
        timings["vae_tensors"] = vae_count

        t2 = time.monotonic()
        tokenizer = AutoTokenizer.from_pretrained(str(tokenizer_dir), local_files_only=True)
        te_weights, te_stats = load_comfy_qwen3vl_text_weights(
            comfy_root / "text_encoders" / "qwen3vl_8b_int8_convrot.safetensors", out_dtype=dtype
        )
        text_encoder = Qwen3VLTextModel(Qwen3VLTextConfig())
        text_encoder.load_weights(list(te_weights.items()), strict=True)
        mx.eval(text_encoder.parameters())
        te_count = len(te_weights)
        del te_weights
        timings["te_load_seconds"] = round(time.monotonic() - t2, 3)
        timings["te_tensors"] = te_count
        timings["te_dequant_stats"] = te_stats
        timings["total_load_seconds"] = round(
            timings["dit_load_seconds"] + timings["vae_load_seconds"] + timings["te_load_seconds"],
            3,
        )

        return cls(transformer, text_encoder, tokenizer, vae, dtype=dtype), timings

    @property
    def _ae_channels(self) -> int:
        return self.transformer.config.in_channels // (self.config.patch_size ** 2)

    @property
    def _reference_latent_dim(self) -> int:
        return self._ae_channels * (self.config.reference_patch_size ** 2)

    @property
    def _reference_pixels_per_side(self) -> int:
        return self.config.ae_scale_factor * self.config.reference_patch_size

    def _snap_reference_size(self, size: tuple[int, int]) -> tuple[int, int]:
        pps = self._reference_pixels_per_side
        w, h = size
        scale = min(1.0, (self.config.max_reference_pixels / float(w * h)) ** 0.5)
        nw = max(pps, int(w * scale) // pps * pps)
        nh = max(pps, int(h * scale) // pps * pps)
        return nw, nh

    def _tokenize(self, prompt: str, *, add_generation_prompt: bool) -> mx.array:
        text = f"<|im_start|>user\n{prompt}<|im_end|>\n"
        if add_generation_prompt:
            text += "<|im_start|>assistant\n"
        ids = self.tokenizer(text, add_special_tokens=False)["input_ids"]
        if len(ids) > self.config.max_text_tokens:
            raise ValueError(f"prompt has {len(ids)} tokens > {self.config.max_text_tokens}")
        return mx.array([ids], dtype=mx.int32)

    def _encode_reference_image(self, image: Image.Image) -> tuple[mx.array, tuple[int, int]]:
        image = image.convert("RGB")
        target_size = self._snap_reference_size(image.size)
        if target_size != image.size:
            warnings.warn(f"reference image {image.size} resized to {target_size}", stacklevel=3)
            image = image.resize(target_size, Image.Resampling.BICUBIC)

        arr = np.asarray(image, dtype=np.float32) / 127.5 - 1.0
        x = mx.array(arr[None, ...], dtype=self.dtype)  # NHWC (1, H, W, 3)

        ae_channels = self._ae_channels
        moments = self.autoencoder.encoder(x)
        z = moments[..., :ae_channels].astype(mx.float32)  # (1, H_l, W_l, 32)

        patch_size = self.config.patch_size
        _, latent_h, latent_w, _ = z.shape
        shift_tile = self.latent_shift.reshape(patch_size, patch_size, ae_channels)
        scale_tile = self.latent_scale.reshape(patch_size, patch_size, ae_channels)
        shift_full = mx.tile(shift_tile[None, ...], (1, latent_h // patch_size, latent_w // patch_size, 1))
        scale_full = mx.tile(scale_tile[None, ...], (1, latent_h // patch_size, latent_w // patch_size, 1))
        z = (z - shift_full) / scale_full

        rps = self.config.reference_patch_size
        grid_h = latent_h // rps
        grid_w = latent_w // rps
        z = z.reshape(1, grid_h, rps, grid_w, rps, ae_channels)
        z = z.transpose(0, 1, 3, 2, 4, 5).reshape(grid_h * grid_w, self._reference_latent_dim)
        mx.eval(z)
        return z, (grid_h, grid_w)

    def _reference_position_ids(
        self, grids: list[tuple[int, int]], start_position: int
    ) -> np.ndarray:
        blocks = []
        next_start = 0
        for gh, gw in grids:
            offset = next_start + 1
            h_idx = np.repeat(np.arange(gh, dtype=np.int32), gw)
            w_idx = np.tile(np.arange(gw, dtype=np.int32), gh)
            t_idx = np.zeros_like(h_idx)
            blocks.append(np.stack([t_idx, h_idx, w_idx], axis=1) + offset)
            next_start = offset + max(gh, gw)
        pos = np.concatenate(blocks, axis=0)
        return pos - int(pos.min()) + start_position

    def _decode(self, z: mx.array, *, grid_h: int, grid_w: int) -> Image.Image:
        patch_size = self.config.patch_size
        ae_channels = z.shape[-1] // (patch_size * patch_size)
        z = z.astype(mx.float32) * self.latent_scale + self.latent_shift
        z = z.reshape(1, grid_h, grid_w, patch_size, patch_size, ae_channels)
        # Convert packed (1, gh, gw, ph, pw, C) directly to NHWC (1, gh*ph, gw*pw, C)
        z = z.transpose(0, 1, 3, 2, 4, 5).reshape(
            1, grid_h * patch_size, grid_w * patch_size, ae_channels
        )
        decoded = self.autoencoder.decoder(z.astype(self.dtype))
        decoded = mx.clip(decoded.astype(mx.float32), -1.0, 1.0)
        decoded = mx.round((decoded + 1.0) * 127.5).astype(mx.uint8)
        mx.eval(decoded)
        arr = np.asarray(decoded[0])
        return Image.fromarray(arr)

    def generate(
        self,
        prompt: str,
        *,
        reference_images: Sequence[Image.Image] | None = None,
        height: int | None = None,
        width: int | None = None,
        num_steps: int = 12,
        mu: float = 1.25,
        std: float = 2.25,
        alpha: float = 0.25,
        seed: int = 0,
        snapback: bool = True,
        progress_callback: Callable[[float, str], None] | None = None,
        cancel_check: Callable[[], bool] | None = None,
    ) -> tuple[Image.Image, dict[str, float]]:
        def _check_cancel() -> None:
            if cancel_check is not None and cancel_check():
                raise GenerationCancelled("任务已取消")

        def _notify(ratio: float, stage: str) -> None:
            if progress_callback is not None:
                progress_callback(ratio, stage)

        refs = list(reference_images or [])
        output_size: tuple[int, int] | None = None
        if height is None and width is None:
            if not refs:
                raise ValueError("height and width are required when reference_images is empty")
            output_size = refs[0].size
            width, height = self._snap_reference_size(output_size)
        elif height is None or width is None:
            raise ValueError("pass both height and width, or neither")

        pps = self.config.patch_size * self.config.ae_scale_factor
        if height % pps != 0 or width % pps != 0:
            raise ValueError(f"height and width must be multiples of {pps}; got {width}x{height}")

        grid_h = height // pps
        grid_w = width // pps
        num_image_tokens = grid_h * grid_w

        _check_cancel()
        _notify(0.02, "文本编码")

        # 1. Text encoding (unpadded fast path -> mathematically equivalent to padded full sequence)
        t_te0 = time.monotonic()
        toks = self._tokenize(prompt, add_generation_prompt=not refs)
        num_text = toks.shape[1]
        text_feats = self.text_encoder.encode_unpadded_text(toks)
        mx.eval(text_feats)
        te_sec = round(time.monotonic() - t_te0, 3)

        _check_cancel()
        if refs:
            _notify(0.06, "编码参考图")

        # 2. Optional reference encoding
        t_ref0 = time.monotonic()
        ref_grids: list[tuple[int, int]] = []
        ref_lat_chunks: list[mx.array] = []
        for im in refs:
            _check_cancel()
            z_ref, gr = self._encode_reference_image(im)
            ref_lat_chunks.append(z_ref)
            ref_grids.append(gr)
        if ref_lat_chunks:
            ref_lat_cat = mx.concatenate(ref_lat_chunks, axis=0)
            num_ref = ref_lat_cat.shape[0]
        else:
            ref_lat_cat = None
            num_ref = 0
        ref_sec = round(time.monotonic() - t_ref0, 3)

        _check_cancel()

        # 3. Sequence packing for batch=1 with zero padding (all_single_segment=True!)
        cond_len = num_text + num_ref
        total_seq_len = cond_len + num_image_tokens
        latent_dim = self.transformer.config.in_channels

        llm_features = mx.zeros((1, total_seq_len, self.transformer.config.llm_features_dim), dtype=mx.float32)
        llm_features[:, :num_text, :] = text_feats

        ref_latents = mx.zeros((1, total_seq_len, self._reference_latent_dim), dtype=mx.float32)
        if ref_lat_cat is not None:
            ref_latents[:, num_text:cond_len, :] = ref_lat_cat[None, :, :]

        pos_np = np.zeros((1, total_seq_len, 3), dtype=np.int32)
        text_pos = np.arange(num_text, dtype=np.int32)
        pos_np[0, :num_text, :] = np.stack([text_pos, text_pos, text_pos], axis=1)
        if num_ref:
            pos_np[0, num_text:cond_len, :] = self._reference_position_ids(
                ref_grids, start_position=num_text
            )
        h_idx = np.repeat(np.arange(grid_h, dtype=np.int32), grid_w)
        w_idx = np.tile(np.arange(grid_w, dtype=np.int32), grid_h)
        t_idx = np.zeros_like(h_idx)
        pos_np[0, cond_len:, :] = np.stack([t_idx, h_idx, w_idx], axis=1) + IMAGE_POSITION_OFFSET
        position_ids = mx.array(pos_np, dtype=mx.int32)

        ind_np = np.full((1, total_seq_len), OUTPUT_IMAGE_INDICATOR, dtype=np.int32)
        ind_np[0, :num_text] = LLM_TOKEN_INDICATOR
        if num_ref:
            ind_np[0, num_text:cond_len] = INPUT_IMAGE_LATENT_INDICATOR
        indicator = mx.array(ind_np, dtype=mx.int32)
        segment_ids = mx.ones((1, total_seq_len), dtype=mx.int32)

        # 4. Precompute static DiT conditioning & run exact CFG-free Euler sampler
        t_dit0 = time.monotonic()
        static_cond = self.transformer.encode_static_conditioning(
            llm_features=llm_features,
            ref_latents=ref_latents,
            position_ids=position_ids,
            segment_ids=segment_ids,
            indicator=indicator,
            all_single_segment=True,
        )
        mx.eval(static_cond["static_h"], static_cond["cos"], static_cond["sin"])

        mx.random.seed(seed)
        z = mx.random.normal((1, num_image_tokens, latent_dim), dtype=mx.float32)
        cond_z_padding = mx.zeros((1, cond_len, latent_dim), dtype=mx.float32)

        schedule = get_schedule_for_resolution((height, width), known_mean=mu, std=std, alpha=alpha)
        intervals = make_step_intervals(num_steps)

        t_denoise0 = time.monotonic()
        for step_idx, i in enumerate(range(num_steps - 1, -1, -1), start=1):
            _check_cancel()
            t_val = schedule.eval_scalar(intervals[i + 1])
            s_val = schedule.eval_scalar(intervals[i])
            t_arr = mx.array([t_val], dtype=mx.float32)
            packed_z = mx.concatenate((cond_z_padding, z), axis=1)
            out = self.transformer.forward_with_static(
                x=packed_z, t=t_arr, static_cond=static_cond
            )
            v = out[:, cond_len:, :]
            z = z + v * (s_val - t_val)
            mx.eval(z)
            _notify(0.08 + 0.84 * (step_idx / max(num_steps, 1)), f"降噪 {step_idx}/{num_steps}")

        denoise_sec = round(time.monotonic() - t_denoise0, 3)
        dit_sec = round(time.monotonic() - t_dit0, 3)

        _check_cancel()
        _notify(0.94, "VAE 解码")

        # 5. VAE Decode & optional diff_snapback
        t_vae0 = time.monotonic()
        image = self._decode(z, grid_h=grid_h, grid_w=grid_w)
        if output_size is not None and output_size != (width, height):
            image = image.resize(output_size, Image.Resampling.BICUBIC)
        if snapback and refs and image.size == refs[0].size:
            _check_cancel()
            _notify(0.97, "Snapback 局部保真")
            image = diff_snapback(image, refs[0])
        vae_sec = round(time.monotonic() - t_vae0, 3)

        timings = {
            "text_encode_seconds": te_sec,
            "ref_encode_seconds": ref_sec,
            "denoise_seconds": denoise_sec,
            "dit_12step_seconds": dit_sec,
            "vae_decode_seconds": vae_sec,
            "total_image_seconds": round(te_sec + ref_sec + dit_sec + vae_sec, 3),
        }
        return image, timings

"""EasyColab MiniMax-H3 HTTP client and static model catalog.

No Canvas, database, or local storage dependency belongs in this module.
"""
from __future__ import annotations

import base64
import ipaddress
import json
import time
from typing import Any
from urllib.parse import quote, urljoin, urlparse

import requests


H3_FRAME_PRESETS = (
    {"value": 56, "label": "56 帧 · ~2.3 秒"},
    {"value": 73, "label": "73 帧 · ~3.0 秒"},
    {"value": 90, "label": "90 帧 · ~3.8 秒 (4s)"},
    {"value": 124, "label": "124 帧 · ~5.2 秒 (5s)"},
    {"value": 192, "label": "192 帧 · ~8.0 秒 (8s)"},
    {"value": 243, "label": "243 帧 · ~10.1 秒 (10s)"},
    {"value": 294, "label": "294 帧 · ~12.3 秒 (12s)"},
    {"value": 362, "label": "362 帧 · ~15.1 秒 (15s)"},
)

VIDEO_SIZE_PRESETS = (
    {"value": "1056x608", "label": "1056×608 · 16:9 H3 黄金画幅", "width": 1056, "height": 608},
    {"value": "832x480", "label": "832×480 · 16:9 横屏标准", "width": 832, "height": 480},
    {"value": "1280x720", "label": "1280×720 · 16:9 720P 高清", "width": 1280, "height": 720},
    {"value": "1344x768", "label": "1344×768 · 16:9 电影宽屏", "width": 1344, "height": 768},
    {"value": "480x832", "label": "480×832 · 9:16 竖屏标准", "width": 480, "height": 832},
    {"value": "608x1056", "label": "608×1056 · 9:16 H3 竖屏", "width": 608, "height": 1056},
    {"value": "720x1280", "label": "720×1280 · 9:16 720P 竖屏", "width": 720, "height": 1280},
    {"value": "640x640", "label": "640×640 · 1:1 方形", "width": 640, "height": 640},
)

IMAGE_SIZE_PRESETS = (
    {"value": "2048x2048", "label": "2048×2048 · 1:1 4MP 超清推荐", "width": 2048, "height": 2048},
    {"value": "2176x3840", "label": "2176×3840 · 9:16 8MP 竖版超清 (推荐高速)", "width": 2176, "height": 3840},
    {"value": "3840x2176", "label": "3840×2176 · 16:9 8MP 横版超清 (推荐高速)", "width": 3840, "height": 2176},
    {"value": "2496x3328", "label": "2496×3328 · 3:4 8MP 人像超清 (推荐高速)", "width": 2496, "height": 3328},
    {"value": "3328x2496", "label": "3328×2496 · 4:3 8MP 商业超清 (推荐高速)", "width": 3328, "height": 2496},
    {"value": "2880x2880", "label": "2880×2880 · 1:1 8MP 方形超清 (推荐高速)", "width": 2880, "height": 2880},
    {"value": "1536x2720", "label": "1536×2720 · 9:16 4MP 竖版快速", "width": 1536, "height": 2720},
    {"value": "2720x1536", "label": "2720×1536 · 16:9 4MP 横版快速", "width": 2720, "height": 1536},
    {"value": "4096x4096", "label": "4096×4096 · 1:1 16MP 原生 4K (耗时较长)", "width": 4096, "height": 4096},
    {"value": "5472x3072", "label": "5472×3072 · 16:9 16MP 电影 4K (耗时较长)", "width": 5472, "height": 3072},
    {"value": "3072x5472", "label": "3072×5472 · 9:16 16MP 竖版 4K (耗时较长)", "width": 3072, "height": 5472},
    {"value": "4736x3552", "label": "4736×3552 · 4:3 16MP 商业 4K (耗时较长)", "width": 4736, "height": 3552},
    {"value": "3552x4736", "label": "3552×4736 · 3:4 16MP 人像 4K (耗时较长)", "width": 3552, "height": 4736},
    {"value": "1344x768", "label": "1344×768 · 16:9 快速预览", "width": 1344, "height": 768},
    {"value": "1024x1024", "label": "1024×1024 · 1:1 快速预览", "width": 1024, "height": 1024},
)

MODEL_CATALOG: dict[str, dict[str, Any]] = {
    "minimax_h3_10eros_max": {
        "id": "minimax_h3_10eros_max",
        "kind": "video",
        "label": "10Eros-Max (H3 无限制 · 8 步)",
        "short_label": "10Eros-Max",
        "repo_id": "TenStrip/10Eros-Max",
        "summary": "8 步极速无限制音视频 + Spark-H3 自动稀疏加速，支持 1~9 张参考图 (<Picture 1..9>)、参考视频 (<Video 1>) 与声纹克隆 (<Audio 1>)",
        "default_mode": "multiref",
        "modes": [
            {
                "id": "multiref",
                "label": "多图 / 视频 / 声纹参考",
                "max_images": 9,
                "max_audios": 1,
                "max_videos": 1,
                "requires_media": True,
            },
            {"id": "fl2va", "label": "首尾帧生视频", "max_images": 2, "max_audios": 0, "max_videos": 0, "requires_media": True},
            {"id": "t2va", "label": "文生音视频", "max_images": 0, "max_audios": 0, "max_videos": 0, "requires_media": False},
        ],
        "defaults": {
            "width": 1056,
            "height": 608,
            "num_frames": 124,
            "num_inference_steps": 8,
            "fps": 24,
            "ref_image_size": "match",
            "keep_ref_video_audio": False,
            "seed": -1,
            "batch_count": 1,
        },
        "steps_range": {"min": 4, "max": 20, "step": 1, "fixed": False},
        "supports_audio_ref": True,
        "supports_video_ref": True,
        "supports_ref_image_size": True,
        "supports_corrector": False,
        "supports_tara": False,
        "supports_negative": True,
        "supports_soundscape": True,
        "size_presets": list(VIDEO_SIZE_PRESETS),
        "frame_presets": list(H3_FRAME_PRESETS),
    },
    "minimax_h3_ref2va_tara": {
        "id": "minimax_h3_ref2va_tara",
        "kind": "video",
        "label": "Ref2VA · TARA (动作迁移 · 8 步)",
        "short_label": "Ref2VA · TARA",
        "repo_id": "Alissonerdx/Minimax-H3-ComfyUI",
        "summary": "Ref2VA 主干 + TARA 时序对齐 (BFSNodes) + Motion LoRA (多图模式自动启用 Spark-H3 稀疏加速) · 连接参考动作视频 (<Video 1>) 与目标角色图 (<Picture 1>) 实现换人不丢动作",
        "default_mode": "motion_transfer",
        "modes": [
            {
                "id": "motion_transfer",
                "label": "视频动作复刻 (TARA)",
                "max_images": 9,
                "max_audios": 1,
                "max_videos": 1,
                "requires_media": True,
            },
            {
                "id": "multiref",
                "label": "多图 / 视频 / 声纹参考",
                "max_images": 9,
                "max_audios": 1,
                "max_videos": 1,
                "requires_media": True,
            },
        ],
        "defaults": {
            "width": 1056,
            "height": 608,
            "num_frames": 124,
            "num_inference_steps": 8,
            "fps": 24,
            "ref_image_size": "match",
            "tara_enabled": True,
            "tara_lora_strength": 1.0,
            "tara_strength": 2.0,
            "tara_window_seconds": 0.20,
            "tara_falloff_seconds": 0.25,
            "tara_max_penalty": 6.0,
            "keep_ref_video_audio": True,
            "seed": -1,
            "batch_count": 1,
        },
        "steps_range": {"min": 4, "max": 20, "step": 1, "fixed": False},
        "supports_audio_ref": True,
        "supports_video_ref": True,
        "supports_ref_image_size": True,
        "supports_corrector": False,
        "supports_tara": True,
        "supports_negative": True,
        "supports_soundscape": True,
        "size_presets": list(VIDEO_SIZE_PRESETS),
        "frame_presets": list(H3_FRAME_PRESETS),
    },
    "minimax_h3_sulphur3": {
        "id": "minimax_h3_sulphur3",
        "kind": "video",
        "label": "Sulphur-3 (H3 无限制 · 修正器)",
        "short_label": "Sulphur-3",
        "repo_id": "SulphurAI/Sulphur-3",
        "summary": "20 步满血无限制主干 + s3_corrector 速度残差修正器 + Spark-H3 自动稀疏加速，强化动作张力与画质",
        "default_mode": "t2va",
        "modes": [
            {"id": "t2va", "label": "文生有声视频", "max_images": 0, "max_audios": 0, "max_videos": 0, "requires_media": False},
            {"id": "fl2va", "label": "首尾帧生视频", "max_images": 2, "max_audios": 0, "max_videos": 0, "requires_media": True},
        ],
        "defaults": {
            "width": 1056,
            "height": 608,
            "num_frames": 124,
            "num_inference_steps": 20,
            "fps": 24,
            "corrector_enabled": True,
            "corrector_strength": 1.0,
            "corrector_budget_fraction": 0.5,
            "corrector_start_step": 0,
            "corrector_end_step": -1,
            "seed": -1,
            "batch_count": 1,
        },
        "steps_range": {"min": 8, "max": 40, "step": 1, "fixed": False},
        "supports_audio_ref": False,
        "supports_video_ref": False,
        "supports_ref_image_size": False,
        "supports_corrector": True,
        "supports_tara": False,
        "supports_negative": True,
        "supports_soundscape": True,
        "size_presets": list(VIDEO_SIZE_PRESETS),
        "frame_presets": list(H3_FRAME_PRESETS),
    },
    "minimax_h3_sulphur3_pih3": {
        "id": "minimax_h3_sulphur3_pih3",
        "kind": "video",
        "label": "Sulphur-3 · pi-H3 1.5 (无限制 · 4 步极速)",
        "short_label": "Sulphur-3 · pi-H3",
        "repo_id": "SulphurAI/Sulphur-3",
        "summary": "Sulphur-3 满血 BF16 无限制主干 + pi-H3 1.5 纯蒸馏 4 步 LoRA (503MB) + 原生视频 VAE + Spark-H3 稀疏加速 · 极速高清出片，支持文生与首尾帧",
        "default_mode": "t2va",
        "modes": [
            {"id": "t2va", "label": "文生有声视频", "max_images": 0, "max_audios": 0, "max_videos": 0, "requires_media": False},
            {"id": "fl2va", "label": "首尾帧生视频", "max_images": 2, "max_audios": 0, "max_videos": 0, "requires_media": True},
        ],
        "defaults": {
            "width": 1344,
            "height": 768,
            "num_frames": 124,
            "num_inference_steps": 4,
            "fps": 24,
            "seed": -1,
            "batch_count": 1,
        },
        "steps_range": {"min": 4, "max": 4, "step": 1, "fixed": True},
        "supports_audio_ref": False,
        "supports_video_ref": False,
        "supports_ref_image_size": False,
        "supports_corrector": False,
        "supports_tara": False,
        "supports_negative": False,
        "supports_soundscape": True,
        "size_presets": list(VIDEO_SIZE_PRESETS),
        "frame_presets": list(H3_FRAME_PRESETS),
    },
    "minimax_h3_triprism": {
        "id": "minimax_h3_triprism",
        "kind": "video",
        "label": "TriPRISM (H3 三融合 · BF16 · 8 步)",
        "short_label": "TriPRISM",
        "repo_id": "OliviaRossi/Minimax-H3-Sulphur3-10Erosmax-SingularityV2-TriPrism",
        "summary": "Sulphur-3 + 10Eros-Max + SingularityV2 三融合 BF16 (37.5GB) + DMAD/PDMD/Realism + Spark-H3 自动稀疏加速 · 8 步无限制音视频，支持多图参考 (<Picture 1..9>)、参考视频 (<Video 1>) 与声纹克隆 (<Audio 1>)",
        "default_mode": "t2va",
        "modes": [
            {"id": "t2va", "label": "文生音视频", "max_images": 0, "max_audios": 0, "max_videos": 0, "requires_media": False},
            {
                "id": "multiref",
                "label": "多图 / 视频 / 声纹参考",
                "max_images": 9,
                "max_audios": 1,
                "max_videos": 1,
                "requires_media": True,
            },
            {"id": "fl2va", "label": "首尾帧生视频", "max_images": 2, "max_audios": 0, "max_videos": 0, "requires_media": True},
        ],
        "defaults": {
            "width": 1056,
            "height": 608,
            "num_frames": 124,
            "num_inference_steps": 8,
            "fps": 24,
            "ref_image_size": "match",
            "keep_ref_video_audio": False,
            "seed": -1,
            "batch_count": 1,
        },
        "steps_range": {"min": 4, "max": 20, "step": 1, "fixed": False},
        "supports_audio_ref": True,
        "supports_video_ref": True,
        "supports_ref_image_size": True,
        "supports_corrector": False,
        "supports_tara": False,
        "supports_negative": True,
        "supports_soundscape": True,
        "size_presets": list(VIDEO_SIZE_PRESETS),
        "frame_presets": list(H3_FRAME_PRESETS),
    },
    "minimax_h3": {
        "id": "minimax_h3",
        "kind": "video",
        "label": "MiniMax-H3 (33B BF16 原生)",
        "short_label": "MiniMax-H3",
        "repo_id": "MiniMaxAI/MiniMax-H3",
        "summary": "官方 33B BF16 原生满血音视频模型，支持文生音视频与首尾帧过渡",
        "cloud_registration": {
            "repo_id": "MiniMaxAI/MiniMax-H3",
            "custom_name": "MiniMax-H3 (33B BF16 原生)",
            "include_pattern": "",
            "modality": "video_audio",
        },
        "default_mode": "t2va",
        "modes": [
            {"id": "t2va", "label": "文生音视频", "max_images": 0, "max_audios": 0, "max_videos": 0, "requires_media": False},
            {"id": "fl2va", "label": "首尾帧生视频", "max_images": 2, "max_audios": 0, "max_videos": 0, "requires_media": True},
        ],
        "defaults": {
            "width": 832,
            "height": 480,
            "num_frames": 124,
            "num_inference_steps": 35,
            "fps": 24,
            "seed": -1,
            "batch_count": 1,
        },
        "steps_range": {"min": 10, "max": 60, "step": 1, "fixed": False},
        "supports_audio_ref": False,
        "supports_video_ref": False,
        "supports_ref_image_size": False,
        "supports_corrector": False,
        "supports_tara": False,
        "supports_negative": True,
        "supports_soundscape": True,
        "size_presets": list(VIDEO_SIZE_PRESETS),
        "frame_presets": list(H3_FRAME_PRESETS),
    },
    "minimax_h3_image": {
        "id": "minimax_h3_image",
        "kind": "image",
        "label": "MiniMax-H3-Image (Pruned BF16 · 无限制 4K)",
        "short_label": "H3-Image 4K",
        "repo_id": "Comfy-Org/MiniMax-H3-Image",
        "summary": "ComfyUI 原生节点 · Pruned BF16 主干 (37.5GB) + Heretic 无审核 NVFP4 编码器 (14.6GB 共享) + FP16 VAE + 默认 KOOK 尘星写实 LoRA (~53.5GB 全驻显存) · 6 步 4K 文生图与 1~9 张参考图修图",
        "default_mode": "t2i",
        "modes": [
            {"id": "t2i", "label": "6 步原生 4K 文生图", "max_images": 0, "max_audios": 0, "max_videos": 0, "requires_media": False},
            {"id": "i2i_edit", "label": "多参考图指令修图", "max_images": 9, "max_audios": 0, "max_videos": 0, "requires_media": True},
        ],
        "defaults": {
            "width": 2048,
            "height": 2048,
            "num_inference_steps": 6,
            "seed": -1,
            "batch_count": 1,
            "lora_enabled": True,
            "lora_strength": 0.8,
        },
        "steps_range": {"min": 6, "max": 6, "step": 1, "fixed": True},
        "supports_audio_ref": False,
        "supports_video_ref": False,
        "supports_ref_image_size": False,
        "supports_corrector": False,
        "supports_tara": False,
        "supports_lora": True,
        "supports_negative": False,
        "supports_soundscape": False,
        "size_presets": list(IMAGE_SIZE_PRESETS),
        "frame_presets": [],
    },
    "kandinsky_image_sr": {
        "id": "kandinsky_image_sr",
        "kind": "image",
        "role": "upscale",
        "label": "Kandinsky ImageSR 2.0 (图像超分 · 2×/4×)",
        "short_label": "Kandinsky ImageSR 2.0",
        "repo_id": "PedroMarinhoDev/Kandinsky-SR-ComfyUI",
        "summary": "1 步扩散图像超分 · 支持 2× / 4× 放大与 creativity (0~8) 细节控制，支持 BF16 与 INT8 ConvRot，可与生成模型共驻显存",
        "default_mode": "i2i_edit",
        "modes": [
            {"id": "i2i_edit", "label": "图像超分", "max_images": 1, "max_audios": 0, "max_videos": 0, "requires_media": True},
        ],
        "defaults": {
            "scale": "2x",
            "precision": "bf16",
            "creativity": 4,
            "kernels": "fast",
            "tile_batch_size": 1,
            "seed": 42,
            "batch_count": 1,
        },
        "scale_options": ["2x", "4x"],
        "precision_options": [
            {"value": "bf16", "label": "BF16 原生画质 (8.6 GB)"},
            {"value": "int8", "label": "INT8 ConvRot 快速省显存 (4.9 GB)"},
        ],
        "supports_creativity": True,
        "supports_stitch": False,
        "supports_window_frames": False,
        "supports_color_fix": False,
    },
    "kandinsky_video_sr": {
        "id": "kandinsky_video_sr",
        "kind": "video",
        "role": "upscale",
        "label": "Kandinsky 6.0 VSR 2.0 (视频精修超分 · 2×/2.25×/4×)",
        "short_label": "Kandinsky VSR 2.0",
        "repo_id": "PedroMarinhoDev/Kandinsky-SR-ComfyUI",
        "summary": "2 步 π-Flow 蒸馏视频精修超分 · 皮肤/毛发微纹理细腻，支持 2× / 2.25× / 4× 与长视频滑窗，保留原音轨",
        "default_mode": "video_upscale",
        "modes": [
            {"id": "video_upscale", "label": "视频超分", "max_images": 0, "max_audios": 0, "max_videos": 1, "requires_media": True},
        ],
        "defaults": {
            "scale": "2x",
            "precision": "bf16",
            "stitch": "pixels",
            "kernels": "fast",
            "window_frames": 121,
            "encoder": "auto",
            "seed": 42,
            "batch_count": 1,
        },
        "scale_options": ["2x", "2.25x", "4x"],
        "precision_options": [
            {"value": "bf16", "label": "BF16 原生画质"},
            {"value": "int8", "label": "INT8 ConvRot 省显存"},
        ],
        "supports_creativity": False,
        "supports_stitch": True,
        "supports_window_frames": True,
        "supports_color_fix": False,
    },
    "recavsr_upscaler": {
        "id": "recavsr_upscaler",
        "kind": "video",
        "role": "upscale",
        "label": "ReCaVSR · Wan2.2-5B (极速流式视频超分 · 1.5×/2×/4×)",
        "short_label": "ReCaVSR 4K",
        "repo_id": "kopper/ReCaVSR",
        "summary": "Wan2.2-5B 1 步流式超分 + FlashDecoder · 4K 极速放大不爆显存，原生透传音轨与帧率",
        "default_mode": "video_upscale",
        "modes": [
            {"id": "video_upscale", "label": "极速流式视频超分", "max_images": 0, "max_audios": 0, "max_videos": 1, "requires_media": True},
        ],
        "defaults": {
            "scale": "2x",
            "precision": "bf16",
            "color_fix": "none",
            "kernels": "fast",
            "encoder": "auto",
            "seed": 42,
            "batch_count": 1,
        },
        "scale_options": ["1.5x", "2x", "4x"],
        "precision_options": [
            {"value": "bf16", "label": "BF16 满血主干"},
            {"value": "int8", "label": "INT8 ConvRot 提速 1.8×"},
        ],
        "supports_creativity": False,
        "supports_stitch": False,
        "supports_window_frames": False,
        "supports_color_fix": True,
    },
}


def static_catalog_models() -> dict[str, list[dict[str, Any]]]:
    models: dict[str, list[dict[str, Any]]] = {"image": [], "video": []}
    for spec in MODEL_CATALOG.values():
        if spec.get("role") == "upscale":
            continue
        models[spec["kind"]].append(json.loads(json.dumps(spec)))
    return models


def static_upscale_models() -> dict[str, list[dict[str, Any]]]:
    models: dict[str, list[dict[str, Any]]] = {"image": [], "video": []}
    for spec in MODEL_CATALOG.values():
        if spec.get("role") != "upscale":
            continue
        models[spec["kind"]].append(json.loads(json.dumps(spec)))
    return models


def snap_h3_frames(num_frames: Any) -> int:
    """Snap MiniMax-H3 frame count to the valid 17k + 5 grid (22..362)."""
    try:
        n = int(num_frames)
    except (TypeError, ValueError):
        n = 124
    n = max(22, min(362, n))
    k = max(1, min(21, round((n - 5) / 17.0)))
    return 17 * k + 5


def snap_multiple_of_32(value: Any, *, default: int, minimum: int, maximum: int) -> int:
    try:
        raw = int(value)
    except (TypeError, ValueError):
        raw = default
    clamped = max(minimum, min(maximum, raw))
    snapped = (clamped // 32) * 32
    return max(minimum, min(maximum, snapped))


def _is_blocked_metadata_host(hostname: str) -> bool:
    host = str(hostname or "").strip().strip("[]").rstrip(".").lower()
    if not host:
        return True
    if host in {"metadata", "metadata.google.internal", "metadata.goog", "instance-data"}:
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_link_local


def _validate_base_url(base_url: str) -> str:
    cleaned = str(base_url or "").strip().rstrip("/")
    parsed = urlparse(cleaned)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("Colab 云端服务地址必须是有效的 http:// 或 https:// 地址")
    if _is_blocked_metadata_host(parsed.hostname or ""):
        raise ValueError("不允许访问云元数据或链路本地地址")
    return cleaned


_DOWNLOAD_RETRYABLE_STATUS_CODES = frozenset({429, 500, 502, 503, 504, 520, 521, 522, 523, 524})
_DOWNLOAD_MAX_ATTEMPTS = 5
_DOWNLOAD_RETRY_BACKOFF_SECONDS = 1.5
_DOWNLOAD_MAX_BACKOFF_SECONDS = 12.0


class _RetryableDownloadError(RuntimeError):
    """Transient media download failure eligible for retry/resume."""


def _parse_content_range_total(header_value: str, expected_start: int) -> int | None:
    raw = str(header_value or "").strip()
    if not raw.lower().startswith("bytes "):
        return None
    spec = raw[6:].strip()
    if "/" not in spec or "-" not in spec:
        return None
    range_part, total_part = spec.split("/", 1)
    start_part, end_part = range_part.split("-", 1)
    try:
        start = int(start_part.strip())
        end = int(end_part.strip())
        total = int(total_part.strip())
    except ValueError:
        return None
    if start != expected_start or end < start or total <= end:
        return None
    return total


class EasyColabH3Client:
    """Thin HTTP client for EasyColab /minimax_api/* endpoints."""

    def __init__(self, base_url: str, password: str = "", *, timeout: int = 30):
        self.base_url = _validate_base_url(base_url)
        self.password = str(password or "").strip()
        self.timeout = max(5, int(timeout or 30))

    def _headers(self) -> dict[str, str]:
        headers = {"User-Agent": "CanvasHub-EasyColab-H3/1.0"}
        if self.password:
            token = base64.b64encode(f"easycolab:{self.password}".encode("utf-8")).decode("ascii")
            headers["Authorization"] = f"Basic {token}"
        return headers

    def _request_json(
        self,
        method: str,
        path: str,
        *,
        payload: dict[str, Any] | None = None,
        timeout: int | float | tuple[int | float, int | float] | None = None,
    ) -> dict[str, Any]:
        url = f"{self.base_url}{path}"
        headers = self._headers()
        kwargs: dict[str, Any] = {
            "headers": headers,
            "timeout": timeout or self.timeout,
            "allow_redirects": False,
        }
        if payload is not None:
            headers["Content-Type"] = "application/json"
            kwargs["json"] = payload
        try:
            response = requests.request(method, url, **kwargs)
        except (requests.exceptions.RequestException, TimeoutError) as exc:
            if "write operation timed out" in str(exc).lower():
                raise RuntimeError(
                    "上传参考素材到 Colab 云端超时（请求体积过大或当前网络/代理上行较慢），请检查代理或减少大体积素材后重试"
                ) from exc
            raise
        try:
            status_code = int(getattr(response, "status_code", 0) or 0)
            if status_code == 413:
                raise RuntimeError(
                    "Colab 云端隧道拒绝了过大请求（HTTP 413，超过单次上传体积上限），请减少参考素材数量或体积后重试"
                )
            if 300 <= status_code < 400:
                raise RuntimeError(f"Colab 云端拒绝重定向响应（HTTP {status_code}）")
            try:
                body = response.json()
            except (ValueError, requests.exceptions.JSONDecodeError) as exc:
                if response.status_code == 401:
                    raise RuntimeError("Colab 云端鉴权失败，请检查管理密码") from exc
                if response.status_code == 404 and "no interface is running" in (response.text or "").lower():
                    raise RuntimeError(
                        "Colab 云端隧道地址已失效或服务未运行（HTTP 404），请确认 Colab 云端正在运行，并在设置中清空固定服务地址以自动读取本机会话"
                    ) from exc
                raise RuntimeError(f"Colab 云端返回了非 JSON 响应（HTTP {response.status_code}）") from exc
            if response.status_code == 401:
                raise RuntimeError("Colab 云端鉴权失败，请检查管理密码")
            if not response.ok:
                detail = ""
                if isinstance(body, dict):
                    detail = str(body.get("detail") or body.get("message") or body.get("error") or "")[:300]
                raise RuntimeError(detail or f"Colab 云端请求失败（HTTP {response.status_code}）")
            if not isinstance(body, dict):
                raise RuntimeError("Colab 云端响应格式无效")
            return body
        finally:
            close_response = getattr(response, "close", None)
            if callable(close_response):
                close_response()

    def status(self, model_id: str | None = None, *, touch: bool = False) -> dict[str, Any]:
        params = []
        if model_id:
            params.append(f"model_id={quote(str(model_id), safe='')}")
        if touch:
            params.append("touch=1")
        query = f"?{'&'.join(params)}" if params else ""
        return self._request_json("GET", f"/minimax_api/status{query}", timeout=15)

    @staticmethod
    def _with_registration_fields(
        payload: dict[str, Any],
        *,
        repo_id: str = "",
        include_pattern: str = "",
        custom_name: str = "",
        modality: str = "auto",
    ) -> dict[str, Any]:
        repo = str(repo_id or "").strip()
        if repo:
            payload["repo_id"] = repo
            if include_pattern:
                payload["include_pattern"] = str(include_pattern).strip()
            if custom_name:
                payload["custom_name"] = str(custom_name).strip()
            if modality and modality != "auto":
                payload["modality"] = str(modality).strip()
        return payload

    def select_model(
        self,
        model_id: str,
        *,
        repo_id: str = "",
        include_pattern: str = "",
        custom_name: str = "",
        modality: str = "auto",
    ) -> dict[str, Any]:
        payload = self._with_registration_fields(
            {"model_id": model_id},
            repo_id=repo_id,
            include_pattern=include_pattern,
            custom_name=custom_name,
            modality=modality,
        )
        return self._request_json(
            "POST",
            "/minimax_api/select_model",
            payload=payload,
            timeout=30,
        )

    def load_model(
        self,
        model_id: str,
        *,
        precision_mode: str = "bf16",
        offload_mode: str = "disk",
        repo_id: str = "",
        include_pattern: str = "",
        custom_name: str = "",
        modality: str = "auto",
    ) -> dict[str, Any]:
        payload = self._with_registration_fields(
            {
                "model_id": model_id,
                "precision_mode": precision_mode,
                "offload_mode": offload_mode,
            },
            repo_id=repo_id,
            include_pattern=include_pattern,
            custom_name=custom_name,
            modality=modality,
        )
        return self._request_json(
            "POST",
            "/minimax_api/load_model",
            payload=payload,
            timeout=30,
        )

    def download_model(
        self,
        model_id: str,
        *,
        repo_id: str = "",
        include_pattern: str = "",
        custom_name: str = "",
        modality: str = "auto",
    ) -> dict[str, Any]:
        payload = self._with_registration_fields(
            {"model_id": model_id},
            repo_id=repo_id,
            include_pattern=include_pattern,
            custom_name=custom_name,
            modality=modality,
        )
        return self._request_json(
            "POST",
            "/minimax_api/download_model",
            payload=payload,
            timeout=30,
        )

    def unload_model(self, model_id: str = "") -> dict[str, Any]:
        return self._request_json(
            "POST",
            "/minimax_api/unload_model",
            payload={"model_id": str(model_id or "").strip()},
            timeout=30,
        )

    def generate(self, payload: dict[str, Any]) -> dict[str, Any]:
        if payload.get("ref_video_base64"):
            timeout: tuple[int, int] = (20, 240)
        elif payload.get("ref_images_base64") or payload.get("first_frame_base64") or payload.get("ref_audio_base64"):
            timeout = (20, 180)
        else:
            timeout = (20, 120)
        result = self._request_json("POST", "/minimax_api/generate", payload=payload, timeout=timeout)
        if result.get("status") == "failed" or not result.get("job_id") or result.get("job_id") == "none":
            raise RuntimeError(str(result.get("message") or "Colab 云端拒绝了生成请求")[:300])
        return result

    def job_status(self, job_id: str) -> dict[str, Any]:
        safe_id = quote(str(job_id or "").strip(), safe="")
        if not safe_id:
            raise ValueError("缺少 Colab 云端任务 ID")
        return self._request_json("GET", f"/minimax_api/job/{safe_id}", timeout=20)

    def cancel(self) -> dict[str, Any]:
        return self._request_json("POST", "/minimax_api/cancel", payload={}, timeout=20)

    def disconnect(self) -> dict[str, Any]:
        return self._request_json("POST", "/minimax_api/disconnect", payload={}, timeout=30)

    def _resolve_media_url(self, media_path_or_url: str) -> str:
        raw = str(media_path_or_url or "").strip()
        if not raw:
            raise ValueError("缺少 Colab 云端输出媒体路径")
        base_parsed = urlparse(self.base_url)
        if raw.startswith(("http://", "https://")):
            target = urlparse(raw)
            if target.scheme != base_parsed.scheme or target.netloc != base_parsed.netloc:
                raise RuntimeError("拒绝下载非当前 Colab 云端服务来源的媒体文件")
            return raw
        if not raw.startswith("/"):
            raw = f"/minimax_api/media/{quote(raw, safe='')}"
        return urljoin(self.base_url + "/", raw.lstrip("/"))

    def download_media(
        self,
        media_path_or_url: str,
        max_bytes: int,
        *,
        max_attempts: int = _DOWNLOAD_MAX_ATTEMPTS,
        retry_backoff: float = _DOWNLOAD_RETRY_BACKOFF_SECONDS,
    ) -> tuple[bytes, str, str]:
        url = self._resolve_media_url(media_path_or_url)
        attempts = max(1, int(max_attempts or 1))
        base_delay = max(
            0.0,
            float(_DOWNLOAD_RETRY_BACKOFF_SECONDS if retry_backoff is None else retry_backoff),
        )
        buffer = bytearray()
        expected_total: int | None = None
        etag = ""
        content_type = "application/octet-stream"
        can_resume = False

        for attempt in range(1, attempts + 1):
            req_headers = self._headers()
            if can_resume and len(buffer) > 0:
                req_headers["Range"] = f"bytes={len(buffer)}-"
                if etag:
                    req_headers["If-Range"] = etag

            try:
                with requests.get(
                    url,
                    headers=req_headers,
                    stream=True,
                    allow_redirects=False,
                    timeout=(15, 300),
                ) as response:
                    status = int(getattr(response, "status_code", 0) or 0)
                    if status == 401:
                        raise RuntimeError("Colab 云端鉴权失败，无法下载生成结果")
                    if 300 <= status < 400:
                        raise RuntimeError(f"Colab 云端拒绝重定向响应（HTTP {status}）")
                    if status == 416 and len(buffer) > 0:
                        buffer.clear()
                        expected_total = None
                        etag = ""
                        can_resume = False
                        raise _RetryableDownloadError("Colab 云端断点续传偏移无效（HTTP 416）")
                    if status in _DOWNLOAD_RETRYABLE_STATUS_CODES:
                        raise _RetryableDownloadError(f"Colab 云端媒体下载失败（HTTP {status}）")
                    if not response.ok:
                        raise RuntimeError(f"Colab 云端媒体下载失败（HTTP {status}）")

                    raw_headers = getattr(response, "headers", None) or {}
                    headers_ci = (
                        {str(k).lower(): v for k, v in raw_headers.items()}
                        if hasattr(raw_headers, "items")
                        else {}
                    )
                    encoding = str(headers_ci.get("content-encoding") or "").strip().lower()
                    raw_identity = encoding in {"", "identity"}
                    resp_etag = str(headers_ci.get("etag") or "").strip()
                    cl_raw = str(headers_ci.get("content-length") or "").strip()
                    cl_val = int(cl_raw) if cl_raw.isdigit() else None

                    if status == 206 and len(buffer) > 0:
                        cr_total = _parse_content_range_total(
                            str(headers_ci.get("content-range") or ""),
                            len(buffer),
                        )
                        if cr_total is None or (expected_total is not None and cr_total != expected_total):
                            buffer.clear()
                            expected_total = None
                            etag = ""
                            can_resume = False
                            raise _RetryableDownloadError("Colab 云端分片响应校验失败")
                        if cr_total > max_bytes:
                            raise RuntimeError("Colab 云端返回的媒体文件超过允许大小上限")
                        expected_total = cr_total
                        can_resume = raw_identity
                    else:
                        buffer.clear()
                        content_type = str(headers_ci.get("content-type") or "application/octet-stream")
                        etag = resp_etag
                        if raw_identity and cl_val is not None and cl_val > 0:
                            if cl_val > max_bytes:
                                raise RuntimeError("Colab 云端返回的媒体文件超过允许大小上限")
                            expected_total = cl_val
                            can_resume = True
                        else:
                            expected_total = None
                            can_resume = False

                    for chunk in response.iter_content(chunk_size=256 * 1024):
                        if not chunk:
                            continue
                        if len(buffer) + len(chunk) > max_bytes:
                            raise RuntimeError("Colab 云端返回的媒体文件超过允许大小上限")
                        buffer.extend(chunk)

                    if expected_total is not None and len(buffer) < expected_total:
                        raise _RetryableDownloadError(
                            f"Colab 云端媒体下载不完整（已接收 {len(buffer)}/{expected_total} 字节）"
                        )
                    if not buffer:
                        raise _RetryableDownloadError("Colab 云端返回了空的媒体文件")
                    return bytes(buffer), content_type, url
            except (_RetryableDownloadError, requests.RequestException, TimeoutError, OSError) as exc:
                if attempt < attempts:
                    delay = min(_DOWNLOAD_MAX_BACKOFF_SECONDS, base_delay * (2 ** (attempt - 1)))
                    if delay > 0:
                        time.sleep(delay)
                    continue
                if isinstance(exc, _RetryableDownloadError):
                    raise RuntimeError(str(exc)) from None
                raise RuntimeError(f"Colab 云端媒体下载失败（重试 {attempts} 次后仍中断）：{exc}") from exc

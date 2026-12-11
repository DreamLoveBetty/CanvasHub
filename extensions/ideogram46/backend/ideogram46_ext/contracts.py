"""Normalized contracts, limits, and options for Ideogram 4.6 MLX BF16."""
from __future__ import annotations

import math
import re
import secrets
from typing import Any

DOMAIN = "ideogram46"
TASK_TYPE = "ideogram46-image"
ENGINE = "ideogram46-mlx-bf16"
EVENT_PREFIX = "IDEOGRAM46_EVENT "
PRECISION = "bf16"

TERMINAL = frozenset((
    "succeeded",
    "succeeded_no_telegram",
    "telegram_failed",
    "failed",
    "canceled",
    "cancelled",
))

MAX_IMAGE_UPLOAD = 32 * 1024**2
MAX_REFERENCES = 4
MAX_PROMPT_CHARS = 12000
MIN_SIDE = 256
MAX_SIDE = 2048
SIDE_STEP = 16
MIN_STEPS = 4
MAX_STEPS = 30
DEFAULT_STEPS = 12
MIN_IMAGES = 1
MAX_IMAGES = 4
TIMEOUT_SECONDS = 2400
IDLE_SECONDS = 300

ASPECT_RATIOS = (
    "1:1",
    "4:5",
    "5:4",
    "3:4",
    "4:3",
    "2:3",
    "3:2",
    "9:16",
    "16:9",
    "custom",
)
_PRESET_RATIOS = tuple(r for r in ASPECT_RATIOS if r != "custom")
MAGIC_PROMPT_MODES = ("api", "off")
_UPLOAD_TOKEN_RE = re.compile(r"^[a-f0-9]{16,64}$")


def snap_side(value: Any, *, field_name: str = "尺寸") -> int:
    if isinstance(value, bool):
        raise ValueError(f"{field_name}参数无效")
    try:
        parsed = int(round(float(value)))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field_name}必须是整数") from exc
    if parsed < MIN_SIDE or parsed > MAX_SIDE:
        raise ValueError(f"{field_name}需在 {MIN_SIDE}–{MAX_SIDE} 之间")
    return max(MIN_SIDE, min(MAX_SIDE, round(parsed / SIDE_STEP) * SIDE_STEP))


def dimensions_for_ratio(ratio: str) -> tuple[int, int] | None:
    if ratio not in _PRESET_RATIOS:
        return None
    a_str, b_str = ratio.split(":", 1)
    a, b = int(a_str), int(b_str)
    area = 1024.0 * 1024.0
    w = snap_side(round(math.sqrt(area * a / b) / SIDE_STEP) * SIDE_STEP, field_name="宽度")
    h = snap_side(round((w * b / a) / SIDE_STEP) * SIDE_STEP, field_name="高度")
    return w, h


def aspect_ratio_from_size(width: int, height: int) -> str:
    for ratio in _PRESET_RATIOS:
        dims = dimensions_for_ratio(ratio)
        if dims == (width, height):
            return ratio
    for ratio in _PRESET_RATIOS:
        a_str, b_str = ratio.split(":", 1)
        if abs((width / height) - (int(a_str) / int(b_str))) < 0.015:
            return ratio
    return "custom"


def lowest_terms_aspect(width: int, height: int) -> str:
    if width <= 0 or height <= 0:
        raise ValueError(f"参考图尺寸无效: {width}x{height}")
    if width > 6 * height:
        return "6:1"
    if height > 6 * width:
        return "1:6"
    divisor = math.gcd(width, height) or 1
    return f"{width // divisor}:{height // divisor}"


def normalize_seed(raw_seed: Any) -> int:
    if raw_seed in (None, "", "random"):
        return secrets.randbelow(2**31)
    if isinstance(raw_seed, bool):
        raise ValueError("Seed 参数无效")
    try:
        parsed = int(str(raw_seed).strip(), 10)
    except (TypeError, ValueError) as exc:
        raise ValueError("Seed 必须为非负整数") from exc
    if parsed < 0 or parsed >= 2**32:
        raise ValueError("Seed 需在 0–4294967295 之间")
    return parsed


def normalize_magic_prompt_mode(raw: Any) -> str:
    value = str(raw if raw is not None else "api").strip().lower()
    if value not in MAGIC_PROMPT_MODES:
        raise ValueError(f"不支持的 Magic Prompt 模式：{value}")
    return value


def normalize_job(body: Any) -> dict[str, Any]:
    if not isinstance(body, dict):
        raise ValueError("请求体必须是对象")

    prompt = str(body.get("prompt") or "").strip()
    if not prompt:
        raise ValueError("缺少提示词")
    if len(prompt) > MAX_PROMPT_CHARS:
        raise ValueError(f"提示词长度不能超过 {MAX_PROMPT_CHARS} 个字符")

    raw_tokens = body.get("reference_upload_tokens")
    if raw_tokens is None:
        raw_tokens = []
    if not isinstance(raw_tokens, list):
        raise ValueError("参考图 token 列表格式无效")
    tokens: list[str] = []
    for item in raw_tokens:
        token = str(item or "").strip()
        if not _UPLOAD_TOKEN_RE.fullmatch(token):
            raise ValueError("参考图 upload_token 无效")
        tokens.append(token)
    if len(tokens) > MAX_REFERENCES:
        raise ValueError(f"最多支持 {MAX_REFERENCES} 张参考图")

    mode = "edit" if tokens else "text"

    raw_ratio = str(body.get("aspect_ratio") or "").strip()
    if body.get("width") is None and body.get("height") is None and raw_ratio in _PRESET_RATIOS:
        dims = dimensions_for_ratio(raw_ratio)
        assert dims is not None
        width, height = dims
    else:
        width = snap_side(body.get("width") if body.get("width") is not None else 1024, field_name="宽度")
        height = snap_side(body.get("height") if body.get("height") is not None else 1024, field_name="高度")
    aspect_ratio = raw_ratio if raw_ratio in _PRESET_RATIOS else aspect_ratio_from_size(width, height)

    raw_steps = body.get("steps", DEFAULT_STEPS)
    if isinstance(raw_steps, bool):
        raise ValueError("步数参数无效")
    try:
        steps = int(raw_steps)
    except (TypeError, ValueError) as exc:
        raise ValueError("步数必须是整数") from exc
    if steps < MIN_STEPS or steps > MAX_STEPS:
        raise ValueError(f"采样步数需在 {MIN_STEPS}–{MAX_STEPS} 之间")

    raw_count = body.get("image_count", 1)
    if isinstance(raw_count, bool):
        raise ValueError("生成张数参数无效")
    try:
        image_count = int(raw_count)
    except (TypeError, ValueError) as exc:
        raise ValueError("生成张数必须是整数") from exc
    if image_count < MIN_IMAGES or image_count > MAX_IMAGES:
        raise ValueError(f"生成张数需在 {MIN_IMAGES}–{MAX_IMAGES} 之间")

    raw_seed = body.get("seed")
    seed_is_random = raw_seed in (None, "", "random")
    seed = normalize_seed(raw_seed)

    magic_prompt_mode = normalize_magic_prompt_mode(body.get("magic_prompt_mode", "api"))
    snapback = body.get("snapback", True) is not False
    telegram_enabled = body.get("telegram_enabled") is True

    return {
        "prompt": prompt,
        "mode": mode,
        "width": width,
        "height": height,
        "aspect_ratio": aspect_ratio,
        "steps": steps,
        "image_count": image_count,
        "seed": seed,
        "seed_mode": "random" if seed_is_random else "fixed",
        "magic_prompt_mode": magic_prompt_mode,
        "snapback": snapback if mode == "edit" else False,
        "telegram_enabled": telegram_enabled,
        "reference_upload_tokens": tokens,
    }

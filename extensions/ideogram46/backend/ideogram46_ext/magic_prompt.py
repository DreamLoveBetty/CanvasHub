"""Magic Prompt expansion for Ideogram 4.6 backed by CanvasHub's shared LLM API."""
from __future__ import annotations

import base64
import io
import json
from pathlib import Path
import re
import time
from typing import Any, Callable, Sequence

from PIL import Image

from .contracts import lowest_terms_aspect

TEXT_TO_IMAGE_BRIEF = "text_to_image_brief"
TEXT_TO_IMAGE_CAPTION = "text_to_image_caption"
IMAGE_TO_IMAGE = "image_to_image"
SYSTEM_PROMPT_KEYS = (TEXT_TO_IMAGE_BRIEF, TEXT_TO_IMAGE_CAPTION, IMAGE_TO_IMAGE)

SYSTEM_PROMPTS_PATH = Path(__file__).with_name("system_prompts.json")

REFERENCE_MAX_SIDE_PX = 1024
REFERENCE_JPEG_QUALITY = 90

ELEMENT_KEY_ORDER_OBJ = ("type", "bbox", "desc", "color_palette")
ELEMENT_KEY_ORDER_TEXT = ("type", "bbox", "text", "desc", "color_palette")
INSTRUCTION_CAPTION_KEY_ORDER = (
    "high_level_instruction",
    "content_change_instructions",
    "content_that_stay_the_same",
    "style_change_instructions",
    "style_that_stay_the_same",
)
INSTRUCTION_ENTRY_KEY_ORDER = ("type", "desc")
NON_ASCII_UNICODE_ESCAPE_RE = re.compile(
    r"\\u(?:00[89a-fA-F][0-9a-fA-F]|0[1-9a-fA-F][0-9a-fA-F]{2}|[1-9a-fA-F][0-9a-fA-F]{3})"
)


def load_system_prompts(path: Path = SYSTEM_PROMPTS_PATH) -> dict[str, str]:
    stored = json.loads(Path(path).read_text(encoding="utf-8"))
    missing = [key for key in SYSTEM_PROMPT_KEYS if key not in stored]
    if missing:
        raise ValueError(f"{path} missing system prompt keys: {missing}")
    return {key: str(stored[key]["text"]) for key in SYSTEM_PROMPT_KEYS}


def _strip_code_fences(text: str) -> str:
    cleaned = str(text or "").strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        cleaned = "\n".join(lines).strip()
    return cleaned


def _extract_json_object(raw: Any) -> dict[str, Any]:
    text = _strip_code_fences(str(raw or ""))
    if not text:
        raise ValueError("LLM 返回为空")
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    decoder = json.JSONDecoder()
    for match in re.finditer(r"\{", text):
        try:
            obj, _ = decoder.raw_decode(text[match.start() :])
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            return obj
    raise ValueError(f"未能解析有效 JSON 对象：{text[:240]}")


def _shrink_reference_jpeg_data_url(image_path: str | Path) -> tuple[str, tuple[int, int]]:
    with Image.open(image_path) as im:
        im_rgb = im.convert("RGB")
        orig_size = im_rgb.size
        if max(im_rgb.size) > REFERENCE_MAX_SIDE_PX:
            im_rgb.thumbnail((REFERENCE_MAX_SIDE_PX, REFERENCE_MAX_SIDE_PX), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        im_rgb.save(buf, format="JPEG", quality=REFERENCE_JPEG_QUALITY)
        encoded = base64.b64encode(buf.getvalue()).decode("ascii")
        return f"data:image/jpeg;base64,{encoded}", orig_size


def _parse_brief_object(raw: str) -> str:
    obj = _extract_json_object(raw)
    brief = obj.get("prompt")
    if not isinstance(brief, str) or not brief.strip():
        raise ValueError("Brief JSON 缺少非空 prompt 字符串")
    return brief.strip()


def _normalize_t2i_caption_object(raw: str) -> str:
    obj = _extract_json_object(raw)
    comp = obj.get("compositional_deconstruction")
    if not isinstance(comp, dict):
        raise ValueError("Caption JSON 缺少 compositional_deconstruction 对象")
    obj.pop("aspect_ratio", None)
    elements = comp.get("elements")
    if isinstance(elements, list):
        known = [*ELEMENT_KEY_ORDER_TEXT, *ELEMENT_KEY_ORDER_OBJ]
        normalized_elements = []
        for el in elements:
            if not isinstance(el, dict):
                normalized_elements.append(el)
                continue
            cleaned = {k: v for k, v in el.items() if k != "bbox"}
            normalized_elements.append({k: cleaned[k] for k in [*known, *cleaned] if k in cleaned})
        comp["elements"] = normalized_elements
    result = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
    issues = verify_caption_schema(result)
    if issues:
        raise ValueError("; ".join(issues))
    return result


def _normalize_i2i_caption_object(raw: str) -> str:
    obj = _extract_json_object(raw)
    caption = obj.get("instruction_caption")
    if not isinstance(caption, dict) and isinstance(obj.get("high_level_instruction"), str):
        # Allow external LLMs that emit the 5 instruction_caption keys at top-level.
        caption = {k: obj[k] for k in INSTRUCTION_CAPTION_KEY_ORDER if k in obj}
    if not isinstance(caption, dict) or not str(caption.get("high_level_instruction") or "").strip():
        raise ValueError("Edit JSON 缺少 instruction_caption.high_level_instruction")

    ordered: dict[str, Any] = {}
    for key in INSTRUCTION_CAPTION_KEY_ORDER:
        if key not in caption:
            continue
        val = caption[key]
        if isinstance(val, list):
            val = [
                {k: entry[k] for k in INSTRUCTION_ENTRY_KEY_ORDER if k in entry}
                if isinstance(entry, dict)
                else entry
                for entry in val
            ]
        ordered[key] = val
    result = json.dumps({"instruction_caption": ordered}, ensure_ascii=False, separators=(",", ":"))
    issues = verify_caption_schema(result)
    if issues:
        raise ValueError("; ".join(issues))
    return result


def verify_caption_schema(raw_text: str) -> list[str]:
    issues: list[str] = []
    if NON_ASCII_UNICODE_ESCAPE_RE.search(raw_text):
        issues.append("包含转义 unicode 序列，应使用 ensure_ascii=False")
    try:
        obj = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        return [f"JSON 无效：{exc}"]
    if not isinstance(obj, dict):
        return ["根节点必须是 JSON 对象"]
    if "instruction_caption" in obj:
        ic = obj["instruction_caption"]
        if not isinstance(ic, dict) or not str(ic.get("high_level_instruction") or "").strip():
            issues.append("instruction_caption 缺少 high_level_instruction")
        return issues
    if not isinstance(obj.get("compositional_deconstruction"), dict):
        issues.append("缺少顶层 compositional_deconstruction 对象")
    return issues


class CanvasMagicPrompt:
    """Magic Prompt compiler reusing CanvasHub's call_prompt_model service."""

    def __init__(
        self,
        call_prompt_model: Callable[..., dict[str, Any]] | None,
        *,
        prompts_path: Path = SYSTEM_PROMPTS_PATH,
    ) -> None:
        self._call_prompt_model = call_prompt_model
        self.system_prompts = load_system_prompts(prompts_path)

    def _call_with_retry(
        self,
        user_prompt: str,
        system_prompt: str,
        parser: Callable[[str], str],
        *,
        images: list[str] | None = None,
        error_label: str,
        cancelled: Callable[[], bool] | None = None,
    ) -> tuple[str, dict[str, Any]]:
        if not callable(self._call_prompt_model):
            raise RuntimeError("画布 LLM 提示词服务不可用")
        last_exc: Exception | None = None
        prompt_to_send = user_prompt
        for attempt in range(2):
            if cancelled and cancelled():
                raise RuntimeError("Magic Prompt 已取消")
            reply = self._call_prompt_model(
                prompt_to_send,
                system_prompt,
                images=images,
                error_label=error_label,
            )
            raw_text = str(reply.get("text") or "").strip()
            try:
                parsed = parser(raw_text)
                return parsed, reply
            except Exception as exc:
                last_exc = exc
                if attempt == 0:
                    prompt_to_send = (
                        f"{user_prompt}\n\n"
                        f"PREVIOUS OUTPUT FAILED VALIDATION ({exc}). "
                        "Reply with ONE strict raw JSON object matching the required schema only — no markdown fences or extra commentary."
                    )
        raise RuntimeError(f"{error_label} 输出格式校验失败：{last_exc}")

    def expand(
        self,
        prompt: str,
        *,
        aspect_ratio: str = "1:1",
        reference_paths: Sequence[str | Path] | None = None,
        cancelled: Callable[[], bool] | None = None,
    ) -> dict[str, Any]:
        started = time.monotonic()
        refs = list(reference_paths or [])
        warnings: list[str] = []

        if refs:
            ref_urls: list[str] = []
            ratio_lines: list[str] = []
            for idx, ref_path in enumerate(refs, start=1):
                url, (w, h) = _shrink_reference_jpeg_data_url(ref_path)
                ref_urls.append(url)
                ratio_lines.append(f"  image {idx}: {lowest_terms_aspect(w, h)}")
            user_text = (
                "REFERENCE IMAGE ASPECT RATIOS:\n"
                + "\n".join(ratio_lines)
                + "\n\nUSER PROMPT:\n"
                + prompt
            )
            caption, reply = self._call_with_retry(
                user_text,
                self.system_prompts[IMAGE_TO_IMAGE],
                _normalize_i2i_caption_object,
                images=ref_urls,
                error_label="Ideogram Magic Prompt 编辑扩写",
                cancelled=cancelled,
            )
            for item in reply.get("warnings") or []:
                if item and item not in warnings:
                    warnings.append(str(item))
            return {
                "caption": caption,
                "brief": None,
                "mode": "i2i_api",
                "provider": str(reply.get("provider") or ""),
                "model": str(reply.get("model") or ""),
                "fallback": str(reply.get("fallback") or ""),
                "warnings": warnings,
                "elapsed_seconds": round(time.monotonic() - started, 3),
                "schema_issues": verify_caption_schema(caption),
            }

        ar_text = aspect_ratio if aspect_ratio and aspect_ratio != "custom" else "auto"
        brief_turn = f"Aspect ratio: {ar_text}\nPrompt: {prompt}"
        brief, brief_reply = self._call_with_retry(
            brief_turn,
            self.system_prompts[TEXT_TO_IMAGE_BRIEF],
            _parse_brief_object,
            error_label="Ideogram Magic Prompt Brief",
            cancelled=cancelled,
        )
        caption_turn = f"Aspect ratio: {ar_text}\nPrompt: {brief}"
        caption, caption_reply = self._call_with_retry(
            caption_turn,
            self.system_prompts[TEXT_TO_IMAGE_CAPTION],
            _normalize_t2i_caption_object,
            error_label="Ideogram Magic Prompt Caption",
            cancelled=cancelled,
        )
        for rep in (brief_reply, caption_reply):
            for item in rep.get("warnings") or []:
                if item and item not in warnings:
                    warnings.append(str(item))
        return {
            "caption": caption,
            "brief": brief,
            "mode": "t2i_api",
            "provider": str(caption_reply.get("provider") or brief_reply.get("provider") or ""),
            "model": str(caption_reply.get("model") or brief_reply.get("model") or ""),
            "fallback": str(caption_reply.get("fallback") or brief_reply.get("fallback") or ""),
            "warnings": warnings,
            "elapsed_seconds": round(time.monotonic() - started, 3),
            "schema_issues": verify_caption_schema(caption),
        }

"""EasyColab MiniMax-H3 task orchestration: validation, upload staging, polling and archiving."""
from __future__ import annotations

import base64
import io
import json
import mimetypes
import os
import posixpath
import re
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests

from ..provider_easycolab_h3 import (
    MODEL_CATALOG,
    EasyColabH3Client,
    snap_h3_frames,
    snap_multiple_of_32,
    static_catalog_models,
    static_upscale_models,
)
from ..storage_paths import write_obsidian_prompt_sidecar
from ..video_edit.media import locate as locate_media_tool


TASK_TYPES = {"image": "easycolab-h3-image", "video": "easycolab-h3-video"}
TERMINAL = {"succeeded", "succeeded_no_telegram", "failed", "telegram_failed", "canceled"}
MAX_UPLOAD = 200 * 1024 * 1024
MAX_STAGED_TOTAL_BYTES = 450 * 1024 * 1024
MAX_OUTPUT = {"image": 128 * 1024 * 1024, "video": 1024 * 1024 * 1024}
_REF_IMAGE_MAX_DIM = 2048
_REF_IMAGE_REENCODE_THRESHOLD_BYTES = 512 * 1024
_REF_IMAGE_JPEG_QUALITY = 92


def _optimize_reference_image_for_transport(
    raw: bytes,
    *,
    max_dim: int = _REF_IMAGE_MAX_DIM,
    reencode_threshold_bytes: int = _REF_IMAGE_REENCODE_THRESHOLD_BYTES,
    jpeg_quality: int = _REF_IMAGE_JPEG_QUALITY,
) -> bytes:
    """Downscale/re-encode oversized reference images to keep JSON payloads fast over Colab tunnels."""
    if not raw:
        return raw
    try:
        from PIL import Image, ImageOps
    except Exception:
        return raw
    try:
        with Image.open(io.BytesIO(raw)) as opened:
            im = ImageOps.exif_transpose(opened)
            w, h = im.size
            needs_resize = max(w, h) > max_dim
            if not needs_resize and len(raw) <= reencode_threshold_bytes:
                return raw
            if im.mode in {"RGBA", "LA", "PA"} or (im.mode == "P" and "transparency" in im.info):
                rgba = im.convert("RGBA")
                canvas = Image.new("RGB", rgba.size, (255, 255, 255))
                canvas.paste(rgba, mask=rgba.getchannel("A"))
                im = canvas
            elif im.mode != "RGB":
                im = im.convert("RGB")
            if needs_resize:
                im.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
            out = io.BytesIO()
            im.save(out, format="JPEG", quality=jpeg_quality, subsampling=0)
            encoded = out.getvalue()
        if encoded and (needs_resize or len(encoded) < len(raw)):
            return encoded
    except Exception:
        return raw
    return raw

_PROGRESS_BAR_MARKER = "─── 实时下载/采样进度流 ───"
_DOWNLOAD_SPEED_RE = re.compile(r"(\d+(?:\.\d+)?\s*[KMGT]?i?B/s)", re.IGNORECASE)
_CONSOLE_DL_BAR_RE = re.compile(
    r"^(?P<name>[^:\r\n]+?):\s*(?P<pct>\d{1,3})%\|[^|]*\|\s*"
    r"(?P<done>[\d.]+\s*(?:[KMGT](?:i?B)?|B))\s*/\s*(?P<total>[\d.]+\s*(?:[KMGT](?:i?B)?|B))\s*"
    r"\[(?P<bracket>[^\]]*)\]",
    re.IGNORECASE,
)
_ETA_IN_BRACKET_RE = re.compile(r"<([0-9:?hms]+)")
_STEP_TOKEN_RE = re.compile(r"(\[\d+/\d+\])")
_WEIGHT_FILE_TOKEN_RE = re.compile(r"([A-Za-z0-9._-]+\.(?:safetensors|bin|gguf|pt|pth|onnx))", re.IGNORECASE)


def extract_console_download_telemetry(console_lines: Any, task_message: str = "") -> dict[str, str]:
    """Parse latest download bar speed/bytes/ETA from Colab console_lines."""
    if not isinstance(console_lines, (list, tuple)):
        return {}
    lines = [str(line or "").strip() for line in console_lines if str(line or "").strip()]
    if not lines:
        return {}

    tail = lines
    for idx in range(len(lines) - 1, -1, -1):
        if _PROGRESS_BAR_MARKER in lines[idx]:
            tail = lines[idx + 1 :]
            break

    msg_lower = str(task_message or "").lower()

    # Prefer matches whose filename appears in task_message; otherwise latest bar overall.
    def _best(candidates: list[str]) -> dict[str, str]:
        matched: dict[str, str] = {}
        latest: dict[str, str] = {}
        for ln in candidates:
            m = _CONSOLE_DL_BAR_RE.match(ln)
            if not m:
                continue
            bracket = m.group("bracket") or ""
            sp = _DOWNLOAD_SPEED_RE.search(bracket)
            if not sp:
                continue
            raw_name = (m.group("name") or "").strip()
            base_name = posixpath.basename(raw_name.replace("\\", "/")) or raw_name
            eta_m = _ETA_IN_BRACKET_RE.search(bracket)
            eta = eta_m.group(1) if eta_m else ""
            if "?" in eta:
                eta = ""
            entry = {
                "filename": base_name,
                "pct": m.group("pct"),
                "done": m.group("done"),
                "total": m.group("total"),
                "speed": sp.group(1).strip(),
                "eta": eta,
            }
            latest = entry
            if msg_lower and (base_name.lower() in msg_lower or raw_name.lower() in msg_lower):
                matched = entry
        return matched or latest

    return _best(tail) or (_best(lines) if tail is not lines else {})


def enrich_download_status_message(task_message: str, console_lines: Any = None) -> tuple[str, str]:
    """Ensure active download message includes real-time speed when available."""
    clean_msg = str(task_message or "").strip()
    existing_speed = _DOWNLOAD_SPEED_RE.search(clean_msg)
    if existing_speed:
        return clean_msg, existing_speed.group(1).strip()

    telemetry = extract_console_download_telemetry(console_lines, clean_msg)
    speed = telemetry.get("speed") or ""
    if not speed:
        return clean_msg, ""

    eta = telemetry.get("eta") or ""
    eta_part = f" · 剩余 {eta}" if eta and not re.fullmatch(r"0+(?:s|:00)?", eta) else ""
    base = clean_msg.rstrip(".。… ")
    detail = f"({telemetry['done']}/{telemetry['total']} · {telemetry['pct']}% · {speed}{eta_part})"
    combined = f"{base} {detail}" if base else detail
    return combined, speed


def download_log_replace_key(model_id: str, message: str) -> str:
    """Build a stable per-file log replacement key so speed updates replace in-place."""
    msg = str(message or "").strip()
    step_m = _STEP_TOKEN_RE.search(msg)
    if step_m:
        token = step_m.group(1)
    else:
        file_m = _WEIGHT_FILE_TOKEN_RE.search(msg)
        if not file_m:
            return ""
        token = file_m.group(1).lower()
    return f"download:{model_id or 'model'}:{token}"


class EasyColabH3Service:
    def __init__(
        self,
        *,
        get_config,
        create_task,
        get_task,
        get_all_tasks,
        update_task,
        update_task_status,
        update_task_fields,
        daily_output_dir,
        write_prompt_sidecar=write_obsidian_prompt_sidecar,
        send_document,
        probe_video_metadata=None,
        colab_runtime=None,
        ref_audio_dir: Path | str | None = None,
        ffmpeg_bin: str | None = None,
    ):
        self.get_config = get_config
        self.create_task = create_task
        self.get_task = get_task
        self.get_all_tasks = get_all_tasks
        self.update_task = update_task
        self.update_task_status = update_task_status
        self.update_task_fields = update_task_fields
        self.daily_output_dir = daily_output_dir
        self.write_prompt_sidecar = write_prompt_sidecar
        self.send_document = send_document
        self.probe_video_metadata = probe_video_metadata
        self.colab_runtime = colab_runtime
        self.ref_audio_dir = Path(ref_audio_dir) if ref_audio_dir else None
        self._ffmpeg_bin = str(ffmpeg_bin or "").strip()
        self._uploads: dict[str, tuple[bytes, str, str, float]] = {}
        self._lock = threading.Lock()
        self._catalog_poll_lock = threading.Lock()
        self._slots = threading.BoundedSemaphore(4)
        self._active_tasks: set[str] = set()
        self._catalog_cache: tuple[str, float, dict[str, Any]] | None = None
        self._reg_fail_until: dict[tuple[str, str], float] = {}
        self._active_op_model_id: str = ""
        self._active_op_kind: str = ""

    def _invalidate_catalog_cache(self) -> None:
        with self._lock:
            self._catalog_cache = None

    @staticmethod
    def _model_short_label(model_id: str) -> str:
        spec = MODEL_CATALOG.get(model_id) or {}
        return str(spec.get("short_label") or spec.get("label") or model_id or "云端模型")

    @staticmethod
    def _looks_like_error_msg(text: str) -> bool:
        return bool(
            re.search(r"(失败|出错|错误|异常|超时|不足|error|failed|exception|denied|rejected)", str(text or ""), re.IGNORECASE)
        )

    def _log_colab_runtime(self, line: str, *, deduplicate: bool = True, replace_key: str = "") -> None:
        if self.colab_runtime is None:
            return
        fn = getattr(self.colab_runtime, "append_runtime_log", None)
        if not callable(fn):
            return
        try:
            if replace_key:
                try:
                    fn(line, deduplicate=deduplicate, replace_key=replace_key)
                    return
                except TypeError:
                    pass
            fn(line, deduplicate=deduplicate)
        except Exception:
            pass

    @classmethod
    def _format_model_op_log(cls, kind: str, model_id: str, progress: float, message: str) -> str:
        prefix = "[模型下载]" if kind == "download" else "[模型加载]"
        pct = int(round(max(0.0, min(1.0, float(progress or 0.0))) * 100))
        clean_msg = str(message or "").strip() or f"正在处理 {cls._model_short_label(model_id)}"
        if pct > 0:
            return f"{prefix} {pct}% · {clean_msg}"
        return f"{prefix} {clean_msg}"

    @staticmethod
    def _registration_kwargs(model_id: str) -> dict[str, str]:
        raw = MODEL_CATALOG.get(model_id, {}).get("cloud_registration")
        if not isinstance(raw, dict):
            return {}
        return {
            str(k): str(v)
            for k, v in raw.items()
            if k in {"repo_id", "include_pattern", "custom_name", "modality"} and v is not None
        }

    @staticmethod
    def _is_model_loaded_status(model_id: str, status: dict[str, Any]) -> bool:
        loaded_ids = list(status.get("loaded_model_ids") or [])
        if model_id in loaded_ids:
            return True
        actual = str(status.get("selected_model_id") or "").strip()
        if not actual or actual == model_id:
            return bool(status.get("model_loaded"))
        return False

    def _resolve_model_status(
        self,
        client: Any,
        effective_url: str,
        model_id: str,
        status: dict[str, Any],
        *,
        allow_register: bool = True,
    ) -> tuple[dict[str, Any], bool]:
        actual = str(status.get("selected_model_id") or "").strip()
        if not actual or actual == model_id:
            return status, True
        reg = self._registration_kwargs(model_id) if allow_register else {}
        if reg and hasattr(client, "select_model"):
            key = (effective_url, model_id)
            with self._lock:
                cooldown = self._reg_fail_until.get(key, 0.0)
            if time.monotonic() >= cooldown:
                try:
                    reg_status = client.select_model(model_id, **reg)
                except Exception:
                    with self._lock:
                        self._reg_fail_until[key] = time.monotonic() + 60.0
                    return status, False
                if isinstance(reg_status, dict):
                    reg_actual = str(reg_status.get("selected_model_id") or "").strip()
                    if not reg_actual or reg_actual == model_id:
                        with self._lock:
                            self._reg_fail_until.pop(key, None)
                        return reg_status, True
                    with self._lock:
                        self._reg_fail_until[key] = time.monotonic() + 60.0
                    return reg_status, False
                with self._lock:
                    self._reg_fail_until[key] = time.monotonic() + 60.0
        return status, False

    def _touch_colab_activity(self) -> None:
        if self.colab_runtime is not None:
            self.colab_runtime.touch_activity()

    def _client(self, config: dict[str, Any] | None = None) -> EasyColabH3Client:
        cfg = config if config is not None else self.get_config()
        base_url = str(cfg.get("effective_base_url") or cfg.get("base_url") or "").strip()
        if not base_url:
            raise ValueError("请先在设置中唤醒 Colab 云端 GPU，或填写有效的 Colab 云端服务地址")
        password = str(cfg.get("effective_password") or cfg.get("password") or "").strip()
        return EasyColabH3Client(base_url, password)

    def _prune_uploads_locked(self) -> None:
        now = time.time()
        self._uploads = {k: v for k, v in self._uploads.items() if v[3] > now}
        total = sum(len(item[0]) for item in self._uploads.values())
        if total <= MAX_STAGED_TOTAL_BYTES:
            return
        for key, _ in sorted(self._uploads.items(), key=lambda pair: pair[1][3]):
            removed = self._uploads.pop(key, None)
            if removed:
                total -= len(removed[0])
            if total <= MAX_STAGED_TOTAL_BYTES:
                break

    @staticmethod
    def _model_disk_flags(status: dict[str, Any]) -> tuple[int, int, bool]:
        dl = int(status.get("downloaded_count") or 0)
        total = int(status.get("total_count") or 0)
        all_dl = bool(status.get("all_downloaded")) or (total > 0 and dl >= total)
        return dl, total, all_dl

    def _apply_catalog_snapshot(self, result: dict[str, Any], snap: dict[str, Any]) -> dict[str, Any]:
        result["connected"] = bool(snap.get("connected"))
        result["loaded_model_ids"] = list(snap.get("loaded_model_ids") or [])
        result["model_states"] = {
            k: dict(v) for k, v in (snap.get("model_states") or {}).items()
        }
        result["gpu"] = dict(snap.get("gpu") or {})
        if result["gpu"].get("is_downloading") or result["gpu"].get("is_loading_vram"):
            self._touch_colab_activity()
        return result

    def catalog(self, *, force: bool = False) -> dict[str, Any]:
        cfg = self.get_config()
        effective_url = str(cfg.get("effective_base_url") or cfg.get("base_url") or "").strip()
        configured = bool(effective_url)
        colab_summary = self.colab_runtime.summary_for_node() if self.colab_runtime is not None else None
        result: dict[str, Any] = {
            "ok": True,
            "configured": configured,
            "connected": False,
            "base_url": effective_url,
            "session_detected": bool(cfg.get("session_detected")),
            "connection_source": str(cfg.get("connection_source") or ("manual" if cfg.get("base_url") else ("local_session" if cfg.get("session_detected") else "none"))),
            "auto_load_model": bool(cfg.get("auto_load_model", True)),
            "loaded_model_ids": [],
            "model_states": {},
            "gpu": {},
            "connection_error": "",
            "models": static_catalog_models(),
            "upscale_models": static_upscale_models(),
        }
        if colab_summary is not None:
            result["colab"] = colab_summary
        if not configured:
            self._invalidate_catalog_cache()
            return result

        if not force:
            now = time.monotonic()
            with self._lock:
                cached = self._catalog_cache
            if cached and cached[0] == effective_url and now < cached[1]:
                return self._apply_catalog_snapshot(result, cached[2])

        with self._catalog_poll_lock:
            if not force:
                now = time.monotonic()
                with self._lock:
                    cached = self._catalog_cache
                if cached and cached[0] == effective_url and now < cached[1]:
                    return self._apply_catalog_snapshot(result, cached[2])
            try:
                client = self._client(cfg)
                base_status = client.status()
                initial_selected = str(base_status.get("selected_model_id") or "").strip()
                initial_working = bool(base_status.get("is_downloading") or base_status.get("is_loading_vram"))
                latest = dict(base_status)
                loaded_ids = list(base_status.get("loaded_model_ids") or [])
                model_states: dict[str, dict[str, Any]] = {}
                # Cloud /minimax_api/status mutates global SELECTED_MODEL_ID; poll sequentially
                # and dynamically register builtin models missing from pinned cloud catalogs.
                for mid in MODEL_CATALOG:
                    if initial_selected and mid == initial_selected and "total_count" in base_status:
                        ms = base_status
                        registered = True
                    else:
                        try:
                            ms = client.status(model_id=mid)
                        except Exception:
                            continue
                        ms, registered = self._resolve_model_status(
                            client, effective_url, mid, ms, allow_register=True
                        )
                    if ms.get("loaded_model_ids") is not None:
                        loaded_ids = list(ms.get("loaded_model_ids") or [])
                    latest = ms
                    if not registered:
                        model_states[mid] = {
                            "downloaded_count": 0,
                            "total_count": 0,
                            "all_downloaded": False,
                            "model_loaded": mid in loaded_ids,
                            "cloud_registered": False,
                        }
                        continue
                    dl, total, all_dl = self._model_disk_flags(ms)
                    model_states[mid] = {
                        "downloaded_count": dl,
                        "total_count": total,
                        "all_downloaded": all_dl,
                        "model_loaded": self._is_model_loaded_status(mid, ms),
                        "cloud_registered": True,
                    }
                latest_selected = str(latest.get("selected_model_id") or "").strip()
                if initial_selected and latest_selected != initial_selected:
                    try:
                        restored = client.status(model_id=initial_selected)
                        if isinstance(restored, dict):
                            latest = restored
                            if restored.get("loaded_model_ids") is not None:
                                loaded_ids = list(restored.get("loaded_model_ids") or [])
                    except Exception:
                        pass
                is_downloading = bool(latest.get("is_downloading"))
                is_loading_vram = bool(latest.get("is_loading_vram"))
                with self._lock:
                    prev_op_kind = self._active_op_kind
                    prev_op_model = self._active_op_model_id
                    if is_downloading or is_loading_vram:
                        active_model_id = self._active_op_model_id or (
                            initial_selected if initial_working else str(latest.get("selected_model_id") or initial_selected)
                        )
                        self._active_op_model_id = active_model_id
                        self._active_op_kind = "download" if is_downloading else "load"
                    else:
                        self._active_op_model_id = ""
                        self._active_op_kind = ""
                        active_model_id = str(latest.get("selected_model_id") or initial_selected)
                raw_task_message = str(latest.get("task_message") or "")
                download_speed_text = ""
                if is_downloading:
                    enriched_msg, download_speed_text = enrich_download_status_message(
                        raw_task_message,
                        latest.get("console_lines"),
                    )
                else:
                    enriched_msg = raw_task_message
                gpu = {
                    "gpu_name": str(latest.get("gpu_name") or ""),
                    "cuda_available": bool(latest.get("cuda_available")),
                    "vram_free_gb": float(latest.get("vram_free_gb") or 0.0),
                    "vram_total_gb": float(latest.get("vram_total_gb") or 0.0),
                    "vram_used_gb": float(latest.get("vram_used_gb") or 0.0),
                    "ram_free_gb": float(latest.get("ram_free_gb") or 0.0),
                    "ram_total_gb": float(latest.get("ram_total_gb") or 0.0),
                    "ram_used_gb": float(latest.get("ram_used_gb") or 0.0),
                    "shm_free_gb": float(latest.get("shm_free_gb") or 0.0),
                    "shm_total_gb": float(latest.get("shm_total_gb") or 0.0),
                    "disk_free_gb": float(latest.get("disk_free_gb") or 0.0),
                    "disk_total_gb": float(latest.get("disk_total_gb") or 0.0),
                    "is_loading_vram": is_loading_vram,
                    "is_downloading": is_downloading,
                    "task_progress": float(latest.get("task_progress") or 0.0),
                    "task_message": enriched_msg[:240],
                    "download_speed_text": download_speed_text,
                    "current_model": str(latest.get("current_model") or ""),
                    "active_model_id": active_model_id,
                    "loaded_models_detail": list(latest.get("loaded_models_detail") or []),
                }
                if gpu["is_downloading"] or gpu["is_loading_vram"]:
                    self._touch_colab_activity()
                    op_kind = "download" if gpu["is_downloading"] else "load"
                    rkey = download_log_replace_key(active_model_id, gpu["task_message"]) if op_kind == "download" else ""
                    self._log_colab_runtime(
                        self._format_model_op_log(op_kind, active_model_id, gpu["task_progress"], gpu["task_message"]),
                        deduplicate=True,
                        replace_key=rkey,
                    )
                elif prev_op_kind:
                    fin_mid = prev_op_model or active_model_id
                    fin_label = self._model_short_label(fin_mid)
                    raw_task_msg = gpu["task_message"].strip()
                    if self._looks_like_error_msg(raw_task_msg):
                        prefix = "[模型下载]" if prev_op_kind == "download" else "[模型加载]"
                        self._log_colab_runtime(f"{prefix} {raw_task_msg}", deduplicate=True)
                    elif prev_op_kind == "download":
                        ms_fin = model_states.get(fin_mid) or {}
                        dl_c = int(ms_fin.get("downloaded_count") or 0)
                        tot_c = int(ms_fin.get("total_count") or 0)
                        if ms_fin.get("all_downloaded"):
                            cnt_txt = f"（{dl_c}/{tot_c}）" if tot_c > 0 else ""
                            self._log_colab_runtime(f"[模型下载] {fin_label} 权重已下载完成{cnt_txt}", deduplicate=True)
                        elif raw_task_msg and raw_task_msg != "就绪":
                            self._log_colab_runtime(f"[模型下载] {raw_task_msg}", deduplicate=True)
                    else:
                        if fin_mid and fin_mid in loaded_ids:
                            vram_note = f"（剩余显存 {gpu['vram_free_gb']:.1f} GB）" if gpu["vram_total_gb"] > 0 else ""
                            self._log_colab_runtime(f"[模型加载] {fin_label} 已加载到显存{vram_note}", deduplicate=True)
                        elif raw_task_msg and raw_task_msg != "就绪":
                            self._log_colab_runtime(f"[模型加载] {raw_task_msg}", deduplicate=True)
                if self.colab_runtime is not None:
                    result["colab"] = self.colab_runtime.summary_for_node()
                result["connected"] = True
                result["loaded_model_ids"] = loaded_ids
                result["model_states"] = model_states
                result["gpu"] = gpu
                ttl = 0.9 if gpu["is_downloading"] else (1.5 if gpu["is_loading_vram"] else 4.0)
                snapshot = {
                    "connected": True,
                    "loaded_model_ids": list(loaded_ids),
                    "model_states": {k: dict(v) for k, v in model_states.items()},
                    "gpu": dict(gpu),
                }
                with self._lock:
                    self._catalog_cache = (effective_url, time.monotonic() + ttl, snapshot)
            except Exception as exc:
                self._invalidate_catalog_cache()
                result["connection_error"] = str(exc)[:300]
            return result

    def download_model(self, model_id: str) -> dict[str, Any]:
        mid = str(model_id or "").strip()
        if mid not in MODEL_CATALOG:
            raise ValueError("不支持的 Colab MiniMax H3 模型")
        self._touch_colab_activity()
        cfg = self.get_config()
        reg = self._registration_kwargs(mid)
        client = self._client(cfg)
        status = client.download_model(mid, **reg) if reg else client.download_model(mid)
        actual = str(status.get("selected_model_id") or "").strip()
        if actual and actual != mid:
            raise RuntimeError(
                f"云端未识别模型 {mid}（实际返回 {actual}），已阻止误操作其他模型；若刚新增本地模型扩展，请先在 Colab 设置点击「无损探测恢复」热更新云端扩展（保留 GPU 与已有权重）"
            )
        dl, total, all_dl = self._model_disk_flags(status)
        label = self._model_short_label(mid)
        if all_dl and not status.get("is_downloading"):
            with self._lock:
                self._active_op_model_id = ""
                self._active_op_kind = ""
            self._log_colab_runtime(f"[模型下载] {label} 权重已全部就绪（{dl}/{total}）")
        else:
            with self._lock:
                self._active_op_model_id = mid
                self._active_op_kind = "download"
            self._log_colab_runtime(f"[模型下载] 开始下载 {label} 权重（当前 {dl}/{total}）...")
        self._invalidate_catalog_cache()
        default_msg = "模型权重已就绪" if all_dl else "已开始在云端下载模型权重"
        return {
            "ok": True,
            "model_id": mid,
            "selected_model_id": actual or mid,
            "downloaded_count": dl,
            "total_count": total,
            "all_downloaded": all_dl,
            "is_downloading": bool(status.get("is_downloading")),
            "is_loading_vram": bool(status.get("is_loading_vram")),
            "task_progress": float(status.get("task_progress") or 0.0),
            "loaded_model_ids": list(status.get("loaded_model_ids") or []),
            "message": str(status.get("task_message") or default_msg)[:200],
        }

    def load_model(self, model_id: str) -> dict[str, Any]:
        mid = str(model_id or "").strip()
        if mid not in MODEL_CATALOG:
            raise ValueError("不支持的 Colab 云端 MiniMax H3 模型")
        self._touch_colab_activity()
        cfg = self.get_config()
        reg = self._registration_kwargs(mid)
        client = self._client(cfg)
        status = client.load_model(mid, **reg) if reg else client.load_model(mid)
        actual = str(status.get("selected_model_id") or "").strip()
        if actual and actual != mid:
            raise RuntimeError(
                f"云端未识别模型 {mid}（实际返回 {actual}），已阻止误操作其他模型；若刚新增本地模型扩展，请先在 Colab 设置点击「无损探测恢复」热更新云端扩展（保留 GPU 与已有权重）"
            )
        is_loaded = self._is_model_loaded_status(mid, status)
        label = self._model_short_label(mid)
        if is_loaded and not status.get("is_loading_vram"):
            with self._lock:
                self._active_op_model_id = ""
                self._active_op_kind = ""
            self._log_colab_runtime(f"[模型加载] {label} 已在云端显存中")
        else:
            with self._lock:
                self._active_op_model_id = mid
                self._active_op_kind = "load"
            self._log_colab_runtime(f"[模型加载] 开始加载 {label} 至云端显存...")
        self._invalidate_catalog_cache()
        dl, total, all_dl = self._model_disk_flags(status)
        return {
            "ok": True,
            "model_id": mid,
            "selected_model_id": actual or mid,
            "model_loaded": is_loaded,
            "is_loading_vram": bool(status.get("is_loading_vram")),
            "is_downloading": bool(status.get("is_downloading")),
            "task_progress": float(status.get("task_progress") or 0.0),
            "downloaded_count": dl,
            "total_count": total,
            "all_downloaded": all_dl,
            "loaded_model_ids": list(status.get("loaded_model_ids") or []),
            "message": str(status.get("task_message") or "已请求 Colab 云端加载模型到显存")[:200],
        }

    def unload_model(self, model_id: str = "") -> dict[str, Any]:
        mid = str(model_id or "").strip()
        if mid and mid not in MODEL_CATALOG:
            raise ValueError("不支持的 Colab MiniMax H3 模型")
        self._touch_colab_activity()
        cfg = self.get_config()
        status = self._client(cfg).unload_model(mid)
        self._invalidate_catalog_cache()
        default_msg = "已从显存卸载模型" if mid else "已清空显存中的模型"
        msg = str(status.get("task_message") or default_msg)[:200]
        self._log_colab_runtime(f"[模型卸载] {msg}")
        return {
            "ok": True,
            "model_id": mid,
            "loaded_model_ids": list(status.get("loaded_model_ids") or []),
            "vram_free_gb": float(status.get("vram_free_gb") or 0.0),
            "vram_total_gb": float(status.get("vram_total_gb") or 0.0),
            "message": msg,
        }

    def upload(self, content: bytes, filename: str, mime: str) -> dict[str, Any]:
        if not content or len(content) > MAX_UPLOAD:
            raise ValueError("素材为空或超过 200 MB")
        kind = str(mime or "").split("/", 1)[0].lower()
        if kind not in {"image", "audio", "video"}:
            raise ValueError("Colab 云端 H3 仅支持图像、音频和视频素材")
        suffix = Path(filename or "").suffix.lower()
        if not re.fullmatch(r"\.[a-z0-9]{1,8}", suffix):
            suffix = mimetypes.guess_extension(str(mime or "").split(";", 1)[0].strip()) or (
                ".png" if kind == "image" else (".wav" if kind == "audio" else ".mp4")
            )
        clean_name = f"easycolab-h3-input-{uuid.uuid4().hex[:12]}{suffix}"
        token = uuid.uuid4().hex
        with self._lock:
            self._prune_uploads_locked()
            self._uploads[token] = (bytes(content), kind, clean_name, time.time() + 3600)
        return {"ok": True, "upload_token": token}

    def _consume_upload(self, token: str, kind: str) -> tuple[bytes, str]:
        with self._lock:
            self._prune_uploads_locked()
            record = self._uploads.get(str(token or ""))
        if not record or record[1] != kind or record[3] < time.time():
            raise ValueError(f"{kind} 素材已过期，请重新上传")
        return record[0], record[2]

    @staticmethod
    def _parse_int(value: Any, default: int, minimum: int, maximum: int) -> int:
        try:
            parsed = int(value)
        except (TypeError, ValueError):
            parsed = default
        return max(minimum, min(maximum, parsed))

    @staticmethod
    def _parse_float(value: Any, default: float, minimum: float, maximum: float) -> float:
        try:
            parsed = float(value)
        except (TypeError, ValueError):
            parsed = default
        return max(minimum, min(maximum, parsed))

    @staticmethod
    def _parse_bool(value: Any, default: bool = False) -> bool:
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)):
            return bool(value)
        if isinstance(value, str):
            norm = value.strip().lower()
            if norm in {"1", "true", "yes", "on"}:
                return True
            if norm in {"0", "false", "no", "off"}:
                return False
        return default

    def _resolve_ffmpeg(self) -> str | None:
        if self._ffmpeg_bin:
            candidate = Path(self._ffmpeg_bin)
            if candidate.is_file() and os.access(candidate, os.X_OK):
                return str(candidate)
            found = shutil.which(self._ffmpeg_bin)
            if found and Path(found).is_file() and os.access(found, os.X_OK):
                return found
            return None
        return locate_media_tool("ffmpeg", "FFMPEG_PATH")

    def _ref_audio_root(self) -> Path:
        if self.ref_audio_dir is not None:
            return self.ref_audio_dir
        return Path(self.daily_output_dir()) / ".ref_audio_tmp"

    def _ref_audio_path(self, task_id: str) -> Path | None:
        clean_id = str(task_id or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]{4,96}", clean_id):
            return None
        return self._ref_audio_root() / f"{clean_id}.m4a"

    def _stage_ref_video_audio(self, task_id: str, video_b64: str, filename: str) -> str:
        dest = self._ref_audio_path(task_id)
        if dest is None or not video_b64:
            return "extract_failed"
        ffmpeg = self._resolve_ffmpeg()
        if not ffmpeg:
            return "ffmpeg_unavailable"
        part = dest.with_name(f"{dest.stem}.part.m4a")
        try:
            raw_bytes = base64.b64decode(video_b64)
            if not raw_bytes:
                return "extract_failed"
            suffix = Path(str(filename or "")).suffix.lower()
            safe_ext = suffix if suffix in {".mp4", ".mov", ".webm", ".mkv", ".avi", ".m4v"} else ".mp4"
            dest.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory() as tmp_dir:
                src_path = Path(tmp_dir) / f"src{safe_ext}"
                src_path.write_bytes(raw_bytes)
                proc = subprocess.run(
                    [
                        ffmpeg,
                        "-hide_banner",
                        "-nostdin",
                        "-v",
                        "error",
                        "-y",
                        "-i",
                        str(src_path),
                        "-vn",
                        "-map",
                        "0:a:0",
                        "-c:a",
                        "aac",
                        "-b:a",
                        "192k",
                        "-ac",
                        "2",
                        "-ar",
                        "48000",
                        str(part),
                    ],
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
            if proc.returncode == 0 and part.is_file() and part.stat().st_size > 0:
                part.replace(dest)
                return "staged"
            part.unlink(missing_ok=True)
            stderr_lower = str(proc.stderr or "").lower()
            if (
                "matches no streams" in stderr_lower
                or "does not contain any stream" in stderr_lower
                or "stream map '0:a:0'" in stderr_lower
            ):
                return "source_has_no_audio"
            return "extract_failed"
        except (subprocess.TimeoutExpired, OSError, ValueError):
            part.unlink(missing_ok=True)
            return "extract_failed"

    def _mux_ref_audio(self, video_path: Path, ref_audio_path: Path) -> bool:
        ffmpeg = self._resolve_ffmpeg()
        if (
            not ffmpeg
            or not video_path.is_file()
            or not ref_audio_path.is_file()
            or ref_audio_path.stat().st_size <= 0
        ):
            return False
        ext = video_path.suffix.lower()
        if ext == ".webm":
            mux_tmp = video_path.with_name(f"{video_path.stem}.mux.webm")
            codec_args = ["-c:v", "copy", "-af", "apad", "-c:a", "libopus", "-b:a", "192k", "-shortest"]
        else:
            out_ext = ext if ext in {".mp4", ".mov", ".m4v"} else ".mp4"
            mux_tmp = video_path.with_name(f"{video_path.stem}.mux{out_ext}")
            codec_args = [
                "-c:v",
                "copy",
                "-af",
                "apad",
                "-c:a",
                "aac",
                "-b:a",
                "192k",
                "-ac",
                "2",
                "-ar",
                "48000",
                "-shortest",
                "-movflags",
                "+faststart",
            ]
        try:
            proc = subprocess.run(
                [
                    ffmpeg,
                    "-hide_banner",
                    "-nostdin",
                    "-v",
                    "error",
                    "-y",
                    "-i",
                    str(video_path),
                    "-i",
                    str(ref_audio_path),
                    "-map",
                    "0:v:0",
                    "-map",
                    "1:a:0",
                    *codec_args,
                    str(mux_tmp),
                ],
                capture_output=True,
                text=True,
                timeout=120,
            )
            if proc.returncode == 0 and mux_tmp.is_file() and mux_tmp.stat().st_size > 0:
                mux_tmp.replace(video_path)
                return True
            mux_tmp.unlink(missing_ok=True)
            return False
        except (subprocess.TimeoutExpired, OSError):
            mux_tmp.unlink(missing_ok=True)
            return False

    def _cleanup_ref_audio(self, task_id: str) -> None:
        dest = self._ref_audio_path(task_id)
        if dest is None:
            return
        try:
            dest.unlink(missing_ok=True)
            dest.with_name(f"{dest.stem}.part.m4a").unlink(missing_ok=True)
            if self.ref_audio_dir is None and dest.parent.name == ".ref_audio_tmp" and dest.parent.is_dir():
                try:
                    dest.parent.rmdir()
                except OSError:
                    pass
        except OSError:
            pass

    def _prune_stale_ref_audio(
        self,
        *,
        active_task_ids: set[str] | None = None,
        max_age_seconds: float = 86400.0,
    ) -> None:
        root = self.ref_audio_dir
        if root is None or not root.is_dir():
            return
        keep = active_task_ids or set()
        cutoff = time.time() - max(60.0, float(max_age_seconds))
        try:
            for item in root.iterdir():
                if not item.is_file() or item.suffix.lower() != ".m4a":
                    continue
                tid = item.name[: -len(".part.m4a")] if item.name.endswith(".part.m4a") else item.stem
                if tid in keep:
                    continue
                try:
                    if item.stat().st_mtime < cutoff:
                        item.unlink(missing_ok=True)
                except OSError:
                    pass
        except OSError:
            pass

    @staticmethod
    def _normalize_upscale_scale(raw_scale: Any, allowed: list[str] | tuple[str, ...], default_scale: str) -> str:
        raw = str(raw_scale or "").strip().lower()
        if not raw:
            return default_scale
        norm = raw if raw.endswith("x") else f"{raw}x"
        if norm in allowed:
            return norm
        try:
            num = float(norm[:-1])
        except ValueError:
            return default_scale
        for candidate in allowed:
            try:
                if abs(float(str(candidate).rstrip("x")) - num) < 0.01:
                    return str(candidate)
            except ValueError:
                continue
        return default_scale

    def _prepare_upscale(
        self,
        data: dict[str, Any],
        spec: dict[str, Any],
        incoming: dict[str, Any],
    ) -> tuple[str, str, dict[str, Any], dict[str, Any], dict[str, Any]]:
        kind = str(spec["kind"])
        req_kind = str(data.get("kind") or "").strip()
        if req_kind and req_kind != kind:
            raise ValueError(f"模型 {spec['short_label']} 仅支持{'图像' if kind == 'image' else '视频'}超分任务")

        mode_map = {m["id"]: m for m in spec["modes"]}
        task_mode = str(incoming.get("task_mode") or data.get("task_mode") or spec["default_mode"]).strip()
        if task_mode not in mode_map:
            raise ValueError(f"当前超分模型不支持任务模式：{task_mode}")

        image_tokens = data.get("image_upload_tokens") or []
        video_tokens = data.get("video_upload_tokens") or []
        if not isinstance(image_tokens, list) or not isinstance(video_tokens, list):
            raise ValueError("素材列表格式无效")

        img_b64 = ""
        vid_b64 = ""
        vid_name = "source_video.mp4"
        if kind == "image":
            if not image_tokens:
                raise ValueError("图像超分需要连接 1 张输入图片")
            if len(image_tokens) > 1:
                raise ValueError("图像超分每次仅支持 1 张输入图片")
            raw_img, _ = self._consume_upload(image_tokens[0], "image")
            img_b64 = base64.b64encode(raw_img).decode("ascii")
        else:
            if not video_tokens:
                raise ValueError("视频超分需要连接 1 段输入视频")
            if len(video_tokens) > 1:
                raise ValueError("视频超分每次仅支持 1 段输入视频")
            raw_vid, clean_vid_name = self._consume_upload(video_tokens[0], "video")
            vid_b64 = base64.b64encode(raw_vid).decode("ascii")
            vid_name = clean_vid_name or "source_video.mp4"

        defaults = spec.get("defaults") or {}
        allowed_scales = list(spec.get("scale_options") or ["2x", "4x"])
        default_scale = str(defaults.get("scale") or allowed_scales[0])
        scale = self._normalize_upscale_scale(incoming.get("scale", default_scale), allowed_scales, default_scale)
        scale_float = float(scale.rstrip("x"))

        raw_prec = str(incoming.get("precision", defaults.get("precision", "bf16")) or "bf16").strip().lower()
        precision = "int8" if raw_prec == "int8" else "bf16"

        raw_kernels = str(incoming.get("kernels", defaults.get("kernels", "fast")) or "fast").strip().lower()
        kernels = raw_kernels if raw_kernels in {"fast", "exact"} else "fast"

        raw_encoder = str(incoming.get("encoder", defaults.get("encoder", "auto")) or "auto").strip().lower()
        encoder = raw_encoder if raw_encoder in {"auto", "hevc nvenc", "h264 nvenc", "h264"} else "auto"

        creativity = self._parse_int(incoming.get("creativity", defaults.get("creativity", 4)), 4, 0, 8)
        tile_batch_size = self._parse_int(incoming.get("tile_batch_size", defaults.get("tile_batch_size", 1)), 1, 1, 8)
        raw_stitch = str(incoming.get("stitch", defaults.get("stitch", "pixels")) or "pixels").strip().lower()
        stitch = raw_stitch if raw_stitch in {"pixels", "latent"} else "pixels"
        window_frames = self._parse_int(incoming.get("window_frames", defaults.get("window_frames", 121)), 121, 41, 361)
        overlap = round(self._parse_float(incoming.get("overlap", defaults.get("overlap", 0.2)), 0.2, 0.05, 0.5), 2)
        fps = self._parse_int(incoming.get("fps", defaults.get("fps", 24)), 24, 12, 60)
        raw_cf = str(incoming.get("color_fix", defaults.get("color_fix", "none")) or "none").strip().lower()
        color_fix = raw_cf if raw_cf in {"none", "adain", "wavelet"} else "none"

        raw_seed = incoming.get("seed", defaults.get("seed", 42))
        try:
            seed = int(raw_seed)
        except (TypeError, ValueError):
            seed = 42
        randomize_seed = seed < 0

        raw_prompt = str(data.get("prompt") or "").strip()
        scale_label = scale.replace("x", "×")
        default_prompt = (
            f"Colab {'图像' if kind == 'image' else '视频'}超分 · "
            f"{spec['short_label']} ({scale_label} · {precision.upper()})"
        )
        prompt = raw_prompt[:12000] if raw_prompt else default_prompt

        upscale_opts: dict[str, Any] = {
            "scale": scale,
            "precision": precision,
            "kernels": kernels,
        }
        if spec["id"] == "kandinsky_image_sr":
            upscale_opts.update({"creativity": creativity, "tile_batch_size": tile_batch_size})
        elif spec["id"] == "kandinsky_video_sr":
            upscale_opts.update(
                {
                    "stitch": stitch,
                    "window_frames": window_frames,
                    "overlap": overlap,
                    "encoder": encoder,
                    "fps": fps,
                }
            )
        else:
            upscale_opts.update({"color_fix": color_fix, "encoder": encoder})

        payload: dict[str, Any] = {
            "model_id": spec["id"],
            "task_mode": task_mode,
            "visual_prompt": prompt,
            "seed": 42 if randomize_seed else max(0, min(2**31 - 1, seed)),
            "randomize_seed": randomize_seed,
            "batch_count": 1,
            "soundscape_prompt": "__canvashub_upscale_opts__:" + json.dumps(upscale_opts, ensure_ascii=False),
            "recavsr_scale": scale_float,
            "recavsr_transformer": (
                "transformer_int8_convrot.safetensors" if precision == "int8" else "transformer.safetensors"
            ),
            "recavsr_kernels": kernels,
            "recavsr_color_fix": color_fix,
            "recavsr_encoder": encoder,
        }
        if kind == "image":
            payload["ref_images_base64"] = [img_b64]
            payload["first_frame_base64"] = img_b64
        else:
            payload["ref_video_base64"] = vid_b64
            payload["ref_video_filename"] = vid_name

        public_params: dict[str, Any] = {
            "operation_kind": "upscale",
            "task_mode": task_mode,
            "upscale_scale": scale,
            "upscale_precision": precision,
            "kernels": kernels,
            "seed": seed,
            "batch_count": 1,
            "reference_image_count": 1 if kind == "image" else 0,
            "reference_video_attached": kind == "video",
        }
        if spec["id"] == "kandinsky_image_sr":
            public_params.update({"creativity": creativity, "tile_batch_size": tile_batch_size})
        elif spec["id"] == "kandinsky_video_sr":
            public_params.update(
                {
                    "stitch": stitch,
                    "window_frames": window_frames,
                    "overlap": overlap,
                    "encoder": encoder,
                    "fps": fps,
                }
            )
        else:
            public_params.update({"color_fix": color_fix, "encoder": encoder})
        return kind, prompt, spec, payload, public_params

    def _prepare(self, data: dict[str, Any]) -> tuple[str, str, dict[str, Any], dict[str, Any], dict[str, Any]]:
        if not isinstance(data, dict):
            raise ValueError("请求必须为对象")
        model_id = str(data.get("model_id") or "").strip()
        spec = MODEL_CATALOG.get(model_id)
        if not spec:
            raise ValueError("请选择有效的 Colab 云端 MiniMax H3 模型")
        incoming = data.get("parameters") if isinstance(data.get("parameters"), dict) else {}
        if spec.get("role") == "upscale":
            return self._prepare_upscale(data, spec, incoming)
        kind = str(spec["kind"])
        req_kind = str(data.get("kind") or "").strip()
        if req_kind and req_kind not in TASK_TYPES:
            raise ValueError("仅支持 Colab 云端 H3 图像或视频任务")
        prompt = str(data.get("prompt") or "").strip()
        if not prompt or len(prompt) > 12000:
            raise ValueError("请输入有效的提示词（不超过 12000 字）")

        mode_map = {m["id"]: m for m in spec["modes"]}
        task_mode = str(incoming.get("task_mode") or data.get("task_mode") or spec["default_mode"]).strip()
        if task_mode not in mode_map:
            raise ValueError(f"当前模型不支持任务模式：{task_mode}")
        mode_spec = mode_map[task_mode]

        image_tokens = data.get("image_upload_tokens") or []
        audio_tokens = data.get("audio_upload_tokens") or []
        video_tokens = data.get("video_upload_tokens") or []
        if not isinstance(image_tokens, list) or not isinstance(audio_tokens, list) or not isinstance(video_tokens, list):
            raise ValueError("素材列表格式无效")

        max_images = int(mode_spec.get("max_images") or 0)
        max_audios = int(mode_spec.get("max_audios") or 0)
        max_videos = int(mode_spec.get("max_videos") or 0)
        if max_images > 0 and len(image_tokens) > max_images:
            raise ValueError(f"当前模式最多支持 {max_images} 张参考图")
        if max_audios > 0 and len(audio_tokens) > max_audios:
            raise ValueError(f"当前模式最多支持 {max_audios} 段参考音频")
        if max_videos > 0 and len(video_tokens) > max_videos:
            raise ValueError(f"当前模式最多支持 {max_videos} 段参考视频")

        images_b64: list[str] = []
        for token in image_tokens[:max_images]:
            raw, _ = self._consume_upload(token, "image")
            optimized = _optimize_reference_image_for_transport(raw)
            images_b64.append(base64.b64encode(optimized).decode("ascii"))

        audio_b64: str | None = None
        audio_name: str | None = None
        if max_audios > 0 and audio_tokens:
            raw_audio, clean_audio_name = self._consume_upload(audio_tokens[0], "audio")
            audio_b64 = base64.b64encode(raw_audio).decode("ascii")
            audio_name = clean_audio_name

        video_b64: str | None = None
        video_name: str | None = None
        if max_videos > 0 and video_tokens:
            raw_video, clean_video_name = self._consume_upload(video_tokens[0], "video")
            video_b64 = base64.b64encode(raw_video).decode("ascii")
            video_name = clean_video_name

        if task_mode == "fl2va" and not images_b64:
            raise ValueError("首尾帧模式需要至少连接 1 张参考图")
        if task_mode == "motion_transfer":
            if not video_b64:
                raise ValueError("视频动作复刻模式需要连接 1 段参考动作视频 (<Video 1>)")
            if not images_b64:
                raise ValueError("视频动作复刻模式需要至少连接 1 张目标角色参考图 (<Picture 1>)")
        if task_mode == "multiref" and not images_b64 and not audio_b64 and not video_b64:
            raise ValueError("多参考模式需要至少连接 1 张参考图、1 段参考视频或 1 段声纹音频")
        if task_mode == "i2i_edit" and not images_b64:
            raise ValueError("指令修图模式需要至少连接 1 张参考图")

        defaults = spec["defaults"]
        max_dim = 5472 if kind == "image" else 1920
        min_dim = 512 if kind == "image" else 256
        width = snap_multiple_of_32(
            incoming.get("width", defaults["width"]), default=defaults["width"], minimum=min_dim, maximum=max_dim
        )
        height = snap_multiple_of_32(
            incoming.get("height", defaults["height"]), default=defaults["height"], minimum=min_dim, maximum=max_dim
        )
        batch_count = self._parse_int(incoming.get("batch_count", defaults.get("batch_count", 1)), 1, 1, 4)

        raw_seed = incoming.get("seed", defaults.get("seed", -1))
        try:
            seed = int(raw_seed)
        except (TypeError, ValueError):
            seed = -1
        randomize_seed = seed < 0

        payload: dict[str, Any] = {
            "model_id": model_id,
            "task_mode": task_mode,
            "visual_prompt": prompt,
            "width": width,
            "height": height,
            "seed": 42 if randomize_seed else max(0, min(2**31 - 1, seed)),
            "randomize_seed": randomize_seed,
            "batch_count": batch_count,
        }

        public_params: dict[str, Any] = {
            "task_mode": task_mode,
            "width": width,
            "height": height,
            "seed": seed,
            "batch_count": batch_count,
        }

        if kind == "video":
            num_frames = snap_h3_frames(incoming.get("num_frames", defaults.get("num_frames", 124)))
            steps_cfg = spec.get("steps_range") or {"min": 4, "max": 60}
            steps = self._parse_int(
                incoming.get("num_inference_steps", defaults["num_inference_steps"]),
                defaults["num_inference_steps"],
                int(steps_cfg.get("min", 4)),
                int(steps_cfg.get("max", 60)),
            )
            fps = self._parse_int(incoming.get("fps", defaults.get("fps", 24)), 24, 12, 60)
            soundscape = str(incoming.get("soundscape_prompt") or "").strip()[:2000]
            music = str(incoming.get("music_prompt") or "").strip()[:2000]
            payload.update({
                "num_frames": num_frames,
                "num_inference_steps": steps,
                "fps": fps,
                "soundscape_prompt": soundscape,
                "music_prompt": music,
            })
            public_params.update({
                "num_frames": num_frames,
                "frame_count": num_frames,
                "num_inference_steps": steps,
                "fps": fps,
            })
            if soundscape:
                public_params["soundscape_prompt"] = soundscape
            if music:
                public_params["music_prompt"] = music

            if spec.get("supports_negative"):
                negative = str(data.get("negative_prompt") or incoming.get("negative_prompt") or "").strip()[:4000]
                if negative:
                    payload["negative_prompt"] = negative
                    public_params["negative_prompt"] = negative

            if spec.get("supports_ref_image_size"):
                ref_size = str(incoming.get("ref_image_size") or defaults.get("ref_image_size", "match")).strip()
                if ref_size not in {"match", "max"}:
                    ref_size = "match"
                payload["ref_image_size"] = ref_size
                public_params["ref_image_size"] = ref_size

            if spec.get("supports_corrector"):
                corr_enabled = bool(incoming.get("corrector_enabled", defaults.get("corrector_enabled", True)))
                corr_strength = self._parse_float(
                    incoming.get("corrector_strength", defaults.get("corrector_strength", 1.0)), 1.0, 0.0, 2.0
                )
                corr_budget = self._parse_float(
                    incoming.get("corrector_budget_fraction", defaults.get("corrector_budget_fraction", 0.5)),
                    0.5,
                    0.0,
                    1.0,
                )
                corr_start = self._parse_int(
                    incoming.get("corrector_start_step", defaults.get("corrector_start_step", 0)), 0, 0, steps
                )
                raw_end = incoming.get("corrector_end_step", defaults.get("corrector_end_step", -1))
                try:
                    corr_end = int(raw_end)
                except (TypeError, ValueError):
                    corr_end = -1
                if corr_end < -1:
                    corr_end = -1
                elif corr_end > steps:
                    corr_end = steps
                payload.update({
                    "corrector_enabled": corr_enabled,
                    "corrector_strength": corr_strength,
                    "corrector_budget_fraction": corr_budget,
                    "corrector_start_step": corr_start,
                    "corrector_end_step": corr_end,
                })
                public_params.update({
                    "corrector_enabled": corr_enabled,
                    "corrector_strength": corr_strength,
                    "corrector_budget_fraction": corr_budget,
                    "corrector_start_step": corr_start,
                    "corrector_end_step": corr_end,
                })

            if spec.get("supports_tara"):
                tara_enabled = bool(incoming.get("tara_enabled", defaults.get("tara_enabled", True)))
                tara_lora_strength = self._parse_float(
                    incoming.get("tara_lora_strength", defaults.get("tara_lora_strength", 1.0)),
                    1.0,
                    0.0,
                    2.0,
                )
                tara_strength = self._parse_float(
                    incoming.get("tara_strength", defaults.get("tara_strength", 2.0)),
                    2.0,
                    0.0,
                    6.0,
                )
                tara_window_seconds = self._parse_float(
                    incoming.get("tara_window_seconds", defaults.get("tara_window_seconds", 0.20)),
                    0.20,
                    0.05,
                    2.0,
                )
                tara_falloff_seconds = self._parse_float(
                    incoming.get("tara_falloff_seconds", defaults.get("tara_falloff_seconds", 0.25)),
                    0.25,
                    0.05,
                    2.0,
                )
                tara_max_penalty = self._parse_float(
                    incoming.get("tara_max_penalty", defaults.get("tara_max_penalty", 6.0)),
                    6.0,
                    0.0,
                    20.0,
                )
                tara_fields = {
                    "tara_enabled": tara_enabled,
                    "tara_lora_strength": tara_lora_strength,
                    "tara_strength": tara_strength,
                    "tara_window_seconds": tara_window_seconds,
                    "tara_falloff_seconds": tara_falloff_seconds,
                    "tara_max_penalty": tara_max_penalty,
                }
                payload.update(tara_fields)
                public_params.update(tara_fields)
        else:
            payload["num_inference_steps"] = 6
            public_params["num_inference_steps"] = 6
            if spec.get("supports_lora"):
                default_lora_enabled = bool(defaults.get("lora_enabled", True))
                raw_lora_enabled = incoming.get("lora_enabled")
                lora_enabled = (
                    default_lora_enabled
                    if raw_lora_enabled is None
                    else self._parse_bool(raw_lora_enabled, default=default_lora_enabled)
                )
                lora_strength = self._parse_float(
                    incoming.get("lora_strength", defaults.get("lora_strength", 0.8)),
                    0.8,
                    0.0,
                    1.5,
                )
                public_params["lora_enabled"] = lora_enabled
                public_params["lora_strength"] = round(lora_strength, 3)
                payload["soundscape_prompt"] = "__canvashub_h3_image_opts__:" + json.dumps(
                    {
                        "lora_enabled": lora_enabled,
                        "lora_strength": round(lora_strength, 3),
                    },
                    ensure_ascii=False,
                    separators=(",", ":"),
                )

        if task_mode in {"multiref", "motion_transfer"}:
            if images_b64:
                payload["ref_images_base64"] = images_b64
                public_params["reference_image_count"] = len(images_b64)
            if video_b64:
                payload["ref_video_base64"] = video_b64
                payload["ref_video_filename"] = video_name or "guide_video.mp4"
                public_params["reference_video_attached"] = True
            if audio_b64:
                payload["ref_audio_base64"] = audio_b64
                payload["ref_audio_filename"] = audio_name or "voice_seed.wav"
                public_params["reference_audio_attached"] = True
            if kind == "video" and max_videos > 0:
                raw_keep = incoming.get("keep_ref_video_audio", data.get("keep_ref_video_audio"))
                default_keep = bool(defaults.get("keep_ref_video_audio", False))
                keep_ref_audio = (
                    default_keep
                    if raw_keep is None
                    else self._parse_bool(raw_keep, default=default_keep)
                )
                public_params["keep_ref_video_audio"] = bool(keep_ref_audio and bool(video_b64))
        elif task_mode == "fl2va":
            if len(images_b64) >= 1:
                payload["first_frame_base64"] = images_b64[0]
            if len(images_b64) >= 2:
                payload["last_frame_base64"] = images_b64[1]
            if images_b64:
                public_params["reference_image_count"] = len(images_b64)
        elif task_mode == "i2i_edit":
            if images_b64:
                # Keep first_frame_base64 for upstream EasyColab i2i_edit non-empty guard,
                # without duplicating last_frame_base64 across ref_images_base64.
                payload["first_frame_base64"] = images_b64[0]
                payload["ref_images_base64"] = images_b64
                public_params["reference_image_count"] = len(images_b64)

        return kind, prompt, spec, payload, public_params

    def _has_other_pending_tasks(self, exclude_task_id: str) -> bool:
        try:
            tasks = self.get_all_tasks(limit=5000) or []
        except Exception:
            return False
        for task in tasks:
            if not isinstance(task, dict):
                continue
            tid = str(task.get("task_id") or task.get("id") or "")
            if tid == exclude_task_id:
                continue
            if task.get("type") not in TASK_TYPES.values():
                continue
            if task.get("status") not in TERMINAL:
                return True
        return False

    def _spawn(self, task_id: str, body: dict[str, Any] | None) -> None:
        def work() -> None:
            try:
                self.run(task_id, body)
            finally:
                with self._lock:
                    self._active_tasks.discard(task_id)
                self._slots.release()

        threading.Thread(target=work, name=f"easycolab-h3-{task_id[-8:]}", daemon=True).start()

    def submit(self, data: dict[str, Any]) -> dict[str, Any]:
        cfg = self.get_config()
        if not str(cfg.get("effective_base_url") or cfg.get("base_url") or "").strip():
            raise ValueError("请先在设置中唤醒 Colab 云端 GPU，或填写有效的 Colab 云端服务地址")
        kind, prompt, spec, body, public_params = self._prepare(data)
        if not self._slots.acquire(blocking=False):
            raise RuntimeError("Colab 云端 H3 并发任务已满，请稍后再试")
        local_id = "easycolab_h3_" + uuid.uuid4().hex
        is_upscale = spec.get("role") == "upscale" or public_params.get("operation_kind") == "upscale"
        main_model = (
            f"Colab 超分 · {spec['short_label']}"
            if is_upscale
            else ("Colab · H3-Image" if spec["id"] == "minimax_h3_image" else f"Colab · {spec['short_label']}")
        )
        params: dict[str, Any] = {
            "provider": "easycolab_h3",
            "kind": kind,
            "model_id": spec["id"],
            "model_label": spec["label"],
            "main_model": main_model,
            "parameters": public_params,
            "width": public_params.get("width"),
            "height": public_params.get("height"),
            "fps": public_params.get("fps"),
            "frame_count": public_params.get("frame_count"),
            "telegram_enabled": data.get("telegram_enabled") is True,
        }
        if is_upscale:
            params["operation_kind"] = "upscale"
        if public_params.get("negative_prompt"):
            params["negative_prompt"] = public_params["negative_prompt"]
        if data.get("auto_sleep") is True or (isinstance(data.get("parameters"), dict) and data["parameters"].get("auto_sleep") is True):
            params["auto_sleep"] = True
        if public_params.get("keep_ref_video_audio") and body.get("ref_video_base64"):
            params["ref_video_audio_status"] = self._stage_ref_video_audio(
                local_id,
                str(body["ref_video_base64"]),
                str(body.get("ref_video_filename") or "guide_video.mp4"),
            )
        try:
            with self._lock:
                self._active_tasks.add(local_id)
            self.create_task(local_id, prompt, params, status="queued", task_type=TASK_TYPES[kind])
            self._spawn(local_id, body)
        except Exception:
            with self._lock:
                self._active_tasks.discard(local_id)
            self._cleanup_ref_audio(local_id)
            self._slots.release()
            raise
        return {"ok": True, "task_id": local_id, "status": "queued", "type": TASK_TYPES[kind]}

    def _store_remote_job(self, task_id: str, remote_job_id: str) -> None:
        task = self.get_task(task_id) or {}
        params = dict(task.get("params") or {})
        params["remote_job_id"] = remote_job_id
        self.update_task_fields(task_id, params=json.dumps(params, ensure_ascii=False))

    def _ensure_model_loaded(
        self,
        task_id: str,
        client: EasyColabH3Client,
        model_id: str,
        *,
        auto_load: bool,
        deadline: float,
        effective_url: str = "",
    ) -> None:
        status = client.status(model_id=model_id, touch=True)
        if self._is_model_loaded_status(model_id, status):
            return
        status, registered = self._resolve_model_status(
            client, effective_url or str(getattr(client, "base_url", "") or ""), model_id, status, allow_register=True
        )
        if not registered:
            raise RuntimeError(f"云端未能注册或识别模型 {model_id}，请检查 Colab 网络与 HuggingFace 连通性")
        if self._is_model_loaded_status(model_id, status):
            return
        if not auto_load:
            raise RuntimeError(f"云端尚未加载模型 {model_id} 到显存，请先点击「加载模型」或开启自动加载")
        reg = self._registration_kwargs(model_id)
        downloaded_count, total_count, all_downloaded = self._model_disk_flags(status)
        if total_count > 0 and not all_downloaded:
            self._invalidate_catalog_cache()
            if not status.get("is_downloading"):
                self.update_task_status(
                    task_id,
                    "queued",
                    f"正在云端下载 {model_id} 权重（{downloaded_count}/{total_count}）",
                    stage="downloading_model",
                    progress=3,
                )
                self._log_colab_runtime(
                    f"[模型下载] 开始下载 {self._model_short_label(model_id)} 权重（当前 {downloaded_count}/{total_count}）...",
                    deduplicate=True,
                )
                dl_res = client.download_model(model_id, **reg) if reg else client.download_model(model_id)
                dl_actual = str(dl_res.get("selected_model_id") or "").strip()
                if dl_actual and dl_actual != model_id:
                    raise RuntimeError(f"云端未识别模型 {model_id}（实际返回 {dl_actual}），已阻止误下载其他模型")
                with self._lock:
                    self._active_op_model_id = model_id
                    self._active_op_kind = "download"
            while time.monotonic() < deadline:
                if (self.get_task(task_id) or {}).get("status") == "canceled":
                    return
                self._touch_colab_activity()
                current = client.status(model_id=model_id, touch=True)
                actual = str(current.get("selected_model_id") or "").strip()
                if actual and actual != model_id:
                    raise RuntimeError(f"云端未识别模型 {model_id}（实际返回 {actual}），请检查模型注册状态")
                c_dl, c_total, c_all = self._model_disk_flags(current)
                if c_all:
                    status = current
                    with self._lock:
                        self._active_op_kind = ""
                        self._active_op_model_id = ""
                    self._invalidate_catalog_cache()
                    self._log_colab_runtime(
                        f"[模型下载] {self._model_short_label(model_id)} 权重已下载完成（{c_dl}/{c_total}）",
                        deduplicate=True,
                    )
                    break
                raw_prog = float(current.get("task_progress") or 0.0)
                prog = int(max(3, min(12, round(3 + raw_prog * 9))))
                raw_msg = str(current.get("task_message") or f"正在云端下载 {model_id} 权重（{c_dl}/{c_total}）")
                msg, _speed = enrich_download_status_message(raw_msg, current.get("console_lines"))
                msg = msg[:240]
                self.update_task_status(task_id, "queued", msg, stage="downloading_model", progress=prog)
                self._log_colab_runtime(
                    self._format_model_op_log("download", model_id, raw_prog, msg),
                    deduplicate=True,
                    replace_key=download_log_replace_key(model_id, msg),
                )
                if not current.get("is_downloading"):
                    detail = str(current.get("task_message") or "").strip()
                    suffix = f"：{detail}" if detail and detail != "就绪" else ""
                    raise RuntimeError(
                        f"云端未能完成 {model_id} 权重下载（已就绪 {c_dl}/{c_total}）{suffix}"
                    )
                time.sleep(3)
            else:
                raise RuntimeError(f"等待云端下载 {model_id} 权重超时")

        if (self.get_task(task_id) or {}).get("status") == "canceled":
            return
        if self._is_model_loaded_status(model_id, status):
            return

        if not status.get("is_loading_vram"):
            self._touch_colab_activity()
            self._invalidate_catalog_cache()
            self.update_task_status(
                task_id, "queued", f"正在请求云端加载 {model_id} 到显存", stage="loading_model", progress=13
            )
            self._log_colab_runtime(
                f"[模型加载] 开始加载 {self._model_short_label(model_id)} 至云端显存...",
                deduplicate=True,
            )
            ld_res = client.load_model(model_id, **reg) if reg else client.load_model(model_id)
            ld_actual = str(ld_res.get("selected_model_id") or "").strip()
            if ld_actual and ld_actual != model_id:
                raise RuntimeError(f"云端未识别模型 {model_id}（实际返回 {ld_actual}），已阻止误加载其他模型")
            with self._lock:
                self._active_op_model_id = model_id
                self._active_op_kind = "load"
        while time.monotonic() < deadline:
            if (self.get_task(task_id) or {}).get("status") == "canceled":
                return
            self._touch_colab_activity()
            current = client.status(model_id=model_id, touch=True)
            if self._is_model_loaded_status(model_id, current):
                with self._lock:
                    self._active_op_kind = ""
                    self._active_op_model_id = ""
                self._invalidate_catalog_cache()
                self._log_colab_runtime(
                    f"[模型加载] {self._model_short_label(model_id)} 已加载到显存",
                    deduplicate=True,
                )
                return
            actual = str(current.get("selected_model_id") or "").strip()
            if actual and actual != model_id:
                raise RuntimeError(f"云端未识别模型 {model_id}（实际返回 {actual}），已中止加载显存")
            raw_ld_prog = float(current.get("task_progress") or 0.0)
            msg = str(current.get("task_message") or "正在加载模型到云端显存")[:200]
            prog = int(max(13, min(20, round(13 + float(current.get("task_progress") or 0.1) * 7))))
            self.update_task_status(task_id, "queued", msg, stage="loading_model", progress=prog)
            self._log_colab_runtime(
                self._format_model_op_log("load", model_id, raw_ld_prog, msg),
                deduplicate=True,
            )
            if not current.get("is_loading_vram"):
                raise RuntimeError(msg or f"云端未能将 {model_id} 加载到显存")
            time.sleep(3)
        raise RuntimeError("等待云端加载模型到显存超时")

    @staticmethod
    def _result_items(payload: dict[str, Any]) -> list[dict[str, Any]]:
        items = []
        for entry in payload.get("completed_videos") or []:
            if isinstance(entry, dict) and (entry.get("video_url") or entry.get("filename")):
                items.append(entry)
        if not items and (payload.get("video_url") or payload.get("filename")):
            items.append({
                "filename": payload.get("filename"),
                "video_url": payload.get("video_url") or f"/minimax_api/media/{payload.get('filename')}",
                "seed": payload.get("seed"),
            })
        return items

    @staticmethod
    def _extension(kind: str, content_type: str, url: str) -> str:
        clean_type = str(content_type or "").split(";", 1)[0].strip().lower()
        allowed = {
            "image": {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp", "image/avif": ".avif"},
            "video": {"video/mp4": ".mp4", "video/quicktime": ".mov", "video/webm": ".webm"},
        }[kind]
        if clean_type in allowed:
            return allowed[clean_type]
        suffix = Path(urlparse(url).path).suffix.lower()
        if suffix in allowed.values():
            return suffix
        return ".png" if kind == "image" else ".mp4"

    @staticmethod
    def _sidecar_text(task: dict[str, Any]) -> str:
        lines = [str(task.get("prompt") or "").strip()]
        params = task.get("params") if isinstance(task.get("params"), dict) else {}
        inner = params.get("parameters") if isinstance(params.get("parameters"), dict) else {}
        if inner.get("soundscape_prompt"):
            lines.append(f"Soundscape: {inner['soundscape_prompt']}")
        if inner.get("music_prompt"):
            lines.append(f"Music: {inner['music_prompt']}")
        if inner.get("keep_ref_video_audio"):
            lines.append("Keep Ref Video Audio: true")
        if inner.get("lora_enabled") is True:
            lines.append(f"LoRA: kook_minimax_h3_image_chenxing (strength={inner.get('lora_strength', 0.8)})")
        elif inner.get("lora_enabled") is False:
            lines.append("LoRA: disabled")
        if params.get("negative_prompt"):
            lines.append(f"Negative: {params['negative_prompt']}")
        return "\n".join(part for part in lines if part) + "\n"

    def _archive(
        self,
        task_id: str,
        task: dict[str, Any],
        payload: dict[str, Any],
        client: EasyColabH3Client,
        *,
        archive_meta: dict[str, Any] | None = None,
    ) -> list[Path]:
        params = task.get("params") if isinstance(task.get("params"), dict) else {}
        inner = params.get("parameters") if isinstance(params.get("parameters"), dict) else {}
        kind = str(params.get("kind") or "video")
        want_ref_audio = (kind == "video") and bool(
            inner.get("keep_ref_video_audio") or params.get("keep_ref_video_audio")
        )
        ref_audio_path = self._ref_audio_path(task_id) if want_ref_audio else None
        has_staged_audio = bool(
            ref_audio_path and ref_audio_path.is_file() and ref_audio_path.stat().st_size > 0
        )
        items = self._result_items(payload)
        if not items:
            raise RuntimeError("Colab 云端任务已完成但未返回输出文件")
        folder = self.daily_output_dir()
        folder.mkdir(parents=True, exist_ok=True)
        sidecar = self._sidecar_text(task)
        paths: list[Path] = []
        mux_ok_count = 0
        mux_fail_count = 0
        for index, item in enumerate(items[:8], 1):
            media_ref = str(item.get("video_url") or item.get("filename") or "").strip()
            content, mime, resolved = client.download_media(media_ref, MAX_OUTPUT[kind])
            ext = self._extension(kind, mime, resolved)
            path = folder / f"easycolab_h3_{task_id}_{index}{ext}"
            temp = path.with_suffix(path.suffix + ".part")
            temp.write_bytes(content)
            temp.replace(path)
            if want_ref_audio and has_staged_audio and ref_audio_path is not None:
                if self._mux_ref_audio(path, ref_audio_path):
                    mux_ok_count += 1
                else:
                    mux_fail_count += 1
            txt_path = path.with_suffix(".txt")
            txt_path.write_text(sidecar, encoding="utf-8")
            if callable(self.write_prompt_sidecar):
                self.write_prompt_sidecar(path, sidecar, txt_path=txt_path)
            paths.append(path)
        if archive_meta is not None and want_ref_audio:
            if has_staged_audio:
                if mux_ok_count > 0 and mux_fail_count == 0:
                    archive_meta["ref_video_audio_preserved"] = True
                    archive_meta["ref_video_audio_status"] = "preserved"
                elif mux_ok_count > 0:
                    archive_meta["ref_video_audio_preserved"] = True
                    archive_meta["ref_video_audio_status"] = "partial_mux_failed"
                else:
                    archive_meta["ref_video_audio_preserved"] = False
                    archive_meta["ref_video_audio_status"] = "mux_failed"
            elif params.get("ref_video_audio_status") == "staged":
                archive_meta["ref_video_audio_preserved"] = False
                archive_meta["ref_video_audio_status"] = "staged_audio_missing"
        return paths

    def _update_result_metadata(
        self,
        task_id: str,
        kind: str,
        primary_path: Path,
        payload: dict[str, Any],
        *,
        model_load_seconds: float | None = None,
        archive_seconds: float | None = None,
        archive_meta: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        task = self.get_task(task_id) or {}
        params = dict(task.get("params") or {})
        completed = payload.get("completed_videos") if isinstance(payload.get("completed_videos"), list) else []
        first_item = next((entry for entry in completed if isinstance(entry, dict)), {})
        seed = payload.get("seed")
        if seed is None:
            seed = first_item.get("seed")
        if seed is not None:
            params["seed"] = seed
        elapsed = payload.get("elapsed")
        if elapsed is None:
            elapsed = first_item.get("elapsed")
        if elapsed is not None:
            params["elapsed_seconds"] = elapsed
        if model_load_seconds is not None and float(model_load_seconds) >= 0.5:
            params["model_load_seconds"] = round(float(model_load_seconds), 1)
        if archive_seconds is not None and float(archive_seconds) >= 0.1:
            params["archive_seconds"] = round(float(archive_seconds), 1)
        if archive_meta:
            if "ref_video_audio_preserved" in archive_meta:
                params["ref_video_audio_preserved"] = bool(archive_meta["ref_video_audio_preserved"])
            if archive_meta.get("ref_video_audio_status"):
                params["ref_video_audio_status"] = str(archive_meta["ref_video_audio_status"])
        if kind == "video" and callable(self.probe_video_metadata):
            try:
                meta = self.probe_video_metadata(primary_path) or {}
                for key in ("width", "height", "fps", "duration_seconds", "video_size_bytes"):
                    if meta.get(key) not in (None, "", 0):
                        params[key] = meta[key]
            except Exception:
                pass
        self.update_task_fields(task_id, params=json.dumps(params, ensure_ascii=False))
        return params

    def _update_video_metadata(self, task_id: str, primary_path: Path, payload: dict[str, Any]) -> None:
        self._update_result_metadata(task_id, "video", primary_path, payload)

    @staticmethod
    def _completion_progress_text(
        params: dict[str, Any],
        *,
        telegram_sent: bool = False,
    ) -> str:
        parts: list[str] = []
        elapsed = params.get("elapsed_seconds")
        if elapsed is not None:
            try:
                parts.append(f"云端推理 {float(elapsed):.1f}s")
            except (TypeError, ValueError):
                pass
        load_sec = params.get("model_load_seconds")
        if load_sec is not None:
            try:
                if float(load_sec) >= 1.0:
                    parts.append(f"模型加载 {float(load_sec):.1f}s")
            except (TypeError, ValueError):
                pass
        arch_sec = params.get("archive_seconds")
        if arch_sec is not None:
            try:
                if float(arch_sec) >= 0.1:
                    parts.append(f"下载归档 {float(arch_sec):.1f}s")
            except (TypeError, ValueError):
                pass
        if params.get("ref_video_audio_preserved") is True:
            parts.append("已保留参考视频原声")
        elif params.get("ref_video_audio_status") == "source_has_no_audio":
            parts.append("参考视频无音轨，保留云端音频")
        elif params.get("ref_video_audio_status") in {
            "mux_failed",
            "extract_failed",
            "ffmpeg_unavailable",
            "staged_audio_missing",
        }:
            parts.append("原声合入未生效，保留云端音频")
        timing_suffix = f"（{'，'.join(parts)}）" if parts else ""
        prefix_text = "Colab 超分完成" if params.get("operation_kind") == "upscale" else "Colab MiniMax H3 生成完成"
        if telegram_sent:
            return f"{prefix_text}，已发送 Telegram{timing_suffix}"
        return f"{prefix_text}{timing_suffix or '，原始文件已归档'}"

    def run(self, task_id: str, body: dict[str, Any] | None = None) -> None:
        should_auto_sleep = False
        cfg: dict[str, Any] = {}
        client: EasyColabH3Client | None = None
        with self._lock:
            self._active_tasks.add(task_id)
        try:
            task = self.get_task(task_id)
            if not task or task.get("status") in TERMINAL:
                return
            cfg = self.get_config()
            client = self._client(cfg)
            if self.colab_runtime is not None:
                self.colab_runtime.touch_activity()
            timeout_seconds = int(cfg.get("task_timeout_seconds") or 3600)
            deadline = time.monotonic() + timeout_seconds
            remote_job_id = str((task.get("params") or {}).get("remote_job_id") or "").strip()
            model_load_seconds: float | None = None

            if not remote_job_id:
                if body is None:
                    raise RuntimeError("服务重启时 Colab 云端提交结果未确认，请重新提交任务")
                model_id = str(body.get("model_id") or "")
                load_start = time.monotonic()
                self._ensure_model_loaded(
                    task_id,
                    client,
                    model_id,
                    auto_load=bool(cfg.get("auto_load_model", True)),
                    deadline=deadline,
                    effective_url=str(cfg.get("effective_base_url") or cfg.get("base_url") or "").strip(),
                )
                raw_load_elapsed = round(time.monotonic() - load_start, 1)
                if raw_load_elapsed > 0:
                    model_load_seconds = raw_load_elapsed
                if (self.get_task(task_id) or {}).get("status") == "canceled":
                    return
                self.update_task_status(task_id, "queued", "正在提交到 Colab 云端", stage="submitting", progress=22)
                submitted = client.generate(body)
                remote_job_id = str(submitted["job_id"]).strip()
                self._store_remote_job(task_id, remote_job_id)

            failures = 0
            last_poll_err = ""
            while time.monotonic() < deadline:
                if self.colab_runtime is not None:
                    self.colab_runtime.touch_activity()
                if (self.get_task(task_id) or {}).get("status") == "canceled":
                    try:
                        client.cancel()
                    except Exception:
                        pass
                    return
                try:
                    result = client.job_status(remote_job_id)
                    failures = 0
                    last_poll_err = ""
                except (requests.RequestException, RuntimeError) as exc:
                    err_text = str(exc or "").strip() or type(exc).__name__
                    err_low = err_text.lower()
                    if "job not found" in err_low or "http 404" in err_low or "鉴权失败" in err_text:
                        raise RuntimeError(
                            f"Colab 云端任务已丢失（{err_text[:160]}，云端服务可能已重启），请重新提交"
                        ) from exc
                    last_poll_err = err_text
                    failures += 1
                    if failures >= 8:
                        raise RuntimeError(
                            f"Colab 云端任务状态连续查询失败（{last_poll_err[:120]}），云端隧道可能已断开，请点击「无损探测恢复」重建连接"
                        ) from exc
                    self.update_task_status(
                        task_id,
                        "queued",
                        f"Colab 隧道查询波动，正在重试 ({failures}/8)...",
                        stage="polling_retry",
                    )
                    time.sleep(min(8, 3 + failures))
                    continue

                state = str(result.get("status") or "").lower()
                if state in {"failed", "error", "canceled", "cancelled"}:
                    raise RuntimeError(str(result.get("message") or "Colab 云端生成失败")[:300])

                if state == "completed":
                    self.update_task_status(
                        task_id, "queued", "正在下载并归档 Colab 云端原始结果", stage="archiving", progress=94
                    )
                    task = self.get_task(task_id) or task
                    kind = str((task.get("params") or {}).get("kind") or "video")
                    archive_start = time.monotonic()
                    archive_meta: dict[str, Any] = {}
                    paths = self._archive(task_id, task, result, client, archive_meta=archive_meta)
                    archive_seconds = round(time.monotonic() - archive_start, 1)
                    if (self.get_task(task_id) or {}).get("status") == "canceled":
                        return
                    merged_params = self._update_result_metadata(
                        task_id,
                        kind,
                        paths[0],
                        result,
                        model_load_seconds=model_load_seconds,
                        archive_seconds=archive_seconds,
                        archive_meta=archive_meta,
                    )
                    names = [p.name for p in paths]
                    self.update_task(
                        task_id,
                        "succeeded_no_telegram",
                        result_file=names[0],
                        result_files=json.dumps(names, ensure_ascii=False),
                        stage="done",
                        progress=100,
                        progress_text=self._completion_progress_text(merged_params, telegram_sent=False),
                    )
                    if (task.get("params") or {}).get("telegram_enabled"):
                        try:
                            label = (task.get("params") or {}).get("model_label", "MiniMax H3")
                            for path in paths:
                                self.send_document(path, f"Colab 云端 · {label}"[:100])
                            self.update_task(
                                task_id,
                                "succeeded",
                                result_file=names[0],
                                stage="done",
                                progress_text=self._completion_progress_text(merged_params, telegram_sent=True),
                            )
                        except Exception as exc:
                            self.update_task(
                                task_id,
                                "telegram_failed",
                                result_file=names[0],
                                error=f"结果已归档，Telegram 发送失败：{exc}",
                                stage="telegram",
                            )
                    if (task.get("params") or {}).get("auto_sleep"):
                        should_auto_sleep = True
                    return

                raw_progress = float(result.get("progress") or 0.0)
                pct = int(max(10, min(92, round(raw_progress * 90 if raw_progress <= 1.0 else raw_progress))))
                msg = str(result.get("message") or "Colab 云端 MiniMax H3 生成中")[:200]
                self.update_task_status(task_id, "queued", msg, stage=state or "running", progress=pct)
                time.sleep(2.5)

            raise RuntimeError("Colab 云端任务等待超时，请检查 Colab 运行状态")
        except Exception as exc:
            if (self.get_task(task_id) or {}).get("status") != "canceled":
                message = str(exc)[:400] or "Colab 云端 MiniMax H3 任务失败"
                self.update_task(
                    task_id, "failed", error=message, stage="failed", progress_text=message, progress=100
                )
        finally:
            try:
                final_task = self.get_task(task_id)
                if not final_task or final_task.get("status") in TERMINAL:
                    self._cleanup_ref_audio(task_id)
            except Exception:
                pass
            with self._lock:
                self._active_tasks.discard(task_id)
                no_other_active = len(self._active_tasks) == 0
            if should_auto_sleep and no_other_active and not self._has_other_pending_tasks(task_id):
                try:
                    latest_cfg = self.get_config() or cfg
                    if latest_cfg.get("connection_source") == "managed_colab" and self.colab_runtime is not None:
                        self.colab_runtime.stop_runtime(scope="current")
                    elif client is not None:
                        client.disconnect()
                except Exception:
                    pass

    def recover(self) -> None:
        """Resume known EasyColab remote jobs; never replay unconfirmed submissions."""
        pending: list[str] = []
        for task in self.get_all_tasks(limit=5000):
            if task.get("type") not in TASK_TYPES.values() or task.get("status") in TERMINAL:
                continue
            remote_job_id = str((task.get("params") or {}).get("remote_job_id") or "").strip()
            if not remote_job_id:
                self.update_task(
                    task["task_id"], "failed", error="服务重启前未确认 Colab 云端任务 ID，请重新提交"
                )
                self._cleanup_ref_audio(task["task_id"])
            else:
                pending.append(task["task_id"])
        self._prune_stale_ref_audio(active_task_ids=set(pending))
        if not pending:
            return
        with self._lock:
            self._active_tasks.update(pending)

        def _recover_worker(ids: list[str]) -> None:
            for tid in ids:
                self._slots.acquire()
                try:
                    self.run(tid)
                finally:
                    with self._lock:
                        self._active_tasks.discard(tid)
                    self._slots.release()

        for index in range(min(4, len(pending))):
            batch = pending[index::4]
            threading.Thread(
                target=_recover_worker,
                args=(batch,),
                name=f"easycolab-h3-recover-{index}",
                daemon=True,
            ).start()

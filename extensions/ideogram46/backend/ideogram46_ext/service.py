"""Ideogram 4.6 orchestration: uploads, queued MLX execution, archive sidecars, Telegram delivery."""
from __future__ import annotations

import atexit
import json
from pathlib import Path
import shutil
import threading
import uuid
from typing import Any, Callable, Dict, Optional

from backend.local_image.archiving import archive_pngs
from backend.local_image.task_queue import ImageTaskQueue
from backend.local_image.uploads import ImageUploads
from . import environment
from .contracts import (
    ENGINE,
    MAX_IMAGE_UPLOAD,
    PRECISION,
    TASK_TYPE,
    TERMINAL,
    lowest_terms_aspect,
    normalize_job,
)
from .magic_prompt import CanvasMagicPrompt


def _canvas_llm_summary() -> Dict[str, str]:
    try:
        from backend.app_config import get_prompt_skill_config

        cfg = get_prompt_skill_config() or {}
        return {
            "provider": str(cfg.get("provider") or "default"),
            "model": str(cfg.get("model") or ""),
            "reasoning_effort": str(cfg.get("reasoning_effort") or "medium"),
        }
    except Exception:
        return {"provider": "", "model": "", "reasoning_effort": ""}


class Service:
    def __init__(
        self,
        data_root: str | Path,
        component_root: str | Path,
        runtime,
        *,
        create_task: Callable[..., Any],
        get_task: Callable[..., Any],
        get_all_tasks: Callable[..., Any],
        update_task: Callable[..., Any],
        update_task_status: Callable[..., Any],
        update_task_fields: Callable[..., Any],
        daily_output_dir: Callable[[], Path],
        write_prompt_sidecar: Callable[..., Any],
        send_document: Callable[..., Any],
        magic_prompt: Optional[CanvasMagicPrompt] = None,
    ) -> None:
        self.root = Path(data_root).resolve()
        self.component = Path(component_root).resolve()
        self.runtime = runtime
        self.magic_prompt = magic_prompt or getattr(runtime, "magic_prompt", None)
        self.create_task = create_task
        self.get_task = get_task
        self.get_all_tasks = get_all_tasks
        self.update_task = update_task
        self.update_task_status = update_task_status
        self.update_task_fields = update_task_fields
        self.daily_output_dir = daily_output_dir
        self.write_prompt_sidecar = write_prompt_sidecar
        self.send_document = send_document

        self.uploads = ImageUploads(self.root / "uploads", limit=MAX_IMAGE_UPLOAD)
        self.queue = ImageTaskQueue(
            self.root,
            runtime,
            get_task=get_task,
            update_task=update_task,
            update_task_status=update_task_status,
            publish=self._archive,
            label="Ideogram 4.6",
            terminal=TERMINAL,
        )
        self._lock = threading.RLock()
        self._closed = False
        atexit.register(self.close)

    def status(self, *, refresh: bool = False) -> Dict[str, Any]:
        info = self.runtime.status(refresh=refresh)
        return {
            **info,
            "llm_config": _canvas_llm_summary(),
        }

    def bind_models(self, body: Any) -> Dict[str, Any]:
        if not isinstance(body, dict):
            raise ValueError("请求体必须是对象")
        model_dir = str(body.get("model_dir") or "").strip()
        tokenizer_dir = str(body.get("tokenizer_dir") or "").strip()
        with self._lock:
            self.runtime.close_idle()
            result = environment.bind_models(self.component, model_dir, tokenizer_dir=tokenizer_dir)
            self.runtime.invalidate_cache()
        return {**result, "status": self.status(refresh=True)}

    def unload(self) -> Dict[str, Any]:
        with self._lock:
            self.runtime.close_idle()
        return {"ok": True, "unloaded": True, "status": self.status()}

    def upload_image(self, content: bytes, filename: str = "reference") -> Dict[str, Any]:
        return self.uploads.upload(content, filename)

    def preview_magic_prompt(self, body: Any) -> Dict[str, Any]:
        if not isinstance(body, dict):
            raise ValueError("请求体必须是对象")
        if self.magic_prompt is None:
            raise RuntimeError("Magic Prompt 引擎不可用")
        prompt = str(body.get("prompt") or "").strip()
        if not prompt:
            raise ValueError("缺少提示词")
        aspect_ratio = str(body.get("aspect_ratio") or "1:1").strip() or "1:1"
        raw_tokens = body.get("reference_upload_tokens") or []
        if not isinstance(raw_tokens, list):
            raise ValueError("参考图 token 列表格式无效")
        temp_dir = self.root / "jobs" / ("mp_" + uuid.uuid4().hex)
        ref_paths: list[str] = []
        try:
            if raw_tokens:
                temp_dir.mkdir(parents=True, exist_ok=True)
                for idx, tok in enumerate(raw_tokens[:4], start=1):
                    ref_paths.append(self.uploads.copy(tok, temp_dir, f"ref_{idx}"))
                if aspect_ratio == "custom" and ref_paths:
                    from PIL import Image

                    with Image.open(ref_paths[0]) as im:
                        aspect_ratio = lowest_terms_aspect(*im.size)
            expanded = self.magic_prompt.expand(
                prompt,
                aspect_ratio=aspect_ratio,
                reference_paths=ref_paths,
            )
            return {"ok": True, **expanded}
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)

    def submit(self, body: Any, *, attach_lineage: Optional[Callable[[Dict[str, Any], Dict[str, Any]], Any]] = None) -> Dict[str, Any]:
        with self._lock:
            spec = normalize_job(body)
            readiness = self.runtime.status()
            if not readiness.get("ready"):
                reasons = readiness.get("reasons") or []
                detail = reasons[0] if reasons else "Ideogram 4.6 环境或权重尚未就绪"
                raise RuntimeError(detail)

            task_id = "ideogram46_" + uuid.uuid4().hex
            directory = self.root / "jobs" / task_id
            directory.mkdir(parents=True, exist_ok=False)
            try:
                tokens = list(spec.pop("reference_upload_tokens"))
                references = [
                    self.uploads.copy(token, directory, f"reference_{index + 1}")
                    for index, token in enumerate(tokens)
                ]
                worker_spec = {**spec, "references": references}
                params: Dict[str, Any] = {
                    key: value
                    for key, value in spec.items()
                    if key != "prompt"
                }
                params.update(
                    provider="ideogram46",
                    main_model="Ideogram 4.6 · MLX BF16",
                    engine=ENGINE,
                    precision=PRECISION,
                    reference_count=len(references),
                    archive_enabled=True,
                )
                if callable(attach_lineage) and isinstance(body, dict):
                    attach_lineage(params, body)
                (directory / "submission.json").write_text(
                    json.dumps(worker_spec, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8",
                )
                self.queue.enqueue(
                    task_id,
                    worker_spec,
                    lambda: self.create_task(
                        task_id,
                        spec["prompt"],
                        params,
                        status="queued",
                        task_type=TASK_TYPE,
                    ),
                )
            except Exception:
                shutil.rmtree(directory, ignore_errors=True)
                raise

        return {"ok": True, "task_id": task_id, "status": "queued", "type": TASK_TYPE}

    def cancel(self, task_id: Any) -> Dict[str, Any]:
        clean_id = str(task_id or "").strip()
        task = self.get_task(clean_id)
        if not task or task.get("type") != TASK_TYPE:
            raise ValueError("Ideogram 4.6 任务不存在")
        self.queue.cancel(task["task_id"])
        return {"ok": True, **(self.get_task(task["task_id"]) or task)}

    def _archive(self, task_id: str, result: Dict[str, Any]) -> None:
        task = self.get_task(task_id)
        if not task:
            raise RuntimeError("Ideogram 4.6 任务状态不存在")
        magic_info = result.get("magic_prompt") if isinstance(result.get("magic_prompt"), dict) else {}
        enriched_params = dict(task.get("params") or {})
        if magic_info:
            enriched_params["magic_prompt_provider"] = str(magic_info.get("provider") or "")
            enriched_params["magic_prompt_model"] = str(magic_info.get("model") or "")
            enriched_params["magic_prompt_seconds"] = float(magic_info.get("elapsed_seconds") or 0.0)
            enriched_params["magic_prompt_caption"] = str(magic_info.get("caption") or "")
            if magic_info.get("brief"):
                enriched_params["magic_prompt_brief"] = str(magic_info.get("brief") or "")
        metadata = {
            "engine": ENGINE,
            "precision": PRECISION,
            "seed": result.get("seed"),
            "seeds": result.get("seeds"),
            "magic_prompt": magic_info,
        }
        images, params = archive_pngs(
            task_id,
            {**task, "params": enriched_params},
            result,
            directory=self.daily_output_dir(),
            write_prompt_sidecar=self.write_prompt_sidecar,
            metadata=metadata,
            suffix=".ideogram46.json",
        )
        names = [path.name for path in images]
        self.update_task_fields(task_id, params=json.dumps(params, ensure_ascii=False))
        self.update_task(
            task_id,
            "succeeded_no_telegram",
            result_file=names[0],
            result_files=json.dumps(names),
            stage="done",
            progress=100,
            progress_text="Ideogram 4.6 生成完成，原图已归档",
        )
        if params.get("telegram_enabled"):
            try:
                for image in images:
                    self.send_document(image, "Ideogram 4.6 · MLX BF16 本地生成")
                self.update_task(
                    task_id,
                    "succeeded",
                    stage="done",
                    progress=100,
                    progress_text="Ideogram 4.6 生成完成，已发送 Telegram",
                )
            except Exception as exc:
                self.update_task(
                    task_id,
                    "telegram_failed",
                    stage="telegram",
                    progress=100,
                    progress_text="原图已归档，Telegram 发送失败",
                    error=str(exc)[:1000],
                )

    def recover(self) -> int:
        count = 0
        for task in self.get_all_tasks(limit=5000):
            if task.get("type") == TASK_TYPE and task.get("status") not in TERMINAL:
                self.update_task(
                    task["task_id"],
                    "failed",
                    error="服务重启，请重新提交 Ideogram 4.6 任务",
                    stage="failed",
                    progress=100,
                    progress_text="服务已重启",
                )
                count += 1
        return count

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self.queue.close()
        self.runtime.close()

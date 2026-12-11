"""Supervised resident MLX BF16 runtime + pre-lock Canvas LLM Magic Prompt phase."""
from __future__ import annotations

import json
import os
from pathlib import Path
import time
from typing import Any, Callable, Dict, Optional

from backend.local_image.runtime import JsonLineRuntime, LocalImageCancelled, LocalImageError
from . import environment
from .contracts import EVENT_PREFIX, IDLE_SECONDS, TIMEOUT_SECONDS
from .magic_prompt import CanvasMagicPrompt

WORKER = Path(__file__).with_name("worker.py")


class Ideogram46RuntimeError(LocalImageError):
    """Raised when Ideogram 4.6 execution fails or environment/models are unready."""


class Ideogram46Cancelled(LocalImageCancelled):
    """Raised when an Ideogram 4.6 task is cancelled."""


class Ideogram46Runtime(JsonLineRuntime):
    """Resident child-process runtime sharing components/.local-inference.lock."""

    def __init__(
        self,
        component_root: str | Path,
        *,
        app_data_dir: str | Path,
        project_root: str | Path,
        before_load: Optional[Callable[[], Any]] = None,
        magic_prompt: Optional[CanvasMagicPrompt] = None,
        timeout: int = TIMEOUT_SECONDS,
        idle_seconds: int = IDLE_SECONDS,
        worker: Path = WORKER,
        status_reader=environment.status,
    ) -> None:
        super().__init__(
            component_root,
            worker=worker,
            label="Ideogram 4.6",
            prefix=EVENT_PREFIX,
            error=Ideogram46RuntimeError,
            cancelled_error=Ideogram46Cancelled,
            before_load=before_load,
            timeout=timeout,
            idle_seconds=idle_seconds,
        )
        self.app_data_dir = Path(app_data_dir).resolve()
        self.project_root = Path(project_root).resolve()
        self.magic_prompt = magic_prompt
        self._status_reader = status_reader
        self._env_cache: tuple[str, float, Dict[str, Any]] = ("", 0.0, {})

    @property
    def python(self) -> Optional[Path]:
        return environment.shared_python(
            project_root=self.project_root,
            components=self.app_data_dir / "components",
        )

    @property
    def warm(self) -> bool:
        with self._lock:
            return bool(self._process and self._process.poll() is None)

    def invalidate_cache(self) -> None:
        self._env_cache = ("", 0.0, {})

    def status(self, *, refresh: bool = False) -> Dict[str, Any]:
        py = self.python
        py_key = str(py or "")
        prev_key, checked_at, cached_env = self._env_cache
        if refresh or not cached_env or prev_key != py_key or (time.monotonic() - checked_at) > 30.0:
            cached_env = environment.probe_environment(py)
            self._env_cache = (py_key, time.monotonic(), cached_env)
        info = self._status_reader(
            self.root,
            project_root=self.project_root,
            components=self.app_data_dir / "components",
            env_probe=cached_env,
        )
        info["warm"] = self.warm
        return info

    def child_environment(self) -> Dict[str, str]:
        ext_backend = Path(__file__).resolve().parents[1]
        env = {
            key: value
            for key, value in os.environ.items()
            if key in ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "USER")
        }
        env.update(
            {
                "PYTHONPATH": os.pathsep.join([str(ext_backend), str(self.project_root)]),
                "HF_HUB_OFFLINE": "1",
                "TRANSFORMERS_OFFLINE": "1",
                "HF_HUB_DISABLE_IMPLICIT_TOKEN": "1",
                "PYTHONUNBUFFERED": "1",
                "MLX_ENABLE_TF32": "0",
            }
        )
        return env

    def execute(self, spec: Dict[str, Any], directory: Path, cancelled: Any, progress: Any) -> Dict[str, Any]:
        directory = Path(directory).resolve()
        magic_info: Dict[str, Any] = {
            "mode": str(spec.get("magic_prompt_mode") or "off"),
            "caption": str(spec.get("prompt") or ""),
            "brief": None,
            "provider": "",
            "model": "",
            "fallback": "",
            "warnings": [],
            "elapsed_seconds": 0.0,
        }
        effective_spec = dict(spec)

        if magic_info["mode"] == "api":
            if cancelled.is_set():
                raise self.cancelled_error("任务已取消")
            if self.magic_prompt is None:
                raise self.error("Magic Prompt 引擎未配置")
            progress(0.04, "正在通过画布 LLM API 扩写 Magic Prompt…")
            expanded = self.magic_prompt.expand(
                spec["prompt"],
                aspect_ratio=str(spec.get("aspect_ratio") or "1:1"),
                reference_paths=spec.get("references") or [],
                cancelled=cancelled.is_set,
            )
            if cancelled.is_set():
                raise self.cancelled_error("任务已取消")
            magic_info = {
                "mode": expanded.get("mode") or "api",
                "caption": str(expanded["caption"]),
                "brief": expanded.get("brief"),
                "provider": str(expanded.get("provider") or ""),
                "model": str(expanded.get("model") or ""),
                "fallback": str(expanded.get("fallback") or ""),
                "warnings": list(expanded.get("warnings") or []),
                "elapsed_seconds": float(expanded.get("elapsed_seconds") or 0.0),
            }
            (directory / "magic_prompt.json").write_text(
                json.dumps(magic_info, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            effective_spec["effective_prompt"] = magic_info["caption"]
            progress(0.09, "Magic Prompt 扩写完成，等待本地推理资源…")
        else:
            effective_spec["effective_prompt"] = str(spec["prompt"])

        if cancelled.is_set():
            raise self.cancelled_error("任务已取消")

        # Acquire shared local GPU/Metal lock AFTER external Magic Prompt finishes.
        result = super().execute(effective_spec, directory, cancelled, progress)
        if result.get("generation_timing") and magic_info["elapsed_seconds"] > 0:
            timing = dict(result["generation_timing"])
            timing["magic_prompt_seconds"] = round(float(magic_info["elapsed_seconds"]), 3)
            result = {**result, "generation_timing": timing}
        return {**result, "magic_prompt": magic_info}

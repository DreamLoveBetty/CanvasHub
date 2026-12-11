"""Resident JSON-lines pure-MLX BF16 worker for Ideogram 4.6.

Runs strictly inside CanvasHub's shared main .venv Python process; never imported by server.py.
"""
from __future__ import annotations

import gc
import json
import os
from pathlib import Path
import sys
import time
import traceback
from typing import Any

_EXT_BACKEND = Path(__file__).resolve().parents[1]
_PROJECT_ROOT = Path(__file__).resolve().parents[4]
for _p in (str(_EXT_BACKEND), str(_PROJECT_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from ideogram46_ext import environment  # noqa: E402
from ideogram46_ext.contracts import ENGINE, EVENT_PREFIX, PRECISION  # noqa: E402
from ideogram46_ext.mlx_engine.pipeline import GenerationCancelled, MlxIdeogram4_6Pipeline  # noqa: E402


def _emit(event: str, **extra: Any) -> None:
    print(EVENT_PREFIX + json.dumps({"event": event, **extra}, ensure_ascii=False), flush=True)


def _model_signature(comfy_dir: Path, tokenizer_dir: Path) -> tuple[Any, ...]:
    items: list[tuple[str, int]] = []
    for path in (
        comfy_dir / "diffusion_models" / "ideogram_4.6_bf16.safetensors",
        comfy_dir / "text_encoders" / "qwen3vl_8b_int8_convrot.safetensors",
        comfy_dir / "vae" / "flux2-vae.safetensors",
        tokenizer_dir / "tokenizer.json",
    ):
        stat = path.stat()
        items.append((str(path), stat.st_mtime_ns))
    return tuple(items)


class Worker:
    def __init__(self, root: str | Path) -> None:
        self.root = Path(root).resolve()
        self.pipeline: MlxIdeogram4_6Pipeline | None = None
        self.signature: tuple[Any, ...] | None = None
        self.load_timings: dict[str, Any] = {}

    def generate(self, request: dict[str, Any]) -> dict[str, Any]:
        import mlx.core as mx
        from PIL import Image

        started = time.monotonic()
        directory = Path(request["job_dir"]).resolve()
        cancel_file = Path(request["cancel_file"])
        spec = request["spec"]

        def is_cancelled() -> bool:
            return cancel_file.exists()

        if is_cancelled():
            raise GenerationCancelled("任务已取消")

        comfy_dir, tokenizer_dir, _ = environment.resolve_model_paths(self.root)
        if comfy_dir is None or tokenizer_dir is None:
            raise RuntimeError("Ideogram 4.6 权重目录未配置或缺少文件")
        check = environment.inspect_models(comfy_dir, tokenizer_dir)
        if not check["ready"]:
            raise RuntimeError("；".join(check["reasons"]))

        sig = _model_signature(comfy_dir, tokenizer_dir)
        load_seconds = 0.0
        if self.pipeline is None or self.signature != sig:
            t_load = time.monotonic()
            self.pipeline = None
            self.signature = None
            gc.collect()
            mx.clear_cache()
            mx.set_cache_limit(1024**3)
            _emit("progress", ratio=0.10, stage="加载 Ideogram 4.6 MLX BF16 模型…")
            if is_cancelled():
                raise GenerationCancelled("任务已取消")
            pipe, timings = MlxIdeogram4_6Pipeline.from_comfy_weights(
                comfy_dir=comfy_dir,
                tokenizer_dir=tokenizer_dir,
                dtype=mx.bfloat16,
            )
            self.pipeline = pipe
            self.signature = sig
            self.load_timings = timings
            load_seconds = time.monotonic() - t_load
        else:
            mx.set_cache_limit(1024**3)
            _emit("progress", ratio=0.12, stage="复用已热载入 Ideogram 4.6 模型")

        if is_cancelled():
            raise GenerationCancelled("任务已取消")

        ref_images: list[Image.Image] = []
        for raw_path in spec.get("references") or []:
            with Image.open(raw_path) as opened:
                ref_images.append(opened.convert("RGB"))

        effective_prompt = str(spec.get("effective_prompt") or spec["prompt"])
        image_count = int(spec.get("image_count") or 1)
        base_seed = int(spec["seed"])
        width = int(spec["width"])
        height = int(spec["height"])
        steps = int(spec["steps"])
        snapback = bool(spec.get("snapback", True))

        paths: list[str] = []
        seeds: list[int] = []
        denoise_seconds = 0.0
        inference_seconds = 0.0
        save_seconds = 0.0

        assert self.pipeline is not None
        for index in range(image_count):
            if is_cancelled():
                raise GenerationCancelled("任务已取消")
            seed = (base_seed + index) % (2**32)

            def on_progress(local_ratio: float, stage: str, idx: int = index) -> None:
                global_ratio = 0.12 + 0.82 * ((idx + max(0.0, min(1.0, local_ratio))) / max(image_count, 1))
                prefix = f"第 {idx + 1}/{image_count} 张 · " if image_count > 1 else ""
                _emit("progress", ratio=round(global_ratio, 4), stage=f"{prefix}{stage}")

            t_img0 = time.monotonic()
            out_img, img_timings = self.pipeline.generate(
                effective_prompt,
                reference_images=ref_images or None,
                height=height,
                width=width,
                num_steps=steps,
                seed=seed,
                snapback=snapback,
                progress_callback=on_progress,
                cancel_check=is_cancelled,
            )
            img_elapsed = time.monotonic() - t_img0
            denoise_seconds += float(img_timings.get("denoise_seconds") or img_timings.get("dit_12step_seconds") or 0.0)
            inference_seconds += img_elapsed

            if is_cancelled():
                raise GenerationCancelled("任务已取消")

            t_save0 = time.monotonic()
            destination = directory / f"output_{index + 1}.png"
            pending = destination.with_suffix(".png.part")
            out_img.convert("RGB").save(pending, format="PNG")
            os.replace(pending, destination)
            save_seconds += time.monotonic() - t_save0
            paths.append(str(destination))
            seeds.append(seed)
            del out_img
            gc.collect()
            mx.clear_cache()

        return {
            "paths": paths,
            "seed": base_seed,
            "seeds": seeds,
            "precision": PRECISION,
            "engine": ENGINE,
            "generation_timing": {
                "schema_version": 1,
                "local_inference": True,
                "model_load_seconds": round(load_seconds, 3),
                "inference_seconds": round(inference_seconds, 3),
                "denoise_seconds": round(denoise_seconds, 3),
                "save_seconds": round(save_seconds, 3),
                "total_seconds": round(time.monotonic() - started, 3),
            },
        }


def main() -> int:
    from backend.local_image.parent_watch import start_parent_watch

    start_parent_watch()
    if len(sys.argv) < 2:
        _emit("error", job_id="", message="Ideogram 4.6 worker 缺少组件目录参数")
        return 2

    worker = Worker(sys.argv[1])
    while True:
        raw = sys.stdin.readline()
        if not raw:
            break
        line = raw.strip()
        if not line:
            continue
        try:
            request = json.loads(line)
        except ValueError as exc:
            _emit("error", job_id="", message=f"请求 JSON 无效：{exc}")
            continue
        if not isinstance(request, dict):
            continue
        cmd = request.get("command")
        if cmd == "shutdown":
            break
        if cmd != "generate":
            continue
        job_id = str(request.get("job_id") or "")
        try:
            _emit("result", job_id=job_id, **worker.generate(request))
        except GenerationCancelled as exc:
            _emit("cancelled", job_id=job_id, message=str(exc) or "任务已取消")
        except Exception as exc:
            worker.pipeline = None
            worker.signature = None
            gc.collect()
            traceback.print_exc()
            _emit("error", job_id=job_id, message=str(exc)[:1600] or type(exc).__name__)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

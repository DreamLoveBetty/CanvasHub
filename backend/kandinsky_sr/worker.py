"""Pure-MLX worker for Kandinsky ImageSR 2.0 on Apple Silicon macOS.

Runs strictly in a child process; never imported by the HTTP server process.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import threading
import time
from typing import Any, Dict

EVENT_PREFIX = "KSR_EVENT "


def _emit(event: str, **payload: Any) -> None:
    print(EVENT_PREFIX + json.dumps({"event": event, **payload}, ensure_ascii=False), flush=True)


def _start_parent_watch() -> None:
    value = os.environ.get("CANVASHUB_IMAGE_PARENT_PID", "")
    if not value.isdigit() or os.name != "posix":
        return
    parent = int(value)

    def watch() -> None:
        while os.getppid() == parent:
            time.sleep(0.25)
        os._exit(0)

    threading.Thread(target=watch, name="ksr-parent-watch", daemon=True).start()


def _extract_rgb_and_alpha(source_path: Path):
    from PIL import Image, ImageOps

    with Image.open(source_path) as opened:
        transposed = ImageOps.exif_transpose(opened)
        icc_profile = transposed.info.get("icc_profile")
        alpha = None
        if transposed.mode in ("RGBA", "LA", "PA"):
            rgba = transposed.convert("RGBA")
            alpha = rgba.getchannel("A")
            rgb = rgba.convert("RGB")
        elif "transparency" in transposed.info:
            rgba = transposed.convert("RGBA")
            alpha = rgba.getchannel("A")
            rgb = rgba.convert("RGB")
        else:
            rgb = transposed.convert("RGB")
        if icc_profile:
            rgb.info["icc_profile"] = icc_profile
        input_w, input_h = rgb.size
        return rgb, alpha, input_w, input_h


def _save_png_atomic(image, output_path: Path) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = output_path.with_name(output_path.name + ".ksr-tmp.png")
    try:
        image.save(tmp, format="PNG", optimize=True)
        os.replace(tmp, output_path)
    finally:
        tmp.unlink(missing_ok=True)


def _clear_mlx_cache(mx) -> None:
    clear = getattr(mx, "clear_cache", None)
    if callable(clear):
        clear()
        return
    metal = getattr(mx, "metal", None)
    legacy_clear = getattr(metal, "clear_cache", None)
    if callable(legacy_clear):
        legacy_clear()


def run_job(request_path: Path) -> Dict[str, Any]:
    spec = json.loads(request_path.read_text(encoding="utf-8"))
    source_path = Path(spec["input_path"])
    output_path = Path(spec["output_path"])
    model_dir = Path(spec["model_dir"])
    upscale_factor = int(spec["upscale_factor"])
    creativity = int(spec["creativity"])
    overlap = float(spec["overlap"])
    model_id = str(spec.get("model") or "kandinsky-imagesr-2.0")
    vae_precision = str(spec.get("vae_precision") or "auto").strip().lower()

    import mlx.core as mx
    import mlx.nn as nn
    import numpy as np
    from PIL import Image

    from mlx_kandinsky_imagesr import KandinskyImageSRPipeline
    from mlx_kandinsky_imagesr.image_processor import array_to_pil, image_to_array
    from mlx_kandinsky_imagesr.tiling import boundary_aware_window, pad_to_min_tile, tile_positions
    from mlx_kandinsky_imagesr.weights import load_configs, load_transformer, load_vae

    _emit("progress", percent=6, stage="正在加载 Kandinsky SR 2.0 (MLX) 权重...")
    pipeline_cfg, transformer_cfg, vae_cfg = load_configs(model_dir)
    vae_dtype = mx.bfloat16 if vae_precision == "bf16" else mx.float32
    vae = load_vae(model_dir, vae_cfg, dtype=vae_dtype)
    transformer = load_transformer(model_dir, transformer_cfg, dtype=mx.bfloat16, quantize="none")
    mx.eval(vae.parameters(), transformer.parameters())
    pipe = KandinskyImageSRPipeline(transformer=transformer, vae=vae, config=pipeline_cfg)

    rgb, alpha, input_w, input_h = _extract_rgb_and_alpha(source_path)
    timestep = pipe._resolve_timestep(upscale_factor, None, creativity)
    tile_size = int(pipe.config.tile_size)
    lq_tile = tile_size // upscale_factor
    stride = max(1, int(lq_tile * (1.0 - overlap)))

    input_arr = image_to_array(rgb)
    padded, original_h, original_w = pad_to_min_tile(input_arr, lq_tile)
    tops = tile_positions(padded.shape[1], lq_tile, stride)
    lefts = tile_positions(padded.shape[2], lq_tile, stride)
    cells = [(row, col) for row in range(len(tops)) for col in range(len(lefts))]
    total = max(1, len(cells))

    output_h = padded.shape[1] * upscale_factor
    output_w = padded.shape[2] * upscale_factor
    acc_np = np.zeros((output_h, output_w, 3), dtype=np.float32)
    wgt_np = np.zeros((output_h, output_w, 1), dtype=np.float32)
    bicubic = nn.Upsample(scale_factor=upscale_factor, mode="cubic", align_corners=False)

    _emit("progress", percent=12, done=0, total=total, stage=f"准备超分 {total} 个分块 (mlx)")

    for done, (row, col) in enumerate(cells, start=1):
        top, left = tops[row], lefts[col]
        tile = padded[:, top : top + lq_tile, left : left + lq_tile, :]
        tile_hr = mx.clip(bicubic(tile), 0.0, 1.0)
        pred = pipe._infer_tiles(tile_hr, timestep)
        mx.eval(pred)
        pred_np = np.asarray(pred[0], dtype=np.float32)
        if not np.isfinite(pred_np).all():
            raise RuntimeError("Kandinsky SR 推理输出包含无效数值 (NaN/Inf)")
        window = boundary_aware_window(
            tile_size,
            tile_size,
            top=row == 0,
            bottom=row == len(tops) - 1,
            left=col == 0,
            right=col == len(lefts) - 1,
        )
        win_np = np.asarray(window, dtype=np.float32)[:, :, None]
        top_hr, left_hr = top * upscale_factor, left * upscale_factor
        acc_np[top_hr : top_hr + tile_size, left_hr : left_hr + tile_size, :] += pred_np * win_np
        wgt_np[top_hr : top_hr + tile_size, left_hr : left_hr + tile_size, :] += win_np

        percent = 12 + int(round((done / total) * 78))
        _emit("progress", percent=percent, done=done, total=total, stage=f"超分分块 {done}/{total}")

    merged = acc_np / np.maximum(wgt_np, 1e-6)
    cropped = merged[: original_h * upscale_factor, : original_w * upscale_factor, :]
    if not np.isfinite(cropped).all():
        raise RuntimeError("Kandinsky SR 合并输出包含无效数值 (NaN/Inf)")

    result_image = array_to_pil(mx.array(cropped[None, ...], dtype=mx.float32))
    final_size = (input_w * upscale_factor, input_h * upscale_factor)
    if result_image.size != final_size:
        result_image = result_image.resize(final_size, Image.Resampling.LANCZOS)
    if alpha is not None:
        resized_alpha = alpha.resize(final_size, Image.Resampling.LANCZOS)
        result_image = result_image.convert("RGBA")
        result_image.putalpha(resized_alpha)

    _emit("progress", percent=94, stage="正在保存超分图片...")
    _save_png_atomic(result_image, output_path)

    del acc_np, wgt_np, merged, cropped, pipe, transformer, vae
    _clear_mlx_cache(mx)

    return {
        "input_width": input_w,
        "input_height": input_h,
        "output_width": final_size[0],
        "output_height": final_size[1],
        "scale": upscale_factor,
        "model": model_id,
        "device": "mlx",
        "tiles": total,
    }


def main(argv=None) -> int:
    _start_parent_watch()
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 1:
        _emit("error", message="worker 参数数量无效")
        return 2
    try:
        result = run_job(Path(args[0]))
    except Exception as exc:
        _emit("error", message=str(exc) or type(exc).__name__)
        return 1
    _emit("result", **result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

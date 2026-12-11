"""Colab runtime addon switching MiniMax-H3-Image to native ComfyUI Pruned BF16,
adding TriPRISM 3-way merge, Kandinsky ImageSR/VSR 2.0 & ReCaVSR upscaling,
multi-model ComfyUI VRAM co-residency, and live HuggingFace download speed."""
from __future__ import annotations

from collections import deque
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
import re
import shutil
import struct
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Any


H3_IMAGE_UNET = "minimax_h3_image_pruned_bf16.safetensors"
H3_IMAGE_CLIP = "qwen3vl_32b_heretic_minimax_h3_nvfp4.safetensors"
H3_IMAGE_VAE = "minimax_h3_image_vae_fp16.safetensors"
H3_IMAGE_CHENXING_LORA = "kook_minimax_h3_image_chenxing.safetensors"
H3_IMAGE_CHENXING_LORA_MS_REPO = "KookYan/KOOK-Minimax-H3-image-chenxing-AIGC"
H3_IMAGE_CHENXING_LORA_MS_FILE = "KOOK-Minimax-H3-image-尘星.safetensors"
H3_IMAGE_CHENXING_LORA_REPO_SPEC = (
    f"gdrive_env:CANVASHUB_H3_IMAGE_LORA_GDRIVE_ID|modelscope:{H3_IMAGE_CHENXING_LORA_MS_REPO}"
)
H3_IMAGE_OPTS_PREFIX = "__canvashub_h3_image_opts__:"
H3_IMAGE_LORA_DEFAULT_STRENGTH = 0.8
H3_IMAGE_REPO_ID = "Comfy-Org/MiniMax-H3-Image"
H3_IMAGE_CLIP_REPO_ID = "Momoking/Qwen3-VL-32B-Heretic-MiniMax-H3-NVFP4"
H3_IMAGE_APPROX_GB = 53.47

TRIPRISM_MODEL_ID = "minimax_h3_triprism"
TRIPRISM_REPO_ID = "OliviaRossi/Minimax-H3-Sulphur3-10Erosmax-SingularityV2-TriPrism"
TRIPRISM_UNET = "Sulphur3_10ErosMax_SingularityV2_TriPRISM_dmad_pdmd_realism_bf16.safetensors"
TRIPRISM_VIDEO_VAE = "minimax_h3_video_vae_int8_convrot.safetensors"
TRIPRISM_AUDIO_VAE = "minimax_h3_audio_vae_fp32.safetensors"
TRIPRISM_VIDEO_VAE_REPO_ID = "Comfy-Org/MiniMax-H3"
TRIPRISM_APPROX_GB = 55.33

SULPHUR3_PIH3_MODEL_ID = "minimax_h3_sulphur3_pih3"
SULPHUR3_REPO_ID = "SulphurAI/Sulphur-3"
SULPHUR3_UNET = "s3.safetensors"
PIH3_REPO_ID = "Lakonik/pi-H3"
PIH3_4STEP_LORA = "pi_h3_1_5_4step_adapter.safetensors"
PIH3_4STEP_LORA_REPO_PATH = "pi_h3_1_5_4step_adapter/diffusion_pytorch_model.safetensors"
SULPHUR3_PIH3_APPROX_GB = 55.72
PIFLOW_NODE_SPEC = {
    "type": "git",
    "name": "ComfyUI-piFlow",
    "url": "https://github.com/Lakonik/ComfyUI-piFlow.git",
    "subdir": "ComfyUI-piFlow",
}
SPARK_H3_NODE_BY_CAP = {
    (12, 0): ("sm120", "MiniMaxH3SparkAttentionSM120"),
    (8, 9): ("sm89", "MiniMaxH3SparkAttentionSM89"),
    (8, 6): ("sm86", "MiniMaxH3SparkAttentionSM86"),
}
SPARK_H3_NODE_PREFIX = "MiniMaxH3SparkAttention"
SPARK_H3_DEFAULT_MODE = "fidelity"
SPARK_H3_DEFAULT_WARMUP_RATIO = 0.2
SPARK_H3_RELEASE_BASE = "https://github.com/zechengtang/Spark-H3/releases/download/comfyui-v0.2.0"

KANDINSKY_IMAGE_SR_MODEL_ID = "kandinsky_image_sr"
KANDINSKY_VIDEO_SR_MODEL_ID = "kandinsky_video_sr"
RECAVSR_MODEL_ID = "recavsr_upscaler"
KANDINSKY_SR_REPO_ID = "PedroMarinhoDev/Kandinsky-SR-ComfyUI"
FLUX1_VAE_REPO_ID = "Comfy-Org/Lumina_Image_2.0_Repackaged"
FLUX1_VAE_FILENAME = "ae.safetensors"
FLUX1_VAE_REPO_PATH = "split_files/vae/ae.safetensors"

KANDINSKY_IMAGE_SR_BF16 = "kandinsky_image_sr_2.0_bf16.safetensors"
KANDINSKY_IMAGE_SR_INT8 = "kandinsky_image_sr_2.0_int8_convrot.safetensors"
KANDINSKY_VSR_BF16 = "kandinsky6_vsr_2.0_distilled2steps_bf16.safetensors"
KANDINSKY_VSR_INT8 = "kandinsky6_vsr_2.0_distilled2steps_int8_convrot.safetensors"
KANDINSKY_KVAE_BF16 = "kandinsky_kvae_3d_2.0_t4s16_bf16.safetensors"
KANDINSKY_LU_X2_BF16 = "kandinsky6_sr_latent_upscaler_x2_bf16.safetensors"
KANDINSKY_LU_X4_BF16 = "kandinsky6_sr_latent_upscaler_x4_bf16.safetensors"
KANDINSKY_IMAGE_SR_APPROX_GB = 13.85
KANDINSKY_VIDEO_SR_APPROX_GB = 12.43

KANDINSKY_SR_NODE_SPEC = {
    "type": "git",
    "name": "ComfyUI-KandinskySR",
    "url": "https://github.com/PedroMarinhoDev/ComfyUI-KandinskySR.git",
    "subdir": "ComfyUI-KandinskySR",
}
RECAVSR_NODE_SPEC = {
    "type": "git",
    "name": "ComfyUI-ReCaVSR",
    "url": "https://github.com/PedroMarinhoDev/ComfyUI-ReCaVSR.git",
    "subdir": "ComfyUI-ReCaVSR",
}
UPSCALE_OPTS_PREFIX = "__canvashub_upscale_opts__:"
_UPSCALER_MIN_FREE_VRAM_GB = {
    KANDINSKY_IMAGE_SR_MODEL_ID: 14.0,
    KANDINSKY_VIDEO_SR_MODEL_ID: 18.0,
    RECAVSR_MODEL_ID: 20.0,
}
_FAST_PARALLEL_MIN_BYTES = 32 * 1024 * 1024

H3_IMAGE_PACK_MODELS = [
    ("diffusion_models", H3_IMAGE_UNET, H3_IMAGE_REPO_ID, f"diffusion_models/{H3_IMAGE_UNET}", 37.47),
    ("text_encoders", H3_IMAGE_CLIP, H3_IMAGE_CLIP_REPO_ID, H3_IMAGE_CLIP, 14.61),
    ("vae", H3_IMAGE_VAE, H3_IMAGE_REPO_ID, f"vae/{H3_IMAGE_VAE}", 1.09),
    ("loras", H3_IMAGE_CHENXING_LORA, H3_IMAGE_CHENXING_LORA_REPO_SPEC, H3_IMAGE_CHENXING_LORA_MS_FILE, 0.30),
]

H3_IMAGE_CATALOG_FILES = [
    (f"diffusion_models/{H3_IMAGE_UNET}", "MiniMax-H3-Image Pruned BF16 图像主干 (37.47 GB)"),
    (f"text_encoders/{H3_IMAGE_CLIP}", "Heretic 无审核 Qwen3-VL 32B NVFP4 编码器 (14.61 GB，与视频共享)"),
    (f"vae/{H3_IMAGE_VAE}", "MiniMax-H3-Image FP16 图像 VAE (1.09 GB)"),
    (f"loras/{H3_IMAGE_CHENXING_LORA}", "KOOK 尘星写实 LoRA (0.30 GB，默认启用，优先谷歌网盘)"),
]

TRIPRISM_PACK_MODELS = [
    ("vae", TRIPRISM_VIDEO_VAE, TRIPRISM_VIDEO_VAE_REPO_ID, f"vae/{TRIPRISM_VIDEO_VAE}", 2.62),
    ("vae", TRIPRISM_AUDIO_VAE, TRIPRISM_VIDEO_VAE_REPO_ID, f"vae/{TRIPRISM_AUDIO_VAE}", 0.56),
    ("text_encoders", H3_IMAGE_CLIP, H3_IMAGE_CLIP_REPO_ID, H3_IMAGE_CLIP, 14.61),
    ("diffusion_models", TRIPRISM_UNET, TRIPRISM_REPO_ID, TRIPRISM_UNET, 37.54),
]

TRIPRISM_CATALOG_FILES = [
    (f"diffusion_models/{TRIPRISM_UNET}", "TriPRISM 三融合 BF16 DiT 主干 (37.54 GB)"),
    (f"text_encoders/{H3_IMAGE_CLIP}", "Heretic 无审核 Qwen3-VL 32B NVFP4 编码器 (14.61 GB，共享)"),
    (f"vae/{TRIPRISM_VIDEO_VAE}", "MiniMax-H3 视频 VAE int8 (2.62 GB，共享)"),
    (f"vae/{TRIPRISM_AUDIO_VAE}", "MiniMax-H3 32kHz 立体声音频 VAE fp32 (0.56 GB，共享)"),
]

SULPHUR3_PIH3_PACK_MODELS = [
    ("vae", TRIPRISM_VIDEO_VAE, TRIPRISM_VIDEO_VAE_REPO_ID, f"vae/{TRIPRISM_VIDEO_VAE}", 2.62),
    ("vae", TRIPRISM_AUDIO_VAE, TRIPRISM_VIDEO_VAE_REPO_ID, f"vae/{TRIPRISM_AUDIO_VAE}", 0.56),
    ("text_encoders", H3_IMAGE_CLIP, H3_IMAGE_CLIP_REPO_ID, H3_IMAGE_CLIP, 14.61),
    ("diffusion_models", SULPHUR3_UNET, SULPHUR3_REPO_ID, SULPHUR3_UNET, 37.46),
    ("loras", PIH3_4STEP_LORA, PIH3_REPO_ID, PIH3_4STEP_LORA_REPO_PATH, 0.47),
]

SULPHUR3_PIH3_CATALOG_FILES = [
    (f"diffusion_models/{SULPHUR3_UNET}", "Sulphur-3 满血无限制 DiT BF16 主干 s3.safetensors (37.5 GB)"),
    (f"loras/{PIH3_4STEP_LORA}", "pi-H3 1.5 纯蒸馏 4 步加速器 LoRA (0.47 GB · Non-DWD 高画质)"),
    (f"text_encoders/{H3_IMAGE_CLIP}", "Heretic 无审核 Qwen3-VL 32B NVFP4 编码器 (14.61 GB，共享)"),
    (f"vae/{TRIPRISM_VIDEO_VAE}", "MiniMax-H3 视频 VAE int8 (2.62 GB，共享)"),
    (f"vae/{TRIPRISM_AUDIO_VAE}", "MiniMax-H3 32kHz 立体声音频 VAE fp32 (0.56 GB，共享)"),
]

KANDINSKY_IMAGE_SR_PACK_MODELS = [
    (
        "diffusion_models",
        KANDINSKY_IMAGE_SR_BF16,
        KANDINSKY_SR_REPO_ID,
        f"diffusion_models/kandinsky-sr/{KANDINSKY_IMAGE_SR_BF16}",
        8.64,
    ),
    (
        "diffusion_models",
        KANDINSKY_IMAGE_SR_INT8,
        KANDINSKY_SR_REPO_ID,
        f"diffusion_models/kandinsky-sr/{KANDINSKY_IMAGE_SR_INT8}",
        4.90,
    ),
    ("vae", FLUX1_VAE_FILENAME, FLUX1_VAE_REPO_ID, FLUX1_VAE_REPO_PATH, 0.31),
]

KANDINSKY_IMAGE_SR_CATALOG_FILES = [
    (f"diffusion_models/{KANDINSKY_IMAGE_SR_BF16}", "Kandinsky ImageSR 2.0 BF16 主干 (8.64 GB)"),
    (f"diffusion_models/{KANDINSKY_IMAGE_SR_INT8}", "Kandinsky ImageSR 2.0 INT8 ConvRot 省显存主干 (4.90 GB)"),
    (f"vae/{FLUX1_VAE_FILENAME}", "FLUX.1 AE VAE (0.31 GB，非门控镜像)"),
]

KANDINSKY_VIDEO_SR_PACK_MODELS = [
    (
        "diffusion_models",
        KANDINSKY_VSR_BF16,
        KANDINSKY_SR_REPO_ID,
        f"diffusion_models/kandinsky-sr/{KANDINSKY_VSR_BF16}",
        3.04,
    ),
    (
        "diffusion_models",
        KANDINSKY_VSR_INT8,
        KANDINSKY_SR_REPO_ID,
        f"diffusion_models/kandinsky-sr/{KANDINSKY_VSR_INT8}",
        1.87,
    ),
    (
        "vae",
        KANDINSKY_KVAE_BF16,
        KANDINSKY_SR_REPO_ID,
        f"vae/kandinsky-sr/{KANDINSKY_KVAE_BF16}",
        3.32,
    ),
    (
        "latent_upscale_models",
        KANDINSKY_LU_X2_BF16,
        KANDINSKY_SR_REPO_ID,
        f"latent_upscale_models/kandinsky-sr/{KANDINSKY_LU_X2_BF16}",
        1.45,
    ),
    (
        "latent_upscale_models",
        KANDINSKY_LU_X4_BF16,
        KANDINSKY_SR_REPO_ID,
        f"latent_upscale_models/kandinsky-sr/{KANDINSKY_LU_X4_BF16}",
        2.75,
    ),
]

KANDINSKY_VIDEO_SR_CATALOG_FILES = [
    (f"diffusion_models/{KANDINSKY_VSR_BF16}", "Kandinsky 6.0 VSR 2.0 2-step DiT BF16 主干 (3.04 GB)"),
    (f"diffusion_models/{KANDINSKY_VSR_INT8}", "Kandinsky 6.0 VSR 2.0 INT8 ConvRot 主干 (1.87 GB)"),
    (f"vae/{KANDINSKY_KVAE_BF16}", "Kandinsky KVAE 3D 2.0 视频编解码器 (3.32 GB)"),
    (f"latent_upscale_models/{KANDINSKY_LU_X2_BF16}", "Kandinsky VSR ×2/×2.25 潜空间放大器 (1.45 GB)"),
    (f"latent_upscale_models/{KANDINSKY_LU_X4_BF16}", "Kandinsky VSR ×4 潜空间放大器 (2.75 GB)"),
]

_ACTIVE_JOB_CTX = threading.local()
_COMFY_STASH_CTX = threading.local()
_LORA_DOWNLOAD_LOCK = threading.Lock()
_SKIP_COMFY_TUNNEL_MARKER = "__CANVASHUB_SKIP_PUBLIC_COMFY_TUNNEL__"
_COMFY_START_WRAP_LOCK = threading.Lock()


def _is_local_comfy_ready(port: int, *, timeout: float = 2.0) -> bool:
    """Return True when the local ComfyUI HTTP backend responds 200 on /system_stats."""
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"http://127.0.0.1:{int(port)}/system_stats", timeout=timeout) as resp:
            return getattr(resp, "status", 0) == 200
    except Exception:
        return False


def _finalize_local_comfy_state(
    app_globals: dict[str, Any],
    port: int,
    *,
    adopted: bool = False,
) -> str:
    """Finalize COMFYUI_STATE and background monitors for local loopback execution."""
    comfy_state = app_globals.get("COMFYUI_STATE")
    local_url = f"http://127.0.0.1:{int(port)}"
    existing_pub = str(comfy_state.get("public_url") or "").strip() if isinstance(comfy_state, dict) else ""
    pub_url = existing_pub or local_url

    if isinstance(comfy_state, dict):
        tunnel_proc = comfy_state.get("tunnel_proc")
        if tunnel_proc is not None:
            try:
                tunnel_proc.terminate()
                tunnel_proc.wait(timeout=2.0)
            except Exception:
                try:
                    tunnel_proc.kill()
                except Exception:
                    pass
            comfy_state["tunnel_proc"] = None
        comfy_state["public_url"] = pub_url
        comfy_state["is_running"] = True
        comfy_state["is_starting"] = False
        comfy_state["progress"] = 1.0

    if adopted:
        resolve_paths = app_globals.get("_resolve_comfyui_persistence_paths")
        if callable(resolve_paths):
            try:
                comfy_root, persist_root, mode, _label, _is_drive = resolve_paths()
                wire_dir = app_globals.get("_wire_comfyui_hybrid_models_dir")
                if callable(wire_dir):
                    get_nvme = app_globals.get("_get_comfy_nvme_models_root")
                    nvme_root = get_nvme(mode) if callable(get_nvme) else None
                    wire_dir(
                        comfy_root,
                        persist_root,
                        nvme_root,
                        extra_subdirs=["diffusion_models", "text_encoders", "vae", "h3_correctors"],
                    )
                ensure_assets = app_globals.get("_ensure_comfyui_beginner_assets")
                if callable(ensure_assets):
                    ensure_assets(comfy_root, persist_root)
            except Exception:
                pass

    state_file = app_globals.get("_COMFY_STATE_FILE")
    if isinstance(state_file, str) and state_file:
        try:
            with open(state_file, "w", encoding="utf-8") as sf:
                json.dump({"public_url": pub_url, "port": int(port)}, sf)
        except Exception:
            pass

    status_cache = app_globals.get("_COMFY_STATUS_CACHE")
    if isinstance(status_cache, dict):
        status_cache["ts"] = 0.0

    if not app_globals.get("_COMFY_BG_SYNC_STARTED"):
        sync_loop = app_globals.get("_comfyui_periodic_drive_sync_loop")
        if callable(sync_loop):
            app_globals["_COMFY_BG_SYNC_STARTED"] = True
            threading.Thread(target=sync_loop, daemon=True).start()

    ws_monitor = app_globals.get("_ensure_comfyui_ws_progress_monitor")
    if callable(ws_monitor):
        try:
            ws_monitor()
        except Exception:
            pass

    prefix = "已无损接管本地 ComfyUI 推理引擎" if adopted else "ComfyUI 本地推理引擎已就绪"
    ok_msg = f"{prefix}（127.0.0.1:{int(port)}）"
    scan_fn = app_globals.get("_scan_comfyui_counts_and_outputs")
    if callable(scan_fn):
        try:
            (cn_count, m_count, _), _ = scan_fn()
            ok_msg = f"{prefix}（127.0.0.1:{int(port)} · 节点 {cn_count} 个 · 权重 {m_count} 个）"
        except Exception:
            pass

    if isinstance(comfy_state, dict):
        comfy_state["status_message"] = ok_msg
    return ok_msg


def enable_cuda_tf32() -> None:
    """Safely enable TF32 tensor cores when PyTorch CUDA backends are available."""
    try:
        import torch  # type: ignore

        backends = getattr(torch, "backends", None)
        cuda_be = getattr(backends, "cuda", None)
        matmul = getattr(cuda_be, "matmul", None)
        if matmul is not None:
            matmul.allow_tf32 = True
        cudnn = getattr(backends, "cudnn", None)
        if cudnn is not None:
            cudnn.allow_tf32 = True
    except Exception:
        pass


def _snap_dim_32(value: Any, *, default: int = 2048) -> int:
    try:
        raw = int(value)
    except (TypeError, ValueError):
        raw = default
    return max(512, (raw // 32) * 32)


def parse_h3_image_options(req_obj: Any) -> dict[str, Any]:
    """Extract H3-Image LoRA options from ``req_obj.soundscape_prompt`` marker."""
    raw_opts: dict[str, Any] = {}
    if req_obj is not None:
        raw_marker = str(getattr(req_obj, "soundscape_prompt", "") or "").strip()
        if raw_marker.startswith(H3_IMAGE_OPTS_PREFIX):
            body = raw_marker[len(H3_IMAGE_OPTS_PREFIX):].strip()
            try:
                parsed = json.loads(body)
                if isinstance(parsed, dict):
                    raw_opts = parsed
            except Exception:
                raw_opts = {}

    raw_enabled = raw_opts.get(
        "lora_enabled",
        getattr(req_obj, "lora_enabled", True) if req_obj is not None else True,
    )
    if isinstance(raw_enabled, str):
        lora_enabled = raw_enabled.strip().lower() not in {"0", "false", "no", "off"}
    elif raw_enabled is None:
        lora_enabled = True
    else:
        lora_enabled = bool(raw_enabled)

    raw_strength = raw_opts.get(
        "lora_strength",
        getattr(req_obj, "lora_strength", H3_IMAGE_LORA_DEFAULT_STRENGTH)
        if req_obj is not None
        else H3_IMAGE_LORA_DEFAULT_STRENGTH,
    )
    try:
        lora_strength = max(0.0, min(1.5, float(raw_strength)))
    except (TypeError, ValueError):
        lora_strength = H3_IMAGE_LORA_DEFAULT_STRENGTH

    return {
        "lora_enabled": lora_enabled,
        "lora_strength": round(lora_strength, 3),
    }


def build_comfy_h3_image_prompt(
    *,
    prompt: str,
    width: int,
    height: int,
    seed: int,
    ref_image_filenames: list[str] | tuple[str, ...] | None = None,
    save_prefix: str = "image/comfy_h3_image",
    tiled_vae_schema: dict[str, Any] | bool | None = None,
    lora_name: str = "",
    lora_strength: float = H3_IMAGE_LORA_DEFAULT_STRENGTH,
) -> dict[str, Any]:
    """Build a core-node ComfyUI API graph matching workflows/h3_image."""
    w = _snap_dim_32(width, default=2048)
    h = _snap_dim_32(height, default=2048)
    clean_prompt = (
        str(prompt or "").strip()
        or "Ultra-detailed 4K commercial photography, natural lighting, sharp focus."
    )
    refs = [str(name).strip() for name in (ref_image_filenames or []) if str(name).strip()][:9]
    seed_int = abs(int(seed)) % (2**50 - 1)
    clean_lora = str(lora_name or "").strip()
    try:
        eff_lora_strength = max(0.0, min(1.5, float(lora_strength)))
    except (TypeError, ValueError):
        eff_lora_strength = H3_IMAGE_LORA_DEFAULT_STRENGTH

    graph: dict[str, Any] = {
        "1": {
            "class_type": "UNETLoader",
            "inputs": {"unet_name": H3_IMAGE_UNET, "weight_dtype": "default"},
        },
        "2": {
            "class_type": "CLIPLoader",
            "inputs": {"clip_name": H3_IMAGE_CLIP, "type": "minimax", "device": "default"},
        },
        "3": {
            "class_type": "VAELoader",
            "inputs": {"vae_name": H3_IMAGE_VAE},
        },
    }

    model_ref: list[Any] = ["1", 0]
    if clean_lora and eff_lora_strength > 0.0:
        graph["10"] = {
            "class_type": "LoraLoaderModelOnly",
            "inputs": {
                "model": ["1", 0],
                "lora_name": clean_lora,
                "strength_model": round(eff_lora_strength, 4),
            },
        }
        model_ref = ["10", 0]

    cond_inputs: dict[str, Any] = {
        "prompt": clean_prompt,
        "width": w,
        "height": h,
        "clip": ["2", 0],
        "vae": ["3", 0],
    }
    for idx, fname in enumerate(refs):
        node_id = str(40 + idx)
        graph[node_id] = {"class_type": "LoadImage", "inputs": {"image": fname}}
        cond_inputs[f"images.image_{idx}"] = [node_id, 0]

    graph["5"] = {"class_type": "MiniMaxH3ImageConditioning", "inputs": cond_inputs}
    graph["28"] = {"class_type": "RandomNoise", "inputs": {"noise_seed": seed_int}}
    graph["29"] = {
        "class_type": "BasicGuider",
        "inputs": {"model": list(model_ref), "conditioning": ["5", 0]},
    }
    graph["30"] = {
        "class_type": "BasicScheduler",
        "inputs": {"scheduler": "sgm_uniform", "steps": 6, "denoise": 1.0, "model": list(model_ref)},
    }
    graph["36"] = {"class_type": "KSamplerSelect", "inputs": {"sampler_name": "lcm"}}
    graph["27"] = {
        "class_type": "SamplerCustomAdvanced",
        "inputs": {
            "noise": ["28", 0],
            "guider": ["29", 0],
            "sampler": ["36", 0],
            "sigmas": ["30", 0],
            "latent_image": ["5", 1],
        },
    }

    use_tiled = w * h >= 12_000_000 and bool(tiled_vae_schema)
    if use_tiled:
        tiled_inputs: dict[str, Any] = {
            "samples": ["27", 0],
            "vae": ["3", 0],
            "tile_size": 1024,
            "overlap": 64,
        }
        if tiled_vae_schema is True or (isinstance(tiled_vae_schema, dict) and "temporal_size" in tiled_vae_schema):
            tiled_inputs["temporal_size"] = 64
        if tiled_vae_schema is True or (isinstance(tiled_vae_schema, dict) and "temporal_overlap" in tiled_vae_schema):
            tiled_inputs["temporal_overlap"] = 8
        graph["8"] = {"class_type": "VAEDecodeTiled", "inputs": tiled_inputs}
    else:
        graph["8"] = {
            "class_type": "VAEDecode",
            "inputs": {"samples": ["27", 0], "vae": ["3", 0]},
        }

    graph["9"] = {
        "class_type": "SaveImage",
        "inputs": {"filename_prefix": save_prefix, "images": ["8", 0]},
    }
    return graph


def _default_json_request(url: str, payload: dict[str, Any] | None = None, timeout: float = 15.0) -> dict[str, Any]:
    data = None
    headers = {"Accept": "application/json"}
    method = "GET"
    if payload is not None:
        method = "POST"
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
        return json.loads(raw) if raw.strip() else {}


def _filter_comfy_history_outputs(resp: Any) -> Any:
    """Strip non-output media items (such as LoadVideo inputs and previews) from /history JSON."""
    if not isinstance(resp, dict):
        return resp
    filtered_resp: dict[str, Any] = {}
    for key, entry in resp.items():
        if not isinstance(entry, dict) or not isinstance(entry.get("outputs"), dict):
            filtered_resp[key] = entry
            continue
        new_outputs: dict[str, Any] = {}
        for node_id, node_out in entry["outputs"].items():
            if not isinstance(node_out, dict):
                new_outputs[node_id] = node_out
                continue
            cleaned_out = dict(node_out)
            for media_key in ("audio", "videos", "images", "gifs"):
                items = cleaned_out.get(media_key)
                if isinstance(items, list):
                    cleaned_out[media_key] = [
                        item
                        for item in items
                        if not isinstance(item, dict)
                        or str(item.get("type") or "output").strip().lower() == "output"
                    ]
            new_outputs[node_id] = cleaned_out
        cleaned_entry = dict(entry)
        cleaned_entry["outputs"] = new_outputs
        filtered_resp[key] = cleaned_entry
    return filtered_resp


def _format_comfy_history_error(status_obj: Any) -> str:
    """Extract concise root-cause message from ComfyUI status messages."""
    messages = status_obj.get("messages") if isinstance(status_obj, dict) else []
    if not isinstance(messages, (list, tuple)):
        messages = []
    for item in reversed(messages):
        if (
            isinstance(item, (list, tuple))
            and len(item) >= 2
            and item[0] == "execution_error"
            and isinstance(item[1], dict)
        ):
            info = item[1]
            node_type = str(info.get("node_type") or "").strip()
            node_id = str(info.get("node_id") or "").strip()
            exc_type = str(info.get("exception_type") or "").strip()
            raw_msg = str(info.get("exception_message") or "").strip()
            if "TIPS:" in raw_msg:
                raw_msg = raw_msg.split("TIPS:", 1)[0]
            short_msg = re.sub(r"\s+", " ", raw_msg).strip()[:240]
            loc = f"{node_type}#{node_id}" if (node_type and node_id) else (node_type or node_id or "unknown")
            if "out of memory" in short_msg.lower() or "outofmemory" in exc_type.lower():
                return f"ComfyUI 显存不足 (OOM @ {loc}): {short_msg}"
            if exc_type and short_msg:
                return f"ComfyUI 节点执行失败 ({loc} · {exc_type}): {short_msg}"
            if short_msg:
                return f"ComfyUI 节点执行失败 ({loc}): {short_msg}"
            return f"ComfyUI 节点执行失败 ({loc}): {exc_type or '未知错误'}"
    return f"ComfyUI 推理执行失败: {str(messages)[:280]}"


def _strip_highvram_flag(cmd: Any) -> Any:
    """Remove --highvram so ComfyUI uses smart VRAM management and can offload idle weights."""
    if isinstance(cmd, (list, tuple)):
        return [arg for arg in cmd if str(arg).strip() != "--highvram"]
    return cmd


def _free_comfy_vram_if_tight(
    base_url: str,
    min_free_gb: float,
    json_request_fn: Any,
) -> bool:
    """Ask ComfyUI /free to unload cached models when free CUDA VRAM drops below ``min_free_gb``."""
    try:
        import torch  # type: ignore

        if not torch.cuda.is_available():
            return False
        free_gb = torch.cuda.mem_get_info("cuda")[0] / (1024 ** 3)
    except Exception:
        return False
    if free_gb >= float(min_free_gb):
        return False
    try:
        json_request_fn(
            f"{base_url}/free",
            payload={"unload_models": True, "free_memory": True},
            timeout=6.0,
        )
        print(
            f"[CanvasHub] 当前空闲显存 {free_gb:.1f} GB (< {float(min_free_gb):.0f} GB)，已触发 ComfyUI /free 释放空闲权重缓存以防超分 OOM",
            flush=True,
        )
        return True
    except Exception:
        return False


def _fetch_comfy_node_inputs(
    base_url: str,
    node_name: str,
    json_request_fn: Any,
    timeout: float = 5.0,
) -> dict[str, Any] | None:
    try:
        info = json_request_fn(f"{base_url}/object_info/{urllib.parse.quote(node_name)}", timeout=timeout)
    except Exception:
        return None
    if not isinstance(info, dict):
        return None
    node_meta = info.get(node_name)
    if not isinstance(node_meta, dict):
        return None
    inp = node_meta.get("input") or {}
    merged: dict[str, Any] = {}
    for bucket in ("required", "optional"):
        part = inp.get(bucket)
        if isinstance(part, dict):
            merged.update(part)
    return merged


def patch_comfy_h3_video_prompt(api_prompt: Any) -> tuple[Any, bool]:
    """Rewrite nonexistent MiniMaxH3TextToVideo nodes to native ComfyUI t2va nodes."""
    if not isinstance(api_prompt, dict):
        return api_prompt, False
    target_nids = [
        nid
        for nid, spec in api_prompt.items()
        if isinstance(spec, dict) and spec.get("class_type") == "MiniMaxH3TextToVideo"
    ]
    if not target_nids:
        return api_prompt, False

    def _is_video_vae_node(spec: Any) -> bool:
        if not isinstance(spec, dict) or spec.get("class_type") != "VAELoader":
            return False
        vae_name = str((spec.get("inputs") or {}).get("vae_name") or "").lower()
        return "audio" not in vae_name

    vae_nid = "4" if _is_video_vae_node(api_prompt.get("4")) else next(
        (nid for nid, spec in api_prompt.items() if _is_video_vae_node(spec)),
        "",
    )

    patched_prompt = dict(api_prompt)
    if vae_nid:
        for nid in target_nids:
            old_spec = dict(patched_prompt[nid])
            old_inputs = dict(old_spec.get("inputs") or {})
            old_inputs.setdefault("vae", [vae_nid, 0])
            old_spec["class_type"] = "MiniMaxH3ImageToVideo"
            old_spec["inputs"] = old_inputs
            patched_prompt[nid] = old_spec
        return patched_prompt, True

    def _alloc_id(preferred: str = "6") -> str:
        if preferred not in patched_prompt:
            return preferred
        cand = 60
        while str(cand) in patched_prompt:
            cand += 1
        return str(cand)

    rewire_map: dict[str, str] = {}
    for nid in target_nids:
        old_spec = patched_prompt[nid]
        old_inputs = dict(old_spec.get("inputs") or {})
        clip_nid = _alloc_id("6")
        rewire_map[nid] = clip_nid
        patched_prompt[clip_nid] = {
            "class_type": "CLIPTextEncode",
            "inputs": {
                "clip": old_inputs.get("clip"),
                "text": old_inputs.get("prompt", ""),
            },
        }
        patched_prompt[nid] = {
            "class_type": "EmptyMiniMaxH3LatentAV",
            "inputs": {
                "width": old_inputs.get("width", 1056),
                "height": old_inputs.get("height", 608),
                "length": old_inputs.get("length", 124),
            },
        }

    for node_key, node_spec in list(patched_prompt.items()):
        if not isinstance(node_spec, dict) or not isinstance(node_spec.get("inputs"), dict):
            continue
        new_inputs = dict(node_spec["inputs"])
        changed = False
        for inp_k, inp_v in new_inputs.items():
            if (
                isinstance(inp_v, list)
                and len(inp_v) == 2
                and isinstance(inp_v[0], str)
                and inp_v[0] in rewire_map
            ):
                src_id = inp_v[0]
                if inp_v[1] == 0:
                    new_inputs[inp_k] = [rewire_map[src_id], 0]
                    changed = True
                elif inp_v[1] == 1:
                    new_inputs[inp_k] = [src_id, 0]
                    changed = True
        if changed:
            updated_spec = dict(node_spec)
            updated_spec["inputs"] = new_inputs
            patched_prompt[node_key] = updated_spec

    return patched_prompt, True


def ensure_motion_transfer_ref_images(
    *,
    pipeline_arch: str,
    req_obj: Any,
    ref_image_filenames: list[str] | tuple[str, ...] | None,
    app_globals: dict[str, Any],
    job_id: str = "",
) -> list[str]:
    """Save Ref2VA/TARA reference images missing from upstream app.py motion_transfer staging."""
    existing = [str(name).strip() for name in (ref_image_filenames or []) if str(name).strip()]
    if existing or req_obj is None:
        return existing
    task_mode = str(getattr(req_obj, "task_mode", "") or "").strip()
    if str(pipeline_arch or "") != "comfy_h3_ref2va_tara" and task_mode != "motion_transfer":
        return existing
    raw_candidates = [item for item in (getattr(req_obj, "ref_images_base64", None) or []) if item][:9]
    if not raw_candidates:
        raw_candidates = [
            item
            for item in (getattr(req_obj, "first_frame_base64", None), getattr(req_obj, "last_frame_base64", None))
            if item
        ]
    if not raw_candidates:
        return existing
    decode_b64 = app_globals.get("decode_base64_image")
    if not callable(decode_b64):
        return existing
    resolve_paths = app_globals.get("_resolve_comfyui_persistence_paths")
    if callable(resolve_paths):
        comfy_root, _, _, _, _ = resolve_paths()
    else:
        comfy_root = "/content/ComfyUI"
    input_dir = os.path.join(comfy_root, "input")
    os.makedirs(input_dir, exist_ok=True)
    safe_job = re.sub(r"[^A-Za-z0-9_-]", "", str(job_id or getattr(_ACTIVE_JOB_CTX, "job_id", "") or "tara")) or "tara"
    saved: list[str] = []
    for idx, b64_item in enumerate(raw_candidates[:9]):
        img_obj = decode_b64(b64_item)
        if img_obj is not None:
            fn = f"easycolab_{safe_job}_tara_ref_{idx}.png"
            img_obj.save(os.path.join(input_dir, fn))
            saved.append(fn)
    return saved


def patch_comfy_h3_triprism_prompt(api_prompt: Any) -> tuple[Any, bool]:
    """Rewrite UNETLoader & KSamplerSelect nodes for TriPRISM 8-step BF16 execution."""
    if not isinstance(api_prompt, dict):
        return api_prompt, False
    patched_prompt = dict(api_prompt)
    changed = False
    for nid, spec in api_prompt.items():
        if not isinstance(spec, dict):
            continue
        cls_type = spec.get("class_type")
        if cls_type == "UNETLoader":
            new_spec = dict(spec)
            new_inputs = dict(spec.get("inputs") or {})
            if new_inputs.get("unet_name") != TRIPRISM_UNET or "weight_dtype" not in new_inputs:
                new_inputs["unet_name"] = TRIPRISM_UNET
                new_inputs.setdefault("weight_dtype", "default")
                new_spec["inputs"] = new_inputs
                patched_prompt[nid] = new_spec
                changed = True
        elif cls_type == "KSamplerSelect":
            new_spec = dict(spec)
            new_inputs = dict(spec.get("inputs") or {})
            if new_inputs.get("sampler_name") != "euler":
                new_inputs["sampler_name"] = "euler"
                new_spec["inputs"] = new_inputs
                patched_prompt[nid] = new_spec
                changed = True
    return patched_prompt, changed


def _build_spark_h3_node_spec(
    spark_node_name: str,
    model_ref: list[Any],
    *,
    steps: int,
    mode: str = SPARK_H3_DEFAULT_MODE,
    warmup_ratio: float = SPARK_H3_DEFAULT_WARMUP_RATIO,
) -> dict[str, Any]:
    """Build a ComfyUI MiniMaxH3SparkAttention* node spec."""
    steps_int = max(1, min(100, int(steps or 8)))
    ratio_f = max(0.0, min(1.0, float(warmup_ratio)))
    return {
        "class_type": str(spark_node_name).strip(),
        "inputs": {
            "model": list(model_ref),
            "mode": str(mode or SPARK_H3_DEFAULT_MODE),
            "steps": steps_int,
            "warmup_mode": "warmup_ratio",
            "warmup_ratio": ratio_f,
            "warmup_steps": 4,
            "topk_mode": "topk_ratio",
            "topk_ratio": 0.2,
            "topk_blocks": 228,
            "dense_layers": 0,
            "min_tokens": 12288,
            "strict": False,
            "dense_backend": "inherit",
            "tail_granularity": "query",
            "reblock_layout": "q_reuse_k",
            "sparse_scope": "target-video",
            "producer_chunk": 16384,
            "chunk_path": "none",
        },
    }


def patch_comfy_h3_spark_attention_prompt(
    api_prompt: Any,
    *,
    spark_node_name: str,
    steps: int | None = None,
    mode: str = SPARK_H3_DEFAULT_MODE,
    warmup_ratio: float = SPARK_H3_DEFAULT_WARMUP_RATIO,
) -> tuple[Any, bool]:
    """Inject Spark-H3 sparse attention right after MiniMaxH3SigmaShift when safe."""
    if not isinstance(api_prompt, dict):
        return api_prompt, False
    clean_spark = str(spark_node_name or "").strip()
    if not clean_spark:
        return api_prompt, False

    class_types = {
        str(spec.get("class_type") or "")
        for spec in api_prompt.values()
        if isinstance(spec, dict)
    }
    if any(ct.startswith(SPARK_H3_NODE_PREFIX) for ct in class_types):
        return api_prompt, False
    if "BFSMiniMaxH3NativeTemporal" in class_types:
        return api_prompt, False

    node2 = api_prompt.get("2")
    if isinstance(node2, dict) and node2.get("class_type") == "MiniMaxH3SigmaShift":
        sigma_nid = "2"
    else:
        sigma_nid = next(
            (
                str(nid)
                for nid, spec in api_prompt.items()
                if isinstance(spec, dict) and spec.get("class_type") == "MiniMaxH3SigmaShift"
            ),
            None,
        )
    if not sigma_nid:
        return api_prompt, False

    resolved_steps = 0
    for spec in api_prompt.values():
        if isinstance(spec, dict) and spec.get("class_type") in {"BasicScheduler", "pi-Flow Scheduler"}:
            raw_steps = (spec.get("inputs") or {}).get("steps")
            try:
                cand_steps = int(raw_steps)
                if cand_steps > 0:
                    resolved_steps = cand_steps
                    break
            except (TypeError, ValueError):
                pass
    if resolved_steps <= 0:
        try:
            cand_steps = int(steps or 0)
            if cand_steps > 0:
                resolved_steps = cand_steps
        except (TypeError, ValueError):
            resolved_steps = 0
    if resolved_steps <= 0:
        resolved_steps = 8

    patched_prompt = {
        k: ({**v, "inputs": dict(v.get("inputs") or {})} if isinstance(v, dict) else v)
        for k, v in api_prompt.items()
    }
    cand = 41
    while str(cand) in patched_prompt:
        cand += 1
    spark_nid = str(cand)

    rewired_count = 0
    for spec in patched_prompt.values():
        if not isinstance(spec, dict):
            continue
        inputs = spec.get("inputs")
        if not isinstance(inputs, dict):
            continue
        for inp_key, inp_val in list(inputs.items()):
            if (
                isinstance(inp_val, (list, tuple))
                and len(inp_val) == 2
                and str(inp_val[0]) == str(sigma_nid)
                and isinstance(inp_val[1], int)
                and not isinstance(inp_val[1], bool)
                and inp_val[1] == 0
            ):
                inputs[inp_key] = [spark_nid, 0]
                rewired_count += 1

    if rewired_count == 0:
        return api_prompt, False

    patched_prompt[spark_nid] = _build_spark_h3_node_spec(
        clean_spark,
        [sigma_nid, 0],
        steps=resolved_steps,
        mode=mode,
        warmup_ratio=warmup_ratio,
    )
    return patched_prompt, True


def patch_comfy_h3_sulphur3_pih3_prompt(
    api_prompt: Any,
    *,
    lora_name: str = PIH3_4STEP_LORA,
    spark_node_name: str = "",
    steps: int = 4,
    shift_video: float = 12.0,
    shift_audio: float = 3.0,
) -> tuple[Any, bool]:
    """Rewrite a Sulphur-3 ComfyUI graph to run pi-H3 1.5 4-step distillation + native VAE."""
    if not isinstance(api_prompt, dict):
        return api_prompt, False

    patched_prompt = {
        k: ({**v, "inputs": dict(v.get("inputs") or {})} if isinstance(v, dict) else v)
        for k, v in api_prompt.items()
    }

    for stale_nid in ("7", "17", "18"):
        stale_spec = patched_prompt.get(stale_nid)
        if isinstance(stale_spec, dict) and stale_spec.get("class_type") in {
            "CLIPTextEncode",
            "LoadH3Corrector",
            "ApplyH3Corrector",
        }:
            patched_prompt.pop(stale_nid, None)

    for nid in list(patched_prompt.keys()):
        spec = patched_prompt.get(nid)
        if isinstance(spec, dict) and spec.get("class_type") in {"LoadH3Corrector", "ApplyH3Corrector"}:
            patched_prompt.pop(nid, None)

    def _alloc_id(start: int = 40) -> str:
        cand = start
        while str(cand) in patched_prompt:
            cand += 1
        return str(cand)

    unet_nid = "1" if isinstance(patched_prompt.get("1"), dict) else next(
        (nid for nid, spec in patched_prompt.items() if isinstance(spec, dict) and spec.get("class_type") == "UNETLoader"),
        "1",
    )
    unet_spec = dict(patched_prompt.get(unet_nid) or {"class_type": "UNETLoader", "inputs": {}})
    unet_inputs = dict(unet_spec.get("inputs") or {})
    unet_inputs["unet_name"] = SULPHUR3_UNET
    unet_inputs["weight_dtype"] = "default"
    unet_spec["class_type"] = "UNETLoader"
    unet_spec["inputs"] = unet_inputs
    patched_prompt[unet_nid] = unet_spec

    lora_nid = _alloc_id(40)
    patched_prompt[lora_nid] = {
        "class_type": "Load LakonLab Adapter",
        "inputs": {
            "model": [unet_nid, 0],
            "adapter_name": str(lora_name or PIH3_4STEP_LORA),
            "adapter_strength": 1.0,
        },
    }

    sigma_nid = "2" if isinstance(patched_prompt.get("2"), dict) else _alloc_id(2)
    patched_prompt[sigma_nid] = {
        "class_type": "MiniMaxH3SigmaShift",
        "inputs": {
            "model": [lora_nid, 0],
            "shift_video": float(shift_video),
            "shift_audio": float(shift_audio),
        },
    }

    steps_int = max(1, min(16, int(steps or 4)))
    clean_spark = str(spark_node_name or "").strip()
    if clean_spark:
        spark_nid = _alloc_id(41)
        patched_prompt[spark_nid] = _build_spark_h3_node_spec(
            clean_spark,
            [sigma_nid, 0],
            steps=steps_int,
            mode="speed",
            warmup_ratio=0.0,
        )
        patched_ref: list[Any] = [spark_nid, 0]
    else:
        patched_ref = [sigma_nid, 0]

    patched_prompt["9"] = {
        "class_type": "pi-Flow Scheduler",
        "inputs": {
            "model": list(patched_ref),
            "steps": steps_int,
            "min_raw_t": 0.0,
            "max_raw_t": 1.0,
            "final_step_size_scale": 0.5,
        },
    }
    sampler_nid = "10" if isinstance(patched_prompt.get("10"), dict) else "10"
    patched_prompt[sampler_nid] = {
        "class_type": "KSamplerSelect",
        "inputs": {"sampler_name": "euler"},
    }
    cond_nid = "8" if isinstance(patched_prompt.get("8"), dict) else next(
        (nid for nid, spec in patched_prompt.items() if isinstance(spec, dict) and spec.get("class_type") == "MiniMaxH3ImageToVideo"),
        "8",
    )
    patched_prompt["12"] = {
        "class_type": "BasicGuider",
        "inputs": {
            "model": list(patched_ref),
            "conditioning": [cond_nid, 0],
        },
    }
    return patched_prompt, True


def format_download_speed(bytes_per_sec: float) -> str:
    """Format byte throughput as a compact human-readable rate."""
    rate = max(0.0, float(bytes_per_sec or 0.0))
    if rate >= 1024 ** 3:
        return f"{rate / (1024 ** 3):.2f} GB/s"
    if rate >= 1024 ** 2:
        return f"{rate / (1024 ** 2):.1f} MB/s"
    if rate >= 1024:
        return f"{rate / 1024:.0f} KB/s"
    return f"{int(rate)} B/s"


def format_download_eta(seconds: int | float) -> str:
    """Format remaining download duration concisely."""
    s = int(max(0, round(float(seconds or 0.0))))
    if s <= 0:
        return ""
    if s >= 3600:
        return f"{s // 3600}h{(s % 3600) // 60:02d}m"
    if s >= 60:
        return f"{s // 60}m{s % 60:02d}s"
    return f"{s}s"


class _FallbackStripAuthRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Strip Authorization when HuggingFace redirects to CDN hosts."""

    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> Any:
        new_req = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new_req is not None and "Authorization" in new_req.unredirected_hdrs:
            del new_req.unredirected_hdrs["Authorization"]
        if new_req is not None and "Authorization" in new_req.headers:
            del new_req.headers["Authorization"]
        return new_req


def _parse_download_sources(repo_id: str, filename: str) -> list[tuple[str, str, bool]]:
    """Parse ``repo_id`` into ordered ``(label, url, is_hf)`` download candidates."""
    raw_repo = str(repo_id or "").strip()
    raw_file = str(filename or "").lstrip("/")
    if (
        "|" not in raw_repo
        and not raw_repo.startswith(("gdrive:", "gdrive_env:", "modelscope:", "http://", "https://"))
    ):
        return [("HuggingFace", f"https://huggingface.co/{raw_repo}/resolve/main/{raw_file}", True)]

    quoted_file = "/".join(urllib.parse.quote(seg, safe="") for seg in raw_file.split("/") if seg)
    sources: list[tuple[str, str, bool]] = []
    for part in raw_repo.split("|"):
        seg = part.strip()
        if not seg:
            continue
        if seg.startswith("gdrive:"):
            fid = seg[len("gdrive:"):].strip()
            if fid:
                q_id = urllib.parse.quote(fid, safe="")
                sources.append(
                    ("Google Drive", f"https://drive.usercontent.google.com/download?id={q_id}&export=download&confirm=t", False)
                )
        elif seg.startswith("gdrive_env:"):
            env_name = seg[len("gdrive_env:"):].strip()
            fid = str(os.environ.get(env_name) or "").strip() if env_name else ""
            if fid:
                q_id = urllib.parse.quote(fid, safe="")
                sources.append(
                    ("Google Drive", f"https://drive.usercontent.google.com/download?id={q_id}&export=download&confirm=t", False)
                )
        elif seg.startswith("modelscope:"):
            ms_repo = seg[len("modelscope:"):].strip().strip("/")
            if ms_repo:
                sources.append(
                    ("ModelScope", f"https://www.modelscope.cn/models/{ms_repo}/resolve/master/{quoted_file}", False)
                )
        elif seg.startswith(("https://", "http://")):
            sources.append(("DirectURL", seg, False))
        else:
            sources.append(("HuggingFace", f"https://huggingface.co/{seg}/resolve/main/{raw_file}", True))
    return sources


def _validate_downloaded_safetensors(path: str) -> None:
    """Validate non-empty payload and basic safetensors JSON header for downloaded weights."""
    size = os.path.getsize(path) if os.path.isfile(path) else 0
    if size <= 0:
        raise RuntimeError("下载文件为空 (0 bytes)")
    if str(path).lower().endswith(".safetensors"):
        if size < 16:
            raise RuntimeError(f"safetensors 文件过小或损坏 ({size} bytes)")
        with open(path, "rb") as sf:
            head = sf.read(9)
        if len(head) < 9:
            raise RuntimeError("safetensors 文件头不完整")
        header_len = struct.unpack("<Q", head[:8])[0]
        if header_len < 2 or header_len >= size or header_len > 100 * 1024 * 1024 or head[8:9] != b"{":
            raise RuntimeError(f"safetensors 文件头校验失败（可能收到网页响应或文件损坏，size={size}）")


def _build_live_speed_hf_downloader(app_globals: dict[str, Any], orig_fast_dl: Any) -> Any:
    """Wrap fast_parallel_hf_download to publish live MB/s & ETA and support Drive/ModelScope sources."""

    def _wrapped_fast_parallel_hf_download(
        repo_id: str,
        filename: str,
        dest_dir: str,
        hf_token: str = "",
        num_connections: int = 8,
    ) -> str:
        os.makedirs(dest_dir, exist_ok=True)
        dest_path = os.path.join(dest_dir, filename)
        os.makedirs(os.path.dirname(dest_path), exist_ok=True)
        temp_path = dest_path + ".part"
        base_name = os.path.basename(filename) or filename

        comfy_state = app_globals.get("COMFYUI_STATE")
        dl_state = app_globals.get("MODEL_DOWNLOAD_STATE")
        touch_fn = app_globals.get("touch_activity")
        comfy_downloading = isinstance(comfy_state, dict) and bool(comfy_state.get("is_downloading_weight"))
        model_downloading = isinstance(dl_state, dict) and bool(dl_state.get("is_downloading"))

        src_msg = ""
        if comfy_downloading:
            src_msg = str(comfy_state.get("status_message") or "")
        elif model_downloading:
            src_msg = str(dl_state.get("message") or "")

        step_match = re.match(r"^\s*\[(\d+)/(\d+)\]", src_msg)
        if step_match:
            idx = max(1, int(step_match.group(1)))
            total_steps = max(1, int(step_match.group(2)))
            prefix = f"[{idx}/{total_steps}] "
            if comfy_downloading:
                base_prog = 0.05 + 0.78 * ((idx - 1) / float(total_steps))
                file_span = 0.78 / float(total_steps)
            else:
                base_prog = (idx - 1) / float(total_steps + 1)
                file_span = 1.0 / float(total_steps + 1)
        else:
            prefix = ""
            raw_cur_prog = (
                comfy_state.get("progress")
                if comfy_downloading
                else (dl_state.get("progress") if model_downloading else 0.0)
            )
            try:
                base_prog = float(raw_cur_prog or 0.05)
            except (TypeError, ValueError):
                base_prog = 0.05
            file_span = max(0.1, min(0.90, 0.96 - base_prog))

        redirect_cls = app_globals.get("_StripAuthRedirectHandler")
        if not isinstance(redirect_cls, type) or not issubclass(redirect_cls, urllib.request.HTTPRedirectHandler):
            redirect_cls = _FallbackStripAuthRedirectHandler

        opener = urllib.request.build_opener(redirect_cls())
        token = (hf_token or os.environ.get("HF_TOKEN") or "").strip()
        sources = _parse_download_sources(repo_id, filename)
        if not sources:
            raise RuntimeError(f"未解析到可用的下载地址: repo_id={repo_id}, filename={filename}")

        is_single_pure_hf = len(sources) == 1 and sources[0][2]

        def _download_from_source(source_label: str, url: str, is_hf: bool) -> str:
            base_headers = {"User-Agent": "EasyColab/2.0"}
            probe_headers = {**base_headers, "Range": "bytes=0-0"}
            if is_hf and token:
                probe_headers["Authorization"] = f"Bearer {token}"

            start_ts = time.monotonic()
            last_print_ts = [0.0]
            last_touch_ts = [start_ts]
            speed_window: deque[tuple[float, int]] = deque([(start_ts, 0)])
            dl_lock = threading.Lock()
            downloaded_bytes = 0

            def _emit_progress(total_size: int, *, force: bool = False) -> None:
                now = time.monotonic()
                while speed_window and (now - speed_window[0][0]) > 2.5:
                    speed_window.popleft()
                speed_window.append((now, downloaded_bytes))
                should_emit = force or (now - last_print_ts[0]) >= 0.35 or (
                    total_size > 0 and downloaded_bytes >= total_size
                )
                if not should_emit:
                    return
                last_print_ts[0] = now
                elapsed = max(0.001, now - start_ts)
                if len(speed_window) >= 2 and (now - speed_window[0][0]) >= 0.4:
                    win_dt = now - speed_window[0][0]
                    win_db = downloaded_bytes - speed_window[0][1]
                    bps = win_db / max(0.001, win_dt)
                else:
                    bps = downloaded_bytes / elapsed
                speed_mbs = bps / (1024 ** 2)
                speed_txt = format_download_speed(bps)
                cur_gb = downloaded_bytes / (1024 ** 3)
                if total_size > 0:
                    file_pct = min(100, int(downloaded_bytes * 100 / total_size))
                    tot_gb = total_size / (1024 ** 3)
                    rem_bytes = max(0, total_size - downloaded_bytes)
                    eta_s = int(rem_bytes / max(1.0, bps)) if (rem_bytes > 0 and bps > 0) else 0
                    eta_txt = format_download_eta(eta_s) if rem_bytes > 0 else ""
                    eta_part = f" · 剩余 {eta_txt}" if eta_txt else ""
                    live_msg = (
                        f"{prefix}正在下载 {base_name} "
                        f"({cur_gb:.2f}/{tot_gb:.2f} GB · {file_pct}% · {speed_txt}{eta_part})"
                    )
                    overall_prog = round(
                        min(0.98, max(base_prog, base_prog + file_span * (downloaded_bytes / float(total_size)))),
                        3,
                    )
                else:
                    file_pct = 0
                    tot_gb = cur_gb
                    eta_s = 0
                    cur_mb = downloaded_bytes / (1024 ** 2)
                    live_msg = f"{prefix}正在下载 {base_name} ({cur_mb:.1f} MB · {speed_txt})"
                    overall_prog = round(min(0.95, base_prog + file_span * 0.5), 3)

                if isinstance(comfy_state, dict) and comfy_state.get("is_downloading_weight"):
                    comfy_state["progress"] = overall_prog
                    comfy_state["status_message"] = live_msg
                if isinstance(dl_state, dict) and dl_state.get("is_downloading"):
                    dl_state["progress"] = overall_prog
                    dl_state["message"] = live_msg
                try:
                    sys.stdout.write(
                        f"\r{filename}: {file_pct}%|{'█' * (file_pct // 10):<10}| "
                        f"{cur_gb:.2f}G/{tot_gb:.2f}G [{int(elapsed):02d}s<{eta_s:02d}s, {speed_mbs:.1f}MB/s]\n"
                    )
                    sys.stdout.flush()
                except Exception:
                    pass
                if callable(touch_fn) and (now - last_touch_ts[0]) >= 10.0:
                    last_touch_ts[0] = now
                    try:
                        touch_fn()
                    except Exception:
                        pass

            def _stream_into_part(stream_resp: Any, total_size: int) -> None:
                nonlocal downloaded_bytes
                with open(temp_path, "wb") as wf:
                    while True:
                        buf = stream_resp.read(4 * 1024 * 1024)
                        if not buf:
                            break
                        wf.write(buf)
                        with dl_lock:
                            downloaded_bytes += len(buf)
                            _emit_progress(total_size)
                with dl_lock:
                    _emit_progress(total_size, force=True)

            probe_req = urllib.request.Request(url, headers=probe_headers)
            already_streamed = False
            cdn_url = url
            total_size = 0
            supports_range = False

            with opener.open(probe_req, timeout=25) as resp:
                cdn_url = resp.geturl()
                ctype = str(resp.headers.get("Content-Type") or "").lower()
                if not is_single_pure_hf and ("text/html" in ctype or "application/xhtml" in ctype):
                    raise RuntimeError(f"{source_label} 返回了网页响应 ({ctype})，可能受配额或访问限制")
                content_range = str(resp.headers.get("Content-Range") or "")
                raw_status = getattr(resp, "status", None)
                has_content_range = "/" in content_range
                status_code = int(raw_status) if raw_status is not None else (206 if has_content_range else 200)

                if has_content_range:
                    tail = content_range.split("/")[-1].strip()
                    if tail.isdigit():
                        total_size = int(tail)
                if status_code == 206 and total_size > 0:
                    supports_range = True
                else:
                    try:
                        total_size = int(resp.headers.get("Content-Length") or 0)
                    except (TypeError, ValueError):
                        total_size = 0

                if not is_single_pure_hf and status_code == 200:
                    _stream_into_part(resp, total_size)
                    already_streamed = True

            if not already_streamed:
                if is_single_pure_hf and total_size < _FAST_PARALLEL_MIN_BYTES:
                    if callable(orig_fast_dl):
                        return orig_fast_dl(
                            repo_id=repo_id,
                            filename=filename,
                            dest_dir=dest_dir,
                            hf_token=hf_token,
                            num_connections=num_connections,
                        )
                    from huggingface_hub import hf_hub_download  # type: ignore

                    return hf_hub_download(repo_id=repo_id, filename=filename, local_dir=dest_dir, token=token or None)

                worker_count = max(1, int(num_connections or 8))
                if supports_range and total_size >= _FAST_PARALLEL_MIN_BYTES and worker_count > 1:
                    with open(temp_path, "wb") as f:
                        f.truncate(total_size)

                    part_size = (total_size + worker_count - 1) // worker_count
                    ranges = [
                        (i * part_size, min((i + 1) * part_size - 1, total_size - 1))
                        for i in range(worker_count)
                        if i * part_size < total_size
                    ]

                    def _download_chunk(byte_range: tuple[int, int]) -> None:
                        nonlocal downloaded_bytes
                        start_b, end_b = byte_range
                        chunk_req = urllib.request.Request(
                            cdn_url,
                            headers={**base_headers, "Range": f"bytes={start_b}-{end_b}"},
                        )
                        with urllib.request.urlopen(chunk_req, timeout=60) as r, open(temp_path, "r+b") as wf:
                            wf.seek(start_b)
                            while True:
                                buf = r.read(4 * 1024 * 1024)
                                if not buf:
                                    break
                                wf.write(buf)
                                with dl_lock:
                                    downloaded_bytes += len(buf)
                                    _emit_progress(total_size)

                    with ThreadPoolExecutor(max_workers=worker_count) as pool:
                        futures = [pool.submit(_download_chunk, r) for r in ranges]
                        for fut in as_completed(futures):
                            fut.result()
                else:
                    get_req = urllib.request.Request(cdn_url, headers=base_headers)
                    with urllib.request.urlopen(get_req, timeout=60) as r:
                        dl_ctype = str(r.headers.get("Content-Type") or "").lower()
                        if not is_single_pure_hf and ("text/html" in dl_ctype or "application/xhtml" in dl_ctype):
                            raise RuntimeError(f"{source_label} 返回了网页响应 ({dl_ctype})")
                        _stream_into_part(r, total_size)

            if not is_single_pure_hf:
                actual_size = os.path.getsize(temp_path) if os.path.isfile(temp_path) else 0
                if total_size > 0 and actual_size != total_size:
                    raise RuntimeError(f"{source_label} 下载大小不完整 ({actual_size} != {total_size})")
                _validate_downloaded_safetensors(temp_path)

            os.replace(temp_path, dest_path)
            if not is_single_pure_hf:
                actual_mb = os.path.getsize(dest_path) / (1024 ** 2)
                print(f"[CanvasHub] 已从 {source_label} 下载 {base_name} ({actual_mb:.1f} MB)", flush=True)
            return dest_path

        if is_single_pure_hf:
            try:
                return _download_from_source(*sources[0])
            except Exception as exc:
                err_str = str(exc)
                if "401" in err_str or "403" in err_str:
                    if not token:
                        raise RuntimeError(
                            f"下载受限仓库 {repo_id} 需要鉴权 (HTTP 401/403)：请先填写 HuggingFace Token (hf_...) 后重新下载。"
                        ) from exc
                    raise RuntimeError(
                        f"下载受限仓库 {repo_id} 被拒绝 (HTTP 403 Gated Repo)：请先用浏览器打开 https://huggingface.co/{repo_id} 点击 Agree 同意协议后再试。"
                    ) from exc
                if os.path.exists(temp_path):
                    try:
                        os.remove(temp_path)
                    except OSError:
                        pass
                print(f"ℹ️ 实时测速下载回退至原下载通道 ({exc})...", flush=True)
                if callable(orig_fast_dl):
                    return orig_fast_dl(
                        repo_id=repo_id,
                        filename=filename,
                        dest_dir=dest_dir,
                        hf_token=hf_token,
                        num_connections=num_connections,
                    )
                raise

        source_errors: list[str] = []
        for src_label, src_url, src_is_hf in sources:
            try:
                return _download_from_source(src_label, src_url, src_is_hf)
            except Exception as exc:
                if os.path.exists(temp_path):
                    try:
                        os.remove(temp_path)
                    except OSError:
                        pass
                source_errors.append(f"{src_label}: {exc}")
                print(f"⚠️ {src_label} 下载 {base_name} 失败 ({exc})，尝试备用下载源...", flush=True)
        raise RuntimeError(f"所有下载源均失败 ({base_name}): " + " | ".join(source_errors))

    _wrapped_fast_parallel_hf_download._canvashub_live_speed_wrapped = True  # type: ignore[attr-defined]
    return _wrapped_fast_parallel_hf_download


def _is_comfy_model_id(model_id: Any, catalog: Any) -> bool:
    """Return True when ``model_id`` executes inside the shared ComfyUI process."""
    mid = str(model_id or "").strip()
    if not mid:
        return False
    if mid in {
        "minimax_h3_image",
        TRIPRISM_MODEL_ID,
        SULPHUR3_PIH3_MODEL_ID,
        KANDINSKY_IMAGE_SR_MODEL_ID,
        KANDINSKY_VIDEO_SR_MODEL_ID,
        RECAVSR_MODEL_ID,
    }:
        return True
    spec = catalog.get(mid) if isinstance(catalog, dict) else None
    if not isinstance(spec, dict):
        return False
    if spec.get("comfy_pack_id"):
        return True
    return str(spec.get("pipeline_arch") or "").startswith("comfy_")


def _is_comfy_runtime_entry(model_id: Any, entry: Any, catalog: Any) -> bool:
    """Return True when a ``LOADED_RUNTIMES`` entry belongs to the ComfyUI backend."""
    if isinstance(entry, dict):
        pipe = entry.get("pipeline")
        if isinstance(pipe, dict) and pipe.get("backend") == "comfy_h3":
            return True
    return _is_comfy_model_id(model_id, catalog)


def parse_upscale_options(req_obj: Any) -> dict[str, Any]:
    """Extract normalized upscaler parameters from ``GenerateVideoRequest``."""
    raw_opts: dict[str, Any] = {}
    raw_prompt = str(getattr(req_obj, "soundscape_prompt", "") or "").strip()
    if raw_prompt.startswith(UPSCALE_OPTS_PREFIX):
        try:
            decoded = json.loads(raw_prompt[len(UPSCALE_OPTS_PREFIX):].strip())
            if isinstance(decoded, dict):
                raw_opts = decoded
        except Exception:
            raw_opts = {}

    scale_val = raw_opts.get("scale")
    if scale_val is None or str(scale_val).strip() == "":
        num_scale = getattr(req_obj, "recavsr_scale", None)
        if num_scale is not None:
            try:
                f_scale = float(num_scale)
                scale_val = "2.25x" if abs(f_scale - 2.25) < 0.01 else (
                    f"{int(round(f_scale))}x" if abs(f_scale - round(f_scale)) < 0.01 else f"{round(f_scale, 2)}x"
                )
            except (TypeError, ValueError):
                scale_val = "2x"
        else:
            scale_val = "2x"

    raw_prec = str(raw_opts.get("precision") or "").strip().lower()
    raw_tr = str(getattr(req_obj, "recavsr_transformer", "") or "").strip().lower()
    precision = "int8" if (raw_prec == "int8" or "int8" in raw_tr) else "bf16"

    try:
        creativity = max(0, min(8, int(raw_opts.get("creativity", 4))))
    except (TypeError, ValueError):
        creativity = 4
    try:
        tile_batch_size = max(1, min(8, int(raw_opts.get("tile_batch_size", 1))))
    except (TypeError, ValueError):
        tile_batch_size = 1

    raw_kernels = str(raw_opts.get("kernels") or getattr(req_obj, "recavsr_kernels", "fast") or "fast").strip().lower()
    kernels = raw_kernels if raw_kernels in {"fast", "exact"} else "fast"

    raw_stitch = str(raw_opts.get("stitch") or "pixels").strip().lower()
    stitch = raw_stitch if raw_stitch in {"pixels", "latent"} else "pixels"

    try:
        window_frames = max(41, min(361, int(raw_opts.get("window_frames", 121))))
    except (TypeError, ValueError):
        window_frames = 121

    try:
        overlap = max(0.05, min(0.5, float(raw_opts.get("overlap", 0.2))))
    except (TypeError, ValueError):
        overlap = 0.2

    try:
        fps = max(12, min(60, int(raw_opts.get("fps", getattr(req_obj, "fps", 24) or 24))))
    except (TypeError, ValueError):
        fps = 24

    raw_enc = str(raw_opts.get("encoder") or getattr(req_obj, "recavsr_encoder", "auto") or "auto").strip().lower()
    encoder = raw_enc if raw_enc in {"auto", "hevc nvenc", "h264 nvenc", "h264"} else "auto"

    raw_cf = str(raw_opts.get("color_fix") or getattr(req_obj, "recavsr_color_fix", "none") or "none").strip().lower()
    color_fix = raw_cf if raw_cf in {"none", "adain", "wavelet"} else "none"

    return {
        "scale": str(scale_val).strip().lower() or "2x",
        "precision": precision,
        "creativity": creativity,
        "tile_batch_size": tile_batch_size,
        "kernels": kernels,
        "stitch": stitch,
        "window_frames": window_frames,
        "overlap": round(overlap, 2),
        "fps": fps,
        "encoder": encoder,
        "color_fix": color_fix,
    }


def _resolve_comfy_combo_choice(
    node_inputs: dict[str, Any] | None,
    field_name: str,
    preferred_basename: str,
) -> str:
    """Resolve ComfyUI combo entry matching ``preferred_basename`` across subfolder layouts."""
    if isinstance(node_inputs, dict):
        spec = node_inputs.get(field_name)
        options: list[Any] = []
        if isinstance(spec, (list, tuple)) and spec:
            if isinstance(spec[0], (list, tuple)):
                options = list(spec[0])
            elif len(spec) > 1 and isinstance(spec[1], dict) and isinstance(spec[1].get("options"), (list, tuple)):
                options = list(spec[1]["options"])
        for opt in options:
            opt_str = str(opt or "").strip()
            if opt_str and os.path.basename(opt_str.replace("\\", "/")) == preferred_basename:
                return opt_str
    return preferred_basename


def build_kandinsky_image_sr_prompt(
    *,
    input_image_filename: str,
    model_name: str = KANDINSKY_IMAGE_SR_BF16,
    vae_name: str = FLUX1_VAE_FILENAME,
    scale: str = "2x",
    creativity: int = 4,
    tile_batch_size: int = 1,
    kernels: str = "fast",
    save_prefix: str = "image/kandinsky_image_sr",
) -> dict[str, Any]:
    """Build ComfyUI API graph for Kandinsky ImageSR 2.0 (x2 or x4)."""
    clean_img = str(input_image_filename or "").strip()
    if not clean_img:
        raise RuntimeError("图像超分模式下请先上传待超分的原图 (<Picture 1>)")
    norm_scale = str(scale or "2x").strip().lower()
    if norm_scale not in {"2x", "4x"}:
        norm_scale = "4x" if "4" in norm_scale else "2x"
    try:
        creativity_int = max(0, min(8, int(creativity)))
    except (TypeError, ValueError):
        creativity_int = 4
    try:
        tile_int = max(1, min(8, int(tile_batch_size)))
    except (TypeError, ValueError):
        tile_int = 1
    norm_kernels = str(kernels or "fast").strip().lower()
    if norm_kernels not in {"fast", "exact"}:
        norm_kernels = "fast"

    return {
        "1": {
            "class_type": "LoadImage",
            "inputs": {"image": clean_img},
        },
        "2": {
            "class_type": "KandinskyImageSRLoader",
            "inputs": {"model": str(model_name or KANDINSKY_IMAGE_SR_BF16)},
        },
        "3": {
            "class_type": "VAELoader",
            "inputs": {"vae_name": str(vae_name or FLUX1_VAE_FILENAME)},
        },
        "4": {
            "class_type": "KandinskyImageSRUpscale",
            "inputs": {
                "model": ["2", 0],
                "vae": ["3", 0],
                "image": ["1", 0],
                "scale": norm_scale,
                "creativity": creativity_int,
                "tile_batch_size": tile_int,
                "kernels": norm_kernels,
            },
        },
        "5": {
            "class_type": "SaveImage",
            "inputs": {
                "filename_prefix": str(save_prefix or "image/kandinsky_image_sr"),
                "images": ["4", 0],
            },
        },
    }


def build_kandinsky_video_sr_prompt(
    *,
    input_video_filename: str,
    dit_name: str = KANDINSKY_VSR_BF16,
    kvae_name: str = KANDINSKY_KVAE_BF16,
    upscaler_x2_name: str = KANDINSKY_LU_X2_BF16,
    upscaler_x4_name: str = KANDINSKY_LU_X4_BF16,
    scale: str = "2x",
    seed: int = 42,
    overlap: float = 0.2,
    encoder: str = "auto",
    fps: int = 24,
    kernels: str = "fast",
    window_frames: int = 121,
    stitch: str = "pixels",
    save_prefix: str = "video/kandinsky_video_sr",
) -> dict[str, Any]:
    """Build ComfyUI API graph for Kandinsky 6.0 Video SR 2.0 (x2, x2.25, or x4)."""
    clean_vid = str(input_video_filename or "").strip()
    if not clean_vid:
        raise RuntimeError("视频超分模式下请先上传待超分的原视频 (<Video 1>)")
    norm_scale = str(scale or "2x").strip().lower()
    if norm_scale not in {"2x", "2.25x", "4x"}:
        norm_scale = "2x"
    norm_kernels = str(kernels or "fast").strip().lower()
    if norm_kernels not in {"fast", "exact"}:
        norm_kernels = "fast"
    norm_stitch = str(stitch or "pixels").strip().lower()
    if norm_stitch not in {"pixels", "latent"}:
        norm_stitch = "pixels"
    norm_encoder = str(encoder or "auto").strip().lower()
    if norm_encoder not in {"auto", "hevc nvenc", "h264 nvenc", "h264"}:
        norm_encoder = "auto"
    try:
        window_int = max(41, min(361, int(window_frames)))
    except (TypeError, ValueError):
        window_int = 121
    try:
        overlap_f = round(max(0.05, min(0.5, float(overlap))), 2)
    except (TypeError, ValueError):
        overlap_f = 0.2
    try:
        fps_int = max(12, min(60, int(fps)))
    except (TypeError, ValueError):
        fps_int = 24
    try:
        seed_int = abs(int(seed)) % (2**32 - 1)
    except (TypeError, ValueError):
        seed_int = 42

    return {
        "1": {
            "class_type": "LoadVideo",
            "inputs": {"file": clean_vid},
        },
        "2": {
            "class_type": "KandinskyVideoSRLoader",
            "inputs": {
                "dit": str(dit_name or KANDINSKY_VSR_BF16),
                "kvae": str(kvae_name or KANDINSKY_KVAE_BF16),
                "upscaler_x2": str(upscaler_x2_name or KANDINSKY_LU_X2_BF16),
                "upscaler_x4": str(upscaler_x4_name or KANDINSKY_LU_X4_BF16),
                "second_gpu": "none",
            },
        },
        "3": {
            "class_type": "KandinskyVideoSRUpscale",
            "inputs": {
                "models": ["2", 0],
                "video": ["1", 0],
                "scale": norm_scale,
                "seed": seed_int,
                "overlap": overlap_f,
                "encoder": norm_encoder,
                "fps": fps_int,
                "kernels": norm_kernels,
                "window_frames": window_int,
                "stitch": norm_stitch,
            },
        },
        "4": {
            "class_type": "SaveVideo",
            "inputs": {
                "video": ["3", 0],
                "filename_prefix": str(save_prefix or "video/kandinsky_video_sr"),
                "format": "auto",
                "codec": "auto",
            },
        },
    }


def install_comfy_h3_image_addon(app_globals: dict[str, Any]) -> bool:
    """Patch pinned EasyColab globals in-place to run MiniMax-H3-Image via ComfyUI."""
    if not isinstance(app_globals, dict):
        return False
    if app_globals.get("_CANVASHUB_COMFY_H3_IMAGE_INSTALLED"):
        return False

    packs = app_globals.get("COMFY_PRESET_WORKFLOW_PACKS")
    catalog = app_globals.get("MODEL_CATALOG")
    if not isinstance(packs, list) or not isinstance(catalog, dict):
        return False

    enable_cuda_tf32()

    pack_entry = {
        "id": "minimax_h3_image",
        "title": "MiniMax-H3-Image · Pruned BF16 + Heretic NVFP4 (原生 6 步 4K)",
        "badge": "ComfyUI 原生 · 全驻显存 ~53GB",
        "scenario": (
            "Pruned BF16 图像主干 (37.47GB) + Heretic 无审核 Qwen3-VL-32B NVFP4 编码器 (14.61GB 共享) "
            "+ FP16 VAE (1.09GB) + KOOK 尘星写实 LoRA (0.30GB)"
        ),
        "approx_size_gb": H3_IMAGE_APPROX_GB,
        "workflows": [],
        "models": list(H3_IMAGE_PACK_MODELS),
        "custom_nodes": [],
    }
    triprism_pack_entry = {
        "id": TRIPRISM_MODEL_ID,
        "title": "TriPRISM (H3 三融合 · BF16 · 8 步)",
        "badge": "无内容限制 · 三融合 BF16 8步",
        "scenario": (
            "Sulphur-3 + 10Eros-Max + SingularityV2 三融合 BF16 主干 (37.54GB) + DMAD/PDMD/Realism + Spark-H3 稀疏加速"
        ),
        "approx_size_gb": TRIPRISM_APPROX_GB,
        "workflows": [],
        "models": list(TRIPRISM_PACK_MODELS),
        "custom_nodes": [],
    }
    sulphur3_pih3_pack_entry = {
        "id": SULPHUR3_PIH3_MODEL_ID,
        "title": "Sulphur-3 · pi-H3 1.5 (无限制 · 4 步极速)",
        "badge": "无内容限制 · 4步蒸馏 + 原生VAE",
        "scenario": (
            "Sulphur-3 满血 BF16 主干 (37.5GB) + pi-H3 1.5 纯蒸馏 4 步 LoRA (503MB) "
            "+ 原生视频 VAE + Spark-H3 稀疏加速"
        ),
        "approx_size_gb": SULPHUR3_PIH3_APPROX_GB,
        "workflows": [],
        "models": list(SULPHUR3_PIH3_PACK_MODELS),
        "custom_nodes": [dict(PIFLOW_NODE_SPEC)],
    }
    ksr_image_pack_entry = {
        "id": KANDINSKY_IMAGE_SR_MODEL_ID,
        "title": "Kandinsky ImageSR 2.0 · 图像超分 (2×/4×)",
        "badge": "1步超分 · BF16 / INT8 ConvRot",
        "scenario": "Kandinsky ImageSR 2.0 BF16 + INT8 ConvRot + FLUX.1 AE VAE，共驻显存支持 2×/4× 图像超清重建",
        "approx_size_gb": KANDINSKY_IMAGE_SR_APPROX_GB,
        "workflows": [],
        "models": list(KANDINSKY_IMAGE_SR_PACK_MODELS),
        "custom_nodes": [dict(KANDINSKY_SR_NODE_SPEC)],
    }
    ksr_video_pack_entry = {
        "id": KANDINSKY_VIDEO_SR_MODEL_ID,
        "title": "Kandinsky 6.0 VSR 2.0 · 视频精修超分 (2×/2.25×/4×)",
        "badge": "2步蒸馏 · BF16 / INT8 ConvRot",
        "scenario": "Kandinsky 6.0 VSR 2.0 DiT + KVAE 3D + x2/x4 潜空间放大器，高精视频纹理增强与音画保留",
        "approx_size_gb": KANDINSKY_VIDEO_SR_APPROX_GB,
        "workflows": [],
        "models": list(KANDINSKY_VIDEO_SR_PACK_MODELS),
        "custom_nodes": [dict(KANDINSKY_SR_NODE_SPEC)],
    }
    managed_pack_ids = {
        "minimax_h3_image",
        TRIPRISM_MODEL_ID,
        SULPHUR3_PIH3_MODEL_ID,
        KANDINSKY_IMAGE_SR_MODEL_ID,
        KANDINSKY_VIDEO_SR_MODEL_ID,
    }
    packs[:] = [p for p in packs if isinstance(p, dict) and p.get("id") not in managed_pack_ids]
    packs.append(pack_entry)
    packs.append(triprism_pack_entry)
    packs.append(sulphur3_pih3_pack_entry)
    packs.append(ksr_image_pack_entry)
    packs.append(ksr_video_pack_entry)

    catalog["minimax_h3_image"] = {
        "id": "minimax_h3_image",
        "name": "MiniMax-H3-Image (Pruned BF16 · 无限制 4K)",
        "repo_id": H3_IMAGE_REPO_ID,
        "modality": "image",
        "pipeline_arch": "minimax_h3_image",
        "comfy_pack_id": "minimax_h3_image",
        "category": (
            "ComfyUI 原生 · Pruned BF16 (37.47GB) + Heretic 无审核 NVFP4 (14.61GB 共享) "
            "+ FP16 VAE + 默认 KOOK 尘星写实 LoRA · ~53.5GB 全驻显存零卸载"
        ),
        "approx_size_gb": H3_IMAGE_APPROX_GB,
        "files": list(H3_IMAGE_CATALOG_FILES),
    }
    catalog[TRIPRISM_MODEL_ID] = {
        "id": TRIPRISM_MODEL_ID,
        "name": "TriPRISM (H3 三融合 · BF16 · 8 步)",
        "repo_id": TRIPRISM_REPO_ID,
        "modality": "video_audio",
        "pipeline_arch": "comfy_h3_10eros_max",
        "comfy_pack_id": TRIPRISM_MODEL_ID,
        "category": (
            "ComfyUI 原生 · Sulphur-3 + 10Eros-Max + SingularityV2 三融合 BF16 (37.54GB) "
            "+ DMAD/PDMD/Realism + Spark-H3 稀疏加速 · 8 步极速无限制音视频"
        ),
        "approx_size_gb": TRIPRISM_APPROX_GB,
        "files": list(TRIPRISM_CATALOG_FILES),
    }
    catalog[SULPHUR3_PIH3_MODEL_ID] = {
        "id": SULPHUR3_PIH3_MODEL_ID,
        "name": "Sulphur-3 · pi-H3 1.5 (无限制 · 4 步极速)",
        "repo_id": SULPHUR3_REPO_ID,
        "modality": "video_audio",
        "pipeline_arch": "comfy_h3_sulphur3",
        "comfy_pack_id": SULPHUR3_PIH3_MODEL_ID,
        "category": (
            "ComfyUI 原生 · Sulphur-3 满血无限制 BF16 主干 (37.5GB) + pi-H3 1.5 纯蒸馏 4 步 LoRA (503MB) "
            "+ 原生视频 VAE + Spark-H3 稀疏加速"
        ),
        "approx_size_gb": SULPHUR3_PIH3_APPROX_GB,
        "files": list(SULPHUR3_PIH3_CATALOG_FILES),
    }
    catalog[KANDINSKY_IMAGE_SR_MODEL_ID] = {
        "id": KANDINSKY_IMAGE_SR_MODEL_ID,
        "name": "Kandinsky ImageSR 2.0 (图像超分 · 2×/4×)",
        "repo_id": KANDINSKY_SR_REPO_ID,
        "modality": "image",
        "pipeline_arch": "comfy_moss_image_edit",
        "comfy_pack_id": KANDINSKY_IMAGE_SR_MODEL_ID,
        "category": "ComfyUI 原生 · 1 步扩散图像超分 · BF16 / INT8 ConvRot + FLUX.1 VAE",
        "approx_size_gb": KANDINSKY_IMAGE_SR_APPROX_GB,
        "files": list(KANDINSKY_IMAGE_SR_CATALOG_FILES),
    }
    catalog[KANDINSKY_VIDEO_SR_MODEL_ID] = {
        "id": KANDINSKY_VIDEO_SR_MODEL_ID,
        "name": "Kandinsky 6.0 VSR 2.0 (视频精修超分 · 2×/2.25×/4×)",
        "repo_id": KANDINSKY_SR_REPO_ID,
        "modality": "video_audio",
        "pipeline_arch": "comfy_recavsr_upscaler",
        "comfy_pack_id": KANDINSKY_VIDEO_SR_MODEL_ID,
        "category": "ComfyUI 原生 · 2 步蒸馏视频超分 · BF16 / INT8 ConvRot + KVAE 3D",
        "approx_size_gb": KANDINSKY_VIDEO_SR_APPROX_GB,
        "files": list(KANDINSKY_VIDEO_SR_CATALOG_FILES),
    }

    if isinstance(app_globals.get("MINIMAX_H3_IMAGE_FILES"), list):
        app_globals["MINIMAX_H3_IMAGE_FILES"] = list(H3_IMAGE_CATALOG_FILES)
    if isinstance(app_globals.get("BUILTIN_MODEL_IDS"), set):
        app_globals["BUILTIN_MODEL_IDS"].update(managed_pack_ids)
    cached_status_map = app_globals.get("_CACHED_FILE_STATUS_MAP")
    if isinstance(cached_status_map, dict):
        for cache_id in managed_pack_ids:
            cached_status_map.pop(cache_id, None)

    orig_json_req = app_globals.get("_comfy_api_json_request")
    if callable(orig_json_req) and not getattr(orig_json_req, "_canvashub_history_filter_wrapped", False):

        def _wrapped_comfy_api_json_request(*args: Any, **kwargs: Any) -> Any:
            resp = orig_json_req(*args, **kwargs)
            url = str(args[0] if args else kwargs.get("url") or "")
            if "/history" in url:
                return _filter_comfy_history_outputs(resp)
            return resp

        _wrapped_comfy_api_json_request._canvashub_history_filter_wrapped = True  # type: ignore[attr-defined]
        app_globals["_comfy_api_json_request"] = _wrapped_comfy_api_json_request

    json_request_fn = app_globals.get("_comfy_api_json_request") or _default_json_request

    def _comfy_load_minimax_h3_image_pipeline(
        target_id: str,
        spec: dict[str, Any],
        total_vram_gb: float,
        free_before_gb: float,
        hf_token: str = "",
    ) -> tuple[dict[str, Any], str]:
        del target_id, total_vram_gb, free_before_gb, hf_token
        dl_state = app_globals.get("MODEL_DOWNLOAD_STATE")
        comfy_state = app_globals.get("COMFYUI_STATE")
        start_comfy = app_globals.get("start_comfyui_core")
        if not callable(start_comfy):
            raise RuntimeError("云端服务端缺少 start_comfyui_core，无法启动 ComfyUI 引擎")

        if isinstance(dl_state, dict):
            dl_state["progress"] = 0.25
            dl_state["message"] = f"正在启动并预热 {spec['name']} ComfyUI 推理引擎 (智能显存管理)..."

        stop_sync = threading.Event()

        def _sync_progress() -> None:
            while not stop_sync.is_set():
                if isinstance(comfy_state, dict) and isinstance(dl_state, dict):
                    try:
                        cp = float(comfy_state.get("progress") or 0.0)
                        cm = str(comfy_state.get("status_message") or "")
                        if cp > 0:
                            dl_state["progress"] = max(0.25, min(0.96, cp))
                        if cm and _SKIP_COMFY_TUNNEL_MARKER not in cm:
                            dl_state["message"] = cm
                    except Exception:
                        pass
                stop_sync.wait(0.35)

        sync_thread = threading.Thread(target=_sync_progress, daemon=True)
        sync_thread.start()
        try:
            ok_start, start_msg = start_comfy(unload_existing=False, force_restart=False)
        finally:
            stop_sync.set()
            sync_thread.join(timeout=1.0)

        if not ok_start:
            raise RuntimeError(start_msg)

        comfy_port = int(app_globals.get("COMFY_BACKEND", 28188) or 28188)
        base_url = f"http://127.0.0.1:{comfy_port}"
        if _fetch_comfy_node_inputs(base_url, "MiniMaxH3ImageConditioning", json_request_fn, timeout=8.0) is None:
            raise RuntimeError(
                "当前 ComfyUI 版本缺少内置节点 MiniMaxH3ImageConditioning，请升级 ComfyUI 后重试"
            )
        _fetch_comfy_node_inputs(base_url, "UNETLoader", json_request_fn, timeout=4.0)

        pipe_info = {
            "backend": "comfy_h3",
            "arch": "comfy_h3_image",
            "pack_id": "minimax_h3_image",
            "port": comfy_port,
        }
        mode_label = f"{spec['name']} · ComfyUI API (智能显存管理 ~53GB)"
        return pipe_info, mode_label

    orig_run_async = app_globals.get("_run_async_generation_job")
    if callable(orig_run_async) and not getattr(orig_run_async, "_canvashub_h3img_ctx_wrapped", False):

        def _wrapped_run_async_generation_job(job_id: str, req: Any) -> Any:
            prev_job_id = getattr(_ACTIVE_JOB_CTX, "job_id", None)
            prev_req = getattr(_ACTIVE_JOB_CTX, "req", None)
            _ACTIVE_JOB_CTX.job_id = job_id
            _ACTIVE_JOB_CTX.req = req
            if (
                req is not None
                and str(getattr(req, "task_mode", "") or "").strip() == "multiref"
                and getattr(req, "ref_video_base64", None)
                and not getattr(req, "ref_images_base64", None)
                and not getattr(req, "first_frame_base64", None)
                and not getattr(req, "last_frame_base64", None)
                and not getattr(req, "ref_audio_base64", None)
            ):
                # Upstream app.py rejects multiref with only ref_video_base64; [""] passes validation
                # while decode_base64_image("") returns None without creating dummy image inputs.
                req.ref_images_base64 = [""]
            try:
                return orig_run_async(job_id, req)
            finally:
                _ACTIVE_JOB_CTX.job_id = prev_job_id
                _ACTIVE_JOB_CTX.req = prev_req

        _wrapped_run_async_generation_job._canvashub_h3img_ctx_wrapped = True
        app_globals["_run_async_generation_job"] = _wrapped_run_async_generation_job

    def _is_valid_lora_file(path: str) -> bool:
        try:
            _validate_downloaded_safetensors(path)
            return True
        except Exception:
            return False

    def _ensure_comfy_lora_available(
        comfy_root: str,
        persist_root: str,
        base_url: str,
        *,
        filename: str,
        repo_spec: str,
        repo_file: str,
        model_id: str,
        display_label: str,
        node_class: str,
        input_key: str,
        fallback_warn: str,
    ) -> str:
        comfy_loras_dir = os.path.join(comfy_root, "models", "loras")
        comfy_lora_path = os.path.join(comfy_loras_dir, filename)

        def _locate_existing_lora() -> str:
            if _is_valid_lora_file(comfy_lora_path):
                return comfy_lora_path
            find_fn = app_globals.get("_find_comfy_pack_model_file")
            if callable(find_fn):
                try:
                    found = find_fn("loras", filename)
                    if found and _is_valid_lora_file(str(found)):
                        return str(found)
                except Exception:
                    pass
            persist_lora_path = os.path.join(persist_root, "models", "loras", filename)
            if _is_valid_lora_file(persist_lora_path):
                return persist_lora_path
            return ""

        existing = _locate_existing_lora()
        if existing and os.path.abspath(existing) != os.path.abspath(comfy_lora_path):
            os.makedirs(comfy_loras_dir, exist_ok=True)
            try:
                if os.path.lexists(comfy_lora_path):
                    os.unlink(comfy_lora_path)
                os.symlink(existing, comfy_lora_path)
            except OSError:
                shutil.copy2(existing, comfy_lora_path)

        if not _is_valid_lora_file(comfy_lora_path):
            fast_dl = app_globals.get("fast_parallel_hf_download")
            if not callable(fast_dl):
                return ""
            try:
                with _LORA_DOWNLOAD_LOCK:
                    if not _is_valid_lora_file(comfy_lora_path):
                        os.makedirs(comfy_loras_dir, exist_ok=True)
                        print(
                            f"[CanvasHub] 检测到缺少 {display_label}，正在按需自动拉取 -> {filename}...",
                            flush=True,
                        )
                        dl_path = fast_dl(
                            repo_id=repo_spec,
                            filename=repo_file,
                            dest_dir=comfy_loras_dir,
                            hf_token=str(app_globals.get("HF_TOKEN") or ""),
                            num_connections=8,
                        )
                        if dl_path and os.path.isfile(dl_path) and os.path.abspath(dl_path) != os.path.abspath(comfy_lora_path):
                            os.replace(dl_path, comfy_lora_path)
                            top_nested = repo_file.split("/", 1)[0] if "/" in repo_file else ""
                            if top_nested:
                                shutil.rmtree(os.path.join(comfy_loras_dir, top_nested), ignore_errors=True)
                        status_cache = app_globals.get("_CACHED_FILE_STATUS_MAP")
                        if isinstance(status_cache, dict):
                            status_cache.pop(model_id, None)
            except Exception as exc:
                print(f"⚠️ {display_label} 按需下载失败 ({exc})，{fallback_warn}", flush=True)
                return ""

        if not _is_valid_lora_file(comfy_lora_path):
            return ""
        lora_inputs = _fetch_comfy_node_inputs(base_url, node_class, json_request_fn, timeout=4.0)
        return _resolve_comfy_combo_choice(lora_inputs, input_key, filename)

    def _ensure_h3_image_lora_available(comfy_root: str, persist_root: str, base_url: str) -> str:
        return _ensure_comfy_lora_available(
            comfy_root,
            persist_root,
            base_url,
            filename=H3_IMAGE_CHENXING_LORA,
            repo_spec=H3_IMAGE_CHENXING_LORA_REPO_SPEC,
            repo_file=H3_IMAGE_CHENXING_LORA_MS_FILE,
            model_id="minimax_h3_image",
            display_label="KOOK 尘星 LoRA",
            node_class="LoraLoaderModelOnly",
            input_key="lora_name",
            fallback_warn="本次将回退原版 MiniMax-H3-Image 主干推理...",
        )

    def _ensure_pih3_4step_lora_available(comfy_root: str, persist_root: str, base_url: str) -> str:
        return _ensure_comfy_lora_available(
            comfy_root,
            persist_root,
            base_url,
            filename=PIH3_4STEP_LORA,
            repo_spec=PIH3_REPO_ID,
            repo_file=PIH3_4STEP_LORA_REPO_PATH,
            model_id=SULPHUR3_PIH3_MODEL_ID,
            display_label="pi-H3 1.5 纯蒸馏 4 步 LoRA",
            node_class="Load LakonLab Adapter",
            input_key="adapter_name",
            fallback_warn="本次无法加载 pi-H3 1.5 加速器...",
        )

    spark_install_lock = threading.Lock()
    spark_install_failed: set[tuple[str, str]] = set()

    def _detect_or_install_spark_node(base_url: str) -> str:
        """Return an available Spark-H3 node class for the current CUDA SM, or empty string on fallback."""
        try:
            import torch  # type: ignore

            if not torch.cuda.is_available():
                return ""
            cap = tuple(int(v) for v in torch.cuda.get_device_capability(0)[:2])
        except Exception:
            return ""

        spec = SPARK_H3_NODE_BY_CAP.get(cap)
        if not spec:
            return ""
        arch_tag, spark_cls = spec
        if _fetch_comfy_node_inputs(base_url, spark_cls, json_request_fn, timeout=3.0) is not None:
            return spark_cls

        cache_key = (base_url, spark_cls)
        if cache_key in spark_install_failed:
            return ""

        if os.name != "posix" or not sys.platform.startswith("linux"):
            return ""

        install_nodes_fn = app_globals.get("_install_comfy_pack_custom_nodes")
        resolve_paths = app_globals.get("_resolve_comfyui_persistence_paths")
        start_comfy = app_globals.get("start_comfyui_core")
        if not (callable(install_nodes_fn) and callable(resolve_paths) and callable(start_comfy)):
            return ""

        with spark_install_lock:
            if cache_key in spark_install_failed:
                return ""
            if _fetch_comfy_node_inputs(base_url, spark_cls, json_request_fn, timeout=3.0) is not None:
                return spark_cls
            try:
                import subprocess

                comfy_root, persist_root, _mode, _label, _is_drive = resolve_paths()
                spark_url = f"{SPARK_H3_RELEASE_BASE}/ComfyUI-Spark-H3-0.2.0-linux-x86_64-{arch_tag}-cu130.zip"
                install_nodes_fn(
                    comfy_root,
                    persist_root,
                    [{"type": "zip", "name": "ComfyUI-Spark-H3", "url": spark_url, "subdir": "ComfyUI-Spark-H3"}],
                )
                spark_dir = os.path.join(comfy_root, "custom_nodes", "ComfyUI-Spark-H3")
                inst_py = os.path.join(spark_dir, "install.py")
                if os.path.isfile(inst_py):
                    subprocess.run(
                        [sys.executable, inst_py],
                        cwd=spark_dir,
                        stdin=subprocess.DEVNULL,
                        timeout=180,
                        check=True,
                    )
                ok_restart, _msg = start_comfy(unload_existing=False, force_restart=True)
                if ok_restart and _fetch_comfy_node_inputs(base_url, spark_cls, json_request_fn, timeout=5.0) is not None:
                    return spark_cls
                spark_install_failed.add(cache_key)
                print(
                    f"[CanvasHub] Spark-H3 ({arch_tag}) 安装后未能注册节点 {spark_cls}，本会话回退 Dense Attention",
                    flush=True,
                )
            except Exception as exc:
                spark_install_failed.add(cache_key)
                print(f"[CanvasHub] Spark-H3 ({arch_tag}) 自动配置跳过，将回退至 Dense Attention ({exc})", flush=True)
        return ""

    def _ensure_comfy_not_highvram(base_url: str) -> bool:
        """Restart ComfyUI once if still running under --highvram so multi-ref encoding can offload."""
        try:
            stats = json_request_fn(f"{base_url}/system_stats", timeout=3.0)
        except Exception:
            return False
        argv = (stats.get("system") or {}).get("argv") if isinstance(stats, dict) else None
        if not isinstance(argv, list) or "--highvram" not in [str(x).strip() for x in argv]:
            return False
        start_comfy = app_globals.get("start_comfyui_core")
        if not callable(start_comfy):
            return False
        print(
            "[CanvasHub] 检测到运行中 ComfyUI 仍为 --highvram 模式，正在热切换为智能显存管理以避免多图 OOM...",
            flush=True,
        )
        ok_restart, _msg = start_comfy(unload_existing=False, force_restart=True)
        return bool(ok_restart)

    def _comfy_run_minimax_h3_image_inference(
        active_pipe: Any,
        prompt: str,
        width: int,
        height: int,
        seed: int,
        ref_images: list[Any] | None = None,
    ) -> Any:
        enable_cuda_tf32()
        t_start = time.time()
        w = _snap_dim_32(width, default=2048)
        h = _snap_dim_32(height, default=2048)

        comfy_port = int(
            (active_pipe.get("port") if isinstance(active_pipe, dict) else None)
            or app_globals.get("COMFY_BACKEND", 28188)
            or 28188
        )
        base_url = f"http://127.0.0.1:{comfy_port}"
        resolve_paths = app_globals.get("_resolve_comfyui_persistence_paths")
        if callable(resolve_paths):
            comfy_root, persist_root, _, _, _ = resolve_paths()
        else:
            comfy_root = "/content/ComfyUI"
            persist_root = comfy_root
        input_dir = os.path.join(comfy_root, "input")
        os.makedirs(input_dir, exist_ok=True)

        job_id = getattr(_ACTIVE_JOB_CTX, "job_id", None)
        req_obj = getattr(_ACTIVE_JOB_CTX, "req", None)
        decode_b64 = app_globals.get("decode_base64_image")
        jobs_map = app_globals.get("JOBS")
        cancel_map = app_globals.get("_JOB_CANCEL_EVENTS") or {}
        abort_ev = app_globals.get("ABORT_GENERATION_EVENT")
        abort_cls = app_globals.get("GenerationAbortedError") or RuntimeError
        touch_fn = app_globals.get("touch_activity")
        live_snap_fn = app_globals.get("get_comfyui_live_task_snapshot")

        pil_refs: list[Any] = []
        raw_b64_refs = list(getattr(req_obj, "ref_images_base64", None) or []) if req_obj is not None else []
        req_mode = str(getattr(req_obj, "task_mode", "") or "").strip() if req_obj is not None else ""
        if req_obj is not None and req_mode == "i2i_edit" and raw_b64_refs and callable(decode_b64):
            for b64_item in raw_b64_refs[:9]:
                decoded = decode_b64(b64_item)
                if decoded is not None:
                    pil_refs.append(decoded)
        if not pil_refs and ref_images:
            pil_refs = [im for im in ref_images[:9] if im is not None]

        run_token = f"{job_id or 'api'}_{uuid.uuid4().hex[:8]}"
        created_inputs: list[str] = []
        ref_filenames: list[str] = []

        def _is_aborted() -> bool:
            ev = cancel_map.get(job_id) if job_id else None
            return (ev is not None and ev.is_set()) or (abort_ev is not None and abort_ev.is_set())

        try:
            for idx, im in enumerate(pil_refs[:9]):
                fname = f"canvashub_h3img_{run_token}_ref_{idx}.png"
                dst = os.path.join(input_dir, fname)
                rgb = im.convert("RGB") if hasattr(im, "convert") else im
                rgb.save(dst)
                created_inputs.append(dst)
                ref_filenames.append(fname)

            tiled_schema: dict[str, Any] | None = None
            if w * h >= 12_000_000:
                tiled_schema = _fetch_comfy_node_inputs(base_url, "VAEDecodeTiled", json_request_fn, timeout=4.0)

            h3_opts = parse_h3_image_options(req_obj)
            active_lora_name = ""
            active_lora_strength = h3_opts["lora_strength"]
            if h3_opts["lora_enabled"] and active_lora_strength > 0.0:
                active_lora_name = _ensure_h3_image_lora_available(comfy_root, persist_root, base_url)

            if len(ref_filenames) >= 3:
                restarted = _ensure_comfy_not_highvram(base_url)
                if not restarted:
                    freed = _free_comfy_vram_if_tight(base_url, 55.0, json_request_fn)
                    if freed:
                        time.sleep(0.4)

            save_prefix = f"image/comfy_h3_image_{run_token}_{int(seed)}"
            api_prompt = build_comfy_h3_image_prompt(
                prompt=prompt,
                width=w,
                height=h,
                seed=seed,
                ref_image_filenames=ref_filenames,
                save_prefix=save_prefix,
                tiled_vae_schema=tiled_schema,
                lora_name=active_lora_name,
                lora_strength=active_lora_strength,
            )

            try:
                enqueue_resp = json_request_fn(
                    f"{base_url}/prompt",
                    payload={"prompt": api_prompt, "client_id": f"easycolab_{run_token}"},
                    timeout=25.0,
                )
            except urllib.error.HTTPError as he:
                err_body = ""
                try:
                    err_body = he.read().decode("utf-8", errors="replace")[:500]
                except Exception:
                    pass
                raise RuntimeError(f"ComfyUI H3-Image 节点图校验失败 ({he.code}): {err_body or he.reason}")

            prompt_id = enqueue_resp.get("prompt_id") if isinstance(enqueue_resp, dict) else None
            if not prompt_id:
                raise RuntimeError(f"ComfyUI 未返回 prompt_id: {enqueue_resp}")

            if isinstance(jobs_map, dict) and job_id and job_id in jobs_map:
                jobs_map[job_id]["progress"] = 0.22
                jobs_map[job_id]["message"] = f"已提交 MiniMax-H3-Image ComfyUI 渲染 ({w}×{h})..."

            saved_item: dict[str, Any] | None = None
            while True:
                if _is_aborted():
                    try:
                        json_request_fn(f"{base_url}/interrupt", payload={}, timeout=4.0)
                    except Exception:
                        pass
                    raise abort_cls("已手动停止当前推理任务")

                time.sleep(1.0)
                elapsed_run = time.time() - t_start
                if isinstance(jobs_map, dict) and job_id and job_id in jobs_map:
                    jobs_map[job_id]["elapsed"] = round(elapsed_run, 1)

                hist = json_request_fn(f"{base_url}/history/{urllib.parse.quote(str(prompt_id))}", timeout=10.0)
                entry = hist.get(prompt_id) if isinstance(hist, dict) else None
                if isinstance(entry, dict):
                    status_obj = entry.get("status") or {}
                    if status_obj.get("status_str") == "error":
                        raise RuntimeError(_format_comfy_history_error(status_obj))
                    outputs = entry.get("outputs") or {}
                    for node_out in outputs.values():
                        if not isinstance(node_out, dict):
                            continue
                        for item in node_out.get("images", []) or []:
                            fn = str(item.get("filename") or "")
                            if fn.lower().endswith((".png", ".jpg", ".jpeg", ".webp")):
                                saved_item = item
                                break
                        if saved_item:
                            break
                    if saved_item or status_obj.get("completed"):
                        break

                if isinstance(jobs_map, dict) and job_id and job_id in jobs_map:
                    live = live_snap_fn() if callable(live_snap_fn) else {}
                    if isinstance(live, dict) and live.get("active") and (
                        not live.get("prompt_id") or live.get("prompt_id") == prompt_id
                    ):
                        frac = max(0.22, min(0.95, float(live.get("progress") or 0.24)))
                        jobs_map[job_id]["progress"] = round(frac, 3)
                        summary_ln = str(live.get("summary_line") or "").strip()
                        jobs_map[job_id]["message"] = (
                            summary_ln or f"MiniMax-H3-Image ComfyUI {int(round(frac * 100))}% ({elapsed_run:.0f}s)..."
                        )
                    else:
                        est_total = 70.0 if (w * h >= 12_000_000) else 35.0
                        frac = min(0.90, 0.22 + 0.68 * (elapsed_run / est_total))
                        jobs_map[job_id]["progress"] = round(frac, 3)
                        jobs_map[job_id]["message"] = (
                            f"MiniMax-H3-Image Pruned BF16 6 步采样/解码中 ({w}×{h} · {elapsed_run:.0f}s)..."
                        )
                if callable(touch_fn):
                    touch_fn()

            if not saved_item:
                raise RuntimeError("ComfyUI 已完成但未在 outputs 中找到生成的 H3-Image 文件")

            sub = str(saved_item.get("subfolder") or "").strip("/")
            src_fn = str(saved_item["filename"])
            src_candidates = [
                os.path.join(comfy_root, "output", sub, src_fn) if sub else os.path.join(comfy_root, "output", src_fn),
                os.path.join(persist_root, "output", sub, src_fn) if sub else os.path.join(persist_root, "output", src_fn),
            ]
            src_path = next((p for p in src_candidates if os.path.isfile(p) and os.path.getsize(p) > 256), None)
            if not src_path:
                raise RuntimeError(f"未在 ComfyUI output 目录找到输出图像: {src_candidates[0]}")

            pil_image_mod = app_globals.get("Image")
            if pil_image_mod is None or not hasattr(pil_image_mod, "open"):
                from PIL import Image as pil_image_mod  # type: ignore
            with pil_image_mod.open(src_path) as opened:
                out_img = opened.convert("RGB")
                out_img.load()

            elapsed_total = round(time.time() - t_start, 1)
            lora_tag = f"{active_lora_name}@{active_lora_strength:.2f}" if active_lora_name else "off"
            print(
                f"[CanvasHub] MiniMax-H3-Image ComfyUI 推理完成 ({w}x{h}, refs={len(ref_filenames)}, lora={lora_tag}): {elapsed_total:.1f}s",
                flush=True,
            )
            return out_img
        finally:
            for tmp_path in created_inputs:
                try:
                    if os.path.isfile(tmp_path):
                        os.unlink(tmp_path)
                except OSError:
                    pass

    orig_adopt = app_globals.get("_try_adopt_running_comfyui")
    if callable(orig_adopt) and not getattr(orig_adopt, "_canvashub_local_adopt_wrapped", False):

        def _wrapped_try_adopt_running_comfyui() -> None:
            comfy_state = app_globals.get("COMFYUI_STATE")
            is_running = isinstance(comfy_state, dict) and bool(comfy_state.get("is_running"))
            is_starting = isinstance(comfy_state, dict) and bool(comfy_state.get("is_starting"))
            if app_globals.get("_COMFY_ADOPT_CHECKED") or is_running or is_starting:
                return
            app_globals["_COMFY_ADOPT_CHECKED"] = True
            local_port = comfy_state.get("local_port") if isinstance(comfy_state, dict) else None
            port = int(local_port or app_globals.get("COMFY_BACKEND", 28188) or 28188)
            if _is_local_comfy_ready(port, timeout=1.2):
                _finalize_local_comfy_state(app_globals, port, adopted=True)
                print(
                    f"[CanvasHub] 已无损接管本地 ComfyUI 引擎 (127.0.0.1:{port})，跳过非必需公网隧道",
                    flush=True,
                )

        _wrapped_try_adopt_running_comfyui._canvashub_local_adopt_wrapped = True
        app_globals["_try_adopt_running_comfyui"] = _wrapped_try_adopt_running_comfyui

    orig_launch_cmd = app_globals.get("_build_comfyui_launch_cmd")
    if callable(orig_launch_cmd) and not getattr(orig_launch_cmd, "_canvashub_vram_wrapped", False):

        def _wrapped_build_comfyui_launch_cmd(*args: Any, **kwargs: Any) -> Any:
            return _strip_highvram_flag(orig_launch_cmd(*args, **kwargs))

        _wrapped_build_comfyui_launch_cmd._canvashub_vram_wrapped = True  # type: ignore[attr-defined]
        app_globals["_build_comfyui_launch_cmd"] = _wrapped_build_comfyui_launch_cmd

    orig_start = app_globals.get("start_comfyui_core")
    if callable(orig_start) and not getattr(orig_start, "_canvashub_local_comfy_wrapped", False):

        def _wrapped_start_comfyui_core(
            unload_existing: bool = False,
            force_restart: bool = False,
        ) -> tuple[bool, str]:
            comfy_state = app_globals.get("COMFYUI_STATE")
            local_port = comfy_state.get("local_port") if isinstance(comfy_state, dict) else None
            comfy_port = int(local_port or app_globals.get("COMFY_BACKEND", 28188) or 28188)
            is_starting = isinstance(comfy_state, dict) and bool(comfy_state.get("is_starting"))

            local_ready = False if is_starting else _is_local_comfy_ready(comfy_port, timeout=1.5)
            if not force_restart and not is_starting and local_ready:
                if unload_existing:
                    unload_fn = app_globals.get("unload_model_from_vram_core")
                    if callable(unload_fn):
                        try:
                            unload_fn("all")
                        except Exception:
                            pass
                ok_msg = _finalize_local_comfy_state(app_globals, comfy_port, adopted=True)
                touch_fn = app_globals.get("touch_activity")
                if callable(touch_fn):
                    try:
                        touch_fn()
                    except Exception:
                        pass
                return True, ok_msg

            if (
                not is_starting
                and not local_ready
                and isinstance(comfy_state, dict)
                and comfy_state.get("is_running")
            ):
                comfy_state["is_running"] = False
                comfy_state["public_url"] = ""
                force_restart = True

            with _COMFY_START_WRAP_LOCK:
                has_orig_cf = "_ensure_cloudflared_binary" in app_globals
                orig_cf_fn = app_globals.get("_ensure_cloudflared_binary")

                def _skip_cloudflared() -> str:
                    raise RuntimeError(_SKIP_COMFY_TUNNEL_MARKER)

                app_globals["_ensure_cloudflared_binary"] = _skip_cloudflared
                try:
                    ok, msg = orig_start(unload_existing=unload_existing, force_restart=force_restart)
                finally:
                    if has_orig_cf:
                        app_globals["_ensure_cloudflared_binary"] = orig_cf_fn
                    else:
                        app_globals.pop("_ensure_cloudflared_binary", None)

            if ok:
                return True, str(msg or "")

            msg_str = str(msg or "")
            is_tunnel_err = (
                _SKIP_COMFY_TUNNEL_MARKER in msg_str
                or "Cloudflare" in msg_str
                or "公网隧道" in msg_str
            )
            if is_tunnel_err and _is_local_comfy_ready(comfy_port, timeout=2.5):
                ok_msg = _finalize_local_comfy_state(app_globals, comfy_port, adopted=False)
                print(
                    f"[CanvasHub] ComfyUI 本地推理引擎已就绪 (127.0.0.1:{comfy_port})，已跳过非必需的 ComfyUI 公网 Cloudflare 隧道",
                    flush=True,
                )
                return True, ok_msg

            return False, msg_str

        _wrapped_start_comfyui_core._canvashub_local_comfy_wrapped = True
        app_globals["start_comfyui_core"] = _wrapped_start_comfyui_core

    def _ensure_comfy_custom_nodes_loaded(
        base_url: str,
        requirements: list[tuple[str, str | None, list[dict[str, Any]], list[str] | None]],
    ) -> None:
        missing_specs: list[dict[str, Any]] = []
        extra_subdirs: list[str] = []
        seen_names: set[str] = set()
        packs_list = app_globals.get("COMFY_PRESET_WORKFLOW_PACKS") or []
        for node_class, pack_id, fallback_specs, subdirs in requirements:
            if _fetch_comfy_node_inputs(base_url, node_class, json_request_fn, timeout=3.0) is not None:
                continue
            print(f"[CanvasHub] 检测到 ComfyUI 缺少 {node_class} 节点，正在安装并热重载 ComfyUI 扩展...", flush=True)
            pack_entry = next(
                (p for p in packs_list if isinstance(p, dict) and pack_id and p.get("id") == pack_id),
                None,
            )
            specs = list((pack_entry or {}).get("custom_nodes") or fallback_specs or [])
            for item in specs:
                key = str((item or {}).get("subdir") or (item or {}).get("name") or id(item))
                if key not in seen_names:
                    seen_names.add(key)
                    missing_specs.append(item)
            for sd in subdirs or []:
                if sd not in extra_subdirs:
                    extra_subdirs.append(sd)
        if not missing_specs:
            return
        install_nodes_fn = app_globals.get("_install_comfy_pack_custom_nodes")
        resolve_paths = app_globals.get("_resolve_comfyui_persistence_paths")
        if callable(install_nodes_fn) and callable(resolve_paths):
            try:
                comfy_root, persist_root, mode, _label, _is_drive = resolve_paths()
                install_nodes_fn(comfy_root, persist_root, missing_specs)
                if extra_subdirs:
                    wire_dir = app_globals.get("_wire_comfyui_hybrid_models_dir")
                    if callable(wire_dir):
                        get_nvme = app_globals.get("_get_comfy_nvme_models_root")
                        nvme_root = get_nvme(mode) if callable(get_nvme) else None
                        base_dirs = ["diffusion_models", "text_encoders", "vae"]
                        for sd in extra_subdirs:
                            if sd not in base_dirs:
                                base_dirs.append(sd)
                        wire_dir(comfy_root, persist_root, nvme_root, extra_subdirs=base_dirs)
            except Exception as exc:
                print(f"[CanvasHub] 安装缺失 ComfyUI 扩展失败: {exc}", flush=True)
        start_comfy = app_globals.get("start_comfyui_core")
        if callable(start_comfy):
            ok_restart, msg_restart = start_comfy(unload_existing=False, force_restart=True)
            if not ok_restart:
                raise RuntimeError(f"重载 ComfyUI 扩展失败: {msg_restart}")

    orig_vid_builder = app_globals.get("_build_comfy_h3_api_prompt_for_request")
    if callable(orig_vid_builder) and not getattr(orig_vid_builder, "_canvashub_h3vid_patched", False):

        def _wrapped_build_comfy_h3_api_prompt_for_request(*args: Any, **kwargs: Any) -> Any:
            req_obj = (
                kwargs.get("req")
                or (args[1] if len(args) > 1 else None)
                or getattr(_ACTIVE_JOB_CTX, "req", None)
            )
            pipeline_arch = str(
                kwargs.get("pipeline_arch") if "pipeline_arch" in kwargs else (args[0] if args else "") or ""
            )
            passed_refs = (
                kwargs.get("ref_image_filenames")
                if "ref_image_filenames" in kwargs
                else (args[3] if len(args) > 3 else None)
            )
            saved_tara_refs = ensure_motion_transfer_ref_images(
                pipeline_arch=pipeline_arch,
                req_obj=req_obj,
                ref_image_filenames=passed_refs,
                app_globals=app_globals,
            )
            if saved_tara_refs and not passed_refs:
                if "ref_image_filenames" in kwargs or len(args) <= 3:
                    kwargs["ref_image_filenames"] = saved_tara_refs
                else:
                    args = (*args[:3], saved_tara_refs, *args[4:])
            prompt = orig_vid_builder(*args, **kwargs)
            prompt, patched = patch_comfy_h3_video_prompt(prompt)
            if patched:
                print(
                    "[CanvasHub] 已将无效节点 MiniMaxH3TextToVideo 自动修正为 ComfyUI 原生 MiniMaxH3ImageToVideo (t2va)",
                    flush=True,
                )
            target_model_id = str(getattr(req_obj, "model_id", "") or "").strip()
            if not target_model_id:
                selected_id = str(app_globals.get("SELECTED_MODEL_ID") or "").strip()
                loaded_id = str(app_globals.get("LOADED_MODEL_ID") or "").strip()
                loaded_runtimes = app_globals.get("LOADED_RUNTIMES") or {}
                if selected_id and isinstance(loaded_runtimes, dict) and selected_id in loaded_runtimes:
                    target_model_id = selected_id
                else:
                    target_model_id = loaded_id or selected_id
            if target_model_id == TRIPRISM_MODEL_ID:
                prompt, tri_patched = patch_comfy_h3_triprism_prompt(prompt)
                if tri_patched:
                    print("[CanvasHub] 已将 ComfyUI 节点图切换为 TriPRISM BF16 主干 (euler 采样)", flush=True)
            elif target_model_id == SULPHUR3_PIH3_MODEL_ID:
                comfy_state = app_globals.get("COMFYUI_STATE")
                local_port = comfy_state.get("local_port") if isinstance(comfy_state, dict) else None
                comfy_port = int(local_port or app_globals.get("COMFY_BACKEND", 28188) or 28188)
                base_url = f"http://127.0.0.1:{comfy_port}"
                _ensure_comfy_custom_nodes_loaded(
                    base_url,
                    [(
                        "Load LakonLab Adapter",
                        SULPHUR3_PIH3_MODEL_ID,
                        [dict(PIFLOW_NODE_SPEC)],
                        ["diffusion_models", "text_encoders", "vae", "loras"],
                    )],
                )
                spark_node = _detect_or_install_spark_node(base_url)
                resolve_paths = app_globals.get("_resolve_comfyui_persistence_paths")
                if callable(resolve_paths):
                    comfy_root, persist_root, _, _, _ = resolve_paths()
                else:
                    comfy_root = "/content/ComfyUI"
                    persist_root = comfy_root
                resolved_lora = _ensure_pih3_4step_lora_available(comfy_root, persist_root, base_url)
                if not resolved_lora:
                    raise RuntimeError(f"未能加载或下载 pi-H3 1.5 加速器权重 ({PIH3_4STEP_LORA})")
                req_steps = int(getattr(req_obj, "num_inference_steps", 4) or 4) if req_obj is not None else 4
                prompt, pih3_patched = patch_comfy_h3_sulphur3_pih3_prompt(
                    prompt,
                    lora_name=resolved_lora,
                    spark_node_name=spark_node,
                    steps=req_steps,
                )
                if pih3_patched:
                    attn_tag = spark_node or "dense"
                    print(
                        f"[CanvasHub] 已将 ComfyUI 节点图切换为 Sulphur-3 · pi-H3 1.5 ({req_steps} 步纯蒸馏 · {attn_tag} · 原生 VAE)",
                        flush=True,
                    )
            class_types = (
                {spec.get("class_type") for spec in prompt.values() if isinstance(spec, dict)}
                if isinstance(prompt, dict)
                else set()
            )
            requirements: list[tuple[str, str | None, list[dict[str, Any]], list[str] | None]] = []
            if {"LoadH3Corrector", "ApplyH3Corrector"} & class_types:
                requirements.append(("LoadH3Corrector", "minimax_h3_sulphur3", [], ["h3_correctors"]))
            if "BFSMiniMaxH3NativeTemporal" in class_types:
                requirements.append((
                    "BFSMiniMaxH3NativeTemporal",
                    "minimax_h3_ref2va_tara",
                    [{
                        "type": "git",
                        "name": "ComfyUI-BFSNodes",
                        "url": "https://github.com/alisson-anjos/ComfyUI-BFSNodes.git",
                        "subdir": "ComfyUI-BFSNodes",
                    }],
                    None,
                ))
            if "VHS_LoadVideo" in class_types:
                requirements.append((
                    "VHS_LoadVideo",
                    None,
                    [{
                        "type": "git",
                        "name": "ComfyUI-VideoHelperSuite",
                        "url": "https://github.com/Kosinkadink/ComfyUI-VideoHelperSuite.git",
                        "subdir": "ComfyUI-VideoHelperSuite",
                    }],
                    None,
                ))
            if requirements:
                comfy_state = app_globals.get("COMFYUI_STATE")
                local_port = comfy_state.get("local_port") if isinstance(comfy_state, dict) else None
                comfy_port = int(local_port or app_globals.get("COMFY_BACKEND", 28188) or 28188)
                _ensure_comfy_custom_nodes_loaded(f"http://127.0.0.1:{comfy_port}", requirements)
            has_sigma = "MiniMaxH3SigmaShift" in class_types
            has_spark = any(str(ct or "").startswith(SPARK_H3_NODE_PREFIX) for ct in class_types)
            has_bfs_tara = "BFSMiniMaxH3NativeTemporal" in class_types
            if (
                isinstance(prompt, dict)
                and has_sigma
                and not has_spark
                and not has_bfs_tara
                and target_model_id != SULPHUR3_PIH3_MODEL_ID
            ):
                comfy_state = app_globals.get("COMFYUI_STATE")
                local_port = comfy_state.get("local_port") if isinstance(comfy_state, dict) else None
                comfy_port = int(local_port or app_globals.get("COMFY_BACKEND", 28188) or 28188)
                base_url = f"http://127.0.0.1:{comfy_port}"
                spark_node = _detect_or_install_spark_node(base_url)
                if spark_node:
                    req_steps = int(getattr(req_obj, "num_inference_steps", 0) or 0) if req_obj is not None else 0
                    prompt, spark_patched = patch_comfy_h3_spark_attention_prompt(
                        prompt,
                        spark_node_name=spark_node,
                        steps=(req_steps or None),
                        mode=SPARK_H3_DEFAULT_MODE,
                        warmup_ratio=SPARK_H3_DEFAULT_WARMUP_RATIO,
                    )
                    if spark_patched:
                        print(
                            f"[CanvasHub] 已为 {target_model_id or pipeline_arch or 'minimax_h3'} "
                            f"自动启用 {spark_node} 稀疏加速 (fidelity · warmup={SPARK_H3_DEFAULT_WARMUP_RATIO:.0%})",
                            flush=True,
                        )
            return prompt

        _wrapped_build_comfy_h3_api_prompt_for_request._canvashub_h3vid_patched = True
        app_globals["_build_comfy_h3_api_prompt_for_request"] = _wrapped_build_comfy_h3_api_prompt_for_request

    orig_ensure_vram = app_globals.get("_ensure_vram_for_new_model_locked")
    if callable(orig_ensure_vram) and not getattr(orig_ensure_vram, "_canvashub_vram_coreside_wrapped", False):

        def _wrapped_ensure_vram_for_new_model_locked(target_id: str, required_free_gb: float) -> list[str]:
            live_catalog = app_globals.get("MODEL_CATALOG") or catalog
            loaded_runtimes = app_globals.get("LOADED_RUNTIMES")
            adjusted_required = float(required_free_gb)
            if target_id in _UPSCALER_MIN_FREE_VRAM_GB:
                adjusted_required = min(adjusted_required, _UPSCALER_MIN_FREE_VRAM_GB[target_id])

            if not _is_comfy_model_id(target_id, live_catalog) or not isinstance(loaded_runtimes, dict):
                return orig_ensure_vram(target_id, adjusted_required)

            stashed_comfy: list[tuple[str, Any]] = []
            for mid in list(loaded_runtimes.keys()):
                if mid == target_id:
                    continue
                entry = loaded_runtimes.get(mid)
                if _is_comfy_runtime_entry(mid, entry, live_catalog):
                    stashed_comfy.append((mid, loaded_runtimes.pop(mid)))

            prev_stashed_count = int(getattr(_COMFY_STASH_CTX, "count", 0) or 0)
            _COMFY_STASH_CTX.count = prev_stashed_count + len(stashed_comfy)
            try:
                return orig_ensure_vram(target_id, adjusted_required)
            finally:
                _COMFY_STASH_CTX.count = prev_stashed_count
                if stashed_comfy:
                    tail = list(loaded_runtimes.items())
                    loaded_runtimes.clear()
                    for mid, entry in stashed_comfy:
                        loaded_runtimes[mid] = entry
                    for mid, entry in tail:
                        if mid not in loaded_runtimes:
                            loaded_runtimes[mid] = entry

        _wrapped_ensure_vram_for_new_model_locked._canvashub_vram_coreside_wrapped = True  # type: ignore[attr-defined]
        app_globals["_ensure_vram_for_new_model_locked"] = _wrapped_ensure_vram_for_new_model_locked

    orig_release_pipe = app_globals.get("_release_pipeline_object")
    if callable(orig_release_pipe) and not getattr(orig_release_pipe, "_canvashub_release_coreside_wrapped", False):

        def _wrapped_release_pipeline_object(pipe_obj: Any) -> Any:
            if isinstance(pipe_obj, dict) and pipe_obj.get("backend") == "comfy_h3":
                live_catalog = app_globals.get("MODEL_CATALOG") or catalog
                loaded_runtimes = app_globals.get("LOADED_RUNTIMES") or {}
                has_other_comfy = int(getattr(_COMFY_STASH_CTX, "count", 0) or 0) > 0 or any(
                    _is_comfy_runtime_entry(mid, entry, live_catalog) and entry.get("pipeline") is not pipe_obj
                    for mid, entry in (loaded_runtimes.items() if isinstance(loaded_runtimes, dict) else ())
                )
                if has_other_comfy:
                    return None
            return orig_release_pipe(pipe_obj)

        _wrapped_release_pipeline_object._canvashub_release_coreside_wrapped = True  # type: ignore[attr-defined]
        app_globals["_release_pipeline_object"] = _wrapped_release_pipeline_object

    orig_moss_builder = app_globals.get("_build_moss_image_api_prompt_for_request")
    if callable(orig_moss_builder) and not getattr(orig_moss_builder, "_canvashub_kandinsky_imgsr_wrapped", False):

        def _wrapped_build_moss_image_api_prompt_for_request(
            req: Any,
            seed: int,
            ref_image_filenames: list[str] | None = None,
            save_prefix: str = "image/EasyColab_MOSS",
        ) -> dict[str, Any]:
            if str(getattr(req, "model_id", "") or "").strip() == KANDINSKY_IMAGE_SR_MODEL_ID:
                refs = [str(x).strip() for x in (ref_image_filenames or []) if str(x).strip()]
                if not refs:
                    raise RuntimeError("图像超分模式下请先上传待超分的原图 (<Picture 1>)")
                comfy_state = app_globals.get("COMFYUI_STATE")
                local_port = comfy_state.get("local_port") if isinstance(comfy_state, dict) else None
                comfy_port = int(local_port or app_globals.get("COMFY_BACKEND", 28188) or 28188)
                base_url = f"http://127.0.0.1:{comfy_port}"
                _ensure_comfy_custom_nodes_loaded(
                    base_url,
                    [("KandinskyImageSRLoader", KANDINSKY_IMAGE_SR_MODEL_ID, [dict(KANDINSKY_SR_NODE_SPEC)], ["diffusion_models", "vae"])],
                )
                _free_comfy_vram_if_tight(base_url, 28.0, json_request_fn)
                opts = parse_upscale_options(req)
                preferred_dit = KANDINSKY_IMAGE_SR_INT8 if opts["precision"] == "int8" else KANDINSKY_IMAGE_SR_BF16
                loader_inputs = _fetch_comfy_node_inputs(base_url, "KandinskyImageSRLoader", json_request_fn, timeout=4.0)
                vae_inputs = _fetch_comfy_node_inputs(base_url, "VAELoader", json_request_fn, timeout=4.0)
                model_name = _resolve_comfy_combo_choice(loader_inputs, "model", preferred_dit)
                vae_name = _resolve_comfy_combo_choice(vae_inputs, "vae_name", FLUX1_VAE_FILENAME)
                return build_kandinsky_image_sr_prompt(
                    input_image_filename=refs[0],
                    model_name=model_name,
                    vae_name=vae_name,
                    scale=opts["scale"],
                    creativity=opts["creativity"],
                    tile_batch_size=opts["tile_batch_size"],
                    kernels=opts["kernels"],
                    save_prefix=save_prefix,
                )
            return orig_moss_builder(req, seed, ref_image_filenames=ref_image_filenames, save_prefix=save_prefix)

        _wrapped_build_moss_image_api_prompt_for_request._canvashub_kandinsky_imgsr_wrapped = True  # type: ignore[attr-defined]
        app_globals["_build_moss_image_api_prompt_for_request"] = _wrapped_build_moss_image_api_prompt_for_request

    orig_recavsr_builder = app_globals.get("_build_recavsr_api_prompt_for_request")
    if callable(orig_recavsr_builder) and not getattr(orig_recavsr_builder, "_canvashub_kandinsky_vsr_wrapped", False):

        def _wrapped_build_recavsr_api_prompt_for_request(
            req: Any,
            seed: int,
            ref_video_filename: str,
            save_prefix: str = "video/EasyColab_ReCaVSR",
        ) -> dict[str, Any]:
            model_id = str(getattr(req, "model_id", "") or "").strip()
            comfy_state = app_globals.get("COMFYUI_STATE")
            local_port = comfy_state.get("local_port") if isinstance(comfy_state, dict) else None
            comfy_port = int(local_port or app_globals.get("COMFY_BACKEND", 28188) or 28188)
            base_url = f"http://127.0.0.1:{comfy_port}"
            if model_id == KANDINSKY_VIDEO_SR_MODEL_ID:
                if not str(ref_video_filename or "").strip():
                    raise RuntimeError("视频超分模式下请先上传待超分的原视频 (<Video 1>)")
                _ensure_comfy_custom_nodes_loaded(
                    base_url,
                    [("KandinskyVideoSRLoader", KANDINSKY_VIDEO_SR_MODEL_ID, [dict(KANDINSKY_SR_NODE_SPEC)], ["diffusion_models", "vae", "latent_upscale_models"])],
                )
                _free_comfy_vram_if_tight(base_url, 40.0, json_request_fn)
                opts = parse_upscale_options(req)
                preferred_dit = KANDINSKY_VSR_INT8 if opts["precision"] == "int8" else KANDINSKY_VSR_BF16
                loader_inputs = _fetch_comfy_node_inputs(base_url, "KandinskyVideoSRLoader", json_request_fn, timeout=4.0)
                dit_name = _resolve_comfy_combo_choice(loader_inputs, "dit", preferred_dit)
                kvae_name = _resolve_comfy_combo_choice(loader_inputs, "kvae", KANDINSKY_KVAE_BF16)
                x2_name = _resolve_comfy_combo_choice(loader_inputs, "upscaler_x2", KANDINSKY_LU_X2_BF16)
                x4_name = _resolve_comfy_combo_choice(loader_inputs, "upscaler_x4", KANDINSKY_LU_X4_BF16)
                return build_kandinsky_video_sr_prompt(
                    input_video_filename=ref_video_filename,
                    dit_name=dit_name,
                    kvae_name=kvae_name,
                    upscaler_x2_name=x2_name,
                    upscaler_x4_name=x4_name,
                    scale=opts["scale"],
                    seed=seed,
                    overlap=opts["overlap"],
                    encoder=opts["encoder"],
                    fps=opts["fps"],
                    kernels=opts["kernels"],
                    window_frames=opts["window_frames"],
                    stitch=opts["stitch"],
                    save_prefix=save_prefix,
                )
            _ensure_comfy_custom_nodes_loaded(
                base_url,
                [("ReCaVSRLoader", RECAVSR_MODEL_ID, [dict(RECAVSR_NODE_SPEC)], ["recavsr"])],
            )
            _free_comfy_vram_if_tight(base_url, 32.0, json_request_fn)
            return orig_recavsr_builder(
                req=req,
                seed=seed,
                ref_video_filename=ref_video_filename,
                save_prefix=save_prefix,
            )

        _wrapped_build_recavsr_api_prompt_for_request._canvashub_kandinsky_vsr_wrapped = True  # type: ignore[attr-defined]
        app_globals["_build_recavsr_api_prompt_for_request"] = _wrapped_build_recavsr_api_prompt_for_request

    orig_fast_dl = app_globals.get("fast_parallel_hf_download")
    if callable(orig_fast_dl) and not getattr(orig_fast_dl, "_canvashub_live_speed_wrapped", False):
        app_globals["fast_parallel_hf_download"] = _build_live_speed_hf_downloader(app_globals, orig_fast_dl)

    app_globals["load_minimax_h3_image_pipeline"] = _comfy_load_minimax_h3_image_pipeline
    app_globals["run_minimax_h3_image_inference"] = _comfy_run_minimax_h3_image_inference
    app_globals["_CANVASHUB_COMFY_H3_IMAGE_INSTALLED"] = True
    print("[CanvasHub] MiniMax-H3-Image 已切换为 ComfyUI Pruned BF16 + Heretic NVFP4 全驻显存管线 (~53.2GB)", flush=True)
    return True

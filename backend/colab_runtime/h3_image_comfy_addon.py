"""Colab runtime addon switching MiniMax-H3-Image to native ComfyUI Pruned BF16,
adding TriPRISM 3-way merge support, and streaming live HuggingFace download speed."""
from __future__ import annotations

from collections import deque
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
import re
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
H3_IMAGE_REPO_ID = "Comfy-Org/MiniMax-H3-Image"
H3_IMAGE_CLIP_REPO_ID = "Momoking/Qwen3-VL-32B-Heretic-MiniMax-H3-NVFP4"
H3_IMAGE_APPROX_GB = 53.17

TRIPRISM_MODEL_ID = "minimax_h3_triprism"
TRIPRISM_REPO_ID = "OliviaRossi/Minimax-H3-Sulphur3-10Erosmax-SingularityV2-TriPrism"
TRIPRISM_UNET = "Sulphur3_10ErosMax_SingularityV2_TriPRISM_dmad_pdmd_realism_bf16.safetensors"
TRIPRISM_VIDEO_VAE = "minimax_h3_video_vae_int8_convrot.safetensors"
TRIPRISM_AUDIO_VAE = "minimax_h3_audio_vae_fp32.safetensors"
TRIPRISM_VIDEO_VAE_REPO_ID = "Comfy-Org/MiniMax-H3"
TRIPRISM_APPROX_GB = 55.33
_FAST_PARALLEL_MIN_BYTES = 32 * 1024 * 1024

H3_IMAGE_PACK_MODELS = [
    ("diffusion_models", H3_IMAGE_UNET, H3_IMAGE_REPO_ID, f"diffusion_models/{H3_IMAGE_UNET}", 37.47),
    ("text_encoders", H3_IMAGE_CLIP, H3_IMAGE_CLIP_REPO_ID, H3_IMAGE_CLIP, 14.61),
    ("vae", H3_IMAGE_VAE, H3_IMAGE_REPO_ID, f"vae/{H3_IMAGE_VAE}", 1.09),
]

H3_IMAGE_CATALOG_FILES = [
    (f"diffusion_models/{H3_IMAGE_UNET}", "MiniMax-H3-Image Pruned BF16 图像主干 (37.47 GB)"),
    (f"text_encoders/{H3_IMAGE_CLIP}", "Heretic 无审核 Qwen3-VL 32B NVFP4 编码器 (14.61 GB，与视频共享)"),
    (f"vae/{H3_IMAGE_VAE}", "MiniMax-H3-Image FP16 图像 VAE (1.09 GB)"),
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

_ACTIVE_JOB_CTX = threading.local()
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


def build_comfy_h3_image_prompt(
    *,
    prompt: str,
    width: int,
    height: int,
    seed: int,
    ref_image_filenames: list[str] | tuple[str, ...] | None = None,
    save_prefix: str = "image/comfy_h3_image",
    tiled_vae_schema: dict[str, Any] | bool | None = None,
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
        "inputs": {"model": ["1", 0], "conditioning": ["5", 0]},
    }
    graph["30"] = {
        "class_type": "BasicScheduler",
        "inputs": {"scheduler": "sgm_uniform", "steps": 6, "denoise": 1.0, "model": ["1", 0]},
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


def _build_live_speed_hf_downloader(app_globals: dict[str, Any], orig_fast_dl: Any) -> Any:
    """Wrap fast_parallel_hf_download to publish live MB/s & ETA into Colab status state."""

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

        url = f"https://huggingface.co/{repo_id}/resolve/main/{filename}"
        opener = urllib.request.build_opener(redirect_cls())
        headers = {"User-Agent": "EasyColab/2.0"}
        token = (hf_token or os.environ.get("HF_TOKEN") or "").strip()
        if token:
            headers["Authorization"] = f"Bearer {token}"

        try:
            probe_req = urllib.request.Request(url, headers={**headers, "Range": "bytes=0-0"})
            with opener.open(probe_req, timeout=20) as resp:
                cdn_url = resp.geturl()
                content_range = resp.headers.get("Content-Range", "")
                if "/" in content_range:
                    total_size = int(content_range.split("/")[-1])
                else:
                    total_size = int(resp.headers.get("Content-Length", 0))

            if total_size < _FAST_PARALLEL_MIN_BYTES:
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

            with open(temp_path, "wb") as f:
                f.truncate(total_size)

            downloaded_bytes = 0
            dl_lock = threading.Lock()
            start_ts = time.monotonic()
            last_print_ts = [0.0]
            last_touch_ts = [start_ts]
            speed_window: deque[tuple[float, int]] = deque([(start_ts, 0)])

            worker_count = max(1, int(num_connections or 8))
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
                    headers={"User-Agent": "EasyColab/2.0", "Range": f"bytes={start_b}-{end_b}"},
                )
                with urllib.request.urlopen(chunk_req, timeout=60) as r, open(temp_path, "r+b") as wf:
                    wf.seek(start_b)
                    while True:
                        buf = r.read(4 * 1024 * 1024)
                        if not buf:
                            break
                        wf.write(buf)
                        now = time.monotonic()
                        with dl_lock:
                            downloaded_bytes += len(buf)
                            while speed_window and (now - speed_window[0][0]) > 2.5:
                                speed_window.popleft()
                            speed_window.append((now, downloaded_bytes))
                            should_emit = (now - last_print_ts[0]) >= 0.35 or downloaded_bytes >= total_size
                            if should_emit:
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
                                file_pct = min(100, int(downloaded_bytes * 100 / total_size))
                                cur_gb = downloaded_bytes / (1024 ** 3)
                                tot_gb = total_size / (1024 ** 3)
                                rem_bytes = max(0, total_size - downloaded_bytes)
                                eta_s = int(rem_bytes / max(1.0, bps)) if (rem_bytes > 0 and bps > 0) else 0
                                eta_txt = format_download_eta(eta_s) if rem_bytes > 0 else ""
                                eta_part = f" · 剩余 {eta_txt}" if eta_txt else ""
                                live_msg = f"{prefix}正在下载 {base_name} ({cur_gb:.2f}/{tot_gb:.2f} GB · {file_pct}% · {speed_txt}{eta_part})"
                                overall_prog = round(
                                    min(0.98, max(base_prog, base_prog + file_span * (downloaded_bytes / float(total_size)))),
                                    3,
                                )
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

            with ThreadPoolExecutor(max_workers=worker_count) as pool:
                futures = [pool.submit(_download_chunk, r) for r in ranges]
                for fut in as_completed(futures):
                    fut.result()

            os.replace(temp_path, dest_path)
            return dest_path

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

    _wrapped_fast_parallel_hf_download._canvashub_live_speed_wrapped = True  # type: ignore[attr-defined]
    return _wrapped_fast_parallel_hf_download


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
            "+ FP16 VAE (1.09GB)"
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
            "Sulphur-3 + 10Eros-Max + SingularityV2 三融合 BF16 主干 (37.54GB) + DMAD/PDMD/Realism"
        ),
        "approx_size_gb": TRIPRISM_APPROX_GB,
        "workflows": [],
        "models": list(TRIPRISM_PACK_MODELS),
        "custom_nodes": [],
    }
    packs[:] = [p for p in packs if isinstance(p, dict) and p.get("id") not in ("minimax_h3_image", TRIPRISM_MODEL_ID)]
    packs.append(pack_entry)
    packs.append(triprism_pack_entry)

    catalog["minimax_h3_image"] = {
        "id": "minimax_h3_image",
        "name": "MiniMax-H3-Image (Pruned BF16 · 无限制 4K)",
        "repo_id": H3_IMAGE_REPO_ID,
        "modality": "image",
        "pipeline_arch": "minimax_h3_image",
        "comfy_pack_id": "minimax_h3_image",
        "category": (
            "ComfyUI 原生 · Pruned BF16 (37.47GB) + Heretic 无审核 NVFP4 (14.61GB 共享) "
            "+ FP16 VAE · ~53GB 全驻显存零卸载"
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
            "+ DMAD/PDMD/Realism · 8 步极速无限制音视频"
        ),
        "approx_size_gb": TRIPRISM_APPROX_GB,
        "files": list(TRIPRISM_CATALOG_FILES),
    }

    if isinstance(app_globals.get("MINIMAX_H3_IMAGE_FILES"), list):
        app_globals["MINIMAX_H3_IMAGE_FILES"] = list(H3_IMAGE_CATALOG_FILES)
    if isinstance(app_globals.get("BUILTIN_MODEL_IDS"), set):
        app_globals["BUILTIN_MODEL_IDS"].update({"minimax_h3_image", TRIPRISM_MODEL_ID})
    cached_status_map = app_globals.get("_CACHED_FILE_STATUS_MAP")
    if isinstance(cached_status_map, dict):
        cached_status_map.pop("minimax_h3_image", None)
        cached_status_map.pop(TRIPRISM_MODEL_ID, None)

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
            dl_state["message"] = f"正在启动并预热 {spec['name']} ComfyUI 推理引擎 (--highvram)..."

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
        mode_label = f"{spec['name']} · ComfyUI API (--highvram 全驻显存 ~53GB)"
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

            save_prefix = f"image/comfy_h3_image_{run_token}_{int(seed)}"
            api_prompt = build_comfy_h3_image_prompt(
                prompt=prompt,
                width=w,
                height=h,
                seed=seed,
                ref_image_filenames=ref_filenames,
                save_prefix=save_prefix,
                tiled_vae_schema=tiled_schema,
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
                        raise RuntimeError(f"ComfyUI 推理执行失败: {status_obj.get('messages') or []}")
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
            print(
                f"[CanvasHub] MiniMax-H3-Image ComfyUI 推理完成 ({w}x{h}, refs={len(ref_filenames)}): {elapsed_total:.1f}s",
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

            if not force_restart and not is_starting and _is_local_comfy_ready(comfy_port, timeout=1.5):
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
            return prompt

        _wrapped_build_comfy_h3_api_prompt_for_request._canvashub_h3vid_patched = True
        app_globals["_build_comfy_h3_api_prompt_for_request"] = _wrapped_build_comfy_h3_api_prompt_for_request

    orig_fast_dl = app_globals.get("fast_parallel_hf_download")
    if callable(orig_fast_dl) and not getattr(orig_fast_dl, "_canvashub_live_speed_wrapped", False):
        app_globals["fast_parallel_hf_download"] = _build_live_speed_hf_downloader(app_globals, orig_fast_dl)

    app_globals["load_minimax_h3_image_pipeline"] = _comfy_load_minimax_h3_image_pipeline
    app_globals["run_minimax_h3_image_inference"] = _comfy_run_minimax_h3_image_inference
    app_globals["_CANVASHUB_COMFY_H3_IMAGE_INSTALLED"] = True
    print("[CanvasHub] MiniMax-H3-Image 已切换为 ComfyUI Pruned BF16 + Heretic NVFP4 全驻显存管线 (~53.2GB)", flush=True)
    return True

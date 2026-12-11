"""Environment readiness, shared Python venv probing, and safe model binding for Ideogram 4.6."""
from __future__ import annotations

import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
import tempfile
from typing import Any, Dict, List, Optional, Tuple

from .contracts import ENGINE, PRECISION

REQUIRED_PACKAGES: Dict[str, tuple[int, ...]] = {
    "mlx": (0, 31, 0),
    "transformers": (5, 0, 0),
    "safetensors": (0, 7, 0),
    "numpy": (1, 26, 0),
    "pillow": (10, 0, 0),
}

REQUIRED_WEIGHT_FILES = (
    ("dit", "diffusion_models/ideogram_4.6_bf16.safetensors", "Diffusion BF16 主模型"),
    ("text_encoder", "text_encoders/qwen3vl_8b_int8_convrot.safetensors", "Qwen3-VL INT8 ConvRot 文本编码器"),
    ("vae", "vae/flux2-vae.safetensors", "Flux.2 VAE 解码器"),
)
REQUIRED_TOKENIZER_FILE = "tokenizer.json"

CONFIG_FILENAME = "config.json"


def _default_project_root() -> Path:
    return Path(__file__).resolve().parents[4]


def supported_platform() -> bool:
    return platform.system() == "Darwin" and platform.machine().lower() == "arm64"


def resolve_root(app_data_dir: str | Path | None = None, project_root: str | Path | None = None) -> Path:
    proj = Path(project_root or _default_project_root()).resolve()
    base = Path(app_data_dir or proj).resolve()
    return base / "components" / "ideogram46"


def shared_python(
    *,
    project_root: str | Path | None = None,
    components: str | Path | None = None,
) -> Optional[Path]:
    """Resolve CanvasHub's shared main .venv Python interpreter (never installs packages)."""
    proj = Path(project_root or _default_project_root()).resolve()
    venv_py = proj / ".venv" / "bin" / "python"
    if venv_py.is_file():
        return venv_py
    if components:
        comp_base = Path(components)
        for name in ("kandinsky-sr", "qwen21", "krea2"):
            receipt = comp_base / name / "installed.json"
            if receipt.is_file():
                try:
                    py = json.loads(receipt.read_text(encoding="utf-8")).get("python")
                    if isinstance(py, str) and Path(py).is_absolute() and Path(py).is_file():
                        return Path(py)
                except (OSError, ValueError):
                    pass
    if not getattr(sys, "frozen", False):
        return Path(sys.executable).absolute()
    return None


def probe_environment(python: Optional[Path]) -> Dict[str, Any]:
    if python is None or not python.is_file():
        return {
            "ready": False,
            "python_label": "未找到",
            "packages": {},
            "cv2_ready": False,
            "reasons": ["未找到画布共享主 .venv Python 环境"],
        }

    spec = {name: list(ver) for name, ver in REQUIRED_PACKAGES.items()}
    code = (
        "import importlib.metadata as m, json, platform, re, sys\n"
        "def vt(s):\n"
        "  nums = [int(x) for x in re.findall(r'\\d+', str(s).split('+', 1)[0])[:3]]\n"
        "  return tuple(nums + [0] * (3 - len(nums)))\n"
        "versions, bad = {}, []\n"
        "for name, minv in json.loads(sys.argv[1]).items():\n"
        "  try:\n"
        "    got = m.version(name)\n"
        "    versions[name] = got\n"
        "    if vt(got) < tuple(minv): bad.append(name)\n"
        "  except m.PackageNotFoundError:\n"
        "    bad.append(name)\n"
        "try:\n"
        "  import cv2  # noqa: F401\n"
        "  cv2_ok = True\n"
        "except Exception:\n"
        "  cv2_ok = False\n"
        "print(json.dumps({'python_version': platform.python_version(), 'versions': versions, 'missing_or_old': bad, 'cv2_ready': cv2_ok}))\n"
    )
    try:
        raw = subprocess.check_output([str(python), "-I", "-c", code, json.dumps(spec)], text=True, timeout=30)
        info = json.loads(raw)
    except Exception as exc:
        return {
            "ready": False,
            "python_label": "探测失败",
            "packages": {},
            "cv2_ready": False,
            "reasons": [f"探测画布 .venv 依赖失败：{exc}"],
        }

    missing = list(info.get("missing_or_old") or [])
    cv2_ok = bool(info.get("cv2_ready"))
    reasons: List[str] = []
    if missing:
        reasons.append(f"画布主 .venv 缺少或版本过低：{', '.join(missing)}")
    if not cv2_ok:
        reasons.append("画布主 .venv 缺少 cv2（diff_snapback 需要）")
    return {
        "ready": not reasons,
        "python_label": f"Python {info.get('python_version') or '?'}",
        "packages": dict(info.get("versions") or {}),
        "cv2_ready": cv2_ok,
        "reasons": reasons,
    }


def _read_config(root: Path) -> Dict[str, str]:
    cfg_path = root / CONFIG_FILENAME
    if not cfg_path.is_file():
        return {}
    try:
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return {}
        return {
            "comfy_dir": str(data.get("comfy_dir") or "").strip(),
            "tokenizer_dir": str(data.get("tokenizer_dir") or "").strip(),
        }
    except (OSError, ValueError):
        return {}


def _resolve_tokenizer_candidate(comfy_dir: Path, explicit_tokenizer_dir: str = "") -> Optional[Path]:
    candidates: List[Path] = []
    if explicit_tokenizer_dir:
        candidates.append(Path(explicit_tokenizer_dir).expanduser())
    candidates.extend([
        comfy_dir / "tokenizer",
        comfy_dir,
        comfy_dir.parent / "Ideogram-4.6-dev" / "tokenizer",
    ])
    for cand in candidates:
        try:
            resolved = cand.resolve()
        except OSError:
            continue
        if (resolved / REQUIRED_TOKENIZER_FILE).is_file():
            return resolved
    return None


def resolve_model_paths(root: str | Path) -> Tuple[Optional[Path], Optional[Path], str]:
    """Return (comfy_dir, tokenizer_dir, source_kind) without inventing missing weights."""
    root_path = Path(root).resolve()
    cfg = _read_config(root_path)
    if cfg.get("comfy_dir"):
        comfy = Path(cfg["comfy_dir"]).expanduser().resolve()
        tok = _resolve_tokenizer_candidate(comfy, cfg.get("tokenizer_dir", ""))
        return comfy, tok, "custom"

    default_dir = root_path / "models"
    if default_dir.is_dir():
        tok = _resolve_tokenizer_candidate(default_dir)
        return default_dir.resolve(), tok, "default"
    return None, None, "unconfigured"


def inspect_models(comfy_dir: Optional[Path], tokenizer_dir: Optional[Path]) -> Dict[str, Any]:
    files: Dict[str, Dict[str, Any]] = {}
    missing_labels: List[str] = []
    total_bytes = 0

    for key, rel, label in REQUIRED_WEIGHT_FILES:
        target = (comfy_dir / rel) if comfy_dir is not None else None
        exists = bool(target is not None and target.is_file() and target.stat().st_size > 0)
        size = int(target.stat().st_size) if exists and target is not None else 0
        total_bytes += size
        files[key] = {
            "label": label,
            "filename": Path(rel).name,
            "exists": exists,
            "bytes": size,
        }
        if not exists:
            missing_labels.append(f"{label}（{Path(rel).name}）")

    tok_file = (tokenizer_dir / REQUIRED_TOKENIZER_FILE) if tokenizer_dir is not None else None
    tok_exists = bool(tok_file is not None and tok_file.is_file() and tok_file.stat().st_size > 0)
    tok_size = int(tok_file.stat().st_size) if tok_exists and tok_file is not None else 0
    total_bytes += tok_size
    files["tokenizer"] = {
        "label": "Qwen3-VL 分词器",
        "filename": REQUIRED_TOKENIZER_FILE,
        "exists": tok_exists,
        "bytes": tok_size,
    }
    if not tok_exists:
        missing_labels.append("Qwen3-VL 分词器（tokenizer.json）")

    return {
        "ready": not missing_labels,
        "files": files,
        "total_bytes": total_bytes,
        "reasons": [f"缺少模型文件：{item}" for item in missing_labels],
    }


def _safe_dir_label(path: Optional[Path], root: Path, source_kind: str) -> str:
    if path is None or source_kind == "unconfigured":
        return "未配置"
    if source_kind == "default":
        return "components/ideogram46/models"
    return f"…/{path.name}" if path.name else "自定义目录"


def bind_models(
    root: str | Path,
    model_dir: str,
    tokenizer_dir: str = "",
) -> Dict[str, Any]:
    raw_model = str(model_dir or "").strip()
    if not raw_model:
        raise ValueError("请输入权重根目录路径")
    if "\x00" in raw_model or "\x00" in str(tokenizer_dir or ""):
        raise ValueError("路径包含非法字符")

    resolved_comfy = Path(raw_model).expanduser().resolve()
    if not resolved_comfy.is_dir():
        raise ValueError("指定的权重目录不存在")

    raw_tok = str(tokenizer_dir or "").strip()
    if raw_tok:
        resolved_tok_cand = Path(raw_tok).expanduser().resolve()
        if not resolved_tok_cand.is_dir():
            raise ValueError("指定的分词器目录不存在")
        resolved_tok = _resolve_tokenizer_candidate(resolved_comfy, str(resolved_tok_cand))
    else:
        resolved_tok = _resolve_tokenizer_candidate(resolved_comfy)

    model_check = inspect_models(resolved_comfy, resolved_tok)
    if not model_check["ready"]:
        raise ValueError("；".join(model_check["reasons"]))

    assert resolved_tok is not None
    root_path = Path(root).resolve()
    root_path.mkdir(parents=True, exist_ok=True)
    cfg_path = root_path / CONFIG_FILENAME
    payload = {
        "comfy_dir": str(resolved_comfy),
        "tokenizer_dir": str(resolved_tok),
    }
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=root_path, prefix=".cfg-", delete=False) as fh:
        tmp_path = Path(fh.name)
        json.dump(payload, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    os.replace(tmp_path, cfg_path)
    return {
        "ok": True,
        "model_source": "custom",
        "model_dir_label": _safe_dir_label(resolved_comfy, root_path, "custom"),
        **model_check,
    }


def status(
    root: str | Path,
    *,
    project_root: str | Path | None = None,
    components: str | Path | None = None,
    env_probe: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    root_path = Path(root).resolve()
    plat_ok = supported_platform()
    py = shared_python(project_root=project_root, components=components)
    env = env_probe if env_probe is not None else probe_environment(py)
    comfy_dir, tokenizer_dir, source_kind = resolve_model_paths(root_path)
    models = inspect_models(comfy_dir, tokenizer_dir)

    reasons: List[str] = []
    if not plat_ok:
        reasons.append("仅支持 Apple Silicon macOS (arm64)")
    reasons.extend(env.get("reasons") or [])
    if source_kind == "unconfigured":
        reasons.append("尚未配置 Ideogram 4.6 本地权重目录")
    else:
        reasons.extend(models.get("reasons") or [])

    ready = bool(plat_ok and env.get("ready") and models.get("ready"))
    return {
        "ok": True,
        "ready": ready,
        "platform_supported": plat_ok,
        "environment_ready": bool(plat_ok and env.get("ready")),
        "models_ready": bool(models.get("ready")),
        "engine": ENGINE,
        "precision": PRECISION,
        "magic_prompt_backend": "canvas_llm_api",
        "python_label": env.get("python_label") or "",
        "packages": env.get("packages") or {},
        "cv2_ready": bool(env.get("cv2_ready")),
        "model_source": source_kind,
        "model_dir_configured": source_kind != "unconfigured",
        "model_dir_label": _safe_dir_label(comfy_dir, root_path, source_kind),
        "files": models["files"],
        "total_bytes": models["total_bytes"],
        "reasons": reasons,
    }

"""Explicit preparation and readiness status for pure-MLX Kandinsky ImageSR 2.0 on Apple Silicon."""
from __future__ import annotations

import argparse
import fcntl
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import time
from typing import Any, Dict, List, Optional

from ..app_config import APP_DATA_DIR
from ..local_image.downloads import DIRECT, download
from .contracts import BACKEND, ENGINE, MODEL_KEY, MODEL_VARIANT_LABEL, PREPARE_PREFIX

ASSETS_LOCK = Path(__file__).with_name("assets.lock.json")
SHARED_RECEIPTS = ("qwen21", "krea2", "moss")
GITHUB_RAW_URL = "https://raw.githubusercontent.com/{repo}/{revision}/{file}"
HF_URL = "https://huggingface.co/{repo}/resolve/{revision}/{file}"

REQUIRED_PACKAGES: Dict[str, tuple[int, ...]] = {
    "mlx": (0, 31, 0),
    "numpy": (1, 26, 0),
    "pillow": (10, 0, 0),
    "huggingface-hub": (0, 25, 0),
    "safetensors": (0, 4, 0),
    "scipy": (1, 11, 0),
}


def component_root() -> Path:
    return APP_DATA_DIR / "components" / "kandinsky-sr"


def src_dir(root: Optional[Path] = None) -> Path:
    return Path(root or component_root()) / "src"


def python_package_root(root: Optional[Path] = None) -> Path:
    return src_dir(root) / "src"


def default_model_dir(root: Optional[Path] = None) -> Path:
    return Path(root or component_root()) / "assets" / MODEL_KEY


def emit(stage: str, message: str, **extra: Any) -> None:
    payload = {"stage": stage, "message": message, **extra}
    print(PREPARE_PREFIX + json.dumps(payload, ensure_ascii=False), flush=True)


def load_assets() -> Dict[str, Any]:
    return json.loads(ASSETS_LOCK.read_text(encoding="utf-8"))


def read_receipt(root: Optional[Path] = None) -> Dict[str, Any]:
    try:
        value = json.loads((Path(root or component_root()) / "installed.json").read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def supported_platform() -> bool:
    return platform.system() == "Darwin" and platform.machine().lower() == "arm64"


def shared_python(receipt: Optional[Dict[str, Any]] = None, components: Optional[Path] = None) -> Optional[Path]:
    """Resolve the shared CanvasHub Python interpreter without importing MLX."""
    recorded = (receipt or {}).get("python")
    if isinstance(recorded, str) and recorded.strip():
        candidate = Path(recorded)
        if candidate.is_absolute() and candidate.is_file():
            return candidate
    if not getattr(sys, "frozen", False):
        return Path(sys.executable).absolute()
    base = Path(components or APP_DATA_DIR / "components")
    for name in SHARED_RECEIPTS:
        value = read_receipt(base / name).get("python")
        if isinstance(value, str) and Path(value).is_absolute() and Path(value).is_file():
            return Path(value)
    return None


def launcher_python(components: Optional[Path] = None) -> Optional[Path]:
    """Interpreter that runs `prepare` (must import backend.*)."""
    return shared_python(components=components)


def probe_packages(
    python: Path,
    expected: Dict[str, tuple[int, ...]] = REQUIRED_PACKAGES,
) -> List[str]:
    """Return names of missing or under-versioned packages checked in the target interpreter."""
    spec = {name: list(ver) if isinstance(ver, (tuple, list)) else str(ver) for name, ver in expected.items()}
    code = (
        "import importlib.metadata as m, json, re, sys\n"
        "def vt(s):\n"
        "  nums = [int(x) for x in re.findall(r'\\d+', str(s).split('+', 1)[0])[:3]]\n"
        "  return tuple(nums + [0] * (3 - len(nums)))\n"
        "def cur(n):\n"
        "  try: return m.version(n)\n"
        "  except m.PackageNotFoundError: return None\n"
        "bad = []\n"
        "for name, minv in json.loads(sys.argv[1]).items():\n"
        "  got = cur(name)\n"
        "  req = tuple(minv) if isinstance(minv, list) else vt(minv)\n"
        "  if got is None or vt(got) < req: bad.append(name)\n"
        "print(json.dumps(bad))"
    )
    output = subprocess.check_output([str(python), "-I", "-c", code, json.dumps(spec)], text=True, timeout=30)
    return json.loads(output)


def installed_versions(
    python: Path,
    expected: Dict[str, tuple[int, ...]] = REQUIRED_PACKAGES,
) -> Dict[str, str]:
    """Read exact installed package versions for the receipt inside the target interpreter."""
    code = (
        "import importlib.metadata as m, json, sys\n"
        "out = {}\n"
        "for name in json.loads(sys.argv[1]):\n"
        "  try: out[name] = m.version(name)\n"
        "  except m.PackageNotFoundError: pass\n"
        "print(json.dumps(out))"
    )
    output = subprocess.check_output(
        [str(python), "-I", "-c", code, json.dumps(list(expected.keys()))],
        text=True,
        timeout=30,
    )
    return json.loads(output)


def _require_regular_file(directory: Path, rel_path: str) -> Path:
    candidate = (directory / rel_path).resolve()
    if not candidate.is_relative_to(directory) or not candidate.is_file() or candidate.is_symlink():
        raise ValueError(f"模型目录缺少必要文件: {rel_path}")
    return candidate


def _is_positive_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def validate_local_model_dir(path: Path) -> Path:
    """Validate a local Kandinsky ImageSR 2.0 Diffusers or MLX checkpoint directory."""
    directory = Path(path).expanduser().resolve()
    if not directory.is_dir():
        raise ValueError("指定的模型目录不存在")

    model_index = _require_regular_file(directory, "model_index.json")
    transformer_cfg_path = _require_regular_file(directory, "transformer/config.json")
    vae_cfg_path = _require_regular_file(directory, "vae/config.json")
    _require_regular_file(directory, "vae/diffusion_pytorch_model.safetensors")

    try:
        index_meta = json.loads(model_index.read_text(encoding="utf-8"))
        transformer_cfg = json.loads(transformer_cfg_path.read_text(encoding="utf-8"))
        vae_cfg = json.loads(vae_cfg_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError("模型配置文件无法读取") from exc

    if not isinstance(index_meta, dict) or index_meta.get("_class_name") != "KandinskyImageSRPipeline":
        raise ValueError("模型索引不是 KandinskyImageSRPipeline")
    if not isinstance(vae_cfg, dict):
        raise ValueError("VAE 配置格式无效")
    if not isinstance(transformer_cfg, dict):
        raise ValueError("Transformer 配置格式无效")

    class_name = transformer_cfg.get("_class_name")
    if class_name is not None:
        if class_name != "KandinskyImageSRBakedTransformer3DModel":
            raise ValueError("Transformer 配置不是 KandinskyImageSRBakedTransformer3DModel")
    else:
        timesteps = transformer_cfg.get("baked_timesteps")
        if (
            not isinstance(timesteps, list)
            or not timesteps
            or not _is_positive_int(transformer_cfg.get("num_visual_blocks"))
            or not _is_positive_int(transformer_cfg.get("model_dim"))
        ):
            raise ValueError("Transformer MLX 配置缺少必要字段")

    shards_index = directory / "transformer" / "diffusion_pytorch_model.safetensors.index.json"
    single_weights = directory / "transformer" / "diffusion_pytorch_model.safetensors"
    if shards_index.is_file() and not shards_index.is_symlink():
        try:
            weight_map = json.loads(shards_index.read_text(encoding="utf-8")).get("weight_map") or {}
        except (OSError, ValueError) as exc:
            raise ValueError("Transformer 分片索引损坏") from exc
        shards = sorted(set(str(v) for v in weight_map.values()))
        if not shards:
            raise ValueError("Transformer 分片索引不包含分片记录")
        for shard in shards:
            _require_regular_file(directory, f"transformer/{shard}")
    elif not (single_weights.is_file() and not single_weights.is_symlink()):
        raise ValueError("Transformer 缺少 safetensors 权重文件")

    return directory


def resolve_model_dir(root: Optional[Path] = None) -> Path:
    receipt = read_receipt(root)
    bound = receipt.get("model_dir")
    if isinstance(bound, str) and bound.strip():
        return Path(bound)
    return default_model_dir(root)


def missing_source(root: Optional[Path] = None) -> List[str]:
    base = src_dir(root)
    missing: List[str] = []
    for rel, item in load_assets()["source"]["files"].items():
        target = base / rel
        if not target.is_file() or target.is_symlink() or target.stat().st_size != int(item["size"]):
            missing.append(rel)
    return missing


def missing_model_assets(root: Optional[Path] = None) -> List[str]:
    base = default_model_dir(root)
    missing: List[str] = []
    for rel, item in load_assets()["model"]["files"].items():
        target = base / rel
        if not target.is_file() or target.is_symlink() or target.stat().st_size != int(item["size"]):
            missing.append(rel)
    return missing


def download_bytes() -> int:
    assets = load_assets()
    src_total = sum(int(item["size"]) for item in assets["source"]["files"].values())
    model_total = sum(int(item["size"]) for item in assets["model"]["files"].values())
    return src_total + model_total


def status(root: Optional[Path] = None, *, probe=None) -> Dict[str, Any]:
    """Readiness and reasons for the UI, without exposing host filesystem paths."""
    probe = probe or probe_packages
    root = Path(root or component_root())
    reasons: List[str] = []
    if not supported_platform():
        reasons.append("Kandinsky SR MLX 仅支持 Apple Silicon macOS")
    receipt = read_receipt(root)
    if not receipt:
        reasons.append("Kandinsky SR 环境尚未准备")
    elif receipt.get("backend") != BACKEND:
        reasons.append("Kandinsky SR 需要重新准备以切换至纯 MLX 引擎")
    else:
        python = shared_python(receipt, components=root.parent)
        if python is None or not python.is_file():
            reasons.append("Kandinsky SR 共享 Python 环境缺失")
        else:
            try:
                mismatched = probe(python, REQUIRED_PACKAGES)
            except (OSError, ValueError, subprocess.SubprocessError):
                reasons.append("无法检查 Kandinsky SR 共享 MLX 环境")
            else:
                if mismatched:
                    reasons.append(f"Kandinsky SR 依赖版本未满足：{mismatched[0]}")
        miss_src = missing_source(root)
        if miss_src:
            reasons.append(f"Kandinsky SR 运行代码缺失：{miss_src[0]}")
        bound_model = receipt.get("model_dir")
        if isinstance(bound_model, str) and bound_model.strip():
            try:
                validate_local_model_dir(Path(bound_model))
            except ValueError as exc:
                reasons.append(f"已绑定本地模型无效：{exc}")
        else:
            miss_model = missing_model_assets(root)
            if miss_model:
                reasons.append(f"Kandinsky SR 模型文件缺失：{miss_model[0]}")

    return {
        "ready": not reasons,
        "reasons": reasons,
        "prepared_at": receipt.get("prepared_at"),
        "download_bytes": download_bytes(),
        "model_variant": receipt.get("model_variant") or MODEL_VARIANT_LABEL,
        "engine": ENGINE,
        "backend": BACKEND,
    }


def _fetch_file(fetch, urls, target: Path, item: Dict[str, Any], progress) -> None:
    kwargs: Dict[str, Any] = {"size": int(item["size"]), "progress": progress}
    if item.get("sha256"):
        kwargs["sha256_value"] = item["sha256"]
    elif item.get("blob_id"):
        kwargs["blob_id"] = item["blob_id"]
    for index, (url, proxies) in enumerate(urls):
        try:
            fetch(url, target, proxies=proxies, **kwargs)
            return
        except Exception as error:
            if index + 1 == len(urls):
                raise RuntimeError(f"{target.name} 下载失败：{str(error)[:200]}") from error


def _download_assets(root: Path, fetch, *, include_model: bool) -> None:
    assets = load_assets()
    source_meta = assets["source"]
    model_meta = assets["model"]
    total = sum(int(item["size"]) for item in source_meta["files"].values())
    if include_model:
        total += sum(int(item["size"]) for item in model_meta["files"].values())
    done = 0

    source_base = src_dir(root)
    for rel, item in source_meta["files"].items():
        target = source_base / rel
        emit("assets", f"下载 MLX 推理代码 · {rel}", downloaded=done, total=total, file=rel)

        def report_src(position: int, _size: int, base: int = done, label: str = rel) -> None:
            emit("assets", f"下载 MLX 推理代码 · {label}", downloaded=base + position, total=total, file=label)

        url = GITHUB_RAW_URL.format(repo=source_meta["repo"], revision=source_meta["revision"], file=rel)
        _fetch_file(fetch, [(url, None), (url, DIRECT)], target, item, report_src)
        done += int(item["size"])

    if not include_model:
        return

    model_base = default_model_dir(root)
    for rel, item in model_meta["files"].items():
        target = model_base / rel
        emit("assets", f"校验或下载 {model_meta['repo']} · {rel}", downloaded=done, total=total, file=rel)

        def report_model(position: int, _size: int, base: int = done, label: str = rel) -> None:
            emit("assets", f"校验或下载 {model_meta['repo']} · {label}", downloaded=base + position, total=total, file=label)

        url = HF_URL.format(repo=model_meta["repo"], revision=model_meta["revision"], file=rel)
        _fetch_file(fetch, [(url, None), (url, DIRECT)], target, item, report_model)
        done += int(item["size"])


def prepare(
    *,
    root: Optional[Path] = None,
    model_dir: Optional[str | Path] = None,
    skip_model: bool = False,
    fetch=download,
    probe=probe_packages,
    version_reader=installed_versions,
) -> Dict[str, Any]:
    """User-triggered: verify shared MLX packages, sync pinned MLX source, reuse/fetch weights, write receipt."""
    root = Path(root or component_root())
    if not supported_platform():
        raise RuntimeError("Kandinsky SR MLX 仅支持 Apple Silicon macOS")

    if skip_model and model_dir is not None and str(model_dir).strip():
        raise ValueError("--skip-model 与 --model-dir 不能同时使用")

    python = shared_python(components=root.parent)
    if python is None or not python.is_file():
        raise RuntimeError("未找到 CanvasHub 共享 Python 环境")
    missing_pkgs = probe(python, REQUIRED_PACKAGES)
    if missing_pkgs:
        raise RuntimeError(f"共享 Python 环境缺少或版本过低：{', '.join(missing_pkgs)}")

    bound_dir: Optional[Path] = None
    model_variant = MODEL_VARIANT_LABEL
    if model_dir is not None and str(model_dir).strip():
        bound_dir = validate_local_model_dir(Path(model_dir))
        model_variant = f"{MODEL_VARIANT_LABEL} (本地绑定)"

    root.mkdir(parents=True, exist_ok=True)
    with (root / ".install.lock").open("w", encoding="utf-8") as guard:
        fcntl.flock(guard, fcntl.LOCK_EX)
        emit("environment", "清理旧版隔离环境并校验共享 MLX 依赖...")
        shutil.rmtree(root / "venv", ignore_errors=True)
        stale_pytorch_src = src_dir(root) / "src" / "kandinsky_image_sr"
        if stale_pytorch_src.exists() or missing_source(root):
            shutil.rmtree(src_dir(root), ignore_errors=True)
        _download_assets(root, fetch, include_model=(bound_dir is None and not skip_model))
        if skip_model:
            default_model_dir(root).mkdir(parents=True, exist_ok=True)
        try:
            versions = version_reader(python, REQUIRED_PACKAGES)
        except (OSError, ValueError, subprocess.SubprocessError):
            versions = {}
        assets = load_assets()
        receipt: Dict[str, Any] = {
            "schema_version": 2,
            "backend": BACKEND,
            "python": str(python),
            "prepared_at": int(time.time()),
            "source_repo": assets["source"]["repo"],
            "source_revision": assets["source"]["revision"],
            "versions": versions,
            "model_variant": model_variant,
        }
        if bound_dir is not None:
            receipt["model_dir"] = str(bound_dir)
        pending = root / "installed.json.tmp"
        pending.write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(pending, root / "installed.json")
    emit("complete", "Kandinsky SR MLX 运行环境已就绪（请将模型权重放入默认目录）" if skip_model else "Kandinsky SR MLX 环境已就绪")
    return status(root, probe=probe)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Prepare the pure-MLX Kandinsky ImageSR 2.0 environment")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("status")
    prep = commands.add_parser("prepare")
    prep.add_argument("--model-dir", default=None, help="Bind an existing local Kandinsky-ImageSR-2.0 directory")
    prep.add_argument("--skip-model", action="store_true", help="Prepare MLX source without downloading model weights")
    args = parser.parse_args(argv)
    try:
        result = (
            prepare(model_dir=getattr(args, "model_dir", None), skip_model=bool(getattr(args, "skip_model", False)))
            if args.command == "prepare"
            else status()
        )
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        emit("failed", str(error)[:400])
        raise SystemExit(1) from error
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

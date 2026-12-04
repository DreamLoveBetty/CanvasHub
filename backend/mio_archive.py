#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Incremental GitHub mirror cache & query service for Kirishima Mio Design Archive."""

from __future__ import annotations

from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait as futures_wait
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import threading
import time
import urllib.parse
import uuid
from typing import Any

import requests

from . import storage_paths as _storage_paths
from .thumb_cache import thumb_url_for_media_url

DEFAULT_MIO_REPO_URL = "https://github.com/DreamLoveBetty/mio-design-archive-sync"
DEFAULT_MIO_RAW_BASE = (
    "https://raw.githubusercontent.com/DreamLoveBetty/mio-design-archive-sync/main/archive"
)
HTTP_TIMEOUT = 25
MAX_MANIFEST_BYTES = 10 * 1024 * 1024
MAX_IMAGE_BYTES = 20 * 1024 * 1024
DOWNLOAD_WORKERS = 8

SERIES_ORDER = ("hair", "cloth", "pose")
_REL_ASSET_PATTERN = re.compile(
    r"^assets/(?:sheets|tiles)/[A-Za-z0-9._-]+\.(?:jpg|jpeg|png|webp)$"
)

_RUNS: dict[str, dict[str, Any]] = {}
_RUNS_LOCK = threading.RLock()
_CANCEL_EVENTS: dict[str, threading.Event] = {}


def mio_raw_base() -> str:
    """Return configured raw archive base URL without trailing slash."""
    override = str(os.environ.get("MIO_ARCHIVE_RAW_BASE") or "").strip()
    return (override or DEFAULT_MIO_RAW_BASE).rstrip("/")


def _archive_root() -> Path:
    """Resolve storage root dynamically so test sandboxes can override SOURCE_IMAGE_DIR."""
    return _storage_paths.SOURCE_IMAGE_DIR.expanduser() / "mio_archive"


def _manifest_path() -> Path:
    return _archive_root() / "manifest.json"


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _validate_rel_asset_path(raw_path: Any) -> str:
    clean = str(raw_path or "").replace("\\", "/")
    if not _REL_ASSET_PATTERN.fullmatch(clean):
        raise ValueError(f"Mio 档案资源路径不合法: {raw_path!r}")
    return clean


def _safe_asset_file(root: Path, rel_path: str) -> Path:
    valid_rel = _validate_rel_asset_path(rel_path)
    root_resolved = root.resolve()
    candidate = root.joinpath(*valid_rel.split("/"))
    if candidate.is_symlink():
        raise ValueError(f"Mio 档案资源不允许为符号链接: {valid_rel}")
    for parent in candidate.parents:
        if parent == root:
            break
        if parent.is_symlink():
            raise ValueError(f"Mio 档案目录不允许为符号链接: {valid_rel}")
    resolved = candidate.resolve()
    if not resolved.is_relative_to(root_resolved):
        raise ValueError(f"Mio 档案路径越界: {valid_rel}")
    return resolved


def _is_valid_image_bytes(data: bytes) -> bool:
    if len(data) < 12:
        return False
    if data[:2] == b"\xff\xd8":
        return True
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return True
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return True
    return False


def _is_valid_image_file(path: Path) -> bool:
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size < 12:
            return False
        with path.open("rb") as f:
            head = f.read(12)
        return _is_valid_image_bytes(head)
    except OSError:
        return False


def _local_media_urls(rel_path: str) -> tuple[str, str]:
    encoded = urllib.parse.quote(f"mio_archive/{rel_path}", safe="/")
    url = f"/source_image/{encoded}"
    return url, thumb_url_for_media_url(url)


def _read_local_manifest(path: Path | None = None) -> dict[str, Any] | None:
    target = path or _manifest_path()
    if not target.is_file() or target.is_symlink():
        return None
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or not isinstance(data.get("volumes"), list):
            return None
        return data
    except (OSError, json.JSONDecodeError):
        return None


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".{uuid.uuid4().hex[:8]}.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _write_bytes_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".{uuid.uuid4().hex[:8]}.tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def _sanitize_external_url(raw_url: Any) -> str:
    text = str(raw_url or "").strip()
    if not text:
        return ""
    try:
        parsed = urllib.parse.urlparse(text)
    except Exception:
        return ""
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        return ""
    return text


def _validate_manifest_payload(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError("manifest.json 格式无效：根节点必须是对象")
    volumes = payload.get("volumes")
    if not isinstance(volumes, list):
        raise ValueError("manifest.json 格式无效：缺少 volumes 列表")
    cleaned_volumes: list[dict[str, Any]] = []
    for raw_vol in volumes:
        if not isinstance(raw_vol, dict):
            continue
        vol = dict(raw_vol)
        vol["sheet"] = _validate_rel_asset_path(vol.get("sheet", ""))
        if "url" in vol:
            vol["url"] = _sanitize_external_url(vol.get("url"))
        cleaned_items: list[dict[str, Any]] = []
        for raw_item in vol.get("items") or []:
            if not isinstance(raw_item, dict):
                continue
            item = dict(raw_item)
            item["tile"] = _validate_rel_asset_path(item.get("tile", ""))
            cleaned_items.append(item)
        vol["items"] = cleaned_items
        vol["count"] = int(vol.get("count") or len(cleaned_items))
        cleaned_volumes.append(vol)
    result = dict(payload)
    result["source_url"] = _sanitize_external_url(result.get("source_url"))
    result["volumes"] = cleaned_volumes
    if not isinstance(result.get("tagdict"), dict):
        result["tagdict"] = {}
    return result


def _fetch_remote_manifest() -> dict[str, Any]:
    url = f"{mio_raw_base()}/manifest.json"
    resp = requests.get(url, timeout=HTTP_TIMEOUT)
    resp.raise_for_status()
    content = resp.content
    if len(content) > MAX_MANIFEST_BYTES:
        raise ValueError(f"manifest.json 体积过大: {len(content)} bytes")
    parsed = json.loads(content.decode("utf-8"))
    return _validate_manifest_payload(parsed)


def _collect_asset_paths(manifest: dict[str, Any]) -> list[str]:
    seen: set[str] = set()
    rel_paths: list[str] = []
    for vol in manifest.get("volumes") or []:
        if not isinstance(vol, dict):
            continue
        candidates = [vol.get("sheet", "")]
        for item in vol.get("items") or []:
            if isinstance(item, dict):
                candidates.append(item.get("tile", ""))
        for rel in candidates:
            if not rel:
                continue
            valid = _validate_rel_asset_path(rel)
            if valid not in seen:
                seen.add(valid)
                rel_paths.append(valid)
    return rel_paths


def _count_missing_images(manifest: dict[str, Any], root: Path) -> tuple[int, int]:
    rel_paths = _collect_asset_paths(manifest)
    missing = 0
    for rel in rel_paths:
        try:
            dest = _safe_asset_file(root, rel)
        except ValueError:
            missing += 1
            continue
        if not _is_valid_image_file(dest):
            missing += 1
    return len(rel_paths), missing


def _snapshot_run(run: dict[str, Any] | None) -> dict[str, Any] | None:
    if not run:
        return None
    return dict(run)


def _current_active_run_snapshot() -> dict[str, Any] | None:
    with _RUNS_LOCK:
        running = [r for r in _RUNS.values() if r.get("status") == "running"]
        if not running:
            return None
        latest = max(running, key=lambda r: float(r.get("started_at") or 0))
        return _snapshot_run(latest)


def _latest_run_snapshot() -> dict[str, Any] | None:
    with _RUNS_LOCK:
        if not _RUNS:
            return None
        latest = max(
            _RUNS.values(),
            key=lambda r: max(float(r.get("finished_at") or 0), float(r.get("started_at") or 0)),
        )
        return _snapshot_run(latest)


def get_mio_archive_library() -> dict[str, Any]:
    """Return local cached Mio Design Archive catalog enriched with same-origin image URLs."""
    root = _archive_root()
    manifest = _read_local_manifest(root / "manifest.json")
    active_run = _current_active_run_snapshot()
    last_run = _latest_run_snapshot()

    if not manifest:
        return {
            "ok": True,
            "synced": False,
            "repo_url": DEFAULT_MIO_REPO_URL,
            "raw_base": mio_raw_base(),
            "source": "",
            "source_url": "",
            "generated": "",
            "synced_at": "",
            "prefix": "",
            "negative": "",
            "tagdict": {},
            "counts": {
                "volumes": 0,
                "items": 0,
                "images": 0,
                "local_images": 0,
                "missing_images": 0,
                "by_series": {},
            },
            "volumes": [],
            "active_run": active_run,
            "last_run": last_run,
        }

    volumes_out: list[dict[str, Any]] = []
    seen_images: dict[str, bool] = {}

    def _inspect_rel(rel: str) -> tuple[bool, str, str]:
        try:
            valid = _validate_rel_asset_path(rel)
            dest = _safe_asset_file(root, valid)
            cached = _is_valid_image_file(dest)
            seen_images[valid] = cached
            if cached:
                url, thumb = _local_media_urls(valid)
                return True, url, thumb
        except ValueError:
            pass
        return False, "", ""

    total_items = 0
    by_series: dict[str, dict[str, int]] = {}
    for raw_vol in manifest.get("volumes") or []:
        if not isinstance(raw_vol, dict):
            continue
        vol = dict(raw_vol)
        vol["url"] = _sanitize_external_url(vol.get("url"))
        sheet_rel = str(vol.get("sheet") or "")
        sheet_cached, sheet_url, sheet_thumb = _inspect_rel(sheet_rel)
        vol["sheet_cached"] = sheet_cached
        vol["sheet_url"] = sheet_url
        vol["sheet_thumb_url"] = sheet_thumb

        items_out: list[dict[str, Any]] = []
        for raw_item in vol.get("items") or []:
            if not isinstance(raw_item, dict):
                continue
            item = dict(raw_item)
            tile_rel = str(item.get("tile") or "")
            tile_cached, tile_url, tile_thumb = _inspect_rel(tile_rel)
            item["tile_cached"] = tile_cached
            item["tile_url"] = tile_url
            item["tile_thumb_url"] = tile_thumb
            items_out.append(item)
        vol["items"] = items_out
        vol["count"] = int(vol.get("count") or len(items_out))
        volumes_out.append(vol)

        series = str(vol.get("series") or "").strip()
        if series:
            bucket = by_series.setdefault(series, {"volumes": 0, "items": 0})
            bucket["volumes"] += 1
            bucket["items"] += len(items_out)
        total_items += len(items_out)

    total_images = len(seen_images)
    local_images = sum(1 for ok in seen_images.values() if ok)
    missing_images = total_images - local_images

    return {
        "ok": True,
        "synced": True,
        "repo_url": DEFAULT_MIO_REPO_URL,
        "raw_base": mio_raw_base(),
        "source": str(manifest.get("source") or ""),
        "source_url": _sanitize_external_url(manifest.get("source_url")),
        "generated": str(manifest.get("generated") or ""),
        "synced_at": str(manifest.get("synced_at") or ""),
        "prefix": str(manifest.get("prefix") or ""),
        "negative": str(manifest.get("negative") or ""),
        "tagdict": manifest.get("tagdict") if isinstance(manifest.get("tagdict"), dict) else {},
        "counts": {
            "volumes": len(volumes_out),
            "items": total_items,
            "images": total_images,
            "local_images": local_images,
            "missing_images": missing_images,
            "by_series": by_series,
        },
        "volumes": volumes_out,
        "active_run": active_run,
        "last_run": last_run,
    }


def check_mio_archive_updates() -> dict[str, Any]:
    """Compare remote GitHub archive manifest with local manifest and cached image files."""
    root = _archive_root()
    local_manifest = _read_local_manifest(root / "manifest.json")
    remote_manifest = _fetch_remote_manifest()

    remote_vols = {
        str(v.get("slug")): v
        for v in remote_manifest.get("volumes") or []
        if isinstance(v, dict) and v.get("slug")
    }
    local_vols = {
        str(v.get("slug")): v
        for v in (local_manifest or {}).get("volumes") or []
        if isinstance(v, dict) and v.get("slug")
    }
    new_or_changed_vols = sum(
        1 for slug, vol in remote_vols.items() if local_vols.get(slug) != vol
    )
    total_remote_images, missing_images = _count_missing_images(remote_manifest, root)

    manifest_differs = True
    if local_manifest is not None:
        local_cmp = dict(local_manifest)
        remote_cmp = dict(remote_manifest)
        local_cmp["synced_at"] = ""
        remote_cmp["synced_at"] = ""
        manifest_differs = local_cmp != remote_cmp

    remote_items = sum(len(v.get("items") or []) for v in remote_manifest.get("volumes") or [])
    local_items = sum(len(v.get("items") or []) for v in (local_manifest or {}).get("volumes") or [])

    return {
        "ok": True,
        "has_updates": bool(local_manifest is None or manifest_differs or missing_images > 0),
        "local_synced": local_manifest is not None,
        "local_generated": str((local_manifest or {}).get("generated") or ""),
        "remote_generated": str(remote_manifest.get("generated") or ""),
        "local_synced_at": str((local_manifest or {}).get("synced_at") or ""),
        "remote_synced_at": str(remote_manifest.get("synced_at") or ""),
        "local_volumes": len(local_vols),
        "remote_volumes": len(remote_vols),
        "local_items": local_items,
        "remote_items": remote_items,
        "total_images": total_remote_images,
        "missing_images": missing_images,
        "new_volumes": new_or_changed_vols,
    }


def _update_run(run_id: str, **fields: Any) -> dict[str, Any]:
    with _RUNS_LOCK:
        run = _RUNS[run_id]
        run.update(fields)
        return dict(run)


def _download_single_asset(
    raw_base: str,
    root: Path,
    rel_path: str,
    *,
    force: bool,
    cancel_event: threading.Event | None = None,
) -> str:
    if cancel_event is not None and cancel_event.is_set():
        return "cancelled"
    dest = _safe_asset_file(root, rel_path)
    if not force and _is_valid_image_file(dest):
        return "skipped"
    url = f"{raw_base}/{urllib.parse.quote(rel_path, safe='/')}"
    resp = requests.get(url, timeout=HTTP_TIMEOUT)
    try:
        resp.raise_for_status()
        data = resp.content
    finally:
        close_fn = getattr(resp, "close", None)
        if callable(close_fn):
            close_fn()
    if cancel_event is not None and cancel_event.is_set():
        return "cancelled"
    if len(data) > MAX_IMAGE_BYTES:
        raise ValueError(f"图片文件过大: {rel_path} ({len(data)} bytes)")
    if not _is_valid_image_bytes(data):
        raise ValueError(f"图片文件格式无效: {rel_path}")
    _write_bytes_atomic(dest, data)
    return "downloaded"


def _run_sync_worker(run_id: str, *, force: bool, cancel_event: threading.Event) -> None:
    root = _archive_root()
    raw_base = mio_raw_base()
    try:
        _update_run(
            run_id,
            phase="manifest",
            message="正在从 GitHub 获取 Mio 档案索引...",
            progress_percent=5,
        )
        manifest = _fetch_remote_manifest()
        if cancel_event.is_set():
            _update_run(
                run_id,
                status="cancelled",
                phase="cancelled",
                finished_at=int(time.time()),
                message="已取消 Mio 档案同步。",
            )
            return

        root.mkdir(parents=True, exist_ok=True)
        local_manifest_copy = dict(manifest)
        local_manifest_copy.setdefault("synced_at", _now_iso())
        _write_json_atomic(root / "manifest.json", local_manifest_copy)

        rel_paths = _collect_asset_paths(manifest)
        total_images = len(rel_paths)
        total_volumes = len(manifest.get("volumes") or [])
        total_items = sum(len(v.get("items") or []) for v in manifest.get("volumes") or [])

        to_download: list[str] = []
        skipped = 0
        for rel in rel_paths:
            dest = _safe_asset_file(root, rel)
            if not force and _is_valid_image_file(dest):
                skipped += 1
            else:
                to_download.append(rel)

        _update_run(
            run_id,
            phase="downloading",
            total_volumes=total_volumes,
            total_items=total_items,
            total_images=total_images,
            skipped_images=skipped,
            processed_images=skipped,
            progress_percent=10 if total_images == 0 else max(10, int(skipped * 100 / max(1, total_images))),
            message=(
                f"索引已更新，待下载 {len(to_download)} 张图片（已跳过 {skipped} 张）..."
                if to_download
                else "所有图片均已缓存，无需重复下载。"
            ),
        )

        downloaded = 0
        error_count = 0
        processed = skipped

        if to_download:
            pool = ThreadPoolExecutor(max_workers=DOWNLOAD_WORKERS)
            pending = {}
            try:
                for rel in to_download:
                    if cancel_event.is_set():
                        break
                    fut = pool.submit(_download_single_asset, raw_base, root, rel, force=force, cancel_event=cancel_event)
                    pending[fut] = rel

                while pending:
                    if cancel_event.is_set():
                        for other in pending:
                            other.cancel()
                        break
                    done, _ = futures_wait(list(pending.keys()), timeout=0.1, return_when=FIRST_COMPLETED)
                    if not done:
                        continue
                    for fut in done:
                        pending.pop(fut, None)
                        if cancel_event.is_set():
                            continue
                        try:
                            outcome = fut.result()
                            if outcome == "cancelled":
                                continue
                            if outcome == "downloaded":
                                downloaded += 1
                            else:
                                skipped += 1
                        except Exception:
                            error_count += 1
                        processed += 1
                        pct = min(99, max(10, int(processed * 100 / max(1, total_images))))
                        _update_run(
                            run_id,
                            processed_images=processed,
                            downloaded_images=downloaded,
                            skipped_images=skipped,
                            error_count=error_count,
                            progress_percent=pct,
                            message=f"正在下载图集素材 ({processed}/{total_images})...",
                        )
                    if cancel_event.is_set():
                        for other in pending:
                            other.cancel()
                        break
            finally:
                pool.shutdown(wait=not cancel_event.is_set(), cancel_futures=True)

        if cancel_event.is_set():
            _update_run(
                run_id,
                status="cancelled",
                phase="cancelled",
                finished_at=int(time.time()),
                processed_images=processed,
                downloaded_images=downloaded,
                skipped_images=skipped,
                error_count=error_count,
                message=f"已停止同步（已完成 {processed}/{total_images} 张）。",
            )
            return

        if to_download and downloaded == 0 and error_count >= len(to_download):
            raise RuntimeError("所有待下载图片均失败，请检查网络连接。")

        final_msg = (
            f"同步完成：共 {total_volumes} 卷 / {total_items} 件，本次下载 {downloaded} 张，跳过 {skipped} 张"
            + (f"，失败 {error_count} 张" if error_count else "。")
        )
        _update_run(
            run_id,
            status="completed",
            phase="completed",
            finished_at=int(time.time()),
            processed_images=total_images if error_count == 0 else processed,
            downloaded_images=downloaded,
            skipped_images=skipped,
            error_count=error_count,
            progress_percent=100 if error_count == 0 else min(99, int(processed * 100 / max(1, total_images))),
            message=final_msg,
        )
    except Exception as exc:
        _update_run(
            run_id,
            status="error",
            phase="error",
            finished_at=int(time.time()),
            message=f"Mio 档案同步失败：{exc}",
        )
    finally:
        with _RUNS_LOCK:
            _CANCEL_EVENTS.pop(run_id, None)


def start_mio_archive_sync(*, force: bool = False) -> dict[str, Any]:
    """Start background incremental sync from GitHub repo, or return active run."""
    with _RUNS_LOCK:
        active = _current_active_run_snapshot()
        if active:
            return {"ok": True, "started": False, "run": active}

        run_id = f"mio_sync_{uuid.uuid4().hex[:12]}"
        cancel_event = threading.Event()
        run_record: dict[str, Any] = {
            "run_id": run_id,
            "status": "running",
            "phase": "queued",
            "started_at": int(time.time()),
            "finished_at": 0,
            "total_volumes": 0,
            "total_items": 0,
            "total_images": 0,
            "processed_images": 0,
            "downloaded_images": 0,
            "skipped_images": 0,
            "error_count": 0,
            "progress_percent": 0,
            "message": "正在准备同步 Mio 档案...",
            "force": bool(force),
        }
        _RUNS[run_id] = run_record
        _CANCEL_EVENTS[run_id] = cancel_event

    worker = threading.Thread(
        target=_run_sync_worker,
        args=(run_id,),
        kwargs={"force": bool(force), "cancel_event": cancel_event},
        daemon=True,
    )
    worker.start()
    return {"ok": True, "started": True, "run": _snapshot_run(run_record)}


def stop_mio_archive_sync(run_id: str = "") -> dict[str, Any]:
    """Cancel an active Mio archive sync run."""
    clean_id = str(run_id or "").strip()
    with _RUNS_LOCK:
        target_id = clean_id
        if not target_id:
            active = _current_active_run_snapshot()
            target_id = str(active["run_id"]) if active else ""
        if not target_id or target_id not in _RUNS:
            return {"ok": False, "error": "同步任务不存在或已结束"}
        event = _CANCEL_EVENTS.get(target_id)
        if event:
            event.set()
        run = _RUNS[target_id]
        if run.get("status") == "running":
            run["message"] = "正在停止同步..."
        return {"ok": True, "run": _snapshot_run(run)}


def get_mio_archive_sync_run(run_id: str) -> dict[str, Any] | None:
    """Return a snapshot of a Mio archive sync run by ID."""
    clean_id = str(run_id or "").strip()
    if not clean_id:
        return None
    with _RUNS_LOCK:
        return _snapshot_run(_RUNS.get(clean_id))

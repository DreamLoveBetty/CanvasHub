"""Authenticated HTTP adapter for Ideogram 4.6 MLX BF16 (/api/ideogram46/*)."""
from __future__ import annotations

from urllib.parse import parse_qs, urlparse

from backend.routes.base import ProtectedRouter
from .contracts import MAX_IMAGE_UPLOAD


def create_router(service, *, attach_lineage=None):
    def query(handler, name: str, default: str = "") -> str:
        return parse_qs(urlparse(handler.path).query).get(name, [default])[0]

    def handle_status(handler):
        refresh = query(handler, "refresh", "") in {"1", "true", "yes"}
        handler.send_json(service.status(refresh=refresh))

    def handle_bind_models(handler):
        try:
            body = handler.read_json_body(max_bytes=16 * 1024)
            handler.send_json(service.bind_models(body))
        except ValueError as exc:
            handler.send_json({"ok": False, "error": str(exc)}, 400)
        except RuntimeError as exc:
            handler.send_json({"ok": False, "error": str(exc)}, 409)

    def handle_unload(handler):
        try:
            length = int(handler.headers.get("Content-Length") or 0)
            if length > 4096:
                raise ValueError("请求过大")
            if length > 0:
                handler.rfile.read(length)
            handler.send_json(service.unload())
        except ValueError as exc:
            handler.send_json({"ok": False, "error": str(exc)}, 400)
        except RuntimeError as exc:
            handler.send_json({"ok": False, "error": str(exc)}, 409)

    def handle_upload(handler):
        try:
            size = int(handler.headers.get("Content-Length") or 0)
            if size <= 0 or size > MAX_IMAGE_UPLOAD:
                raise ValueError("参考图为空或超过 32 MB 限制")
            content = handler.rfile.read(size)
            if len(content) != size:
                raise ValueError("参考图上传不完整")
            filename = query(handler, "name", "reference")
            handler.send_json(service.upload_image(content, filename))
        except ValueError as exc:
            handler.send_json({"ok": False, "error": str(exc)}, 400)

    def handle_magic_prompt(handler):
        try:
            body = handler.read_json_body(max_bytes=64 * 1024)
            handler.send_json(service.preview_magic_prompt(body))
        except ValueError as exc:
            handler.send_json({"ok": False, "error": str(exc)}, 400)
        except RuntimeError as exc:
            handler.send_json({"ok": False, "error": str(exc)}, 502)

    def handle_generate(handler):
        try:
            body = handler.read_json_body(max_bytes=256 * 1024)
            result = service.submit(body, attach_lineage=attach_lineage)
            handler.send_json(result, 202)
        except ValueError as exc:
            handler.send_json({"ok": False, "error": str(exc)}, 400)
        except RuntimeError as exc:
            code = 503 if "繁忙" in str(exc) else 409
            handler.send_json({"ok": False, "error": str(exc)}, code)

    def handle_cancel(handler):
        try:
            body = handler.read_json_body(max_bytes=16 * 1024)
            task_id = body.get("task_id") if isinstance(body, dict) else ""
            handler.send_json(service.cancel(task_id))
        except ValueError as exc:
            handler.send_json({"ok": False, "error": str(exc)}, 400)

    return ProtectedRouter(
        {
            ("GET", "/api/ideogram46/status"): handle_status,
            ("POST", "/api/ideogram46/bind-models"): handle_bind_models,
            ("POST", "/api/ideogram46/unload"): handle_unload,
            ("POST", "/api/ideogram46/upload"): handle_upload,
            ("POST", "/api/ideogram46/magic-prompt"): handle_magic_prompt,
            ("POST", "/api/ideogram46/generate"): handle_generate,
            ("POST", "/api/ideogram46/cancel"): handle_cancel,
        }
    )

"""Authenticated JSON routes for CanvasHub-managed Google Colab GPU runtimes."""
from __future__ import annotations

import logging
from urllib.parse import parse_qs, urlparse

import requests

from .base import ProtectedRouter


_LOG = logging.getLogger(__name__)


def create_router(manager):
    def handle(handler, action):
        try:
            if action == "status":
                qs = parse_qs(urlparse(handler.path).query)
                refresh = str((qs.get("refresh") or [""])[0]).strip().lower() in {"1", "true", "yes"}
                handler.send_json(manager.status(refresh_live=refresh))
                return
            if action == "oauth_start":
                handler.send_json(manager.start_oauth())
                return
            if action == "oauth_finish":
                body = handler.read_json_body(max_bytes=16 * 1024) or {}
                session_id = str(body.get("session_id") or "")
                code = str(body.get("code") or body.get("callback") or "")
                handler.send_json(manager.finish_oauth(session_id, code))
                return
            if action == "accounts_switch":
                body = handler.read_json_body(max_bytes=8 * 1024) or {}
                email = str(body.get("email") or "")
                handler.send_json(manager.switch_account(email))
                return
            if action == "accounts_delete":
                body = handler.read_json_body(max_bytes=8 * 1024) or {}
                email = str(body.get("email") or "")
                handler.send_json(manager.delete_account(email))
                return
            if action == "accounts_import_local":
                handler.send_json(manager.import_local_accounts())
                return
            if action == "wake":
                body = handler.read_json_body(max_bytes=16 * 1024) or {}
                retry_raw = body.get("retry_interval", 60.0)
                try:
                    retry_interval = max(5.0, min(600.0, float(retry_raw if retry_raw is not None else 60.0)))
                except (TypeError, ValueError):
                    retry_interval = 60.0
                idle_raw = body.get("idle_timeout_minutes")
                idle_val = None
                if idle_raw not in (None, ""):
                    try:
                        idle_val = max(0, min(720, int(idle_raw)))
                    except (TypeError, ValueError) as exc:
                        raise ValueError("闲置自动释放分钟数无效") from exc
                race_raw = body.get("race_accounts")
                persistent_raw = body.get("persistent")
                result = manager.start_wake(
                    gpu=str(body.get("gpu") or ""),
                    account=str(body.get("account") or ""),
                    race_accounts=None if race_raw is None else bool(race_raw),
                    persistent=None if persistent_raw is None else bool(persistent_raw),
                    retry_interval=retry_interval,
                    idle_timeout_minutes=idle_val,
                )
                handler.send_json(result, 202)
                return
            if action == "wake_cancel":
                handler.send_json(manager.cancel_wake())
                return
            if action == "recover":
                body = handler.read_json_body(max_bytes=8 * 1024) or {}
                handler.send_json(manager.recover_tunnel(account=str(body.get("account") or "")))
                return
            if action == "stop":
                body = handler.read_json_body(max_bytes=8 * 1024) or {}
                scope = str(body.get("scope") or "current").strip().lower()
                if scope not in {"current", "all"}:
                    scope = "current"
                handler.send_json(manager.stop_runtime(scope=scope, account=str(body.get("account") or "")))
                return
            raise ValueError("未知 Colab 操作")
        except (ValueError, TypeError) as exc:
            handler.send_json({"ok": False, "error": str(exc)}, 400)
        except RuntimeError as exc:
            handler.send_json({"ok": False, "error": str(exc)}, 503)
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception as exc:
            _LOG.exception("Colab runtime route error [action=%s]", action)
            if isinstance(exc, requests.exceptions.RequestException):
                handler.send_json(
                    {"ok": False, "error": f"连接 Google Colab 失败（{exc.__class__.__name__}），请检查网络或代理后重试"},
                    502,
                )
            else:
                handler.send_json(
                    {"ok": False, "error": f"Colab 算力服务异常（{exc.__class__.__name__}），请稍后重试并查看服务端日志"},
                    502,
                )

    return ProtectedRouter({
        ("GET", "/api/colab/status"): lambda h: handle(h, "status"),
        ("POST", "/api/colab/oauth/start"): lambda h: handle(h, "oauth_start"),
        ("POST", "/api/colab/oauth/finish"): lambda h: handle(h, "oauth_finish"),
        ("POST", "/api/colab/accounts/switch"): lambda h: handle(h, "accounts_switch"),
        ("POST", "/api/colab/accounts/delete"): lambda h: handle(h, "accounts_delete"),
        ("POST", "/api/colab/accounts/import-local"): lambda h: handle(h, "accounts_import_local"),
        ("POST", "/api/colab/runtime/wake"): lambda h: handle(h, "wake"),
        ("POST", "/api/colab/runtime/wake/cancel"): lambda h: handle(h, "wake_cancel"),
        ("POST", "/api/colab/runtime/recover"): lambda h: handle(h, "recover"),
        ("POST", "/api/colab/runtime/stop"): lambda h: handle(h, "stop"),
    })

"""Lazy optional wrapper around the official ``google-colab-cli`` Python SDK.

This module never imports or mutates ``colab_cli.common.state`` so concurrent
account probes, multi-account wake races, and external CLI sessions never
interfere with one another.
"""
from __future__ import annotations

import contextlib
from dataclasses import dataclass
import importlib.metadata
import importlib.resources
import importlib.util
import json
import os
from pathlib import Path
import sys
import threading
from typing import Any
from urllib.parse import unquote, urlparse

import requests


_INSTALL_HINT = "请在项目根 .venv 执行: .venv/bin/python -m pip install -r backend/colab_runtime/requirements.txt"
_REQUIRED_MODULES = (
    "colab_cli",
    "google.auth",
    "google_auth_oauthlib",
    "jupyter_kernel_client",
)

_ASSIGN_ENV_LOCK = threading.Lock()
_ASSIGN_ENV_DEPTH = 0
_ASSIGN_ENV_PREV: str | None = None

_PROXY_ENV_LOCK = threading.Lock()
_PROXY_ENV_COND = threading.Condition(_PROXY_ENV_LOCK)
_PROXY_ENV_DEPTH = 0
_PROXY_ENV_ACTIVE: tuple[str, str] | None = None
_PROXY_ENV_PREV: dict[str, str | None] = {}

_RELAX_SCOPE_LOCK = threading.Lock()
_RELAX_SCOPE_DEPTH = 0
_RELAX_SCOPE_PREV: str | None = None


def sdk_availability() -> dict[str, Any]:
    """Inspect whether ``google-colab-cli`` and Google OAuth libs are importable."""
    missing: list[str] = []
    for mod in _REQUIRED_MODULES:
        try:
            if importlib.util.find_spec(mod) is None:
                missing.append(mod)
        except Exception:
            missing.append(mod)
    version = ""
    if "colab_cli" not in missing:
        try:
            version = str(importlib.metadata.version("google-colab-cli") or "")
        except Exception:
            version = ""
    return {
        "available": len(missing) == 0,
        "version": version,
        "python_executable": sys.executable,
        "missing": missing,
        "install_hint": _INSTALL_HINT,
    }


@dataclass(frozen=True)
class ColabSdkSymbols:
    PUBLIC_SCOPES: list[str]
    REMOTE_REDIRECT_URI: str
    Accelerator: Any
    Client: Any
    Prod: Any
    Variant: Any
    Shape: Any
    ColabRequestError: Any
    TooManyAssignmentsError: Any
    resolve_assign_shape: Any
    get_status_code: Any
    ContentsClient: Any
    ColabRuntime: Any
    SessionState: Any
    Credentials: Any
    GoogleAuthRequest: Any
    AuthorizedSession: Any
    InstalledAppFlow: Any


def require_sdk() -> ColabSdkSymbols:
    """Import and return stateless classes from ``google-colab-cli``."""
    info = sdk_availability()
    if not info["available"]:
        missing_txt = ", ".join(info["missing"]) or "google-colab-cli"
        raise RuntimeError(f"缺少 Google Colab SDK 依赖（{missing_txt}）。{_INSTALL_HINT}")

    from colab_cli.auth import PUBLIC_SCOPES, REMOTE_REDIRECT_URI
    from colab_cli.client import (
        Accelerator,
        Client,
        ColabRequestError,
        Prod,
        Shape,
        TooManyAssignmentsError,
        Variant,
        resolve_assign_shape,
    )
    from colab_cli.contents import ContentsClient
    from colab_cli.runtime import ColabRuntime
    from colab_cli.state import SessionState
    from colab_cli.utils import get_status_code
    from google.auth.transport.requests import AuthorizedSession, Request as GoogleAuthRequest
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow

    return ColabSdkSymbols(
        PUBLIC_SCOPES=list(PUBLIC_SCOPES),
        REMOTE_REDIRECT_URI=str(REMOTE_REDIRECT_URI),
        Accelerator=Accelerator,
        Client=Client,
        Prod=Prod,
        Variant=Variant,
        Shape=Shape,
        ColabRequestError=ColabRequestError,
        TooManyAssignmentsError=TooManyAssignmentsError,
        resolve_assign_shape=resolve_assign_shape,
        get_status_code=get_status_code,
        ContentsClient=ContentsClient,
        ColabRuntime=ColabRuntime,
        SessionState=SessionState,
        Credentials=Credentials,
        GoogleAuthRequest=GoogleAuthRequest,
        AuthorizedSession=AuthorizedSession,
        InstalledAppFlow=InstalledAppFlow,
    )


def load_oauth_client_config(custom_path: str = "") -> dict[str, Any]:
    """Load OAuth client config from an optional override path or ``colab_cli`` package."""
    require_sdk()
    candidate = str(custom_path or "").strip()
    if candidate:
        path = Path(candidate).expanduser()
        if not path.is_file():
            raise ValueError(f"指定的 Google OAuth 配置文件不存在: {path}")
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("Google OAuth 配置文件格式无效")
        return data
    resource = importlib.resources.files("colab_cli").joinpath("oauth_config.json")
    return json.loads(resource.read_text(encoding="utf-8"))


def build_authorized_session(
    creds: Any,
    *,
    proxies: dict[str, str] | None = None,
    default_timeout: float = 75.0,
) -> Any:
    """Create a thread-local Google AuthorizedSession with optional proxy and default timeout."""
    sdk = require_sdk()
    session = sdk.AuthorizedSession(creds)
    if proxies:
        session.proxies.update(dict(proxies))

    orig_request = session.request

    def _request_with_timeout(method: str, url: str, **kwargs: Any) -> Any:
        kwargs.setdefault("timeout", default_timeout)
        return orig_request(method, url, **kwargs)

    session.request = _request_with_timeout  # type: ignore[method-assign]
    return session


def build_colab_client(
    creds: Any,
    *,
    proxies: dict[str, str] | None = None,
    timeout: float = 75.0,
) -> Any:
    """Instantiate a stateless ``colab_cli.client.Client`` for one account."""
    sdk = require_sdk()
    session = build_authorized_session(creds, proxies=proxies, default_timeout=timeout)
    return sdk.Client(sdk.Prod(), session)


def build_contents_client(
    session_state: Any,
    *,
    proxies: dict[str, str] | None = None,
    timeout: float = 60.0,
) -> Any:
    """Create a ``ContentsClient`` subclass that honors explicit proxies and timeout."""
    sdk = require_sdk()
    proxy_map = dict(proxies) if proxies else None
    req_timeout = float(timeout or 60.0)

    class _ProxiedContentsClient(sdk.ContentsClient):  # type: ignore[valid-type, misc]
        def _request(self, method: str, path: str, params: dict | None = None, json_data: dict | None = None):
            from urllib.parse import quote

            quoted_path = quote(path.strip("/"), safe="/")
            url = f"{self.base_url}/api/contents/{quoted_path}"
            req_params = {"authuser": "0", "colab-runtime-proxy-token": self.token}
            if params:
                req_params.update(params)
            response = requests.request(
                method,
                url,
                params=req_params,
                json=json_data,
                proxies=proxy_map,
                timeout=req_timeout,
            )
            if sdk.get_status_code(response) == 404:
                raise FileNotFoundError(f"File or directory not found: {path}")
            response.raise_for_status()
            if method == "DELETE":
                return None
            return response.json()

    return _ProxiedContentsClient(session_state)


@contextlib.contextmanager
def single_shot_assign_mode():
    """Disable ``colab_cli``'s hidden 70s internal retry loop in a ref-counted guard."""
    global _ASSIGN_ENV_DEPTH, _ASSIGN_ENV_PREV
    with _ASSIGN_ENV_LOCK:
        if _ASSIGN_ENV_DEPTH == 0:
            _ASSIGN_ENV_PREV = os.environ.get("COLAB_CLI_ASSIGN_RETRIES")
            os.environ["COLAB_CLI_ASSIGN_RETRIES"] = "0"
        _ASSIGN_ENV_DEPTH += 1
    try:
        yield
    finally:
        with _ASSIGN_ENV_LOCK:
            _ASSIGN_ENV_DEPTH = max(0, _ASSIGN_ENV_DEPTH - 1)
            if _ASSIGN_ENV_DEPTH == 0:
                if _ASSIGN_ENV_PREV is None:
                    os.environ.pop("COLAB_CLI_ASSIGN_RETRIES", None)
                else:
                    os.environ["COLAB_CLI_ASSIGN_RETRIES"] = _ASSIGN_ENV_PREV
                _ASSIGN_ENV_PREV = None


@contextlib.contextmanager
def relax_oauth_token_scope():
    """Allow Google OAuth responses whose granted scope order/subset differs cleanly."""
    global _RELAX_SCOPE_DEPTH, _RELAX_SCOPE_PREV
    with _RELAX_SCOPE_LOCK:
        if _RELAX_SCOPE_DEPTH == 0:
            _RELAX_SCOPE_PREV = os.environ.get("OAUTHLIB_RELAX_TOKEN_SCOPE")
            os.environ["OAUTHLIB_RELAX_TOKEN_SCOPE"] = "1"
        _RELAX_SCOPE_DEPTH += 1
    try:
        yield
    finally:
        with _RELAX_SCOPE_LOCK:
            _RELAX_SCOPE_DEPTH = max(0, _RELAX_SCOPE_DEPTH - 1)
            if _RELAX_SCOPE_DEPTH == 0:
                if _RELAX_SCOPE_PREV is None:
                    os.environ.pop("OAUTHLIB_RELAX_TOKEN_SCOPE", None)
                else:
                    os.environ["OAUTHLIB_RELAX_TOKEN_SCOPE"] = _RELAX_SCOPE_PREV
                _RELAX_SCOPE_PREV = None


@contextlib.contextmanager
def scoped_proxy_env(proxies: dict[str, str] | None = None):
    """Temporarily export explicit proxy URLs to env for ``jupyter_kernel_client``."""
    global _PROXY_ENV_DEPTH, _PROXY_ENV_ACTIVE, _PROXY_ENV_PREV
    http_url = str((proxies or {}).get("http") or "").strip()
    https_url = str((proxies or {}).get("https") or http_url).strip()
    if not http_url and not https_url:
        yield
        return
    target = (http_url, https_url)
    keys = ("http_proxy", "HTTP_PROXY", "https_proxy", "HTTPS_PROXY")
    with _PROXY_ENV_COND:
        while _PROXY_ENV_DEPTH > 0 and _PROXY_ENV_ACTIVE != target:
            _PROXY_ENV_COND.wait()
        if _PROXY_ENV_DEPTH == 0:
            _PROXY_ENV_PREV = {k: os.environ.get(k) for k in keys}
            _PROXY_ENV_ACTIVE = target
            if http_url:
                os.environ["http_proxy"] = http_url
                os.environ["HTTP_PROXY"] = http_url
            if https_url:
                os.environ["https_proxy"] = https_url
                os.environ["HTTPS_PROXY"] = https_url
        _PROXY_ENV_DEPTH += 1
    try:
        yield
    finally:
        with _PROXY_ENV_COND:
            _PROXY_ENV_DEPTH = max(0, _PROXY_ENV_DEPTH - 1)
            if _PROXY_ENV_DEPTH == 0:
                for k in keys:
                    prev = _PROXY_ENV_PREV.get(k)
                    if prev is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = prev
                _PROXY_ENV_PREV = {}
                _PROXY_ENV_ACTIVE = None
                _PROXY_ENV_COND.notify_all()


def parse_ws_proxy_kwargs(proxies: dict[str, str] | None = None) -> dict[str, Any]:
    """Convert an HTTP(S)/SOCKS proxy mapping into ``websocket.create_connection`` kwargs."""
    proxy_url = ""
    if proxies:
        proxy_url = str(proxies.get("https") or proxies.get("http") or "").strip()
    elif proxies is None:
        env_url = (
            os.environ.get("HTTPS_PROXY")
            or os.environ.get("https_proxy")
            or os.environ.get("HTTP_PROXY")
            or os.environ.get("http_proxy")
            or ""
        ).strip()
        if env_url:
            return {}
        try:
            import urllib.request

            sys_proxies = urllib.request.getproxies() or {}
            proxy_url = str(sys_proxies.get("https") or sys_proxies.get("http") or "").strip()
        except Exception:
            proxy_url = ""

    if not proxy_url:
        return {}
    if "://" not in proxy_url:
        proxy_url = f"http://{proxy_url}"
    parsed = urlparse(proxy_url)
    host = parsed.hostname
    if not host:
        return {}
    port = parsed.port
    if not port:
        port = 1080 if str(parsed.scheme or "").lower().startswith("socks") else (443 if parsed.scheme == "https" else 80)

    scheme = str(parsed.scheme or "http").lower()
    if scheme in {"http", "https"}:
        proxy_type = "http"
    elif scheme in {"socks4", "socks4a", "socks5", "socks5h"}:
        proxy_type = scheme
    else:
        proxy_type = "http"

    kwargs: dict[str, Any] = {
        "http_proxy_host": host,
        "http_proxy_port": int(port),
        "proxy_type": proxy_type,
    }
    if parsed.username is not None:
        kwargs["http_proxy_auth"] = (
            unquote(parsed.username or ""),
            unquote(parsed.password or ""),
        )
    return kwargs

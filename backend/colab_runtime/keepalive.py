"""In-process WebSocket keepalive worker and anti-CU-burn idle watchdog."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import threading
import time
from typing import Any, Callable
import urllib.parse
import uuid

import requests
import websocket
from websocket import ABNF

from .sdk import build_colab_client, parse_ws_proxy_kwargs


class _ProxyAuthExpiredError(RuntimeError):
    """Runtime Proxy token expired or rejected (401/403)."""


def session_token_ttl_seconds(session_state: Any) -> float:
    exp = getattr(session_state, "token_expires_at", None)
    if exp is None:
        return 3600.0
    try:
        if isinstance(exp, (int, float)):
            return float(exp) - time.time()
        if hasattr(exp, "timestamp"):
            return float(exp.timestamp()) - time.time()
        if isinstance(exp, str) and exp.strip():
            dt = datetime.fromisoformat(exp.strip().replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.timestamp() - time.time()
    except Exception:
        pass
    return 3600.0


def _resolve_or_start_kernel(
    session_state: Any,
    *,
    proxies: dict[str, str] | None = None,
    timeout_s: float = 12.0,
) -> str:
    base_url = str(getattr(session_state, "url", "") or "").rstrip("/")
    token = str(getattr(session_state, "token", "") or "")
    if not base_url or not token:
        raise RuntimeError("Missing Colab runtime proxy URL or token")

    headers = {
        "Accept": "application/json",
        "Content-Type": "application/json",
        "X-Colab-Client-Agent": "vscode",
        "X-Colab-Runtime-Proxy-Token": token,
        "Authorization": f"Bearer {token}",
    }
    params = {"authuser": "0", "colab-runtime-proxy-token": token}
    resp = requests.get(
        f"{base_url}/api/kernels",
        headers=headers,
        params=params,
        proxies=proxies or None,
        timeout=timeout_s,
    )
    if resp.status_code in (401, 403):
        raise _ProxyAuthExpiredError(f"Runtime proxy HTTP {resp.status_code}")
    if resp.status_code != 200:
        raise RuntimeError(f"GET /api/kernels returned HTTP {resp.status_code}")

    kernels = resp.json() if resp.text else []
    known_ids = [str(k.get("id")) for k in kernels if isinstance(k, dict) and k.get("id")] if isinstance(kernels, list) else []
    saved_kid = getattr(session_state, "kernel_id", None)
    active_kid = saved_kid if (saved_kid and saved_kid in known_ids) else (known_ids[0] if known_ids else None)

    if not active_kid:
        created = requests.post(
            f"{base_url}/api/kernels",
            headers=headers,
            params=params,
            json={"name": "python3"},
            proxies=proxies or None,
            timeout=timeout_s,
        )
        if created.status_code in (401, 403):
            raise _ProxyAuthExpiredError(f"POST /api/kernels HTTP {created.status_code}")
        if created.status_code not in (200, 201):
            raise RuntimeError(f"POST /api/kernels returned HTTP {created.status_code}")
        pdata = created.json() if created.text else {}
        active_kid = str(pdata.get("id") or "")

    if not active_kid:
        raise RuntimeError("Unable to resolve remote Jupyter kernel_id")
    session_state.kernel_id = active_kid
    if not getattr(session_state, "session_id", None):
        session_state.session_id = uuid.uuid4().hex
    return active_kid


def _open_proxy_ws(
    session_state: Any,
    kernel_id: str,
    *,
    proxies: dict[str, str] | None = None,
    timeout_s: float = 15.0,
) -> websocket.WebSocket:
    base_url = str(getattr(session_state, "url", "") or "").rstrip("/")
    if base_url.startswith("https://"):
        ws_base = "wss://" + base_url[len("https://"):]
    elif base_url.startswith("http://"):
        ws_base = "ws://" + base_url[len("http://"):]
    else:
        ws_base = "wss://" + base_url

    sid = getattr(session_state, "session_id", None) or uuid.uuid4().hex
    token = str(getattr(session_state, "token", "") or "")
    qs = urllib.parse.urlencode({
        "session_id": sid,
        "token": token,
        "colab-runtime-proxy-token": token,
        "authuser": "0",
    })
    ws_url = f"{ws_base}/api/kernels/{kernel_id}/channels?{qs}"
    headers = [
        f"X-Colab-Runtime-Proxy-Token: {token}",
        f"Authorization: Bearer {token}",
        "X-Colab-Client-Agent: vscode",
        "User-Agent: CanvasHub-ColabRuntime/1.0",
    ]
    ws_kwargs: dict[str, Any] = {
        "timeout": timeout_s,
        "origin": base_url,
        "header": headers,
        "enable_multithread": True,
    }
    ws_kwargs.update(parse_ws_proxy_kwargs(proxies))
    return websocket.create_connection(ws_url, **ws_kwargs)


def _drain_ws_frames(ws: websocket.WebSocket, *, wait_s: float = 1.0, stop_on_msg_id: str = "") -> bool:
    deadline = time.time() + max(0.05, wait_s)
    while True:
        rem = deadline - time.time()
        if rem <= 0:
            return True
        try:
            ws.settimeout(min(rem, 1.0))
            opcode, frame = ws.recv_data(control_frame=True)
            if opcode == ABNF.OPCODE_CLOSE:
                return False
            if stop_on_msg_id and opcode == ABNF.OPCODE_TEXT and frame:
                raw_txt = frame.decode("utf-8", errors="replace") if isinstance(frame, (bytes, bytearray)) else str(frame)
                if stop_on_msg_id in raw_txt and '"execute_reply"' in raw_txt:
                    return True
        except websocket.WebSocketTimeoutException:
            return True
        except Exception:
            return False


def _send_ws_heartbeat(ws: websocket.WebSocket, session_id: str) -> bool:
    msg_id = uuid.uuid4().hex
    msg = {
        "channel": "shell",
        "header": {
            "msg_id": msg_id,
            "username": "canvashub",
            "session": session_id,
            "date": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "msg_type": "execute_request",
            "version": "5.3",
        },
        "parent_header": {},
        "metadata": {},
        "content": {
            "code": "import pathlib; pathlib.Path('/tmp/.canvashub_proxy_hb').touch(); _canvashub_hb = 1",
            "silent": False,
            "store_history": False,
            "user_expressions": {},
            "allow_stdin": False,
            "stop_on_error": False,
        },
    }
    try:
        ws.settimeout(10.0)
        ws.ping("canvashub")
        ws.send(json.dumps(msg))
        return _drain_ws_frames(ws, wait_s=2.0, stop_on_msg_id=msg_id)
    except Exception:
        return False


def _touch_tunnel_keepalive(client: Any, endpoint: str) -> bool:
    if not endpoint:
        return False
    try:
        keepalive_url = f"{client.colab_domain.rstrip('/')}/tun/m/{endpoint}/keep-alive/"
        client._issue_request(keepalive_url, method="GET", headers={"X-Colab-Tunnel": "Google"})
        return True
    except Exception:
        return False


class ColabKeepaliveWorker:
    """Keep a persistent proxy WebSocket + tunnel keepalive while enforcing idle auto-stop."""

    def __init__(
        self,
        *,
        email: str,
        session_state: Any,
        load_credentials: Callable[[str], tuple[str, Any]],
        get_proxies: Callable[[], dict[str, str] | None],
        get_idle_timeout_minutes: Callable[[], int],
        get_last_activity: Callable[[], float],
        is_busy: Callable[[], bool],
        on_telemetry: Callable[[dict[str, Any]], None] | None = None,
        on_idle_timeout: Callable[[], None] | None = None,
        on_remote_gone: Callable[[], None] | None = None,
        heartbeat_interval: float = 25.0,
        usage_interval: float = 45.0,
        poll_sleep: float = 1.0,
    ):
        self.email = str(email or "").strip()
        self.session_state = session_state
        self.load_credentials = load_credentials
        self.get_proxies = get_proxies
        self.get_idle_timeout_minutes = get_idle_timeout_minutes
        self.get_last_activity = get_last_activity
        self.is_busy = is_busy
        self.on_telemetry = on_telemetry
        self.on_idle_timeout = on_idle_timeout
        self.on_remote_gone = on_remote_gone
        self.heartbeat_interval = max(5.0, float(heartbeat_interval))
        self.usage_interval = max(5.0, float(usage_interval))
        self.poll_sleep = max(0.05, float(poll_sleep))

        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._ws_connected = False
        self._last_error = ""
        self._lock = threading.Lock()

    @property
    def ws_connected(self) -> bool:
        return self._ws_connected

    @property
    def last_error(self) -> str:
        return self._last_error

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive() and not self._stop_event.is_set()

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._thread = threading.Thread(
                target=self._run_loop,
                name=f"colab-keepalive-{self.email[:12] or 'vm'}",
                daemon=True,
            )
            self._thread.start()

    def stop(self, timeout: float = 2.0) -> None:
        self._stop_event.set()
        t = self._thread
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=timeout)

    def _refresh_proxy_session(self, proxies: dict[str, str] | None) -> tuple[Any, bool]:
        _, creds = self.load_credentials(self.email)
        client = build_colab_client(creds, proxies=proxies)
        assignments = client.list_assignments()
        target_ep = str(getattr(self.session_state, "endpoint", "") or "")
        matched = next((a for a in assignments if a.endpoint == target_ep), None)
        if matched is None:
            return client, False
        self.session_state.token = matched.runtime_proxy_info.token
        self.session_state.url = matched.runtime_proxy_info.url
        self.session_state.token_expires_at = matched.runtime_proxy_info.expires_at()
        return client, True

    def _run_loop(self) -> None:
        ws: websocket.WebSocket | None = None
        last_sync = 0.0
        last_hb = 0.0
        last_usage = 0.0
        force_resync = True
        client: Any = None

        def _close_ws() -> None:
            nonlocal ws
            if ws is not None:
                try:
                    ws.close(timeout=1)
                except Exception:
                    pass
                ws = None
            self._ws_connected = False

        try:
            while not self._stop_event.is_set():
                idle_minutes = max(0, int(self.get_idle_timeout_minutes() or 0))
                if idle_minutes > 0 and not self.is_busy():
                    elapsed = time.monotonic() - float(self.get_last_activity() or 0.0)
                    if elapsed >= idle_minutes * 60.0:
                        self._last_error = f"闲置超过 {idle_minutes} 分钟，触发自动休眠释放"
                        _close_ws()
                        if self.on_idle_timeout is not None:
                            self.on_idle_timeout()
                        return

                proxies = self.get_proxies()
                now = time.monotonic()
                ttl = session_token_ttl_seconds(self.session_state)
                if force_resync or client is None or (now - last_sync) >= 480.0 or ttl < 600.0:
                    try:
                        client, still_present = self._refresh_proxy_session(proxies)
                        last_sync = time.monotonic()
                        force_resync = False
                        if not still_present:
                            _close_ws()
                            if self.on_remote_gone is not None:
                                self.on_remote_gone()
                            return
                    except Exception as exc:
                        self._last_error = str(exc)[:300]

                if self._stop_event.is_set():
                    break

                need_hb = (time.monotonic() - last_hb) >= self.heartbeat_interval
                if ws is None or not getattr(ws, "connected", False):
                    _close_ws()
                    try:
                        kid = _resolve_or_start_kernel(self.session_state, proxies=proxies)
                        ws = _open_proxy_ws(self.session_state, kid, proxies=proxies)
                        if _send_ws_heartbeat(ws, self.session_state.session_id or uuid.uuid4().hex):
                            self._ws_connected = True
                            self._last_error = ""
                            last_hb = time.monotonic()
                        else:
                            _close_ws()
                            force_resync = True
                    except _ProxyAuthExpiredError as exc:
                        self._last_error = str(exc)[:300]
                        force_resync = True
                        _close_ws()
                    except Exception as exc:
                        self._last_error = str(exc)[:300]
                        force_resync = True
                        _close_ws()
                elif need_hb:
                    if _send_ws_heartbeat(ws, self.session_state.session_id or uuid.uuid4().hex):
                        self._ws_connected = True
                        self._last_error = ""
                        last_hb = time.monotonic()
                    else:
                        self._last_error = "ws heartbeat lost"
                        _close_ws()
                        force_resync = True
                else:
                    if _drain_ws_frames(ws, wait_s=min(1.0, self.poll_sleep)):
                        self._ws_connected = True
                    else:
                        self._last_error = "ws closed by peer"
                        _close_ws()
                        force_resync = True

                now2 = time.monotonic()
                if client is not None and (last_usage == 0.0 or (now2 - last_usage) >= self.usage_interval):
                    _touch_tunnel_keepalive(client, str(getattr(self.session_state, "endpoint", "") or ""))
                    try:
                        info = client.get_consumption_user_info()
                        last_usage = now2
                        if self.on_telemetry is not None:
                            self.on_telemetry({
                                "email": self.email,
                                "paid_balance": round(float(info.paid_compute_units_balance), 2),
                                "burn_rate_hourly": round(float(info.consumption_rate_hourly), 2),
                                "active_assignments": int(info.assignments_count),
                                "ws_connected": self._ws_connected,
                            })
                    except Exception as exc:
                        last_usage = now2
                        self._last_error = str(exc)[:300]

                self._stop_event.wait(self.poll_sleep if self._ws_connected else min(3.0, max(self.poll_sleep, 1.0)))
        finally:
            _close_ws()

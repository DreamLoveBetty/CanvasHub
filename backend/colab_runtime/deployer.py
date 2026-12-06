"""Server asset caching, remote bootstrap, and lossless tunnel recovery for Colab VMs."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import tempfile
import threading
import time
from typing import Any, Callable
import uuid

import requests

from .sdk import build_contents_client, require_sdk, scoped_proxy_env


ASSETS_LOCK_PATH = Path(__file__).resolve().with_name("assets.lock.json")
H3_IMAGE_ADDON_PATH = Path(__file__).resolve().with_name("h3_image_comfy_addon.py")
_TUNNEL_HOST_PATTERN = r"https://[a-zA-Z0-9-]+\.(?:gradio\.live|trycloudflare\.com)"
_GRADIO_URL_RE = re.compile(rf"^EasyColab URL:\s*({_TUNNEL_HOST_PATTERN})\s*$", re.MULTILINE)
_WAKE_URL_RE = re.compile(rf"^WAKE_URL:({_TUNNEL_HOST_PATTERN})\s*$", re.MULTILINE)
_RECOVER_URL_RE = re.compile(rf"^RECOVER_URL:({_TUNNEL_HOST_PATTERN})\s*$", re.MULTILINE)
_WAKE_ERR_JSON_PREFIX = "WAKE_ERROR_JSON:"
_PROTOCOL_PREFIXES = ("WAKE_URL:", "WAKE_ERROR:", "WAKE_ERROR_JSON:", "RECOVER_URL:", "PROBE_MISS:")


def load_assets_lock() -> dict[str, Any]:
    return json.loads(ASSETS_LOCK_PATH.read_text(encoding="utf-8"))


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while True:
            chunk = stream.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _current_h3_addon_sha16() -> str:
    if H3_IMAGE_ADDON_PATH.is_file():
        return hashlib.sha256(H3_IMAGE_ADDON_PATH.read_bytes()).hexdigest()[:16]
    return ""


def generate_management_password() -> str:
    """Return a URL-safe management password accepted by runtime_auth.py (24..256 chars)."""
    return secrets.token_urlsafe(32)


def _download_verified_file(
    url: str,
    target: Path,
    expected_sha256: str,
    *,
    proxies: dict[str, str] | None = None,
) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{os.getpid()}.{threading.get_ident()}.part")
    digest = hashlib.sha256()
    try:
        with requests.get(url, stream=True, proxies=proxies or None, timeout=(15, 120)) as resp:
            resp.raise_for_status()
            with tmp.open("wb") as out:
                for chunk in resp.iter_content(chunk_size=256 * 1024):
                    if not chunk:
                        continue
                    out.write(chunk)
                    digest.update(chunk)
        actual = digest.hexdigest()
        if expected_sha256 and actual.lower() != expected_sha256.lower():
            raise RuntimeError(
                f"云端服务端文件校验失败 ({target.name}): 期望 {expected_sha256[:12]}，实际 {actual[:12]}"
            )
        os.replace(tmp, target)
    except Exception:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
        raise


def ensure_server_assets(
    cache_dir: Path | str,
    *,
    custom_dir: str = "",
    proxies: dict[str, str] | None = None,
    on_log: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Ensure pinned ``app.py`` and ``runtime_auth.py`` are present locally and verified."""
    custom = str(custom_dir or "").strip()
    if custom:
        cdir = Path(custom).expanduser()
        app_py = cdir / "app.py"
        runtime_auth = cdir / "runtime_auth.py"
        if not app_py.is_file() or not runtime_auth.is_file():
            raise ValueError(f"指定的云端服务端目录缺少 app.py 或 runtime_auth.py: {cdir}")
        return {
            "app_py": app_py,
            "runtime_auth_py": runtime_auth,
            "source": "custom_dir",
            "revision": "local",
        }

    lock_data = load_assets_lock()
    src = lock_data.get("source") or {}
    revision = str(src.get("revision") or "")
    raw_base = str(src.get("raw_base_url") or "").rstrip("/")
    files = src.get("files") or {}
    root = Path(cache_dir)
    root.mkdir(parents=True, exist_ok=True)

    resolved: dict[str, Path] = {}
    for filename, meta in files.items():
        expected_sha = str((meta or {}).get("sha256") or "").strip()
        target = root / filename
        needs_download = True
        if target.is_file():
            try:
                if not expected_sha or sha256_file(target).lower() == expected_sha.lower():
                    needs_download = False
            except OSError:
                needs_download = True
        if needs_download:
            if on_log:
                on_log(f"正在缓存固定版本云端服务端文件 {filename} ({revision[:8]})...")
            _download_verified_file(f"{raw_base}/{filename}", target, expected_sha, proxies=proxies)
        resolved[filename] = target

    meta_path = root / "installed.json"
    meta_path.write_text(
        json.dumps(
            {
                "repo": src.get("repo"),
                "revision": revision,
                "updated_at": round(time.time(), 3),
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    return {
        "app_py": resolved["app.py"],
        "runtime_auth_py": resolved["runtime_auth.py"],
        "source": "pinned_cache",
        "revision": revision,
    }


def wait_for_runtime_ready(
    proxy_url: str,
    proxy_token: str,
    *,
    timeout_s: float = 45.0,
    proxies: dict[str, str] | None = None,
    cancel_event: threading.Event | None = None,
) -> bool:
    """Poll Colab runtime proxy ``/api/kernels`` until TLS + Jupyter HTTP are ready."""
    base_url = str(proxy_url or "").strip().rstrip("/")
    token = str(proxy_token or "").strip()
    if not base_url or not token:
        return False
    headers = {
        "Accept": "application/json",
        "X-Colab-Client-Agent": "colab-cli",
        "X-Colab-Runtime-Proxy-Token": token,
        "Authorization": f"Bearer {token}",
    }
    params = {"authuser": "0", "colab-runtime-proxy-token": token}
    deadline = time.monotonic() + max(2.0, float(timeout_s))
    while time.monotonic() < deadline:
        if cancel_event is not None and cancel_event.is_set():
            return False
        try:
            resp = requests.get(
                f"{base_url}/api/kernels",
                headers=headers,
                params=params,
                proxies=proxies or None,
                timeout=8,
            )
            if resp.status_code == 200:
                return True
        except Exception:
            pass
        if cancel_event is not None:
            if cancel_event.wait(2.0):
                return False
        else:
            time.sleep(2.0)
    return False


def _abort_runtime(rt: Any) -> None:
    """Force-unblock ``KernelWebSocketClient.execute_interactive`` and tear down channels."""
    try:
        kc = getattr(rt, "_kernel_client", None)
        mgr = getattr(kc, "_manager", None)
        ws_client = getattr(mgr, "client", None)
        if ws_client is not None:
            ready = getattr(ws_client, "connection_ready", None)
            if ready is not None and hasattr(ready, "clear"):
                ready.clear()
            msg_ev = getattr(ws_client, "_message_received", None)
            if msg_ev is not None and hasattr(msg_ev, "set"):
                msg_ev.set()
    except Exception:
        pass
    try:
        rt.stop(shutdown_kernel=False)
    except Exception:
        pass


def _execute_on_runtime(
    session_state: Any,
    code: str,
    *,
    timeout: float = 300.0,
    proxies: dict[str, str] | None = None,
    cancel_event: threading.Event | None = None,
    on_output: Callable[[str], None] | None = None,
    on_kernel_started: Callable[[str], None] | None = None,
    on_session_started: Callable[[str], None] | None = None,
    prepare_retry: Callable[[], str] | None = None,
) -> list[dict[str, Any]]:
    sdk = require_sdk()
    wall_timeout = max(0.2, float(timeout))
    # Upstream jupyter_kernel_client enters a 100%-CPU infinite loop if internal
    # timeout shrinks to 0; keep a generous internal budget and enforce hard
    # wall-clock / cancel deadlines via our watchdog thread + _abort_runtime().
    internal_timeout = max(wall_timeout + 120.0, 600.0)

    def _run_once(use_saved: bool, exec_code: str) -> list[dict[str, Any]]:
        if cancel_event is not None and cancel_event.is_set():
            raise RuntimeError("已取消唤醒")

        line_buf = [""]

        def _emit_line(raw_line: str) -> None:
            cleaned = raw_line.strip()
            if cleaned and not cleaned.startswith(_PROTOCOL_PREFIXES) and on_output is not None:
                on_output(cleaned)

        def _hook(out: dict[str, Any]) -> None:
            txt = str((out or {}).get("text") or "")
            if not txt:
                return
            combined = line_buf[0] + txt
            parts = combined.splitlines(keepends=True)
            line_buf[0] = ""
            for part in parts:
                if part.endswith(("\n", "\r")):
                    _emit_line(part)
                else:
                    line_buf[0] = part

        with scoped_proxy_env(proxies):
            rt = sdk.ColabRuntime(
                session_state.url,
                session_state.token,
                session_name=getattr(session_state, "name", "canvashub") or "canvashub",
                kernel_id=getattr(session_state, "kernel_id", None) if use_saved else None,
                session_id=getattr(session_state, "session_id", None) if use_saved else None,
                on_kernel_started=on_kernel_started,
                on_session_started=on_session_started,
            )
            done_event = threading.Event()
            abort_reason: dict[str, str] = {"kind": ""}
            deadline = time.monotonic() + wall_timeout

            def _watchdog() -> None:
                while not done_event.wait(0.25):
                    if cancel_event is not None and cancel_event.is_set():
                        abort_reason["kind"] = "canceled"
                        _abort_runtime(rt)
                        return
                    if time.monotonic() >= deadline:
                        abort_reason["kind"] = "timeout"
                        _abort_runtime(rt)
                        return

            watcher = threading.Thread(target=_watchdog, daemon=True)
            watcher.start()
            exec_kwargs: dict[str, Any] = {"allow_stdin": False, "timeout": internal_timeout}
            if on_output is not None:
                exec_kwargs["output_hook"] = _hook
            try:
                outputs = rt.execute_code(exec_code, **exec_kwargs)
                if abort_reason["kind"] == "canceled":
                    raise RuntimeError("已取消唤醒")
                if abort_reason["kind"] == "timeout":
                    raise TimeoutError(f"云端部署脚本执行超时（>{wall_timeout:g} 秒）")
                return outputs
            except Exception:
                if abort_reason["kind"] == "canceled" or (cancel_event is not None and cancel_event.is_set()):
                    raise RuntimeError("已取消唤醒")
                if abort_reason["kind"] == "timeout":
                    raise TimeoutError(f"云端部署脚本执行超时（>{wall_timeout:g} 秒）")
                raise
            finally:
                done_event.set()
                if line_buf[0]:
                    _emit_line(line_buf[0])
                    line_buf[0] = ""
                watcher.join(timeout=1.0)
                try:
                    rt.stop(shutdown_kernel=False)
                except Exception:
                    pass

    has_saved = bool(getattr(session_state, "kernel_id", None))
    try:
        return _run_once(has_saved, code)
    except TimeoutError:
        raise
    except Exception:
        if cancel_event is not None and cancel_event.is_set():
            raise RuntimeError("已取消唤醒")
        if not has_saved:
            raise
        if hasattr(session_state, "kernel_id"):
            session_state.kernel_id = None
        if hasattr(session_state, "session_id"):
            session_state.session_id = None
        retry_code = prepare_retry() if prepare_retry is not None else code
        return _run_once(False, retry_code)


def _upload_with_retries(contents: Any, local_path: Path, remote_path: str, *, attempts: int = 4) -> None:
    last_err: Exception | None = None
    for idx in range(max(1, attempts)):
        try:
            contents.upload(str(local_path), remote_path)
            return
        except Exception as exc:
            last_err = exc
            if idx == attempts - 1:
                raise
            time.sleep(2.5)
    if last_err is not None:
        raise last_err


def _stage_password_and_build_code(
    contents: Any,
    management_password: str,
    idle_timeout_minutes: int | None,
    body_code: str,
    *,
    h3_image_lora_gdrive_id: str = "",
) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_-]{24,256}", management_password or ""):
        raise ValueError("管理密码格式无效（需 24~256 位 URL 安全字符）")
    stage = ".canvashub-mgmt-" + uuid.uuid4().hex
    with tempfile.TemporaryDirectory() as tmp:
        pw_file = Path(tmp) / "management"
        pw_file.write_text(management_password, encoding="ascii")
        contents.upload(str(pw_file), "content/" + stage)
    addon_src = H3_IMAGE_ADDON_PATH.read_text(encoding="utf-8")
    return (
        "ADMIN_STAGE = "
        + repr("/content/" + stage)
        + "\nINITIAL_IDLE_MINUTES = "
        + repr(idle_timeout_minutes)
        + "\nH3_IMAGE_LORA_GDRIVE_ID = "
        + repr(str(h3_image_lora_gdrive_id or "").strip())
        + "\nLAUNCHER_SRC = "
        + repr(_CANVASHUB_LAUNCHER_PY)
        + "\nH3_IMAGE_ADDON_SRC = "
        + repr(addon_src)
        + "\n"
        + body_code
    )


_CANVASHUB_LAUNCHER_PY = r"""
import asyncio, atexit, base64, contextlib, hashlib, hmac, os, re, runpy, shutil, subprocess, sys, threading, time, urllib.error, urllib.request

if "/content" not in sys.path:
    sys.path.insert(0, "/content")

import gradio.networking as _net
import runtime_auth as _ra

_PW_RE = re.compile(r"^[A-Za-z0-9_-]{24,256}$")


@contextlib.contextmanager
def _python_authenticated_ingress(password, _ports=None):
    if not _PW_RE.fullmatch(password or ""):
        raise ValueError("Management password must contain at least 24 URL-safe ASCII characters")
    expected_auth = "Basic " + base64.b64encode(f"easycolab:{password}".encode("utf-8")).decode("ascii")
    inference_paths = set(getattr(_ra, "INFERENCE_PATHS", ()))
    ports = tuple(_ports) if _ports is not None else (
        (getattr(_ra, "GRADIO_INGRESS", 7860), getattr(_ra, "GRADIO_BACKEND", 27860), True),
        (getattr(_ra, "COMFY_INGRESS", 8188), getattr(_ra, "COMFY_BACKEND", 28188), False),
    )

    async def _read_head(reader, limit=65536):
        buf = bytearray()
        while True:
            idx = buf.find(b"\r\n\r\n")
            if idx != -1:
                return bytes(buf[:idx]), bytes(buf[idx + 4 :])
            if len(buf) >= limit:
                return None, b""
            chunk = await reader.read(min(8192, limit - len(buf)))
            if not chunk:
                return None, b""
            buf.extend(chunk)

    def _parse_headers(raw_head):
        text = raw_head.decode("latin-1")
        lines = text.split("\r\n")
        if not lines or len(lines[0].split(" ", 2)) != 3:
            return None, None, None
        req_line = lines[0]
        raw_list = []
        lower_map = {}
        for ln in lines[1:]:
            if not ln:
                continue
            if ":" not in ln:
                return None, None, None
            name, val = ln.split(":", 1)
            cname = name.strip()
            sval = val.strip()
            lname = cname.lower()
            if lname == "content-length":
                if lname in lower_map or not sval or not sval.isascii() or not sval.isdigit():
                    return None, None, None
            elif lname == "transfer-encoding":
                if lname in lower_map or sval.strip().lower() != "chunked":
                    return None, None, None
            raw_list.append((cname, sval))
            lower_map[lname] = sval
        if "transfer-encoding" in lower_map and "content-length" in lower_map:
            return None, None, None
        return req_line, raw_list, lower_map

    async def _send_simple(writer, status_line, extra_headers=()):
        parts = [f"HTTP/1.1 {status_line}", "Content-Length: 0", "Connection: close", *extra_headers]
        try:
            writer.write(("\r\n".join(parts) + "\r\n\r\n").encode("latin-1"))
            await writer.drain()
        except Exception:
            pass

    async def _close_writer(writer):
        try:
            writer.close()
        except Exception:
            pass

    async def _pipe(reader, writer, first=b""):
        try:
            if first:
                writer.write(first)
                await writer.drain()
            while True:
                chunk = await reader.read(65536)
                if not chunk:
                    break
                writer.write(chunk)
                await writer.drain()
        except Exception:
            pass

    async def _forward_chunked(reader, writer, initial):
        buf = bytearray(initial)
        async def _ensure_line():
            while True:
                pos = buf.find(b"\r\n")
                if pos != -1:
                    ln = bytes(buf[: pos + 2])
                    del buf[: pos + 2]
                    return ln
                chunk = await reader.read(65536)
                if not chunk:
                    return None
                buf.extend(chunk)

        async def _take(n):
            while len(buf) < n:
                chunk = await reader.read(max(65536, n - len(buf)))
                if not chunk:
                    rem = bytes(buf)
                    buf.clear()
                    return rem
                buf.extend(chunk)
            out = bytes(buf[:n])
            del buf[:n]
            return out

        while True:
            size_line = await _ensure_line()
            if not size_line:
                break
            writer.write(size_line)
            size_str = size_line[:-2].split(b";", 1)[0].strip()
            try:
                sz = int(size_str, 16)
            except ValueError:
                break
            if sz == 0:
                while True:
                    trailer = await _ensure_line()
                    if not trailer:
                        break
                    writer.write(trailer)
                    if trailer == b"\r\n":
                        break
                await writer.drain()
                break
            writer.write(await _take(sz + 2))
            await writer.drain()

    async def _forward_fixed(reader, writer, initial, total_len):
        rem = total_len
        if initial and rem > 0:
            take = initial[:rem]
            writer.write(take)
            await writer.drain()
            rem -= len(take)
        while rem > 0:
            chunk = await reader.read(min(65536, rem))
            if not chunk:
                break
            writer.write(chunk)
            await writer.drain()
            rem -= len(chunk)

    def _build_upstream_resp_head(raw_head, keep_connection_header=False):
        lines = raw_head.decode("latin-1").split("\r\n")
        if not lines:
            return b""
        out = [lines[0]]
        for ln in lines[1:]:
            if not ln or ":" not in ln:
                continue
            lname = ln.split(":", 1)[0].strip().lower()
            if lname == "access-control-allow-origin":
                continue
            if not keep_connection_header and lname in ("connection", "proxy-connection"):
                continue
            out.append(ln)
        if not keep_connection_header:
            out.append("Connection: close")
        return ("\r\n".join(out) + "\r\n\r\n").encode("latin-1")

    def _make_handler(backend_port, allow_bypass):
        async def _handle(client_reader, client_writer):
            up_writer = None
            try:
                raw_head, initial_body = await asyncio.wait_for(_read_head(client_reader), timeout=15.0)
                if raw_head is None:
                    await _send_simple(client_writer, "400 Bad Request")
                    return
                req_line, raw_headers, lower = _parse_headers(raw_head)
                if not req_line:
                    await _send_simple(client_writer, "400 Bad Request")
                    return
                if lower.get("sec-fetch-site", "").lower() == "cross-site":
                    await _send_simple(client_writer, "403 Forbidden")
                    return
                origin = lower.get("origin", "")
                host = lower.get("host", "")
                if origin and origin != f"https://{host}":
                    await _send_simple(client_writer, "403 Forbidden")
                    return

                target = req_line.split(" ", 2)[1]
                path_only = target.split("?", 1)[0]
                is_inference = allow_bypass and (path_only in inference_paths)
                if not is_inference:
                    auth_hdr = lower.get("authorization", "")
                    if not auth_hdr or not hmac.compare_digest(auth_hdr, expected_auth):
                        await _send_simple(
                            client_writer,
                            "401 Unauthorized",
                            ('WWW-Authenticate: Basic realm="EasyColab"',),
                        )
                        return

                is_upgrade = ("upgrade" in lower) and ("upgrade" in lower.get("connection", "").lower())
                try:
                    up_reader, up_writer = await asyncio.wait_for(
                        asyncio.open_connection("127.0.0.1", backend_port), timeout=10.0
                    )
                except Exception:
                    await _send_simple(client_writer, "502 Bad Gateway")
                    return

                fwd_lines = [req_line]
                for cname, sval in raw_headers:
                    lname = cname.lower()
                    if not is_inference and lname == "authorization":
                        continue
                    if lname == "x-forwarded-proto":
                        continue
                    if not is_upgrade and lname in ("connection", "proxy-connection"):
                        continue
                    fwd_lines.append(f"{cname}: {sval}")
                fwd_lines.append("X-Forwarded-Proto: https")
                if not is_upgrade:
                    fwd_lines.append("Connection: close")
                up_writer.write(("\r\n".join(fwd_lines) + "\r\n\r\n").encode("latin-1"))
                await up_writer.drain()

                if is_upgrade:
                    async def _up_to_client_ws():
                        up_head, up_rest = await _read_head(up_reader)
                        if up_head is None:
                            return
                        client_writer.write(_build_upstream_resp_head(up_head, keep_connection_header=True))
                        await client_writer.drain()
                        await _pipe(up_reader, client_writer, first=up_rest)

                    await asyncio.gather(
                        _pipe(client_reader, up_writer, first=initial_body),
                        _up_to_client_ws(),
                        return_exceptions=True,
                    )
                    return

                async def _send_req_body():
                    te = lower.get("transfer-encoding", "").lower()
                    if "chunked" in te:
                        await _forward_chunked(client_reader, up_writer, initial_body)
                    else:
                        cl_raw = lower.get("content-length", "")
                        if cl_raw.isdigit() and int(cl_raw) > 0:
                            await _forward_fixed(client_reader, up_writer, initial_body, int(cl_raw))

                async def _relay_resp():
                    buf = bytearray()
                    while True:
                        while b"\r\n\r\n" not in buf:
                            if len(buf) >= 65536:
                                await _send_simple(client_writer, "502 Bad Gateway")
                                return
                            chunk = await up_reader.read(8192)
                            if not chunk:
                                await _send_simple(client_writer, "502 Bad Gateway")
                                return
                            buf.extend(chunk)
                        idx = buf.find(b"\r\n\r\n")
                        up_head = bytes(buf[:idx])
                        del buf[: idx + 4]
                        status_line = up_head.split(b"\r\n", 1)[0]
                        if status_line.startswith((b"HTTP/1.1 100", b"HTTP/1.1 102", b"HTTP/1.1 103")):
                            client_writer.write(up_head + b"\r\n\r\n")
                            await client_writer.drain()
                            continue
                        client_writer.write(_build_upstream_resp_head(up_head, keep_connection_header=False))
                        await client_writer.drain()
                        await _pipe(up_reader, client_writer, first=bytes(buf))
                        return

                body_task = asyncio.create_task(_send_req_body())
                resp_task = asyncio.create_task(_relay_resp())
                try:
                    await resp_task
                finally:
                    if not body_task.done():
                        body_task.cancel()
                    await asyncio.gather(body_task, return_exceptions=True)
            except Exception:
                pass
            finally:
                if up_writer is not None:
                    await _close_writer(up_writer)
                await _close_writer(client_writer)
        return _handle

    ready_ev = threading.Event()
    err_box = [None]
    loop_box = [None]
    servers = []

    def _run_loop():
        async def _main():
            for iport, bport, allow_bypass in ports:
                srv = await asyncio.start_server(
                    _make_handler(bport, allow_bypass), "127.0.0.1", iport, reuse_address=True
                )
                servers.append(srv)

        loop = asyncio.new_event_loop()
        loop_box[0] = loop
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(_main())
        except Exception as exc:
            err_box[0] = exc
            ready_ev.set()
            loop.close()
            return
        ready_ev.set()
        try:
            loop.run_forever()
        finally:
            async def _shutdown():
                for srv in servers:
                    srv.close()
                await asyncio.gather(*(srv.wait_closed() for srv in servers), return_exceptions=True)

            try:
                loop.run_until_complete(_shutdown())
            except Exception:
                pass
            loop.close()

    t = threading.Thread(target=_run_loop, name="canvashub-auth-ingress", daemon=True)
    t.start()
    ready_ev.wait(timeout=10.0)
    if err_box[0] is not None:
        raise RuntimeError(f"Authenticated ingress ports are already occupied: {err_box[0]}")
    if loop_box[0] is None:
        raise RuntimeError("Authenticated ingress loop failed to start")

    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        for iport, _, _ in ports:
            try:
                opener.open(f"http://127.0.0.1:{iport}/", timeout=5).close()
            except urllib.error.HTTPError as err:
                code = err.code
                err.close()
                if code == 401:
                    continue
                raise
            raise RuntimeError("Ingress accepted anonymous traffic")
        yield
    finally:
        lp = loop_box[0]
        if lp is not None and not lp.is_closed():
            lp.call_soon_threadsafe(lp.stop)
        t.join(timeout=3.0)


_orig_setup_tunnel = _net.setup_tunnel
_cf_proc = None
DEFAULT_CLOUDFLARED_VERSION = "2026.11.2"
DEFAULT_CLOUDFLARED_SHA256 = "56f13335143ec0e22772963290683a84a04114a35ec64cbc794a4d39ff9bb8cf"

def _cleanup_cf():
    global _cf_proc
    proc = _cf_proc
    _cf_proc = None
    if proc is None:
        return
    try:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3.0)
            except Exception:
                proc.kill()
                try:
                    proc.wait(timeout=2.0)
                except Exception:
                    pass
    except Exception:
        pass
    finally:
        stdout = getattr(proc, "stdout", None)
        if stdout is not None:
            try:
                stdout.close()
            except Exception:
                pass

atexit.register(_cleanup_cf)

def _ensure_cloudflared():
    existing = shutil.which("cloudflared")
    if existing:
        return existing
    target = "/usr/local/bin/cloudflared"
    if os.path.isfile(target):
        os.chmod(target, 0o755)
        return target
    version = (os.environ.get("CANVASHUB_CLOUDFLARED_VERSION") or DEFAULT_CLOUDFLARED_VERSION).strip()
    expected_sha256 = (
        os.environ.get("CANVASHUB_CLOUDFLARED_SHA256")
        or (DEFAULT_CLOUDFLARED_SHA256 if version == DEFAULT_CLOUDFLARED_VERSION else "")
    ).strip().lower()
    if not expected_sha256:
        raise RuntimeError(f"缺少 cloudflared {version} 的 SHA256 校验值")
    url = f"https://github.com/cloudflare/cloudflared/releases/download/{version}/cloudflared-linux-amd64"
    part = target + ".part"
    print(f"[CanvasHub] Gradio 隧道不可用，正在下载 cloudflared {version} 备用隧道...", flush=True)
    try:
        subprocess.run(
            ["curl", "-fsSL", url, "-o", part],
            check=True,
            timeout=90,
        )
        hasher = hashlib.sha256()
        with open(part, "rb") as f:
            while True:
                chunk = f.read(65536)
                if not chunk:
                    break
                hasher.update(chunk)
        actual_sha256 = hasher.hexdigest().lower()
        if actual_sha256 != expected_sha256:
            raise RuntimeError(f"cloudflared SHA256 校验失败: expected={expected_sha256}, actual={actual_sha256}")
        os.chmod(part, 0o755)
        os.replace(part, target)
    except BaseException:
        try:
            if os.path.exists(part):
                os.unlink(part)
        except OSError:
            pass
        raise
    return target

def _drain_stream(stream):
    try:
        for line in iter(stream.readline, ""):
            if not line:
                break
    except Exception:
        pass

def _start_cloudflared(local_host, local_port):
    global _cf_proc
    bin_path = _ensure_cloudflared()
    cmd = [
        bin_path, "tunnel",
        "--url", f"http://{local_host}:{local_port}",
        "--no-autoupdate",
        "--protocol", "http2",
    ]
    _cf_proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
    )
    try:
        url_re = re.compile(r"https://[a-zA-Z0-9-]+\.trycloudflare\.com")
        cf_url = ""
        lines = []
        deadline = time.monotonic() + 35.0
        while time.monotonic() < deadline:
            if _cf_proc.poll() is not None:
                break
            line = _cf_proc.stdout.readline() if _cf_proc.stdout else ""
            if not line:
                time.sleep(0.1)
                continue
            clean = line.strip()
            if clean:
                lines.append(clean)
            m = url_re.search(line)
            if m:
                cf_url = m.group(0)
                break
        if not cf_url:
            raise RuntimeError("cloudflared 备用隧道启动失败: " + " | ".join(lines[-8:]))
        if _cf_proc.stdout:
            threading.Thread(target=_drain_stream, args=(_cf_proc.stdout,), daemon=True).start()
        probe_deadline = time.monotonic() + 12.0
        while time.monotonic() < probe_deadline and _cf_proc.poll() is None:
            try:
                req = urllib.request.Request(cf_url + "/minimax_api/status", method="GET")
                with urllib.request.urlopen(req, timeout=4):
                    break
            except urllib.error.HTTPError as err:
                if err.code in (200, 401):
                    break
            except Exception:
                pass
            time.sleep(1.0)
    except BaseException:
        _cleanup_cf()
        raise
    print(f"[CanvasHub] 已建立 Cloudflare 备用隧道: {cf_url}", flush=True)
    return cf_url

def _resilient_setup_tunnel(*args, **kwargs):
    try:
        _install_comfy_h3_image_from_stack()
    except Exception as exc:
        print(f"[CanvasHub] 注册 ComfyUI H3-Image 扩展失败: {exc}", flush=True)
    local_host = kwargs.get("local_host") or (args[0] if len(args) > 0 else "127.0.0.1")
    local_port = kwargs.get("local_port") or (args[1] if len(args) > 1 else 7860)
    prefer_gradio = str(os.environ.get("CANVASHUB_PREFER_GRADIO_TUNNEL") or "").strip().lower() in {"1", "true", "yes"}
    if not prefer_gradio:
        try:
            print("[CanvasHub] 优先建立 Cloudflare HTTP/2 隧道...", flush=True)
            return _start_cloudflared(local_host, local_port)
        except Exception as cf_exc:
            print(f"[CanvasHub] Cloudflare 隧道暂不可用，回退 Gradio 隧道: {cf_exc}", flush=True)
            try:
                return _orig_setup_tunnel(*args, **kwargs)
            except Exception as gr_exc:
                raise RuntimeError(f"Cloudflare 隧道失败 ({cf_exc})；Gradio 隧道失败 ({gr_exc})") from gr_exc

    last_err = None
    for attempt in range(1, 3):
        try:
            print(f"[CanvasHub] 正在建立 Gradio 隧道（第 {attempt}/2 次）...", flush=True)
            return _orig_setup_tunnel(*args, **kwargs)
        except Exception as exc:
            last_err = exc
            print(f"[CanvasHub] Gradio 隧道第 {attempt} 次失败: {exc}", flush=True)
            if attempt < 2:
                time.sleep(3)
    try:
        return _start_cloudflared(local_host, local_port)
    except Exception as cf_exc:
        raise RuntimeError(f"Gradio 隧道失败 ({last_err})；Cloudflare 备用隧道失败 ({cf_exc})") from cf_exc

class _DisabledTorchAudioFinder:
    def find_spec(self, fullname, path=None, target=None):
        if fullname == "torchaudio" or fullname.startswith("torchaudio."):
            raise ImportError("torchaudio disabled due to CUDA/ABI mismatch")
        return None


def _guard_torchaudio_abi():
    try:
        import torchaudio  # noqa: F401
        return
    except Exception as exc:
        print(f"[CanvasHub] 检测到 torchaudio 兼容异常 ({exc})，正在自动对齐或安全降级...", flush=True)
        for k in [m for m in list(sys.modules.keys()) if m == "torchaudio" or m.startswith("torchaudio.")]:
            sys.modules.pop(k, None)
        repaired = False
        try:
            import torch
            ver_raw = str(getattr(torch, "__version__", "") or "")
        except Exception:
            ver_raw = ""
        base_ver, plus, local_tag = ver_raw.partition("+")
        cu_tag = local_tag if plus and local_tag.startswith("cu") else ""
        if base_ver and cu_tag:
            uv_bin = shutil.which("uv")
            cmd = (
                [
                    uv_bin, "pip", "install", "--system", "--quiet", "--no-deps",
                    "--reinstall-package", "torchaudio",
                    "--index-url", f"https://download.pytorch.org/whl/{cu_tag}",
                    f"torchaudio=={base_ver}",
                ]
                if uv_bin
                else [
                    sys.executable, "-m", "pip", "install", "-q", "--no-deps",
                    "--force-reinstall", "--no-input",
                    "--index-url", f"https://download.pytorch.org/whl/{cu_tag}",
                    f"torchaudio=={base_ver}",
                ]
            )
            try:
                rc = subprocess.call(cmd, stdin=subprocess.DEVNULL, timeout=90)
            except Exception:
                rc = 1
            if rc == 0:
                try:
                    import torchaudio  # noqa: F401
                    print(f"[CanvasHub] torchaudio 已对齐至 {getattr(torchaudio, '__version__', base_ver)}", flush=True)
                    repaired = True
                except Exception:
                    for k in [m for m in list(sys.modules.keys()) if m == "torchaudio" or m.startswith("torchaudio.")]:
                        sys.modules.pop(k, None)
        if not repaired:
            for k in [m for m in list(sys.modules.keys()) if m == "torchaudio" or m.startswith("torchaudio.")]:
                sys.modules.pop(k, None)
            sys.meta_path[:] = [f for f in sys.meta_path if getattr(f, "__class__", None) is not _DisabledTorchAudioFinder]
            sys.meta_path.insert(0, _DisabledTorchAudioFinder())
            print("[CanvasHub] 已安全禁用可选 torchaudio（soundfile/librosa 正常保留）", flush=True)


def _install_comfyui_clone_guard():
    orig_run = subprocess.run

    def _safe_run(args, *pargs, **kwargs):
        if isinstance(args, (list, tuple)) and len(args) >= 4:
            tokens = [str(x) for x in args]
            cmd0 = os.path.basename(tokens[0]).lower()
            repo_idx = next(
                (i for i, tok in enumerate(tokens) if "comfyanonymous/comfyui" in tok.lower()),
                -1,
            )
            if cmd0 == "git" and "clone" in tokens[1:3] and repo_idx > 1:
                tail_pos = [i for i in range(repo_idx + 1, len(tokens)) if not tokens[i].startswith("-")]
                dest = tokens[tail_pos[0]] if tail_pos else ""
                if dest and os.path.isdir(dest) and not os.path.exists(os.path.join(dest, "main.py")):
                    try:
                        with os.scandir(dest) as entries:
                            has_entries = any(entries)
                    except OSError:
                        has_entries = False
                    if has_entries:
                        print(
                            f"[CanvasHub] 检测到 {dest} 已存在前置扩展目录，采用临时目录克隆 ComfyUI 并安全合并...",
                            flush=True,
                        )
                        tmp_clone = dest.rstrip("/\\") + ".canvashub_tmp"
                        shutil.rmtree(tmp_clone, ignore_errors=True)
                        rewritten = list(args)
                        rewritten[tail_pos[0]] = tmp_clone
                        res = orig_run(rewritten, *pargs, **kwargs)
                        try:
                            for entry in os.listdir(tmp_clone):
                                src_item = os.path.join(tmp_clone, entry)
                                dst_item = os.path.join(dest, entry)
                                if not os.path.exists(dst_item):
                                    shutil.move(src_item, dst_item)
                                elif os.path.isdir(src_item) and os.path.isdir(dst_item):
                                    shutil.copytree(src_item, dst_item, dirs_exist_ok=True, symlinks=True)
                        finally:
                            shutil.rmtree(tmp_clone, ignore_errors=True)
                        return subprocess.CompletedProcess(
                            args,
                            getattr(res, "returncode", 0),
                            getattr(res, "stdout", None),
                            getattr(res, "stderr", None),
                        )
        return orig_run(args, *pargs, **kwargs)

    subprocess.run = _safe_run


def _install_comfy_h3_image_from_stack():
    import _canvashub_h3_image_addon as _h3_addon

    _h3_addon.enable_cuda_tf32()
    frame = sys._getframe()
    while frame is not None:
        g = frame.f_globals
        if (
            isinstance(g, dict)
            and "MODEL_CATALOG" in g
            and "COMFY_PRESET_WORKFLOW_PACKS" in g
        ):
            _h3_addon.install_comfy_h3_image_addon(g)
            return True
        frame = frame.f_back
    return False


if not shutil.which("nginx"):
    print("[CanvasHub] 使用内置 Python 鉴权反向代理（免安装 nginx，秒级启动）", flush=True)
    _ra.authenticated_ingress = _python_authenticated_ingress

_guard_torchaudio_abi()
_install_comfyui_clone_guard()
try:
    import _canvashub_h3_image_addon as _h3_addon
    _h3_addon.enable_cuda_tf32()
except Exception:
    pass
_net.setup_tunnel = _resilient_setup_tunnel
runpy.run_path("/content/app.py", run_name="__main__")
"""


_REMOTE_LAUNCH_AND_POLL = r"""
print("[部署 3/3] 正在启动 H3 推理服务并建立鉴权隧道...", flush=True)
with open("/content/_canvashub_launcher.py", "w", encoding="utf-8") as _lf:
    _lf.write(LAUNCHER_SRC)
with open("/content/_canvashub_h3_image_addon.py", "w", encoding="utf-8") as _af:
    _af.write(H3_IMAGE_ADDON_SRC)

subprocess.run(["pkill", "-f", "/content/(app|_canvashub_launcher)\\.py"], check=False)
subprocess.run(["pkill", "-f", "cloudflared.*127\\.0\\.0\\.1:7860"], check=False)
subprocess.run(["pkill", "-f", "cloudflared.*8188"], check=False)
if KILL_LLAMA:
    subprocess.run(["pkill", "-f", "llama-server"], check=False)
time.sleep(1)

log_path = "/content/easycolab_server.log"
if os.path.exists(log_path):
    os.remove(log_path)

with open(log_path, "w") as out_f:
    child_env = {**os.environ, "EASYCOLAB_ADMIN_PASSWORD": admin_password}
    if INITIAL_IDLE_MINUTES is not None:
        child_env["EASYCOLAB_IDLE_TIMEOUT_MINUTES"] = str(INITIAL_IDLE_MINUTES)
    if globals().get("H3_IMAGE_LORA_GDRIVE_ID"):
        child_env["CANVASHUB_H3_IMAGE_LORA_GDRIVE_ID"] = str(H3_IMAGE_LORA_GDRIVE_ID)
    proc = subprocess.Popen(
        [sys.executable, "-u", "/content/_canvashub_launcher.py"],
        cwd="/content",
        env=child_env,
        stdout=out_f,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )

url_re = re.compile(r"^EasyColab URL:\s*(https://[a-zA-Z0-9-]+\.(?:gradio\.live|trycloudflare\.com))\s*$", re.MULTILINE)
found_url = None
exit_code = None
seen_ch_lines = set()
for _ in range(120):
    time.sleep(2)
    if os.path.exists(log_path):
        txt = open(log_path, "r", errors="replace").read()
        for raw_ln in txt.splitlines():
            clean_ln = raw_ln.strip()
            if "[CanvasHub]" in clean_ln and clean_ln not in seen_ch_lines:
                seen_ch_lines.add(clean_ln)
                print(clean_ln, flush=True)
        m = url_re.search(txt)
        if m:
            found_url = m.group(1)
            break
    rc = proc.poll()
    if rc is not None:
        exit_code = rc
        if os.path.exists(log_path):
            txt = open(log_path, "r", errors="replace").read()
            m = url_re.search(txt)
            if m:
                found_url = m.group(1)
        break

if found_url:
    print("WAKE_URL:" + found_url, flush=True)
else:
    tail = open(log_path, "r", errors="replace").read()[-1800:] if os.path.exists(log_path) else "no log"
    reason = f"云端服务进程提前退出 (code={exit_code})" if exit_code is not None else "启动超时"
    print("WAKE_ERROR_JSON:" + json.dumps({"reason": reason, "exit_code": exit_code, "tail": tail}, ensure_ascii=False), flush=True)
"""


_ENSURE_ENV_SCRIPT = r"""
ENV = {**os.environ, "DEBIAN_FRONTEND": "noninteractive", "GIT_TERMINAL_PROMPT": "0"}

with open(ADMIN_STAGE, encoding="ascii") as stream:
    admin_password = stream.read()
os.unlink(ADMIN_STAGE)

_uv_bin = shutil.which("uv")


def _pip_install(args, timeout=180, check=True):
    want_upgrade = ("-U" in args) or ("--upgrade" in args)
    clean_args = [a for a in args if a not in ("-U", "--upgrade")]
    if _uv_bin:
        uv_cmd = [_uv_bin, "pip", "install", "--system", "--quiet"]
        if want_upgrade:
            for tok in clean_args:
                if tok.startswith(("-", "/", ".")):
                    continue
                pkg_name = re.split(r"[<>=!~;\[\s]", tok, maxsplit=1)[0].strip()
                if pkg_name and pkg_name.lower() not in {"torch", "torchvision", "torchaudio"}:
                    uv_cmd.extend(["-P", pkg_name])
        uv_cmd.extend(clean_args)
        r = subprocess.run(
            uv_cmd,
            env=ENV,
            stdin=subprocess.DEVNULL,
            check=False,
            timeout=timeout,
        )
        if r.returncode == 0:
            return
    pip_cmd = [sys.executable, "-m", "pip", "install", "-q", "--prefer-binary", "--no-input"]
    if want_upgrade:
        pip_cmd.extend(["-U", "--upgrade-strategy", "only-if-needed"])
    pip_cmd.extend(clean_args)
    subprocess.run(
        pip_cmd,
        env=ENV,
        stdin=subprocess.DEVNULL,
        check=check,
        timeout=timeout,
    )


rc_existing = os.path.expanduser("~/.config/rclone/rclone.conf")
if os.path.exists(rc_existing):
    try:
        rc_txt = open(rc_existing, "r", encoding="utf-8", errors="ignore").read()
        if "client_id = 764086051850-" in rc_txt:
            os.remove(rc_existing)
    except Exception:
        pass

if not os.path.exists("/content/DiffSynth-Studio"):
    print("[部署 1/3] 正在克隆 DiffSynth-Studio...", flush=True)
    try:
        subprocess.run(
            ["git", "clone", "--depth", "1", "https://github.com/modelscope/DiffSynth-Studio.git", "/content/DiffSynth-Studio"],
            env=ENV,
            stdin=subprocess.DEVNULL,
            check=True,
            timeout=90,
        )
        print("[部署 2/3] 正在安装 MiniMax H3 推理依赖（首次约 30~90 秒）...", flush=True)
        _pip_install(
            ["-U", "transformers", "accelerate", "bitsandbytes", "huggingface_hub", "hf_transfer", "qwen-vl-utils", "einops", "kernels>=0.17.2,<0.18.0", "av", "gradio", "modelscope", "imageio", "imageio-ffmpeg", "scipy", "soundfile", "librosa"],
            timeout=240,
            check=True,
        )
        _pip_install(["--no-deps", "fla-core", "flash-linear-attention"], timeout=90, check=False)
        _pip_install(["--no-deps", "--only-binary=:all:", "causal-conv1d"], timeout=90, check=False)
        _pip_install(["-e", "/content/DiffSynth-Studio"], timeout=90, check=True)
    except Exception:
        shutil.rmtree("/content/DiffSynth-Studio", ignore_errors=True)
        raise
else:
    try:
        from fla.ops.gated_delta_rule import chunk_gated_delta_rule  # noqa: F401
        import kernels  # noqa: F401
    except Exception:
        print("[部署 2/3] 正在补全推理内核依赖...", flush=True)
        _pip_install(["einops", "kernels>=0.17.2,<0.18.0"], timeout=90, check=False)
        _pip_install(["--no-deps", "--force-reinstall", "fla-core", "flash-linear-attention"], timeout=90, check=False)
"""


_FULL_BOOT_SCRIPT = (
    "import json, os, sys, time, re, shutil, subprocess\nKILL_LLAMA = True\n"
    + _ENSURE_ENV_SCRIPT
    + _REMOTE_LAUNCH_AND_POLL
)


_HOT_RESTART_SCRIPT = (
    "import json, os, sys, time, re, shutil, subprocess\nKILL_LLAMA = False\n"
    + _ENSURE_ENV_SCRIPT
    + _REMOTE_LAUNCH_AND_POLL
)


_PROBE_SCRIPT = r"""
import hashlib, os, re, subprocess, urllib.request, urllib.error

pg = subprocess.run(["pgrep", "-f", "/content/(app|_canvashub_launcher)\\.py"], capture_output=True, text=True)
app_alive = (pg.returncode == 0 and bool(pg.stdout.strip()))
log_path = "/content/easycolab_server.log"
found_url = ""
if os.path.exists(log_path):
    txt = open(log_path, "r", errors="replace").read()
    matches = re.findall(r"^EasyColab URL:\s*(https://[a-zA-Z0-9-]+\.(?:gradio\.live|trycloudflare\.com))\s*$", txt, flags=re.MULTILINE)
    if matches:
        found_url = matches[-1].strip()

_expected_addon_sha = globals().get("EXPECTED_ADDON_SHA", "")
_addon_ok = True
if _expected_addon_sha:
    _addon_path = "/content/_canvashub_h3_image_addon.py"
    try:
        with open(_addon_path, "rb") as _af:
            _actual_sha = hashlib.sha256(_af.read()).hexdigest()[:16]
        _addon_ok = (_actual_sha == _expected_addon_sha)
    except Exception:
        _addon_ok = False

tunnel_alive = False
if app_alive and found_url and _addon_ok:
    try:
        req = urllib.request.Request(found_url.rstrip("/") + "/minimax_api/status", method="GET")
        with urllib.request.urlopen(req, timeout=6) as resp:
            tunnel_alive = (resp.status in (200, 401))
    except urllib.error.HTTPError as err:
        tunnel_alive = (err.code in (200, 401))
    except Exception:
        tunnel_alive = False

if tunnel_alive and found_url and _addon_ok:
    print("RECOVER_URL:" + found_url, flush=True)
else:
    print(f"PROBE_MISS:app_alive={int(app_alive)} has_url={int(bool(found_url))} addon_ok={int(_addon_ok)}", flush=True)
"""


def _extract_outputs_text(outputs: list[dict[str, Any]]) -> tuple[str, list[str]]:
    chunks: list[str] = []
    errors: list[str] = []
    for out in outputs or []:
        if "text" in out:
            chunks.append(str(out["text"]))
        elif out.get("output_type") == "error":
            errors.append(str(out.get("evalue") or out.get("ename") or "Remote execution error"))
    return "\n".join(chunks), errors


def _parse_boot_error(
    text: str,
    errors: list[str],
    on_log: Callable[[str], None] | None,
    default_msg: str,
) -> str:
    json_lines = [line[len(_WAKE_ERR_JSON_PREFIX):].strip() for line in text.splitlines() if line.startswith(_WAKE_ERR_JSON_PREFIX)]
    if json_lines:
        try:
            payload = json.loads(json_lines[-1])
            reason = str(payload.get("reason") or default_msg).strip()
            tail = str(payload.get("tail") or "").strip()
            tail_lines = [ln.rstrip() for ln in tail.splitlines() if ln.strip()]
            if on_log and tail_lines:
                for ln in tail_lines[-20:]:
                    on_log(f"[云端日志] {ln}")
            summary = tail_lines[-1].strip() if tail_lines else ""
            if summary:
                return f"{reason}：{summary}"[:320]
            return reason[:320]
        except Exception:
            pass
    err_lines = [line[len("WAKE_ERROR:"):].strip() for line in text.splitlines() if line.startswith("WAKE_ERROR:")]
    if err_lines:
        return err_lines[-1][:320]
    if errors:
        return errors[-1][:320]
    return default_msg


def upload_and_start_server(
    session_state: Any,
    app_py_path: Path,
    runtime_auth_path: Path,
    *,
    management_password: str,
    idle_timeout_minutes: int | None = None,
    h3_image_lora_gdrive_id: str = "",
    proxies: dict[str, str] | None = None,
    cancel_event: threading.Event | None = None,
    on_log: Callable[[str], None] | None = None,
    on_kernel_started: Callable[[str], None] | None = None,
    on_session_started: Callable[[str], None] | None = None,
) -> str:
    """Upload pinned server files to ``/content`` and boot authenticated Gradio/Cloudflare tunnel."""
    if cancel_event is not None and cancel_event.is_set():
        raise RuntimeError("已取消唤醒")
    if on_log:
        on_log("正在上传云端推理服务端脚本（app.py + runtime_auth.py）...")
    contents = build_contents_client(session_state, proxies=proxies)
    _upload_with_retries(contents, Path(app_py_path), "content/app.py")
    _upload_with_retries(contents, Path(runtime_auth_path), "content/runtime_auth.py")
    if cancel_event is not None and cancel_event.is_set():
        raise RuntimeError("已取消唤醒")

    if on_log:
        on_log("正在配置云端环境与鉴权隧道（首次冷启动约 40~90 秒，含备用隧道）...")
    def _prepare_boot() -> str:
        return _stage_password_and_build_code(
            contents,
            management_password,
            idle_timeout_minutes,
            _FULL_BOOT_SCRIPT,
            h3_image_lora_gdrive_id=h3_image_lora_gdrive_id,
        )

    code = _prepare_boot()
    outputs = _execute_on_runtime(
        session_state,
        code,
        timeout=420.0,
        proxies=proxies,
        cancel_event=cancel_event,
        on_output=on_log,
        on_kernel_started=on_kernel_started,
        on_session_started=on_session_started,
        prepare_retry=_prepare_boot,
    )
    text, errors = _extract_outputs_text(outputs)
    match = _WAKE_URL_RE.search(text)
    if match:
        return match.group(1).strip().rstrip("/")
    raise RuntimeError(_parse_boot_error(text, errors, on_log, "未获取到云端隧道 URL"))


def _check_tunnel_auth_ok(base_url: str, password: str, *, proxies: dict[str, str] | None = None) -> bool:
    if not base_url or not password:
        return False
    import base64

    token = base64.b64encode(f"easycolab:{password}".encode("utf-8")).decode("ascii")
    try:
        resp = requests.get(
            f"{base_url.rstrip('/')}/minimax_api/status",
            headers={"Authorization": f"Basic {token}"},
            proxies=proxies or None,
            timeout=8,
        )
        return resp.status_code == 200
    except Exception:
        return False


def recover_running_tunnel(
    session_state: Any,
    app_py_path: Path,
    runtime_auth_path: Path,
    *,
    stored_password: str = "",
    new_password: str = "",
    idle_timeout_minutes: int | None = None,
    h3_image_lora_gdrive_id: str = "",
    proxies: dict[str, str] | None = None,
    cancel_event: threading.Event | None = None,
    on_log: Callable[[str], None] | None = None,
    on_kernel_started: Callable[[str], None] | None = None,
    on_session_started: Callable[[str], None] | None = None,
) -> tuple[str, str, bool]:
    """Probe a running VM's tunnel; hot-restart only ``app.py`` if dead or unauthenticated.

    Returns ``(tunnel_url, active_password, reused_existing)``.
    Never stops the VM or touches ComfyUI.
    """
    if on_log:
        on_log("正在无损探测运行中的云端服务与隧道状态...")
    probe_code = f"EXPECTED_ADDON_SHA = {_current_h3_addon_sha16()!r}\n" + _PROBE_SCRIPT
    outputs = _execute_on_runtime(
        session_state,
        probe_code,
        timeout=45.0,
        proxies=proxies,
        cancel_event=cancel_event,
        on_kernel_started=on_kernel_started,
        on_session_started=on_session_started,
    )
    probe_text, _ = _extract_outputs_text(outputs)
    match = _RECOVER_URL_RE.search(probe_text)
    if match and stored_password:
        candidate_url = match.group(1).strip().rstrip("/")
        if _check_tunnel_auth_ok(candidate_url, stored_password, proxies=proxies):
            if on_log:
                on_log("云端服务与鉴权隧道均在线，已无损重新接入。")
            return candidate_url, stored_password, True

    active_password = new_password or generate_management_password()
    if on_log:
        if "addon_ok=0" in probe_text:
            on_log("检测到云端推理扩展已更新，正在无损热重启 app.py 以应用最新修复（保留 GPU、模型权重与 ComfyUI）...")
        else:
            on_log("云端隧道不可达或凭据不匹配，正在无损重启 app.py（保留 GPU 与 ComfyUI）...")
    contents = build_contents_client(session_state, proxies=proxies)
    _upload_with_retries(contents, Path(app_py_path), "content/app.py")
    _upload_with_retries(contents, Path(runtime_auth_path), "content/runtime_auth.py")
    def _prepare_hot_restart() -> str:
        return _stage_password_and_build_code(
            contents,
            active_password,
            idle_timeout_minutes,
            _HOT_RESTART_SCRIPT,
            h3_image_lora_gdrive_id=h3_image_lora_gdrive_id,
        )

    code = _prepare_hot_restart()
    restart_outputs = _execute_on_runtime(
        session_state,
        code,
        timeout=420.0,
        proxies=proxies,
        cancel_event=cancel_event,
        on_output=on_log,
        on_kernel_started=on_kernel_started,
        on_session_started=on_session_started,
        prepare_retry=_prepare_hot_restart,
    )
    restart_text, errors = _extract_outputs_text(restart_outputs)
    wake_match = _WAKE_URL_RE.search(restart_text)
    if wake_match:
        return wake_match.group(1).strip().rstrip("/"), active_password, False
    raise RuntimeError(_parse_boot_error(restart_text, errors, on_log, "无损恢复隧道失败"))

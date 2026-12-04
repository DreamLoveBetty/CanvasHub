"""Thread-safe Google Colab OAuth vault and live account probing."""
from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import json
import os
from pathlib import Path
import secrets
import threading
import time
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

import requests

from .sdk import (
    build_colab_client,
    load_oauth_client_config,
    relax_oauth_token_scope,
    require_sdk,
    sdk_availability,
)


OAUTH_SESSION_TTL_SECONDS = 15 * 60
_USERINFO_URL = "https://www.googleapis.com/oauth2/v2/userinfo"
_COLABORATORY_SCOPE = "https://www.googleapis.com/auth/colaboratory"


def _atomic_write_secret(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def _account_token_filename(email: str) -> str:
    norm = str(email or "").strip().lower()
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16] + ".json"


def _extract_oauth_code(raw_input: str) -> str:
    text = str(raw_input or "").strip().strip("\"'").strip()
    if not text:
        raise ValueError("请输入 Google 授权页面显示的授权码（或完整回调链接）")
    if text.startswith(("http://", "https://")) and "code=" in text:
        parsed = urlparse(text)
        code = (parse_qs(parsed.query).get("code") or [""])[0].strip()
        if code:
            text = code
    elif "code=" in text:
        query_part = text.split("?", 1)[1] if "?" in text else text.lstrip("?")
        code = (parse_qs(query_part).get("code") or [""])[0].strip()
        if code:
            text = code
    if "%2f" in text.lower() and "/" not in text:
        text = unquote(text).strip()
    return text


def _extract_email_from_id_token(id_token: Any) -> str:
    raw = str(id_token or "").strip()
    if not raw or raw.count(".") < 2:
        return ""
    try:
        payload_b64 = raw.split(".", 2)[1]
        padded = payload_b64 + "=" * (-len(payload_b64) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
        if isinstance(payload, dict):
            return str(payload.get("email") or "").strip()
    except Exception:
        return ""
    return ""


def _normalize_granted_scopes(raw: Any) -> set[str]:
    if not raw:
        return set()
    if isinstance(raw, str):
        return {part.strip() for part in raw.split() if part.strip()}
    if isinstance(raw, (list, tuple, set)):
        scopes: set[str] = set()
        for item in raw:
            scopes.update(_normalize_granted_scopes(item))
        return scopes
    return set()


def _format_oauth_exchange_error(exc: BaseException) -> Exception:
    if isinstance(exc, (ValueError, RuntimeError)):
        return exc
    err_code = str(getattr(exc, "error", "") or "").strip()
    desc = str(getattr(exc, "description", "") or "").strip()
    raw_msg = str(exc or "").strip()
    combined = f"{err_code} {desc} {raw_msg}".lower()
    if "invalid_grant" in combined:
        return ValueError("Google 授权码无效、已过期或已被使用，请重新点击「绑定 Google 账号」获取新的授权码")
    if "redirect_uri_mismatch" in combined:
        return ValueError("Google OAuth 回调地址不匹配，请检查 OAuth 客户端配置")
    if "access_denied" in combined:
        return ValueError("Google 授权已被取消或拒绝，请重新授权")
    if isinstance(exc, requests.exceptions.ProxyError):
        return RuntimeError("无法通过代理连接 Google OAuth，请检查本机代理软件是否已启动")
    if isinstance(exc, requests.exceptions.Timeout):
        return RuntimeError("连接 Google OAuth 超时，请检查网络或代理设置后重试")
    if isinstance(exc, requests.exceptions.RequestException):
        return RuntimeError(f"连接 Google OAuth 失败（{exc.__class__.__name__}），请检查网络或代理设置后重试")
    detail = (desc or raw_msg or exc.__class__.__name__)[:220]
    return RuntimeError(f"Google OAuth 换取凭据失败（{exc.__class__.__name__}）：{detail}")


def _fetch_userinfo_email(access_token: str, *, proxies: dict[str, str] | None = None) -> str:
    if not access_token:
        return ""
    resp = requests.get(
        _USERINFO_URL,
        headers={"Authorization": f"Bearer {access_token}"},
        proxies=proxies or None,
        timeout=10,
    )
    if resp.status_code != 200:
        return ""
    data = resp.json()
    return str((data or {}).get("email") or "").strip()


class ColabAccountVault:
    """Isolated multi-account OAuth token vault under CanvasHub's data dir."""

    def __init__(self, state_dir: Path | str, *, oauth_config_path: str = ""):
        self.state_dir = Path(state_dir)
        self.accounts_dir = self.state_dir / "accounts"
        self.index_path = self.accounts_dir / "index.json"
        self.oauth_config_path = str(oauth_config_path or "").strip()
        self._lock = threading.RLock()
        self._refresh_locks: dict[str, threading.Lock] = {}
        self._pending_oauth: dict[str, dict[str, Any]] = {}

    def _refresh_lock_for(self, norm_email: str) -> threading.Lock:
        with self._lock:
            lock = self._refresh_locks.get(norm_email)
            if lock is None:
                lock = threading.Lock()
                self._refresh_locks[norm_email] = lock
            return lock

    def _load_index_locked(self) -> dict[str, Any]:
        if not self.index_path.is_file():
            return {"active_email": "", "accounts": {}}
        try:
            data = json.loads(self.index_path.read_text(encoding="utf-8"))
        except Exception:
            return {"active_email": "", "accounts": {}}
        if not isinstance(data, dict):
            return {"active_email": "", "accounts": {}}
        accounts = data.get("accounts")
        if not isinstance(accounts, dict):
            accounts = {}
        return {
            "active_email": str(data.get("active_email") or "").strip(),
            "accounts": accounts,
        }

    def _save_index_locked(self, idx: dict[str, Any]) -> None:
        self.accounts_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.accounts_dir, 0o700)
        except OSError:
            pass
        _atomic_write_secret(self.index_path, json.dumps(idx, ensure_ascii=False, indent=2) + "\n")

    def _prune_pending_locked(self) -> None:
        now = time.time()
        self._pending_oauth = {
            sid: item
            for sid, item in self._pending_oauth.items()
            if float(item.get("expires_at") or 0.0) > now
        }

    def _token_path_for_meta(self, norm_email: str, meta: dict[str, Any] | None = None) -> Path:
        tok_file = ""
        if isinstance(meta, dict):
            tok_file = str(meta.get("token_file") or "").strip()
        if not tok_file:
            tok_file = _account_token_filename(norm_email)
        return self.accounts_dir / tok_file

    def get_active_email(self) -> str:
        with self._lock:
            idx = self._load_index_locked()
            active = str(idx.get("active_email") or "").strip()
            if active:
                norm = active.lower()
                meta = (idx.get("accounts") or {}).get(norm)
                if isinstance(meta, dict) and self._token_path_for_meta(norm, meta).is_file():
                    return str(meta.get("email") or active).strip()
            for norm, meta in (idx.get("accounts") or {}).items():
                if isinstance(meta, dict) and self._token_path_for_meta(norm, meta).is_file():
                    return str(meta.get("email") or norm).strip()
            return ""

    def list_accounts(self) -> list[dict[str, Any]]:
        with self._lock:
            idx = self._load_index_locked()
            active_email = self.get_active_email()
            active_norm = active_email.lower()
            items: list[dict[str, Any]] = []
            for norm, meta in (idx.get("accounts") or {}).items():
                if not isinstance(meta, dict):
                    continue
                tok_path = self._token_path_for_meta(norm, meta)
                if not tok_path.is_file():
                    continue
                email = str(meta.get("email") or norm).strip()
                accels = meta.get("accelerators")
                items.append({
                    "email": email,
                    "is_active": bool(active_norm and email.lower() == active_norm),
                    "paid_balance": meta.get("paid_balance"),
                    "burn_rate_hourly": meta.get("burn_rate_hourly"),
                    "active_assignments": meta.get("active_assignments"),
                    "accelerators": list(accels) if isinstance(accels, list) else [],
                    "status_ok": meta.get("status_ok", True),
                    "error": meta.get("error"),
                    "updated_at": meta.get("updated_at") or 0.0,
                })
            items.sort(
                key=lambda x: (
                    not x["is_active"],
                    0 if int(x.get("active_assignments") or 0) > 0 else 1,
                    -(float(x.get("updated_at") or 0.0)),
                    x["email"].lower(),
                )
            )
            return items

    def save_account_token(
        self,
        email: str,
        token_json: str,
        *,
        paid_balance: float | None = None,
        burn_rate_hourly: float | None = None,
        active_assignments: int | None = None,
        accelerators: list[str] | None = None,
        status_ok: bool | None = None,
        error: str | None = None,
        set_active: bool = True,
    ) -> str:
        clean_email = str(email or "").strip()
        norm = clean_email.lower()
        clean_json = str(token_json or "").strip()
        if not norm or not clean_json:
            raise ValueError("缺少 Google 账号邮箱或 OAuth 凭据")
        with self._lock:
            tok_file = _account_token_filename(norm)
            tok_path = self.accounts_dir / tok_file
            _atomic_write_secret(tok_path, clean_json)
            idx = self._load_index_locked()
            accounts = idx["accounts"]
            existing = accounts.get(norm) if isinstance(accounts.get(norm), dict) else {}
            accounts[norm] = {
                "email": clean_email,
                "token_file": tok_file,
                "paid_balance": existing.get("paid_balance") if paid_balance is None else paid_balance,
                "burn_rate_hourly": existing.get("burn_rate_hourly") if burn_rate_hourly is None else burn_rate_hourly,
                "active_assignments": (
                    existing.get("active_assignments") if active_assignments is None else active_assignments
                ),
                "accelerators": existing.get("accelerators", []) if accelerators is None else list(accelerators),
                "status_ok": existing.get("status_ok", True) if status_ok is None else bool(status_ok),
                "error": (None if status_ok else error) if status_ok is not None else existing.get("error"),
                "updated_at": round(time.time(), 3),
            }
            if set_active or not idx.get("active_email"):
                idx["active_email"] = clean_email
            self._save_index_locked(idx)
            return clean_email

    def switch_account(self, target_email: str) -> str:
        norm = str(target_email or "").strip().lower()
        if not norm:
            raise ValueError("缺少要切换的 Google 账号邮箱")
        with self._lock:
            idx = self._load_index_locked()
            meta = (idx.get("accounts") or {}).get(norm)
            if not isinstance(meta, dict):
                raise ValueError(f"未找到已保存账号: {target_email}")
            tok_path = self._token_path_for_meta(norm, meta)
            if not tok_path.is_file():
                raise ValueError(f"账号凭据文件缺失: {target_email}")
            canonical = str(meta.get("email") or target_email).strip()
            idx["active_email"] = canonical
            meta["updated_at"] = round(time.time(), 3)
            self._save_index_locked(idx)
            return canonical

    def remove_account(self, target_email: str) -> str:
        norm = str(target_email or "").strip().lower()
        if not norm:
            raise ValueError("缺少要删除的 Google 账号邮箱")
        with self._lock:
            idx = self._load_index_locked()
            accounts = idx["accounts"]
            meta = accounts.pop(norm, None)
            if isinstance(meta, dict):
                tok_path = self._token_path_for_meta(norm, meta)
                if tok_path.is_file():
                    try:
                        tok_path.unlink()
                    except OSError:
                        pass
            active_norm = str(idx.get("active_email") or "").strip().lower()
            if active_norm == norm:
                idx["active_email"] = ""
                for candidate_norm, candidate_meta in accounts.items():
                    if isinstance(candidate_meta, dict) and self._token_path_for_meta(candidate_norm, candidate_meta).is_file():
                        idx["active_email"] = str(candidate_meta.get("email") or candidate_norm).strip()
                        break
            self._save_index_locked(idx)
            return str(idx.get("active_email") or "").strip()

    def load_credentials(
        self,
        email: str = "",
        *,
        proxies: dict[str, str] | None = None,
    ) -> tuple[str, Any]:
        sdk = require_sdk()
        with self._lock:
            target_email = str(email or "").strip() or self.get_active_email()
            if not target_email:
                raise RuntimeError("尚未绑定 Google Colab 账号")
            norm = target_email.lower()
            idx = self._load_index_locked()
            meta = (idx.get("accounts") or {}).get(norm)
            if not isinstance(meta, dict):
                raise RuntimeError(f"未找到 Google 账号: {target_email}")
            canonical = str(meta.get("email") or target_email).strip()
            tok_path = self._token_path_for_meta(norm, meta)
            if not tok_path.is_file():
                raise RuntimeError(f"Google 账号凭据已丢失: {canonical}")
            creds = sdk.Credentials.from_authorized_user_file(str(tok_path), sdk.PUBLIC_SCOPES)

        if creds and creds.expired and creds.refresh_token:
            with self._refresh_lock_for(norm):
                with self._lock:
                    if tok_path.is_file():
                        creds = sdk.Credentials.from_authorized_user_file(str(tok_path), sdk.PUBLIC_SCOPES)
                if creds and creds.expired and creds.refresh_token:
                    with requests.Session() as sess:
                        if proxies:
                            sess.proxies.update(dict(proxies))
                        creds.refresh(sdk.GoogleAuthRequest(session=sess))
                    with self._lock:
                        _atomic_write_secret(tok_path, creds.to_json())
        if not creds or not creds.valid:
            raise RuntimeError(f"Google 账号授权已失效，请重新绑定: {canonical}")
        return canonical, creds

    def start_oauth(self, custom_oauth_config_path: str = "") -> dict[str, Any]:
        sdk = require_sdk()
        client_config = load_oauth_client_config(custom_oauth_config_path or self.oauth_config_path)
        flow = sdk.InstalledAppFlow.from_client_config(client_config, sdk.PUBLIC_SCOPES)
        flow.redirect_uri = sdk.REMOTE_REDIRECT_URI
        auth_url, _ = flow.authorization_url(prompt="select_account consent", token_usage="remote")
        session_id = secrets.token_hex(16)
        with self._lock:
            self._prune_pending_locked()
            self._pending_oauth[session_id] = {
                "client_config": client_config,
                "code_verifier": getattr(flow, "code_verifier", None),
                "created_at": time.time(),
                "expires_at": time.time() + OAUTH_SESSION_TTL_SECONDS,
            }
        return {
            "ok": True,
            "session_id": session_id,
            "authorize_url": auth_url,
            "expires_in_seconds": OAUTH_SESSION_TTL_SECONDS,
        }

    def finish_oauth(
        self,
        session_id: str,
        code_or_url: str,
        *,
        proxies: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        sdk = require_sdk()
        sid = str(session_id or "").strip()
        if not sid:
            raise ValueError("缺少 OAuth 授权会话 ID，请重新点击「打开 Google 授权」")
        code = _extract_oauth_code(code_or_url)
        with self._lock:
            self._prune_pending_locked()
            pending = self._pending_oauth.get(sid)
        if not pending:
            raise ValueError("OAuth 授权会话已过期，请重新生成授权链接")

        client_config = pending["client_config"]
        flow = sdk.InstalledAppFlow.from_client_config(client_config, sdk.PUBLIC_SCOPES)
        flow.redirect_uri = sdk.REMOTE_REDIRECT_URI
        if pending.get("code_verifier"):
            flow.code_verifier = pending["code_verifier"]
        if proxies and getattr(flow, "oauth2session", None) is not None:
            flow.oauth2session.proxies.update(dict(proxies))

        try:
            with relax_oauth_token_scope():
                flow.fetch_token(code=code)
        except Exception as exc:
            raise _format_oauth_exchange_error(exc) from exc
        creds = flow.credentials
        oauth_token = getattr(getattr(flow, "oauth2session", None), "token", None)
        granted_raw = getattr(creds, "granted_scopes", None)
        if not granted_raw and isinstance(oauth_token, dict):
            granted_raw = oauth_token.get("scope")
        granted_scopes = _normalize_granted_scopes(granted_raw)
        if granted_scopes and _COLABORATORY_SCOPE not in granted_scopes:
            raise ValueError(
                "Google 授权页未勾选 Colab (colaboratory) 核心权限，请重新点击「绑定 Google 账号」并在授权页勾选全部权限后再提交"
            )

        email = ""
        userinfo_exc: requests.exceptions.RequestException | None = None
        try:
            email = _fetch_userinfo_email(getattr(creds, "token", "") or "", proxies=proxies)
        except requests.exceptions.RequestException as exc:
            userinfo_exc = exc
        if not email:
            id_tok = getattr(creds, "id_token", "") or (
                oauth_token.get("id_token") if isinstance(oauth_token, dict) else ""
            )
            email = _extract_email_from_id_token(id_tok)
        if not email:
            if userinfo_exc is not None:
                raise _format_oauth_exchange_error(userinfo_exc) from userinfo_exc
            raise RuntimeError("授权成功但未获取到 Google 账号邮箱，请检查网络连接后重试")

        snapshot: dict[str, Any] = {}
        try:
            snapshot = self._probe_credentials(creds, proxies=proxies)
        except Exception as exc:
            snapshot = {"status_ok": False, "error": str(exc)[:300]}

        canonical = self.save_account_token(
            email,
            creds.to_json(),
            paid_balance=snapshot.get("paid_balance"),
            burn_rate_hourly=snapshot.get("burn_rate_hourly"),
            active_assignments=snapshot.get("active_assignments"),
            accelerators=snapshot.get("accelerators"),
            status_ok=snapshot.get("status_ok", True),
            error=snapshot.get("error"),
            set_active=True,
        )
        with self._lock:
            self._pending_oauth.pop(sid, None)
        return {
            "ok": True,
            "email": canonical,
            "accounts": self.list_accounts(),
        }

    @staticmethod
    def _probe_credentials(creds: Any, *, proxies: dict[str, str] | None = None) -> dict[str, Any]:
        client = build_colab_client(creds, proxies=proxies)
        info = client.get_consumption_user_info()
        try:
            assignments = client.list_assignments()
        except Exception:
            assignments = []
        accels = [
            a.accelerator.value
            for a in assignments
            if getattr(a, "accelerator", None) is not None
        ]
        vms = max(int(getattr(info, "assignments_count", 0) or 0), len(assignments))
        return {
            "paid_balance": round(float(info.paid_compute_units_balance), 2),
            "burn_rate_hourly": round(float(info.consumption_rate_hourly), 2),
            "active_assignments": vms,
            "accelerators": accels,
            "status_ok": True,
            "error": None,
        }

    def probe_account_live(self, email: str, *, proxies: dict[str, str] | None = None) -> dict[str, Any]:
        canonical = str(email or "").strip()
        try:
            canonical, creds = self.load_credentials(canonical, proxies=proxies)
            res = self._probe_credentials(creds, proxies=proxies)
            res["email"] = canonical
            return res
        except Exception as exc:
            return {
                "email": canonical,
                "status_ok": False,
                "error": str(exc)[:300],
            }

    def probe_all_accounts_live(self, *, proxies: dict[str, str] | None = None) -> dict[str, Any]:
        accounts = self.list_accounts()
        active_email = self.get_active_email()
        if not accounts:
            return {
                "ok": True,
                "active_email": "",
                "accounts": [],
                "total_active_vms": 0,
                "total_burn_rate_hourly": 0.0,
                "total_paid_balance": 0.0,
                "checked_at": round(time.time(), 3),
            }

        results_by_norm: dict[str, dict[str, Any]] = {}
        with ThreadPoolExecutor(max_workers=min(6, max(1, len(accounts)))) as pool:
            fut_map = {
                pool.submit(self.probe_account_live, item["email"], proxies=proxies): item["email"].lower()
                for item in accounts
            }
            for fut in as_completed(fut_map):
                norm = fut_map[fut]
                try:
                    results_by_norm[norm] = fut.result()
                except Exception as exc:
                    results_by_norm[norm] = {"status_ok": False, "error": str(exc)[:300]}

        now_ts = round(time.time(), 3)
        with self._lock:
            idx = self._load_index_locked()
            accounts_map = idx["accounts"]
            for norm, res in results_by_norm.items():
                meta = accounts_map.get(norm)
                if not isinstance(meta, dict):
                    continue
                meta["updated_at"] = now_ts
                meta["status_ok"] = bool(res.get("status_ok"))
                meta["error"] = res.get("error")
                if res.get("status_ok"):
                    meta["paid_balance"] = res.get("paid_balance")
                    meta["burn_rate_hourly"] = res.get("burn_rate_hourly")
                    meta["active_assignments"] = res.get("active_assignments")
                    meta["accelerators"] = list(res.get("accelerators") or [])
            self._save_index_locked(idx)

        updated_accounts = self.list_accounts()
        return {
            "ok": True,
            "active_email": active_email,
            "accounts": updated_accounts,
            "total_active_vms": sum(int(a.get("active_assignments") or 0) for a in updated_accounts),
            "total_burn_rate_hourly": round(sum(float(a.get("burn_rate_hourly") or 0.0) for a in updated_accounts), 2),
            "total_paid_balance": round(sum(float(a.get("paid_balance") or 0.0) for a in updated_accounts), 2),
            "checked_at": now_ts,
        }

    def update_account_snapshot(self, email: str, snapshot: dict[str, Any]) -> None:
        norm = str(email or "").strip().lower()
        if not norm or not isinstance(snapshot, dict):
            return
        with self._lock:
            idx = self._load_index_locked()
            meta = idx["accounts"].get(norm)
            if not isinstance(meta, dict):
                return
            for key in ("paid_balance", "burn_rate_hourly", "active_assignments", "accelerators", "status_ok", "error"):
                if key in snapshot:
                    meta[key] = list(snapshot[key]) if key == "accelerators" and isinstance(snapshot[key], list) else snapshot[key]
            meta["updated_at"] = round(time.time(), 3)
            self._save_index_locked(idx)

    def import_local_colab_cli_accounts(
        self,
        source_root: Path | str | None = None,
        *,
        proxies: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Read-only import from ~/.config/colab-cli/ into CanvasHub's isolated vault."""
        sdk = require_sdk()
        root = Path(source_root).expanduser() if source_root else (Path.home() / ".config" / "colab-cli")
        if not root.is_dir():
            return {
                "ok": True,
                "imported_count": 0,
                "imported_emails": [],
                "skipped_count": 0,
                "accounts": self.list_accounts(),
                "message": "本机未发现 ~/.config/colab-cli 账号目录",
            }

        candidates: list[tuple[str, Path, dict[str, Any] | None]] = []
        accounts_dir = root / "accounts"
        preferred_active = ""
        index_file = accounts_dir / "index.json"
        seen_paths: set[str] = set()

        if index_file.is_file():
            try:
                raw_idx = json.loads(index_file.read_text(encoding="utf-8"))
                if isinstance(raw_idx, dict):
                    preferred_active = str(raw_idx.get("active_email") or "").strip().lower()
                    for norm, meta in (raw_idx.get("accounts") or {}).items():
                        if not isinstance(meta, dict):
                            continue
                        tok_file = str(meta.get("token_file") or _account_token_filename(norm)).strip()
                        tok_path = accounts_dir / tok_file
                        if tok_path.is_file():
                            key = str(tok_path.resolve())
                            seen_paths.add(key)
                            candidates.append((str(meta.get("email") or "").strip(), tok_path, meta))
            except Exception:
                pass

        if accounts_dir.is_dir():
            for path in sorted(accounts_dir.glob("*.json")):
                name = path.name
                if name == "index.json" or name.endswith(("_profile.json", "_sessions.json")):
                    continue
                key = str(path.resolve())
                if key in seen_paths:
                    continue
                seen_paths.add(key)
                hint_email = ""
                prof = accounts_dir / f"{path.stem}_profile.json"
                if prof.is_file():
                    try:
                        hint_email = str(json.loads(prof.read_text(encoding="utf-8")).get("email") or "").strip()
                    except Exception:
                        hint_email = ""
                candidates.append((hint_email, path, None))

        root_token = root / "token.json"
        if root_token.is_file():
            key = str(root_token.resolve())
            if key not in seen_paths:
                hint_email = ""
                root_prof = root / "account_profile.json"
                if root_prof.is_file():
                    try:
                        hint_email = str(json.loads(root_prof.read_text(encoding="utf-8")).get("email") or "").strip()
                    except Exception:
                        hint_email = ""
                candidates.append((hint_email, root_token, None))

        imported: list[str] = []
        skipped = 0
        seen_emails: set[str] = set()
        had_active_before = bool(self.get_active_email())

        for hint_email, tok_path, meta in candidates:
            try:
                raw_tok = json.loads(tok_path.read_text(encoding="utf-8"))
                if not isinstance(raw_tok, dict) or not (raw_tok.get("refresh_token") or raw_tok.get("token")):
                    skipped += 1
                    continue
                creds = sdk.Credentials.from_authorized_user_info(raw_tok, sdk.PUBLIC_SCOPES)
                if creds and creds.expired and creds.refresh_token:
                    sess = requests.Session()
                    if proxies:
                        sess.proxies.update(dict(proxies))
                    creds.refresh(sdk.GoogleAuthRequest(session=sess))
                email = str(hint_email or "").strip()
                if not email and getattr(creds, "token", None):
                    email = _fetch_userinfo_email(creds.token, proxies=proxies)
                if not email or email.lower() in seen_emails:
                    skipped += 1
                    continue
                seen_emails.add(email.lower())
                set_active = (not had_active_before and (
                    (preferred_active and email.lower() == preferred_active) or len(imported) == 0
                ))
                self.save_account_token(
                    email,
                    creds.to_json(),
                    paid_balance=meta.get("paid_balance") if isinstance(meta, dict) else None,
                    burn_rate_hourly=meta.get("burn_rate_hourly") if isinstance(meta, dict) else None,
                    active_assignments=meta.get("active_assignments") if isinstance(meta, dict) else None,
                    accelerators=meta.get("accelerators") if isinstance(meta, dict) else None,
                    status_ok=meta.get("status_ok", True) if isinstance(meta, dict) else True,
                    error=meta.get("error") if isinstance(meta, dict) else None,
                    set_active=set_active,
                )
                imported.append(email)
            except Exception:
                skipped += 1

        if sdk_availability()["available"] and imported:
            try:
                self.probe_all_accounts_live(proxies=proxies)
            except Exception:
                pass

        return {
            "ok": True,
            "imported_count": len(imported),
            "imported_emails": imported,
            "skipped_count": skipped,
            "accounts": self.list_accounts(),
        }

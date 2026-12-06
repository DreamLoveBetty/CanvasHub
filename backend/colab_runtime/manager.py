"""Lifecycle orchestrator for CanvasHub-managed Google Colab GPU runtimes."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import threading
import time
from typing import Any, Callable
import uuid

import requests

from .accounts import ColabAccountVault, _atomic_write_secret
from .deployer import (
    ensure_server_assets,
    generate_management_password,
    recover_running_tunnel,
    upload_and_start_server,
    wait_for_runtime_ready,
)
from .keepalive import ColabKeepaliveWorker
from .sdk import build_colab_client, require_sdk, sdk_availability, single_shot_assign_mode


VALID_GPUS = ("G4", "H100", "A100", "L4", "T4")
_GPU_LABELS = {
    "G4": "G4 (RTX PRO 6000 · 96GB)",
    "H100": "H100 (80GB)",
    "A100": "A100 (40/80GB)",
    "L4": "L4 (24GB)",
    "T4": "T4 (16GB)",
}


def normalize_gpu_type(gpu: Any) -> str:
    raw = str(gpu or "G4").strip().upper()
    return raw if raw in VALID_GPUS else "G4"


def _resolve_idle_timeout_minutes(cfg: dict[str, Any] | None, fallback: int = 20) -> int:
    safe_fallback = max(0, min(720, int(fallback)))
    if not isinstance(cfg, dict):
        return safe_fallback
    raw = cfg.get("idle_timeout_minutes")
    if raw is None or raw == "":
        return safe_fallback
    try:
        return max(0, min(720, int(raw)))
    except (TypeError, ValueError):
        return safe_fallback


def _candidate_shapes(sdk: Any, accel: Any) -> list[Any]:
    if accel in {sdk.Accelerator.G4, sdk.Accelerator.A100, sdk.Accelerator.H100}:
        return [sdk.Shape.HIGH_RAM, sdk.Shape.STANDARD, None]
    if accel == sdk.Accelerator.L4:
        return [None]
    return [sdk.Shape.STANDARD, None]


def _session_from_assignment(sdk: Any, assignment: Any, *, name: str = "canvashub", existing: Any = None) -> Any:
    return sdk.SessionState(
        name=name,
        token=assignment.runtime_proxy_info.token,
        url=assignment.runtime_proxy_info.url,
        endpoint=assignment.endpoint,
        token_expires_at=assignment.runtime_proxy_info.expires_at(),
        kernel_id=getattr(existing, "kernel_id", None),
        session_id=getattr(existing, "session_id", None) or uuid.uuid4().hex,
        variant=sdk.Variant.GPU.value,
        accelerator=assignment.accelerator.value,
        machine_shape=(
            sdk.Shape.HIGH_RAM.name
            if assignment.machine_shape == sdk.Shape.HIGH_RAM
            else sdk.Shape.STANDARD.name
        ),
    )


def _unassign_and_wait_release(client: Any, endpoints: list[str], *, wait_s: float = 8.0) -> int:
    unique: list[str] = []
    seen: set[str] = set()
    for ep in endpoints:
        clean = str(ep or "").strip()
        if clean and clean not in seen:
            seen.add(clean)
            unique.append(clean)
    if not unique:
        return 0
    stopped = 0
    for ep in unique:
        try:
            client.unassign(ep)
            stopped += 1
        except Exception:
            pass
    if wait_s > 0:
        target = set(unique)
        deadline = time.monotonic() + wait_s
        while time.monotonic() < deadline:
            try:
                remaining = {a.endpoint for a in client.list_assignments() if getattr(a, "endpoint", None)}
                if not (remaining & target):
                    break
            except Exception:
                break
            time.sleep(min(1.5, max(0.05, deadline - time.monotonic())))
    return stopped


class ColabRuntimeManager:
    """Own Google Colab OAuth vault, GPU provisioning, keepalive, and idle protection."""

    def __init__(
        self,
        app_data_dir: Path | str,
        *,
        get_config: Callable[[], dict[str, Any]] = lambda: {},
        get_proxies: Callable[[], dict[str, str] | None] = lambda: None,
        is_busy: Callable[[], bool] = lambda: False,
        oauth_config_path: str = "",
    ):
        root = Path(app_data_dir)
        self.state_dir = root / "data" / "colab_runtime"
        self.cache_dir = root / "components" / "colab-runtime" / "server"
        self.session_path = self.state_dir / "session.json"
        self.get_config = get_config
        self.get_proxies = get_proxies
        self.is_busy = is_busy
        self.vault = ColabAccountVault(self.state_dir, oauth_config_path=oauth_config_path)

        self._lock = threading.RLock()
        self._session_epoch = 0
        self._keepalive: ColabKeepaliveWorker | None = None
        self._keepalive_session_state: Any = None
        self._last_activity = time.monotonic()

        self._wake_thread: threading.Thread | None = None
        self._wake_cancel: threading.Event | None = None
        self._wake_state: dict[str, Any] = {
            "waking": False,
            "wake_id": "",
            "phase": "idle",
            "message": "",
            "gpu": "",
            "account": "",
            "race_accounts": False,
            "started_at": 0.0,
            "finished_at": 0.0,
            "error": "",
            "logs": [],
        }
        self._last_runtime_log_key: str = ""

    def _effective_proxies(self) -> dict[str, str] | None:
        raw = self.get_proxies() if callable(self.get_proxies) else None
        return dict(raw) if raw else None

    def _load_session_record(self) -> dict[str, Any]:
        with self._lock:
            if not self.session_path.is_file():
                return {}
            try:
                data = json.loads(self.session_path.read_text(encoding="utf-8"))
            except Exception:
                return {}
            return data if isinstance(data, dict) else {}

    def _save_session_record(self, record: dict[str, Any]) -> None:
        with self._lock:
            self.state_dir.mkdir(parents=True, exist_ok=True)
            try:
                os.chmod(self.state_dir, 0o700)
            except OSError:
                pass
            _atomic_write_secret(self.session_path, json.dumps(record, ensure_ascii=False, indent=2) + "\n")

    def touch_activity(self) -> None:
        with self._lock:
            self._last_activity = time.monotonic()

    def _append_log(self, line: str) -> None:
        text = str(line or "").strip()
        if not text:
            return
        stamp = time.strftime("%H:%M:%S")
        with self._lock:
            logs = list(self._wake_state.get("logs") or [])
            logs.append(f"[{stamp}] {text}")
            if len(logs) > 160:
                logs = logs[-160:]
            self._wake_state["logs"] = logs
            self._wake_state["message"] = text
            self._last_runtime_log_key = ""

    def append_runtime_log(self, line: str, *, deduplicate: bool = True, replace_key: str = "") -> bool:
        """Append an operational log line (e.g. model download/load progress) without altering wake banner."""
        text = str(line or "").strip()
        if not text:
            return False
        key = str(replace_key or "").strip()
        stamp = time.strftime("%H:%M:%S")
        with self._lock:
            logs = list(self._wake_state.get("logs") or [])
            if key and logs and self._last_runtime_log_key == key:
                last_body = re.sub(r"^\[\d{2}:\d{2}:\d{2}\]\s*", "", str(logs[-1] or ""))
                if deduplicate and last_body == text:
                    return False
                logs[-1] = f"[{stamp}] {text}"
                self._wake_state["logs"] = logs
                return True
            if deduplicate and logs:
                last_body = re.sub(r"^\[\d{2}:\d{2}:\d{2}\]\s*", "", str(logs[-1] or ""))
                if last_body == text:
                    return False
            logs.append(f"[{stamp}] {text}")
            if len(logs) > 160:
                logs = logs[-160:]
            self._wake_state["logs"] = logs
            self._last_runtime_log_key = key
        return True

    def _stop_keepalive(self) -> None:
        with self._lock:
            worker = self._keepalive
            self._keepalive = None
            self._keepalive_session_state = None
        if worker is not None:
            worker.stop(timeout=2.0)

    def _start_keepalive(self, email: str, session_state: Any, *, expected_epoch: int | None = None) -> None:
        with self._lock:
            if expected_epoch is not None and self._session_epoch != expected_epoch:
                return
            epoch = self._session_epoch
        self._stop_keepalive()
        with self._lock:
            if self._session_epoch != epoch:
                return
        proxies_fn = self._effective_proxies
        cfg_fn = self.get_config
        endpoint = str(getattr(session_state, "endpoint", "") or "").strip()
        worker_holder: list[ColabKeepaliveWorker] = []

        def _get_idle_minutes() -> int:
            return _resolve_idle_timeout_minutes(cfg_fn(), 20)

        def _on_telemetry(payload: dict[str, Any]) -> None:
            self.vault.update_account_snapshot(payload.get("email") or email, payload)

        def _on_idle_timeout() -> None:
            with self._lock:
                if self._session_epoch != epoch:
                    return
            self._append_log("达到闲置超时阈值，正在自动释放 Colab 实例防止消耗额度...")
            try:
                self.stop_runtime(scope="current", account=email)
            except Exception as exc:
                self._append_log(f"自动释放实例异常: {exc}")

        def _on_remote_gone() -> None:
            with self._lock:
                if self._session_epoch != epoch:
                    return
                rec = self._load_session_record()
                rec_ep = str(rec.get("endpoint") or "").strip()
                if endpoint and rec_ep and rec_ep != endpoint:
                    return
                if not rec.get("sleeping"):
                    rec.update({
                        "sleeping": True,
                        "url": "",
                        "password": "",
                        "updated_at": round(time.time(), 3),
                    })
                    self._save_session_record(rec)
                if worker_holder and self._keepalive is worker_holder[0]:
                    self._keepalive = None
                    self._keepalive_session_state = None
            self._append_log("检测到云端 Colab 实例已被回收，已切换为休眠状态")
            self.vault.update_account_snapshot(email, {"active_assignments": 0, "burn_rate_hourly": 0.0, "accelerators": []})

        worker = ColabKeepaliveWorker(
            email=email,
            session_state=session_state,
            load_credentials=lambda em: self.vault.load_credentials(em, proxies=proxies_fn()),
            get_proxies=proxies_fn,
            get_idle_timeout_minutes=_get_idle_minutes,
            get_last_activity=lambda: self._last_activity,
            is_busy=self.is_busy,
            on_telemetry=_on_telemetry,
            on_idle_timeout=_on_idle_timeout,
            on_remote_gone=_on_remote_gone,
        )
        worker_holder.append(worker)
        with self._lock:
            if self._session_epoch != epoch:
                return
            self._keepalive = worker
            self._keepalive_session_state = session_state
            self._last_activity = time.monotonic()
        worker.start()

    def active_connection_config(self) -> dict[str, Any] | None:
        """Internal-only helper returning active tunnel URL + management password."""
        rec = self._load_session_record()
        if rec.get("sleeping") is True:
            return None
        url = str(rec.get("url") or "").strip().rstrip("/")
        password = str(rec.get("password") or "").strip()
        if not url.startswith(("http://", "https://")) or not password:
            return None
        return {
            "url": url,
            "password": password,
            "account": str(rec.get("account") or "").strip(),
            "gpu": str(rec.get("gpu") or "").strip(),
            "endpoint": str(rec.get("endpoint") or "").strip(),
        }

    def start_oauth(self) -> dict[str, Any]:
        return self.vault.start_oauth()

    def finish_oauth(self, session_id: str, code_or_url: str) -> dict[str, Any]:
        return self.vault.finish_oauth(session_id, code_or_url, proxies=self._effective_proxies())

    def switch_account(self, email: str) -> dict[str, Any]:
        canonical = self.vault.switch_account(email)
        return {"ok": True, "active_email": canonical, "accounts": self.vault.list_accounts()}

    def delete_account(self, email: str) -> dict[str, Any]:
        should_stop = False
        with self._lock:
            rec = self._load_session_record()
            if not rec.get("sleeping") and str(rec.get("account") or "").strip().lower() == str(email or "").strip().lower():
                self._session_epoch += 1
                should_stop = True
                rec.update({"sleeping": True, "url": "", "password": "", "updated_at": round(time.time(), 3)})
                self._save_session_record(rec)
        if should_stop:
            self._stop_keepalive()
        active = self.vault.remove_account(email)
        return {"ok": True, "active_email": active, "accounts": self.vault.list_accounts()}

    def import_local_accounts(self) -> dict[str, Any]:
        return self.vault.import_local_colab_cli_accounts(proxies=self._effective_proxies())

    def _allocate_single_account(
        self,
        email: str,
        gpu_type: str,
        *,
        persistent: bool,
        retry_interval: float,
        cancel_event: threading.Event,
        log_prefix: str = "",
        on_allocated: Callable[[Any, str, bool], None] | None = None,
    ) -> tuple[str, Any, Any]:
        sdk = require_sdk()
        proxies = self._effective_proxies()
        canonical, creds = self.vault.load_credentials(email, proxies=proxies)
        client = build_colab_client(creds, proxies=proxies)
        accel = sdk.Accelerator[normalize_gpu_type(gpu_type)]
        gpu_desc = _GPU_LABELS.get(accel.value, accel.value)

        self._append_log(f"{log_prefix}正在检查账号 {canonical} 已有的 Colab 实例...")
        assignments = client.list_assignments()
        matching = [a for a in assignments if a.accelerator == accel]
        others = [a for a in assignments if a.accelerator != accel]
        dead_matching: list[str] = []

        for a in matching:
            if cancel_event.is_set():
                raise RuntimeError("已取消唤醒")
            cand = _session_from_assignment(sdk, a)
            self._append_log(f"{log_prefix}发现已有 {accel.value} 实例 ({a.endpoint[:14]}...)，正在检测内核连通性...")
            if wait_for_runtime_ready(cand.url, cand.token, timeout_s=18.0, proxies=proxies, cancel_event=cancel_event):
                extras = dead_matching + [x.endpoint for x in matching if x.endpoint != cand.endpoint] + [
                    x.endpoint for x in others if x.endpoint
                ]
                if extras:
                    _unassign_and_wait_release(client, extras, wait_s=5.0)
                if on_allocated:
                    on_allocated(client, cand.endpoint, False)
                return canonical, client, cand
            dead_matching.append(a.endpoint)

        release_eps = dead_matching + [a.endpoint for a in others if a.endpoint]
        if release_eps:
            self._append_log(f"{log_prefix}正在释放旧实例并等待配额释放，以切换为 {gpu_desc}...")
            _unassign_and_wait_release(client, release_eps, wait_s=8.0)

        shapes = _candidate_shapes(sdk, accel)
        rejected_400_shapes: set[Any] = set()
        max_attempts = 3
        retry_delays = [6.0, 10.0]
        round_num = 1
        last_err_tag = "HTTP 503"
        chosen_shape = shapes[0]
        assigned_res: Any = None

        while not cancel_event.is_set():
            nbh_by_shape = {sh: uuid.uuid4() for sh in shapes}
            attempt = 0
            shape_idx = 0
            cleaned_412 = False

            while attempt < max_attempts and not cancel_event.is_set():
                valid_shapes = [sh for sh in shapes if sh not in rejected_400_shapes] or [None]
                chosen_shape = valid_shapes[shape_idx % len(valid_shapes)]
                nbh = nbh_by_shape.setdefault(chosen_shape, uuid.uuid4())
                try:
                    self._append_log(f"{log_prefix}第 {round_num} 轮第 {attempt + 1}/{max_attempts} 次申请 {gpu_desc}...")
                    with single_shot_assign_mode():
                        assigned_res = client.assign(nbh, variant=sdk.Variant.GPU, accelerator=accel, shape=chosen_shape)
                    break
                except sdk.TooManyAssignmentsError as quota_err:
                    for a in client.list_assignments():
                        if a.accelerator == accel:
                            adopted = _session_from_assignment(sdk, a)
                            if on_allocated:
                                on_allocated(client, adopted.endpoint, False)
                            return canonical, client, adopted
                    if not cleaned_412:
                        cleaned_412 = True
                        lingering = [a.endpoint for a in client.list_assignments() if a.endpoint]
                        if lingering:
                            self._append_log(f"{log_prefix}清理残留实例占用的配额后重试...")
                            _unassign_and_wait_release(client, lingering, wait_s=8.0)
                            continue
                    last_err_tag = "HTTP 412 配额占满"
                    attempt += 1
                    if attempt < max_attempts:
                        if cancel_event.wait(retry_delays[min(attempt - 1, len(retry_delays) - 1)]):
                            raise RuntimeError("已取消唤醒")
                        continue
                    if not persistent:
                        raise RuntimeError(
                            f"Colab 拒绝分配 {gpu_desc}（HTTP 412）：并发实例配额已满或触发高配限流"
                        ) from quota_err
                except (sdk.ColabRequestError, requests.exceptions.RequestException) as req_err:
                    status = sdk.get_status_code(req_err) if isinstance(req_err, sdk.ColabRequestError) else None
                    try:
                        for a in client.list_assignments():
                            if a.accelerator == accel:
                                adopted = _session_from_assignment(sdk, a)
                                if on_allocated:
                                    on_allocated(client, adopted.endpoint, False)
                                return canonical, client, adopted
                    except Exception:
                        pass
                    if status == 400 and chosen_shape is not None and None not in rejected_400_shapes:
                        rejected_400_shapes.add(chosen_shape)
                        shape_idx = 0
                        continue
                    if status == 400:
                        raise RuntimeError(
                            f"Colab 拒绝分配 {gpu_desc}（HTTP 400）：账号等级可能不支持该机型或 CU 余额不足"
                        ) from req_err
                    retryable = isinstance(req_err, requests.exceptions.RequestException) or status in (429, 500, 502, 503, 504)
                    if not retryable:
                        raise
                    last_err_tag = f"HTTP {status}" if status else type(req_err).__name__
                    attempt += 1
                    shape_idx += 1
                    if attempt >= max_attempts:
                        break
                    delay = retry_delays[min(attempt - 1, len(retry_delays) - 1)]
                    self._append_log(f"{log_prefix}算力池繁忙（{last_err_tag}），{int(delay)}s 后重试...")
                    if cancel_event.wait(delay):
                        raise RuntimeError("已取消唤醒")

            if assigned_res is not None:
                break
            if cancel_event.is_set():
                raise RuntimeError("已取消唤醒")
            if not persistent:
                break
            wait_s = max(5.0, float(retry_interval or 60.0))
            self._append_log(f"{log_prefix}第 {round_num} 轮未分到 {gpu_desc}（{last_err_tag}），{int(wait_s)}s 后开始下一轮...")
            if cancel_event.wait(wait_s):
                raise RuntimeError("已取消唤醒")
            try:
                for a in client.list_assignments():
                    if a.accelerator == accel:
                        adopted = _session_from_assignment(sdk, a)
                        if on_allocated:
                            on_allocated(client, adopted.endpoint, False)
                        return canonical, client, adopted
            except Exception:
                pass
            round_num += 1

        if cancel_event.is_set():
            raise RuntimeError("已取消唤醒")
        if assigned_res is None:
            raise RuntimeError(f"Colab {gpu_desc} 算力池当前库存不足（{last_err_tag}）")

        token = assigned_res.runtime_proxy_info.token
        url = assigned_res.runtime_proxy_info.url
        endpoint = assigned_res.endpoint
        exp = assigned_res.runtime_proxy_info.expires_at()
        session_state = sdk.SessionState(
            name="canvashub",
            token=token,
            url=url,
            endpoint=endpoint,
            token_expires_at=exp,
            session_id=uuid.uuid4().hex,
            variant=sdk.Variant.GPU.value,
            accelerator=accel.value,
            machine_shape=sdk.Shape.HIGH_RAM.name if chosen_shape == sdk.Shape.HIGH_RAM else sdk.Shape.STANDARD.name,
        )
        if on_allocated:
            on_allocated(client, session_state.endpoint, True)
        self._append_log(f"{log_prefix}已分配 {accel.value} 云端虚拟机，正在等待容器内核就绪...")
        wait_for_runtime_ready(session_state.url, session_state.token, timeout_s=50.0, proxies=proxies, cancel_event=cancel_event)
        return canonical, client, session_state

    def _race_multi_accounts(
        self,
        accounts: list[str],
        gpu_type: str,
        *,
        persistent: bool,
        retry_interval: float,
        cancel_event: threading.Event,
        on_allocated: Callable[[Any, str, bool], None] | None = None,
    ) -> tuple[str, Any, Any]:
        self._append_log(f"启动多账号并发竞速抢卡（{gpu_type}，共 {len(accounts)} 个账号）...")
        race_lock = threading.Lock()
        loser_stop = threading.Event()
        winner_box: dict[str, Any] = {}
        errors: dict[str, str] = {}

        def _worker(email: str) -> None:
            local_cancel = threading.Event()

            def _watch_cancel() -> None:
                while not local_cancel.is_set():
                    if cancel_event.is_set() or loser_stop.is_set():
                        local_cancel.set()
                        return
                    time.sleep(0.2)

            watcher = threading.Thread(target=_watch_cancel, daemon=True)
            watcher.start()
            allocated_info: list[tuple[Any, str, bool]] = []
            try:
                canonical, client, sess = self._allocate_single_account(
                    email,
                    gpu_type,
                    persistent=persistent,
                    retry_interval=retry_interval,
                    cancel_event=local_cancel,
                    log_prefix=f"[{email}] ",
                    on_allocated=lambda cl, ep, is_new: allocated_info.append((cl, ep, is_new)),
                )
                won = False
                with race_lock:
                    if not cancel_event.is_set() and not winner_box:
                        winner_box["result"] = (canonical, client, sess, list(allocated_info))
                        won = True
                        loser_stop.set()
                if won:
                    self._append_log(f"账号 {canonical} 率先分配到 {gpu_type}，正在中止其余账号并发请求...")
                else:
                    # Clean up duplicate newly allocated VM immediately so no double CU burn occurs.
                    for alloc_client, ep, is_new in allocated_info:
                        if is_new and ep:
                            self._append_log(f"[{canonical}] 清理竞速并发多余实例 ({ep[:12]}...)...")
                            _unassign_and_wait_release(alloc_client, [ep], wait_s=5.0)
            except Exception as exc:
                for alloc_client, ep, is_new in allocated_info:
                    if is_new and ep:
                        try:
                            _unassign_and_wait_release(alloc_client, [ep], wait_s=5.0)
                        except Exception:
                            pass
                errors[email] = str(exc)
            finally:
                local_cancel.set()

        threads = [threading.Thread(target=_worker, args=(em,), daemon=True) for em in accounts]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        if "result" in winner_box:
            canonical, client, sess, winner_alloc = winner_box["result"]
            if cancel_event.is_set():
                for alloc_client, ep, is_new in winner_alloc:
                    if is_new and ep:
                        self._append_log(f"[{canonical}] 唤醒已取消，释放新分配实例 ({ep[:12]}...)...")
                        _unassign_and_wait_release(alloc_client, [ep], wait_s=5.0)
                raise RuntimeError("已取消唤醒")
            if on_allocated:
                for alloc_client, ep, is_new in winner_alloc:
                    on_allocated(alloc_client, ep, is_new)
            try:
                self.vault.switch_account(canonical)
            except Exception:
                pass
            return canonical, client, sess
        if cancel_event.is_set():
            raise RuntimeError("已取消唤醒")
        summary = "; ".join(f"{em}: {msg}" for em, msg in errors.items()) or "所有账号均未分配到 GPU"
        raise RuntimeError(summary)

    def start_wake(
        self,
        *,
        gpu: str = "",
        account: str = "",
        race_accounts: bool | None = None,
        persistent: bool | None = None,
        retry_interval: float = 60.0,
        idle_timeout_minutes: int | None = None,
    ) -> dict[str, Any]:
        require_sdk()
        cfg = self.get_config() or {}
        target_gpu = normalize_gpu_type(gpu or cfg.get("default_gpu") or "G4")
        use_persistent = bool(cfg.get("persistent_wake", True)) if persistent is None else bool(persistent)
        use_race = bool(cfg.get("race_accounts", False)) if race_accounts is None else bool(race_accounts)
        eff_idle = (
            _resolve_idle_timeout_minutes(cfg, 20)
            if idle_timeout_minutes is None
            else max(0, min(720, int(idle_timeout_minutes)))
        )

        accounts = self.vault.list_accounts()
        if not accounts:
            raise ValueError("尚未绑定任何 Google Colab 账号，请先授权绑定或导入本机账号")

        target_account = str(account or "").strip() or self.vault.get_active_email()
        if not target_account:
            target_account = str(accounts[0]["email"])

        with self._lock:
            if self._wake_state.get("waking"):
                return {"ok": True, "already_running": True, "wake": dict(self._wake_state)}
            self._session_epoch += 1
            wake_epoch = self._session_epoch
            cancel_event = threading.Event()
            wake_id = uuid.uuid4().hex[:12]
            self._wake_cancel = cancel_event
            self._wake_state = {
                "waking": True,
                "wake_id": wake_id,
                "phase": "allocating",
                "message": f"正在准备唤醒 {target_gpu} 实例...",
                "gpu": target_gpu,
                "account": target_account,
                "race_accounts": use_race,
                "started_at": round(time.time(), 3),
                "finished_at": 0.0,
                "error": "",
                "logs": [],
            }

        def _run_wake() -> None:
            allocated_target: dict[str, Any] = {"client": None, "endpoint": "", "is_new": False}
            session_saved = False

            def _record_allocated(alloc_client: Any, ep: str, is_new: bool) -> None:
                if ep:
                    allocated_target["client"] = alloc_client
                    allocated_target["endpoint"] = ep
                    allocated_target["is_new"] = bool(is_new)

            try:
                proxies = self._effective_proxies()
                custom_dir = str(cfg.get("server_bundle_dir") or "").strip()
                with self._lock:
                    self._wake_state["phase"] = "preparing_assets"
                assets = ensure_server_assets(
                    self.cache_dir,
                    custom_dir=custom_dir,
                    proxies=proxies,
                    on_log=self._append_log,
                )
                if cancel_event.is_set():
                    raise RuntimeError("已取消唤醒")

                with self._lock:
                    self._wake_state["phase"] = "allocating"

                chosen_account = target_account
                if use_race and not str(account or "").strip():
                    live = self.vault.probe_all_accounts_live(proxies=proxies)
                    idle_list = [
                        str(item["email"])
                        for item in (live.get("accounts") or [])
                        if item.get("status_ok") is not False and int(item.get("active_assignments") or 0) == 0
                    ]
                    if len(idle_list) >= 2:
                        canonical, _, session_state = self._race_multi_accounts(
                            idle_list,
                            target_gpu,
                            persistent=use_persistent,
                            retry_interval=retry_interval,
                            cancel_event=cancel_event,
                            on_allocated=_record_allocated,
                        )
                    else:
                        canonical, _, session_state = self._allocate_single_account(
                            chosen_account,
                            target_gpu,
                            persistent=use_persistent,
                            retry_interval=retry_interval,
                            cancel_event=cancel_event,
                            on_allocated=_record_allocated,
                        )
                else:
                    canonical, _, session_state = self._allocate_single_account(
                        chosen_account,
                        target_gpu,
                        persistent=use_persistent,
                        retry_interval=retry_interval,
                        cancel_event=cancel_event,
                        on_allocated=_record_allocated,
                    )

                if cancel_event.is_set():
                    raise RuntimeError("已取消唤醒")

                with self._lock:
                    self._wake_state["phase"] = "deploying"
                    self._wake_state["account"] = canonical

                management_password = generate_management_password()
                tunnel_url = upload_and_start_server(
                    session_state,
                    assets["app_py"],
                    assets["runtime_auth_py"],
                    management_password=management_password,
                    idle_timeout_minutes=eff_idle if eff_idle > 0 else None,
                    h3_image_lora_gdrive_id=str(cfg.get("h3_image_lora_gdrive_id") or "").strip(),
                    proxies=proxies,
                    cancel_event=cancel_event,
                    on_log=self._append_log,
                )
                if cancel_event.is_set():
                    raise RuntimeError("已取消唤醒")
                with self._lock:
                    if (
                        cancel_event.is_set()
                        or self._wake_cancel is not cancel_event
                        or self._session_epoch != wake_epoch
                    ):
                        raise RuntimeError("已取消唤醒")
                    self._save_session_record({
                        "account": canonical,
                        "gpu": session_state.accelerator,
                        "endpoint": session_state.endpoint,
                        "url": tunnel_url,
                        "password": management_password,
                        "sleeping": False,
                        "idle_timeout_minutes": eff_idle,
                        "kernel_id": getattr(session_state, "kernel_id", None) or "",
                        "session_id": getattr(session_state, "session_id", None) or "",
                        "updated_at": round(time.time(), 3),
                    })
                    session_saved = True
                self._start_keepalive(canonical, session_state, expected_epoch=wake_epoch)
                self._append_log(f"Colab {session_state.accelerator} 与推理隧道已就绪，画布可直接生成！")
                with self._lock:
                    if self._session_epoch == wake_epoch and self._wake_cancel is cancel_event:
                        self._wake_state["phase"] = "ready"
                        self._wake_state["waking"] = False
                        self._wake_state["finished_at"] = round(time.time(), 3)
            except Exception as exc:
                if (
                    not session_saved
                    and allocated_target["is_new"]
                    and allocated_target["client"] is not None
                    and allocated_target["endpoint"]
                ):
                    ep = allocated_target["endpoint"]
                    if cancel_event.is_set():
                        self._append_log(f"唤醒已取消，正在释放新分配的实例 ({ep[:12]}...)...")
                    else:
                        self._append_log(
                            f"云端部署/隧道启动失败，正在自动释放新分配的 {target_gpu} 实例 ({ep[:12]}...) 以防持续扣费..."
                        )
                    try:
                        _unassign_and_wait_release(allocated_target["client"], [ep], wait_s=8.0)
                    except Exception:
                        pass
                    active_acct = str(self._wake_state.get("account") or target_account).strip()
                    try:
                        self.vault.probe_all_accounts_live(proxies=self._effective_proxies())
                    except Exception:
                        if active_acct:
                            self.vault.update_account_snapshot(
                                active_acct,
                                {"active_assignments": 0, "burn_rate_hourly": 0.0, "accelerators": []},
                            )
                elif not cancel_event.is_set() and allocated_target["endpoint"]:
                    active_acct = str(self._wake_state.get("account") or target_account).strip()
                    self._append_log(
                        f"云端已有 {target_gpu} 实例保留运行，可点击「立即恢复连接」重试部署，或点击「关闭云端主机并释放实例」立即释放止损。"
                    )
                    try:
                        self.vault.probe_all_accounts_live(proxies=self._effective_proxies())
                    except Exception:
                        if active_acct:
                            self.vault.update_account_snapshot(
                                active_acct,
                                {"active_assignments": 1, "accelerators": [target_gpu]},
                            )
                msg = str(exc)[:400] or "唤醒 Colab 失败"
                self._append_log(f"唤醒失败: {msg}")
                with self._lock:
                    if self._wake_cancel is cancel_event:
                        self._wake_state["waking"] = False
                        self._wake_state["phase"] = "canceled" if cancel_event.is_set() else "failed"
                        self._wake_state["error"] = msg
                        self._wake_state["finished_at"] = round(time.time(), 3)

        t = threading.Thread(target=_run_wake, name=f"colab-wake-{wake_id}", daemon=True)
        with self._lock:
            self._wake_thread = t
        t.start()
        return {"ok": True, "wake": dict(self._wake_state)}

    def cancel_wake(self) -> dict[str, Any]:
        with self._lock:
            ev = self._wake_cancel
            if ev is not None:
                ev.set()
            waking = bool(self._wake_state.get("waking"))
            if waking:
                self._wake_state["phase"] = "canceling"
                self._wake_state["message"] = "正在取消 Colab 唤醒..."
        return {"ok": True, "waking": waking, "wake": dict(self._wake_state)}

    def recover_tunnel(self, *, account: str = "") -> dict[str, Any]:
        sdk = require_sdk()
        proxies = self._effective_proxies()
        cfg = self.get_config() or {}
        with self._lock:
            if self._wake_state.get("waking"):
                raise RuntimeError("正在唤醒 Colab 实例，请稍后再试或先取消唤醒")
            base_epoch = self._session_epoch
            rec = self._load_session_record()
        target_account = str(account or rec.get("account") or self.vault.get_active_email()).strip()
        if not target_account:
            raise ValueError("未找到可用的 Google 账号")

        canonical, creds = self.vault.load_credentials(target_account, proxies=proxies)
        client = build_colab_client(creds, proxies=proxies)
        assignments = client.list_assignments()
        fallback_idle = _resolve_idle_timeout_minutes(rec, 20)
        eff_idle = _resolve_idle_timeout_minutes(cfg, fallback_idle)
        if not assignments:
            with self._lock:
                if self._session_epoch != base_epoch or self._wake_state.get("waking"):
                    raise RuntimeError("Colab 会话状态已变更，已取消本次恢复写入")
            self._stop_keepalive()
            with self._lock:
                if self._session_epoch != base_epoch or self._wake_state.get("waking"):
                    raise RuntimeError("Colab 会话状态已变更，已取消本次恢复写入")
                self._save_session_record({
                    "account": canonical,
                    "gpu": "",
                    "endpoint": "",
                    "url": "",
                    "password": "",
                    "sleeping": True,
                    "idle_timeout_minutes": eff_idle,
                    "updated_at": round(time.time(), 3),
                })
            self.vault.update_account_snapshot(canonical, {"active_assignments": 0, "burn_rate_hourly": 0.0, "accelerators": []})
            return {"ok": True, "released": True, "message": "云端当前无运行中实例，已同步为休眠状态"}

        a = assignments[0]
        session_state = _session_from_assignment(sdk, a)
        if not wait_for_runtime_ready(session_state.url, session_state.token, timeout_s=18.0, proxies=proxies):
            raise RuntimeError("云端实例存在但容器 Jupyter 内核暂不可达，请稍后重试或释放清理")

        assets = ensure_server_assets(
            self.cache_dir,
            custom_dir=str(cfg.get("server_bundle_dir") or "").strip(),
            proxies=proxies,
            on_log=self._append_log,
        )
        stored_password = str(rec.get("password") or "") if str(rec.get("endpoint") or "") == a.endpoint else ""
        tunnel_url, active_password, reused = recover_running_tunnel(
            session_state,
            assets["app_py"],
            assets["runtime_auth_py"],
            stored_password=stored_password,
            new_password=generate_management_password(),
            idle_timeout_minutes=eff_idle if eff_idle > 0 else None,
            h3_image_lora_gdrive_id=str(cfg.get("h3_image_lora_gdrive_id") or "").strip(),
            proxies=proxies,
            on_log=self._append_log,
        )
        with self._lock:
            if self._session_epoch != base_epoch or self._wake_state.get("waking"):
                raise RuntimeError("Colab 会话状态已变更，已取消本次恢复写入")
            self._save_session_record({
                "account": canonical,
                "gpu": session_state.accelerator,
                "endpoint": session_state.endpoint,
                "url": tunnel_url,
                "password": active_password,
                "sleeping": False,
                "idle_timeout_minutes": eff_idle,
                "kernel_id": getattr(session_state, "kernel_id", None) or "",
                "session_id": getattr(session_state, "session_id", None) or "",
                "updated_at": round(time.time(), 3),
            })
        self._start_keepalive(canonical, session_state, expected_epoch=base_epoch)
        return {
            "ok": True,
            "released": False,
            "reused": reused,
            "account": canonical,
            "gpu": session_state.accelerator,
            "message": "已无损恢复 Colab 服务连接" if reused else "已无损重建隧道并恢复连接",
        }

    def stop_runtime(self, *, scope: str = "current", account: str = "") -> dict[str, Any]:
        require_sdk()
        with self._lock:
            self._session_epoch += 1
            stop_epoch = self._session_epoch
            ev = self._wake_cancel
            if ev is not None:
                ev.set()
            if self._wake_state.get("waking"):
                self._wake_state["phase"] = "canceling"
                self._wake_state["message"] = "正在取消 Colab 唤醒..."
            wake_thread = self._wake_thread
            rec = self._load_session_record()
        self._stop_keepalive()
        if wake_thread is not None and wake_thread is not threading.current_thread() and wake_thread.is_alive():
            wake_thread.join(timeout=5.0)
        proxies = self._effective_proxies()

        if scope == "all":
            target_emails = [item["email"] for item in self.vault.list_accounts()]
        else:
            chosen = str(account or rec.get("account") or self.vault.get_active_email()).strip()
            target_emails = [chosen] if chosen else []

        total_stopped = 0
        total_rate = 0.0
        last_balance: float | None = None
        total_active = 0
        for em in target_emails:
            try:
                canonical, creds = self.vault.load_credentials(em, proxies=proxies)
                client = build_colab_client(creds, proxies=proxies)
                assignments = client.list_assignments()
                eps = [a.endpoint for a in assignments if getattr(a, "endpoint", None)]
                if eps:
                    total_stopped += _unassign_and_wait_release(client, eps, wait_s=8.0)
                info = client.get_consumption_user_info()
                rate_val = round(float(info.consumption_rate_hourly), 2)
                bal_val = round(float(info.paid_compute_units_balance), 2)
                act_val = int(info.assignments_count)
                total_rate = round(total_rate + rate_val, 2)
                last_balance = bal_val if last_balance is None else round(last_balance + bal_val, 2)
                total_active += act_val
                self.vault.update_account_snapshot(
                    canonical,
                    {
                        "paid_balance": bal_val,
                        "burn_rate_hourly": rate_val,
                        "active_assignments": act_val,
                        "accelerators": [],
                        "status_ok": True,
                        "error": None,
                    },
                )
            except Exception as exc:
                self._append_log(f"释放账号 {em} 实例时遇到异常: {exc}")

        with self._lock:
            if self._session_epoch == stop_epoch:
                self._save_session_record({
                    "account": str(rec.get("account") or self.vault.get_active_email() or "").strip(),
                    "gpu": "",
                    "endpoint": "",
                    "url": "",
                    "password": "",
                    "sleeping": True,
                    "idle_timeout_minutes": rec.get("idle_timeout_minutes", 20),
                    "updated_at": round(time.time(), 3),
                })
        self._append_log(f"已释放云端实例（共停止 {total_stopped} 台），当前计费速率 {total_rate:.2f} CU/h")
        return {
            "ok": True,
            "stopped_count": total_stopped,
            "active_assignments": total_active,
            "burn_rate_hourly": total_rate,
            "paid_balance": last_balance,
            "message": f"已释放 Colab 云端实例（当前速率 {total_rate:.2f} CU/h）",
        }

    def startup_recover(self) -> None:
        """Probe previously active Colab session on startup without blocking HTTP listen."""
        if not sdk_availability()["available"]:
            return
        with self._lock:
            base_epoch = self._session_epoch
            rec = self._load_session_record()
            if not rec or rec.get("sleeping") is True or self._wake_state.get("waking"):
                return
        account = str(rec.get("account") or "").strip()
        endpoint = str(rec.get("endpoint") or "").strip()
        if not account or not endpoint:
            return

        def _probe() -> None:
            try:
                sdk = require_sdk()
                proxies = self._effective_proxies()
                canonical, creds = self.vault.load_credentials(account, proxies=proxies)
                client = build_colab_client(creds, proxies=proxies)
                assignments = client.list_assignments()
                matched = next((a for a in assignments if a.endpoint == endpoint), None)
                if matched is not None:
                    sess = _session_from_assignment(
                        sdk,
                        matched,
                        existing=type(
                            "_Saved",
                            (),
                            {
                                "kernel_id": rec.get("kernel_id") or None,
                                "session_id": rec.get("session_id") or None,
                            },
                        )(),
                    )
                    with self._lock:
                        if self._session_epoch != base_epoch or self._wake_state.get("waking"):
                            return
                    self._start_keepalive(canonical, sess, expected_epoch=base_epoch)
                    return
                with self._lock:
                    if self._session_epoch != base_epoch or self._wake_state.get("waking"):
                        return
                    rec_sleep = dict(rec)
                    rec_sleep.update({"sleeping": True, "url": "", "password": "", "updated_at": round(time.time(), 3)})
                    self._save_session_record(rec_sleep)
            except Exception:
                pass

        threading.Thread(target=_probe, name="colab-startup-recover", daemon=True).start()

    def shutdown(self) -> None:
        """Stop local keepalive WS cleanly on server exit (never kills running cloud VMs)."""
        with self._lock:
            self._session_epoch += 1
            ev = self._wake_cancel
            if ev is not None:
                ev.set()
            if self._wake_state.get("waking"):
                self._wake_state["phase"] = "canceling"
                self._wake_state["message"] = "正在取消 Colab 唤醒..."
            wake_thread = self._wake_thread
        self._stop_keepalive()
        if wake_thread is not None and wake_thread is not threading.current_thread() and wake_thread.is_alive():
            wake_thread.join(timeout=5.0)

    def _compute_idle_remaining(self, rec: dict[str, Any], cfg: dict[str, Any], active: bool) -> int | None:
        if not active:
            return None
        idle_min = _resolve_idle_timeout_minutes(cfg, _resolve_idle_timeout_minutes(rec, 20))
        if idle_min <= 0:
            return None
        if self.is_busy():
            return idle_min * 60
        rem = int(round(idle_min * 60 - max(0.0, time.monotonic() - self._last_activity)))
        return max(0, rem)

    def summary_for_node(self) -> dict[str, Any]:
        """Lightweight non-blocking summary attached to ``/api/easycolab_h3/catalog``."""
        sdk_info = sdk_availability()
        cfg = self.get_config() or {}
        accounts = self.vault.list_accounts()
        active_email = self.vault.get_active_email()
        active_account = next((a for a in accounts if a["email"].lower() == active_email.lower()), None) if active_email else None
        rec = self._load_session_record()
        managed = self.active_connection_config()
        with self._lock:
            wake = dict(self._wake_state)
            keepalive_ws = bool(self._keepalive and self._keepalive.ws_connected)

        if wake.get("waking"):
            state = "waking"
        elif managed is not None:
            state = "connected"
        elif not sdk_info["available"]:
            state = "sdk_missing"
        elif not accounts:
            state = "unauthenticated"
        elif int((active_account or {}).get("active_assignments") or 0) > 0:
            state = "running_detached"
        else:
            state = "sleeping"

        return {
            "sdk_available": bool(sdk_info["available"]),
            "has_accounts": len(accounts) > 0,
            "active_email": active_email,
            "state": state,
            "managed_active": managed is not None,
            "gpu": str((managed or {}).get("gpu") or cfg.get("default_gpu") or "G4"),
            "burn_rate_hourly": (active_account or {}).get("burn_rate_hourly"),
            "paid_balance": (active_account or {}).get("paid_balance"),
            "keepalive_ws_connected": keepalive_ws,
            "idle_remaining_seconds": self._compute_idle_remaining(rec, cfg, managed is not None),
            "waking": bool(wake.get("waking")),
            "wake_phase": str(wake.get("phase") or "idle"),
            "wake_message": str(wake.get("message") or ""),
            "wake_error": str(wake.get("error") or ""),
            "logs": list(wake.get("logs") or []),
        }

    def status(self, *, refresh_live: bool = False) -> dict[str, Any]:
        sdk_info = sdk_availability()
        cfg = self.get_config() or {}
        if refresh_live and sdk_info["available"] and self.vault.list_accounts():
            live = self.vault.probe_all_accounts_live(proxies=self._effective_proxies())
        else:
            accounts = self.vault.list_accounts()
            live = {
                "accounts": accounts,
                "total_active_vms": sum(int(a.get("active_assignments") or 0) for a in accounts),
                "total_burn_rate_hourly": round(sum(float(a.get("burn_rate_hourly") or 0.0) for a in accounts), 2),
                "total_paid_balance": round(sum(float(a.get("paid_balance") or 0.0) for a in accounts), 2),
                "checked_at": None,
            }

        accounts = live.get("accounts") or []
        active_email = self.vault.get_active_email()
        rec = self._load_session_record()
        managed = self.active_connection_config()
        with self._lock:
            wake = {
                **self._wake_state,
                "logs": list(self._wake_state.get("logs") or []),
            }
            keepalive_running = bool(self._keepalive and self._keepalive.running)
            keepalive_ws = bool(self._keepalive and self._keepalive.ws_connected)
            keepalive_error = str(self._keepalive.last_error if self._keepalive else "")

        if wake.get("waking"):
            state = "waking"
        elif managed is not None:
            state = "connected"
        elif not sdk_info["available"]:
            state = "sdk_missing"
        elif not accounts:
            state = "unauthenticated"
        elif int(live.get("total_active_vms") or 0) > 0:
            state = "running_detached"
        else:
            state = "sleeping"

        return {
            "ok": True,
            "sdk": sdk_info,
            "state": state,
            "active_email": active_email,
            "accounts": accounts,
            "total_active_vms": int(live.get("total_active_vms") or 0),
            "total_burn_rate_hourly": float(live.get("total_burn_rate_hourly") or 0.0),
            "total_paid_balance": float(live.get("total_paid_balance") or 0.0),
            "checked_at": live.get("checked_at"),
            "runtime": {
                "active": managed is not None,
                "url": (managed or {}).get("url", ""),
                "account": (managed or {}).get("account", "") or str(rec.get("account") or ""),
                "gpu": (managed or {}).get("gpu", ""),
                "endpoint_preview": ((managed or {}).get("endpoint", "")[:14] + "...") if (managed or {}).get("endpoint") else "",
                "keepalive_running": keepalive_running,
                "keepalive_ws_connected": keepalive_ws,
                "keepalive_error": keepalive_error,
                "idle_remaining_seconds": self._compute_idle_remaining(rec, cfg, managed is not None),
                "updated_at": rec.get("updated_at") or 0.0,
            },
            "wake": wake,
            "config": {
                "default_gpu": normalize_gpu_type(cfg.get("default_gpu") or "G4"),
                "idle_timeout_minutes": _resolve_idle_timeout_minutes(cfg, 20),
                "persistent_wake": bool(cfg.get("persistent_wake", True)),
                "race_accounts": bool(cfg.get("race_accounts", False)),
                "server_bundle_dir": str(cfg.get("server_bundle_dir") or ""),
                "available_gpus": [{"id": gid, "label": _GPU_LABELS[gid]} for gid in VALID_GPUS],
            },
        }

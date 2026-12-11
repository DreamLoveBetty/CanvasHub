"""Boot-scoped runtime task aggregation across main SQLite and domain stores."""
from __future__ import annotations

import threading
import time
import uuid
from typing import Any, Callable


ACTIVE_RUNTIME_STATUSES = frozenset({
    'pending',
    'queued',
    'submitting',
    'preparing',
    'processing',
    'running',
    'cancelling',
    'fallback_running',
})

SAFE_PARAM_KEYS = frozenset({
    'workflow',
    'workflow_label',
    'model_id',
    'task_mode',
    'google_provider_route',
    'gpt_provider_route',
    'provider_route',
    'route',
    'batch_id',
})

MUSIC_STATUS_MAP = {
    'running': 'processing',
    'submitting': 'preparing',
    'waiting': 'preparing',
    'cancelling': 'processing',
    'cancelled': 'canceled',
    'interrupted': 'failed',
    'partial': 'succeeded',
}

MUSIC_STAGE_LABELS = {
    'idle': '就绪',
    'submitting': '正在提交',
    'waiting': '等待上游转谱',
    'queued': '排队中',
    'cancelling': '正在停止',
    'succeeded': '已完成',
    'partial': '结果截断，已保留部分结果',
    'failed': '生成失败，点击查看详情',
    'interrupted': '任务已中断，点击查看详情',
    'cancelled': '已停止',
}


def _to_float(value: Any, default: float = 0.0) -> float:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return default
    return num if num > 0 else default


def _sanitize_params(raw_params: Any) -> dict[str, Any]:
    if not isinstance(raw_params, dict):
        return {}
    return {
        key: raw_params[key]
        for key in SAFE_PARAM_KEYS
        if raw_params.get(key) not in (None, '')
    }


def _main_event_ts(row: dict[str, Any]) -> float:
    return max(
        _to_float(row.get('finished_at')),
        _to_float(row.get('created_at')),
    )


def _domain_event_ts(domain: str, job: dict[str, Any]) -> float:
    base = max(
        _to_float(job.get('finished_at')),
        _to_float(job.get('created_at')),
    )
    if domain == 'video_compose':
        return max(base, _to_float(job.get('updated_at')))
    return base


def _baseline_signature(status: str, event_ts: float, run_count: Any = 0) -> tuple[str, float, int]:
    try:
        runs = int(run_count or 0)
    except (TypeError, ValueError):
        runs = 0
    return (str(status or '').strip().lower(), round(float(event_ts or 0.0), 3), runs)


def _infer_main_task_meta(task_type: str, params: dict[str, Any]) -> dict[str, str]:
    ttype = str(task_type or '').strip().lower()
    google_route = str(params.get('google_provider_route') or '').strip().lower()
    gpt_route = str(params.get('gpt_provider_route') or params.get('provider_route') or params.get('route') or '').strip()

    if ttype in {'easycolab-h3-video', 'easycolab-h3-image'}:
        is_video = ttype == 'easycolab-h3-video'
        node_title = 'Colab · 视频生成' if is_video else 'Colab · 图像生成'
        return {
            'task_domain': 'easycolab_h3',
            'provider_route': 'easycolab_h3',
            'node_title': node_title,
            'operation_label': 'Colab 云端生成',
            'detail_title': 'Colab 任务状态',
        }
    if ttype in {'cyimg-video', 'cyimg-image'}:
        is_video = ttype == 'cyimg-video'
        label = '绘栾视频' if is_video else '绘栾图像'
        return {
            'task_domain': 'cyimg',
            'provider_route': 'cyimg',
            'node_title': label,
            'operation_label': '绘栾生成',
            'detail_title': '绘栾任务状态',
        }
    if ttype == 'krea2-image':
        return {
            'task_domain': 'krea2',
            'provider_route': 'krea2-alis-mlx',
            'node_title': 'Krea 2',
            'operation_label': 'Krea 2 本地生成',
            'detail_title': 'Krea 2 任务状态',
        }
    if ttype == 'qwen21-image':
        return {
            'task_domain': 'qwen21',
            'provider_route': 'qwen-image-2.1-mlx',
            'node_title': 'Qwen 2.1',
            'operation_label': 'Qwen 2.1 本地生成',
            'detail_title': 'Qwen 2.1 任务状态',
        }
    if ttype == 'moss-image':
        return {
            'task_domain': 'moss',
            'provider_route': 'moss-image-mlx',
            'node_title': 'MOSS',
            'operation_label': 'MOSS 本地生成',
            'detail_title': 'MOSS 任务状态',
        }
    if ttype == 'kandinsky_sr':
        return {
            'task_domain': 'generation',
            'provider_route': gpt_route or 'kandinsky_sr',
            'node_title': 'Kandinsky SR 2.0',
            'operation_label': '本地图像超分',
            'detail_title': '任务状态详情',
        }
    if ttype == 'upscale':
        return {
            'task_domain': 'generation',
            'provider_route': gpt_route or 'upscale',
            'node_title': '本地高清放大',
            'operation_label': '图像放大',
            'detail_title': '任务状态详情',
        }
    if ttype == 'layout-export':
        return {
            'task_domain': 'generation',
            'provider_route': 'layout_export',
            'node_title': '排版导出',
            'operation_label': '排版画布导出',
            'detail_title': '任务状态详情',
        }
    if ttype == 'comfy':
        wf = str(params.get('workflow_label') or params.get('workflow') or 'ComfyUI').strip()
        return {
            'task_domain': 'generation',
            'provider_route': 'comfy',
            'node_title': f'ComfyUI · {wf}' if wf and wf != 'ComfyUI' else 'ComfyUI',
            'operation_label': 'ComfyUI 工作流',
            'detail_title': '任务状态详情',
        }
    if google_route == 'google_web' or 'google' in ttype:
        route = 'google_web' if google_route == 'google_web' else ('google_edit' if 'edit' in ttype else 'google_gen')
        return {
            'task_domain': 'generation',
            'provider_route': route,
            'node_title': 'Gemini Web' if google_route == 'google_web' else 'Google',
            'operation_label': '图像编辑' if 'edit' in ttype else '图像生成',
            'detail_title': '任务状态详情',
        }
    if 'gpt' in ttype or ttype == 'custom':
        route = gpt_route or ('gpt_edit' if 'edit' in ttype else 'gpt')
        return {
            'task_domain': 'generation',
            'provider_route': route,
            'node_title': 'GPT',
            'operation_label': '文件生成' if ttype == 'gpt-file' else ('图像编辑' if 'edit' in ttype else '图像生成'),
            'detail_title': '任务状态详情',
        }
    from .. import local_extensions
    ext_meta = local_extensions.task_meta_for(ttype)
    if ext_meta:
        return dict(ext_meta)
    return {
        'task_domain': 'generation',
        'provider_route': gpt_route,
        'node_title': ttype or '图像生成',
        'operation_label': '',
        'detail_title': '任务状态详情',
    }


def _normalize_main_task(row: dict[str, Any], formatted: dict[str, Any]) -> dict[str, Any]:
    task_id = str(formatted.get('task_id') or row.get('task_id') or '').strip()
    raw_status = str(row.get('status') or formatted.get('status') or 'idle').strip()
    if raw_status == 'success':
        raw_status = 'succeeded'
    raw_params = formatted.get('params') if isinstance(formatted.get('params'), dict) else row.get('params')
    safe_params = _sanitize_params(raw_params)
    task_type = str(formatted.get('type') or row.get('type') or 'google-gen').strip()
    meta = _infer_main_task_meta(task_type, safe_params)
    progress_text = str(formatted.get('progress_text') or row.get('progress_text') or '').strip()
    error = str(formatted.get('error') or row.get('error') or '').strip()
    display_error = str(formatted.get('display_error') or row.get('display_error') or error).strip()
    raw_error = str(formatted.get('raw_error') or row.get('raw_error') or error).strip()
    raw_detail = str(raw_error or display_error or progress_text or '').strip()
    created_at = _to_float(row.get('created_at') or formatted.get('created_at'))
    updated_at = _to_float(row.get('updated_at') or formatted.get('updated_at'))
    finished_at = _to_float(row.get('finished_at') or formatted.get('finished_at'))
    sort_ts = max(finished_at, created_at, updated_at)

    return {
        'task_id': task_id,
        'task_domain': meta['task_domain'],
        'type': task_type,
        'status': raw_status,
        'stage': str(formatted.get('stage') or row.get('stage') or ''),
        'progress': _to_float(formatted.get('progress') if formatted.get('progress') is not None else row.get('progress'), 0.0),
        'progress_text': progress_text,
        'node_title': meta['node_title'],
        'operation_label': meta['operation_label'],
        'detail_title': meta['detail_title'],
        'provider_route': meta['provider_route'],
        'error': error,
        'display_error': display_error,
        'raw_error': raw_error,
        'raw_detail': raw_detail,
        'error_code': str(formatted.get('error_code') or row.get('error_code') or ''),
        'error_category': str(formatted.get('error_category') or row.get('error_category') or ''),
        'last_run_id': str(formatted.get('last_run_id') or row.get('last_run_id') or ''),
        'run_count': int(formatted.get('run_count') or row.get('run_count') or 0),
        'created_at': created_at,
        'updated_at': updated_at,
        'finished_at': finished_at,
        'params': safe_params,
        '_sort_ts': sort_ts,
        '_active': raw_status.lower() in ACTIVE_RUNTIME_STATUSES,
    }


def _normalize_domain_job(domain: str, job: dict[str, Any]) -> dict[str, Any]:
    task_id = str(job.get('id') or job.get('task_id') or '').strip()
    raw_status = str(job.get('status') or 'idle').strip().lower()
    created_at = _to_float(job.get('created_at'))
    updated_at = _to_float(job.get('updated_at'))
    finished_at = _to_float(job.get('finished_at'))
    error = str(job.get('error') or '').strip()
    spec = job.get('spec') if isinstance(job.get('spec'), dict) else {}
    stage = str(job.get('stage') or '').strip()
    progress = job.get('progress_percent')
    if progress is None and isinstance(job.get('progress'), (int, float)):
        progress = job.get('progress')
    progress_num = _to_float(progress, 0.0)
    sort_ts = max(finished_at, created_at, updated_at)

    if domain == 'music':
        op = str(spec.get('operation') or '').strip()
        operation = '音频转谱' if op == 'transcribe' else ('乐谱生成' if op == 'plan' else '音乐生成')
        norm_status = MUSIC_STATUS_MAP.get(raw_status, raw_status)
        if raw_status == 'running' and isinstance(job.get('progress'), dict):
            p = job['progress']
            stage_text = f"声学合成 · {p.get('completed', 0)}/{p.get('total', 0)} 步"
        else:
            stage_text = MUSIC_STAGE_LABELS.get(raw_status) or stage or raw_status
        summary = f"{operation} · {stage_text}"
        status_label = (
            '失败'
            if raw_status == 'failed'
            else ('已中断' if raw_status == 'interrupted' else ('结果截断' if raw_status == 'partial' else stage_text))
        )
        return {
            'task_id': task_id,
            'task_domain': 'music',
            'type': 'music',
            'status': norm_status,
            'status_label': status_label if len(status_label) <= 8 else '',
            'stage': stage_text,
            'progress': progress_num,
            'progress_text': summary,
            'node_title': f'mlx-Yue {operation}',
            'operation_label': operation,
            'detail_title': f'{operation}失败详情' if norm_status == 'failed' else f'{operation}日志',
            'provider_route': 'mlx_yue',
            'error': error,
            'display_error': error,
            'raw_error': error,
            'raw_detail': f"{stage or raw_status}\n\n{error}".strip() if error else (stage or raw_status),
            'error_code': '',
            'error_category': '',
            'last_run_id': '',
            'run_count': 0,
            'created_at': created_at,
            'updated_at': updated_at or finished_at or created_at,
            'finished_at': finished_at,
            'params': {},
            '_sort_ts': sort_ts,
            '_active': raw_status in ACTIVE_RUNTIME_STATUSES,
        }

    if domain == 'video_understand':
        norm_status = 'processing' if raw_status == 'running' else ('canceled' if raw_status == 'cancelled' else raw_status)
        progress_msg = str(job.get('progress_message') or stage or raw_status).strip()
        return {
            'task_id': task_id,
            'task_domain': 'video_understand',
            'type': 'video_understand',
            'status': norm_status,
            'stage': progress_msg,
            'progress': progress_num,
            'progress_text': f'视频理解 · {progress_msg}',
            'node_title': 'WeMM 视频理解',
            'operation_label': '视频理解',
            'detail_title': '视频理解日志',
            'provider_route': 'wemm_video_local',
            'error': error,
            'display_error': error,
            'raw_error': error,
            'raw_detail': f"{progress_msg}\n\n{error}".strip() if error else progress_msg,
            'error_code': '',
            'error_category': '',
            'last_run_id': '',
            'run_count': 0,
            'created_at': created_at,
            'updated_at': updated_at or finished_at or created_at,
            'finished_at': finished_at,
            'params': {},
            '_sort_ts': sort_ts,
            '_active': raw_status in ACTIVE_RUNTIME_STATUSES,
        }

    if domain == 'video_control':
        norm_status = 'processing' if raw_status == 'running' else ('canceled' if raw_status == 'cancelled' else raw_status)
        progress_msg = str(job.get('progress_message') or stage or raw_status).strip()
        return {
            'task_id': task_id,
            'task_domain': 'video_control',
            'type': 'video_control',
            'status': norm_status,
            'stage': progress_msg,
            'progress': progress_num,
            'progress_text': f'视频控制 · {progress_msg}',
            'node_title': 'ReShot 视频控制',
            'operation_label': '视频控制',
            'detail_title': '视频控制日志',
            'provider_route': 'reshot_local',
            'error': error,
            'display_error': error,
            'raw_error': error,
            'raw_detail': f"{progress_msg}\n\n{error}".strip() if error else progress_msg,
            'error_code': '',
            'error_category': '',
            'last_run_id': '',
            'run_count': 0,
            'created_at': created_at,
            'updated_at': updated_at or finished_at or created_at,
            'finished_at': finished_at,
            'params': {},
            '_sort_ts': sort_ts,
            '_active': raw_status in ACTIVE_RUNTIME_STATUSES,
        }

    # video_compose (and any unknown future domain)
    norm_status = 'processing' if raw_status == 'running' else ('canceled' if raw_status == 'cancelled' else raw_status)
    progress_msg = str(stage or raw_status).strip()
    return {
        'task_id': task_id,
        'task_domain': domain,
        'type': domain,
        'status': norm_status,
        'stage': progress_msg,
        'progress': progress_num,
        'progress_text': f'视频合成 · {progress_msg}',
        'node_title': '视频合成',
        'operation_label': '视频合成',
        'detail_title': '视频合成日志',
        'provider_route': 'video_compose_local',
        'error': error,
        'display_error': error,
        'raw_error': error,
        'raw_detail': f"{progress_msg}\n\n{error}".strip() if error else progress_msg,
        'error_code': '',
        'error_category': '',
        'last_run_id': '',
        'run_count': 0,
        'created_at': created_at,
        'updated_at': updated_at or finished_at or created_at,
        'finished_at': finished_at,
        'params': {},
        '_sort_ts': sort_ts,
        '_active': raw_status in ACTIVE_RUNTIME_STATUSES,
    }


class RuntimeTaskTracker:
    """Tracks the current server boot boundary and collects boot-scoped runtime tasks."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._boot_id = uuid.uuid4().hex[:16]
        self._started_at = time.time()
        self._baseline_terminal: dict[tuple[str, str], tuple[str, float, int]] = {}

    def boot_meta(self) -> dict[str, Any]:
        with self._lock:
            return {
                'server_boot_id': self._boot_id,
                'server_started_at': self._started_at,
            }

    def mark_booted(
        self,
        *,
        query_main_tasks: Callable[..., list[dict[str, Any]]] | None = None,
        domain_sources: dict[str, Callable[[], list[dict[str, Any]]]] | None = None,
        boot_id: str | None = None,
        started_at: float | None = None,
    ) -> dict[str, Any]:
        now = float(time.time() if started_at is None else started_at)
        next_boot_id = str(boot_id or uuid.uuid4().hex[:16])
        baseline: dict[tuple[str, str], tuple[str, float, int]] = {}

        if callable(query_main_tasks):
            try:
                rows = query_main_tasks(since_ts=max(0, int(now) - 5), limit=200) or []
            except Exception:
                rows = []
            for row in rows:
                task_id = str((row or {}).get('task_id') or '').strip()
                raw_status = str((row or {}).get('status') or '').strip().lower()
                if not task_id or raw_status in ACTIVE_RUNTIME_STATUSES:
                    continue
                baseline[('main', task_id)] = _baseline_signature(
                    raw_status,
                    _main_event_ts(row),
                    (row or {}).get('run_count', 0),
                )

        for domain, loader in (domain_sources or {}).items():
            if not callable(loader):
                continue
            try:
                jobs = loader() or []
            except Exception:
                jobs = []
            for job in jobs:
                job_id = str((job or {}).get('id') or (job or {}).get('task_id') or '').strip()
                raw_status = str((job or {}).get('status') or '').strip().lower()
                if not job_id or raw_status in ACTIVE_RUNTIME_STATUSES:
                    continue
                baseline[(str(domain), job_id)] = _baseline_signature(
                    raw_status,
                    _domain_event_ts(str(domain), job),
                    (job or {}).get('run_count', 0),
                )

        with self._lock:
            self._boot_id = next_boot_id
            self._started_at = now
            self._baseline_terminal = baseline
            return {
                'server_boot_id': self._boot_id,
                'server_started_at': self._started_at,
            }

    def collect_recent(
        self,
        *,
        query_main_tasks: Callable[..., list[dict[str, Any]]],
        format_main_task: Callable[[dict[str, Any]], dict[str, Any]],
        domain_sources: dict[str, Callable[[], list[dict[str, Any]]]] | None = None,
        limit: int = 20,
    ) -> dict[str, Any]:
        safe_limit = max(1, min(100, int(limit or 20)))
        with self._lock:
            boot_id = self._boot_id
            started_at = float(self._started_at)
            baseline = dict(self._baseline_terminal)

        boot_sec = int(started_at)
        items_by_id: dict[str, dict[str, Any]] = {}

        try:
            main_rows = query_main_tasks(since_ts=boot_sec, limit=max(safe_limit * 3, 60)) or []
        except Exception:
            main_rows = []

        for row in main_rows:
            if not isinstance(row, dict):
                continue
            task_id = str(row.get('task_id') or '').strip()
            if not task_id:
                continue
            raw_status = str(row.get('status') or '').strip().lower()
            is_active = raw_status in ACTIVE_RUNTIME_STATUSES
            ev_ts = _main_event_ts(row)
            if not is_active:
                sig = _baseline_signature(raw_status, ev_ts, row.get('run_count', 0))
                if baseline.get(('main', task_id)) == sig:
                    continue
                if ev_ts < boot_sec:
                    continue
            formatted = format_main_task(row) or {}
            items_by_id[task_id] = _normalize_main_task(row, formatted)

        for domain, loader in (domain_sources or {}).items():
            if not callable(loader):
                continue
            try:
                jobs = loader() or []
            except Exception:
                jobs = []
            for job in jobs:
                if not isinstance(job, dict):
                    continue
                job_id = str(job.get('id') or job.get('task_id') or '').strip()
                if not job_id:
                    continue
                raw_status = str(job.get('status') or '').strip().lower()
                is_active = raw_status in ACTIVE_RUNTIME_STATUSES
                ev_ts = _domain_event_ts(str(domain), job)
                if not is_active:
                    sig = _baseline_signature(raw_status, ev_ts, job.get('run_count', 0))
                    if baseline.get((str(domain), job_id)) == sig:
                        continue
                    if ev_ts < started_at:
                        continue
                items_by_id[job_id] = _normalize_domain_job(str(domain), job)

        all_items = list(items_by_id.values())
        active_items = sorted(
            (item for item in all_items if item.get('_active')),
            key=lambda item: float(item.get('_sort_ts') or 0.0),
            reverse=True,
        )
        terminal_items = sorted(
            (item for item in all_items if not item.get('_active')),
            key=lambda item: float(item.get('_sort_ts') or 0.0),
            reverse=True,
        )[:safe_limit]

        combined = sorted(
            [*active_items, *terminal_items],
            key=lambda item: (0 if item.get('_active') else 1, -float(item.get('_sort_ts') or 0.0)),
        )
        cleaned = []
        for item in combined:
            copy_item = {k: v for k, v in item.items() if not k.startswith('_')}
            cleaned.append(copy_item)

        return {
            'server_boot_id': boot_id,
            'server_started_at': started_at,
            'tasks': cleaned,
            'count': len(cleaned),
        }

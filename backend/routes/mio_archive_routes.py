"""HTTP route handlers for Mio Design Archive library & incremental sync."""
from __future__ import annotations


def handle_mio_archive_library(handler, *, get_mio_archive_library):
    """Return local Mio Design Archive catalog without touching assets.db."""
    try:
        handler.send_json(get_mio_archive_library())
    except Exception as exc:
        handler.send_json({"ok": False, "error": str(exc)}, 500)


def handle_mio_archive_check_updates(handler, *, check_mio_archive_updates):
    """Check whether the public GitHub archive has newer manifest or missing local images."""
    try:
        handler.send_json(check_mio_archive_updates())
    except ValueError as exc:
        handler.send_json({"ok": False, "error": str(exc)}, 400)
    except Exception as exc:
        handler.send_json({"ok": False, "error": str(exc)}, 502)


def handle_mio_archive_sync(handler, *, start_mio_archive_sync):
    """Start (or reuse) an asynchronous Mio archive sync run."""
    try:
        data = handler.read_json_body(max_bytes=64 * 1024)
        result = start_mio_archive_sync(force=bool(data.get("force")))
        handler.send_json(result, 202 if result.get("started") else 200)
    except ValueError as exc:
        handler.send_json({"ok": False, "error": str(exc)}, 400)
    except Exception as exc:
        handler.send_json({"ok": False, "error": str(exc)}, 500)


def handle_mio_archive_stop(handler, *, stop_mio_archive_sync):
    """Cancel an active Mio archive sync run."""
    try:
        data = handler.read_json_body(max_bytes=64 * 1024)
        run_id = str(data.get("run_id") or data.get("runId") or "").strip()
        result = stop_mio_archive_sync(run_id)
        handler.send_json(result, 200 if result.get("ok") else 404)
    except ValueError as exc:
        handler.send_json({"ok": False, "error": str(exc)}, 400)
    except Exception as exc:
        handler.send_json({"ok": False, "error": str(exc)}, 500)


def handle_mio_archive_run(handler, run_id, *, get_mio_archive_sync_run):
    """Return current status of a Mio archive sync run."""
    try:
        run = get_mio_archive_sync_run(run_id)
        if not run:
            handler.send_json({"ok": False, "error": "同步任务不存在"}, 404)
            return
        handler.send_json({"ok": True, "run": run})
    except Exception as exc:
        handler.send_json({"ok": False, "error": str(exc)}, 500)

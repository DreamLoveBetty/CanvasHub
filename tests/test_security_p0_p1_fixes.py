#!/usr/bin/env python3
"""Regression coverage for P0 and P1 security, fallback, concurrency and env-isolation fixes (#1-#9)."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from email.message import Message
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import uuid

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend import mio_archive
from backend.codex_image_runtime.scripts import codex_api
from backend.colab_runtime import sdk as colab_sdk
from backend.colab_runtime.manager import ColabRuntimeManager
from backend.routes import agent_routes, auth_routes
from backend.services import auth_policy, gpt_generation, media_lookup
from backend.services.easycolab_h3_generation import EasyColabH3Service


class _CaptureHandler:
    def __init__(self, *, headers=None, client_address=("127.0.0.1", 12345), body=b"{}"):
        self.headers = Message()
        for k, v in (headers or {}).items():
            self.headers[k] = str(v)
        self.client_address = client_address
        self.rfile = io.BytesIO(body)
        self.responses: list[tuple[int, dict, dict | None]] = []

    def send_json(self, payload, status=200, extra_headers=None):
        self.responses.append((int(status), payload, dict(extra_headers) if extra_headers else None))

    def read_json_body(self, max_bytes=64 * 1024 * 1024):
        content_length = int(self.headers.get("Content-Length", 0) or 0)
        if content_length > max_bytes:
            raise ValueError("too large")
        raw = self.rfile.read(content_length) if content_length else self.rfile.read()
        return json.loads(raw or b"{}")


class P0P1SecurityFixesTests(unittest.TestCase):
    def test_01_media_lookup_blocks_traversal_and_symlinks(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            archive = tmp_path / "archive"
            day_dir = archive / "2026-12-02"
            day_dir.mkdir(parents=True)
            secret = tmp_path / "settings.json"
            secret.write_text('{"secret":"x"}', encoding="utf-8")
            good = day_dir / "ok.png"
            good.write_bytes(b"PNG")
            sym = archive / "leak.png"
            sym.symlink_to(secret)

            for bad in ("../settings.json", "2026-12-02/ok.png", "sub\\a.png", "leak.png", ".", ".."):
                self.assertIsNone(
                    media_lookup._resolve_download_file(
                        bad, image_lookup_roots=lambda: [archive], time=time
                    ),
                    msg=f"expected rejection for {bad!r}",
                )

            found = media_lookup._resolve_download_file(
                "ok.png", image_lookup_roots=lambda: [archive], time=time
            )
            self.assertEqual(found, good.resolve())

    def test_02_desktop_workflow_save_revised_plan_a_whitelist(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            proj_root = tmp_path / "project"
            (proj_root / "workflows").mkdir(parents=True)
            app_data = tmp_path / "appdata"
            downloads = tmp_path / "Downloads"
            downloads.mkdir(parents=True)
            (tmp_path / "settings.json").write_text("{}", encoding="utf-8")

            with patch.object(Path, "home", return_value=tmp_path):
                # Allowed: APP_DATA_DIR/data/workflows
                allowed_target = app_data / "data" / "workflows" / "flow.canvashub.json"
                h1 = _CaptureHandler(body=json.dumps({
                    "path": str(allowed_target),
                    "payload": {"version": 1},
                }).encode("utf-8"))
                h1.headers["Content-Length"] = str(len(h1.rfile.getvalue()))
                agent_routes.handle_desktop_workflow_save(
                    h1, Path=Path, _coerce_bool=lambda v, d=False: bool(v), json=json, os=os, uuid=uuid,
                    APP_DATA_DIR=app_data, PROJECT_ROOT=proj_root,
                )
                self.assertEqual(h1.responses[0][0], 200)
                self.assertTrue(allowed_target.is_file())

                # Allowed: ~/Downloads
                dl_target = downloads / "dl.canvashub.json"
                h2 = _CaptureHandler(body=json.dumps({
                    "path": str(dl_target),
                    "payload": {"version": 1},
                }).encode("utf-8"))
                h2.headers["Content-Length"] = str(len(h2.rfile.getvalue()))
                agent_routes.handle_desktop_workflow_save(
                    h2, Path=Path, _coerce_bool=lambda v, d=False: bool(v), json=json, os=os, uuid=uuid,
                    APP_DATA_DIR=app_data, PROJECT_ROOT=proj_root,
                )
                self.assertEqual(h2.responses[0][0], 200)

                # Blocked: PROJECT_ROOT/workflows and settings.json and symlink escape
                escape_dir = downloads / "link_dir"
                escape_dir.symlink_to(tmp_path)
                for bad_path in (
                    proj_root / "workflows" / "hijack.json",
                    app_data / "settings.json",
                    escape_dir / "pwned.json",
                ):
                    hb = _CaptureHandler(body=json.dumps({
                        "path": str(bad_path),
                        "payload": {"version": 1},
                    }).encode("utf-8"))
                    hb.headers["Content-Length"] = str(len(hb.rfile.getvalue()))
                    agent_routes.handle_desktop_workflow_save(
                        hb, Path=Path, _coerce_bool=lambda v, d=False: bool(v), json=json, os=os, uuid=uuid,
                        APP_DATA_DIR=app_data, PROJECT_ROOT=proj_root,
                    )
                    self.assertEqual(hb.responses[0][0], 400, msg=f"expected 400 for {bad_path}: {hb.responses}")

    def test_03_trusted_proxy_ip_extraction(self):
        headers = {"X-Forwarded-For": "198.51.100.42", "CF-Connecting-IP": "203.0.113.9"}
        with patch.dict(os.environ, {"MINIAPP_TRUSTED_PROXIES": ""}, clear=False):
            self.assertEqual(
                auth_policy._request_client_ip(headers, ("192.0.2.5", 4444)),
                "192.0.2.5",
            )
        with patch.dict(os.environ, {"MINIAPP_TRUSTED_PROXIES": "127.0.0.1/32,10.0.0.0/8"}, clear=False):
            self.assertEqual(
                auth_policy._request_client_ip(headers, ("10.1.2.3", 4444)),
                "203.0.113.9",
            )

    def test_04_mio_archive_sanitizes_non_http_urls(self):
        manifest = {
            "volumes": [
                {
                    "slug": "vol-1",
                    "vol": 1,
                    "series": "pose",
                    "url": "javascript:alert(1)",
                    "sheet": "assets/sheets/pose-01.jpg",
                    "items": [{"id": "P-01", "name": "Test", "tile": "assets/tiles/pose-01.jpg"}],
                },
                {
                    "slug": "vol-2",
                    "vol": 2,
                    "series": "pose",
                    "url": "https://example.com/ok",
                    "sheet": "assets/sheets/pose-02.jpg",
                    "items": [{"id": "P-02", "name": "Test2", "tile": "assets/tiles/pose-02.jpg"}],
                },
            ]
        }
        cleaned = mio_archive._validate_manifest_payload(manifest)
        self.assertEqual(cleaned["volumes"][0]["url"], "")
        self.assertEqual(cleaned["volumes"][1]["url"], "https://example.com/ok")

    def test_05_gpt_edit_runtime_codex_fallback_to_chatgpt_pool(self):
        status_updates = []
        finalized = []
        pool_calls = []
        traces = []
        merged_params = {}

        def fake_edit_pool(*args, **kwargs):
            pool_calls.append((args, kwargs))
            return {
                "success": True,
                "image_path": "/tmp/pool_edit_out.png",
                "image_paths": ["/tmp/pool_edit_out.png"],
                "prompt": kwargs.get("prompt", ""),
                "revised_prompt": "",
                "response_id": "resp-pool",
                "main_model": "gpt-5-5",
                "request_endpoint": "pool",
            }

        def fake_append_trace(tid, route, status, message, **kw):
            traces.append((route, status, message))

        gpt_generation.process_gpt_edit_task(
            "task-edit-fb",
            "make it blue",
            ["data:image/png;base64,AAAA"],
            "1:1",
            "1k",
            archive_enabled=True,
            telegram_enabled=False,
            prompt_mode="compact",
            main_model="gpt-5.5",
            reasoning_effort="medium",
            gpt_provider_route="codex",
            _annotate_gpt_route_result=lambda res, mr, **kw: res,
            _append_task_route_trace=fake_append_trace,
            _augment_result_resolution_metadata=lambda res, r: {"effective_resolution": r},
            _coerce_bool=lambda v, d=False: d if v is None else bool(v),
            _coerce_gpt_main_model=lambda v: str(v or "gpt-5.5"),
            _coerce_gpt_provider_route=lambda v: str(v or "codex"),
            _coerce_gpt_provider_total_timeout=lambda v=None: 600,
            _coerce_gpt_reasoning_effort=lambda v: str(v or "medium"),
            _coerce_use_third_party_api=lambda v: bool(v),
            _effective_image_ratio=lambda p, r, d: r or d,
            _effective_prompt_mode=lambda p, m: m or "compact",
            _finalize_generation_task=lambda tid, status, **kw: finalized.append((tid, status, kw)),
            _finish_canceled_gpt_task=lambda *a, **kw: None,
            _format_gpt_failure_error=lambda e: str(e),
            _format_gpt_pool_error=lambda e: str(e),
            _format_gpt_provider_error=lambda e: str(e),
            _gpt_route_uses_third_party=lambda r: False,
            _is_generic_19_fidelity_prompt=lambda p: False,
            _is_task_canceled=lambda tid: False,
            _make_gpt_provider_wait_callback=lambda *a, **kw: (lambda *x, **y: None),
            _make_third_party_download_progress_callback=lambda *a, **kw: (lambda *x, **y: None),
            _merge_task_params=lambda tid, p: merged_params.update(p),
            _record_generation_event=lambda *a, **kw: None,
            _resolve_codex_provider_env=lambda: ({}, "local_codex"),
            _result_image_filenames=lambda res: [Path(p).name for p in (res.get("image_paths") or [])],
            _start_generation_audit=lambda *a, **kw: "run-1",
            _translate_generation_failure=lambda *a, **kw: {"display_error": ""},
            edit_image_gpt_codex=lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("codex overloaded")),
            edit_image_gpt_pool=fake_edit_pool,
            edit_image_third_party=lambda *a, **kw: {},
            get_chatgpt_pool_config=lambda ensure_auth_key=False: {"enabled": True, "timeout_seconds": 60},
            get_task=lambda tid: {"params": {"route_trace": traces}},
            os=os,
            resolve_route_model=lambda route, model, reasoning_effort="medium": {
                "available": True,
                "model": model,
                "reasoning_effort": reasoning_effort,
            },
            send_status_notification=lambda *a, **kw: None,
            send_telegram_result=lambda *a, **kw: None,
            time=time,
            update_task_status=lambda tid, status, msg="", **kw: status_updates.append((status, msg, kw)),
        )
        self.assertEqual(len(pool_calls), 1)
        self.assertEqual(len(finalized), 1)
        self.assertEqual(finalized[0][1], "succeeded_no_telegram")
        self.assertEqual(merged_params["fallback_source"], "chatgpt_pool")
        self.assertEqual([t[:2] for t in traces], [
            ("codex_edit", "started"),
            ("codex_edit", "failed"),
            ("chatgpt_pool_edit", "started"),
            ("chatgpt_pool_edit", "succeeded"),
        ])

    def test_06_colab_manager_epoch_invalidates_stale_stop(self):
        with tempfile.TemporaryDirectory() as tmp:
            mgr = ColabRuntimeManager(Path(tmp))
            e1 = mgr._session_epoch
            res = mgr.stop_runtime(scope="current")
            self.assertTrue(res["ok"])
            self.assertGreater(mgr._session_epoch, e1)

    def test_08_easycolab_h3_recover_uses_semaphore_and_suppresses_concurrent_auto_sleep(self):
        tasks = {
            "h3_a": {
                "task_id": "h3_a",
                "type": "easycolab-h3-video",
                "status": "processing",
                "params": {"kind": "video", "model_id": "minimax_h3_10eros_max", "auto_sleep": True, "remote_job_id": "rj-1", "telegram_enabled": False},
            },
            "h3_b": {
                "task_id": "h3_b",
                "type": "easycolab-h3-video",
                "status": "queued",
                "params": {"kind": "video", "model_id": "minimax_h3_10eros_max", "telegram_enabled": False},
            },
        }
        sleep_calls = []

        class _DummyColab:
            def touch_activity(self):
                pass
            def stop_runtime(self, scope="current"):
                sleep_calls.append(scope)

        with tempfile.TemporaryDirectory() as tmp:
            archive_dir = Path(tmp) / "archive"
            svc = EasyColabH3Service(
                get_config=lambda: {
                    "effective_base_url": "http://127.0.0.1:7860",
                    "connection_source": "managed_colab",
                    "task_timeout_seconds": 30,
                },
                create_task=lambda *a, **kw: None,
                get_task=lambda tid: tasks.get(tid),
                get_all_tasks=lambda limit=5000: list(tasks.values()),
                update_task=lambda tid, status, **kw: tasks[tid].update({"status": status}),
                update_task_status=lambda *a, **kw: None,
                update_task_fields=lambda tid, **kw: None,
                daily_output_dir=lambda: archive_dir,
                write_prompt_sidecar=lambda *a, **kw: None,
                send_document=lambda *a, **kw: True,
                colab_runtime=_DummyColab(),
            )

            class _DoneClient:
                def job_status(self, jid):
                    return {"status": "completed", "completed_videos": [{"video_url": "/minimax_api/media/out.mp4"}]}
                def download_media(self, ref, max_bytes):
                    return b"FAKEVIDEO", "video/mp4", ref

            with patch.object(svc, "_client", return_value=_DoneClient()):
                svc.run("h3_a")

            # h3_b was pending, so auto_sleep must NOT fire while h3_b is waiting
            self.assertEqual(sleep_calls, [])

            # Now test recover() acquires/releases semaphore around each run
            seen_slots_in_recover = []
            done_ev = threading.Event()
            tasks["h3_rec"] = {
                "task_id": "h3_rec",
                "type": "easycolab-h3-video",
                "status": "processing",
                "params": {"remote_job_id": "rj-rec"},
            }

            def fake_run(tid):
                seen_slots_in_recover.append(svc._slots._value)
                tasks[tid]["status"] = "succeeded_no_telegram"
                done_ev.set()

            with patch.object(svc, "run", side_effect=fake_run):
                svc.recover()
                self.assertTrue(done_ev.wait(timeout=2.0))
            time.sleep(0.05)
            self.assertEqual(seen_slots_in_recover, [3])
            self.assertEqual(svc._slots._value, 4)

    def test_09_codex_env_passthrough_and_scoped_proxy_env_serialization(self):
        with patch.dict(os.environ, {"CODEX_API_AUTH_FILE": "/orig/auth.json", "CODEX_API_BASE": "https://orig.example"}, clear=False):
            base_url = codex_api._codex_api_base(env={"CODEX_API_BASE": "https://custom.example/codex"})
            candidates = codex_api._auth_candidate_paths(existing_only=False, env={"CODEX_API_AUTH_FILE": "/custom/auth.json"})
            self.assertEqual(base_url, "https://custom.example/codex")
            self.assertEqual(candidates[0], Path("/custom/auth.json"))
            self.assertEqual(os.environ["CODEX_API_AUTH_FILE"], "/orig/auth.json")
            self.assertEqual(os.environ["CODEX_API_BASE"], "https://orig.example")

        # Concurrent scoped_proxy_env with different proxies must serialize instead of clobbering
        events = []

        def worker(tag, proxy_url, delay):
            with colab_sdk.scoped_proxy_env({"http": proxy_url, "https": proxy_url}):
                events.append(("enter", tag, os.environ.get("HTTPS_PROXY")))
                time.sleep(delay)
                events.append(("inside", tag, os.environ.get("HTTPS_PROXY")))
            events.append(("exit", tag))

        t1 = threading.Thread(target=worker, args=("A", "http://127.0.0.1:1111", 0.08))
        t2 = threading.Thread(target=worker, args=("B", "http://127.0.0.1:2222", 0.02))
        t1.start()
        time.sleep(0.02)
        t2.start()
        t1.join(timeout=2)
        t2.join(timeout=2)

        inside_a = [e[2] for e in events if e[:2] == ("inside", "A")]
        inside_b = [e[2] for e in events if e[:2] == ("inside", "B")]
        self.assertEqual(inside_a, ["http://127.0.0.1:1111"])
        self.assertEqual(inside_b, ["http://127.0.0.1:2222"])


if __name__ == "__main__":
    unittest.main()

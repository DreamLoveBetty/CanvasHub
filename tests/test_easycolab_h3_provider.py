"""Unit and service regression tests for the independent EasyColab MiniMax-H3 domain."""
from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import requests

from backend import app_config
from backend.provider_easycolab_h3 import EasyColabH3Client, snap_h3_frames, snap_multiple_of_32
from backend.services.easycolab_h3_generation import EasyColabH3Service


class FakeClient:
    def __init__(self, *, loaded=True, downloaded=(4, 4)):
        self.loaded = loaded
        self.downloaded = downloaded
        self.downloaded_by_model = {}
        self.load_calls = []
        self.download_calls = []
        self.unload_calls = []
        self.generate_calls = []
        self.cancel_calls = 0
        self.status_calls = 0
        self.status_model_queries = []
        self.is_downloading = False
        self.download_polls_remaining = 0
        self.fail_download_midway = False
        self.current_model = ""
        self.job_polls = 0
        self.job_states = [
            {"job_id": "remote-job-1", "status": "running", "progress": 0.5, "message": "采样中 4/8"},
            {
                "job_id": "remote-job-1",
                "status": "completed",
                "progress": 1.0,
                "seed": 12345,
                "elapsed": 18.4,
                "filename": "out.mp4",
                "video_url": "/minimax_api/video/out.mp4",
                "completed_videos": [
                    {"filename": "out.mp4", "video_url": "/minimax_api/video/out.mp4", "seed": 12345}
                ],
            },
        ]

    def status(self, model_id=None, *, touch=False):
        self.status_calls += 1
        self.status_model_queries.append(model_id)
        target = model_id or self.current_model or "minimax_h3_10eros_max"
        if model_id:
            self.current_model = model_id
        if self.is_downloading and model_id:
            if self.download_polls_remaining > 0:
                self.download_polls_remaining -= 1
                dl, total = self.downloaded_by_model.get(target, self.downloaded)
                next_dl = min(total, dl + 1)
                self.downloaded_by_model[target] = (next_dl, total)
                if self.fail_download_midway:
                    self.is_downloading = False
            else:
                dl, total = self.downloaded_by_model.get(target, self.downloaded)
                self.downloaded_by_model[target] = (total, total)
                self.downloaded = (total, total)
                self.is_downloading = False
        dl, total = self.downloaded_by_model.get(target, self.downloaded)
        loaded_ids = [target] if (self.loaded and target) else (["minimax_h3_10eros_max"] if self.loaded else [])
        if isinstance(self.loaded, set):
            loaded_ids = sorted(self.loaded)
        return {
            "ok": True,
            "gpu_name": "RTX PRO 6000",
            "cuda_available": True,
            "vram_free_gb": 80.0,
            "vram_total_gb": 96.0,
            "vram_used_gb": 16.0,
            "disk_free_gb": 120.0,
            "disk_total_gb": 236.0,
            "model_loaded": target in loaded_ids,
            "loaded_model_ids": loaded_ids,
            "is_loading_vram": False,
            "is_downloading": self.is_downloading,
            "task_progress": 0.5 if self.is_downloading else 0.0,
            "downloaded_count": dl,
            "total_count": total,
            "all_downloaded": total > 0 and dl >= total,
            "current_model": self.current_model,
            "task_message": "正在下载权重" if self.is_downloading else "就绪",
        }

    def select_model(self, model_id, **kwargs):
        return self.status(model_id=model_id)

    def download_model(self, model_id, **kwargs):
        self.download_calls.append(model_id)
        self.current_model = model_id
        self.is_downloading = True
        return self.status(model_id=model_id)

    def load_model(self, model_id, **kwargs):
        self.load_calls.append(model_id)
        if isinstance(self.loaded, set):
            self.loaded.add(model_id)
        else:
            self.loaded = True
        return self.status(model_id=model_id)

    def unload_model(self, model_id=""):
        self.unload_calls.append(model_id)
        if isinstance(self.loaded, set):
            if model_id:
                self.loaded.discard(model_id)
            else:
                self.loaded.clear()
        else:
            self.loaded = False
        return self.status(model_id=model_id or None)

    def generate(self, payload):
        self.generate_calls.append(payload)
        return {"job_id": "remote-job-1", "status": "queued"}

    def job_status(self, job_id):
        idx = min(self.job_polls, len(self.job_states) - 1)
        self.job_polls += 1
        return dict(self.job_states[idx])

    def cancel(self):
        self.cancel_calls += 1
        return {"ok": True}

    def download_media(self, media_ref, max_bytes):
        if media_ref.endswith(".png"):
            return b"\x89PNG\r\n\x1a\nfixture", "image/png", f"https://demo.gradio.live{media_ref}"
        return b"\x00\x00\x00\x18ftypmp42fixture", "video/mp4", f"https://demo.gradio.live{media_ref}"


class EasyColabH3ProviderTests(unittest.TestCase):
    def test_frame_and_dimension_snapping(self):
        self.assertEqual(snap_h3_frames(1), 22)
        self.assertEqual(snap_h3_frames(56), 56)
        self.assertEqual(snap_h3_frames(120), 124)
        self.assertEqual(snap_h3_frames(999), 362)
        self.assertEqual(snap_multiple_of_32(1056, default=1056, minimum=256, maximum=1920), 1056)
        self.assertEqual(snap_multiple_of_32(1060, default=1056, minimum=256, maximum=1920), 1056)
        self.assertEqual(snap_multiple_of_32(5472, default=2048, minimum=512, maximum=5472), 5472)

    def test_client_rejects_cross_origin_media_download(self):
        client = EasyColabH3Client("https://demo.gradio.live", "secret-password-value")
        self.assertEqual(
            client._resolve_media_url("/minimax_api/video/test.mp4"),
            "https://demo.gradio.live/minimax_api/video/test.mp4",
        )
        with self.assertRaisesRegex(RuntimeError, "非当前 Colab 云端"):
            client._resolve_media_url("https://evil.example/a.mp4")

    def test_config_masks_password_length_and_reads_local_session(self):
        secret = "ec-synthetic-password-0123456789"
        with tempfile.TemporaryDirectory() as tmp:
            sess_path = Path(tmp) / "session.json"
            sess_path.write_text(
                json.dumps({"url": "https://sess.gradio.live", "password": "sess-password-98765432101234", "sleeping": False}),
                encoding="utf-8",
            )
            with mock.patch.object(app_config, "load_app_settings", return_value={"easycolab": {"password": secret}}), \
                    mock.patch.dict(os.environ, {"EASYCOLAB_SESSION_FILE": str(sess_path)}, clear=False):
                os.environ.pop("EASYCOLAB_URL", None)
                os.environ.pop("EASYCOLAB_PASSWORD", None)
                cfg = app_config.get_easycolab_config()
            self.assertEqual(cfg["password_configured"], True)
            self.assertEqual(cfg["password_length"], len(secret))
            self.assertTrue(cfg["session_detected"])
            self.assertEqual(cfg["effective_base_url"], "https://sess.gradio.live")
            self.assertEqual(cfg["effective_password"], secret)

    def test_config_adopts_fresher_active_session_and_respects_sleeping(self):
        with tempfile.TemporaryDirectory() as tmp:
            sess_path = Path(tmp) / "session.json"
            active_path = Path(tmp) / "active_session.json"

            # 1. Newer active_session.json overrides older session.json
            sess_path.write_text(
                json.dumps({
                    "account": "user@example.com",
                    "url": "https://older-sess.gradio.live",
                    "password": "old-password-0123456789012345",
                    "sleeping": False,
                    "updated_at": 1000.0,
                }),
                encoding="utf-8",
            )
            active_path.write_text(
                json.dumps({
                    "account": "user@example.com",
                    "url": "https://fresher-active.gradio.live/",
                    "password": "new-password-0123456789012345",
                    "sleeping": False,
                    "updated_at": 2000.0,
                }),
                encoding="utf-8",
            )
            env = {
                "EASYCOLAB_SESSION_FILE": str(sess_path),
                "EASYCOLAB_ACTIVE_SESSION_PATH": str(active_path),
            }
            with mock.patch.object(app_config, "load_app_settings", return_value={"easycolab": {}}), \
                    mock.patch.dict(os.environ, env, clear=False):
                os.environ.pop("EASYCOLAB_URL", None)
                os.environ.pop("EASYCOLAB_PASSWORD", None)
                cfg = app_config.get_easycolab_config()
            self.assertTrue(cfg["session_detected"])
            self.assertEqual(cfg["effective_base_url"], "https://fresher-active.gradio.live")
            self.assertEqual(cfg["effective_password"], "new-password-0123456789012345")

            # 2. Newer session.json wins when its timestamp is higher (with password inheritance if active lacks one)
            sess_path.write_text(
                json.dumps({
                    "account": "user@example.com",
                    "url": "https://fresher-sess.gradio.live",
                    "password": "",
                    "sleeping": False,
                    "updated_at": 3000.0,
                }),
                encoding="utf-8",
            )
            with mock.patch.object(app_config, "load_app_settings", return_value={"easycolab": {}}), \
                    mock.patch.dict(os.environ, env, clear=False):
                os.environ.pop("EASYCOLAB_URL", None)
                os.environ.pop("EASYCOLAB_PASSWORD", None)
                cfg = app_config.get_easycolab_config()
            self.assertEqual(cfg["effective_base_url"], "https://fresher-sess.gradio.live")
            self.assertEqual(cfg["effective_password"], "new-password-0123456789012345")

            # 3. Newer sleeping=True overrides older awake session instead of falling back to stale URL
            active_path.write_text(
                json.dumps({
                    "account": "user@example.com",
                    "url": "https://fresher-active.gradio.live",
                    "password": "new-password-0123456789012345",
                    "sleeping": True,
                    "updated_at": 4000.0,
                }),
                encoding="utf-8",
            )
            with mock.patch.object(app_config, "load_app_settings", return_value={"easycolab": {}}), \
                    mock.patch.dict(os.environ, env, clear=False):
                os.environ.pop("EASYCOLAB_URL", None)
                os.environ.pop("EASYCOLAB_PASSWORD", None)
                cfg = app_config.get_easycolab_config()
            self.assertFalse(cfg["session_detected"])
            self.assertEqual(cfg["effective_base_url"], "")

    def test_client_request_json_explains_expired_tunnel_404(self):
        client = EasyColabH3Client("https://demo.gradio.live", "secret-password-value")
        resp_404 = mock.Mock(
            status_code=404,
            ok=False,
            text="<!DOCTYPE html><html><head><title>No interface is running</title></head></html>",
        )
        resp_404.json.side_effect = ValueError("not json")
        with mock.patch("backend.provider_easycolab_h3.requests.request", return_value=resp_404):
            with self.assertRaisesRegex(RuntimeError, "隧道地址已失效或服务未运行（HTTP 404）"):
                client.status()

        resp_502 = mock.Mock(status_code=502, ok=False, text="<html>Bad Gateway</html>")
        resp_502.json.side_effect = ValueError("not json")
        with mock.patch("backend.provider_easycolab_h3.requests.request", return_value=resp_502):
            with self.assertRaisesRegex(RuntimeError, r"^Colab 云端返回了非 JSON 响应（HTTP 502）$"):
                client.status()

    @staticmethod
    def _mock_stream_response(*, status_code=200, headers=None, chunks=(), error_after_chunks=None):
        resp = mock.MagicMock()
        resp.status_code = status_code
        resp.ok = 200 <= status_code < 300
        resp.headers = dict(headers or {})
        resp.__enter__.return_value = resp
        resp.__exit__.return_value = False

        def _iter_content(chunk_size=256 * 1024):
            for chunk in chunks:
                yield chunk
            if error_after_chunks is not None:
                raise error_after_chunks

        resp.iter_content.side_effect = _iter_content
        return resp

    def test_download_media_retries_on_ssl_eof_and_backs_off(self):
        client = EasyColabH3Client("https://demo.gradio.live", "secret-password-value")
        ok_resp = self._mock_stream_response(
            status_code=200,
            headers={"Content-Type": "video/mp4", "Content-Length": "7"},
            chunks=[b"mp4data"],
        )
        side_effects = [
            requests.exceptions.SSLError("UNEXPECTED_EOF_WHILE_READING"),
            requests.exceptions.SSLError("UNEXPECTED_EOF_WHILE_READING"),
            ok_resp,
        ]
        with mock.patch("backend.provider_easycolab_h3.requests.get", side_effect=side_effects) as m_get, \
                mock.patch("backend.provider_easycolab_h3.time.sleep") as m_sleep:
            data, mime, url = client.download_media("/minimax_api/video/test.mp4", 1024)
        self.assertEqual(data, b"mp4data")
        self.assertEqual(mime, "video/mp4")
        self.assertEqual(url, "https://demo.gradio.live/minimax_api/video/test.mp4")
        self.assertEqual(m_get.call_count, 3)
        self.assertEqual([call.args[0] for call in m_sleep.call_args_list], [1.5, 3.0])

    def test_download_media_resumes_with_range_on_midstream_drop(self):
        client = EasyColabH3Client("https://demo.gradio.live", "secret-password-value")
        seen_headers = []

        def fake_get(url, headers=None, **kwargs):
            seen_headers.append(dict(headers or {}))
            if len(seen_headers) == 1:
                return self._mock_stream_response(
                    status_code=200,
                    headers={"Content-Type": "video/mp4", "Content-Length": "10", "ETag": '"v1"'},
                    chunks=[b"12345"],
                    error_after_chunks=requests.exceptions.ChunkedEncodingError("drop"),
                )
            return self._mock_stream_response(
                status_code=206,
                headers={"Content-Range": "bytes 5-9/10", "Content-Length": "5"},
                chunks=[b"67890"],
            )

        with mock.patch("backend.provider_easycolab_h3.requests.get", side_effect=fake_get) as m_get, \
                mock.patch("backend.provider_easycolab_h3.time.sleep"):
            data, mime, _ = client.download_media("/minimax_api/video/test.mp4", 1024, retry_backoff=0)
        self.assertEqual(data, b"1234567890")
        self.assertEqual(mime, "video/mp4")
        self.assertEqual(m_get.call_count, 2)
        self.assertNotIn("Range", seen_headers[0])
        self.assertEqual(seen_headers[1].get("Range"), "bytes=5-")
        self.assertEqual(seen_headers[1].get("If-Range"), '"v1"')

    def test_download_media_retries_truncated_download_and_handles_full_200_fallback(self):
        client = EasyColabH3Client("https://demo.gradio.live", "secret-password-value")
        responses = [
            self._mock_stream_response(
                status_code=200,
                headers={"Content-Type": "video/mp4", "Content-Length": "10"},
                chunks=[b"1234"],
            ),
            self._mock_stream_response(
                status_code=200,
                headers={"Content-Type": "video/mp4", "Content-Length": "10"},
                chunks=[b"0123456789"],
            ),
        ]
        with mock.patch("backend.provider_easycolab_h3.requests.get", side_effect=responses) as m_get, \
                mock.patch("backend.provider_easycolab_h3.time.sleep"):
            data, mime, _ = client.download_media("/minimax_api/video/test.mp4", 1024, retry_backoff=0)
        self.assertEqual(data, b"0123456789")
        self.assertEqual(mime, "video/mp4")
        self.assertEqual(m_get.call_count, 2)

    def test_download_media_retries_502_but_fails_fast_on_non_retryable_errors(self):
        client = EasyColabH3Client("https://demo.gradio.live", "secret-password-value")
        retry_responses = [
            self._mock_stream_response(status_code=502),
            self._mock_stream_response(
                status_code=200,
                headers={"Content-Type": "image/png", "Content-Length": "3"},
                chunks=[b"png"],
            ),
        ]
        with mock.patch("backend.provider_easycolab_h3.requests.get", side_effect=retry_responses) as m_get, \
                mock.patch("backend.provider_easycolab_h3.time.sleep"):
            data, mime, _ = client.download_media("/minimax_api/media/a.png", 1024, retry_backoff=0)
        self.assertEqual(data, b"png")
        self.assertEqual(mime, "image/png")
        self.assertEqual(m_get.call_count, 2)

        non_retry_cases = [
            (self._mock_stream_response(status_code=401), "鉴权失败"),
            (self._mock_stream_response(status_code=404), "HTTP 404"),
            (self._mock_stream_response(status_code=302), "拒绝重定向"),
            (
                self._mock_stream_response(
                    status_code=200,
                    headers={"Content-Length": "2048"},
                    chunks=[b"x" * 16],
                ),
                "超过允许大小上限",
            ),
        ]
        for resp, pattern in non_retry_cases:
            with mock.patch("backend.provider_easycolab_h3.requests.get", return_value=resp) as m_get, \
                    mock.patch("backend.provider_easycolab_h3.time.sleep") as m_sleep:
                with self.assertRaisesRegex(RuntimeError, pattern):
                    client.download_media("/minimax_api/video/test.mp4", 1024)
                self.assertEqual(m_get.call_count, 1)
                m_sleep.assert_not_called()

    def test_download_media_exhausted_retries_reports_attempts_and_cause(self):
        client = EasyColabH3Client("https://demo.gradio.live", "secret-password-value")
        with mock.patch(
            "backend.provider_easycolab_h3.requests.get",
            side_effect=requests.exceptions.SSLError("UNEXPECTED_EOF_WHILE_READING"),
        ) as m_get, mock.patch("backend.provider_easycolab_h3.time.sleep") as m_sleep:
            with self.assertRaisesRegex(RuntimeError, r"重试 3 次.*UNEXPECTED_EOF_WHILE_READING"):
                client.download_media("/minimax_api/video/test.mp4", 1024, max_attempts=3, retry_backoff=1.0)
        self.assertEqual(m_get.call_count, 3)
        self.assertEqual([call.args[0] for call in m_sleep.call_args_list], [1.0, 2.0])

    def test_service_prepare_submit_poll_archive_and_telegram(self):
        with tempfile.TemporaryDirectory() as tmp:
            archive_dir = Path(tmp) / "archive"
            tasks = {}
            sent_docs = []

            def create_task(task_id, prompt, params, status="queued", task_type="easycolab-h3-video"):
                tasks[task_id] = {
                    "task_id": task_id,
                    "prompt": prompt,
                    "params": dict(params),
                    "status": status,
                    "type": task_type,
                }

            def get_task(task_id):
                row = tasks.get(task_id)
                if not row:
                    return None
                return dict(row)

            def update_task(task_id, status, result_file=None, result_files=None, error=None, stage=None, progress=None, progress_text=None):
                row = tasks[task_id]
                row["status"] = status
                if result_file is not None:
                    row["result_file"] = result_file
                if result_files is not None:
                    row["result_files"] = json.loads(result_files) if isinstance(result_files, str) else result_files
                if error is not None:
                    row["error"] = error
                if stage is not None:
                    row["stage"] = stage
                if progress is not None:
                    row["progress"] = progress
                if progress_text is not None:
                    row["progress_text"] = progress_text

            def update_task_status(task_id, status, progress_text="", stage="", progress=0):
                row = tasks[task_id]
                row["status"] = status
                row["progress_text"] = progress_text
                row["stage"] = stage
                row["progress"] = progress

            def update_task_fields(task_id, **fields):
                row = tasks[task_id]
                if "params" in fields and isinstance(fields["params"], str):
                    fields["params"] = json.loads(fields["params"])
                row.update(fields)

            fake_client = FakeClient(loaded=False)
            service = EasyColabH3Service(
                get_config=lambda: {
                    "base_url": "https://demo.gradio.live",
                    "effective_base_url": "https://demo.gradio.live",
                    "effective_password": "demo-password-0123456789012345",
                    "auto_load_model": True,
                    "task_timeout_seconds": 300,
                },
                create_task=create_task,
                get_task=get_task,
                get_all_tasks=lambda limit=5000: list(tasks.values()),
                update_task=update_task,
                update_task_status=update_task_status,
                update_task_fields=update_task_fields,
                daily_output_dir=lambda: archive_dir,
                send_document=lambda path, caption: sent_docs.append((Path(path).name, caption)),
                probe_video_metadata=lambda p: {"width": 1056, "height": 608, "fps": 24, "duration_seconds": 5.17},
            )
            service._client = lambda cfg=None: fake_client

            img_tok = service.upload(b"\x89PNG\r\n\x1a\nref", "char.png", "image/png")["upload_token"]
            aud_tok = service.upload(b"RIFF....WAVEfmt ", "voice.wav", "audio/wav")["upload_token"]

            kind, prompt, spec, body, pub = service._prepare({
                "kind": "video",
                "model_id": "minimax_h3_10eros_max",
                "task_mode": "multiref",
                "prompt": "The woman from <Picture 1> (<Audio 1>) smiles.",
                "parameters": {
                    "width": 1056,
                    "height": 608,
                    "num_frames": 120,
                    "num_inference_steps": 8,
                    "ref_image_size": "max",
                    "soundscape_prompt": "soft rain",
                },
                "image_upload_tokens": [img_tok],
                "audio_upload_tokens": [aud_tok],
            })
            self.assertEqual(kind, "video")
            self.assertEqual(body["num_frames"], 124)
            self.assertEqual(body["ref_image_size"], "max")
            self.assertEqual(len(body["ref_images_base64"]), 1)
            self.assertTrue(body["ref_audio_base64"])
            self.assertNotIn("ref_images_base64", pub)

            create_task("easycolab_h3_test1", prompt, {"provider": "easycolab_h3", "kind": "video", "model_id": spec["id"], "model_label": spec["label"], "parameters": pub, "telegram_enabled": True})
            with mock.patch("backend.services.easycolab_h3_generation.time.sleep", return_value=None):
                service.run("easycolab_h3_test1", body)

            self.assertEqual(fake_client.load_calls, ["minimax_h3_10eros_max"])
            self.assertEqual(len(fake_client.generate_calls), 1)
            task = tasks["easycolab_h3_test1"]
            self.assertEqual(task["status"], "succeeded")
            self.assertEqual(task["params"]["remote_job_id"], "remote-job-1")
            self.assertEqual(task["params"]["width"], 1056)
            self.assertEqual(len(sent_docs), 1)
            archived_mp4 = archive_dir / task["result_file"]
            self.assertTrue(archived_mp4.is_file())
            sidecar = archived_mp4.with_suffix(".txt").read_text(encoding="utf-8")
            self.assertIn("The woman from <Picture 1>", sidecar)
            self.assertIn("Soundscape: soft rain", sidecar)

    def test_recover_fails_unconfirmed_and_resumes_confirmed(self):
        tasks = {
            "ec_unknown": {"task_id": "ec_unknown", "type": "easycolab-h3-video", "status": "queued", "params": {}},
            "ec_known": {"task_id": "ec_known", "type": "easycolab-h3-image", "status": "queued", "params": {"remote_job_id": "r1"}},
        }
        resumed = []

        service = EasyColabH3Service(
            get_config=lambda: {},
            create_task=lambda *a, **kw: None,
            get_task=lambda tid: tasks.get(tid),
            get_all_tasks=lambda limit=5000: list(tasks.values()),
            update_task=lambda tid, status, error=None, **kw: tasks[tid].update({"status": status, "error": error}),
            update_task_status=lambda *a, **kw: None,
            update_task_fields=lambda *a, **kw: None,
            daily_output_dir=lambda: Path("."),
            send_document=lambda *a, **kw: None,
        )
        service.run = lambda tid: resumed.append(tid)
        service.recover()
        deadline = time.time() + 2
        while time.time() < deadline and "ec_known" not in resumed:
            time.sleep(0.02)
        self.assertEqual(tasks["ec_unknown"]["status"], "failed")
        self.assertIn("ec_known", resumed)

    def test_client_unload_model_sends_expected_payload(self):
        client = EasyColabH3Client("https://demo.gradio.live", "secret-pw")
        ok_resp = mock.Mock(status_code=200, ok=True)
        ok_resp.json.return_value = {"ok": True, "loaded_model_ids": []}
        with mock.patch("backend.provider_easycolab_h3.requests.request", return_value=ok_resp) as req:
            res = client.unload_model("minimax_h3_10eros_max")
        self.assertTrue(res["ok"])
        self.assertEqual(req.call_args.args[:2], ("POST", "https://demo.gradio.live/minimax_api/unload_model"))
        self.assertEqual(req.call_args.kwargs["json"], {"model_id": "minimax_h3_10eros_max"})

    def test_catalog_sequential_model_states_cache_and_touch_activity(self):
        fake_client = FakeClient(loaded={"minimax_h3_image"}, downloaded=(0, 4))
        fake_client.downloaded_by_model = {
            "minimax_h3_10eros_max": (4, 4),
            "minimax_h3_sulphur3": (1, 4),
            "minimax_h3": (0, 4),
            "minimax_h3_image": (4, 4),
        }
        fake_client.is_downloading = False
        touches = []
        fake_runtime = mock.Mock()
        fake_runtime.summary_for_node.return_value = {"has_accounts": True, "state": "connected"}
        fake_runtime.touch_activity.side_effect = lambda: touches.append("touch")

        service = EasyColabH3Service(
            get_config=lambda: {
                "effective_base_url": "https://demo.gradio.live",
                "effective_password": "pw",
                "auto_load_model": True,
            },
            create_task=lambda *a, **kw: None,
            get_task=lambda tid: None,
            get_all_tasks=lambda limit=5000: [],
            update_task=lambda *a, **kw: None,
            update_task_status=lambda *a, **kw: None,
            update_task_fields=lambda *a, **kw: None,
            daily_output_dir=lambda: Path("."),
            send_document=lambda *a, **kw: None,
            colab_runtime=fake_runtime,
        )
        service._client = lambda cfg=None: fake_client

        first = service.catalog()
        self.assertTrue(first["connected"])
        self.assertEqual(first["gpu"]["disk_free_gb"], 120.0)
        self.assertEqual(first["model_states"]["minimax_h3_10eros_max"]["all_downloaded"], True)
        self.assertEqual(first["model_states"]["minimax_h3_sulphur3"]["downloaded_count"], 1)
        self.assertEqual(first["model_states"]["minimax_h3"]["all_downloaded"], False)
        self.assertEqual(first["model_states"]["minimax_h3_image"]["model_loaded"], True)
        calls_after_first = fake_client.status_calls

        # Cached within TTL -> no additional client.status calls.
        cached = service.catalog()
        self.assertEqual(fake_client.status_calls, calls_after_first)
        self.assertEqual(cached["model_states"]["minimax_h3_sulphur3"]["downloaded_count"], 1)

        # Force refresh bypasses cache.
        service.catalog(force=True)
        self.assertGreater(fake_client.status_calls, calls_after_first)

        # Download & unload invalidate cache and touch runtime activity.
        dl_res = service.download_model("minimax_h3")
        self.assertTrue(dl_res["ok"])
        self.assertEqual(dl_res["model_id"], "minimax_h3")
        self.assertIsNone(service._catalog_cache)
        ul_res = service.unload_model("minimax_h3_image")
        self.assertTrue(ul_res["ok"])
        self.assertEqual(fake_client.unload_calls, ["minimax_h3_image"])
        self.assertGreaterEqual(len(touches), 2)

        with self.assertRaises(ValueError):
            service.download_model("unknown_model")
        with self.assertRaises(ValueError):
            service.unload_model("unknown_model")

    def test_ensure_model_loaded_auto_downloads_then_loads_and_aborts_on_failure(self):
        fake_client = FakeClient(loaded=False, downloaded=(0, 4))
        fake_client.downloaded_by_model["minimax_h3_10eros_max"] = (0, 4)
        fake_client.download_polls_remaining = 1
        touches = []
        stages = []
        fake_runtime = mock.Mock()
        fake_runtime.touch_activity.side_effect = lambda: touches.append("touch")

        service = EasyColabH3Service(
            get_config=lambda: {"effective_base_url": "https://demo.gradio.live"},
            create_task=lambda *a, **kw: None,
            get_task=lambda tid: {"task_id": tid, "status": "queued"},
            get_all_tasks=lambda limit=5000: [],
            update_task=lambda *a, **kw: None,
            update_task_status=lambda tid, st, text="", stage="", progress=0: stages.append((stage, progress, text)),
            update_task_fields=lambda *a, **kw: None,
            daily_output_dir=lambda: Path("."),
            send_document=lambda *a, **kw: None,
            colab_runtime=fake_runtime,
        )
        with mock.patch("backend.services.easycolab_h3_generation.time.sleep", return_value=None):
            service._ensure_model_loaded(
                "t-dl-1",
                fake_client,
                "minimax_h3_10eros_max",
                auto_load=True,
                deadline=time.monotonic() + 60,
            )

        self.assertEqual(fake_client.download_calls, ["minimax_h3_10eros_max"])
        self.assertEqual(fake_client.load_calls, ["minimax_h3_10eros_max"])
        self.assertTrue(any(st == "downloading_model" for st, _, _ in stages))
        self.assertTrue(any(st == "loading_model" for st, _, _ in stages))
        self.assertGreaterEqual(len(touches), 2)

        # Incomplete abort triggers clear RuntimeError.
        fail_client = FakeClient(loaded=False, downloaded=(0, 4))
        fail_client.downloaded_by_model["minimax_h3_10eros_max"] = (0, 4)
        fail_client.download_polls_remaining = 1
        fail_client.fail_download_midway = True
        with mock.patch("backend.services.easycolab_h3_generation.time.sleep", return_value=None):
            with self.assertRaisesRegex(RuntimeError, "未能完成|权重下载"):
                service._ensure_model_loaded(
                    "t-dl-fail",
                    fail_client,
                    "minimax_h3_10eros_max",
                    auto_load=True,
                    deadline=time.monotonic() + 60,
                )

    def test_routes_download_unload_and_catalog_refresh(self):
        from backend.routes.easycolab_h3_routes import create_router

        service = mock.Mock()
        service.catalog.return_value = {"ok": True}
        service.download_model.return_value = {"ok": True, "model_id": "minimax_h3"}
        service.unload_model.return_value = {"ok": True, "model_id": ""}
        router = create_router(service)

        def make_handler(path, body=None):
            sent = []
            handler = mock.Mock()
            handler.path = path
            handler.require_auth.return_value = True
            handler.read_json_body.return_value = body
            handler.send_json.side_effect = lambda data, code=200: sent.append((code, data))
            return handler, sent

        h1, s1 = make_handler("/api/easycolab_h3/catalog?refresh=1")
        self.assertTrue(router.dispatch(h1, "GET", "/api/easycolab_h3/catalog"))
        service.catalog.assert_called_once_with(force=True)
        self.assertEqual(s1[0][0], 200)

        h2, s2 = make_handler("/api/easycolab_h3/download_model", {"model_id": "minimax_h3"})
        self.assertTrue(router.dispatch(h2, "POST", "/api/easycolab_h3/download_model"))
        service.download_model.assert_called_once_with("minimax_h3")
        self.assertEqual(s2[0][1]["model_id"], "minimax_h3")

        h3, s3 = make_handler("/api/easycolab_h3/unload_model", {"model_id": ""})
        self.assertTrue(router.dispatch(h3, "POST", "/api/easycolab_h3/unload_model"))
        service.unload_model.assert_called_once_with("")
        self.assertEqual(s3[0][0], 200)

    def test_catalog_and_ops_register_missing_cloud_models_expose_ram_and_block_fallback(self):
        from backend.provider_easycolab_h3 import MODEL_CATALOG

        img_spec = MODEL_CATALOG["minimax_h3_image"]
        self.assertEqual(img_spec["repo_id"], "Comfy-Org/MiniMax-H3-Image")
        self.assertNotIn("cloud_registration", img_spec)
        i2i_mode = next(m for m in img_spec["modes"] if m["id"] == "i2i_edit")
        self.assertEqual(i2i_mode["max_images"], 9)

        class PinnedCloudClient:
            def __init__(self, *, allow_register=True, with_comfy_img_addon=True):
                self.allow_register = allow_register
                self.selected = "minimax_h3_sulphur3"
                self.registered = {
                    "minimax_h3_10eros_max": (3, 4),
                    "minimax_h3_sulphur3": (3, 6),
                }
                if with_comfy_img_addon:
                    self.registered["minimax_h3_image"] = (0, 3)
                self.select_calls = []
                self.download_calls = []
                self.load_calls = []
                self.loaded = set()

            def status(self, model_id=None, *, touch=False):
                if model_id and model_id in self.registered:
                    self.selected = model_id
                dl, total = self.registered[self.selected]
                return {
                    "ok": True,
                    "gpu_name": "NVIDIA RTX PRO 6000 Blackwell Server Edition",
                    "cuda_available": True,
                    "vram_free_gb": 94.4,
                    "vram_total_gb": 95.0,
                    "vram_used_gb": 0.6,
                    "ram_free_gb": 173.0,
                    "ram_total_gb": 176.9,
                    "ram_used_gb": 3.9,
                    "shm_free_gb": 88.0,
                    "shm_total_gb": 88.0,
                    "disk_free_gb": 172.1,
                    "disk_total_gb": 235.7,
                    "selected_model_id": self.selected,
                    "model_loaded": self.selected in self.loaded,
                    "loaded_model_ids": sorted(self.loaded),
                    "is_loading_vram": False,
                    "is_downloading": False,
                    "task_progress": 0.0,
                    "task_message": "就绪",
                    "downloaded_count": dl,
                    "total_count": total,
                    "all_downloaded": total > 0 and dl >= total,
                    "current_model": "未加载",
                }

            def select_model(self, model_id, **kwargs):
                self.select_calls.append((model_id, dict(kwargs)))
                if self.allow_register and model_id == "minimax_h3":
                    self.registered[model_id] = (0, 29)
                    self.selected = model_id
                return self.status()

            def download_model(self, model_id, **kwargs):
                self.download_calls.append((model_id, dict(kwargs)))
                if model_id in self.registered:
                    self.selected = model_id
                elif self.allow_register and kwargs.get("repo_id"):
                    self.select_model(model_id, **kwargs)
                return self.status()

            def load_model(self, model_id, **kwargs):
                self.load_calls.append((model_id, dict(kwargs)))
                if model_id in self.registered:
                    self.selected = model_id
                    self.loaded.add(model_id)
                elif self.allow_register and kwargs.get("repo_id"):
                    self.select_model(model_id, **kwargs)
                return self.status()

        def make_service(client):
            svc = EasyColabH3Service(
                get_config=lambda: {
                    "effective_base_url": "https://demo.trycloudflare.com",
                    "effective_password": "pw",
                    "auto_load_model": True,
                },
                create_task=lambda *a, **kw: None,
                get_task=lambda tid: {"task_id": tid, "status": "queued"},
                get_all_tasks=lambda limit=5000: [],
                update_task=lambda *a, **kw: None,
                update_task_status=lambda *a, **kw: None,
                update_task_fields=lambda *a, **kw: None,
                daily_output_dir=lambda: Path("."),
                send_document=lambda *a, **kw: None,
            )
            svc._client = lambda cfg=None: client
            return svc

        cloud = PinnedCloudClient(allow_register=True, with_comfy_img_addon=True)
        svc = make_service(cloud)
        cat = svc.catalog(force=True)
        self.assertTrue(cat["connected"])
        self.assertEqual(cat["gpu"]["ram_free_gb"], 173.0)
        self.assertEqual(cat["gpu"]["ram_total_gb"], 176.9)
        self.assertEqual(cat["gpu"]["shm_free_gb"], 88.0)
        # Video minimax_h3 is dynamically registered; H3-Image uses pre-registered 3-file ComfyUI pack.
        self.assertEqual(cat["model_states"]["minimax_h3"]["downloaded_count"], 0)
        self.assertEqual(cat["model_states"]["minimax_h3"]["total_count"], 29)
        self.assertEqual(cat["model_states"]["minimax_h3_image"]["downloaded_count"], 0)
        self.assertEqual(cat["model_states"]["minimax_h3_image"]["total_count"], 3)
        self.assertTrue(cat["model_states"]["minimax_h3_image"]["cloud_registered"])
        # Cloud SELECTED_MODEL_ID restored back to initial_selected after loop.
        self.assertEqual(cloud.selected, "minimax_h3_sulphur3")
        self.assertFalse(any(mid == "minimax_h3_image" for mid, _ in cloud.select_calls))

        # Direct download_model / load_model switch target cleanly without legacy Diffusers kwargs.
        dl = svc.download_model("minimax_h3_image")
        self.assertEqual(dl["selected_model_id"], "minimax_h3_image")
        self.assertEqual(dl["total_count"], 3)
        self.assertEqual(cloud.download_calls[-1][1], {})

        ld = svc.load_model("minimax_h3_image")
        self.assertEqual(ld["selected_model_id"], "minimax_h3_image")
        self.assertTrue(ld["model_loaded"])
        self.assertEqual(cloud.load_calls[-1][1], {})

        # i2i_edit keeps first_frame_base64 for upstream guard without duplicating last_frame_base64.
        t1 = svc.upload(b"\x89PNG\r\n\x1a\n1", "r1.png", "image/png")["upload_token"]
        t2 = svc.upload(b"\x89PNG\r\n\x1a\n2", "r2.png", "image/png")["upload_token"]
        t3 = svc.upload(b"\x89PNG\r\n\x1a\n3", "r3.png", "image/png")["upload_token"]
        _, _, _, img_payload, img_pub = svc._prepare({
            "kind": "image",
            "model_id": "minimax_h3_image",
            "task_mode": "i2i_edit",
            "prompt": "merge <Picture 1> <Picture 2> <Picture 3>",
            "image_upload_tokens": [t1, t2, t3],
            "parameters": {"width": 2176, "height": 3840},
        })
        self.assertEqual(len(img_payload["ref_images_base64"]), 3)
        self.assertEqual(img_payload["first_frame_base64"], img_payload["ref_images_base64"][0])
        self.assertNotIn("last_frame_base64", img_payload)
        self.assertEqual(img_pub["reference_image_count"], 3)

        # If cloud lacks minimax_h3_image, NEVER attribute Sulphur-3's counts or fall back to Sulphur-3.
        broken_cloud = PinnedCloudClient(allow_register=False, with_comfy_img_addon=False)
        broken_svc = make_service(broken_cloud)
        broken_cat = broken_svc.catalog(force=True)
        self.assertFalse(broken_cat["model_states"]["minimax_h3_image"]["cloud_registered"])
        self.assertEqual(broken_cat["model_states"]["minimax_h3_image"]["total_count"], 0)
        self.assertEqual(broken_cat["model_states"]["minimax_h3_image"]["downloaded_count"], 0)
        with self.assertRaisesRegex(RuntimeError, "阻止误操作"):
            broken_svc.download_model("minimax_h3_image")
        with self.assertRaisesRegex(RuntimeError, "阻止误操作"):
            broken_svc.load_model("minimax_h3_image")
        with self.assertRaisesRegex(RuntimeError, "未能注册或识别模型 minimax_h3_image"):
            broken_svc._ensure_model_loaded(
                "t-img-1",
                broken_cloud,
                "minimax_h3_image",
                auto_load=True,
                deadline=time.monotonic() + 60,
            )

    def test_asset_index_and_video_archive_classify_easycolab_h3(self):
        from backend import asset_index
        from backend.routes.asset_routes import handle_assets
        from backend.services.archive_video import _VIDEO_PROVIDER_LABELS

        image_task = {
            "task_id": "easycolab_h3_img_1",
            "type": "easycolab-h3-image",
            "params": {
                "provider": "easycolab_h3",
                "kind": "image",
                "model_id": "minimax_h3_image",
                "model_label": "MiniMax-H3-Image (33B · 4K)",
            },
        }
        video_task = {
            "task_id": "easycolab_h3_vid_1",
            "type": "easycolab-h3-video",
            "params": {
                "provider": "easycolab_h3",
                "kind": "video",
                "model_id": "minimax_h3_10eros_max",
                "model_label": "10Eros-Max (H3 无限制 · 8 步)",
            },
        }
        self.assertEqual(asset_index._provider_group(image_task), "easycolab_h3")
        self.assertEqual(asset_index._provider_group(video_task), "easycolab_h3")
        self.assertEqual(asset_index._provider_group({"params": {"provider": "easycolab_h3"}}), "easycolab_h3")
        self.assertEqual(asset_index._provider_label("easycolab_h3"), "Colab H3")
        self.assertEqual(asset_index._main_model_label(image_task["params"], "easycolab_h3"), "Colab · H3-Image")
        self.assertEqual(asset_index._main_model_label(video_task["params"], "easycolab_h3"), "Colab · 10Eros-Max")
        self.assertEqual(
            asset_index._infer_archive_provider(Path("/tmp/2026-11-30/easycolab_h3_abc_1.png")),
            "easycolab_h3",
        )
        self.assertEqual(_VIDEO_PROVIDER_LABELS["easycolab-h3-video"], "Colab H3")

        captured = {}
        handler = mock.Mock()
        handle_assets(
            handler,
            mock.Mock(query="filter=easycolab_h3&limit=20&offset=0"),
            invalidate_cache=lambda: None,
            list_assets=lambda **kw: captured.update(kw) or {"assets": []},
        )
        self.assertEqual(captured["provider"], "easycolab_h3")

    def test_image_presets_include_8mp_and_image_task_records_timing(self):
        from backend.provider_easycolab_h3 import IMAGE_SIZE_PRESETS
        from backend.services.generation_timing import normalize_generation_timing

        preset_map = {item["value"]: item for item in IMAGE_SIZE_PRESETS}
        for key in ("2176x3840", "3840x2176", "2496x3328", "3328x2496", "2880x2880", "3072x5472"):
            self.assertIn(key, preset_map)
            self.assertEqual(preset_map[key]["width"] % 32, 0)
            self.assertEqual(preset_map[key]["height"] % 32, 0)

        with tempfile.TemporaryDirectory() as tmp:
            archive_dir = Path(tmp) / "archive"
            tasks = {}

            def create_task(task_id, prompt, params, status="queued", task_type="easycolab-h3-image"):
                tasks[task_id] = {
                    "task_id": task_id,
                    "prompt": prompt,
                    "params": dict(params),
                    "status": status,
                    "type": task_type,
                }

            def update_task(task_id, status, **kwargs):
                row = tasks[task_id]
                row["status"] = status
                for k, v in kwargs.items():
                    if v is not None:
                        row[k] = v

            def update_task_fields(task_id, **fields):
                row = tasks[task_id]
                if "params" in fields and isinstance(fields["params"], str):
                    fields["params"] = json.loads(fields["params"])
                row.update(fields)

            class ImageClient(FakeClient):
                def __init__(self):
                    super().__init__(loaded=True)
                    self.job_states = [
                        {
                            "job_id": "remote-img-1",
                            "status": "completed",
                            "progress": 1.0,
                            "elapsed": 86.4,
                            "filename": "out.png",
                            "video_url": "/minimax_api/video/out.png",
                            "completed_videos": [
                                {"filename": "out.png", "video_url": "/minimax_api/video/out.png", "seed": 778899}
                            ],
                        }
                    ]

            svc = EasyColabH3Service(
                get_config=lambda: {
                    "effective_base_url": "https://demo.gradio.live",
                    "effective_password": "demo-password-0123456789012345",
                    "auto_load_model": True,
                    "task_timeout_seconds": 300,
                },
                create_task=create_task,
                get_task=lambda tid: dict(tasks[tid]) if tid in tasks else None,
                get_all_tasks=lambda limit=5000: list(tasks.values()),
                update_task=update_task,
                update_task_status=lambda *a, **kw: None,
                update_task_fields=update_task_fields,
                daily_output_dir=lambda: archive_dir,
                send_document=lambda *a, **kw: None,
            )
            fake_client = ImageClient()
            svc._client = lambda cfg=None: fake_client

            with mock.patch.object(svc, "_spawn"):
                submitted = svc.submit({
                    "kind": "image",
                    "model_id": "minimax_h3_image",
                    "task_mode": "t2i",
                    "prompt": "editorial portrait",
                    "parameters": {"width": 2176, "height": 3840},
                })
                task_id = submitted["task_id"]
                self.assertEqual(tasks[task_id]["params"]["main_model"], "Colab · H3-Image")
                task_body = {
                    "model_id": "minimax_h3_image",
                    "task_mode": "t2i",
                    "visual_prompt": "editorial portrait",
                    "width": 2176,
                    "height": 3840,
                }
                with mock.patch.object(svc, "_ensure_model_loaded"):
                    # monotonic calls in run(): deadline, load_start, load_end, while_check, archive_start, archive_end
                    with mock.patch(
                        "backend.services.easycolab_h3_generation.time.monotonic",
                        side_effect=[0.0, 100.0, 225.4, 226.0, 230.0, 234.8, 235.0, 236.0],
                    ):
                        svc.run(task_id, task_body)

            final_task = tasks[task_id]
            final_params = final_task["params"]
            self.assertEqual(final_task["status"], "succeeded_no_telegram", msg=final_task.get("error"))
            self.assertEqual(final_params["seed"], 778899)
            self.assertEqual(final_params["elapsed_seconds"], 86.4)
            self.assertEqual(final_params["model_load_seconds"], 125.4)
            self.assertEqual(final_params["archive_seconds"], 4.8)
            self.assertIn("云端推理 86.4s", final_task["progress_text"])
            self.assertIn("模型加载 125.4s", final_task["progress_text"])
            self.assertIn("下载归档 4.8s", final_task["progress_text"])
            self.assertEqual(normalize_generation_timing(final_params), {})

    def test_download_and_catalog_stream_deduplicated_progress_logs_to_colab_summary(self):
        runtime_logs: list[str] = []

        class FakeColabManager:
            def append_runtime_log(self, line: str, *, deduplicate: bool = True) -> bool:
                body = str(line or "").strip()
                if not body:
                    return False
                if deduplicate and runtime_logs and runtime_logs[-1].split("] ", 1)[-1] == body:
                    return False
                runtime_logs.append(f"[22:15:00] {body}")
                return True

            def summary_for_node(self):
                return {"has_accounts": True, "state": "connected", "logs": list(runtime_logs)}

            def touch_activity(self):
                pass

        state = {
            "downloading": False,
            "prog": 0.0,
            "msg": "就绪",
            "dl_s3": 2,
            "all_s3": False,
        }

        class PollClient:
            def download_model(self, model_id, **_kw):
                state["downloading"] = True
                state["prog"] = 0.05
                state["msg"] = "[3/6] 准备下载"
                return {
                    "selected_model_id": model_id,
                    "downloaded_count": state["dl_s3"],
                    "total_count": 6,
                    "all_downloaded": False,
                    "is_downloading": True,
                    "is_loading_vram": False,
                    "task_progress": state["prog"],
                    "task_message": state["msg"],
                    "loaded_model_ids": [],
                }

            def status(self, model_id=None, **_kw):
                mid = model_id or "minimax_h3_sulphur3"
                is_s3 = mid == "minimax_h3_sulphur3"
                return {
                    "selected_model_id": mid,
                    "downloaded_count": state["dl_s3"] if is_s3 else 0,
                    "total_count": 6 if is_s3 else 4,
                    "all_downloaded": state["all_s3"] if is_s3 else False,
                    "model_loaded": False,
                    "loaded_model_ids": [],
                    "is_downloading": state["downloading"],
                    "is_loading_vram": False,
                    "task_progress": state["prog"],
                    "task_message": state["msg"],
                    "gpu_name": "NVIDIA RTX PRO 6000",
                    "vram_free_gb": 94.4,
                    "vram_total_gb": 95.0,
                }

        mgr = FakeColabManager()
        svc = EasyColabH3Service(
            get_config=lambda: {"effective_base_url": "https://demo.gradio.live", "effective_password": "pw"},
            create_task=lambda *a, **kw: None,
            get_task=lambda _tid: None,
            get_all_tasks=lambda limit=5000: [],
            update_task=lambda *a, **kw: None,
            update_task_status=lambda *a, **kw: None,
            update_task_fields=lambda *a, **kw: None,
            daily_output_dir=lambda: Path("."),
            send_document=lambda *a, **kw: None,
            colab_runtime=mgr,
        )
        fake_client = PollClient()
        svc._client = lambda cfg=None: fake_client

        dl_res = svc.download_model("minimax_h3_sulphur3")
        self.assertTrue(dl_res["ok"])
        self.assertTrue(any("[模型下载] 开始下载 Sulphur-3" in ln for ln in runtime_logs))

        state["prog"] = 0.36
        state["msg"] = "[3/5] 正在 8 线程极速下载 qwen3vl.safetensors..."
        cat1 = svc.catalog(force=True)
        self.assertTrue(any("[模型下载] 36% · [3/5] 正在 8 线程极速下载" in ln for ln in cat1["colab"]["logs"]))

        # Same progress message on next poll is deduplicated.
        count_before_dup = len(runtime_logs)
        svc.catalog(force=True)
        self.assertEqual(len(runtime_logs), count_before_dup)

        # Completion transitions active op cleanly and appends completion line in the same catalog response.
        state["downloading"] = False
        state["prog"] = 1.0
        state["msg"] = "就绪"
        state["dl_s3"] = 6
        state["all_s3"] = True
        cat_done = svc.catalog(force=True)
        self.assertTrue(any("[模型下载] Sulphur-3 权重已下载完成（6/6）" in ln for ln in cat_done["colab"]["logs"]))

    def test_triprism_catalog_and_prepare_modes(self):
        from backend.provider_easycolab_h3 import MODEL_CATALOG
        from backend.services.easycolab_h3_generation import EasyColabH3Service

        spec = MODEL_CATALOG["minimax_h3_triprism"]
        self.assertEqual(spec["kind"], "video")
        self.assertEqual(spec["default_mode"], "t2va")
        self.assertEqual(spec["repo_id"], "OliviaRossi/Minimax-H3-Sulphur3-10Erosmax-SingularityV2-TriPrism")
        self.assertTrue(spec["supports_audio_ref"])
        self.assertEqual([m["id"] for m in spec["modes"]], ["t2va", "multiref", "fl2va"])

        svc = EasyColabH3Service(
            get_config=lambda: {},
            create_task=lambda *a, **kw: None,
            get_task=lambda _tid: None,
            get_all_tasks=lambda limit=5000: [],
            update_task=lambda *a, **kw: None,
            update_task_status=lambda *a, **kw: None,
            update_task_fields=lambda *a, **kw: None,
            daily_output_dir=lambda: Path("."),
            send_document=lambda *a, **kw: None,
        )
        # 1) t2va mode
        kind, _prompt, _sp, payload, pub = svc._prepare({
            "model_id": "minimax_h3_triprism",
            "prompt": "ocean sunset waves",
            "parameters": {"task_mode": "t2va", "width": 1056, "height": 608, "num_frames": 124, "num_inference_steps": 8},
        })
        self.assertEqual(kind, "video")
        self.assertEqual(payload["model_id"], "minimax_h3_triprism")
        self.assertEqual(payload["task_mode"], "t2va")
        self.assertEqual(pub["num_inference_steps"], 8)

        # 2) multiref mode with image + audio
        img_tok = svc.upload(b"PNGDATA", "ref.png", "image/png")["upload_token"]
        aud_tok = svc.upload(b"RIFFDATA", "voice.wav", "audio/wav")["upload_token"]
        _kind2, _p2, _sp2, payload2, pub2 = svc._prepare({
            "model_id": "minimax_h3_triprism",
            "prompt": "speaking in <Audio 1> voice beside <Picture 1>",
            "image_upload_tokens": [img_tok],
            "audio_upload_tokens": [aud_tok],
            "parameters": {"task_mode": "multiref"},
        })
        self.assertEqual(payload2["task_mode"], "multiref")
        self.assertEqual(len(payload2["ref_images_base64"]), 1)
        self.assertTrue(payload2["ref_audio_base64"])
        self.assertTrue(pub2["reference_audio_attached"])

        # 3) fl2va mode
        first_tok = svc.upload(b"PNG1", "f.png", "image/png")["upload_token"]
        _kind3, _p3, _sp3, payload3, _pub3 = svc._prepare({
            "model_id": "minimax_h3_triprism",
            "prompt": "smooth camera push in",
            "image_upload_tokens": [first_tok],
            "parameters": {"task_mode": "fl2va"},
        })
        self.assertEqual(payload3["task_mode"], "fl2va")
        self.assertTrue(payload3["first_frame_base64"])

    def test_sulphur3_pih3_catalog_and_prepare(self):
        from backend.provider_easycolab_h3 import MODEL_CATALOG
        from backend.services.easycolab_h3_generation import EasyColabH3Service

        spec = MODEL_CATALOG["minimax_h3_sulphur3_pih3"]
        self.assertEqual(spec["kind"], "video")
        self.assertEqual(spec["default_mode"], "t2va")
        self.assertEqual(spec["repo_id"], "SulphurAI/Sulphur-3")
        self.assertTrue(spec["steps_range"]["fixed"])
        self.assertEqual(spec["defaults"]["num_inference_steps"], 4)
        self.assertEqual([m["id"] for m in spec["modes"]], ["t2va", "fl2va"])

        svc = EasyColabH3Service(
            get_config=lambda: {},
            create_task=lambda *a, **kw: None,
            get_task=lambda _tid: None,
            get_all_tasks=lambda limit=5000: [],
            update_task=lambda *a, **kw: None,
            update_task_status=lambda *a, **kw: None,
            update_task_fields=lambda *a, **kw: None,
            daily_output_dir=lambda: Path("."),
            send_document=lambda *a, **kw: None,
        )
        kind, _prompt, _sp, payload, pub = svc._prepare({
            "model_id": "minimax_h3_sulphur3_pih3",
            "prompt": "golden twilight scene",
            "parameters": {"task_mode": "t2va", "width": 1344, "height": 768, "num_frames": 362, "num_inference_steps": 4},
        })
        self.assertEqual(kind, "video")
        self.assertEqual(payload["model_id"], "minimax_h3_sulphur3_pih3")
        self.assertEqual(payload["num_inference_steps"], 4)
        self.assertEqual(payload["num_frames"], 362)
        self.assertEqual(pub["num_inference_steps"], 4)
        self.assertNotIn("corrector_enabled", payload)

    def test_download_speed_enrichment_and_inplace_log_keys(self):
        from backend.colab_runtime.manager import ColabRuntimeManager
        from backend.services.easycolab_h3_generation import (
            EasyColabH3Service,
            download_log_replace_key,
            enrich_download_status_message,
            extract_console_download_telemetry,
        )

        # Console bar fallback enrichment
        bars = [
            "[23:00:01] some log",
            "─── 实时下载/采样进度流 ───",
            "Sulphur3_10ErosMax_SingularityV2_TriPRISM_dmad_pdmd_realism_bf16.safetensors: 42%|████      | 15.77G/37.54G [00:31<00:43, 512.3MB/s]",
        ]
        tel = extract_console_download_telemetry(bars, "[4/4] 正在 8 线程极速下载 Sulphur3_10ErosMax_SingularityV2_TriPRISM_dmad_pdmd_realism_bf16.safetensors...")
        self.assertEqual(tel["speed"], "512.3MB/s")
        self.assertEqual(tel["eta"], "00:43")

        enriched, speed = enrich_download_status_message("[4/4] 正在 8 线程极速下载 Sulphur3_10ErosMax_SingularityV2_TriPRISM_dmad_pdmd_realism_bf16.safetensors...", bars)
        self.assertEqual(speed, "512.3MB/s")
        self.assertIn("512.3MB/s", enriched)
        self.assertIn("剩余 00:43", enriched)

        # Does not double-append when speed is already present in task_message
        direct = "[4/4] 正在下载 TriPRISM.safetensors (15.77/37.54 GB · 42% · 512.3 MB/s · 剩余 43s)"
        unchanged, speed2 = enrich_download_status_message(direct, bars)
        self.assertEqual(unchanged, direct)
        self.assertEqual(speed2, "512.3 MB/s")
        self.assertEqual(download_log_replace_key("minimax_h3_triprism", direct), "download:minimax_h3_triprism:[4/4]")

        # Integration with ColabRuntimeManager + catalog() polling
        with tempfile.TemporaryDirectory() as tmp:
            mgr = ColabRuntimeManager(Path(tmp), get_config=lambda: {})
            state = {"tick": 1, "speed": "410.5 MB/s"}

            class _SpeedClient:
                def status(self, model_id=None, **_kw):
                    mid = model_id or "minimax_h3_triprism"
                    return {
                        "selected_model_id": mid,
                        "downloaded_count": 3 if mid == "minimax_h3_triprism" else 0,
                        "total_count": 4,
                        "all_downloaded": False,
                        "model_loaded": False,
                        "loaded_model_ids": [],
                        "is_downloading": True,
                        "is_loading_vram": False,
                        "task_progress": 0.72 if state["tick"] == 1 else 0.78,
                        "task_message": f"[4/4] 正在下载 TriPRISM.safetensors (15.0/37.54 GB · 40% · {state['speed']} · 剩余 50s)",
                    }

            svc = EasyColabH3Service(
                get_config=lambda: {"effective_base_url": "https://demo.gradio.live", "effective_password": "pw"},
                create_task=lambda *a, **kw: None,
                get_task=lambda _tid: None,
                get_all_tasks=lambda limit=5000: [],
                update_task=lambda *a, **kw: None,
                update_task_status=lambda *a, **kw: None,
                update_task_fields=lambda *a, **kw: None,
                daily_output_dir=lambda: Path(tmp),
                send_document=lambda *a, **kw: None,
                colab_runtime=mgr,
            )
            svc._client = lambda cfg=None: _SpeedClient()
            with svc._lock:
                svc._active_op_model_id = "minimax_h3_triprism"
                svc._active_op_kind = "download"

            cat1 = svc.catalog(force=True)
            self.assertEqual(cat1["gpu"]["download_speed_text"], "410.5 MB/s")
            logs1 = list(cat1["colab"]["logs"])
            self.assertEqual(len(logs1), 1)
            self.assertIn("410.5 MB/s", logs1[0])

            state["tick"] = 2
            state["speed"] = "528.0 MB/s"
            cat2 = svc.catalog(force=True)
            logs2 = list(cat2["colab"]["logs"])
            self.assertEqual(len(logs2), 1)
            self.assertIn("528.0 MB/s", logs2[0])

    def test_backend_user_facing_copy_uses_colab_cloud_without_easycolab(self):
        import ast
        from backend.services.easycolab_h3_generation import EasyColabH3Service

        root = Path(__file__).resolve().parents[1]
        targets = [
            root / "backend" / "provider_easycolab_h3.py",
            root / "backend" / "routes" / "easycolab_h3_routes.py",
            root / "backend" / "services" / "easycolab_h3_generation.py",
        ]
        for file_path in targets:
            tree = ast.parse(file_path.read_text(encoding="utf-8"), filename=str(file_path))
            docstring_nodes: set[int] = set()
            for node in ast.walk(tree):
                if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body:
                    first = node.body[0]
                    if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
                        docstring_nodes.add(id(first.value))
            for node in ast.walk(tree):
                if isinstance(node, ast.Constant) and isinstance(node.value, str):
                    if id(node) in docstring_nodes or node.value == "CanvasHub-EasyColab-H3/1.0":
                        continue
                    self.assertNotIn(
                        "EasyColab",
                        node.value,
                        f"{file_path.name}:{getattr(node, 'lineno', '?')} still contains EasyColab in string literal: {node.value!r}",
                    )

        # Verify submit/run status text emits Colab 云端 messages rather than EasyColab.
        recorded_statuses: list[str] = []
        sent_captions: list[str] = []
        with tempfile.TemporaryDirectory() as tmp:
            archive_dir = Path(tmp) / "archive"
            tasks: dict[str, dict] = {
                "easycolab_h3_copytest": {
                    "task_id": "easycolab_h3_copytest",
                    "status": "queued",
                    "params": {"kind": "video", "model_id": "minimax_h3_triprism", "model_label": "TriPRISM", "telegram_enabled": True},
                }
            }

            class _FakeClient:
                def status(self, model_id=None, touch=False):
                    return {"model_loaded": True, "loaded_model_ids": [model_id or "minimax_h3_triprism"], "selected_model_id": model_id or "minimax_h3_triprism"}

                def generate(self, body):
                    return {"job_id": "remote-1"}

                def job_status(self, remote_id):
                    return {"status": "completed", "completed_videos": [{"video_url": "/minimax_api/video/out.mp4", "seed": 1, "elapsed": 12.0}]}

                def download_media(self, ref, max_bytes):
                    return b"FAKE_MP4", "video/mp4", "https://demo.gradio.live/minimax_api/video/out.mp4"

            svc = EasyColabH3Service(
                get_config=lambda: {"effective_base_url": "https://demo.gradio.live", "effective_password": "pw"},
                create_task=lambda *a, **kw: None,
                get_task=lambda tid: dict(tasks[tid]),
                get_all_tasks=lambda limit=5000: [],
                update_task=lambda tid, st, **kw: tasks[tid].update({"status": st, **kw}),
                update_task_status=lambda tid, st, progress_text="", **kw: recorded_statuses.append(progress_text),
                update_task_fields=lambda tid, **kw: None,
                daily_output_dir=lambda: archive_dir,
                send_document=lambda p, caption="": sent_captions.append(caption),
            )
            svc._client = lambda cfg=None: _FakeClient()
            svc.run("easycolab_h3_copytest", body={"model_id": "minimax_h3_triprism", "visual_prompt": "hi"})
        self.assertIn("正在提交到 Colab 云端", recorded_statuses)
        self.assertIn("正在下载并归档 Colab 云端原始结果", recorded_statuses)
        self.assertTrue(all(not s.startswith("EasyColab") and "EasyColab" not in s for s in recorded_statuses))
        self.assertEqual(sent_captions, ["Colab 云端 · TriPRISM"])

    def test_ref2va_tara_catalog_upload_and_prepare(self):
        from backend.provider_easycolab_h3 import MODEL_CATALOG

        tara = MODEL_CATALOG["minimax_h3_ref2va_tara"]
        self.assertEqual(tara["kind"], "video")
        self.assertEqual(tara["default_mode"], "motion_transfer")
        self.assertTrue(tara["supports_video_ref"])
        self.assertTrue(tara["supports_tara"])
        tara_modes = {m["id"]: m for m in tara["modes"]}
        self.assertEqual(tara_modes["motion_transfer"]["max_videos"], 1)
        self.assertEqual(tara_modes["motion_transfer"]["max_images"], 9)

        for vid_model in ("minimax_h3_10eros_max", "minimax_h3_triprism"):
            spec = MODEL_CATALOG[vid_model]
            self.assertTrue(spec["supports_video_ref"])
            modes = {m["id"]: m for m in spec["modes"]}
            self.assertEqual(modes["multiref"]["max_videos"], 1)

        with tempfile.TemporaryDirectory() as tmp:
            svc = EasyColabH3Service(
                get_config=lambda: {"effective_base_url": "https://demo.gradio.live", "effective_password": "pw"},
                create_task=lambda *a, **kw: None,
                get_task=lambda tid: None,
                get_all_tasks=lambda limit=5000: [],
                update_task=lambda *a, **kw: None,
                update_task_status=lambda *a, **kw: None,
                update_task_fields=lambda *a, **kw: None,
                daily_output_dir=lambda: Path(tmp),
                send_document=lambda *a, **kw: None,
            )

            vid_up = svc.upload(b"\x00\x00\x00\x18ftypmp42dance", "dance.mp4", "video/mp4")
            img_up = svc.upload(b"\x89PNG\r\n\x1a\nchar", "hero.png", "image/png")
            with self.assertRaisesRegex(ValueError, "仅支持图像、音频和视频"):
                svc.upload(b"%PDF-1.4", "doc.pdf", "application/pdf")

            # motion_transfer requires both reference video and reference image.
            with self.assertRaisesRegex(ValueError, "参考动作视频"):
                svc._prepare({
                    "model_id": "minimax_h3_ref2va_tara",
                    "task_mode": "motion_transfer",
                    "prompt": "test prompt",
                    "image_upload_tokens": [img_up["upload_token"]],
                })
            with self.assertRaisesRegex(ValueError, "目标角色参考图"):
                svc._prepare({
                    "model_id": "minimax_h3_ref2va_tara",
                    "task_mode": "motion_transfer",
                    "prompt": "test prompt",
                    "video_upload_tokens": [vid_up["upload_token"]],
                })

            kind, _, _, body, pub = svc._prepare({
                "model_id": "minimax_h3_ref2va_tara",
                "task_mode": "motion_transfer",
                "prompt": "Replace dancer in <Video 1> with <Picture 1>",
                "image_upload_tokens": [img_up["upload_token"]],
                "video_upload_tokens": [vid_up["upload_token"]],
                "parameters": {
                    "tara_enabled": True,
                    "tara_lora_strength": 1.25,
                    "tara_strength": 3.5,
                    "tara_window_seconds": 0.30,
                    "tara_falloff_seconds": 0.40,
                    "tara_max_penalty": 9.0,
                },
            })
            self.assertEqual(kind, "video")
            self.assertIn("ref_video_base64", body)
            self.assertTrue(body["ref_video_filename"].endswith(".mp4"))
            self.assertEqual(len(body["ref_images_base64"]), 1)
            self.assertEqual(body["tara_lora_strength"], 1.25)
            self.assertEqual(body["tara_strength"], 3.5)
            self.assertTrue(pub["reference_video_attached"])
            self.assertEqual(pub["reference_image_count"], 1)

            # 10Eros-Max multiref also accepts video-only input cleanly.
            _, _, _, eros_body, eros_pub = svc._prepare({
                "model_id": "minimax_h3_10eros_max",
                "task_mode": "multiref",
                "prompt": "Continue motion from <Video 1>",
                "video_upload_tokens": [vid_up["upload_token"]],
            })
            self.assertIn("ref_video_base64", eros_body)
            self.assertNotIn("ref_images_base64", eros_body)
            self.assertTrue(eros_pub["reference_video_attached"])

    def test_keep_ref_video_audio_parameter_contract(self):
        with tempfile.TemporaryDirectory() as tmp:
            svc = EasyColabH3Service(
                get_config=lambda: {"effective_base_url": "https://demo.gradio.live", "effective_password": "pw"},
                create_task=lambda *a, **kw: None,
                get_task=lambda tid: None,
                get_all_tasks=lambda limit=5000: [],
                update_task=lambda *a, **kw: None,
                update_task_status=lambda *a, **kw: None,
                update_task_fields=lambda *a, **kw: None,
                daily_output_dir=lambda: Path(tmp),
                send_document=lambda *a, **kw: None,
            )
            vid_up = svc.upload(b"\x00\x00\x00\x18ftypmp42dance", "dance.mp4", "video/mp4")
            img_up = svc.upload(b"\x89PNG\r\n\x1a\nchar", "hero.png", "image/png")

            # Ref2VA · TARA defaults keep_ref_video_audio=True when <Video 1> is connected, never leaked upstream.
            _, _, _, body, pub = svc._prepare({
                "model_id": "minimax_h3_ref2va_tara",
                "task_mode": "motion_transfer",
                "prompt": "Transfer motion from <Video 1> to <Picture 1>",
                "image_upload_tokens": [img_up["upload_token"]],
                "video_upload_tokens": [vid_up["upload_token"]],
            })
            self.assertTrue(pub["keep_ref_video_audio"])
            self.assertNotIn("keep_ref_video_audio", body)

            # Explicit False overrides TARA default.
            _, _, _, body_off, pub_off = svc._prepare({
                "model_id": "minimax_h3_ref2va_tara",
                "task_mode": "motion_transfer",
                "prompt": "Transfer motion from <Video 1> to <Picture 1>",
                "image_upload_tokens": [img_up["upload_token"]],
                "video_upload_tokens": [vid_up["upload_token"]],
                "parameters": {"keep_ref_video_audio": False},
            })
            self.assertFalse(pub_off["keep_ref_video_audio"])
            self.assertNotIn("keep_ref_video_audio", body_off)

            # 10Eros-Max & TriPRISM default False, honor True with <Video 1>, and coerce False without <Video 1>.
            for model_id in ("minimax_h3_10eros_max", "minimax_h3_triprism"):
                _, _, _, m_body_def, m_pub_def = svc._prepare({
                    "model_id": model_id,
                    "task_mode": "multiref",
                    "prompt": "Follow <Video 1>",
                    "video_upload_tokens": [vid_up["upload_token"]],
                })
                self.assertFalse(m_pub_def["keep_ref_video_audio"])
                self.assertNotIn("keep_ref_video_audio", m_body_def)

                _, _, _, m_body_on, m_pub_on = svc._prepare({
                    "model_id": model_id,
                    "task_mode": "multiref",
                    "prompt": "Follow <Video 1>",
                    "video_upload_tokens": [vid_up["upload_token"]],
                    "parameters": {"keep_ref_video_audio": True},
                })
                self.assertTrue(m_pub_on["keep_ref_video_audio"])
                self.assertNotIn("keep_ref_video_audio", m_body_on)

                _, _, _, m_body_no_vid, m_pub_no_vid = svc._prepare({
                    "model_id": model_id,
                    "task_mode": "multiref",
                    "prompt": "Animate <Picture 1>",
                    "image_upload_tokens": [img_up["upload_token"]],
                    "parameters": {"keep_ref_video_audio": True},
                })
                self.assertFalse(m_pub_no_vid["keep_ref_video_audio"])
                self.assertNotIn("keep_ref_video_audio", m_body_no_vid)

    def test_keep_ref_video_audio_end_to_end_mux_and_fallback(self):
        import re
        import subprocess
        from backend.video_edit.media import locate

        ffmpeg = locate("ffmpeg", "FFMPEG_PATH")
        ffprobe = locate("ffprobe", "FFPROBE_PATH")
        if not ffmpeg or not ffprobe:
            self.skipTest("ffmpeg/ffprobe unavailable")

        def make_mp4(dest: Path, duration: float, *, with_audio: bool, silent_audio: bool = False) -> bytes:
            if with_audio:
                audio_src = (
                    f"anullsrc=channel_layout=stereo:sample_rate=48000:d={duration}"
                    if silent_audio
                    else f"sine=frequency=440:sample_rate=48000:duration={duration}"
                )
                cmd = [
                    ffmpeg, "-hide_banner", "-v", "error", "-y",
                    "-f", "lavfi", "-i", f"color=c=black:s=160x96:r=24:d={duration}",
                    "-f", "lavfi", "-i", audio_src,
                    "-c:v", "mpeg4", "-c:a", "aac", "-b:a", "128k",
                    "-shortest", str(dest),
                ]
            else:
                cmd = [
                    ffmpeg, "-hide_banner", "-v", "error", "-y",
                    "-f", "lavfi", "-i", f"color=c=black:s=160x96:r=24:d={duration}",
                    "-c:v", "mpeg4", str(dest),
                ]
            subprocess.run(cmd, check=True, capture_output=True, text=True, timeout=30)
            return dest.read_bytes()

        def probe_info(video_path: Path) -> tuple[list[dict], float]:
            out = subprocess.run(
                [
                    ffprobe, "-v", "error",
                    "-show_entries", "stream=codec_type,codec_name",
                    "-show_entries", "format=duration",
                    "-of", "json", str(video_path),
                ],
                check=True, capture_output=True, text=True, timeout=30,
            )
            data = json.loads(out.stdout)
            return data.get("streams") or [], float((data.get("format") or {}).get("duration") or 0.0)

        def probe_mean_volume(video_path: Path) -> float:
            proc = subprocess.run(
                [ffmpeg, "-hide_banner", "-nostdin", "-i", str(video_path), "-af", "volumedetect", "-f", "null", "-"],
                capture_output=True, text=True, timeout=30,
            )
            m = re.search(r"mean_volume:\s*(-?[\d.]+)\s*dB", proc.stderr or "")
            self.assertIsNotNone(m, f"volumedetect missing in stderr: {proc.stderr}")
            return float(m.group(1))

        def run_case(
            tmp_root: Path,
            ref_bytes: bytes,
            cloud_bytes: bytes,
            *,
            keep_ref_video_audio: bool,
        ) -> tuple[dict, Path, list[Path]]:
            archive_dir = tmp_root / "archive"
            ref_audio_dir = tmp_root / "ref-audio"
            tasks: dict[str, dict] = {}
            sent_paths: list[Path] = []

            def create_task(task_id, prompt, params, status="queued", task_type="easycolab-h3-video"):
                tasks[task_id] = {
                    "task_id": task_id,
                    "prompt": prompt,
                    "params": dict(params),
                    "status": status,
                    "type": task_type,
                }

            def get_task(task_id):
                row = tasks.get(task_id)
                return dict(row) if row else None

            def update_task(task_id, status, result_file=None, result_files=None, error=None, stage=None, progress=None, progress_text=None):
                row = tasks[task_id]
                row["status"] = status
                if result_file is not None:
                    row["result_file"] = result_file
                if result_files is not None:
                    row["result_files"] = json.loads(result_files) if isinstance(result_files, str) else result_files
                if error is not None:
                    row["error"] = error
                if stage is not None:
                    row["stage"] = stage
                if progress is not None:
                    row["progress"] = progress
                if progress_text is not None:
                    row["progress_text"] = progress_text

            def update_task_status(task_id, status, progress_text="", stage="", progress=0):
                row = tasks[task_id]
                row["status"] = status
                row["progress_text"] = progress_text
                row["stage"] = stage
                row["progress"] = progress

            def update_task_fields(task_id, **fields):
                row = tasks[task_id]
                if "params" in fields and isinstance(fields["params"], str):
                    fields["params"] = json.loads(fields["params"])
                row.update(fields)

            class _MuxFakeClient(FakeClient):
                def __init__(self, cloud_video_bytes: bytes):
                    super().__init__(loaded=True)
                    self.cloud_video_bytes = cloud_video_bytes
                    self.job_states = [{
                        "job_id": "remote-mux-1",
                        "status": "completed",
                        "progress": 1.0,
                        "seed": 777,
                        "elapsed": 5.0,
                        "filename": "out.mp4",
                        "video_url": "/minimax_api/video/out.mp4",
                        "completed_videos": [
                            {"filename": "out.mp4", "video_url": "/minimax_api/video/out.mp4", "seed": 777}
                        ],
                    }]

                def download_media(self, media_ref, max_bytes):
                    return self.cloud_video_bytes, "video/mp4", f"https://demo.gradio.live{media_ref}"

            svc = EasyColabH3Service(
                get_config=lambda: {
                    "effective_base_url": "https://demo.gradio.live",
                    "effective_password": "pw",
                    "auto_load_model": True,
                    "task_timeout_seconds": 60,
                },
                create_task=create_task,
                get_task=get_task,
                get_all_tasks=lambda limit=5000: list(tasks.values()),
                update_task=update_task,
                update_task_status=update_task_status,
                update_task_fields=update_task_fields,
                daily_output_dir=lambda: archive_dir,
                send_document=lambda p, caption="": sent_paths.append(Path(p)),
                ref_audio_dir=ref_audio_dir,
                ffmpeg_bin=ffmpeg,
            )
            svc._client = lambda cfg=None: _MuxFakeClient(cloud_bytes)

            img_tok = svc.upload(b"\x89PNG\r\n\x1a\nchar", "hero.png", "image/png")["upload_token"]
            vid_tok = svc.upload(ref_bytes, "dance.mp4", "video/mp4")["upload_token"]
            res = svc.submit({
                "kind": "video",
                "model_id": "minimax_h3_ref2va_tara",
                "task_mode": "motion_transfer",
                "prompt": "Move <Picture 1> like <Video 1>",
                "image_upload_tokens": [img_tok],
                "video_upload_tokens": [vid_tok],
                "parameters": {"keep_ref_video_audio": keep_ref_video_audio},
                "telegram_enabled": True,
            })
            tid = res["task_id"]
            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline:
                with svc._lock:
                    active = tid in svc._active_tasks
                if tasks[tid]["status"] == "succeeded" and not active:
                    break
                time.sleep(0.02)
            self.assertEqual(tasks[tid]["status"], "succeeded", f"unexpected task state: {tasks[tid]}")
            self.assertFalse((ref_audio_dir / f"{tid}.m4a").exists(), "staged ref audio should be cleaned up")
            self.assertNotIn(str(ref_audio_dir), json.dumps(tasks[tid]["params"], ensure_ascii=False))
            return tasks[tid], archive_dir / tasks[tid]["result_file"], sent_paths

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ref_long = make_mp4(root / "ref_long.mp4", 3.0, with_audio=True, silent_audio=False)
            ref_short = make_mp4(root / "ref_short.mp4", 1.0, with_audio=True, silent_audio=False)
            ref_mute = make_mp4(root / "ref_mute.mp4", 2.0, with_audio=False)
            cloud_1_5 = make_mp4(root / "cloud_1_5.mp4", 1.5, with_audio=True, silent_audio=True)
            cloud_2_5 = make_mp4(root / "cloud_2_5.mp4", 2.5, with_audio=True, silent_audio=True)

            # Scenario A: ref audio longer (3.0s) than generated video (1.5s) -> trims to ~1.5s with real sound.
            task_a, out_a, sent_a = run_case(root / "case_a", ref_long, cloud_1_5, keep_ref_video_audio=True)
            streams_a, dur_a = probe_info(out_a)
            self.assertTrue(any(s.get("codec_type") == "audio" for s in streams_a))
            self.assertGreaterEqual(dur_a, 1.3)
            self.assertLessEqual(dur_a, 1.8)
            self.assertGreater(probe_mean_volume(out_a), -30.0)
            self.assertTrue(task_a["params"]["ref_video_audio_preserved"])
            self.assertEqual(task_a["params"]["ref_video_audio_status"], "preserved")
            self.assertIn("已保留参考视频原声", task_a["progress_text"])
            self.assertEqual(sent_a, [out_a])

            # Scenario B: ref audio shorter (1.0s) than generated video (2.5s) -> pads audio without truncating video.
            task_b, out_b, _ = run_case(root / "case_b", ref_short, cloud_2_5, keep_ref_video_audio=True)
            streams_b, dur_b = probe_info(out_b)
            self.assertTrue(any(s.get("codec_type") == "audio" for s in streams_b))
            self.assertGreaterEqual(dur_b, 2.3)
            self.assertLessEqual(dur_b, 2.8)
            self.assertGreater(probe_mean_volume(out_b), -40.0)
            self.assertTrue(task_b["params"]["ref_video_audio_preserved"])

            # Scenario C: ref video has no audio track -> graceful fallback preserving cloud output.
            task_c, out_c, _ = run_case(root / "case_c", ref_mute, cloud_1_5, keep_ref_video_audio=True)
            self.assertEqual(task_c["params"]["ref_video_audio_status"], "source_has_no_audio")
            self.assertFalse(task_c["params"].get("ref_video_audio_preserved", False))
            self.assertIn("参考视频无音轨", task_c["progress_text"])
            self.assertEqual(out_c.read_bytes(), cloud_1_5)

            # Scenario D: toggle off -> never stages audio or alters cloud video.
            task_d, out_d, _ = run_case(root / "case_d", ref_long, cloud_1_5, keep_ref_video_audio=False)
            self.assertFalse(task_d["params"]["parameters"]["keep_ref_video_audio"])
            self.assertFalse((root / "case_d" / "ref-audio").exists())
            self.assertEqual(out_d.read_bytes(), cloud_1_5)

    def test_h3_image_chenxing_lora_defaults_marker_encoding_and_clamping(self):
        from backend.provider_easycolab_h3 import MODEL_CATALOG

        img_spec = MODEL_CATALOG["minimax_h3_image"]
        self.assertTrue(img_spec["supports_lora"])
        self.assertTrue(img_spec["defaults"]["lora_enabled"])
        self.assertEqual(img_spec["defaults"]["lora_strength"], 0.8)

        with tempfile.TemporaryDirectory() as tmp:
            svc = EasyColabH3Service(
                get_config=lambda: {"effective_base_url": "https://demo.gradio.live", "effective_password": "pw"},
                create_task=lambda *a, **kw: None,
                get_task=lambda tid: None,
                get_all_tasks=lambda limit=5000: [],
                update_task=lambda *a, **kw: None,
                update_task_status=lambda *a, **kw: None,
                update_task_fields=lambda *a, **kw: None,
                daily_output_dir=lambda: Path(tmp),
                send_document=lambda *a, **kw: None,
            )

            # Default enables LoRA with strength 0.8 via soundscape_prompt marker.
            _, _, _, body_def, pub_def = svc._prepare({
                "kind": "image",
                "model_id": "minimax_h3_image",
                "task_mode": "t2i",
                "prompt": "editorial portrait",
            })
            self.assertTrue(pub_def["lora_enabled"])
            self.assertEqual(pub_def["lora_strength"], 0.8)
            self.assertEqual(
                json.loads(body_def["soundscape_prompt"].split(":", 1)[1]),
                {"lora_enabled": True, "lora_strength": 0.8},
            )

            # Explicit off + out-of-range clamping + sidecar summary.
            _, _, _, body_off, pub_off = svc._prepare({
                "kind": "image",
                "model_id": "minimax_h3_image",
                "task_mode": "t2i",
                "prompt": "editorial portrait",
                "parameters": {"lora_enabled": False, "lora_strength": 3.0},
            })
            self.assertFalse(pub_off["lora_enabled"])
            self.assertEqual(pub_off["lora_strength"], 1.5)
            self.assertEqual(
                json.loads(body_off["soundscape_prompt"].split(":", 1)[1]),
                {"lora_enabled": False, "lora_strength": 1.5},
            )
            sidecar_on = svc._sidecar_text({"prompt": "p", "params": {"parameters": pub_def}})
            self.assertIn("LoRA: kook_minimax_h3_image_chenxing (strength=0.8)", sidecar_on)
            sidecar_off = svc._sidecar_text({"prompt": "p", "params": {"parameters": pub_off}})
            self.assertIn("LoRA: disabled", sidecar_off)

    def test_run_poll_retries_transient_errors_and_fails_fast_on_job_not_found(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tasks = {
                "t_404": {"task_id": "t_404", "status": "queued", "prompt": "p", "params": {"model_id": "kandinsky_video_sr", "kind": "video", "remote_job_id": "rj-404"}},
                "t_net": {"task_id": "t_net", "status": "queued", "prompt": "p", "params": {"model_id": "kandinsky_video_sr", "kind": "video", "remote_job_id": "rj-net"}},
            }
            statuses = []

            def make_svc(client):
                svc = EasyColabH3Service(
                    get_config=lambda: {"effective_base_url": "https://demo.trycloudflare.com", "effective_password": "pw"},
                    create_task=lambda *a, **kw: None,
                    get_task=lambda tid: dict(tasks[tid]),
                    get_all_tasks=lambda limit=5000: [],
                    update_task=lambda tid, st, error=None, **kw: tasks[tid].update({"status": st, "error": error or "", **kw}),
                    update_task_status=lambda tid, st, msg="", **kw: statuses.append((tid, msg)),
                    update_task_fields=lambda *a, **kw: None,
                    daily_output_dir=lambda: root,
                    send_document=lambda *a, **kw: None,
                )
                svc._client = lambda cfg=None: client
                return svc

            class _Client404:
                def __init__(self):
                    self.calls = 0

                def job_status(self, _rj):
                    self.calls += 1
                    raise RuntimeError("Job not found")

            c404 = _Client404()
            with mock.patch("backend.services.easycolab_h3_generation.time.sleep", return_value=None):
                make_svc(c404).run("t_404")
            self.assertEqual(c404.calls, 1)
            self.assertEqual(tasks["t_404"]["status"], "failed")
            self.assertIn("已丢失", tasks["t_404"]["error"])
            self.assertIn("Job not found", tasks["t_404"]["error"])

            class _ClientTimeout:
                def __init__(self):
                    self.calls = 0

                def job_status(self, _rj):
                    self.calls += 1
                    raise requests.ReadTimeout("HTTPSConnectionPool read timed out")

            c_net = _ClientTimeout()
            with mock.patch("backend.services.easycolab_h3_generation.time.sleep", return_value=None):
                make_svc(c_net).run("t_net")
            self.assertEqual(c_net.calls, 8)
            self.assertEqual(tasks["t_net"]["status"], "failed")
            self.assertIn("read timed out", tasks["t_net"]["error"])
            self.assertIn("无损探测恢复", tasks["t_net"]["error"])
            self.assertTrue(any("正在重试 (7/8)" in msg for tid, msg in statuses if tid == "t_net"))

    def test_reference_image_transport_optimization_and_upload_error_translation(self):
        import base64
        import io
        import os
        from PIL import Image
        import requests
        from backend.provider_easycolab_h3 import EasyColabH3Client

        def _make_large_png(width: int = 3072, height: int = 2048) -> bytes:
            im = Image.frombytes("RGB", (width, height), os.urandom(width * height * 3))
            buf = io.BytesIO()
            im.save(buf, format="PNG")
            return buf.getvalue()

        def _make_small_png(width: int = 256, height: int = 256) -> bytes:
            im = Image.new("RGB", (width, height), (32, 96, 180))
            buf = io.BytesIO()
            im.save(buf, format="PNG")
            return buf.getvalue()

        large_png = _make_large_png(3072, 2048)
        small_png = _make_small_png(256, 256)
        self.assertGreater(len(large_png), 1_000_000)
        self.assertLess(len(small_png), 512 * 1024)

        with tempfile.TemporaryDirectory() as tmp:
            svc = EasyColabH3Service(
                get_config=lambda: {"effective_base_url": "https://demo.trycloudflare.com", "effective_password": "pw"},
                create_task=lambda *a, **kw: None,
                get_task=lambda tid: None,
                get_all_tasks=lambda limit=5000: [],
                update_task=lambda *a, **kw: None,
                update_task_status=lambda *a, **kw: None,
                update_task_fields=lambda *a, **kw: None,
                daily_output_dir=lambda: Path(tmp),
                send_document=lambda *a, **kw: None,
            )

            # 1) Oversized PNGs on i2i_edit are downscaled <= 2048 and JPEG-compressed; small PNG stays verbatim.
            t_big = svc.upload(large_png, "big.png", "image/png")["upload_token"]
            t_small = svc.upload(small_png, "small.png", "image/png")["upload_token"]
            _, _, _, payload, pub = svc._prepare({
                "kind": "image",
                "model_id": "minimax_h3_image",
                "task_mode": "i2i_edit",
                "prompt": "compose <Picture 1> <Picture 2>",
                "image_upload_tokens": [t_big, t_small],
                "parameters": {"width": 2048, "height": 2048},
            })
            self.assertEqual(pub["reference_image_count"], 2)
            self.assertEqual(payload["first_frame_base64"], payload["ref_images_base64"][0])
            self.assertNotIn("last_frame_base64", payload)

            opt_big = base64.b64decode(payload["ref_images_base64"][0])
            opt_small = base64.b64decode(payload["ref_images_base64"][1])
            self.assertLess(len(opt_big), len(large_png) // 2)
            with Image.open(io.BytesIO(opt_big)) as decoded_big:
                self.assertEqual(decoded_big.format, "JPEG")
                self.assertLessEqual(max(decoded_big.size), 2048)
            self.assertEqual(opt_small, small_png)

            # 2) Upscale role preserves exact lossless original bytes without downscaling or recompression.
            t_up = svc.upload(large_png, "upscale_src.png", "image/png")["upload_token"]
            _, _, _, up_payload, _ = svc._prepare({
                "kind": "image",
                "model_id": "kandinsky_image_sr",
                "task_mode": "i2i_edit",
                "prompt": "",
                "image_upload_tokens": [t_up],
            })
            self.assertEqual(base64.b64decode(up_payload["ref_images_base64"][0]), large_png)

        # 3) Client timeout selection + write-timeout & 413 error translation.
        client = EasyColabH3Client("https://demo.trycloudflare.com", "pw")
        seen_timeouts = []

        def fake_ok(method, url, **kwargs):
            seen_timeouts.append((method, kwargs.get("timeout")))
            return mock.Mock(status_code=200, ok=True, json=lambda: {"job_id": "job-1", "status": "queued"})

        with mock.patch("backend.provider_easycolab_h3.requests.request", side_effect=fake_ok):
            client.generate({"model_id": "minimax_h3_image", "ref_images_base64": ["abc"]})
            client.generate({"model_id": "minimax_h3_10eros_max", "ref_video_base64": "vid"})
            client.generate({"model_id": "minimax_h3_sulphur3"})

        self.assertEqual(seen_timeouts, [
            ("POST", (20, 180)),
            ("POST", (20, 240)),
            ("POST", (20, 120)),
        ])

        with mock.patch(
            "backend.provider_easycolab_h3.requests.request",
            side_effect=requests.exceptions.ConnectionError(
                "('Connection aborted.', TimeoutError('The write operation timed out'))"
            ),
        ):
            with self.assertRaisesRegex(RuntimeError, "上传参考素材到 Colab 云端超时"):
                client.generate({"model_id": "minimax_h3_image", "ref_images_base64": ["abc"]})

        with mock.patch(
            "backend.provider_easycolab_h3.requests.request",
            return_value=mock.Mock(status_code=413, ok=False, text="Request Entity Too Large"),
        ):
            with self.assertRaisesRegex(RuntimeError, "HTTP 413"):
                client.generate({"model_id": "minimax_h3_image", "ref_images_base64": ["abc"]})


if __name__ == "__main__":
    unittest.main()

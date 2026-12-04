#!/usr/bin/env python3
"""Regression coverage for P2 and P3 security, SSRF, concurrency and reliability fixes (#13-#21)."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from email.message import Message
import hashlib
import io
import json
import os
from pathlib import Path
import random
import re
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import urllib.parse
import unittest
from unittest.mock import patch

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend import app_config, asset_index, mio_archive, provider_chatgpt_pool, runtime_resources
from backend.codex_image_runtime.scripts import codex_api
from backend.colab_runtime import deployer
from backend.colab_runtime.accounts import ColabAccountVault
from backend.provider_easycolab_h3 import EasyColabH3Client
from backend.routes import asset_meta_routes, auth_routes, http_responses, runtime_generation_routes
from backend.services import comfy_gateway, image_enhancement, system_settings
from backend.services.easycolab_h3_generation import EasyColabH3Service


class _BoundedHandler:
    def __init__(self, *, headers=None, client_address=("127.0.0.1", 12345), body=b"{}"):
        self.headers = Message()
        for k, v in (headers or {}).items():
            self.headers[k] = str(v)
        self.client_address = client_address
        self.rfile = io.BytesIO(body)
        self.responses: list[tuple[int, dict, dict | None]] = []

    def send_json(self, payload, status=200, extra_headers=None):
        self.responses.append((int(status), payload, dict(extra_headers) if extra_headers else None))


class _CloseTrackResponse:
    def __init__(self, *, status_code=200, headers=None, text="", json_data=None, lines=None):
        self.status_code = status_code
        self.headers = headers or {}
        self.text = text
        self.content = text.encode("utf-8") if text else b""
        self._json_data = json_data if json_data is not None else {}
        self._lines = lines or []
        self.ok = 200 <= status_code < 400
        self.closed = False

    def json(self):
        return self._json_data

    def iter_lines(self, decode_unicode=True):
        return iter(self._lines)

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def close(self):
        self.closed = True


class P2P3FixesTests(unittest.TestCase):
    def test_13_ssrf_metadata_block_and_redirect_rejection(self):
        for bad in (
            "http://169.254.169.254/latest/meta-data/",
            "http://metadata.google.internal",
            "http://[fe80::1]:8188",
            "http://[::ffff:169.254.169.254]/",
        ):
            with self.assertRaises(ValueError, msg=f"EasyColabH3Client should block {bad}"):
                EasyColabH3Client(bad)
            with self.assertRaises(ValueError, msg=f"Comfy normalizer should block {bad}"):
                comfy_gateway._normalize_comfy_base_url(bad, urllib=urllib)

        # Redirect 302 must be rejected and closed without following
        client = EasyColabH3Client("https://valid.example.com")
        resp = _CloseTrackResponse(status_code=302, headers={"Location": "http://169.254.169.254/"})
        with patch("backend.provider_easycolab_h3.requests.request", return_value=resp) as req_mock:
            with self.assertRaises(RuntimeError):
                client.status()
        self.assertFalse(req_mock.call_args.kwargs.get("allow_redirects", True))
        self.assertTrue(resp.closed)

        # Public mode blocks ad-hoc Comfy base_url override
        with self.assertRaises(ValueError):
            comfy_gateway._collect_comfy_health(
                {"base_url": "http://127.0.0.1:9999"},
                _new_comfy_session=lambda: None,
                _normalize_comfy_base_url=lambda v: comfy_gateway._normalize_comfy_base_url(v, urllib=urllib),
                get_comfy_config=lambda: {"base_url": "http://127.0.0.1:8188", "timeout_seconds": 5},
                get_server_config=lambda: {"public_mode": True},
                time=time,
            )

    def test_14_proxy_redaction_roundtrip_bool_coercion_body_limits_and_secure_cookie(self):
        self.assertEqual(
            system_settings._redact_proxy_url("http://alice:s3cr3t@127.0.0.1:7897"),
            "http://***@127.0.0.1:7897",
        )
        self.assertEqual(
            system_settings._redact_proxy_url("socks5://bob:pw@[::1]:1080"),
            "socks5://***@[::1]:1080",
        )
        with tempfile.TemporaryDirectory() as tmp:
            cfg_file = Path(tmp) / "settings.json"
            cfg_file.write_text(
                json.dumps({
                    "telegram": {"proxy_url": "http://alice:s3cr3t@127.0.0.1:7897"},
                    "proxy_url": "http://bob:pw@127.0.0.1:7890",
                }),
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"APP_SETTINGS_PATH": str(cfg_file)}, clear=False):
                from backend import server
                patched = server._sanitize_system_settings_patch({
                    "telegram": {"proxy_url": "http://***@127.0.0.1:7897"},
                    "proxy": {"proxy_url": "http://***@127.0.0.1:7890"},
                    "easycolab": {"use_local_session": "false", "auto_load_model": "0"},
                })
                self.assertEqual(patched["telegram"]["proxy_url"], "http://alice:s3cr3t@127.0.0.1:7897")
                self.assertEqual(patched["proxy_url"], "http://bob:pw@127.0.0.1:7890")
                self.assertIs(patched["easycolab"]["use_local_session"], False)
                self.assertIs(patched["easycolab"]["auto_load_model"], False)

        # Bounded Content-Length & 413/400 across helpers and routes
        h_over = _BoundedHandler(headers={"Content-Length": str(http_responses.PayloadTooLargeError.__name__ and 20 * 1024)})
        with self.assertRaises(http_responses.PayloadTooLargeError):
            http_responses.read_json_body(h_over, max_bytes=1024, json=json)
        h_neg = _BoundedHandler(headers={"Content-Length": "-5"})
        with self.assertRaises(ValueError):
            http_responses._read_json_body(h_neg, json=json)

        h_login_over = _BoundedHandler(headers={"Content-Length": str(auth_routes.MAX_LOGIN_BODY_BYTES + 1)})
        auth_routes.handle_login(
            h_login_over,
            AUTH_COOKIE_MAX_AGE=3600,
            AUTH_COOKIE_NAME="sid",
            AUTH_PASSWORD="pw",
            _auth_enabled=lambda: True,
            _build_auth_cookie_value=lambda: "tok",
            _clear_login_failures=lambda ip: None,
            _login_lock_state=lambda ip: (False, 0),
            _login_locked_payload=lambda r: {},
            _record_login_failure=lambda ip: (False, 0),
            _request_client_ip=lambda h, addr: "127.0.0.1",
            json=json,
        )
        self.assertEqual(h_login_over.responses[0][0], 413)

        h_login_https = _BoundedHandler(
            headers={"Content-Length": "17", "X-Forwarded-Proto": "https"},
            body=b'{"password":"pw"}',
        )
        auth_routes.handle_login(
            h_login_https,
            AUTH_COOKIE_MAX_AGE=3600,
            AUTH_COOKIE_NAME="sid",
            AUTH_PASSWORD="pw",
            _auth_enabled=lambda: True,
            _build_auth_cookie_value=lambda: "tok",
            _clear_login_failures=lambda ip: None,
            _login_lock_state=lambda ip: (False, 0),
            _login_locked_payload=lambda r: {},
            _record_login_failure=lambda ip: (False, 0),
            _request_client_ip=lambda h, addr: "127.0.0.1",
            json=json,
        )
        self.assertEqual(h_login_https.responses[0][0], 200)
        self.assertIn("Secure", h_login_https.responses[0][2]["Set-Cookie"])

        h_meta_over = _BoundedHandler(headers={"Content-Length": str(asset_meta_routes.MAX_ASSET_META_BODY_BYTES + 1)})
        asset_meta_routes.handle_asset_meta(h_meta_over, update_meta=lambda *a, **kw: {})
        self.assertEqual(h_meta_over.responses[0][0], 413)

        h_comfy_tg_over = _BoundedHandler(headers={"Content-Length": str(2 * 1024 * 1024)})
        runtime_generation_routes.handle_comfy_send_tg(
            h_comfy_tg_over,
            Path=Path,
            _fetch_comfy_binary=lambda *a: (b"", "image/png"),
            json=json,
            os=os,
            send_telegram=lambda *a: True,
            tempfile=tempfile,
        )
        self.assertEqual(h_comfy_tg_over.responses[0][0], 413)

    def test_15_easycolab_h3_archive_writes_md_and_txt_sidecars(self):
        with tempfile.TemporaryDirectory() as tmp:
            archive_dir = Path(tmp) / "archive"
            svc = EasyColabH3Service(
                get_config=lambda: {},
                create_task=lambda *a, **kw: None,
                get_task=lambda tid: None,
                get_all_tasks=lambda: [],
                update_task=lambda *a, **kw: None,
                update_task_status=lambda *a, **kw: None,
                update_task_fields=lambda *a, **kw: None,
                daily_output_dir=lambda: archive_dir,
                send_document=lambda *a, **kw: True,
            )

            class _FakeClient:
                def download_media(self, ref, max_bytes):
                    return b"FAKEPNG", "image/png", ref

            paths = svc._archive(
                "h3_md_test",
                {"task_id": "h3_md_test", "prompt": "cyberpunk cat", "params": {"kind": "image", "model_label": "H3-Image"}},
                {"completed_videos": [{"video_url": "/minimax_api/media/out.png"}]},
                _FakeClient(),
            )
            self.assertEqual(len(paths), 1)
            self.assertTrue(paths[0].with_suffix(".txt").is_file())
            self.assertTrue(paths[0].with_suffix(".md").is_file())
            self.assertIn("cyberpunk cat", paths[0].with_suffix(".md").read_text(encoding="utf-8"))

    def test_16_image_enhancement_marks_telegram_failed(self):
        with tempfile.TemporaryDirectory() as tmp:
            archive_dir = Path(tmp) / "archive"
            archive_dir.mkdir()
            finalized = []
            events = []

            def run_enh(tg_fn):
                finalized.clear()
                events.clear()
                image_enhancement.process_image_enhancement_task(
                    "upscale_tg_test",
                    "sharp",
                    "data:image/png;base64,AAAA",
                    {"model": "m1", "telegram_enabled": True},
                    Path=Path,
                    UPSCALE_MODELS={"m1": {"label": "M1", "route": "spandrel", "scale": 4}},
                    UPSCALE_MODEL_DIR=Path(tmp),
                    UpscaleRuntimeError=RuntimeError,
                    _coerce_bool=lambda v, d=False: d if v is None else bool(v),
                    _coerce_upscale_tile=lambda v, d=256, **kw: int(v or d),
                    _decode_data_uri_image=lambda data: (b"RAW", "image/png", ".png"),
                    _finalize_generation_task=lambda tid, status, **kw: finalized.append((tid, status, kw)),
                    _merge_task_params=lambda tid, p: None,
                    _record_generation_event=lambda tid, etype, msg="", **kw: events.append((etype, kw)),
                    _start_generation_audit=lambda *a, **kw: "run-1",
                    _translate_generation_failure=lambda tid, err, **kw: {"error_code": "tg_err", "display_error": err},
                    _upscale_progress_callback=lambda tid: (lambda *a, **kw: None),
                    _write_upscale_sidecar=lambda *a, **kw: None,
                    daily_output_dir=lambda now: archive_dir,
                    datetime=datetime,
                    normalize_upscale_model=lambda m: str(m or "m1"),
                    os=os,
                    random=random,
                    re=re,
                    save_thumbnail=lambda *a, **kw: True,
                    send_status_notification=lambda *a, **kw: None,
                    send_tg_document=tg_fn,
                    tempfile=tempfile,
                    update_task_status=lambda *a, **kw: None,
                    upscale_image_file=lambda src, dst, **kw: (
                        Path(dst).write_bytes(b"PNG"),
                        SimpleNamespace(model="m1", scale=4, device="cpu", input_width=100, input_height=100, output_width=400, output_height=400),
                    )[1],
                )

            run_enh(lambda p, caption="": (_ for _ in ()).throw(RuntimeError("tg network down")))
            self.assertEqual(finalized[0][1], "telegram_failed")
            self.assertEqual(finalized[0][2]["stage"], "telegram_failed")
            self.assertIn("telegram_send_failed", [e[0] for e in events])

            run_enh(lambda p, caption="": False)
            self.assertEqual(finalized[0][1], "telegram_failed")

            # Test stub returning None must remain succeeded
            stub_calls = []
            run_enh(lambda p, caption="": stub_calls.append(p))
            self.assertEqual(finalized[0][1], "succeeded")

    def test_17_oauth_refresh_dedup_pool_close_and_codex_atomic_write(self):
        # 1) Pool stream always closes response on error
        resp = _CloseTrackResponse(status_code=500, text="err")
        fake_session = SimpleNamespace(post=lambda *a, **kw: resp)
        with self.assertRaises(RuntimeError):
            provider_chatgpt_pool._generate_image_gpt_pool_stream(
                fake_session,
                url="http://127.0.0.1:18080/stream",
                headers={},
                payload={"prompt": "x", "n": 1},
                timeout=30,
                prompt="x",
                ratio="1:1",
                resolution="1k",
                quality="auto",
                requested_count=1,
            )
        self.assertTrue(resp.closed)

        # 2) Codex atomic write with 0o600
        with tempfile.TemporaryDirectory() as tmp:
            auth_path = Path(tmp) / "auth.json"
            raw = {"tokens": {"access_token": "old"}}
            codex_api._write_auth(
                auth_path,
                raw,
                {
                    "access_token": "new-at",
                    "refresh_token": "new-rt",
                    "id_token": "id",
                    "account_id": "acc",
                    "expired": "2026-12-31T00:00:00Z",
                },
            )
            self.assertEqual(auth_path.stat().st_mode & 0o777, 0o600)
            written = json.loads(auth_path.read_text(encoding="utf-8"))
            self.assertEqual(written["tokens"]["access_token"], "new-at")

        # 3) ColabAccountVault concurrent refresh deduplicated under per-email lock
        with tempfile.TemporaryDirectory() as tmp:
            vault = ColabAccountVault(Path(tmp))
            vault.save_account_token("User@Example.com", json.dumps({"token": "old"}))
            refresh_calls = 0

            class _FakeCreds:
                def __init__(self, expired=True):
                    self.expired = expired
                    self.refresh_token = "rt"
                    self.valid = not expired

                def refresh(self, req):
                    nonlocal refresh_calls
                    refresh_calls += 1
                    time.sleep(0.05)
                    self.expired = False
                    self.valid = True

                def to_json(self):
                    return json.dumps({"token": "refreshed", "expired": False})

            def fake_from_file(path, scopes):
                data = json.loads(Path(path).read_text(encoding="utf-8"))
                return _FakeCreds(expired=data.get("expired", True))

            fake_sdk = SimpleNamespace(
                PUBLIC_SCOPES=[],
                Credentials=SimpleNamespace(from_authorized_user_file=fake_from_file),
                GoogleAuthRequest=lambda session=None: SimpleNamespace(session=session),
            )
            with patch("backend.colab_runtime.accounts.require_sdk", return_value=fake_sdk):
                with ThreadPoolExecutor(max_workers=4) as pool:
                    results = list(pool.map(lambda _: vault.load_credentials("User@Example.com"), range(4)))
            self.assertEqual(refresh_calls, 1)
            self.assertTrue(all(creds.valid for _, creds in results))

    def test_18_locks_for_catalog_app_config_and_asset_index(self):
        # app_config concurrent updates
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "settings.json"
            with patch.dict(os.environ, {"APP_SETTINGS_PATH": str(cfg_path)}, clear=False):
                def write_sec(idx):
                    app_config.update_app_settings_section("test_sec", {f"k{idx}": idx})

                with ThreadPoolExecutor(max_workers=6) as pool:
                    list(pool.map(write_sec, range(12)))
                loaded = app_config.load_app_settings()["test_sec"]
                self.assertEqual(len(loaded), 12)

        # EasyColabH3Service.catalog coalesces concurrent non-force polls
        status_calls = 0

        class _SlowClient:
            def status(self, model_id=None):
                nonlocal status_calls
                status_calls += 1
                time.sleep(0.05)
                return {"selected_model_id": "minimax_h3_image", "loaded_model_ids": ["minimax_h3_image"], "downloaded_count": 1, "total_count": 1, "all_downloaded": True}

        svc = EasyColabH3Service(
            get_config=lambda: {"effective_base_url": "http://127.0.0.1:7860"},
            create_task=lambda *a, **kw: None,
            get_task=lambda tid: None,
            get_all_tasks=lambda: [],
            update_task=lambda *a, **kw: None,
            update_task_status=lambda *a, **kw: None,
            update_task_fields=lambda *a, **kw: None,
            daily_output_dir=lambda: Path(tempfile.gettempdir()),
            send_document=lambda *a, **kw: True,
        )
        with patch.object(svc, "_client", return_value=_SlowClient()):
            with ThreadPoolExecutor(max_workers=3) as pool:
                outs = list(pool.map(lambda _: svc.catalog(force=False), range(3)))
        self.assertTrue(all(o["connected"] for o in outs))
        # First poll hits client.status for base + remaining models; 2 concurrent callers hit cache inside lock
        from backend.provider_easycolab_h3 import MODEL_CATALOG
        self.assertEqual(status_calls, len(MODEL_CATALOG))

        # asset_index _file_meta_get tracks seen under lock
        with patch.object(asset_index, "_FILE_META_ROWS", {"/tmp/a.png": (1, 2, '{"kind":"x"}')}):
            asset_index._FILE_META_SEEN.clear()
            got = asset_index._file_meta_get(Path("/tmp/a.png"), (1, 2))
            self.assertEqual(got, {"kind": "x"})
            self.assertIn("/tmp/a.png", asset_index._FILE_META_SEEN)

    def test_20_deployer_parse_headers_and_cloudflared_pinning(self):
        # Extract _parse_headers by evaluating the launcher header helper
        # Check pinned constants in embedded launcher script
        self.assertIn('DEFAULT_CLOUDFLARED_VERSION = "2026.11.2"', deployer._CANVASHUB_LAUNCHER_PY)
        self.assertIn(
            'DEFAULT_CLOUDFLARED_SHA256 = "56f13335143ec0e22772963290683a84a04114a35ec64cbc794a4d39ff9bb8cf"',
            deployer._CANVASHUB_LAUNCHER_PY,
        )
        self.assertIn("https://github.com/cloudflare/cloudflared/releases/download/{version}/cloudflared-linux-amd64", deployer._CANVASHUB_LAUNCHER_PY)
        self.assertNotIn("/releases/latest/download/cloudflared-linux-amd64", deployer._CANVASHUB_LAUNCHER_PY)

        # Run real _parse_headers implementation extracted from _CANVASHUB_LAUNCHER_PY
        m = re.search(
            r"(    def _parse_headers\(raw_head\):.*?        return req_line, raw_list, lower_map)",
            deployer._CANVASHUB_LAUNCHER_PY,
            re.DOTALL,
        )
        self.assertIsNotNone(m)
        fn_src = "\n".join(line[4:] for line in m.group(1).splitlines())
        ns: dict = {}
        exec(fn_src, ns)
        parse_headers = ns["_parse_headers"]

        ok = parse_headers(b"POST /x HTTP/1.1\r\nHost: h\r\nContent-Length: 10")
        self.assertEqual(ok[0], "POST /x HTTP/1.1")
        for smuggled in (
            b"POST /x HTTP/1.1\r\nContent-Length: 5\r\nContent-Length: 5",
            b"POST /x HTTP/1.1\r\nContent-Length: 12abc",
            b"POST /x HTTP/1.1\r\nTransfer-Encoding: gzip",
            b"POST /x HTTP/1.1\r\nTransfer-Encoding: chunked\r\nContent-Length: 0",
        ):
            self.assertEqual(parse_headers(smuggled), (None, None, None), msg=f"smuggled not rejected: {smuggled!r}")

        # Verify _ensure_cloudflared checksum mismatch fails closed & unlinks .part
        m_dl = re.search(
            r"(def _ensure_cloudflared\(\):.*?\n    return target)",
            deployer._CANVASHUB_LAUNCHER_PY,
            re.DOTALL,
        )
        self.assertIsNotNone(m_dl)
        with tempfile.TemporaryDirectory() as tmp:
            fake_target = Path(tmp) / "cloudflared"
            dl_src = m_dl.group(1).replace('"/usr/local/bin/cloudflared"', repr(str(fake_target)))
            ns_dl = {
                "shutil": SimpleNamespace(which=lambda name: None),
                "os": os,
                "hashlib": hashlib,
                "subprocess": SimpleNamespace(
                    run=lambda cmd, **kw: Path(cmd[-1]).write_bytes(b"tampered-binary")
                ),
                "DEFAULT_CLOUDFLARED_VERSION": "2026.11.2",
                "DEFAULT_CLOUDFLARED_SHA256": "0" * 64,
            }
            exec(dl_src, ns_dl)
            with self.assertRaises(RuntimeError):
                ns_dl["_ensure_cloudflared"]()
            self.assertFalse(fake_target.exists())
            self.assertFalse(Path(str(fake_target) + ".part").exists())

    def test_21a_b_runtime_lock_skip_and_mio_fast_cancel(self):
        # 21a: Cancelled before acquiring lock should not call LOCK_UN
        with tempfile.TemporaryDirectory() as tmp:
            lease_path = Path(tmp) / "accel.lock"
            cancelled = threading.Event()
            cancelled.set()
            flock_ops = []
            with patch("fcntl.flock", side_effect=lambda fd, op: flock_ops.append(op)):
                with runtime_resources.local_accelerator(lease_path, cancelled, lambda x: None):
                    pass
            self.assertEqual(flock_ops, [])

        # 21b: Cancel mio sync does not block on slow worker
        cancel_ev = threading.Event()
        worker_entered = threading.Event()
        manifest = {
            "volumes": [{
                "slug": "vol-1",
                "vol": 1,
                "series": "pose",
                "sheet": "assets/sheets/a.jpg",
                "items": [{"id": "P-1", "name": "Slow", "tile": "assets/tiles/b.jpg"}],
            }]
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.object(mio_archive, "_archive_root", return_value=root), \
                 patch.object(mio_archive, "_fetch_remote_manifest", return_value=manifest), \
                 patch.object(mio_archive, "_download_single_asset", side_effect=lambda *a, **kw: (worker_entered.set(), time.sleep(2.0), "downloaded")[-1]):
                mio_archive._RUNS["r_cancel"] = {"run_id": "r_cancel", "status": "running"}
                t = threading.Thread(
                    target=mio_archive._run_sync_worker,
                    args=("r_cancel",),
                    kwargs={"force": True, "cancel_event": cancel_ev},
                )
                t0 = time.monotonic()
                t.start()
                self.assertTrue(worker_entered.wait(timeout=1.5))
                cancel_ev.set()
                t.join(timeout=1.0)
                elapsed = time.monotonic() - t0
                self.assertFalse(t.is_alive())
                self.assertLess(elapsed, 1.0)
                self.assertEqual(mio_archive._RUNS["r_cancel"]["status"], "cancelled")


if __name__ == "__main__":
    unittest.main()

import io
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from PIL import Image

from backend import mio_archive, prompt_source_sync, storage_paths
from backend.routes import mio_archive_routes
from backend.server import RequestHandler


def _jpeg_bytes(color=(210, 198, 175)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (24, 24), color).save(buf, "JPEG")
    return buf.getvalue()


def _sample_manifest(vol_count=1):
    volumes = [
        {
            "slug": "pose-03",
            "series": "pose",
            "vol": 3,
            "date": "2026-10-24",
            "url": "https://x.com/Mio_2am/status/2113941230740787453",
            "theme_zh": "坐姿 · 方凳与地面",
            "theme_en": "Seated studies",
            "tags": ["坐姿", "方凳"],
            "title": "Mio’s Pose Designs Vol. 03",
            "note": "静态坐姿",
            "sheet": "assets/sheets/pose-03.jpg",
            "count": 1,
            "items": [
                {
                    "no": 1,
                    "id": "P-03-01",
                    "name": "方块上托腮坐",
                    "tags": [],
                    "tile": "assets/tiles/pose-03-01.jpg",
                    "zh": "坐在方块上托腮。",
                    "prompt": "1girl, sitting on block, hand on cheek",
                    "prompt_zh": "一个女孩，坐方块，手托腮",
                }
            ],
        }
    ]
    if vol_count >= 2:
        volumes.append(
            {
                "slug": "hair-01",
                "series": "hair",
                "vol": 1,
                "date": "2026-10-11",
                "url": "https://x.com/Mio_2am/status/2109109503312703511",
                "theme_zh": "长发 · 刘海与层次",
                "theme_en": "Long hair",
                "tags": ["长发"],
                "title": "Mio’s Hairstyle Designs Vol. 01",
                "note": "长发",
                "sheet": "assets/sheets/hair-01.jpg",
                "count": 1,
                "items": [
                    {
                        "no": 1,
                        "id": "H-01-01",
                        "name": "Light Bangs Straight",
                        "tags": [],
                        "tile": "assets/tiles/hair-01-01.jpg",
                        "zh": "长直发。",
                        "prompt": "1girl, long straight hair",
                        "prompt_zh": "一个女孩，长直发",
                    }
                ],
            }
        )
    return {
        "source_url": "https://sleepyzone.online/mio-design-archive/",
        "source": "https://x.com/Mio_2am",
        "generated": "2026-11-25",
        "synced_at": "2026-11-28T00:00:00Z",
        "prefix": "masterpiece, best quality",
        "negative": "lowres, worst quality",
        "tagdict": {"1girl": "一个女孩", "sitting on block": "坐方块"},
        "volumes": volumes,
    }


class _MockResponse:
    def __init__(self, content: bytes, status_code: int = 200):
        self.content = content
        self.status_code = status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class MioArchiveServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.source_dir = Path(self.temp_dir.name) / "Source_Image"
        self.source_dir.mkdir(parents=True, exist_ok=True)
        self.source_patch = patch.object(storage_paths, "SOURCE_IMAGE_DIR", self.source_dir)
        self.source_patch.start()
        with mio_archive._RUNS_LOCK:
            mio_archive._RUNS.clear()
            mio_archive._CANCEL_EVENTS.clear()

    def tearDown(self):
        with mio_archive._RUNS_LOCK:
            for ev in mio_archive._CANCEL_EVENTS.values():
                ev.set()
        self.source_patch.stop()
        self.temp_dir.cleanup()

    def _wait_run(self, run_id: str, timeout: float = 5.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            run = mio_archive.get_mio_archive_sync_run(run_id)
            if run and run["status"] != "running":
                return run
            time.sleep(0.02)
        self.fail(f"Run {run_id} did not finish within {timeout}s")

    def test_empty_library_state(self):
        data = mio_archive.get_mio_archive_library()
        self.assertTrue(data["ok"])
        self.assertFalse(data["synced"])
        self.assertEqual(data["volumes"], [])
        self.assertEqual(data["counts"]["volumes"], 0)
        self.assertEqual(data["counts"]["local_images"], 0)

    def test_full_sync_incremental_skip_force_and_update_check(self):
        manifest = _sample_manifest(vol_count=1)
        jpg = _jpeg_bytes()
        calls = []

        def fake_get(url, timeout=25):
            calls.append(url)
            if url.endswith("/manifest.json"):
                return _MockResponse(json.dumps(manifest).encode("utf-8"))
            if url.endswith(".jpg"):
                return _MockResponse(jpg)
            return _MockResponse(b"", status_code=404)

        with patch.object(mio_archive.requests, "get", side_effect=fake_get):
            start_res = mio_archive.start_mio_archive_sync(force=False)
            self.assertTrue(start_res["started"])
            run = self._wait_run(start_res["run"]["run_id"])
            self.assertEqual(run["status"], "completed")
            self.assertEqual(run["downloaded_images"], 2)
            self.assertEqual(run["skipped_images"], 0)
            self.assertEqual(run["error_count"], 0)

            lib = mio_archive.get_mio_archive_library()
            self.assertTrue(lib["synced"])
            self.assertEqual(lib["counts"]["volumes"], 1)
            self.assertEqual(lib["counts"]["local_images"], 2)
            self.assertEqual(lib["counts"]["missing_images"], 0)
            vol = lib["volumes"][0]
            self.assertTrue(vol["sheet_cached"])
            self.assertEqual(vol["sheet_url"], "/source_image/mio_archive/assets/sheets/pose-03.jpg")
            self.assertTrue(vol["sheet_thumb_url"].startswith("/thumb/"))
            item = vol["items"][0]
            self.assertTrue(item["tile_cached"])
            self.assertEqual(item["tile_url"], "/source_image/mio_archive/assets/tiles/pose-03-01.jpg")

            resolved = prompt_source_sync.resolve_source_image("mio_archive/assets/tiles/pose-03-01.jpg")
            self.assertIsNotNone(resolved)
            self.assertTrue(resolved.is_file())

            status_same = mio_archive.check_mio_archive_updates()
            self.assertFalse(status_same["has_updates"])
            self.assertEqual(status_same["missing_images"], 0)

            # Second sync skips valid cached files
            second = mio_archive.start_mio_archive_sync(force=False)
            run2 = self._wait_run(second["run"]["run_id"])
            self.assertEqual(run2["status"], "completed")
            self.assertEqual(run2["downloaded_images"], 0)
            self.assertEqual(run2["skipped_images"], 2)

            # Force sync re-downloads
            forced = mio_archive.start_mio_archive_sync(force=True)
            run3 = self._wait_run(forced["run"]["run_id"])
            self.assertEqual(run3["downloaded_images"], 2)
            self.assertEqual(run3["skipped_images"], 0)

            # Remote adding volume 2 shows updates
            manifest["volumes"] = _sample_manifest(vol_count=2)["volumes"]
            status_new = mio_archive.check_mio_archive_updates()
            self.assertTrue(status_new["has_updates"])
            self.assertEqual(status_new["new_volumes"], 1)
            self.assertEqual(status_new["missing_images"], 2)

    def test_path_traversal_and_symlink_rejected(self):
        for bad in (
            "../secret.jpg",
            "assets/tiles/../../escape.jpg",
            "assets/other/pose-03-01.jpg",
            "/assets/tiles/pose-03-01.jpg",
        ):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    mio_archive._validate_rel_asset_path(bad)

        root = self.source_dir / "mio_archive"
        (root / "assets" / "tiles").mkdir(parents=True, exist_ok=True)
        outside = Path(self.temp_dir.name) / "outside.jpg"
        outside.write_bytes(_jpeg_bytes())
        link_path = root / "assets" / "tiles" / "pose-03-01.jpg"
        link_path.symlink_to(outside)
        with self.assertRaises(ValueError):
            mio_archive._safe_asset_file(root, "assets/tiles/pose-03-01.jpg")
        self.assertFalse(mio_archive._is_valid_image_file(link_path))

    def test_cancel_active_sync_run(self):
        manifest = _sample_manifest(vol_count=1)
        jpg = _jpeg_bytes()
        gate = threading.Event()

        def fake_get(url, timeout=25):
            if url.endswith("/manifest.json"):
                gate.wait(timeout=2.0)
                return _MockResponse(json.dumps(manifest).encode("utf-8"))
            return _MockResponse(jpg)

        with patch.object(mio_archive.requests, "get", side_effect=fake_get):
            res = mio_archive.start_mio_archive_sync()
            run_id = res["run"]["run_id"]
            stop_res = mio_archive.stop_mio_archive_sync(run_id)
            self.assertTrue(stop_res["ok"])
            gate.set()
            final_run = self._wait_run(run_id)
            self.assertEqual(final_run["status"], "cancelled")


class MioArchiveRouteTests(unittest.TestCase):
    def _make_handler(self, *, authed: bool, body: dict | None = None):
        handler = MagicMock(spec=RequestHandler)
        handler.require_auth.return_value = authed
        handler.read_json_body.return_value = body or {}
        handler.sent = []

        def capture_send(payload, status=200):
            handler.sent.append((status, payload))

        handler.send_json.side_effect = capture_send
        handler.handle_mio_archive_library = lambda: mio_archive_routes.handle_mio_archive_library(
            handler, get_mio_archive_library=lambda: {"ok": True, "synced": False}
        )
        handler.handle_mio_archive_check_updates = lambda: mio_archive_routes.handle_mio_archive_check_updates(
            handler, check_mio_archive_updates=lambda: {"ok": True, "has_updates": False}
        )
        handler.handle_mio_archive_sync = lambda: mio_archive_routes.handle_mio_archive_sync(
            handler, start_mio_archive_sync=lambda force=False: {"ok": True, "started": True, "run": {"run_id": "r1", "force": force}}
        )
        handler.handle_mio_archive_stop = lambda: mio_archive_routes.handle_mio_archive_stop(
            handler, stop_mio_archive_sync=lambda run_id="": {"ok": bool(run_id), "error": "missing"}
        )
        handler.handle_mio_archive_run = lambda run_id: mio_archive_routes.handle_mio_archive_run(
            handler, run_id, get_mio_archive_sync_run=lambda rid: {"run_id": rid} if rid == "r1" else None
        )
        return handler

    def test_routes_enforce_auth_in_server_dispatch(self):
        for method, path in (
            ("GET", "/api/mio-archive/library"),
            ("GET", "/api/mio-archive/check-updates"),
            ("GET", "/api/mio-archive/runs/r1"),
        ):
            with self.subTest(method=method, path=path):
                h = self._make_handler(authed=False)
                h.path = path
                RequestHandler.do_GET(h)
                h.require_auth.assert_called_once()
                self.assertEqual(h.sent, [])

        for path in ("/api/mio-archive/sync", "/api/mio-archive/stop"):
            with self.subTest(method="POST", path=path):
                h = self._make_handler(authed=False)
                h.path = path
                RequestHandler.do_POST(h)
                h.require_auth.assert_called_once()
                self.assertEqual(h.sent, [])

    def test_authenticated_route_responses(self):
        h = self._make_handler(authed=True, body={"force": True})
        h.path = "/api/mio-archive/sync"
        RequestHandler.do_POST(h)
        self.assertEqual(h.sent[0][0], 202)
        self.assertTrue(h.sent[0][1]["run"]["force"])

        h_run = self._make_handler(authed=True)
        h_run.path = "/api/mio-archive/runs/missing"
        RequestHandler.do_GET(h_run)
        self.assertEqual(h_run.sent[0][0], 404)


if __name__ == "__main__":
    unittest.main()

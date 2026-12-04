"""Regression tests for boot-scoped RuntimeTaskTracker and /api/tasks/runtime_recent."""
from __future__ import annotations

import io
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from backend import database
from backend.audio.storage import Store as AudioStore
from backend.routes.task_routes import handle_runtime_recent_tasks
from backend.services.runtime_tasks import RuntimeTaskTracker
from backend.video_control.storage import Store as VideoControlStore
from backend.video_edit.storage import ComposeStore as VideoComposeStore
from backend.video_understand.storage import Store as VideoUnderstandStore


ROOT = Path(__file__).resolve().parents[1]


class RuntimeTaskTrackerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db_path = str(self.root / 'tasks.db')
        self.db_patch = patch.object(database, 'DB_PATH', self.db_path)
        self.db_patch.start()
        database.init_db()

        self.audio_store = AudioStore(self.root / 'audio')
        self.vu_store = VideoUnderstandStore(self.root / 'video-understand')
        self.vc_store = VideoControlStore(self.root / 'video-control')
        self.ve_store = VideoComposeStore(self.root / 'video-edit')

    def tearDown(self) -> None:
        self.db_patch.stop()
        self.tmp.cleanup()

    def _sources(self) -> dict:
        return {
            'music': self.audio_store.list,
            'video_understand': self.vu_store.recent,
            'video_control': self.vc_store.recent,
            'video_compose': self.ve_store.recent,
        }

    @staticmethod
    def _format_main(row: dict) -> dict:
        return dict(row)

    def test_boot_boundary_excludes_preboot_and_same_second_interrupted_but_keeps_active_and_postboot(self) -> None:
        # 1. Pre-boot succeeded task and pre-boot task marked failed/interrupted at startup (t=1000)
        database.create_task(
            'pre_done_1',
            'old prompt',
            {
                'workflow': 'Krea2.json',
                'api_key': 'secret-must-not-leak',
                'password': 'hidden-password',
                'token': 'secret-token',
            },
            status='succeeded',
            task_type='comfy',
        )
        with database.get_db() as conn:
            conn.execute(
                'UPDATE tasks SET created_at=?, updated_at=?, finished_at=? WHERE task_id=?',
                (900, 950, 950, 'pre_done_1'),
            )
            conn.commit()

        # Startup-recovered same-second failure at t=1000
        database.create_task('pre_interrupted_same_sec', 'crash prompt', {}, status='failed', task_type='gpt')
        with database.get_db() as conn:
            conn.execute(
                'UPDATE tasks SET created_at=?, updated_at=?, finished_at=? WHERE task_id=?',
                (995, 1000, 1000, 'pre_interrupted_same_sec'),
            )
            conn.commit()

        # Active recovered task created before boot (e.g. cloud Colab job still queued)
        database.create_task('pre_active_1', 'cloud prompt', {'model_id': 'minimax_h3_image'}, status='processing', task_type='easycolab-h3-image')
        with database.get_db() as conn:
            conn.execute(
                'UPDATE tasks SET created_at=?, updated_at=?, finished_at=NULL WHERE task_id=?',
                (980, 990, 'pre_active_1'),
            )
            conn.commit()

        # Domain stores: pre-boot interrupted same-second + pre-boot succeeded
        pre_music = self.audio_store.create({'operation': 'generate'})
        self.audio_store.update(pre_music['id'], status='interrupted', stage='服务已重启，请重新提交', finished_at=1000.2)
        with self.audio_store.db() as db:
            row = json.loads(db.execute('SELECT data FROM jobs WHERE id=?', (pre_music['id'],)).fetchone()['data'])
            row['created_at'] = 990.0
            db.execute('UPDATE jobs SET data=? WHERE id=?', (json.dumps(row), pre_music['id']))

        pre_compose = self.ve_store.create({'clips': []}, {'count': 1})
        self.ve_store.update(pre_compose['id'], status='interrupted', stage='服务重启，合成已中断', updated_at=1000.4)
        with self.ve_store.db() as db:
            row = json.loads(db.execute('SELECT data FROM jobs WHERE id=?', (pre_compose['id'],)).fetchone()[0])
            row['created_at'] = 985.0
            row['updated_at'] = 1000.4
            db.execute('UPDATE jobs SET data=? WHERE id=?', (json.dumps(row), pre_compose['id']))

        # Mark boot at 1000.5 AFTER startup recovery
        tracker = RuntimeTaskTracker()
        meta = tracker.mark_booted(
            query_main_tasks=database.get_recent_runtime_tasks,
            domain_sources=self._sources(),
            boot_id='boot_test_1',
            started_at=1000.5,
        )
        self.assertEqual(meta['server_boot_id'], 'boot_test_1')

        # Immediately after boot, only pre_active_1 appears (clean 0 history, 0 failed)
        initial = tracker.collect_recent(
            query_main_tasks=database.get_recent_runtime_tasks,
            format_main_task=self._format_main,
            domain_sources=self._sources(),
            limit=20,
        )
        self.assertEqual([t['task_id'] for t in initial['tasks']], ['pre_active_1'])

        # Simulate gallery asset deletion bumping updated_at on pre_done_1 without changing created_at/finished_at
        database.update_task_fields('pre_done_1', result_files='[]')
        after_asset_delete = tracker.collect_recent(
            query_main_tasks=database.get_recent_runtime_tasks,
            format_main_task=self._format_main,
            domain_sources=self._sources(),
            limit=20,
        )
        self.assertEqual([t['task_id'] for t in after_asset_delete['tasks']], ['pre_active_1'])

        # Same-integer-second new task created AFTER mark_booted MUST be included
        database.create_task(
            'post_same_sec_1',
            'new prompt',
            {
                'google_provider_route': 'google_web',
                'api_key': 'secret-key-2',
            },
            status='succeeded',
            task_type='google-edit',
        )
        with database.get_db() as conn:
            conn.execute(
                'UPDATE tasks SET created_at=?, updated_at=?, finished_at=? WHERE task_id=?',
                (1000, 1000, 1000, 'post_same_sec_1'),
            )
            conn.commit()

        # Retrying pre_interrupted_same_sec bumps status/finished_at/run_count -> included
        database.update_task(
            'pre_interrupted_same_sec',
            'succeeded',
            result_file='retried.png',
            finished_at=1002,
            run_count=2,
        )

        # New domain jobs created after boot (1001+)
        post_vu = self.vu_store.create({'mode': 'summary'})
        self.vu_store.update(post_vu['id'], status='succeeded', progress_message='完成', created_at=1001.2, finished_at=1003.0)

        post_vc = self.vc_store.create({'control': 'dolly'})
        self.vc_store.update(post_vc['id'], status='failed', error='GPU OOM', created_at=1001.5, finished_at=1004.0)

        collected = tracker.collect_recent(
            query_main_tasks=database.get_recent_runtime_tasks,
            format_main_task=self._format_main,
            domain_sources=self._sources(),
            limit=20,
        )
        ids = [t['task_id'] for t in collected['tasks']]
        self.assertEqual(ids[0], 'pre_active_1')  # active first
        self.assertIn('post_same_sec_1', ids)
        self.assertIn('pre_interrupted_same_sec', ids)
        self.assertIn(post_vu['id'], ids)
        self.assertIn(post_vc['id'], ids)
        self.assertNotIn('pre_done_1', ids)
        self.assertNotIn(pre_music['id'], ids)
        self.assertNotIn(pre_compose['id'], ids)

        # Secret keys must never leak in serialized tasks
        dumped = json.dumps(collected, ensure_ascii=False)
        self.assertNotIn('secret-key-2', dumped)
        self.assertNotIn('secret-must-not-leak', dumped)
        self.assertNotIn('hidden-password', dumped)

        post_item = next(t for t in collected['tasks'] if t['task_id'] == 'post_same_sec_1')
        self.assertEqual(post_item['node_title'], 'Gemini Web')
        self.assertEqual(post_item['provider_route'], 'google_web')

    def test_route_handler_clamps_limit_and_serializes(self) -> None:
        import urllib.parse

        calls: list[int] = []

        class Handler:
            def __init__(self) -> None:
                self.payloads: list[tuple[int, dict]] = []

            def send_json(self, payload: dict, status: int = 200) -> None:
                self.payloads.append((status, payload))

        h = Handler()
        handle_runtime_recent_tasks(
            h,
            urllib.parse.urlparse('/api/tasks/runtime_recent?limit=999'),
            page_int=lambda raw, default, minimum=0, maximum=500: max(minimum, min(maximum, int(raw))),
            collect_recent_tasks=lambda limit=20: calls.append(limit) or {'tasks': [], 'count': 0, 'limit_seen': limit},
        )
        self.assertEqual(calls, [100])
        self.assertEqual(h.payloads[0][0], 200)
        self.assertEqual(h.payloads[0][1]['limit_seen'], 100)

    def test_server_http_route_requires_auth_and_returns_boot_payload(self) -> None:
        app_data_dir = self.root / 'app_data'
        app_data_dir.mkdir(parents=True, exist_ok=True)
        settings_file = app_data_dir / 'settings.json'
        settings_file.write_text(
            json.dumps({'miniapp_access_password': 'unit-test-password'}),
            encoding='utf-8',
        )
        script = (
            'import io, json\n'
            'from backend import server, database\n'
            'database.init_db()\n'
            'server._mark_runtime_server_booted()\n'
            'database.create_task("http_boot_1", "p", {"type": "gpt"}, status="succeeded", task_type="gpt")\n'
            'def call(path, cookie=""):\n'
            '    out = io.BytesIO()\n'
            '    h = object.__new__(server.RequestHandler)\n'
            '    h.path = path\n'
            '    h.request_version = "HTTP/1.1"\n'
            '    h.headers = {"Cookie": cookie} if cookie else {}\n'
            '    h.rfile = io.BytesIO(b"")\n'
            '    h.wfile = out\n'
            '    status_box = [200]\n'
            '    def send_json(payload, status=200):\n'
            '        status_box[0] = status\n'
            '        out.write(json.dumps(payload).encode())\n'
            '    h.send_json = send_json\n'
            '    h.send_response = lambda code, msg=None: status_box.__setitem__(0, code)\n'
            '    h.send_header = lambda k, v: None\n'
            '    h.end_headers = lambda: None\n'
            '    h.do_GET()\n'
            '    raw = out.getvalue().decode("utf-8", errors="replace")\n'
            '    return status_box[0], json.loads(raw) if raw.strip().startswith("{") else raw\n'
            'unauth_code, unauth_body = call("/api/tasks/runtime_recent")\n'
            'token = server._build_auth_cookie_value()\n'
            'ok_code, ok_body = call("/api/tasks/runtime_recent?limit=15", cookie=f"{server.AUTH_COOKIE_NAME}={token}")\n'
            'print(json.dumps({"unauth_code": unauth_code, "ok_code": ok_code, "ok_body": ok_body}))\n'
        )
        env = {
            **os.environ,
            'PYTHONPATH': str(ROOT),
            'CANVASHUB_DATA_DIR': str(app_data_dir),
            'MINIAPP_ACCESS_PASSWORD': 'unit-test-password',
            'CANVASHUB_DISABLE_LOCAL_EXTENSIONS': '1',
        }
        proc = subprocess.run(
            [sys.executable, '-c', script],
            cwd=str(ROOT),
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr or proc.stdout)
        result = json.loads(proc.stdout.strip().splitlines()[-1])
        self.assertEqual(result['unauth_code'], 401)
        self.assertEqual(result['ok_code'], 200)
        body = result['ok_body']
        self.assertTrue(body['server_boot_id'])
        self.assertGreater(body['server_started_at'], 0)
        self.assertEqual([t['task_id'] for t in body['tasks']], ['http_boot_1'])


if __name__ == '__main__':
    unittest.main()

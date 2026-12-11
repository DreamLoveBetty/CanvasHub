"""Offline Gemini Web no-image regressions. Synthetic frames only; no network."""
from __future__ import annotations

import importlib.util
import json
from types import SimpleNamespace
import unittest

HAS_WEB = all(importlib.util.find_spec(name) for name in ('curl_cffi', 'orjson', 'pydantic'))


def _candidate(*, text, images=False, edit=False, rcid='rc_synthetic'):
    entry = [[None, None, None, [None, None, 'synthetic image',
        'https://lh3.googleusercontent.com/gg/preview=s1024-rj', None, '$synthetic-token']],
        ['http://googleusercontent.com/image_generation_content/0', 0], None,
        [23, 'synthetic description']]
    candidate = [None] * 38
    candidate[0], candidate[1], candidate[8] = rcid, [text], [2]
    if not images:
        candidate[12] = [None] * 8
        return candidate
    candidate[12] = [{'8': [[entry]]}] if edit else [None] * 8
    if not edit:
        candidate[12][7] = [[entry]]
    return candidate


def _stream_bytes(candidates):
    chunks = []
    for index, candidate in enumerate(candidates):
        body = [None, ['c_synthetic', 'r_synthetic'], None, None, [candidate]]
        frame = json.dumps([['wrb.fr', None, json.dumps(body)]])
        prefix = ")]}'\n" if index == 0 else ''
        chunks.append(prefix + str(len(frame) + 2) + '\n' + frame + '\n')
    return ''.join(chunks).encode()


@unittest.skipUnless(HAS_WEB, 'Requires Web runtime dependencies')
class LastFrameOmitsGeneratedImageTest(unittest.IsolatedAsyncioTestCase):
    async def _client(self, candidates):
        from curl_cffi.requests import AsyncSession
        from sidecars.google_web.vendor.gemini_webapi import GeminiClient

        client = GeminiClient(secure_1psid='synthetic-cookie', authuser=2)
        client._running = True
        client.access_token = 'synthetic-access-token'
        raw = _stream_bytes(candidates)

        class Response:
            status_code = 200

            async def aiter_content(self):
                yield raw

        class Stream:
            async def __aenter__(self):
                return Response()

            async def __aexit__(self, *_):
                pass

        async def post(url, **kwargs):
            return SimpleNamespace(status_code=200, text='[]')

        http = AsyncSession()
        self.addAsyncCleanup(http.close)
        http.post, http.stream = post, (lambda *args, **kwargs: Stream())
        client.client = http
        return client

    async def test_generate_content_keeps_images_when_final_frame_omits_them(self):
        from sidecars.google_web.vendor.gemini_webapi.types import GeneratedImage

        client = await self._client([
            _candidate(text='mid-stream image', images=True, edit=True),
            _candidate(text='final text only', images=False, edit=True),
        ])
        output = await client.generate_content('synthetic edit', temporary=True, pro_image=True)
        images = [image for image in output.images if isinstance(image, GeneratedImage)]
        self.assertEqual(len(images), 1)
        self.assertEqual(output.text, 'final text only')

    async def test_text_only_stream_still_has_no_generated_image(self):
        from sidecars.google_web.vendor.gemini_webapi.types import GeneratedImage

        client = await self._client([_candidate(text='text only', images=False)])
        output = await client.generate_content('synthetic', temporary=True, pro_image=True)
        images = [image for image in output.images if isinstance(image, GeneratedImage)]
        self.assertEqual(images, [])
        self.assertEqual(output.text, 'text only')


@unittest.skipUnless(HAS_WEB, 'Requires Web runtime dependencies')
class NoImageDiagnosticTest(unittest.IsolatedAsyncioTestCase):
    async def test_upstream_no_image_reports_structure_counts_without_text(self):
        from sidecars.google_web.errors import WebError
        from sidecars.google_web.upstream import GeminiWebUpstream
        from sidecars.google_web.vendor.gemini_webapi.types import Candidate, ModelOutput

        class DummyUpstream(GeminiWebUpstream):
            def __init__(self):
                self.sessions = {'acct': {'client': self}}
                self.settings = SimpleNamespace(timeout=5, proxy_url='')
                self.download_diagnostics = SimpleNamespace()

            def flush(self, account_id, client):
                return None

        output = ModelOutput(
            metadata=['c', 'r'],
            candidates=[Candidate(rcid='rc1', text='synthetic refusal text', thoughts='thinking notes',
                                  web_images=[], generated_images=[], generated_videos=[], generated_media=[])],
        )

        class FakeClient:
            async def generate_content(self, *args, **kwargs):
                return output

        upstream = DummyUpstream()
        upstream.sessions['acct']['client'] = FakeClient()
        request = {
            'contents': [{'parts': [{'text': 'synthetic prompt'}]}],
            'generationConfig': {'imageConfig': {'aspectRatio': '16:9', 'imageSize': '2K'}},
        }
        with self.assertLogs('sidecars.google_web.upstream', level='WARNING') as captured_logs:
            with self.assertRaises(WebError) as caught:
                await upstream.generate('acct', request)
        error = caught.exception
        self.assertEqual(error.code, 'web_no_image')
        self.assertIn('仅返回文本/思考过程', str(error))
        details = error.details
        self.assertIsInstance(details, dict)
        self.assertEqual(details.get('candidate_count'), 1)
        self.assertEqual(details.get('generated_image_count'), 0)
        self.assertEqual(details.get('web_image_count'), 0)
        self.assertEqual(details.get('text_len'), len('synthetic refusal text'))
        self.assertEqual(details.get('thoughts_len'), len('thinking notes'))
        self.assertIs(details.get('refusal_boilerplate'), False)
        self.assertEqual(details.get('reference_count'), 0)
        log_blob = '\n'.join(captured_logs.output)
        self.assertIn('gemini web generate no image', log_blob)
        blob = json.dumps(details, ensure_ascii=False) + '\n' + log_blob + '\n' + str(error)
        self.assertNotIn('synthetic refusal text', blob)
        self.assertNotIn('thinking notes', blob)
        self.assertNotIn('synthetic prompt', blob)

    async def test_upstream_no_image_detects_refusal_boilerplate_and_ref_count(self):
        import base64
        from sidecars.google_web.errors import WebError
        from sidecars.google_web.upstream import GeminiWebUpstream
        from sidecars.google_web.vendor.gemini_webapi.types import Candidate, ModelOutput

        class DummyUpstream(GeminiWebUpstream):
            def __init__(self):
                self.sessions = {'acct': {'client': self}}
                self.settings = SimpleNamespace(timeout=5, proxy_url='')
                self.download_diagnostics = SimpleNamespace()

            def flush(self, account_id, client):
                return None

        refusal_text = '我只是一个语言模型，不具备这方面的信息或能力，因此没法帮到你。'
        output = ModelOutput(
            metadata=['c', 'r'],
            candidates=[Candidate(rcid='rc1', text=refusal_text, thoughts='internal reasoning SECRET-THOUGHT',
                                  web_images=[], generated_images=[], generated_videos=[], generated_media=[])],
        )

        class FakeClient:
            async def generate_content(self, *args, **kwargs):
                return output

        upstream = DummyUpstream()
        upstream.sessions['acct']['client'] = FakeClient()
        tiny_png_b64 = base64.b64encode(
            b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde'
            b'\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0\x00\x00\x03\x01\x01\x00\xc9\xfe\x92\xef\x00\x00\x00\x00IEND\xaeB`\x82'
        ).decode('ascii')
        request = {
            'contents': [{'parts': [
                {'text': 'synthetic secret prompt'},
                {'inlineData': {'mimeType': 'image/png', 'data': tiny_png_b64}},
            ]}],
            'generationConfig': {'imageConfig': {'aspectRatio': '16:9', 'imageSize': '2K'}},
        }
        with self.assertLogs('sidecars.google_web.upstream', level='WARNING') as captured_logs:
            with self.assertRaises(WebError) as caught:
                await upstream.generate('acct', request)
        error = caught.exception
        self.assertEqual(error.code, 'web_no_image')
        self.assertIn('拒答文本', str(error))
        self.assertIs(error.details.get('refusal_boilerplate'), True)
        self.assertEqual(error.details.get('reference_count'), 1)
        log_blob = '\n'.join(captured_logs.output)
        self.assertIn('refusal_boilerplate', log_blob)
        combined = json.dumps(error.details, ensure_ascii=False) + '\n' + log_blob + '\n' + str(error)
        self.assertNotIn(refusal_text, combined)
        self.assertNotIn('SECRET-THOUGHT', combined)
        self.assertNotIn('synthetic secret prompt', combined)

    async def test_stream_1155_maps_to_429_web_upstream_rejected_with_safe_details(self):
        from curl_cffi.requests import AsyncSession
        from sidecars.google_web.errors import WebError
        from sidecars.google_web.upstream import GeminiWebUpstream
        from sidecars.google_web.vendor.gemini_webapi import GeminiClient
        from sidecars.google_web.vendor.gemini_webapi.exceptions import APIError

        frame = json.dumps([['wrb.fr', None, None, None, None,
            [13, None, [['synthetic.BardErrorInfo', [1155, None, 'SECRET-RAW-MESSAGE']]]], 'generic']])
        raw = (")]}'\n" + str(len(frame) + 2) + '\n' + frame + '\n').encode()

        class Response:
            status_code = 200

            async def aiter_content(self):
                yield raw

        class Stream:
            async def __aenter__(self):
                return Response()

            async def __aexit__(self, *_):
                pass

        def build_client():
            async def post(url, **kwargs):
                return SimpleNamespace(status_code=200, text='[]')

            session = AsyncSession()
            async def close_session(s=session):
                if not getattr(s, '_closed', False):
                    await s.close()

            self.addAsyncCleanup(close_session)
            session.post, session.stream = post, (lambda *args, **kwargs: Stream())
            instance = GeminiClient(secure_1psid='synthetic-cookie', authuser=0)
            instance._running = True
            instance.access_token = 'synthetic-access-token'
            instance.client = session
            return instance

        client = build_client()

        class DummyUpstream(GeminiWebUpstream):
            def __init__(self):
                self.sessions = {'acct': {'client': client}}
                self.settings = SimpleNamespace(timeout=5, proxy_url='')
                self.download_diagnostics = SimpleNamespace()

            def flush(self, account_id, client):
                return None

        upstream = DummyUpstream()
        request = {
            'contents': [{'parts': [{'text': 'synthetic prompt'}]}],
            'generationConfig': {'imageConfig': {'aspectRatio': '16:9', 'imageSize': '2K'}},
        }
        with self.assertLogs('sidecars.google_web.upstream', level='WARNING') as captured_logs:
            with self.assertRaises(WebError) as caught:
                await upstream.generate('acct', request)
        error = caught.exception
        self.assertEqual(error.status, 429)
        self.assertEqual(error.code, 'web_upstream_rejected')
        self.assertEqual(error.details, {
            'phase': 'generate_content',
            'error_type': 'APIError',
            'api_error_code': 1155,
        })
        self.assertIn('1155', str(error))
        combined = str(error) + json.dumps(error.details) + '\n'.join(captured_logs.output)
        self.assertNotIn('SECRET-RAW-MESSAGE', combined)
        self.assertNotIn('synthetic prompt', combined)

        # Also verify GeminiClient._process_parts sets api_error_code directly.
        direct_client = build_client()
        with self.assertRaises(APIError) as api_caught:
            await direct_client.generate_content('synthetic', temporary=True, pro_image=True, aspect_ratio='16:9')
        self.assertEqual(getattr(api_caught.exception, 'api_error_code', None), 1155)

    async def test_generic_generation_exception_maps_to_502_with_safe_details(self):
        from sidecars.google_web.errors import WebError
        from sidecars.google_web.upstream import GeminiWebUpstream

        class DummyUpstream(GeminiWebUpstream):
            def __init__(self):
                self.sessions = {'acct': {'client': self}}
                self.settings = SimpleNamespace(timeout=5, proxy_url='')
                self.download_diagnostics = SimpleNamespace()

            def flush(self, account_id, client):
                return None

        class FailingClient:
            async def generate_content(self, *args, **kwargs):
                raise RuntimeError('SECRET-INTERNAL-URL-OR-TOKEN')

        upstream = DummyUpstream()
        upstream.sessions['acct']['client'] = FailingClient()
        request = {
            'contents': [{'parts': [{'text': 'synthetic prompt'}]}],
            'generationConfig': {'imageConfig': {'aspectRatio': '16:9', 'imageSize': '2K'}},
        }
        with self.assertLogs('sidecars.google_web.upstream', level='WARNING') as captured_logs:
            with self.assertRaises(WebError) as caught:
                await upstream.generate('acct', request)
        error = caught.exception
        self.assertEqual(error.status, 502)
        self.assertEqual(error.code, 'web_execution_unknown')
        self.assertEqual(error.details, {
            'phase': 'generate_content',
            'error_type': 'RuntimeError',
        })
        self.assertIn('generate_content / RuntimeError', str(error))
        combined = str(error) + json.dumps(error.details) + '\n'.join(captured_logs.output)
        self.assertNotIn('SECRET-INTERNAL-URL-OR-TOKEN', combined)
        self.assertNotIn('synthetic prompt', combined)

    async def test_mid_generation_tool_1155_reports_generation_stage_rejection_and_short_cooldown(self):
        import base64
        import time
        from curl_cffi.requests import AsyncSession
        from sidecars.google_web.errors import WebError
        from sidecars.google_web.pool import WebPool
        from sidecars.google_web.upstream import GeminiWebUpstream
        from sidecars.google_web.vendor.gemini_webapi import GeminiClient

        tool_inner = json.dumps([
            None,
            ['c_synthetic', 'r_synthetic'],
            {'7': [None, ['data_analysis_tool', [None, None, 'Creating your image', ''], 1]], '44': True},
        ])
        tool_frame = json.dumps([['wrb.fr', None, tool_inner]])
        err_frame = json.dumps([['wrb.fr', None, None, None, None,
            [13, None, [['synthetic.BardErrorInfo', [1155, None, 'SECRET-RAW-MESSAGE']]]], 'generic']])
        raw = (
            ")]}'\n"
            + str(len(tool_frame) + 2) + '\n' + tool_frame + '\n'
            + str(len(err_frame) + 2) + '\n' + err_frame + '\n'
        ).encode()

        class Response:
            status_code = 200

            async def aiter_content(self):
                yield raw

        class Stream:
            async def __aenter__(self):
                return Response()

            async def __aexit__(self, *_):
                pass

        async def post(url, **kwargs):
            text = '/contrib_service/ttl_1d/synthetic' if 'upload' in str(url) else '[]'
            return SimpleNamespace(status_code=200, text=text, raise_for_status=lambda: None)

        session = AsyncSession()
        async def close_session(s=session):
            if not getattr(s, '_closed', False):
                await s.close()

        self.addAsyncCleanup(close_session)
        session.post, session.stream = post, (lambda *args, **kwargs: Stream())
        client = GeminiClient(secure_1psid='synthetic-cookie', authuser=0)
        client._running = True
        client.access_token = 'synthetic-access-token'
        client.push_id = 'feeds/synthetic'
        client.client = session

        class DummyUpstream(GeminiWebUpstream):
            def __init__(self):
                self.sessions = {'acct': {'client': client}}
                self.settings = SimpleNamespace(timeout=5, proxy_url='')
                self.download_diagnostics = SimpleNamespace()

            def flush(self, account_id, client):
                return None

        upstream = DummyUpstream()
        tiny_png_b64 = base64.b64encode(
            b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde'
            b'\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0\x00\x00\x03\x01\x01\x00\xc9\xfe\x92\xef\x00\x00\x00\x00IEND\xaeB`\x82'
        ).decode('ascii')
        request = {
            'contents': [{'parts': [
                {'text': 'synthetic edit prompt'},
                {'inlineData': {'mimeType': 'image/png', 'data': tiny_png_b64}},
            ]}],
            'generationConfig': {'imageConfig': {'aspectRatio': '16:9', 'imageSize': '2K'}},
        }
        with self.assertLogs('sidecars.google_web.upstream', level='WARNING') as captured_logs:
            with self.assertRaises(WebError) as caught:
                await upstream.generate('acct', request)
        error = caught.exception
        self.assertEqual(error.status, 429)
        self.assertEqual(error.code, 'web_upstream_rejected')
        self.assertEqual(error.details, {
            'phase': 'generate_content',
            'error_type': 'APIError',
            'api_error_code': 1155,
            'image_tool_started': True,
        })
        self.assertIn('图片生成阶段', str(error))
        self.assertIn('参考图', str(error))
        combined = str(error) + json.dumps(error.details) + '\n'.join(captured_logs.output)
        self.assertNotIn('SECRET-RAW-MESSAGE', combined)
        self.assertNotIn('synthetic edit prompt', combined)

        # Verify WebPool applies a short anti-burst cooldown (<=10s) rather than locking the healthy account for 60s.
        patched = {}
        class DummyStore:
            def get(self, account_id):
                return {'id': account_id, 'failure_count': 0}

            def patch(self, account_id, data):
                patched.update(data)

        pool = WebPool(DummyStore(), upstream, SimpleNamespace(cooldown_seconds=60))
        before = time.time()
        pool.failure('acct', error)
        cooldown_delta = patched['cooldown_until'] - before
        self.assertGreater(cooldown_delta, 0)
        self.assertLessEqual(cooldown_delta, 10.5)

    async def test_otaq7b_parses_gemini4_models_and_upstream_selects_model_number_1(self):
        from curl_cffi.requests import AsyncSession
        from sidecars.google_web.upstream import GeminiWebUpstream, _select_image_model
        from sidecars.google_web.vendor.gemini_webapi import GeminiClient
        from sidecars.google_web.vendor.gemini_webapi.types import Candidate, ModelOutput

        otaq_payload = [None] * 18
        otaq_payload[14] = 1000
        otaq_payload[16] = [8]
        otaq_payload[17] = [19]
        otaq_payload[15] = [
            ['e6fa609c3fa255c0', 'Neon', None, None, None, None, None, None, None, 3, 'Neon', '4 Neon', 'Deeper analysis', None, None, None, None, 3],
            ['56fdd199312815e2', 'Hydrogen', None, None, None, None, None, None, None, 1, 'Hydrogen', '4 Hydrogen', 'Fast daily model', None, None, None, None, 1],
            ['95a4c0abcba24364', 'Argon', None, None, None, None, None, None, None, 8, 'Argon', '4 Argon', 'Reasoning', None, None, None, None, 8],
        ]
        rpc_frame = json.dumps([['wrb.fr', 'otAQ7b', json.dumps(otaq_payload)]])
        raw_rpc = (")]}'\n" + str(len(rpc_frame) + 2) + '\n' + rpc_frame + '\n').encode()

        session = AsyncSession()
        async def close_session(s=session):
            if not getattr(s, '_closed', False):
                await s.close()
        self.addAsyncCleanup(close_session)

        async def post(url, **kwargs):
            return SimpleNamespace(status_code=200, text=raw_rpc.decode())

        session.post = post
        client = GeminiClient(secure_1psid='synthetic-cookie', authuser=0)
        client.client = session
        client.access_token = 'synthetic-token'
        client._running = True
        await client._fetch_user_status()

        models = client.list_models()
        self.assertEqual(len(models), 3)
        by_id = {m.model_id: m for m in models}
        self.assertEqual(by_id['56fdd199312815e2'].model_number, 1)
        self.assertEqual(by_id['56fdd199312815e2'].display_name, '4 Hydrogen')
        self.assertEqual(by_id['e6fa609c3fa255c0'].model_number, 3)
        self.assertEqual(by_id['95a4c0abcba24364'].model_number, 8)

        selected = _select_image_model(client)
        self.assertIsNotNone(selected)
        self.assertEqual(selected.model_id, '56fdd199312815e2')
        self.assertEqual(selected.model_number, 1)

        seen_kwargs = []
        class RecordingClient:
            def list_models(self):
                return models

            async def generate_content(self, prompt, **kwargs):
                seen_kwargs.append(kwargs)
                out = ModelOutput(
                    metadata=['c', 'r'],
                    candidates=[Candidate(rcid='rc1', text='synthetic refusal text',
                                          web_images=[], generated_images=[], generated_videos=[], generated_media=[])],
                )
                out._upstream_model = '4 Hydrogen'
                out._failure_reply_flag = True
                return out

        class DummyUpstream(GeminiWebUpstream):
            def __init__(self):
                self.sessions = {'acct': {'client': RecordingClient()}}
                self.settings = SimpleNamespace(timeout=5, proxy_url='')
                self.download_diagnostics = SimpleNamespace()

            def flush(self, account_id, client):
                return None

        upstream = DummyUpstream()
        request = {
            'contents': [{'parts': [{'text': 'synthetic secret prompt'}]}],
            'generationConfig': {'imageConfig': {'aspectRatio': '9:16', 'imageSize': '2K'}},
        }
        with self.assertLogs('sidecars.google_web.upstream', level='WARNING'):
            from sidecars.google_web.errors import WebError
            with self.assertRaises(WebError) as caught:
                await upstream.generate('acct', request)
        self.assertEqual(len(seen_kwargs), 1)
        self.assertEqual(seen_kwargs[0]['model'].model_id, '56fdd199312815e2')
        self.assertEqual(caught.exception.details.get('upstream_model'), '4 Hydrogen')
        self.assertIs(caught.exception.details.get('failure_reply_flag'), True)

    async def test_stream_1155_captures_safe_upstream_model_and_failure_flag_without_text(self):
        from curl_cffi.requests import AsyncSession
        from sidecars.google_web.errors import WebError
        from sidecars.google_web.upstream import GeminiWebUpstream
        from sidecars.google_web.vendor.gemini_webapi import GeminiClient

        meta_inner = [None] * 45
        meta_inner[1] = ['c_synthetic', 'r_synthetic']
        meta_inner[31] = True
        meta_inner[42] = ['56fdd199312815e2', None, None, '4 Hydrogen', True]
        meta_frame = json.dumps([['wrb.fr', None, json.dumps(meta_inner)]])
        err_frame = json.dumps([['wrb.fr', None, None, None, None,
            [13, None, [['synthetic.BardErrorInfo', [1155, None, 'SECRET-RAW-MESSAGE']]]], 'generic']])
        raw = (
            ")]}'\n"
            + str(len(meta_frame) + 2) + '\n' + meta_frame + '\n'
            + str(len(err_frame) + 2) + '\n' + err_frame + '\n'
        ).encode()

        class Response:
            status_code = 200

            async def aiter_content(self):
                yield raw

        class Stream:
            async def __aenter__(self):
                return Response()

            async def __aexit__(self, *_):
                pass

        session = AsyncSession()
        async def close_session(s=session):
            if not getattr(s, '_closed', False):
                await s.close()
        self.addAsyncCleanup(close_session)
        async def post(*args, **kwargs):
            return SimpleNamespace(status_code=200, text='[]')
        session.post = post
        session.stream = lambda *args, **kwargs: Stream()
        client = GeminiClient(secure_1psid='synthetic-cookie', authuser=0)
        client._running = True
        client.access_token = 'synthetic-access-token'
        client.client = session

        class DummyUpstream(GeminiWebUpstream):
            def __init__(self):
                self.sessions = {'acct': {'client': client}}
                self.settings = SimpleNamespace(timeout=5, proxy_url='')
                self.download_diagnostics = SimpleNamespace()

            def flush(self, account_id, client):
                return None

        upstream = DummyUpstream()
        request = {
            'contents': [{'parts': [{'text': 'synthetic secret prompt'}]}],
            'generationConfig': {'imageConfig': {'aspectRatio': '9:16', 'imageSize': '2K'}},
        }
        with self.assertLogs('sidecars.google_web.upstream', level='WARNING') as captured_logs:
            with self.assertRaises(WebError) as caught:
                await upstream.generate('acct', request)
        err = caught.exception
        self.assertEqual(err.code, 'web_upstream_rejected')
        self.assertEqual(err.details.get('api_error_code'), 1155)
        self.assertEqual(err.details.get('upstream_model'), '4 Hydrogen')
        self.assertIs(err.details.get('failure_reply_flag'), True)
        log_blob = '\n'.join(captured_logs.output)
        self.assertIn('frames=2', log_blob)
        self.assertNotIn('SECRET-RAW-MESSAGE', log_blob + json.dumps(err.details))
        self.assertNotIn('synthetic secret prompt', log_blob + json.dumps(err.details))

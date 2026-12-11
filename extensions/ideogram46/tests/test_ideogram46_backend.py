"""Offline unit and host-integration tests for the Ideogram 4.6 MLX BF16 extension."""
from __future__ import annotations

import io
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest import mock

from PIL import Image

ROOT = Path(__file__).resolve().parents[3]
EXT_DIR = Path(__file__).resolve().parents[1]
EXT_BACKEND = EXT_DIR / "backend"
for _p in (str(EXT_BACKEND), str(ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from backend.local_extensions import LocalExtensionRegistry  # noqa: E402
from backend.runtime_resources import IdleWorkerCoordinator  # noqa: E402
from ideogram46_ext import contracts, environment, magic_prompt, routes, runtime, service  # noqa: E402


def _create_synthetic_weights(model_dir: Path) -> None:
    (model_dir / "diffusion_models").mkdir(parents=True, exist_ok=True)
    (model_dir / "text_encoders").mkdir(parents=True, exist_ok=True)
    (model_dir / "vae").mkdir(parents=True, exist_ok=True)
    (model_dir / "tokenizer").mkdir(parents=True, exist_ok=True)
    (model_dir / "diffusion_models" / "ideogram_4.6_bf16.safetensors").write_bytes(b"dit")
    (model_dir / "text_encoders" / "qwen3vl_8b_int8_convrot.safetensors").write_bytes(b"te")
    (model_dir / "vae" / "flux2-vae.safetensors").write_bytes(b"vae")
    (model_dir / "tokenizer" / "tokenizer.json").write_text("{}", encoding="utf-8")


def _sample_png_bytes(color: tuple[int, int, int] = (20, 40, 80), size: tuple[int, int] = (32, 24)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


class Ideogram46ContractsTests(unittest.TestCase):
    def test_normalize_job_and_dimensions(self) -> None:
        dims_45 = contracts.dimensions_for_ratio("4:5")
        self.assertEqual(dims_45, (912, 1136))
        self.assertEqual(dims_45[0] % 16, 0)
        self.assertEqual(dims_45[1] % 16, 0)

        spec_t2i = contracts.normalize_job({"prompt": "  hello poster  ", "aspect_ratio": "1:1"})
        self.assertEqual(spec_t2i["mode"], "text")
        self.assertEqual((spec_t2i["width"], spec_t2i["height"]), (1024, 1024))
        self.assertEqual(spec_t2i["steps"], 12)
        self.assertEqual(spec_t2i["magic_prompt_mode"], "api")
        self.assertFalse(spec_t2i["snapback"])

        spec_edit = contracts.normalize_job(
            {
                "prompt": "change jacket color",
                "width": 1020,
                "height": 770,
                "steps": 14,
                "seed": "1234",
                "magic_prompt_mode": "off",
                "reference_upload_tokens": ["a" * 32],
                "telegram_enabled": True,
            }
        )
        self.assertEqual(spec_edit["mode"], "edit")
        self.assertEqual((spec_edit["width"], spec_edit["height"]), (1024, 768))
        self.assertTrue(spec_edit["snapback"])
        self.assertEqual(spec_edit["seed"], 1234)
        self.assertEqual(spec_edit["magic_prompt_mode"], "off")
        self.assertTrue(spec_edit["telegram_enabled"])

        for bad in (
            {"prompt": "   "},
            {"prompt": "x", "steps": 2},
            {"prompt": "x", "steps": 31},
            {"prompt": "x", "image_count": 5},
            {"prompt": "x", "magic_prompt_mode": "mlx-q4"},
            {"prompt": "x", "reference_upload_tokens": ["not-hex!"]},
            {"prompt": "x", "reference_upload_tokens": ["a" * 16] * 5},
        ):
            with self.assertRaises(ValueError):
                contracts.normalize_job(bad)


class Ideogram46MagicPromptTests(unittest.TestCase):
    def test_t2i_two_step_normalizes_and_retries_malformed_json(self) -> None:
        calls: list[tuple[str, str, list | None]] = []

        def fake_llm(prompt: str, system: str, *, images=None, error_label: str = ""):
            calls.append((prompt, error_label, images))
            if "Brief" in error_label and len(calls) == 1:
                return {"text": "not json yet", "provider": "codex", "model": "gpt-5.4"}
            if "Brief" in error_label:
                return {
                    "text": '```json\n{"aspect_ratio":"16:9","prompt":"medium: photograph\\nscene: cafe"}\n```',
                    "provider": "codex",
                    "model": "gpt-5.4",
                }
            return {
                "text": (
                    'Here is JSON:\n{"aspect_ratio":"16:9","high_level_description":"Cafe",'
                    '"compositional_deconstruction":{"background":"rain window","elements":'
                    '[{"desc":"a sign","bbox":[0,0,1,1],"type":"text","text":"OPEN"}]}}'
                ),
                "provider": "chatgpt_pool",
                "model": "gpt-5",
                "fallback": "chatgpt_pool_chat",
                "warnings": ["switched to pool"],
            }

        mp = magic_prompt.CanvasMagicPrompt(fake_llm)
        result = mp.expand("coffee shop", aspect_ratio="16:9")
        self.assertEqual(len(calls), 3)
        self.assertEqual(result["mode"], "t2i_api")
        self.assertEqual(result["brief"], "medium: photograph\nscene: cafe")
        self.assertEqual(result["fallback"], "chatgpt_pool_chat")
        self.assertEqual(result["warnings"], ["switched to pool"])
        self.assertEqual(result["schema_issues"], [])

        parsed = json.loads(result["caption"])
        self.assertNotIn("aspect_ratio", parsed)
        el = parsed["compositional_deconstruction"]["elements"][0]
        self.assertNotIn("bbox", el)
        self.assertEqual(list(el.keys()), ["type", "text", "desc"])

    def test_i2i_multimodal_wraps_top_level_and_preserves_aspect_ratios(self) -> None:
        captured: dict[str, object] = {}

        def fake_llm(prompt: str, system: str, *, images=None, error_label: str = ""):
            captured["prompt"] = prompt
            captured["images"] = images
            return {
                "text": json.dumps(
                    {
                        "high_level_instruction": "Change coat to wool coat",
                        "content_change_instructions": [{"desc": "green wool coat", "type": "clothes"}],
                        "content_that_stay_the_same": [{"type": "face", "desc": "preserve portrait"}],
                        "style_change_instructions": [],
                        "style_that_stay_the_same": [],
                    }
                ),
                "provider": "google_pool",
                "model": "gemini-2.5-flash",
            }

        with tempfile.TemporaryDirectory() as tmp:
            ref_path = Path(tmp) / "ref1.png"
            ref_path.write_bytes(_sample_png_bytes(size=(1600, 1200)))
            mp = magic_prompt.CanvasMagicPrompt(fake_llm)
            result = mp.expand("make coat green", reference_paths=[ref_path])

        self.assertIn("image 1: 4:3", str(captured["prompt"]))
        self.assertIn("USER PROMPT:\nmake coat green", str(captured["prompt"]))
        self.assertEqual(len(captured["images"]), 1)
        self.assertTrue(str(captured["images"][0]).startswith("data:image/jpeg;base64,"))
        self.assertEqual(result["mode"], "i2i_api")
        self.assertEqual(result["schema_issues"], [])
        ic = json.loads(result["caption"])["instruction_caption"]
        self.assertEqual(ic["high_level_instruction"], "Change coat to wool coat")
        self.assertEqual(list(ic["content_change_instructions"][0].keys()), ["type", "desc"])


class Ideogram46EnvironmentRuntimeServiceTests(unittest.TestCase):
    def test_environment_bind_and_sanitized_status(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            comp = tmp_path / "app" / "components" / "ideogram46"
            weights = tmp_path / "secret_parent_user" / "MyIdeogramWeights"
            comp.mkdir(parents=True)
            weights.mkdir(parents=True)

            st_missing = environment.status(
                comp,
                env_probe={"ready": True, "python_label": "Python 3.14.7", "packages": {"mlx": "0.32.2"}, "cv2_ready": True, "reasons": []},
            )
            self.assertFalse(st_missing["ready"])
            self.assertEqual(st_missing["model_dir_label"], "未配置")

            with self.assertRaises(ValueError):
                environment.bind_models(comp, str(weights))

            _create_synthetic_weights(weights)
            bound = environment.bind_models(comp, str(weights))
            self.assertTrue(bound["ok"])
            self.assertEqual(bound["model_dir_label"], "…/MyIdeogramWeights")

            st_ok = environment.status(
                comp,
                env_probe={"ready": True, "python_label": "Python 3.14.7", "packages": {"mlx": "0.32.2"}, "cv2_ready": True, "reasons": []},
            )
            self.assertEqual(st_ok["ready"], environment.supported_platform())
            self.assertTrue(st_ok["models_ready"])
            self.assertNotIn("secret_parent_user", json.dumps(st_ok, ensure_ascii=False))

    def test_magic_prompt_executes_before_local_gpu_lock(self) -> None:
        events: list[str] = []

        class OrderMagicPrompt:
            def expand(self, prompt, *, aspect_ratio="1:1", reference_paths=None, cancelled=None):
                events.append("magic_prompt_expand")
                return {
                    "caption": '{"compositional_deconstruction":{"background":"sky","elements":[]}}',
                    "brief": "brief",
                    "mode": "t2i_api",
                    "provider": "codex",
                    "model": "gpt-5.4",
                    "elapsed_seconds": 0.12,
                }

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            app_data = tmp_path / "app"
            proj = tmp_path / "proj"
            comp = app_data / "components" / "ideogram46"
            job_dir = comp / "jobs" / "j1"
            comp.mkdir(parents=True)
            job_dir.mkdir(parents=True)
            proj.mkdir(parents=True)

            rt = runtime.Ideogram46Runtime(
                comp,
                app_data_dir=app_data,
                project_root=proj,
                magic_prompt=OrderMagicPrompt(),  # type: ignore[arg-type]
            )

            class FakeCancel:
                def is_set(self):
                    return False

                def wait(self, _t):
                    return False

            def fake_super_execute(self_rt, spec, directory, cancelled, progress):
                events.append("gpu_lock_execute:" + spec["effective_prompt"][:10])
                out_png = directory / "output_1.png"
                out_png.write_bytes(_sample_png_bytes())
                return {"paths": [out_png], "seed": 1, "seeds": [1], "generation_timing": {"local_inference": True, "total_seconds": 0.5}}

            with mock.patch.object(runtime.JsonLineRuntime, "execute", fake_super_execute):
                res = rt.execute(
                    {"prompt": "hello", "aspect_ratio": "1:1", "magic_prompt_mode": "api"},
                    job_dir,
                    FakeCancel(),
                    lambda *_a: None,
                )

            self.assertEqual(events[0], "magic_prompt_expand")
            self.assertTrue(events[1].startswith("gpu_lock_execute:"))
            self.assertTrue((job_dir / "magic_prompt.json").is_file())
            self.assertEqual(res["generation_timing"]["magic_prompt_seconds"], 0.12)

    def test_routes_service_archive_sidecar_and_telegram_delivery(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            app_data = tmp_path / "app"
            proj = tmp_path / "proj"
            data_root = app_data / "data" / "ideogram46"
            comp = app_data / "components" / "ideogram46"
            archive_dir = app_data / "archive" / "2026-12-11"
            weights = comp / "models"
            _create_synthetic_weights(weights)
            app_data.mkdir(parents=True, exist_ok=True)
            proj.mkdir(parents=True, exist_ok=True)

            tasks: dict[str, dict] = {}
            sent_docs: list[tuple[str, str]] = []
            task_done = threading.Event()

            def create_task(task_id, prompt, params, *, status="queued", task_type=""):
                tasks[task_id] = {"task_id": task_id, "prompt": prompt, "params": params, "status": status, "type": task_type}

            def get_task(task_id):
                return dict(tasks[task_id]) if task_id in tasks else None

            def get_all_tasks(limit=5000):
                return list(tasks.values())[:limit]

            def update_task(task_id, status, **fields):
                tasks[task_id]["status"] = status
                tasks[task_id].update(fields)
                if status in ("succeeded", "failed", "telegram_failed"):
                    task_done.set()

            def update_task_status(task_id, status, progress_text, **fields):
                tasks[task_id]["status"] = status
                tasks[task_id]["progress_text"] = progress_text
                tasks[task_id].update(fields)

            def update_task_fields(task_id, **fields):
                if "params" in fields and isinstance(fields["params"], str):
                    fields["params"] = json.loads(fields["params"])
                tasks[task_id].update(fields)

            class StubRuntime:
                warm = True

                def status(self, *, refresh=False):
                    return {"ok": True, "ready": True, "environment_ready": True, "models_ready": True, "warm": True, "reasons": []}

                def invalidate_cache(self):
                    pass

                def close_idle(self):
                    pass

                def close(self):
                    pass

                def execute(self, spec, directory, cancelled, progress):
                    out = Path(directory) / "output_1.png"
                    out.write_bytes(_sample_png_bytes())
                    return {
                        "paths": [out],
                        "seed": spec["seed"],
                        "seeds": [spec["seed"]],
                        "magic_prompt": {"mode": "t2i_api", "caption": '{"compositional_deconstruction":{"background":"cafe","elements":[]}}', "brief": "brief line", "provider": "codex", "model": "gpt-5.4", "elapsed_seconds": 0.4},
                        "generation_timing": {"schema_version": 1, "local_inference": True, "total_seconds": 1.2},
                    }

            rt = StubRuntime()
            svc = service.Service(
                data_root,
                comp,
                rt,
                create_task=create_task,
                get_task=get_task,
                get_all_tasks=get_all_tasks,
                update_task=update_task,
                update_task_status=update_task_status,
                update_task_fields=update_task_fields,
                daily_output_dir=lambda: archive_dir,
                write_prompt_sidecar=lambda *a, **k: None,
                send_document=lambda p, caption="": sent_docs.append((Path(p).name, caption)),
            )
            try:
                router = routes.create_router(svc, attach_lineage=lambda p, d: p.setdefault("lineage", {"node": "n1"}))
                png = _sample_png_bytes()

                class FakeHandler:
                    def __init__(self, body: bytes = b"", query: str = "", *, authed: bool = True) -> None:
                        self.headers = {"Content-Length": str(len(body))}
                        self.rfile = io.BytesIO(body)
                        self.path = query
                        self.code = 0
                        self.resp = None
                        self._raw = body
                        self._authed = authed

                    def require_auth(self):
                        return self._authed

                    def read_json_body(self, max_bytes=0):
                        return json.loads(self._raw.decode("utf-8"))

                    def send_json(self, payload, status=200):
                        self.resp = payload
                        self.code = status

                unauthed = FakeHandler(b"", "/api/ideogram46/status", authed=False)
                self.assertTrue(router.dispatch(unauthed, "GET", "/api/ideogram46/status"))
                self.assertIsNone(unauthed.resp)

                h_up = FakeHandler(png, "/api/ideogram46/upload?name=ref.png")
                self.assertTrue(router.dispatch(h_up, "POST", "/api/ideogram46/upload"))
                self.assertEqual(h_up.code, 200)
                token = h_up.resp["upload_token"]

                gen_body = json.dumps({
                    "prompt": "wool coat edit",
                    "width": 1024,
                    "height": 1024,
                    "steps": 12,
                    "magic_prompt_mode": "api",
                    "snapback": True,
                    "telegram_enabled": True,
                    "reference_upload_tokens": [token],
                }).encode("utf-8")
                h_gen = FakeHandler(gen_body, "/api/ideogram46/generate")
                self.assertTrue(router.dispatch(h_gen, "POST", "/api/ideogram46/generate"))
                self.assertEqual(h_gen.code, 202)
                tid = h_gen.resp["task_id"]
                self.assertTrue(tid.startswith("ideogram46_"))
                self.assertTrue(task_done.wait(timeout=10))

                final_task = tasks[tid]
                self.assertEqual(final_task["status"], "succeeded")
                self.assertEqual(len(sent_docs), 1)
                self.assertTrue(sent_docs[0][0].startswith("ideogram46_"))
                sidecar_json = archive_dir / f"{tid}_1.ideogram46.json"
                sidecar_txt = archive_dir / f"{tid}_1.txt"
                self.assertTrue(sidecar_json.is_file())
                self.assertTrue(sidecar_txt.is_file())
                self.assertEqual(sidecar_txt.read_text(encoding="utf-8").strip(), "wool coat edit")
                meta = json.loads(sidecar_json.read_text(encoding="utf-8"))
                self.assertEqual(meta["parameters"]["magic_prompt_provider"], "codex")
                self.assertEqual(meta["parameters"]["lineage"]["node"], "n1")
            finally:
                svc.close()

    def test_host_extension_registration_and_isolation(self) -> None:
        coordinator = IdleWorkerCoordinator({})
        reg = LocalExtensionRegistry()
        with tempfile.TemporaryDirectory() as tmp:
            app_data = Path(tmp)
            loaded = reg.load_all(
                ROOT,
                app_data_dir=app_data,
                release_local_image_memory=coordinator.release_all,
                register_local_image_memory=coordinator.register,
                release_other_local_image_memory=coordinator.release_other,
                create_task=lambda *a, **k: None,
                get_task=lambda *a, **k: None,
                get_all_tasks=lambda *a, **k: [],
                update_task=lambda *a, **k: None,
                update_task_status=lambda *a, **k: None,
                update_task_fields=lambda *a, **k: None,
                daily_output_dir=lambda: app_data / "archive",
                write_prompt_sidecar=lambda *a, **k: None,
                send_document=lambda *a, **k: None,
                call_prompt_model=lambda *a, **k: {"text": "{}"},
                attach_lineage_params=lambda *a, **k: None,
            )
            self.assertIn("ideogram46", loaded)
            self.assertIn("ideogram46", coordinator._workers)
            self.assertEqual(reg.infer_archive_provider("ideogram46_abc_1.png"), "ideogram46")
            self.assertEqual(reg.asset_provider_label("ideogram46"), "Ideogram 4.6")
            self.assertIsNotNone(reg.resolve_frontend_asset("/ext/ideogram46/scripts/ext-ideogram46.js"))
            task_meta = reg.task_meta_for("ideogram46-image")
            self.assertIsNotNone(task_meta)
            self.assertEqual(task_meta["task_domain"], "ideogram46")
            self.assertEqual(task_meta["provider_route"], "ideogram46-mlx-bf16")

            # Verify zero extension-specific coupling leaked into core files
            for rel in ("backend/local_extensions.py", "backend/runtime_resources.py", "backend/services/runtime_tasks.py"):
                self.assertNotIn("ideogram46", (ROOT / rel).read_text(encoding="utf-8").lower())


if __name__ == "__main__":
    unittest.main()

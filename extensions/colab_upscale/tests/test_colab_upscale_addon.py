"""Regression tests for the built-in `colab_upscale` extension and multi-model Colab runtime."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from backend.colab_runtime import h3_image_comfy_addon as addon
from backend.local_extensions import DISABLE_ENV, LocalExtensionRegistry
from backend.provider_easycolab_h3 import MODEL_CATALOG, static_catalog_models, static_upscale_models
from backend.services.easycolab_h3_generation import EasyColabH3Service


PROJECT_ROOT = Path(__file__).resolve().parents[3]


class _FakeReq:
    def __init__(self, model_id: str, **kwargs) -> None:
        self.model_id = model_id
        for key, val in kwargs.items():
            setattr(self, key, val)


def _make_addon_app_globals() -> tuple[dict, list[dict], list[tuple], list[dict]]:
    pack_models = [
        {"id": "minimax_h3_10eros_max", "models": []},
        {"id": "minimax_h3_image", "models": []},
        {
            "id": "recavsr_upscaler",
            "label": "ReCaVSR",
            "models": [{"filename": "ae.safetensors", "repo_id": "black-forest-labs/FLUX.1-schnell"}],
            "custom_nodes": [],
        },
    ]
    model_catalog = {
        "minimax_h3_10eros_max": {
            "id": "minimax_h3_10eros_max",
            "comfy_pack_id": "minimax_h3_10eros_max",
            "pipeline_arch": "comfy_h3",
            "files": [],
        },
        "recavsr_upscaler": {
            "id": "recavsr_upscaler",
            "comfy_pack_id": "recavsr_upscaler",
            "pipeline_arch": "comfy_recavsr_upscaler",
            "files": [("vae/ae.safetensors", "VAE")],
        },
    }
    evict_calls: list[tuple[str, float, list[str]]] = []
    release_calls: list[dict] = []
    loaded_runtimes: dict[str, dict] = {}

    def orig_ensure_vram(target_id: str, required_free_gb: float) -> list[str]:
        visible = list(loaded_runtimes.keys())
        evict_calls.append((target_id, float(required_free_gb), visible))
        evicted: list[str] = []
        for mid in list(loaded_runtimes.keys()):
            if mid != target_id:
                loaded_runtimes.pop(mid, None)
                evicted.append(mid)
        return evicted

    def orig_release_pipe(pipe_obj):
        release_calls.append({"pipe": pipe_obj})
        return None

    app_globals = {
        "COMFY_PRESET_WORKFLOW_PACKS": pack_models,
        "MODEL_CATALOG": model_catalog,
        "BUILTIN_MODEL_IDS": {"minimax_h3_10eros_max", "recavsr_upscaler"},
        "LOADED_RUNTIMES": loaded_runtimes,
        "COMFYUI_STATE": {"local_port": 28188},
        "_ensure_vram_for_new_model_locked": orig_ensure_vram,
        "_release_pipeline_object": orig_release_pipe,
        "_build_moss_image_api_prompt_for_request": lambda req, seed, refs=None, save_prefix="img": {"orig_moss": True},
        "_build_recavsr_api_prompt_for_request": lambda req, seed, ref_vid, save_prefix="vid": {"orig_recavsr": True},
        "_build_comfy_h3_api_prompt_for_request": lambda req, seed, refs=None, **kw: {"orig_h3": True},
    }
    addon.install_comfy_h3_image_addon(app_globals)
    return app_globals, pack_models, evict_calls, release_calls


class ColabUpscaleAddonTests(unittest.TestCase):
    def test_tracked_extension_discovery_assets_and_security(self) -> None:
        reg = LocalExtensionRegistry()
        with tempfile.TemporaryDirectory() as tmp:
            loaded = reg.load_all(
                PROJECT_ROOT,
                app_data_dir=Path(tmp),
                environ={DISABLE_ENV: "1"},
            )

        self.assertIn("colab_upscale", loaded)
        css_url = "/ext/colab_upscale/styles/desktop-colab-upscale.css"
        graphite_url = "/ext/colab_upscale/styles/desktop-colab-upscale-graphite.css"
        js_urls = [
            "/ext/colab_upscale/scripts/desktop-colab-upscale-model.js",
            "/ext/colab_upscale/scripts/desktop-canvas-colab-upscale.js",
            "/ext/colab_upscale/scripts/ext-colab-upscale.js",
        ]
        for url in [css_url, graphite_url, *js_urls]:
            resolved = reg.resolve_frontend_asset(url)
            self.assertIsNotNone(resolved, url)
            self.assertTrue(resolved.is_file(), resolved)

        self.assertIsNone(reg.resolve_frontend_asset("/ext/colab_upscale/../plugin.py"))
        self.assertIsNone(reg.resolve_frontend_asset("/ext/colab_upscale/scripts/..\\plugin.py"))

    def test_addon_registers_upscalers_with_nongated_vae(self) -> None:
        app_globals, packs, _, _ = _make_addon_app_globals()
        catalog = app_globals["MODEL_CATALOG"]
        builtin_ids = app_globals["BUILTIN_MODEL_IDS"]

        for mid in (addon.KANDINSKY_IMAGE_SR_MODEL_ID, addon.KANDINSKY_VIDEO_SR_MODEL_ID, addon.RECAVSR_MODEL_ID):
            self.assertIn(mid, catalog)
            self.assertIn(mid, builtin_ids)

        upscaler_packs = [p for p in packs if p.get("id") in (addon.KANDINSKY_IMAGE_SR_MODEL_ID, addon.KANDINSKY_VIDEO_SR_MODEL_ID)]
        serialized = json.dumps(upscaler_packs, ensure_ascii=False)
        self.assertNotIn("black-forest-labs", serialized)
        self.assertIn(addon.FLUX1_VAE_REPO_ID, serialized)
        self.assertIn(addon.FLUX1_VAE_REPO_PATH, serialized)

    def test_vram_coresidency_keeps_comfy_models_and_skips_shared_release(self) -> None:
        app_globals, _, evict_calls, release_calls = _make_addon_app_globals()
        loaded = app_globals["LOADED_RUNTIMES"]
        h3_pipe = {"backend": "comfy_h3", "model": "h3"}
        sr_pipe = {"backend": "comfy_h3", "model": "imgsr"}
        loaded["minimax_h3_10eros_max"] = {"pipeline": h3_pipe}
        loaded["torch_other"] = {"pipeline": {"backend": "torch"}}

        evicted = app_globals["_ensure_vram_for_new_model_locked"]("kandinsky_image_sr", 28.0)
        self.assertEqual(evicted, ["torch_other"])
        self.assertIn("minimax_h3_10eros_max", loaded)
        self.assertEqual(evict_calls[-1][0], "kandinsky_image_sr")
        self.assertEqual(evict_calls[-1][1], addon._UPSCALER_MIN_FREE_VRAM_GB["kandinsky_image_sr"])
        self.assertEqual(evict_calls[-1][2], ["torch_other"])

        app_globals["_ensure_vram_for_new_model_locked"]("kandinsky_video_sr", 32.0)
        self.assertEqual(evict_calls[-1][1], addon._UPSCALER_MIN_FREE_VRAM_GB["kandinsky_video_sr"])
        app_globals["_ensure_vram_for_new_model_locked"]("recavsr_upscaler", 32.0)
        self.assertEqual(evict_calls[-1][1], addon._UPSCALER_MIN_FREE_VRAM_GB["recavsr_upscaler"])

        # Releasing one Comfy pipeline while another Comfy model stays resident skips global VRAM purge.
        loaded["kandinsky_image_sr"] = {"pipeline": sr_pipe}
        app_globals["_release_pipeline_object"](h3_pipe)
        self.assertEqual(release_calls, [])

        # Releasing the final remaining Comfy pipeline delegates to the original releaser.
        loaded.pop("minimax_h3_10eros_max")
        loaded.pop("kandinsky_image_sr")
        app_globals["_release_pipeline_object"](sr_pipe)
        self.assertEqual(len(release_calls), 1)
        self.assertIs(release_calls[0]["pipe"], sr_pipe)

    def test_parse_combo_resolution_and_kandinsky_sr_graph_builders(self) -> None:
        req_img = _FakeReq(
            addon.KANDINSKY_IMAGE_SR_MODEL_ID,
            soundscape_prompt=addon.UPSCALE_OPTS_PREFIX
            + json.dumps({
                "scale": "4x",
                "precision": "int8",
                "creativity": 99,
                "tile_batch_size": 0,
                "kernels": "exact",
            }),
        )
        opts_img = addon.parse_upscale_options(req_img)
        self.assertEqual(opts_img["scale"], "4x")
        self.assertEqual(opts_img["precision"], "int8")
        self.assertEqual(opts_img["creativity"], 8)
        self.assertEqual(opts_img["tile_batch_size"], 1)
        self.assertEqual(opts_img["kernels"], "exact")

        resolved = addon._resolve_comfy_combo_choice(
            {"model": [[f"kandinsky-sr/{addon.KANDINSKY_IMAGE_SR_INT8}", addon.KANDINSKY_IMAGE_SR_BF16]]},
            "model",
            addon.KANDINSKY_IMAGE_SR_INT8,
        )
        self.assertEqual(resolved, f"kandinsky-sr/{addon.KANDINSKY_IMAGE_SR_INT8}")

        g_img = addon.build_kandinsky_image_sr_prompt(
            input_image_filename="pic.png",
            model_name=resolved,
            vae_name=addon.FLUX1_VAE_FILENAME,
            scale=opts_img["scale"],
            creativity=opts_img["creativity"],
            tile_batch_size=opts_img["tile_batch_size"],
            kernels=opts_img["kernels"],
        )
        self.assertEqual(g_img["1"]["class_type"], "LoadImage")
        self.assertEqual(g_img["2"]["class_type"], "KandinskyImageSRLoader")
        self.assertEqual(g_img["2"]["inputs"]["model"], resolved)
        self.assertEqual(g_img["3"]["class_type"], "VAELoader")
        self.assertEqual(g_img["4"]["class_type"], "KandinskyImageSRUpscale")
        self.assertEqual(g_img["4"]["inputs"]["scale"], "4x")
        self.assertEqual(g_img["5"]["class_type"], "SaveImage")

        g_vid = addon.build_kandinsky_video_sr_prompt(
            input_video_filename="clip.mp4",
            dit_name=f"kandinsky-sr/{addon.KANDINSKY_VSR_INT8}",
            scale="2.25x",
            seed=77,
            overlap=0.9,
            encoder="hevc nvenc",
            fps=99,
            kernels="exact",
            window_frames=12,
            stitch="latent",
        )
        self.assertEqual(g_vid["1"]["class_type"], "LoadVideo")
        self.assertEqual(g_vid["2"]["class_type"], "KandinskyVideoSRLoader")
        self.assertEqual(g_vid["2"]["inputs"]["dit"], f"kandinsky-sr/{addon.KANDINSKY_VSR_INT8}")
        self.assertEqual(g_vid["3"]["class_type"], "KandinskyVideoSRUpscale")
        self.assertEqual(g_vid["3"]["inputs"]["scale"], "2.25x")
        self.assertEqual(g_vid["3"]["inputs"]["overlap"], 0.5)
        self.assertEqual(g_vid["3"]["inputs"]["fps"], 60)
        self.assertEqual(g_vid["3"]["inputs"]["window_frames"], 41)
        self.assertEqual(g_vid["3"]["inputs"]["stitch"], "latent")
        self.assertEqual(g_vid["4"]["class_type"], "SaveVideo")

    def test_provider_and_service_upscale_catalog_and_prepare(self) -> None:
        gen_models = static_catalog_models()
        gen_ids = {item["id"] for kind_list in gen_models.values() for item in kind_list}
        for mid in ("kandinsky_image_sr", "kandinsky_video_sr", "recavsr_upscaler"):
            self.assertIn(mid, MODEL_CATALOG)
            self.assertNotIn(mid, gen_ids)

        up_models = static_upscale_models()
        self.assertEqual([item["id"] for item in up_models["image"]], ["kandinsky_image_sr"])
        self.assertEqual(
            [item["id"] for item in up_models["video"]],
            ["kandinsky_video_sr", "recavsr_upscaler"],
        )

        with tempfile.TemporaryDirectory() as tmp:
            created: dict[str, dict] = {}
            service = EasyColabH3Service(
                get_config=lambda: {"base_url": "", "password": "", "auto_load_model": True},
                create_task=lambda tid, prompt, params: created.update({tid: {"task_id": tid, "prompt": prompt, "params": params}}),
                get_task=lambda tid: created.get(tid),
                get_all_tasks=lambda limit=5000: list(created.values()),
                update_task=lambda tid, status, error=None, **kw: None,
                update_task_status=lambda *a, **kw: None,
                update_task_fields=lambda *a, **kw: None,
                daily_output_dir=lambda: Path(tmp),
                send_document=lambda *a, **kw: None,
            )

            cat = service.catalog()
            self.assertEqual(
                [item["id"] for item in cat["upscale_models"]["image"]],
                ["kandinsky_image_sr"],
            )
            self.assertEqual(
                [item["id"] for item in cat["upscale_models"]["video"]],
                ["kandinsky_video_sr", "recavsr_upscaler"],
            )

            img_tok_a = service.upload(b"png-bytes-a", "a.png", "image/png")["upload_token"]
            img_tok_b = service.upload(b"png-bytes-b", "b.png", "image/png")["upload_token"]
            vid_tok = service.upload(b"mp4-bytes", "clip.mp4", "video/mp4")["upload_token"]

            with self.assertRaisesRegex(ValueError, "1 张输入图片"):
                service._prepare({"model_id": "kandinsky_image_sr", "prompt": "", "image_upload_tokens": []})
            with self.assertRaisesRegex(ValueError, "仅支持 1 张"):
                service._prepare({"model_id": "kandinsky_image_sr", "prompt": "", "image_upload_tokens": [img_tok_a, img_tok_b]})
            with self.assertRaisesRegex(ValueError, "1 段输入视频"):
                service._prepare({"model_id": "kandinsky_video_sr", "prompt": "", "video_upload_tokens": []})

            img_tok = service.upload(b"png-bytes-ok", "source.png", "image/png")["upload_token"]
            kind, prompt, spec, payload, pub = service._prepare({
                "kind": "image",
                "model_id": "kandinsky_image_sr",
                "task_mode": "i2i_edit",
                "prompt": "",
                "parameters": {"scale": "4x", "precision": "int8", "creativity": 6, "tile_batch_size": 2},
                "image_upload_tokens": [img_tok],
            })
            self.assertEqual(kind, "image")
            self.assertIn("Kandinsky ImageSR 2.0", prompt)
            self.assertEqual(pub["operation_kind"], "upscale")
            self.assertEqual(pub["upscale_scale"], "4x")
            self.assertTrue(payload["soundscape_prompt"].startswith(addon.UPSCALE_OPTS_PREFIX))
            self.assertEqual(payload["recavsr_scale"], 4.0)
            self.assertEqual(payload["recavsr_transformer"], "transformer_int8_convrot.safetensors")

            vid_kind, _, _, vid_payload, vid_pub = service._prepare({
                "kind": "video",
                "model_id": "recavsr_upscaler",
                "task_mode": "video_upscale",
                "prompt": "",
                "parameters": {"scale": "1.5x", "precision": "bf16", "color_fix": "adain"},
                "video_upload_tokens": [vid_tok],
            })
            self.assertEqual(vid_kind, "video")
            self.assertEqual(vid_pub["operation_kind"], "upscale")
            self.assertEqual(vid_payload["recavsr_scale"], 1.5)
            self.assertEqual(vid_payload["recavsr_color_fix"], "adain")

    def test_history_filter_strips_non_outputs_and_vram_free_triggers_when_tight(self) -> None:
        import sys

        raw_hist = {
            "pid-1": {
                "status": {"completed": True, "status_str": "success"},
                "outputs": {
                    "1": {
                        "images": [{"filename": "easycolab_input_guide.mp4", "subfolder": "", "type": "input"}],
                        "animated": [True],
                    },
                    "3": {
                        "images": [{"filename": "preview.png", "subfolder": "", "type": "temp"}],
                    },
                    "4": {
                        "images": [
                            {"filename": "comfy_recavsr_upscaler_out.mp4", "subfolder": "video", "type": "output"}
                        ],
                        "animated": [True],
                    },
                },
            }
        }
        calls: list[tuple[str, Any]] = []

        def fake_json_req(url: str, payload=None, timeout=10.0):
            calls.append((url, payload))
            if "/history/" in url:
                return raw_hist
            return {"ok": True}

        app_globals = {
            "MODEL_CATALOG": {},
            "COMFY_PRESET_WORKFLOW_PACKS": [],
            "_comfy_api_json_request": fake_json_req,
        }
        self.assertTrue(addon.install_comfy_h3_image_addon(app_globals))

        filtered = app_globals["_comfy_api_json_request"]("http://127.0.0.1:28188/history/pid-1", timeout=10.0)
        outs = filtered["pid-1"]["outputs"]
        self.assertEqual(outs["1"]["images"], [])
        self.assertEqual(outs["3"]["images"], [])
        self.assertEqual(
            outs["4"]["images"],
            [{"filename": "comfy_recavsr_upscaler_out.mp4", "subfolder": "video", "type": "output"}],
        )
        # Non-history payloads pass through unchanged.
        self.assertEqual(app_globals["_comfy_api_json_request"]("http://127.0.0.1:28188/queue"), {"ok": True})

        free_gb_box = [24.0]
        fake_torch = type(
            "_FakeTorch",
            (),
            {
                "cuda": type(
                    "_Cuda",
                    (),
                    {
                        "is_available": staticmethod(lambda: True),
                        "mem_get_info": staticmethod(lambda _dev="cuda": (int(free_gb_box[0] * (1024 ** 3)), 96 * (1024 ** 3))),
                    },
                )()
            },
        )()

        with mock.patch.dict(sys.modules, {"torch": fake_torch}):
            calls.clear()
            self.assertTrue(addon._free_comfy_vram_if_tight("http://127.0.0.1:28188", 40.0, app_globals["_comfy_api_json_request"]))
            self.assertEqual(
                calls,
                [("http://127.0.0.1:28188/free", {"unload_models": True, "free_memory": True})],
            )
            free_gb_box[0] = 55.0
            calls.clear()
            self.assertFalse(addon._free_comfy_vram_if_tight("http://127.0.0.1:28188", 40.0, app_globals["_comfy_api_json_request"]))
            self.assertEqual(calls, [])

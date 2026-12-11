"""Built-in extension registering Ideogram 4.6-dev pure-MLX BF16 + Canvas LLM Magic Prompt."""
from __future__ import annotations

import atexit
from pathlib import Path
import sys


def register(host) -> None:
    ext_dir = Path(__file__).resolve().parent
    ext_backend = ext_dir / "backend"
    if str(ext_backend) not in sys.path:
        sys.path.insert(0, str(ext_backend))

    from ideogram46_ext import environment
    from ideogram46_ext.contracts import TASK_TYPE
    from ideogram46_ext.magic_prompt import CanvasMagicPrompt
    from ideogram46_ext.routes import create_router
    from ideogram46_ext.runtime import Ideogram46Runtime
    from ideogram46_ext.service import Service

    component_root = environment.resolve_root(host.app_data_dir, host.project_root)
    data_root = Path(host.app_data_dir).resolve() / "data" / "ideogram46"

    if callable(host.release_other_local_image_memory):
        before_load = lambda: host.release_other_local_image_memory("ideogram46")
    else:
        before_load = host.release_local_image_memory

    magic_prompt = CanvasMagicPrompt(host.call_prompt_model)
    runtime = Ideogram46Runtime(
        component_root,
        app_data_dir=host.app_data_dir,
        project_root=host.project_root,
        before_load=before_load,
        magic_prompt=magic_prompt,
    )
    if callable(host.register_local_image_memory):
        host.register_local_image_memory("ideogram46", runtime.close)

    service = Service(
        data_root,
        component_root,
        runtime,
        create_task=host.create_task,
        get_task=host.get_task,
        get_all_tasks=host.get_all_tasks,
        update_task=host.update_task,
        update_task_status=host.update_task_status,
        update_task_fields=host.update_task_fields,
        daily_output_dir=host.daily_output_dir,
        write_prompt_sidecar=host.write_prompt_sidecar,
        send_document=host.send_document,
        magic_prompt=magic_prompt,
    )
    atexit.register(service.close)

    host.register_startup_hook(service.recover)
    host.register_router(create_router(service, attach_lineage=host.attach_lineage_params))
    host.register_asset_provider("ideogram46", "Ideogram 4.6", filename_prefixes=("ideogram46_",))
    host.register_task_meta(
        TASK_TYPE,
        {
            "task_domain": "ideogram46",
            "provider_route": "ideogram46-mlx-bf16",
            "node_title": "Ideogram 4.6",
            "operation_label": "Ideogram 4.6 本地生成",
            "detail_title": "Ideogram 4.6 任务状态",
        },
    )
    host.register_frontend_assets(
        ext_dir / "frontend",
        styles=(
            "styles/desktop-ideogram46.css",
            "styles/desktop-ideogram46-graphite.css",
        ),
        scripts=(
            "scripts/desktop-ideogram46-model.js",
            "scripts/desktop-ideogram46-api.js",
            "scripts/desktop-canvas-ideogram46.js",
            "scripts/desktop-ideogram46-tools.js",
            "scripts/ext-ideogram46.js",
        ),
    )

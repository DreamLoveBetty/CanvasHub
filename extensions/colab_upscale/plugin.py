from __future__ import annotations

from pathlib import Path
from typing import Any


EXTENSION_ID = "colab_upscale"
FRONTEND_DIR = Path(__file__).resolve().parent / "frontend"

FRONTEND_STYLES = (
    "styles/desktop-colab-upscale.css",
    "styles/desktop-colab-upscale-graphite.css",
)

FRONTEND_SCRIPTS = (
    "scripts/desktop-colab-upscale-model.js",
    "scripts/desktop-canvas-colab-upscale.js",
    "scripts/ext-colab-upscale.js",
)


def register(host: Any) -> None:
    """Register frontend assets for the built-in Colab upscale node extension."""
    host.register_frontend_assets(
        FRONTEND_DIR,
        styles=FRONTEND_STYLES,
        scripts=FRONTEND_SCRIPTS,
    )

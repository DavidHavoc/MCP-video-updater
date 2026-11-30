"""Thin adapters that drive the upstream social-auto-upload browser uploaders.

Each adapter module exposes::

    async def run(settings, prepared, video_path, session_file, tracker, headless) -> AdapterOutcome

and imports upstream code lazily through ``upstream.import_upstream`` on first use.
"""

from __future__ import annotations

import importlib

from ..config import validate_platform

_MODULES = {"youtube": "youtube", "instagram": "instagram", "tiktok": "tiktok"}


def get_adapter(platform: str):
    platform = validate_platform(platform)
    module = importlib.import_module(f"{__name__}.{_MODULES[platform]}")
    return module.run

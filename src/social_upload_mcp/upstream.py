"""Bridge to the vendored dreammis/social-auto-upload checkout.

Upstream modules expect a top-level ``conf`` module and log to stdout through
loguru at import time. Stdout is the MCP JSON-RPC channel, so this module:

* injects a synthetic ``conf`` module whose BASE_DIR is our data home,
* links ``<home>/utils/stealth.min.js`` to the upstream file so that
  ``utils.base_social_media.set_init_script`` finds it,
* imports upstream code with stdout redirected to stderr, so the loguru
  console sink created by ``utils/log.py`` is bound to stderr.

Nothing here imports a third-party package at module import time.
"""

from __future__ import annotations

import contextlib
import importlib
import importlib.util
import os
import sys
import threading
import types
from collections.abc import Iterator
from pathlib import Path

from .config import Settings, ensure_home

SUBMODULE_FIX = "git submodule update --init --recursive"
XHS_SERVER = "http://127.0.0.1:11901"
_CONF_MARKER = "__social_upload_mcp__"

REQUIRED_UPSTREAM_FILES: tuple[str, ...] = (
    "uploader/youtube_uploader/main.py",
    "uploader/tk_uploader/main_chrome.py",
    "uploader/meta_uploader/insgraph_uploader/main.py",
    "utils/stealth.min.js",
)

_lock = threading.Lock()
_prepared_key: tuple[str, str] | None = None
_added_sys_path: str | None = None

# Reference-counted stdout redirect shared by every concurrent tool call.
_redirect_lock = threading.Lock()
_redirect_depth = 0
_saved_stdout = None


class UpstreamError(RuntimeError):
    """The upstream checkout cannot be used."""


class UpstreamMissingError(UpstreamError):
    """The upstream submodule is not checked out."""


def missing_upstream_files(upstream_dir: Path) -> list[str]:
    return [rel for rel in REQUIRED_UPSTREAM_FILES if not (upstream_dir / rel).is_file()]


def _link_stealth_script(settings: Settings) -> Path:
    target = settings.upstream_dir / "utils" / "stealth.min.js"
    utils_dir = settings.home / "utils"
    utils_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    link = utils_dir / "stealth.min.js"
    if link.is_symlink():
        if Path(os.readlink(link)) == target and link.exists():
            return link
        link.unlink()  # dangling or pointing at a different checkout
    elif link.exists():
        return link  # a real file placed there by the user; leave it alone
    link.symlink_to(target)
    return link


def _build_conf_module(settings: Settings) -> types.ModuleType:
    conf = types.ModuleType("conf")
    conf.__doc__ = "Synthetic upstream conf module injected by social_upload_mcp.upstream."
    conf.BASE_DIR = settings.home
    conf.XHS_SERVER = XHS_SERVER
    conf.LOCAL_CHROME_PATH = settings.chrome_path
    # Only upstream cookie checks and TikTok defaults read this; uploads pass headless explicitly.
    conf.LOCAL_CHROME_HEADLESS = True
    conf.DEBUG_MODE = False
    conf.YT_PROXY = settings.youtube_proxy
    conf.BROWSER_LAUNCH_ARGS = []
    setattr(conf, _CONF_MARKER, True)
    return conf


def prepare_upstream(settings: Settings) -> None:
    """Make the upstream checkout importable. Idempotent per process."""
    global _prepared_key, _added_sys_path

    upstream_dir = settings.upstream_dir
    missing = missing_upstream_files(upstream_dir)
    if missing:
        raise UpstreamMissingError(
            f"social-auto-upload checkout not found or incomplete at {upstream_dir} "
            f"(missing: {', '.join(missing)}). Run `{SUBMODULE_FIX}` in the repository root, "
            "or set SOCIAL_AUTO_UPLOAD_DIR to an existing checkout."
        )

    key = (str(settings.home), str(upstream_dir))
    with _lock:
        if _prepared_key == key:
            return
        if _prepared_key is not None:
            raise UpstreamError(
                "Upstream was already prepared for a different data home or checkout in this "
                "process; restart the process to switch."
            )

        existing = sys.modules.get("conf")
        if existing is not None and not getattr(existing, _CONF_MARKER, False):
            raise UpstreamError(
                f"A different 'conf' module is already imported ({getattr(existing, '__file__', existing)!r}); "
                "social-auto-upload needs its own conf module. Run this tool in a clean process."
            )

        ensure_home(settings)
        _link_stealth_script(settings)
        sys.modules["conf"] = _build_conf_module(settings)

        path_entry = str(upstream_dir)
        if path_entry not in sys.path:
            sys.path.insert(0, path_entry)
            _added_sys_path = path_entry
        _prepared_key = key


@contextlib.contextmanager
def stdout_to_stderr() -> Iterator[None]:
    """Send anything written to sys.stdout to stderr while the block runs.

    ``sys.stdout`` is process-global and tool calls overlap on one event loop,
    so the redirect is reference-counted: the first holder swaps stdout for
    stderr and only the last holder to leave restores it. Scopes may exit in
    any order without restoring stdout while another one is still active.
    """
    global _redirect_depth, _saved_stdout
    with _redirect_lock:
        if _redirect_depth == 0:
            _saved_stdout = sys.stdout
            sys.stdout = sys.stderr
        _redirect_depth += 1
    try:
        yield
    finally:
        with _redirect_lock:
            _redirect_depth -= 1
            if _redirect_depth == 0:
                sys.stdout = _saved_stdout
                _saved_stdout = None


def _ensure_no_stdout_sinks() -> int:
    """Move any loguru console sink bound to the real stdout onto stderr.

    Returns the number of handlers that were moved. Uses loguru internals
    defensively; failure to inspect is not fatal.
    """
    if "loguru" not in sys.modules and importlib.util.find_spec("loguru") is None:
        return 0
    try:
        from loguru import logger  # type: ignore[import-not-found]
    except Exception:
        return 0

    stdout_streams = {id(s) for s in (sys.__stdout__, sys.stdout) if s is not None and s is not sys.stderr}
    moved = 0
    try:
        handlers = dict(logger._core.handlers)  # type: ignore[attr-defined]
    except Exception:
        return 0
    for handler_id, handler in handlers.items():
        sink = getattr(handler, "_sink", None)
        stream = getattr(sink, "_stream", None)
        if stream is not None and id(stream) in stdout_streams:
            level = getattr(handler, "levelno", 0)
            try:
                logger.remove(handler_id)
                logger.add(sys.stderr, level=level)
                moved += 1
            except Exception:
                continue
    return moved


def import_upstream(module_name: str, settings: Settings) -> types.ModuleType:
    """Import an upstream module without letting it write to stdout."""
    prepare_upstream(settings)
    with stdout_to_stderr():
        module = importlib.import_module(module_name)
    _ensure_no_stdout_sinks()
    return module


def reset_upstream_state() -> None:
    """Undo prepare_upstream. Intended for tests only."""
    global _prepared_key, _added_sys_path
    with _lock:
        conf = sys.modules.get("conf")
        if conf is not None and getattr(conf, _CONF_MARKER, False):
            del sys.modules["conf"]
        if _added_sys_path is not None:
            with contextlib.suppress(ValueError):
                sys.path.remove(_added_sys_path)
        _added_sys_path = None
        _prepared_key = None

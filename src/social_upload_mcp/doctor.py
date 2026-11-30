"""Environment diagnostics. Pure standard library; never launches a browser."""

from __future__ import annotations

import importlib.util
import os
import platform as py_platform
import shutil
import stat
import sys
from pathlib import Path

from .config import Settings
from .sessions import list_accounts
from .upstream import REQUIRED_UPSTREAM_FILES, SUBMODULE_FIX

REQUIRED_PACKAGES: tuple[str, ...] = ("fastmcp", "patchright", "playwright", "loguru")
CODEX_TOOL_TIMEOUT_SEC = 1800
CLAUDE_MCP_TOOL_TIMEOUT_MS = 1_800_000


def _item(check: str, level: str, detail: str) -> dict:
    return {"check": check, "level": level, "detail": detail}


def _check_host() -> list[dict]:
    system, machine = py_platform.system(), py_platform.machine()
    if system != "Darwin":
        return [_item("host", "warning", f"{system} {machine}: this project targets macOS on Apple Silicon")]
    if machine == "arm64":
        return [_item("host", "ok", "macOS arm64 (Apple Silicon)")]
    return [_item(
        "host", "warning",
        f"macOS {machine}: on Apple Silicon this means an Intel/Rosetta Python; "
        "use a native arm64 Python such as /opt/homebrew/bin/python3.12",
    )]


def _check_python() -> list[dict]:
    version = sys.version_info
    text = f"{version.major}.{version.minor}.{version.micro} at {sys.executable}"
    if (3, 11) <= (version.major, version.minor) < (3, 13):
        return [_item("python", "ok", text)]
    return [_item("python", "error", f"{text}: requires Python >=3.11,<3.13 (run `uv sync`)")]


def _check_upstream(settings: Settings) -> list[dict]:
    missing = [rel for rel in REQUIRED_UPSTREAM_FILES if not (settings.upstream_dir / rel).is_file()]
    if missing:
        return [_item(
            "upstream", "error",
            f"social-auto-upload checkout incomplete at {settings.upstream_dir} "
            f"(missing: {', '.join(missing)}). Run `{SUBMODULE_FIX}`.",
        )]
    return [_item("upstream", "ok", f"social-auto-upload found at {settings.upstream_dir}")]


def _check_packages() -> list[dict]:
    items = []
    for name in REQUIRED_PACKAGES:
        try:
            found = importlib.util.find_spec(name) is not None
        except (ImportError, ValueError):
            found = False
        if found:
            items.append(_item(f"package:{name}", "ok", "importable"))
        else:
            items.append(_item(f"package:{name}", "error", "not installed; run `uv sync` in the repository root"))
    return items


def _check_chrome(settings: Settings) -> list[dict]:
    if settings.chrome_path and Path(settings.chrome_path).exists():
        return [_item("chrome", "ok", settings.chrome_path)]
    where = settings.chrome_path or "/Applications/Google Chrome.app"
    return [_item(
        "chrome", "error",
        f"Google Chrome not found ({where}). YouTube and Instagram launch channel='chrome' and TikTok "
        "uses Chrome's executable; install Chrome stable or set SOCIAL_UPLOAD_CHROME_PATH.",
    )]


def _check_playwright_chromium() -> list[dict]:
    custom = os.environ.get("PLAYWRIGHT_BROWSERS_PATH")
    cache = Path(custom).expanduser() if custom else Path.home() / "Library" / "Caches" / "ms-playwright"
    try:
        found = any(p.name.startswith("chromium") for p in cache.iterdir()) if cache.is_dir() else False
    except OSError as exc:
        return [_item("playwright-chromium", "warning", f"Cannot inspect {cache}: {exc}")]
    if found:
        return [_item("playwright-chromium", "ok", f"bundled Chromium found in {cache}")]
    return [_item(
        "playwright-chromium", "warning",
        "Playwright's bundled Chromium is not installed. Upstream's TikTok session check launches it; "
        "run `uv run playwright install chromium`.",
    )]


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def _check_home(settings: Settings) -> list[dict]:
    home = settings.home
    if not home.exists():
        return [_item("data-home", "warning", f"{home} does not exist yet; it is created on first login")]
    mode = _mode(home)
    if mode & 0o077:
        return [_item("data-home", "warning", f"{home} has mode {oct(mode)}; expected 0o700 (run `chmod 700 {home}`)")]
    return [_item("data-home", "ok", f"{home} (mode 0o700)")]


def _check_sessions(settings: Settings) -> list[dict]:
    accounts = list_accounts(settings)
    if not accounts:
        return [_item(
            "sessions", "warning",
            "No saved sessions. Run `social-upload login <youtube|instagram|tiktok> --account <name>`.",
        )]
    items = []
    for entry in accounts:
        path = Path(entry["path"])
        label = f"session:{entry['platform']}/{entry['account']}"
        mode = _mode(path)
        if mode & 0o077:
            items.append(_item(label, "warning", f"{path} has mode {oct(mode)}; run `chmod 600 '{path}'`"))
        else:
            items.append(_item(label, "ok", "present, mode 0o600 (validity not checked; use `social-upload check`)"))
    return items


def _check_ffprobe() -> list[dict]:
    if shutil.which("ffprobe"):
        return [_item("ffprobe", "ok", "available for YouTube Shorts shape and duration warnings")]
    return [_item("ffprobe", "info", "not found; optional Shorts aspect and duration warnings are skipped")]


def _client_notes() -> list[dict]:
    return [
        _item(
            "codex-timeout", "info",
            f"Codex: set tool_timeout_sec >= {CODEX_TOOL_TIMEOUT_SEC} under [mcp_servers.<name>] in ~/.codex/config.toml",
        ),
        _item(
            "claude-timeout", "info",
            f"Claude Code: set MCP_TOOL_TIMEOUT >= {CLAUDE_MCP_TOOL_TIMEOUT_MS} (milliseconds), "
            "for example in ~/.claude/settings.json env",
        ),
    ]


def run_doctor(settings: Settings) -> dict:
    items: list[dict] = []
    items += _check_host()
    items += _check_python()
    items += _check_upstream(settings)
    items += _check_packages()
    items += _check_chrome(settings)
    items += _check_playwright_chromium()
    items += _check_home(settings)
    items += _check_sessions(settings)
    items += _check_ffprobe()
    items += _client_notes()
    errors = [i for i in items if i["level"] == "error"]
    return {
        "ok": not errors,
        "error_count": len(errors),
        "warning_count": sum(1 for i in items if i["level"] == "warning"),
        "settings": settings.as_dict(),
        "items": items,
    }

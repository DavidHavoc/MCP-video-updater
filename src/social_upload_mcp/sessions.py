"""Locally stored browser sessions (Playwright storage_state files).

Session files contain authentication cookies. They live under
``<home>/sessions/<platform>/<account>.json`` with mode 0600 and their
contents are never returned to callers.
"""

from __future__ import annotations

import asyncio
import importlib
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from . import upstream
from .config import PLATFORMS, Settings, ensure_home, validate_account_name, validate_platform

TIKTOK_LOGIN_URL = "https://www.tiktok.com/login?lang=en"
TIKTOK_COOKIE_URL = "https://www.tiktok.com/"
TIKTOK_LOGIN_TIMEOUT_SEC = 15 * 60
TIKTOK_POLL_SEC = 2


def login_command(platform: str, account: str) -> str:
    return f"social-upload login {platform} --account {account}"


def session_path(settings: Settings, platform: str, account: str) -> Path:
    platform = validate_platform(platform)
    account = validate_account_name(account)
    return settings.home / "sessions" / platform / f"{account}.json"


def secure_session_file(path: Path) -> None:
    """Restrict a session file to the current user (file 0600, parent dir 0700)."""
    path = Path(path)
    if path.parent.exists():
        os.chmod(path.parent, 0o700)
    if path.exists():
        os.chmod(path, 0o600)


def _ensure_session_dir(settings: Settings, platform: str) -> Path:
    ensure_home(settings)
    directory = settings.home / "sessions" / platform
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(directory, 0o700)
    return directory


def list_accounts(settings: Settings) -> list[dict]:
    """List stored session files without opening a browser or reading contents."""
    accounts: list[dict] = []
    base = settings.home / "sessions"
    for platform in PLATFORMS:
        directory = base / platform
        if not directory.is_dir():
            continue
        for path in sorted(directory.glob("*.json")):
            if not path.is_file() or path.name.endswith(".pending.json"):
                continue
            try:
                validate_account_name(path.stem)
            except ValueError:
                continue
            stat = path.stat()
            accounts.append(
                {
                    "platform": platform,
                    "account": path.stem,
                    "path": str(path),
                    "modified_at": datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat(),
                    "size": stat.st_size,
                }
            )
    return accounts


def tiktok_session_precheck(path: Path, now: float | None = None) -> tuple[bool, str]:
    """Check that a storage_state file holds a non-expired tiktok.com sessionid cookie."""
    now = time.time() if now is None else now
    try:
        state = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return False, f"Session file is not readable JSON: {exc}"
    cookies = state.get("cookies") if isinstance(state, dict) else None
    if not isinstance(cookies, list):
        return False, "Session file has no cookies list"
    for cookie in cookies:
        if not isinstance(cookie, dict) or cookie.get("name") != "sessionid":
            continue
        domain = str(cookie.get("domain", "")).lstrip(".")
        if domain != "tiktok.com" and not domain.endswith(".tiktok.com"):
            continue
        if not cookie.get("value"):
            continue
        expires = cookie.get("expires", -1)
        try:
            expires = float(expires)
        except (TypeError, ValueError):
            expires = -1
        if expires == -1 or expires > now:
            return True, "tiktok.com sessionid cookie present"
        return False, "tiktok.com sessionid cookie has expired"
    return False, "No tiktok.com sessionid cookie in the session file"


def _result(platform: str, account: str, path: Path, *, exists: bool, valid: bool, detail: str) -> dict:
    return {
        "platform": platform,
        "account": account,
        "session_file": str(path),
        "exists": exists,
        "valid": valid,
        "detail": detail,
        "login_command": login_command(platform, account),
    }


async def check_session(settings: Settings, platform: str, account: str) -> dict:
    """Validate a stored session by opening the platform with it (headless).

    A missing file returns valid False without launching a browser.
    """
    platform = validate_platform(platform)
    account = validate_account_name(account)
    path = session_path(settings, platform, account)
    if not path.is_file():
        return _result(platform, account, path, exists=False, valid=False,
                       detail="No session file. Run the login command first.")

    if platform == "tiktok":
        ok, detail = tiktok_session_precheck(path)
        if not ok:
            return _result(platform, account, path, exists=True, valid=False, detail=detail)

    try:
        if platform == "youtube":
            module = upstream.import_upstream("uploader.youtube_uploader.main", settings)
            with upstream.stdout_to_stderr():
                valid = bool(await module.cookie_auth(str(path)))
        elif platform == "instagram":
            module = upstream.import_upstream("uploader.meta_uploader.insgraph_uploader.main", settings)
            with upstream.stdout_to_stderr():
                valid = bool(await module.instagram_cookie_auth(path, proxy=settings.instagram_proxy))
        else:
            module = upstream.import_upstream("uploader.tk_uploader.main_chrome", settings)
            with upstream.stdout_to_stderr():
                valid = bool(await module.cookie_auth(str(path)))
    except upstream.UpstreamError as exc:
        return _result(platform, account, path, exists=True, valid=False, detail=str(exc))
    except Exception as exc:  # browser or network failures must not crash the caller
        return _result(platform, account, path, exists=True, valid=False,
                       detail=f"Session check failed: {type(exc).__name__}: {exc}")

    detail = "Session is valid" if valid else "Session expired or logged out. Run the login command."
    return _result(platform, account, path, exists=True, valid=valid, detail=detail)


async def _tiktok_login(settings: Settings, path: Path) -> dict:
    """Headed TikTok login that waits for the sessionid cookie, then saves storage_state.

    Upstream get_tiktok_cookie relies on page.pause() (Playwright Inspector), so it
    is not used here.
    """
    base_social_media = upstream.import_upstream("utils.base_social_media", settings)
    with upstream.stdout_to_stderr():
        async_api = importlib.import_module("playwright.async_api")

    print(
        "A Chrome window will open. Log in to TikTok there; the session is saved "
        "automatically once login completes (timeout 15 minutes).",
        file=sys.stderr,
    )
    async with async_api.async_playwright() as playwright:
        launch_kwargs = {"headless": False, "args": ["--lang=en-US"]}
        if settings.chrome_path:
            launch_kwargs["executable_path"] = settings.chrome_path
        browser = await playwright.chromium.launch(**launch_kwargs)
        try:
            context = await browser.new_context()
            context = await base_social_media.set_init_script(context)
            page = await context.new_page()
            await page.goto(TIKTOK_LOGIN_URL)
            deadline = time.monotonic() + TIKTOK_LOGIN_TIMEOUT_SEC
            while time.monotonic() < deadline:
                try:
                    cookies = await context.cookies(TIKTOK_COOKIE_URL)
                except Exception as exc:
                    return {"success": False, "status": "browser_closed",
                            "message": f"Browser closed before login finished: {exc}"}
                if any(c.get("name") == "sessionid" and c.get("value") for c in cookies):
                    await asyncio.sleep(3)  # let remaining cookies settle
                    await context.storage_state(path=str(path))
                    return {"success": True, "status": "logged_in", "message": "TikTok session saved"}
                await asyncio.sleep(TIKTOK_POLL_SEC)
            return {"success": False, "status": "timeout",
                    "message": "Timed out waiting for TikTok login; session not saved"}
        finally:
            try:
                await browser.close()
            except Exception:
                pass


async def login(settings: Settings, platform: str, account: str) -> dict:
    """Open a headed browser for a human to log in, save the session, then verify it."""
    platform = validate_platform(platform)
    account = validate_account_name(account)
    path = session_path(settings, platform, account)
    _ensure_session_dir(settings, platform)

    try:
        if platform == "youtube":
            module = upstream.import_upstream("uploader.youtube_uploader.main", settings)
            with upstream.stdout_to_stderr():
                login_result = await module.youtube_setup(
                    str(path), handle=True, return_detail=True, headless=False
                )
        elif platform == "instagram":
            module = upstream.import_upstream("uploader.meta_uploader.insgraph_uploader.main", settings)
            with upstream.stdout_to_stderr():
                login_result = await module.instagram_setup(
                    path, handle=True, return_detail=True, headless=False,
                    proxy=settings.instagram_proxy,
                )
        else:
            with upstream.stdout_to_stderr():
                login_result = await _tiktok_login(settings, path)
    except upstream.UpstreamError:
        raise
    except Exception as exc:
        login_result = {"success": False, "status": "error",
                        "message": f"{type(exc).__name__}: {exc}"}

    if not isinstance(login_result, dict):
        login_result = {"success": bool(login_result), "status": "unknown"}
    secure_session_file(path)
    check = await check_session(settings, platform, account)
    check["login"] = {
        "success": bool(login_result.get("success")),
        "status": login_result.get("status"),
        "message": login_result.get("message"),
    }
    return check

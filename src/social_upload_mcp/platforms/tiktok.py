"""TikTok adapter around upstream ``uploader/tk_uploader/main_chrome.py``.

Upstream ``TiktokVideo.upload`` is reused as-is for login, file selection and
caption entry. Three methods are overridden in a subclass:

* ``detect_upload_status``: bounded by a timeout (upstream loops forever);
  upstream re-selecting the file after an upload error is allowed because it
  happens before any Post click.
* ``click_publish``: replaces the upstream loop that re-clicks Post every few
  seconds until TikTok redirects (an automatic re-submission). Post is
  clicked exactly once; TikTok's "Continue to post?" dialog is answered with
  "Post now" at most once.
* ``get_last_video_id``: never raises, and accepts the newest content row
  only when it shows this caption.
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from urllib.parse import urljoin

from .. import upstream
from ..config import Settings
from ..journal import SubmissionTracker
from ..models import AdapterOutcome, NotSubmittedError, SubmissionUnconfirmedError
from ..validation import PreparedPost

MODULE = "uploader.tk_uploader.main_chrome"
TIKTOK_BASE_URL = "https://www.tiktok.com"
CONTENT_URL_PREFIX = "https://www.tiktok.com/tiktokstudio/content"
POST_BUTTON_SELECTOR = "div.button-group button"
POST_NOW_SELECTOR = 'button:has-text("Post now")'
TABLE_SELECTOR = 'div[data-tt="components_PostTable_Container"]'
ROW_SELECTOR = TABLE_SELECTOR + ' div[data-tt="components_PostInfoCell_Container"]'
ROW_LINK_SELECTOR = ROW_SELECTOR + " a"

POST_BUTTON_WAIT_SEC = 60.0
CONFIRM_WINDOW_SEC = 180.0
POLL_INTERVAL_SEC = 1.0
TABLE_WAIT_MS = 30_000
UPLOAD_PHASE_SHARE = 0.6
TITLE_MATCH_CHARS = 30

_VIDEO_ID_RE = re.compile(r"video/(\d+)")


def _norm(text: str) -> str:
    return " ".join(str(text).split()).casefold()


def make_tiktok_class(base: type) -> type:
    """Subclass upstream TiktokVideo (or a test fake) with single-click publishing."""

    class McpTiktokVideo(base):  # type: ignore[misc, valid-type]
        mcp_settings: Settings | None = None
        mcp_tracker: SubmissionTracker | None = None
        mcp_title: str = ""
        mcp_post_url: str | None = None
        mcp_post_id: str | None = None
        mcp_redirect_seen: bool = False
        mcp_post_clicks: int = 0
        mcp_post_now_clicks: int = 0

        def _evidence(self, text: str) -> None:
            if self.mcp_tracker is not None:
                self.mcp_tracker.add_evidence(text)

        async def detect_upload_status(self, page):
            limit = self.mcp_settings.upload_timeout_sec * UPLOAD_PHASE_SHARE
            try:
                await asyncio.wait_for(super().detect_upload_status(page), timeout=limit)
            except TimeoutError as exc:
                raise NotSubmittedError(
                    f"TikTok video upload did not finish within {limit:.0f} s; Post was not clicked"
                ) from exc
            self._evidence("TikTok reported the video upload finished (Post button enabled)")

        async def _wait_post_button(self, button) -> None:
            loop = asyncio.get_running_loop()
            deadline = loop.time() + POST_BUTTON_WAIT_SEC
            try:
                await button.wait_for(state="visible", timeout=int(POST_BUTTON_WAIT_SEC * 1000))
            except Exception as exc:
                raise NotSubmittedError(f"TikTok Post button did not appear ({type(exc).__name__})") from exc
            while True:
                try:
                    if await button.is_enabled():
                        return
                except Exception:
                    pass
                if loop.time() >= deadline:
                    raise NotSubmittedError(
                        f"TikTok Post button stayed disabled for {POST_BUTTON_WAIT_SEC:.0f} s; Post was not clicked"
                    )
                await asyncio.sleep(POLL_INTERVAL_SEC)

        async def _click_post_now_once(self, page) -> None:
            if self.mcp_post_now_clicks:
                return
            for scope in (self.locator_base, page):
                if scope is None:
                    continue
                try:
                    candidate = scope.locator(POST_NOW_SELECTOR)
                    if not await candidate.count():
                        continue
                    target = candidate.first
                    if not await target.is_visible():
                        continue
                except Exception:
                    continue
                self.mcp_post_now_clicks += 1
                self._evidence("TikTok 'Continue to post?' dialog appeared; clicked 'Post now' once")
                try:
                    await target.click()
                except Exception as exc:
                    self._evidence(f"'Post now' click raised {type(exc).__name__}: {exc}")
                return

        async def click_publish(self, page):
            button = self.locator_base.locator(POST_BUTTON_SELECTOR).nth(0)
            await self._wait_post_button(button)
            self.mcp_tracker.mark_submitting("clicking TikTok Post")
            self.mcp_post_clicks += 1
            await button.click()
            self._evidence("TikTok Post button clicked once")
            loop = asyncio.get_running_loop()
            deadline = loop.time() + CONFIRM_WINDOW_SEC
            while True:
                if str(page.url).startswith(CONTENT_URL_PREFIX):
                    self.mcp_redirect_seen = True
                    self._evidence(f"redirected to TikTok Studio content page: {page.url}")
                    return
                if loop.time() >= deadline:
                    break
                await self._click_post_now_once(page)
                await asyncio.sleep(POLL_INTERVAL_SEC)
            raise SubmissionUnconfirmedError(
                f"TikTok did not redirect to TikTok Studio content within {CONFIRM_WINDOW_SEC:.0f} s after "
                "the single Post click"
            )

        async def get_last_video_id(self, page):
            try:
                await page.wait_for_selector(TABLE_SELECTOR, timeout=TABLE_WAIT_MS)
                links = page.locator(ROW_LINK_SELECTOR)
                if not await links.count():
                    self._evidence("TikTok Studio content table has no rows")
                    return None
                href = await links.nth(0).get_attribute("href")
                row_text = await page.locator(ROW_SELECTOR).nth(0).inner_text()
            except Exception as exc:
                self._evidence(f"TikTok Studio content table not read ({type(exc).__name__})")
                return None
            expected = _norm(self.mcp_title)[:TITLE_MATCH_CHARS]
            if not expected or expected not in _norm(row_text):
                self._evidence("newest row did not match caption")
                return None
            match = _VIDEO_ID_RE.search(href or "")
            if not match:
                self._evidence(f"newest row link has no video id: {href!r}")
                return None
            self.mcp_post_id = match.group(1)
            self.mcp_post_url = urljoin(TIKTOK_BASE_URL, href)
            self._evidence(f"newest TikTok Studio row matches the caption: {self.mcp_post_url}")
            return self.mcp_post_id

    return McpTiktokVideo


async def run(
    settings: Settings,
    prepared: PreparedPost,
    video_path: Path,
    session_file: Path,
    tracker: SubmissionTracker,
    headless: bool,
) -> AdapterOutcome:
    main = upstream.import_upstream(MODULE, settings)
    cls = make_tiktok_class(main.TiktokVideo)
    app = cls(prepared.upstream_title, str(video_path), list(prepared.upstream_tags), 0, str(session_file))
    app.headless = headless
    app.local_executable_path = settings.chrome_path or None
    app.mcp_settings = settings
    app.mcp_tracker = tracker
    app.mcp_title = prepared.title

    account = session_file.stem
    try:
        await app.main()
    except (NotSubmittedError, SubmissionUnconfirmedError):
        raise
    except Exception as exc:
        if app.mcp_redirect_seen:
            tracker.add_evidence(f"upstream raised after the publish redirect: {type(exc).__name__}: {exc}")
        elif tracker.submitting:
            raise
        else:
            raise NotSubmittedError(
                f"TikTok upload failed before the Post click ({type(exc).__name__}: {exc}). "
                f"If the session expired, a human must run `social-upload login tiktok --account {account}`."
            ) from exc

    if not app.mcp_redirect_seen:
        if tracker.submitting:
            raise SubmissionUnconfirmedError("TikTok Post was clicked but no redirect was observed")
        raise NotSubmittedError("The upstream uploader returned without clicking Post")

    method = "TikTok Studio redirect to /tiktokstudio/content after a single Post click"
    if app.mcp_post_url:
        return AdapterOutcome(
            confirmed=True,
            post_url=app.mcp_post_url,
            post_id=app.mcp_post_id,
            method=method + "; URL from the newest content row matching the caption",
            message=f"Published on TikTok: {app.mcp_post_url}",
        )
    return AdapterOutcome(
        confirmed=True,
        method=method,
        message="published, URL not found; check TikTok Studio",
    )

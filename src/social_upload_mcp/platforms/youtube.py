"""YouTube Shorts adapter around upstream ``uploader/youtube_uploader/main.py``.

Upstream ``YouTubeVideo.upload`` fills the YouTube Studio form, clicks
``#done-button`` once through the module-level helper ``_click_if_present``
and only logs the resulting URL. This adapter temporarily replaces two
module globals for the duration of one call (restored in ``finally``):

* ``set_init_script``: also registers a response listener that reads the
  ``videoId`` from the ``/youtubei/v1/upload/createvideo`` response;
* ``_click_if_present``: for ``#done-button`` only, journals phase
  'submitting' before the click, refuses any second click, then waits for
  the post-publish "Video published" dialog and reads the video link inside
  it before upstream closes it.

The post-publish dialog is the confirmation. The ``createvideo`` id and the
Studio side-panel link exist from the start of the upload (the draft has an
id before Publish), so on their own they only identify the video; without the
dialog the result is unconfirmed.
"""

from __future__ import annotations

import asyncio
import importlib.util
import re
import sys
from pathlib import Path

from .. import upstream
from ..config import Settings
from ..journal import SubmissionTracker
from ..models import AdapterOutcome, NotSubmittedError, SubmissionUnconfirmedError
from ..validation import PreparedPost

MODULE = "uploader.youtube_uploader.main"
DONE_SELECTOR = "#done-button"
LINK_SELECTOR = "a[href*='youtu.be'], a[href*='/shorts/'], a[href*='watch?v=']"
# Shown by YouTube Studio only after Publish: the "Video published" share dialog, or the
# "still processing" dialog when YouTube will publish once processing finishes.
# Not yet tested against live Studio: a mismatch makes every result unconfirmed (fail-closed).
# See docs/troubleshooting.md for the first-publish check.
PUBLISHED_DIALOG_SELECTOR = "ytcp-video-share-dialog, ytcp-uploads-still-processing-dialog"
CREATE_VIDEO_PATH = "/youtubei/v1/upload/createvideo"
PUBLISHED_DIALOG_WAIT_MS = 30_000
LINK_WAIT_MS = 5_000
RESPONSE_SETTLE_SEC = 5.0
SHORTS_URL = "https://www.youtube.com/shorts/{}"
STUDIO_VIDEO_URL = "https://studio.youtube.com/video/{}/edit"
MAX_LOG_EVIDENCE = 8

_ID = r"([A-Za-z0-9_-]{11})(?![A-Za-z0-9_-])"
_ID_PATTERNS = (
    re.compile(r"youtu\.be/" + _ID),
    re.compile(r"/shorts/" + _ID),
    re.compile(r"[?&]v=" + _ID),
)
_BARE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")


def extract_video_id(text: str | None) -> str | None:
    """Video id from a youtu.be/<id>, /shorts/<id> or watch?v=<id> URL."""
    if not text:
        return None
    for pattern in _ID_PATTERNS:
        match = pattern.search(text)
        if match:
            return match.group(1)
    return None


def find_video_id(payload: object, depth: int = 0) -> str | None:
    """First plausible 'videoId' value anywhere in a JSON payload."""
    if depth > 8:
        return None
    if isinstance(payload, dict):
        value = payload.get("videoId")
        if isinstance(value, str) and _BARE_ID_RE.fullmatch(value):
            return value
        for item in payload.values():
            found = find_video_id(item, depth + 1)
            if found:
                return found
    elif isinstance(payload, list):
        for item in payload:
            found = find_video_id(item, depth + 1)
            if found:
                return found
    return None


class _Capture:
    def __init__(self) -> None:
        self.done_attempted = False
        self.done_clicked: bool | None = None
        self.published_dialog: bool = False
        self.link_href: str | None = None
        self.response_video_id: str | None = None
        self.log_lines: list[str] = []
        self.tasks: set[asyncio.Task] = set()


def _loguru_available() -> bool:
    if "loguru" in sys.modules:
        return True
    try:
        return importlib.util.find_spec("loguru") is not None
    except (ImportError, ValueError):
        return False


def _add_log_sink(capture: _Capture):
    if not _loguru_available():
        return None
    try:
        from loguru import logger  # type: ignore[import-not-found]

        def sink(message) -> None:
            try:
                capture.log_lines.append(str(message.record["message"])[:500])
            except Exception:
                pass

        return logger.add(
            sink,
            level="INFO",
            format="{message}",
            filter=lambda record: record["extra"].get("business_name") == "youtube",
        )
    except Exception:
        return None


def _remove_log_sink(sink_id) -> None:
    if sink_id is None:
        return
    try:
        from loguru import logger  # type: ignore[import-not-found]

        logger.remove(sink_id)
    except Exception:
        pass


def _is_login_error(error: BaseException) -> bool:
    text = str(error)
    return isinstance(error, RuntimeError) and ("登录态" in text or "login" in text.lower())


def _choose_video_id(capture: _Capture, tracker: SubmissionTracker) -> tuple[str | None, list[str]]:
    candidates: list[tuple[str, str]] = []
    link_id = extract_video_id(capture.link_href)
    if link_id:
        candidates.append(("publish dialog link", link_id))
    if capture.response_video_id:
        candidates.append(("createvideo response", capture.response_video_id))
    for line in capture.log_lines:
        log_id = extract_video_id(line)
        if log_id:
            candidates.append(("upstream success log", log_id))
            break
    if not candidates:
        return None, []
    chosen = candidates[0][1]
    sources = [name for name, value in candidates if value == chosen]
    for name, value in candidates:
        if value != chosen:
            tracker.add_evidence(f"{name} reported a different video id {value}; using {chosen}")
    return chosen, sources


async def run(
    settings: Settings,
    prepared: PreparedPost,
    video_path: Path,
    session_file: Path,
    tracker: SubmissionTracker,
    headless: bool,
) -> AdapterOutcome:
    main = upstream.import_upstream(MODULE, settings)
    capture = _Capture()
    original_set_init_script = main.set_init_script
    original_click_if_present = main._click_if_present

    async def parse_createvideo(response) -> None:
        try:
            payload = await response.json()
        except Exception as exc:
            tracker.add_evidence(f"createvideo response not parsed ({type(exc).__name__})")
            return
        video_id = find_video_id(payload)
        if video_id and capture.response_video_id is None:
            capture.response_video_id = video_id
            tracker.add_evidence(f"createvideo response videoId={video_id}")

    def on_response(response) -> None:
        try:
            if CREATE_VIDEO_PATH not in str(response.url):
                return
            task = asyncio.get_running_loop().create_task(parse_createvideo(response))
            capture.tasks.add(task)
            task.add_done_callback(capture.tasks.discard)
        except Exception:
            pass

    async def set_init_script(context, *args, **kwargs):
        context = await original_set_init_script(context, *args, **kwargs)
        try:
            context.on("response", on_response)
        except Exception as exc:
            tracker.add_evidence(f"could not listen for createvideo responses ({type(exc).__name__})")
        return context

    async def click_if_present(page, selector, timeout=4000):
        if selector != DONE_SELECTOR:
            return await original_click_if_present(page, selector, timeout)
        if capture.done_attempted:
            tracker.add_evidence("refused a second YouTube Studio Publish click")
            return False
        capture.done_attempted = True
        tracker.mark_submitting("clicking YouTube Studio Publish/Save")
        clicked = bool(await original_click_if_present(page, selector, timeout))
        capture.done_clicked = clicked
        if not clicked:
            tracker.add_evidence(f"{DONE_SELECTOR} was not visible or clickable within {int(timeout) // 1000} s")
            return clicked
        tracker.add_evidence(f"YouTube Studio Publish/Save ({DONE_SELECTOR}) clicked")
        try:
            dialog = page.locator(PUBLISHED_DIALOG_SELECTOR).first
            await dialog.wait_for(state="visible", timeout=PUBLISHED_DIALOG_WAIT_MS)
        except Exception as exc:
            tracker.add_evidence(
                f"no 'Video published' dialog within {PUBLISHED_DIALOG_WAIT_MS // 1000} s after the "
                f"Publish click ({type(exc).__name__})"
            )
            return clicked
        capture.published_dialog = True
        tracker.add_evidence("YouTube Studio 'Video published' dialog appeared")
        try:
            # Scoped to the dialog: the upload dialog side panel shows a video link before Publish.
            link = dialog.locator(LINK_SELECTOR).first
            await link.wait_for(state="visible", timeout=LINK_WAIT_MS)
            capture.link_href = await link.get_attribute("href")
            tracker.add_evidence(f"publish dialog link: {capture.link_href}")
        except Exception as exc:
            tracker.add_evidence(
                f"no video link in the publish dialog within {LINK_WAIT_MS // 1000} s ({type(exc).__name__})"
            )
        return clicked

    error: Exception | None = None
    main.set_init_script = set_init_script
    main._click_if_present = click_if_present
    sink_id = _add_log_sink(capture)
    try:
        app = main.YouTubeVideo(
            prepared.upstream_title,
            str(video_path),
            list(prepared.upstream_tags),
            str(session_file),
            description=prepared.upstream_description,
            visibility="public",
            debug=False,
            headless=headless,
        )
        try:
            await app.main()
        except Exception as exc:
            error = exc
        if capture.tasks:
            await asyncio.wait(set(capture.tasks), timeout=RESPONSE_SETTLE_SEC)
    finally:
        main.set_init_script = original_set_init_script
        main._click_if_present = original_click_if_present
        _remove_log_sink(sink_id)
        for task in list(capture.tasks):
            task.cancel()

    for line in capture.log_lines[-MAX_LOG_EVIDENCE:]:
        tracker.add_evidence(f"upstream log: {line}")

    account = session_file.stem
    if error is not None and not tracker.submitting:
        if _is_login_error(error):
            raise NotSubmittedError(
                f"YouTube session for account '{account}' is logged out ({error}). "
                f"A human must run `social-upload login youtube --account {account}`."
            ) from error
        raise NotSubmittedError(
            f"YouTube upload failed before the Publish click ({type(error).__name__}: {error}). "
            "A private draft may remain in YouTube Studio; delete it there if it is not wanted."
        ) from error
    if not capture.done_attempted:
        raise NotSubmittedError(
            "The upstream uploader returned without reaching the Publish step. "
            "A private draft may remain in YouTube Studio."
        )
    if capture.done_clicked is False:
        raise SubmissionUnconfirmedError(
            "The YouTube Studio Publish button was not found or not clickable within 15 s, so publishing "
            "could not be confirmed. The video most likely remains a private draft in YouTube Studio; "
            "publish or delete it there."
        )

    if error is not None:
        tracker.add_evidence(f"upstream raised after the Publish click: {type(error).__name__}: {error}")
    video_id, sources = _choose_video_id(capture, tracker)

    if not capture.published_dialog:
        message = (
            "Publish was clicked but YouTube Studio's 'Video published' dialog did not appear within "
            f"{PUBLISHED_DIALOG_WAIT_MS // 1000} s, so publishing is not confirmed (YouTube may have shown "
            "an error or kept the upload dialog open)."
        )
        if video_id:
            message += (
                f" The video id of this upload is {video_id} (from {', '.join(sources)}); check its "
                f"visibility at {STUDIO_VIDEO_URL.format(video_id)}."
            )
        if error is not None:
            raise SubmissionUnconfirmedError(message) from error
        return AdapterOutcome(
            confirmed=False, post_id=video_id, method="YouTube Studio Publish click", message=message,
        )

    if not video_id:
        message = (
            "Publish was clicked and the 'Video published' dialog appeared, but no video id was found "
            "in the dialog, the createvideo response or the upstream log."
        )
        if error is not None:
            raise SubmissionUnconfirmedError(message) from error
        return AdapterOutcome(confirmed=False, method="YouTube Studio Publish click", message=message)

    post_url = SHORTS_URL.format(video_id)
    return AdapterOutcome(
        confirmed=True,
        post_url=post_url,
        post_id=video_id,
        method="YouTube Studio 'Video published' dialog after the Publish click; video id from "
        + " and ".join(sources),
        evidence=[f"video id {video_id} from: {', '.join(sources)}"],
        message=f"Published on YouTube Shorts: {post_url}",
    )

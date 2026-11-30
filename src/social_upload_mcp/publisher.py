"""Immediate publishing with verification and a strict no-automatic-retry rule.

One ``publish`` call is one submission attempt: the platform adapter runs at
most once, under the publish lock, with a journal record written before the
upload starts and again (synchronously) right before the irreversible click.
Nothing in this module ever calls an adapter a second time.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable, Iterable
from pathlib import Path

from . import platforms, sessions, upstream
from .config import Settings, validate_account_name, validate_platform
from .journal import (
    Journal,
    PublishBusyError,
    SubmissionTracker,
    effective_status,
    file_sha256,
    fingerprint_for,
    publish_lock,
    result_view,
    summary_view,
    utc_now,
)
from .models import (
    FAILED,
    IN_PROGRESS_PHASES,
    PUBLISHED,
    REJECTED,
    UNCONFIRMED,
    AdapterOutcome,
    NotSubmittedError,
    SubmissionUnconfirmedError,
    empty_result,
)
from .validation import PreparedPost, prepare_post, validate_video_path

logger = logging.getLogger(__name__)

Adapter = Callable[[Settings, PreparedPost, Path, Path, SubmissionTracker, bool], Awaitable[AdapterOutcome]]
AdapterFactory = Callable[[str], Adapter]

PLATFORM_LABELS = {"youtube": "YouTube Shorts", "instagram": "Instagram Reels", "tiktok": "TikTok"}
WHERE_TO_CHECK = {
    "youtube": "YouTube Studio content list (https://studio.youtube.com)",
    "instagram": "your Instagram profile (Reels tab)",
    "tiktok": "TikTok Studio content list (https://www.tiktok.com/tiktokstudio/content)",
}


def _resolve_hint(submission_id: str) -> str:
    return (
        f"`social-upload submissions resolve {submission_id} --outcome published` (post exists) or "
        f"`social-upload submissions resolve {submission_id} --outcome not_published` (post does not exist)"
    )


def _rejected(platform, account, message, *, retry_safe, started_at, **extra) -> dict:
    result = empty_result(
        platform=platform,
        account=account,
        status=REJECTED,
        message=message,
        retry_safe=retry_safe,
        video_path=extra.pop("video_path", None),
        caption_preview=extra.pop("caption_preview", None),
        warnings=extra.pop("warnings", None),
        started_at=started_at,
        finished_at=utc_now(),
    )
    result.update(extra)
    return result


def _duplicate_message(platform: str, account: str, blocking: dict) -> str:
    sid = blocking.get("submission_id")
    status = effective_status(blocking)
    url = blocking.get("post_url")
    details = f"status: {status}" + (f", post_url: {url}" if url else "")
    return (
        f"This video file was already submitted to {platform} account '{account}' as {sid} ({details}). "
        "It will not be submitted again automatically. A human must check the platform and, only if "
        f"the post does not exist, run `social-upload submissions resolve {sid} --outcome not_published` "
        "before this video can be submitted again."
    )


async def publish(
    settings: Settings,
    platform: str,
    account: str,
    video_path: str,
    title: str,
    description: str = "",
    hashtags: Iterable[str] | str | None = None,
    headless: bool | None = None,
    adapter_factory: AdapterFactory | None = None,
) -> dict:
    """Publish one video now and return a JSON-serializable result dict."""
    started_at = utc_now()

    # (1) Validate inputs. Nothing starts on error.
    try:
        platform = validate_platform(platform)
        account = validate_account_name(account)
        video = validate_video_path(video_path, platform)
        prepared = await asyncio.to_thread(
            prepare_post, platform, title=title, description=description, hashtags=hashtags,
            video_path=video,
        )
    except ValueError as exc:
        return _rejected(
            platform if isinstance(platform, str) else None,
            account if isinstance(account, str) else None,
            f"Invalid input: {exc}",
            retry_safe=True,
            started_at=started_at,
            video_path=video_path if isinstance(video_path, str) else None,
        )

    common = {
        "video_path": str(video),
        "caption_preview": prepared.caption_preview,
        "warnings": list(prepared.warnings),
    }

    # (2) A stored session is required. No browser is launched here.
    session_file = sessions.session_path(settings, platform, account)
    if not session_file.is_file():
        command = sessions.login_command(platform, account)
        return _rejected(
            platform, account,
            f"No saved {platform} session for account '{account}'. A human must run `{command}` "
            "in a terminal first.",
            retry_safe=True, started_at=started_at, login_command=command, **common,
        )

    adapter = (adapter_factory or platforms.get_adapter)(platform)

    # (3) One publish at a time across every server process sharing this data home.
    with contextlib.ExitStack() as stack:
        try:
            stack.enter_context(publish_lock(settings))
        except PublishBusyError:
            return _rejected(
                platform, account,
                "another publish is in progress; wait for it to finish and call again "
                "(this call did not start an upload)",
                retry_safe=False, started_at=started_at, **common,
            )
        return await _publish_locked(
            settings, platform, account, video, prepared, session_file, adapter,
            settings.headless if headless is None else bool(headless), started_at, common,
        )


async def _publish_locked(
    settings: Settings,
    platform: str,
    account: str,
    video: Path,
    prepared: PreparedPost,
    session_file: Path,
    adapter: Adapter,
    headless: bool,
    started_at: str,
    common: dict,
) -> dict:
    journal = Journal(settings)

    # (4) Duplicate / unconfirmed guard on the video content.
    video_sha256 = await asyncio.to_thread(file_sha256, video)
    fingerprint = fingerprint_for(platform, account, video_sha256)
    blocking = journal.find_blocking(fingerprint)
    if blocking is not None:
        if effective_status(blocking) in IN_PROGRESS_PHASES:
            # We hold the lock, so nobody else is running it: the process died.
            blocking = journal.mark_stale(blocking)
        return _rejected(
            platform, account, _duplicate_message(platform, account, blocking),
            retry_safe=False, started_at=started_at,
            blocking_submission=summary_view(blocking), **common,
        )

    # (5) Journal the attempt before anything touches the browser.
    record = journal.create(
        platform=platform,
        account=account,
        video_path=video,
        video_sha256=video_sha256,
        fingerprint=fingerprint,
        caption_preview=prepared.caption_preview,
        warnings=list(prepared.warnings),
    )
    tracker = SubmissionTracker(journal, record)
    label = PLATFORM_LABELS[platform]
    finished = False

    # (6) Run the adapter exactly once.
    timeout_cm = None
    try:
        try:
            with upstream.stdout_to_stderr():
                async with asyncio.timeout(settings.upload_timeout_sec) as timeout_cm:
                    outcome = await adapter(settings, prepared, video, session_file, tracker, headless)
        except asyncio.CancelledError:
            raise  # terminal record is written in the finally block below
        except Exception as exc:  # (7) map errors; never call the adapter again
            timed_out = bool(timeout_cm is not None and timeout_cm.expired())
            _finish_from_exception(journal, record, tracker, exc, timed_out, settings, label)
            finished = True
            return result_view(record)
        _finish_from_outcome(journal, record, tracker, outcome, label)
        finished = True
        return result_view(record)
    finally:
        if not finished:
            _finish_interrupted(journal, record, tracker, label)


def _unconfirmed_message(record: dict, label: str, detail: str) -> str:
    sid = record["submission_id"]
    return (
        f"{label}: {detail} A submit action was performed but the platform did not confirm the post. "
        f"Do NOT retry. Ask the user to check {WHERE_TO_CHECK[record['platform']]}, then record what "
        f"they find with {_resolve_hint(sid)}."
    )


def _failed_message(label: str, detail: str) -> str:
    return (
        f"{label} publish failed before anything was submitted: {detail} "
        "It is safe to call again after fixing the cause."
    )


def _finish_from_outcome(journal, record, tracker, outcome: AdapterOutcome, label: str) -> None:
    evidence = tracker.evidence + [str(e) for e in outcome.evidence]
    verification = {"method": outcome.method or None, "evidence": evidence}
    if outcome.confirmed:
        message = outcome.message or (
            f"Published on {label}." + (f" Post URL: {outcome.post_url}" if outcome.post_url else "")
        )
        journal.finish(
            record, PUBLISHED, "platform confirmation observed",
            submitted=True, retry_safe=False, post_url=outcome.post_url, post_id=outcome.post_id,
            verification=verification, message=message,
        )
    elif tracker.submitting:
        detail = outcome.message or "No confirmation was observed."
        journal.finish(
            record, UNCONFIRMED, "submit action performed, confirmation missing",
            retry_safe=False, post_url=outcome.post_url, post_id=outcome.post_id,
            verification=verification, message=_unconfirmed_message(record, label, detail),
        )
    else:
        detail = outcome.message or "The uploader finished without submitting."
        journal.finish(
            record, FAILED, "adapter finished without a submit action",
            retry_safe=True, verification=verification, message=_failed_message(label, detail),
        )


def _finish_from_exception(journal, record, tracker, exc, timed_out, settings, label) -> None:
    if timed_out:
        detail = f"timed out after {settings.upload_timeout_sec} s ({type(exc).__name__})."
    elif isinstance(exc, (NotSubmittedError, SubmissionUnconfirmedError)):
        detail = str(exc).strip() or type(exc).__name__
        if not detail.endswith("."):
            detail += "."
    else:
        detail = f"{type(exc).__name__}: {exc}".strip()
        if not detail.endswith("."):
            detail += "."
    logger.warning("%s submission %s ended with %s", label, record["submission_id"], type(exc).__name__,
                   exc_info=exc)
    evidence = tracker.evidence + [f"error: {type(exc).__name__}: {exc}"]
    verification = {"method": None, "evidence": evidence}
    if isinstance(exc, SubmissionUnconfirmedError) or tracker.submitting:
        journal.finish(
            record, UNCONFIRMED, f"error after submit action: {type(exc).__name__}",
            submitted=True, retry_safe=False, verification=verification,
            message=_unconfirmed_message(record, label, detail),
        )
    else:
        journal.finish(
            record, FAILED, f"error before any submit action: {type(exc).__name__}",
            retry_safe=True, verification=verification, message=_failed_message(label, detail),
        )


def _finish_interrupted(journal, record, tracker, label) -> None:
    """Synchronous terminal write for CancelledError (client cancel or client timeout)."""
    evidence = tracker.evidence + ["publish call was cancelled before the uploader finished"]
    verification = {"method": None, "evidence": evidence}
    detail = "The publish call was cancelled (the MCP client cancelled it or its tool timeout expired)."
    try:
        if tracker.submitting:
            journal.finish(
                record, UNCONFIRMED, "cancelled after submit action",
                retry_safe=False, verification=verification,
                message=_unconfirmed_message(record, label, detail),
            )
        else:
            journal.finish(
                record, FAILED, "cancelled before any submit action",
                retry_safe=True, verification=verification, message=_failed_message(label, detail),
            )
    except Exception:  # never mask the cancellation; a stale record still blocks later
        logger.exception("could not write the terminal journal record for %s", record["submission_id"])

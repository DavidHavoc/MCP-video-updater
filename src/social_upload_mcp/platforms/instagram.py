"""Instagram Reels adapter around upstream ``uploader/meta_uploader/insgraph_uploader/main.py``.

Upstream ``InstagramUploader`` already clicks Share exactly once and confirms
the post through the ``/api/v1/media/configure`` response (owner id and
caption must match). It records its progress in ``self.result`` and the
result file: 'not_submitted', then 'submission_unknown' immediately before
the Share click, 'processing', and finally 'published'.

This adapter replaces ``uploader.result`` with a dict that journals phase
'submitting' synchronously as soon as upstream sets a status other than
'not_submitted', which upstream does right before the Share click. After an
error, only a missing result file or status 'not_submitted' counts as "not
submitted"; any other or unknown status is unconfirmed. ``upload()`` is never
called twice.
"""

from __future__ import annotations

import contextlib
import json
from collections.abc import Callable
from pathlib import Path

from .. import upstream
from ..config import Settings
from ..journal import SubmissionTracker
from ..models import AdapterOutcome, NotSubmittedError, SubmissionUnconfirmedError
from ..validation import PreparedPost

MODULE = "uploader.meta_uploader.insgraph_uploader.main"
RESULT_FILE_NAME = "instagram-result.json"
NOT_SUBMITTED_STATUS = "not_submitted"
METHOD = "instagram /api/v1/media/configure response (owner id + caption match)"


class JournalingResult(dict):
    """Upstream's result dict that reports the first status past 'not_submitted'."""

    def __init__(self, initial: dict, on_submit: Callable[[str], None]) -> None:
        super().__init__(initial)
        self._on_submit = on_submit

    def _check_status(self) -> None:
        status = self.get("status")
        if status is not None and status != NOT_SUBMITTED_STATUS:
            self._on_submit(str(status))

    def update(self, *args, **kwargs) -> None:
        super().update(*args, **kwargs)
        self._check_status()

    def __setitem__(self, key, value) -> None:
        super().__setitem__(key, value)
        if key == "status":
            self._check_status()


def _read_result(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _published_outcome(result: dict, extra_evidence: list[str] | None = None) -> AdapterOutcome:
    post_url = result.get("post_url")
    evidence = [f"upstream result status: {result.get('status')}"]
    if result.get("username"):
        evidence.append(f"posted as @{result['username']}")
    evidence.extend(extra_evidence or [])
    return AdapterOutcome(
        confirmed=True,
        post_url=post_url,
        post_id=result.get("post_id"),
        method=METHOD,
        evidence=evidence,
        message=f"Published on Instagram Reels: {post_url}" if post_url else "Published on Instagram Reels",
    )


async def run(
    settings: Settings,
    prepared: PreparedPost,
    video_path: Path,
    session_file: Path,
    tracker: SubmissionTracker,
    headless: bool,
) -> AdapterOutcome:
    main = upstream.import_upstream(MODULE, settings)
    result_file = tracker.artifacts_dir / RESULT_FILE_NAME
    account = session_file.stem

    try:
        uploader = main.InstagramUploader(
            session_file,
            title=prepared.upstream_title,
            description=prepared.upstream_description,
            tags=list(prepared.upstream_tags),
            video_file=video_path,
            proxy=settings.instagram_proxy,
            headless=headless,
            result_file=result_file,
        )
    except Exception as exc:
        raise NotSubmittedError(f"Instagram uploader rejected the post: {type(exc).__name__}: {exc}") from exc

    def on_submit(status: str) -> None:
        if not tracker.submitting:
            tracker.mark_submitting(f"clicking Instagram Share (upstream result status '{status}')")

    initial = getattr(uploader, "result", None)
    if isinstance(initial, dict):
        uploader.result = JournalingResult(initial, on_submit)
    else:
        tracker.add_evidence(
            "upstream result dict not found; 'submitting' is journaled from the result file after upload()"
        )

    try:
        # Upstream writes '.local/instagram-errors' relative to the working directory.
        with contextlib.chdir(settings.home):
            result = await uploader.upload()
    except BaseException as exc:
        file_exists = result_file.exists()
        state = _read_result(result_file) or {}
        status = state.get("status")
        if not file_exists:
            tracker.add_evidence("upstream result file status: missing")
        else:
            tracker.add_evidence(f"upstream result file status: {status or 'unreadable'}")
        if state.get("stage"):
            tracker.add_evidence(f"upstream stage: {state['stage']}")
        if state.get("evidence_dir"):
            evidence_dir = Path(state["evidence_dir"])
            if not evidence_dir.is_absolute():
                evidence_dir = settings.home / evidence_dir
            tracker.add_evidence(f"upstream evidence_dir: {evidence_dir}")
        # Only a missing file or 'not_submitted' proves Share was not clicked; anything else blocks.
        submitted = tracker.submitting or (file_exists and status != NOT_SUBMITTED_STATUS)
        if submitted and not tracker.submitting:
            tracker.mark_submitting(f"instagram result file status '{status}' (Share may have been clicked)")
        if not isinstance(exc, Exception):
            raise  # cancellation or interpreter exit: the publisher records the terminal state
        if status == "published":
            # Confirmed by Instagram; only the later session save failed.
            return _published_outcome(
                state, [f"upstream raised after confirmation: {type(exc).__name__}: {exc}"]
            )
        upstream_error = state.get("error") or f"{type(exc).__name__}: {exc}"
        if submitted:
            raise SubmissionUnconfirmedError(
                f"Instagram Share was clicked or may have been clicked (result status {status!r}) but the "
                f"post was not confirmed ({upstream_error})"
            ) from exc
        hint = ""
        if state.get("stage") == "identity":
            hint = f" If the session expired, a human must run `social-upload login instagram --account {account}`."
        raise NotSubmittedError(f"Instagram upload failed before Share ({upstream_error}).{hint}") from exc

    if not tracker.submitting:
        tracker.mark_submitting("instagram share clicked (upstream returned)")
    if isinstance(result, dict) and result.get("status") == "published":
        return _published_outcome(result)
    status = result.get("status") if isinstance(result, dict) else None
    raise SubmissionUnconfirmedError(
        f"Instagram uploader returned status {status!r} instead of 'published'"
    )

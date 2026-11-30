"""Result model shared by the publisher, the journal and the platform adapters.

Pure standard library.

Statuses returned by every publish tool:

* ``published``: the platform confirmed the post.
* ``unconfirmed``: a submit action may have reached the platform but no
  confirmation was observed. Never retried automatically; a human must check.
* ``failed``: an error happened before any submit action. Safe to retry after
  fixing the cause.
* ``rejected``: nothing was started (validation error, missing session,
  duplicate guard, another publish in progress).

Journal-only statuses set by a human through the CLI:
``resolved_published`` and ``resolved_not_published``.
"""

from __future__ import annotations

from dataclasses import dataclass, field

PUBLISHED = "published"
UNCONFIRMED = "unconfirmed"
FAILED = "failed"
REJECTED = "rejected"
RESOLVED_PUBLISHED = "resolved_published"
RESOLVED_NOT_PUBLISHED = "resolved_not_published"

PHASE_STARTED = "started"
PHASE_SUBMITTING = "submitting"

TERMINAL_STATUSES = frozenset({PUBLISHED, UNCONFIRMED, FAILED, REJECTED})
NON_BLOCKING_STATUSES = frozenset({FAILED, REJECTED, RESOLVED_NOT_PUBLISHED})
IN_PROGRESS_PHASES = frozenset({PHASE_STARTED, PHASE_SUBMITTING})

RESULT_FIELDS: tuple[str, ...] = (
    "submission_id",
    "platform",
    "account",
    "status",
    "submitted",
    "retry_safe",
    "post_url",
    "post_id",
    "verification",
    "message",
    "warnings",
    "caption_preview",
    "video_path",
    "started_at",
    "finished_at",
    "journal_file",
    "artifacts_dir",
)


@dataclass
class AdapterOutcome:
    """What a platform adapter observed after running the upstream uploader once."""

    confirmed: bool
    post_url: str | None = None
    post_id: str | None = None
    method: str = ""
    evidence: list[str] = field(default_factory=list)
    message: str = ""


class AdapterError(Exception):
    """Base class for adapter errors that carry a classification."""


class NotSubmittedError(AdapterError):
    """The adapter knows that nothing was submitted to the platform."""


class SubmissionUnconfirmedError(AdapterError):
    """A submit action happened (or may have happened) but confirmation is missing."""


def empty_result(
    *,
    platform: str | None,
    account: str | None,
    status: str,
    message: str,
    retry_safe: bool,
    video_path: str | None = None,
    caption_preview: str | None = None,
    warnings: list[str] | None = None,
    started_at: str | None = None,
    finished_at: str | None = None,
) -> dict:
    """A result dict for calls that never created a journal record."""
    return {
        "submission_id": None,
        "platform": platform,
        "account": account,
        "status": status,
        "submitted": False,
        "retry_safe": retry_safe,
        "post_url": None,
        "post_id": None,
        "verification": {"method": None, "evidence": []},
        "message": message,
        "warnings": list(warnings or []),
        "caption_preview": caption_preview,
        "video_path": video_path,
        "started_at": started_at,
        "finished_at": finished_at,
        "journal_file": None,
        "artifacts_dir": None,
    }

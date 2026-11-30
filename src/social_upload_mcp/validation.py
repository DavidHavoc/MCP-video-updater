"""Input validation and per-platform caption building. Pure standard library."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

from .config import validate_platform


class ValidationError(ValueError):
    """User input that cannot be published."""


ALLOWED_EXTENSIONS: dict[str, frozenset[str]] = {
    # upstream BaseVideoUploader.SUPPORTED_VIDEO_EXTENSIONS
    "youtube": frozenset({".mp4", ".mov", ".avi", ".mkv", ".m4v", ".webm", ".flv", ".wmv"}),
    # upstream InstagramUploader only accepts these
    "instagram": frozenset({".mp4", ".mov"}),
    "tiktok": frozenset({".mp4", ".mov", ".webm"}),
}

YOUTUBE_TITLE_MAX = 100
YOUTUBE_DESCRIPTION_MAX = 5000
YOUTUBE_TAGS_FIELD_MAX = 500
YOUTUBE_SHORTS_MAX_SEC = 180
INSTAGRAM_CAPTION_MAX = 2200
INSTAGRAM_HASHTAG_MAX = 30
TIKTOK_CAPTION_MAX = 2200

_SPLIT_RE = re.compile(r"[,\s]+")
_WS_RE = re.compile(r"\s")


@dataclass(frozen=True)
class PreparedPost:
    platform: str
    title: str
    description: str
    hashtags: tuple[str, ...]
    upstream_title: str
    upstream_description: str
    upstream_tags: tuple[str, ...]
    caption_preview: str
    warnings: tuple[str, ...] = field(default_factory=tuple)

    def as_dict(self) -> dict:
        return {
            "platform": self.platform,
            "title": self.title,
            "description": self.description,
            "hashtags": list(self.hashtags),
            "upstream_title": self.upstream_title,
            "upstream_description": self.upstream_description,
            "upstream_tags": list(self.upstream_tags),
            "caption_preview": self.caption_preview,
            "warnings": list(self.warnings),
        }


def normalize_hashtags(tags: Iterable[str] | str | None) -> list[str]:
    """Return clean hashtags without '#', deduplicated case-insensitively in order.

    A string is split on commas and whitespace. In a list, each item is one tag.
    """
    if tags is None:
        return []
    if isinstance(tags, str):
        raw_items = _SPLIT_RE.split(tags)
    else:
        raw_items = []
        for item in tags:
            if not isinstance(item, str):
                raise ValidationError(f"Hashtag {item!r} must be a string")
            raw_items.append(item)

    result: list[str] = []
    seen: set[str] = set()
    for raw in raw_items:
        tag = raw.strip().lstrip("#").strip()
        if not tag:
            continue
        if _WS_RE.search(tag):
            raise ValidationError(f"Hashtag {raw.strip()!r} contains whitespace; use one word per tag")
        if "#" in tag:
            raise ValidationError(f"Hashtag {raw.strip()!r} contains '#' inside; pass tags separately")
        key = tag.casefold()
        if key in seen:
            continue
        seen.add(key)
        result.append(tag)
    return result


def validate_video_path(path: str, platform: str) -> Path:
    """Check that a local video exists and has an extension the platform accepts."""
    platform = validate_platform(platform)
    if not isinstance(path, str) or not path.strip():
        raise ValidationError("video_path is required")
    raw = path.strip()
    if not (raw.startswith("~") or os.path.isabs(raw)):
        raise ValidationError(
            f"video_path {raw!r} is relative; pass an absolute path (for example "
            "/Users/you/Movies/clip.mp4) because the MCP client working directory is unpredictable"
        )
    resolved = Path(raw).expanduser().resolve()
    if not resolved.exists():
        raise ValidationError(f"Video file not found: {resolved}")
    if not resolved.is_file():
        raise ValidationError(f"Video path is not a file: {resolved}")
    if resolved.stat().st_size == 0:
        raise ValidationError(f"Video file is empty: {resolved}")
    allowed = ALLOWED_EXTENSIONS[platform]
    if resolved.suffix.lower() not in allowed:
        raise ValidationError(
            f"{platform} does not accept {resolved.suffix or 'files without an extension'}; "
            f"allowed: {', '.join(sorted(allowed))}"
        )
    return resolved


def validate_title(title: str | None, platform: str) -> str:
    platform = validate_platform(platform)
    if not isinstance(title, str) or not title.strip():
        raise ValidationError("title is required and must not be blank")
    value = title.strip()
    if platform == "youtube":
        if len(value) > YOUTUBE_TITLE_MAX:
            raise ValidationError(
                f"YouTube titles are limited to {YOUTUBE_TITLE_MAX} characters (got {len(value)})"
            )
        if "<" in value or ">" in value:
            raise ValidationError("YouTube titles must not contain '<' or '>'")
    return value


def _clean_description(description: str | None) -> str:
    if description is None:
        return ""
    if not isinstance(description, str):
        raise ValidationError("description must be a string")
    return description.strip()


def _hashtag_text(tags: Iterable[str]) -> str:
    return " ".join(f"#{t}" for t in tags)


def build_youtube_post(title: str, description: str | None, hashtags: Iterable[str] | str | None) -> PreparedPost:
    clean_title = validate_title(title, "youtube")
    clean_desc = _clean_description(description)
    tags = normalize_hashtags(hashtags)
    visible_tags = list(tags)
    if not any(t.casefold() == "shorts" for t in visible_tags):
        visible_tags.append("Shorts")
    upstream_description = clean_desc + ("\n\n" if clean_desc else "") + _hashtag_text(visible_tags)
    if len(upstream_description) > YOUTUBE_DESCRIPTION_MAX:
        raise ValidationError(
            f"YouTube description with hashtags is {len(upstream_description)} characters; "
            f"the limit is {YOUTUBE_DESCRIPTION_MAX}"
        )
    if "<" in upstream_description or ">" in upstream_description:
        raise ValidationError("YouTube descriptions must not contain '<' or '>'")
    upstream_tags = tuple(t for t in tags if t.casefold() != "shorts")
    warnings: list[str] = []
    if len(",".join(upstream_tags)) > YOUTUBE_TAGS_FIELD_MAX:
        warnings.append(
            f"YouTube tag field is limited to {YOUTUBE_TAGS_FIELD_MAX} characters; upstream truncates the rest"
        )
    return PreparedPost(
        platform="youtube",
        title=clean_title,
        description=clean_desc,
        hashtags=tuple(tags),
        upstream_title=clean_title,
        upstream_description=upstream_description,
        upstream_tags=upstream_tags,
        caption_preview=f"{clean_title}\n\n{upstream_description}",
        warnings=tuple(warnings),
    )


def build_instagram_post(title: str, description: str | None, hashtags: Iterable[str] | str | None) -> PreparedPost:
    clean_title = validate_title(title, "instagram")
    clean_desc = _clean_description(description)
    tags = normalize_hashtags(hashtags)
    if len(tags) > INSTAGRAM_HASHTAG_MAX:
        raise ValidationError(
            f"Instagram allows at most {INSTAGRAM_HASHTAG_MAX} hashtags (got {len(tags)})"
        )
    # Same construction as upstream InstagramUploader._caption.
    caption = "\n\n".join(part for part in (clean_title, clean_desc, _hashtag_text(tags)) if part)
    if len(caption) > INSTAGRAM_CAPTION_MAX:
        raise ValidationError(
            f"Instagram caption is {len(caption)} characters; the limit is {INSTAGRAM_CAPTION_MAX}"
        )
    return PreparedPost(
        platform="instagram",
        title=clean_title,
        description=clean_desc,
        hashtags=tuple(tags),
        upstream_title=clean_title,
        upstream_description=clean_desc,
        upstream_tags=tuple(tags),
        caption_preview=caption,
    )


def build_tiktok_post(title: str, description: str | None, hashtags: Iterable[str] | str | None) -> PreparedPost:
    clean_title = validate_title(title, "tiktok")
    clean_desc = _clean_description(description)
    tags = normalize_hashtags(hashtags)
    # TiktokVideo has no description field: upstream types the title, then '#tag ' per tag.
    upstream_title = clean_title + (f"\n\n{clean_desc}" if clean_desc else "")
    caption = upstream_title + (f" {_hashtag_text(tags)}" if tags else "")
    if len(caption) > TIKTOK_CAPTION_MAX:
        raise ValidationError(
            f"TikTok caption is {len(caption)} characters; the limit is {TIKTOK_CAPTION_MAX}"
        )
    return PreparedPost(
        platform="tiktok",
        title=clean_title,
        description=clean_desc,
        hashtags=tuple(tags),
        upstream_title=upstream_title,
        upstream_description="",
        upstream_tags=tuple(tags),
        caption_preview=caption,
    )


_BUILDERS = {
    "youtube": build_youtube_post,
    "instagram": build_instagram_post,
    "tiktok": build_tiktok_post,
}


def probe_video(path: Path) -> dict | None:
    """Return {'width', 'height', 'duration'} via ffprobe, or None if unavailable."""
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return None
    try:
        proc = subprocess.run(
            [
                ffprobe, "-v", "error", "-select_streams", "v:0",
                "-show_entries", "stream=width,height:format=duration",
                "-of", "json", str(path),
            ],
            capture_output=True, text=True, timeout=30, check=False,
        )
        if proc.returncode != 0:
            return None
        data = json.loads(proc.stdout or "{}")
        stream = (data.get("streams") or [{}])[0]
        width, height = int(stream["width"]), int(stream["height"])
        duration = float(data.get("format", {}).get("duration", 0) or 0)
        return {"width": width, "height": height, "duration": duration}
    except (OSError, ValueError, KeyError, IndexError, TypeError, subprocess.SubprocessError):
        return None


def shorts_warnings(path: Path) -> list[str]:
    info = probe_video(path)
    if info is None:
        return []
    warnings: list[str] = []
    if info["width"] > info["height"]:
        warnings.append(
            f"Video is landscape ({info['width']}x{info['height']}); YouTube may not treat it as a Short"
        )
    if info["duration"] > YOUTUBE_SHORTS_MAX_SEC:
        warnings.append(
            f"Video is {info['duration']:.0f} s long; YouTube Shorts must be {YOUTUBE_SHORTS_MAX_SEC} s or shorter"
        )
    return warnings


def prepare_post(
    platform: str,
    *,
    title: str,
    description: str | None = None,
    hashtags: Iterable[str] | str | None = None,
    video_path: Path | None = None,
) -> PreparedPost:
    """Validate text inputs and build the upstream arguments for one platform."""
    platform = validate_platform(platform)
    post = _BUILDERS[platform](title, description, hashtags)
    if platform == "youtube" and video_path is not None:
        extra = shorts_warnings(video_path)
        if extra:
            post = PreparedPost(**{**post.__dict__, "warnings": post.warnings + tuple(extra)})
    return post

"""Runtime settings and the local data home.

Pure standard library: this module must import without any third-party package.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

PLATFORMS: tuple[str, ...] = ("youtube", "instagram", "tiktok")
DEFAULT_ACCOUNT = "default"
DEFAULT_HOME = "~/.social-upload-mcp"
DEFAULT_CHROME_PATH = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
DEFAULT_UPLOAD_TIMEOUT_SEC = 1500

# src/social_upload_mcp/config.py -> parents[2] is the repository root.
REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_UPSTREAM_DIR = REPO_ROOT / "vendor" / "social-auto-upload"

HOME_SUBDIRS: tuple[str, ...] = (
    "sessions",
    "submissions",
    "artifacts",
    "logs",
    "cookies",
    # Upstream uploader/youtube_uploader/__init__.py and uploader/tk_uploader/__init__.py
    # create these without parents=True, so they must exist beforehand.
    "cookies/youtube_uploader",
    "cookies/tk_uploader",
)

_ACCOUNT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_TRUE_VALUES = ("1", "true", "yes")


@dataclass(frozen=True)
class Settings:
    home: Path
    upstream_dir: Path
    headless: bool
    upload_timeout_sec: int
    chrome_path: str | None
    youtube_proxy: str | None
    instagram_proxy: str | None

    def as_dict(self) -> dict:
        return {
            "home": str(self.home),
            "upstream_dir": str(self.upstream_dir),
            "headless": self.headless,
            "upload_timeout_sec": self.upload_timeout_sec,
            "chrome_path": self.chrome_path,
            "youtube_proxy": self.youtube_proxy,
            "instagram_proxy": self.instagram_proxy,
        }


def _non_empty(env: Mapping[str, str], key: str) -> str | None:
    value = env.get(key, "").strip()
    return value or None


def load_settings(env: Mapping[str, str] | None = None) -> Settings:
    """Build Settings from environment variables (defaults to os.environ)."""
    if env is None:
        env = os.environ

    home = Path(env.get("SOCIAL_UPLOAD_HOME") or DEFAULT_HOME).expanduser().resolve()

    upstream_raw = _non_empty(env, "SOCIAL_AUTO_UPLOAD_DIR")
    upstream_dir = (
        Path(upstream_raw).expanduser().resolve() if upstream_raw else DEFAULT_UPSTREAM_DIR
    )

    headless = env.get("SOCIAL_UPLOAD_HEADLESS", "0").strip().lower() in _TRUE_VALUES

    timeout_raw = env.get("SOCIAL_UPLOAD_TIMEOUT_SEC", str(DEFAULT_UPLOAD_TIMEOUT_SEC))
    try:
        upload_timeout_sec = int(timeout_raw)
    except ValueError as exc:
        raise ValueError(
            f"SOCIAL_UPLOAD_TIMEOUT_SEC must be an integer number of seconds, got {timeout_raw!r}"
        ) from exc
    if upload_timeout_sec <= 0:
        raise ValueError("SOCIAL_UPLOAD_TIMEOUT_SEC must be greater than 0")

    chrome_path = _non_empty(env, "SOCIAL_UPLOAD_CHROME_PATH")
    if chrome_path is None and Path(DEFAULT_CHROME_PATH).exists():
        chrome_path = DEFAULT_CHROME_PATH

    return Settings(
        home=home,
        upstream_dir=upstream_dir,
        headless=headless,
        upload_timeout_sec=upload_timeout_sec,
        chrome_path=chrome_path,
        youtube_proxy=_non_empty(env, "SOCIAL_UPLOAD_YT_PROXY"),
        instagram_proxy=_non_empty(env, "SOCIAL_UPLOAD_INSTAGRAM_PROXY"),
    )


def ensure_home(settings: Settings) -> Path:
    """Create the data home (mode 0700) and its subdirectories. Idempotent."""
    home = settings.home
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(home, 0o700)
    for name in HOME_SUBDIRS:
        sub = home / name
        sub.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(home / "sessions", 0o700)
    return home


def validate_platform(platform: str) -> str:
    value = (platform or "").strip().lower()
    if value not in PLATFORMS:
        raise ValueError(f"Unsupported platform {platform!r}. Use one of: {', '.join(PLATFORMS)}")
    return value


def validate_account_name(name: str | None) -> str:
    """Return a safe account name. Rejects anything that could escape the sessions dir."""
    if name is None:
        return DEFAULT_ACCOUNT
    if not isinstance(name, str) or not _ACCOUNT_RE.fullmatch(name):
        raise ValueError(
            f"Invalid account name {name!r}: use 1-64 characters from A-Z a-z 0-9 _ . - "
            "starting with a letter or digit"
        )
    return name

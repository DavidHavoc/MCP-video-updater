"""Shared helpers for the unittest suite (stdlib only)."""

from __future__ import annotations

import shutil
import tempfile
import uuid
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
FALLBACK_TMP = REPO_ROOT / ".local" / "test-tmp"


class TempDir:
    """Temporary directory that falls back to a gitignored repo dir if the system tmp is not writable."""

    def __init__(self) -> None:
        self.path: Path | None = None

    def __enter__(self) -> Path:
        try:
            self.path = Path(tempfile.mkdtemp(prefix="sum-test-")).resolve()
        except OSError:
            FALLBACK_TMP.mkdir(parents=True, exist_ok=True)
            self.path = (FALLBACK_TMP / f"sum-test-{uuid.uuid4().hex}").resolve()
            self.path.mkdir()
        return self.path

    def __exit__(self, *exc) -> None:
        if self.path is not None:
            shutil.rmtree(self.path, ignore_errors=True)


FAKE_UPSTREAM_FILES: dict[str, str] = {
    "uploader/__init__.py": (
        "from pathlib import Path\n"
        "from conf import BASE_DIR\n"
        "Path(BASE_DIR / 'cookies').mkdir(exist_ok=True)\n"
    ),
    "uploader/youtube_uploader/__init__.py": (
        "from pathlib import Path\n"
        "from conf import BASE_DIR\n"
        "Path(BASE_DIR / 'cookies' / 'youtube_uploader').mkdir(exist_ok=True)\n"
    ),
    "uploader/youtube_uploader/main.py": (
        "import json\n"
        "from utils.log import youtube_logger\n"
        "CALLS = []\n"
        "async def cookie_auth(account_file):\n"
        "    CALLS.append(('cookie_auth', account_file))\n"
        "    print('youtube cookie_auth stdout noise')\n"
        "    return json.load(open(account_file)).get('fake_valid', False)\n"
        "async def youtube_setup(account_file, handle=False, return_detail=False, headless=False):\n"
        "    CALLS.append(('youtube_setup', account_file, handle, return_detail, headless))\n"
        "    print('youtube_setup stdout noise')\n"
        "    open(account_file, 'w').write(json.dumps({'cookies': [], 'fake_valid': True}))\n"
        "    return {'success': True, 'status': 'logged_in', 'message': 'ok', 'account_file': account_file}\n"
    ),
    "uploader/tk_uploader/__init__.py": (
        "from pathlib import Path\n"
        "from conf import BASE_DIR\n"
        "Path(BASE_DIR / 'cookies' / 'tk_uploader').mkdir(exist_ok=True)\n"
    ),
    "uploader/tk_uploader/main_chrome.py": (
        "import json\n"
        "from conf import LOCAL_CHROME_PATH, LOCAL_CHROME_HEADLESS\n"
        "from utils.log import tiktok_logger\n"
        "CALLS = []\n"
        "async def cookie_auth(account_file):\n"
        "    CALLS.append(('cookie_auth', account_file))\n"
        "    return json.load(open(account_file)).get('fake_valid', False)\n"
    ),
    "uploader/meta_uploader/__init__.py": "",
    "uploader/meta_uploader/insgraph_uploader/__init__.py": "",
    "uploader/meta_uploader/insgraph_uploader/main.py": (
        "import json\n"
        "CALLS = []\n"
        "async def instagram_cookie_auth(account_file, *, proxy=None):\n"
        "    CALLS.append(('instagram_cookie_auth', account_file, proxy))\n"
        "    return json.load(open(account_file)).get('fake_valid', False)\n"
    ),
    "utils/__init__.py": "",
    "utils/log.py": (
        "import sys\n"
        "from conf import BASE_DIR\n"
        "print('upstream log import noise on stdout')\n"
        "sys.stdout.write('more noise\\n')\n"
        "class _Logger:\n"
        "    def __getattr__(self, name):\n"
        "        return lambda *a, **k: print(name, *a)\n"
        "youtube_logger = tiktok_logger = _Logger()\n"
    ),
    "utils/base_social_media.py": (
        "from pathlib import Path\n"
        "from conf import BASE_DIR\n"
        "async def set_init_script(context):\n"
        "    await context.add_init_script(path=Path(BASE_DIR / 'utils/stealth.min.js'))\n"
        "    return context\n"
    ),
    "utils/stealth.min.js": "// fake stealth script\n",
}


def write_fake_upstream(root: Path) -> Path:
    for rel, content in FAKE_UPSTREAM_FILES.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    return root


def purge_upstream_modules() -> None:
    """Remove fake upstream modules and the injected conf from sys.modules."""
    import sys

    from social_upload_mcp import upstream

    for name in list(sys.modules):
        if name in ("uploader", "utils") or name.startswith(("uploader.", "utils.")):
            del sys.modules[name]
    upstream.reset_upstream_state()
    sys.modules.pop("conf", None)


def env_for(home: Path, upstream: Path | None = None, **extra: str) -> dict[str, str]:
    env = {"SOCIAL_UPLOAD_HOME": str(home)}
    if upstream is not None:
        env["SOCIAL_AUTO_UPLOAD_DIR"] = str(upstream)
    env.update(extra)
    return env

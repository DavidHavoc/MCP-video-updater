"""Fake upstream social-auto-upload modules for offline adapter tests.

``FakeUpstream`` installs fake modules into sys.modules for the upstream
package names the adapters import and patches ``upstream.import_upstream`` /
``upstream.prepare_upstream`` so no real upstream checkout, Playwright or
browser is needed. The fakes mirror the upstream control flow that the
adapters hook:

* YouTube: ``YouTubeVideo.main()`` calls the module-global
  ``set_init_script(context)`` and later ``_click_if_present(page,
  '#done-button', 15000)``, both looked up on the module at call time.
* TikTok: ``TiktokVideo.upload()`` calls ``detect_upload_status``,
  ``click_publish`` and ``get_last_video_id``; the base ``click_publish``
  re-clicks Post in a loop like upstream does.
* Instagram: ``InstagramUploader.upload()`` writes the result file statuses
  like upstream and either returns a published dict or raises.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import os
import sys
import types
from dataclasses import dataclass, field
from pathlib import Path
from unittest import mock

from social_upload_mcp import config, upstream
from support import TempDir, env_for

MODULE_NAMES = (
    "conf",
    "uploader",
    "uploader.youtube_uploader",
    "uploader.youtube_uploader.main",
    "uploader.tk_uploader",
    "uploader.tk_uploader.main_chrome",
    "uploader.meta_uploader",
    "uploader.meta_uploader.insgraph_uploader",
    "uploader.meta_uploader.insgraph_uploader.main",
)

FOREVER = 3600


# ---------------------------------------------------------------------------
# YouTube


@dataclass
class YouTubeScenario:
    done_result: bool = True
    createvideo_id: str | None = None
    dialog_href: str | None = None
    log_url: str | None = None
    login_expired: bool = False
    raise_before_done: BaseException | None = None
    raise_after_done: BaseException | None = None
    hang_before_done: bool = False
    hang_after_done: bool = False


class FakeResponse:
    def __init__(self, url: str, payload: object) -> None:
        self.url = url
        self._payload = payload

    async def json(self):
        return self._payload


class FakeContext:
    def __init__(self) -> None:
        self.handlers: dict[str, list] = {}
        self.init_scripts = 0

    def on(self, event: str, handler) -> None:
        self.handlers.setdefault(event, []).append(handler)

    def emit(self, event: str, arg) -> None:
        for handler in list(self.handlers.get(event, [])):
            handler(arg)


class FakeYouTubeLocator:
    def __init__(self, page: "FakeYouTubePage", selector: str) -> None:
        self.page = page
        self.selector = selector

    @property
    def first(self) -> "FakeYouTubeLocator":
        return self

    async def wait_for(self, state: str = "visible", timeout: float | None = None) -> None:
        if "youtu.be" in self.selector and self.page.dialog_open and self.page.scenario.dialog_href:
            return
        raise TimeoutError(f"fake: {self.selector} not visible")

    async def get_attribute(self, name: str):
        return self.page.scenario.dialog_href if name == "href" else None

    async def count(self) -> int:
        return 1

    async def click(self) -> None:
        self.page.clicks.append(self.selector)


class FakeYouTubePage:
    def __init__(self, scenario: YouTubeScenario) -> None:
        self.scenario = scenario
        self.url = "https://www.youtube.com/upload"
        self.clicks: list[str] = []
        self.dialog_open = False

    def locator(self, selector: str) -> FakeYouTubeLocator:
        return FakeYouTubeLocator(self, selector)


def build_youtube_module(scenario: YouTubeScenario) -> types.ModuleType:
    mod = types.ModuleType("uploader.youtube_uploader.main")
    mod.SCENARIO = scenario
    mod.INSTANCES = []
    mod.PAGES = []
    mod.LOGS = []

    async def set_init_script(context):
        context.init_scripts += 1
        return context

    async def _click_if_present(page, selector, timeout=4000):
        page.clicks.append(selector)
        if selector == "#done-button":
            if mod.SCENARIO.done_result:
                page.dialog_open = True
            return mod.SCENARIO.done_result
        return True

    class YouTubeVideo:
        def __init__(self, title, file_path, tags, account_file, *, description="", thumbnail_path=None,
                     playlist=None, visibility="public", debug=False, headless=False):
            self.title = title
            self.file_path = file_path
            self.tags = tags
            self.account_file = account_file
            self.description = description
            self.visibility = visibility
            self.debug = debug
            self.headless = headless
            mod.INSTANCES.append(self)

        async def main(self):
            sc = mod.SCENARIO
            context = await mod.set_init_script(FakeContext())  # module global, looked up now
            page = FakeYouTubePage(sc)
            mod.PAGES.append(page)
            if sc.login_expired:
                raise RuntimeError("YouTube 登录态失效，请重新执行 login")
            context.emit("response", FakeResponse("https://studio.youtube.com/youtubei/v1/other", {"videoId": "zzzzzzzzzzz"}))
            if sc.createvideo_id:
                context.emit("response", FakeResponse(
                    "https://studio.youtube.com/youtubei/v1/upload/createvideo?alt=json",
                    {"videoId": sc.createvideo_id, "contents": {}},
                ))
            await mod._click_if_present(page, "#next-button", 6000)
            if sc.hang_before_done:
                await asyncio.sleep(FOREVER)
            if sc.raise_before_done is not None:
                raise sc.raise_before_done
            if await mod._click_if_present(page, "#done-button", 15000):
                if sc.hang_after_done:
                    await asyncio.sleep(FOREVER)
                await mod._click_if_present(page, "ytcp-button:has-text('Close')", 8000)
            if sc.raise_after_done is not None:
                raise sc.raise_after_done

    mod.set_init_script = set_init_script
    mod._click_if_present = _click_if_present
    mod.YouTubeVideo = YouTubeVideo
    mod.ORIGINAL_SET_INIT_SCRIPT = set_init_script
    mod.ORIGINAL_CLICK_IF_PRESENT = _click_if_present
    return mod


# ---------------------------------------------------------------------------
# TikTok

TK_CONTENT_URL = "https://www.tiktok.com/tiktokstudio/content"


@dataclass
class TikTokScenario:
    redirect_after_post_clicks: int | None = 1  # None: never redirect after Post
    post_now_modal: bool = False  # the first Post click opens "Continue to post?"
    redirect_after_post_now: bool = True
    rows: list[tuple[str, str]] = field(default_factory=list)
    fail_before_post: BaseException | None = None
    upload_hang: bool = False
    post_button_enabled: bool = True
    raise_after_publish: BaseException | None = None


class FakeTikTokLocator:
    def __init__(self, page: "FakeTikTokPage", selector: str, index: int | None = None) -> None:
        self.page = page
        self.selector = selector
        self.index = index

    @property
    def kind(self) -> str:
        if "Post now" in self.selector:
            return "post_now"
        if "PostInfoCell" in self.selector and self.selector.endswith(" a"):
            return "row_link"
        if "PostInfoCell" in self.selector:
            return "row"
        if "div.button-group" in self.selector:
            return "post"
        return "other"

    def nth(self, index: int) -> "FakeTikTokLocator":
        return FakeTikTokLocator(self.page, self.selector, index)

    @property
    def first(self) -> "FakeTikTokLocator":
        return self.nth(0)

    async def count(self) -> int:
        kind = self.kind
        if kind == "post_now":
            return 1 if self.page.modal_visible else 0
        if kind in ("row", "row_link"):
            return len(self.page.scenario.rows) if self.page.on_content_page else 0
        return 1

    async def wait_for(self, state: str = "visible", timeout: float | None = None) -> None:
        return None

    async def is_enabled(self) -> bool:
        return self.page.scenario.post_button_enabled

    async def is_visible(self) -> bool:
        if self.kind == "post_now":
            return self.page.modal_visible
        return True

    async def click(self) -> None:
        page, sc = self.page, self.page.scenario
        if self.kind == "post":
            page.post_clicks += 1
            if sc.post_now_modal and page.post_clicks == 1:
                page.modal_visible = True
            elif sc.redirect_after_post_clicks is not None and page.post_clicks >= sc.redirect_after_post_clicks:
                page.url = TK_CONTENT_URL
        elif self.kind == "post_now":
            page.post_now_clicks += 1
            page.modal_visible = False
            if sc.redirect_after_post_now:
                page.url = TK_CONTENT_URL

    async def get_attribute(self, name: str):
        return self.page.scenario.rows[self.index or 0][0]

    async def inner_text(self) -> str:
        return self.page.scenario.rows[self.index or 0][1]


class FakeTikTokPage:
    def __init__(self, scenario: TikTokScenario) -> None:
        self.scenario = scenario
        self.url = "https://www.tiktok.com/tiktokstudio/upload"
        self.post_clicks = 0
        self.post_now_clicks = 0
        self.modal_visible = False
        self.upload_checked = False

    @property
    def on_content_page(self) -> bool:
        return self.url.startswith(TK_CONTENT_URL)

    def locator(self, selector: str) -> FakeTikTokLocator:
        return FakeTikTokLocator(self, selector)

    async def wait_for_selector(self, selector: str, timeout: float | None = None) -> None:
        if self.on_content_page and self.scenario.rows:
            return
        raise TimeoutError(f"fake: {selector} not found")


def build_tiktok_module(scenario: TikTokScenario) -> types.ModuleType:
    mod = types.ModuleType("uploader.tk_uploader.main_chrome")
    mod.SCENARIO = scenario
    mod.INSTANCES = []
    mod.PAGES = []
    mod.LOGGED_VIDEO_IDS = []

    class TiktokVideo:
        def __init__(self, title, file_path, tags, publish_date, account_file, thumbnail_path=None):
            self.title = title
            self.file_path = file_path
            self.tags = tags
            self.publish_date = publish_date
            self.account_file = account_file
            self.thumbnail_path = thumbnail_path
            self.local_executable_path = "conf-chrome-path"
            self.headless = True
            self.locator_base = None
            mod.INSTANCES.append(self)

        async def detect_upload_status(self, page):
            if mod.SCENARIO.upload_hang:
                await asyncio.sleep(FOREVER)
            page.upload_checked = True

        async def click_publish(self, page):
            # Mirrors the upstream loop: re-clicks Post until TikTok redirects.
            while True:
                await self.locator_base.locator("div.button-group button").nth(0).click()
                if page.url.startswith(TK_CONTENT_URL):
                    break
                await asyncio.sleep(0.01)

        async def get_last_video_id(self, page):
            await page.wait_for_selector('div[data-tt="components_PostTable_Container"]')
            return None

        async def upload(self, playwright):
            sc = mod.SCENARIO
            page = FakeTikTokPage(sc)
            mod.PAGES.append(page)
            if sc.fail_before_post is not None:
                raise sc.fail_before_post
            self.locator_base = page  # choose_base_locator: page.locator('body') equivalent
            await self.detect_upload_status(page)
            await self.click_publish(page)
            mod.LOGGED_VIDEO_IDS.append(await self.get_last_video_id(page))
            if sc.raise_after_publish is not None:
                raise sc.raise_after_publish

        async def main(self):
            await self.upload(None)

    mod.TiktokVideo = TiktokVideo
    return mod


# ---------------------------------------------------------------------------
# Instagram


@dataclass
class InstagramScenario:
    # published | not_submitted | submission_unknown | processing_hang | save_session_fail | init_error
    mode: str = "published"
    code: str = "C0deXYZ"


def build_instagram_module(scenario: InstagramScenario) -> types.ModuleType:
    mod = types.ModuleType("uploader.meta_uploader.insgraph_uploader.main")
    mod.SCENARIO = scenario
    mod.INSTANCES = []

    class InstagramUploader:
        def __init__(self, account_file, *, title, description="", tags=None, video_file=None,
                     image_files=None, thumbnail=None, proxy=None, headless=False, result_file=None):
            if mod.SCENARIO.mode == "init_error":
                raise ValueError("Instagram 配文（标题、正文、标签合计）不能超过 2200 字符")
            self.account_file = Path(account_file)
            self.title = title
            self.description = description
            self.tags = tags
            self.video_file = video_file
            self.proxy = proxy
            self.headless = headless
            self.result_file = Path(result_file)
            self.upload_calls = 0
            self.share_clicks = 0
            self.cwd_during_upload = None
            mod.INSTANCES.append(self)

        def _write(self, result):
            self.result_file.parent.mkdir(parents=True, exist_ok=True)
            self.result_file.write_text(json.dumps(result), encoding="utf-8")

        def _fail(self, result, stage, error):
            folder = Path(".local/instagram-errors") / "fakeevidence"
            folder.mkdir(parents=True, exist_ok=True)
            result.update(stage=stage, error=error, evidence_dir=str(folder))
            self._write(result)
            raise RuntimeError(f"Instagram {stage} 未完成；结果记录: {self.result_file}；原因: {error}")

        async def upload(self):
            self.upload_calls += 1
            self.cwd_during_upload = os.getcwd()
            sc = mod.SCENARIO
            result = {"platform": "instagram", "title": self.title, "status": "not_submitted"}
            if sc.mode == "not_submitted":
                self._fail(result, "identity", "Instagram 未登录，请执行 sau instagram login")
            result.update(user_id="42", username="me", status="submission_unknown")
            self._write(result)
            self.share_clicks += 1
            if sc.mode == "submission_unknown":
                self._fail(result, "publish", "Instagram 已提交，但等待最终作品创建响应超时")
            if sc.mode == "processing_hang":
                result["status"] = "processing"
                self._write(result)
                await asyncio.sleep(FOREVER)
            result.update(status="published", content_id="999_42", post_id=sc.code,
                          post_url=f"https://www.instagram.com/reel/{sc.code}/")
            self._write(result)
            if sc.mode == "save_session_fail":
                self._fail(result, "save_session", "disk full")
            return result

    mod.InstagramUploader = InstagramUploader
    return mod


# ---------------------------------------------------------------------------


class FakeUpstream:
    """Install fake upstream modules and patch the upstream bridge for one test."""

    def __init__(self) -> None:
        self.youtube = YouTubeScenario()
        self.tiktok = TikTokScenario()
        self.instagram = InstagramScenario()
        self.imports: list[str] = []
        self._saved: dict[str, types.ModuleType | None] = {}
        self._patches: list = []

    def _import(self, module_name: str, settings) -> types.ModuleType:
        self.imports.append(module_name)
        return sys.modules[module_name]

    def __enter__(self) -> "FakeUpstream":
        self._saved = {name: sys.modules.get(name) for name in MODULE_NAMES}
        modules = {name: types.ModuleType(name) for name in MODULE_NAMES}
        modules["uploader.youtube_uploader.main"] = build_youtube_module(self.youtube)
        modules["uploader.tk_uploader.main_chrome"] = build_tiktok_module(self.tiktok)
        modules["uploader.meta_uploader.insgraph_uploader.main"] = build_instagram_module(self.instagram)
        sys.modules.update(modules)
        self.modules = modules
        self._patches = [
            mock.patch.object(upstream, "import_upstream", side_effect=self._import),
            mock.patch.object(upstream, "prepare_upstream", return_value=None),
        ]
        for patch in self._patches:
            patch.start()
        return self

    def __exit__(self, *exc) -> None:
        for patch in reversed(self._patches):
            patch.stop()
        for name, module in self._saved.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module

    @property
    def youtube_module(self) -> types.ModuleType:
        return self.modules["uploader.youtube_uploader.main"]

    @property
    def tiktok_module(self) -> types.ModuleType:
        return self.modules["uploader.tk_uploader.main_chrome"]

    @property
    def instagram_module(self) -> types.ModuleType:
        return self.modules["uploader.meta_uploader.insgraph_uploader.main"]


class PublishEnv:
    """Temp data home with sessions for every platform and helpers to create videos."""

    def __init__(self, timeout_sec: float = 30) -> None:
        self._tmp = TempDir()
        self.timeout_sec = timeout_sec

    def __enter__(self) -> "PublishEnv":
        self.root = self._tmp.__enter__()
        settings = config.load_settings(env_for(self.root / "home", self.root / "no-upstream"))
        self.settings = dataclasses.replace(settings, upload_timeout_sec=self.timeout_sec, chrome_path="/fake/chrome")
        config.ensure_home(self.settings)
        for platform in config.PLATFORMS:
            self.write_session(platform, "default")
        return self

    def __exit__(self, *exc) -> None:
        self._tmp.__exit__(*exc)

    def with_timeout(self, seconds: float):
        self.settings = dataclasses.replace(self.settings, upload_timeout_sec=seconds)
        return self.settings

    def write_session(self, platform: str, account: str) -> Path:
        path = self.settings.home / "sessions" / platform / f"{account}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"cookies": [{"name": "secret-cookie", "value": "s3cr3t"}], "origins": []}))
        os.chmod(path, 0o600)
        return path

    def video(self, name: str = "clip.mp4", content: bytes = b"fake video bytes") -> str:
        path = self.root / "videos" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return str(path)

    def journal_files(self) -> list[Path]:
        return sorted((self.settings.home / "submissions").glob("*.json"))

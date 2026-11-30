import asyncio
import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout

from social_upload_mcp import publisher
from social_upload_mcp.platforms import youtube
from fakes import FakeUpstream, PublishEnv

VIDEO_ID = "AbCdEfGh_-1"
OTHER_ID = "ZyXwVuTs987"


class YouTubeAdapterTestCase(unittest.TestCase):
    def setUp(self):
        self._env = PublishEnv()
        self.env = self._env.__enter__()
        self._fake = FakeUpstream()
        self.fake = self._fake.__enter__()
        self.scenario = self.fake.youtube
        self.video = self.env.video()

    def tearDown(self):
        self._fake.__exit__(None, None, None)
        self._env.__exit__(None, None, None)

    def publish(self, **kwargs):
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            result = asyncio.run(publisher.publish(
                self.env.settings, "youtube", "default", self.video, "My Short",
                description=kwargs.pop("description", "About it"), hashtags=["fun", "cats"], **kwargs,
            ))
        self.assertEqual(out.getvalue(), "")
        json.dumps(result)
        return result

    @property
    def module(self):
        return self.fake.youtube_module

    def done_clicks(self):
        return sum(page.clicks.count("#done-button") for page in self.module.PAGES)

    def assert_globals_restored(self):
        self.assertIs(self.module.set_init_script, self.module.ORIGINAL_SET_INIT_SCRIPT)
        self.assertIs(self.module._click_if_present, self.module.ORIGINAL_CLICK_IF_PRESENT)


class YouTubeOutcomeTests(YouTubeAdapterTestCase):
    def test_dialog_link_published(self):
        self.scenario.dialog_href = f"https://youtu.be/{VIDEO_ID}"
        result = self.publish()
        self.assertEqual(result["status"], "published", result["message"])
        self.assertEqual(result["post_url"], f"https://www.youtube.com/shorts/{VIDEO_ID}")
        self.assertEqual(result["post_id"], VIDEO_ID)
        self.assertIn("'Video published' dialog", result["verification"]["method"])
        self.assertIn("publish dialog link", result["verification"]["method"])
        self.assertEqual(self.done_clicks(), 1)
        self.assert_globals_restored()
        self.assertEqual(self.fake.imports, ["uploader.youtube_uploader.main"])

    def test_published_dialog_with_createvideo_id_published(self):
        self.scenario.createvideo_id = VIDEO_ID
        result = self.publish()
        self.assertEqual(result["status"], "published", result["message"])
        self.assertEqual(result["post_url"], f"https://www.youtube.com/shorts/{VIDEO_ID}")
        self.assertIn("createvideo response", result["verification"]["method"])
        self.assertIn("YouTube Studio 'Video published' dialog appeared", result["verification"]["evidence"])
        self.assertNotIn("zzzzzzzzzzz", json.dumps(result))  # other youtubei responses ignored

    def test_createvideo_id_without_published_dialog_unconfirmed(self):
        # The createvideo id exists from the start of the upload, so it is not confirmation.
        self.scenario.createvideo_id = VIDEO_ID
        self.scenario.published_dialog = False
        result = self.publish()
        self.assertEqual(result["status"], "unconfirmed", result["message"])
        self.assertFalse(result["retry_safe"])
        self.assertIsNone(result["post_url"])
        self.assertEqual(result["post_id"], VIDEO_ID)
        self.assertIn("'Video published' dialog did not appear", result["message"])
        self.assertIn(f"https://studio.youtube.com/video/{VIDEO_ID}/edit", result["message"])
        self.assertEqual(self.done_clicks(), 1)
        self.assert_globals_restored()

    def test_side_panel_link_before_publish_is_not_confirmation(self):
        # The upload dialog shows a video link before Publish; without the published dialog
        # that link must not turn the click into 'published'.
        self.scenario.side_panel_href = f"https://youtu.be/{VIDEO_ID}"
        self.scenario.published_dialog = False
        result = self.publish()
        self.assertEqual(result["status"], "unconfirmed", result["message"])
        self.assertIsNone(result["post_url"])
        self.assertNotIn("publish dialog link", json.dumps(result["verification"]))
        self.assertEqual(self.done_clicks(), 1)

    def test_side_panel_link_ignored_when_dialog_has_link(self):
        self.scenario.side_panel_href = f"https://youtu.be/{OTHER_ID}"
        self.scenario.dialog_href = f"https://youtu.be/{VIDEO_ID}"
        result = self.publish()
        self.assertEqual(result["status"], "published", result["message"])
        self.assertEqual(result["post_id"], VIDEO_ID)
        self.assertNotIn(OTHER_ID, json.dumps(result))

    def test_error_after_click_without_published_dialog_unconfirmed(self):
        self.scenario.createvideo_id = VIDEO_ID
        self.scenario.published_dialog = False
        self.scenario.raise_after_done = RuntimeError("browser crashed")
        result = self.publish()
        self.assertEqual(result["status"], "unconfirmed")
        self.assertIsNone(result["post_url"])
        self.assert_globals_restored()

    def test_both_sources_agree(self):
        self.scenario.createvideo_id = VIDEO_ID
        self.scenario.dialog_href = f"https://www.youtube.com/shorts/{VIDEO_ID}"
        result = self.publish()
        self.assertIn("publish dialog link and createvideo response", result["verification"]["method"])

    def test_conflicting_sources_prefer_dialog(self):
        self.scenario.createvideo_id = OTHER_ID
        self.scenario.dialog_href = f"https://www.youtube.com/watch?v={VIDEO_ID}"
        result = self.publish()
        self.assertEqual(result["post_id"], VIDEO_ID)
        self.assertTrue(any("different video id" in e for e in result["verification"]["evidence"]))

    def test_done_without_id_unconfirmed(self):
        result = self.publish()
        self.assertEqual(result["status"], "unconfirmed")
        self.assertFalse(result["retry_safe"])
        self.assertIsNone(result["post_url"])
        self.assertEqual(self.done_clicks(), 1)
        self.assert_globals_restored()

    def test_done_false_unconfirmed(self):
        self.scenario.done_result = False
        self.scenario.createvideo_id = VIDEO_ID
        result = self.publish()
        self.assertEqual(result["status"], "unconfirmed")
        self.assertFalse(result["retry_safe"])
        self.assertIn("private draft", result["message"])
        self.assertEqual(self.done_clicks(), 1)
        self.assert_globals_restored()

    def test_failure_before_done_failed(self):
        self.scenario.raise_before_done = RuntimeError("title box missing")
        result = self.publish()
        self.assertEqual(result["status"], "failed")
        self.assertTrue(result["retry_safe"])
        self.assertFalse(result["submitted"])
        self.assertIn("private draft may remain", result["message"])
        self.assertEqual(self.done_clicks(), 0)
        self.assert_globals_restored()

    def test_login_expired_failed_with_login_hint(self):
        self.scenario.login_expired = True
        result = self.publish()
        self.assertEqual(result["status"], "failed")
        self.assertIn("social-upload login youtube --account default", result["message"])
        self.assert_globals_restored()

    def test_error_after_confirmed_publish_still_published(self):
        self.scenario.dialog_href = f"https://youtu.be/{VIDEO_ID}"
        self.scenario.raise_after_done = RuntimeError("browser close failed")
        result = self.publish()
        self.assertEqual(result["status"], "published")
        self.assertTrue(any("upstream raised after" in e for e in result["verification"]["evidence"]))
        self.assert_globals_restored()

    def test_error_after_done_without_id_unconfirmed(self):
        self.scenario.raise_after_done = RuntimeError("crash")
        result = self.publish()
        self.assertEqual(result["status"], "unconfirmed")
        self.assert_globals_restored()

    def test_upstream_arguments(self):
        self.scenario.dialog_href = f"https://youtu.be/{VIDEO_ID}"
        self.publish(headless=True)
        app = self.module.INSTANCES[0]
        self.assertEqual(app.title, "My Short")
        self.assertEqual(app.tags, ["fun", "cats"])
        self.assertEqual(app.description, "About it\n\n#fun #cats #Shorts")
        self.assertEqual(app.visibility, "public")
        self.assertFalse(app.debug)
        self.assertTrue(app.headless)
        self.assertTrue(app.account_file.endswith("sessions/youtube/default.json"))
        self.assertEqual(len(self.module.INSTANCES), 1)


class YouTubeTimeoutCancelTests(YouTubeAdapterTestCase):
    def test_timeout_after_done_unconfirmed_single_click(self):
        self.env.with_timeout(0.3)
        self.scenario.hang_after_done = True
        result = self.publish()
        self.assertEqual(result["status"], "unconfirmed")
        self.assertIn("timed out", result["message"])
        self.assertEqual(self.done_clicks(), 1)
        self.assertEqual(len(self.module.INSTANCES), 1)
        self.assert_globals_restored()

    def test_timeout_before_done_failed(self):
        self.env.with_timeout(0.3)
        self.scenario.hang_before_done = True
        result = self.publish()
        self.assertEqual(result["status"], "failed")
        self.assertEqual(self.done_clicks(), 0)
        self.assert_globals_restored()

    def test_cancel_after_done(self):
        self.scenario.hang_after_done = True

        async def go():
            task = asyncio.create_task(publisher.publish(
                self.env.settings, "youtube", "default", self.video, "My Short"))
            while self.done_clicks() == 0:
                await asyncio.sleep(0.01)
            task.cancel()
            await task

        with redirect_stderr(io.StringIO()), self.assertRaises(asyncio.CancelledError):
            asyncio.run(go())
        record = json.loads(self.env.journal_files()[0].read_text())
        self.assertEqual(record["status"], "unconfirmed")
        self.assertEqual(self.done_clicks(), 1)
        self.assert_globals_restored()


class VideoIdParsingTests(unittest.TestCase):
    def test_extract_video_id(self):
        self.assertEqual(youtube.extract_video_id(f"https://youtu.be/{VIDEO_ID}"), VIDEO_ID)
        self.assertEqual(youtube.extract_video_id(f"https://www.youtube.com/shorts/{VIDEO_ID}?feature=share"), VIDEO_ID)
        self.assertEqual(youtube.extract_video_id(f"https://www.youtube.com/watch?v={VIDEO_ID}&t=1"), VIDEO_ID)
        self.assertIsNone(youtube.extract_video_id("https://studio.youtube.com/channel/UC123"))
        self.assertIsNone(youtube.extract_video_id(None))

    def test_find_video_id_nested(self):
        self.assertEqual(youtube.find_video_id({"a": [{"videoId": VIDEO_ID}]}), VIDEO_ID)
        self.assertIsNone(youtube.find_video_id({"videoId": "short"}))


if __name__ == "__main__":
    unittest.main()

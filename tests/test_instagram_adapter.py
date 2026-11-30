import asyncio
import io
import json
import os
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from social_upload_mcp import publisher
from fakes import FakeUpstream, PublishEnv


class InstagramAdapterTestCase(unittest.TestCase):
    def setUp(self):
        self._env = PublishEnv()
        self.env = self._env.__enter__()
        self._fake = FakeUpstream()
        self.fake = self._fake.__enter__()
        self.scenario = self.fake.instagram
        self.video = self.env.video("reel.mp4")
        self.cwd = os.getcwd()

    def tearDown(self):
        os.chdir(self.cwd)
        self._fake.__exit__(None, None, None)
        self._env.__exit__(None, None, None)

    def publish(self, **kwargs):
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            result = asyncio.run(publisher.publish(
                self.env.settings, "instagram", "default", self.video, "Sunset",
                description="Golden hour", hashtags=["sunset", "beach"], **kwargs,
            ))
        self.assertEqual(out.getvalue(), "")
        json.dumps(result)
        return result

    @property
    def uploader(self):
        instances = self.fake.instagram_module.INSTANCES
        self.assertEqual(len(instances), 1)
        return instances[0]


class InstagramTests(InstagramAdapterTestCase):
    def test_published_mapping(self):
        result = self.publish()
        self.assertEqual(result["status"], "published", result["message"])
        self.assertEqual(result["post_url"], "https://www.instagram.com/reel/C0deXYZ/")
        self.assertEqual(result["post_id"], "C0deXYZ")
        self.assertEqual(result["verification"]["method"],
                         "instagram /api/v1/media/configure response (owner id + caption match)")
        self.assertTrue(result["submitted"])
        self.assertEqual(self.uploader.upload_calls, 1)
        self.assertEqual(self.uploader.share_clicks, 1)
        self.assertEqual(os.getcwd(), self.cwd)

    def test_upstream_arguments(self):
        self.publish(headless=True)
        up = self.uploader
        self.assertEqual(up.account_file, self.env.settings.home / "sessions" / "instagram" / "default.json")
        self.assertEqual(up.title, "Sunset")
        self.assertEqual(up.description, "Golden hour")
        self.assertEqual(up.tags, ["sunset", "beach"])
        self.assertEqual(Path(up.video_file), Path(self.video).resolve())
        self.assertTrue(up.headless)
        self.assertIsNone(up.proxy)
        sid_dir = Path(self.publish_result_dir())
        self.assertEqual(up.result_file, sid_dir / "instagram-result.json")
        self.assertEqual(Path(up.cwd_during_upload).resolve(), self.env.settings.home.resolve())

    def publish_result_dir(self):
        record = json.loads(self.env.journal_files()[0].read_text())
        return record["artifacts_dir"]

    def test_submission_unknown_unconfirmed(self):
        self.scenario.mode = "submission_unknown"
        result = self.publish()
        self.assertEqual(result["status"], "unconfirmed")
        self.assertFalse(result["retry_safe"])
        self.assertTrue(result["submitted"])
        self.assertIn("Share was clicked", result["message"])
        self.assertEqual(self.uploader.upload_calls, 1)
        self.assertEqual(self.uploader.share_clicks, 1)
        self.assertEqual(os.getcwd(), self.cwd)
        record = json.loads(self.env.journal_files()[0].read_text())
        self.assertIn("submitting", [h["phase"] for h in record["history"]])

    def test_not_submitted_failed(self):
        self.scenario.mode = "not_submitted"
        result = self.publish()
        self.assertEqual(result["status"], "failed")
        self.assertTrue(result["retry_safe"])
        self.assertFalse(result["submitted"])
        self.assertIn("social-upload login instagram --account default", result["message"])
        self.assertEqual(self.uploader.share_clicks, 0)
        self.assertEqual(os.getcwd(), self.cwd)
        evidence_dir = self.env.settings.home / ".local" / "instagram-errors" / "fakeevidence"
        self.assertTrue(evidence_dir.is_dir())
        self.assertIn(f"upstream evidence_dir: {evidence_dir}", result["verification"]["evidence"])

    def test_constructor_error_failed(self):
        self.scenario.mode = "init_error"
        result = self.publish()
        self.assertEqual(result["status"], "failed")
        self.assertIn("2200", result["message"])

    def test_submitting_journaled_before_share_click(self):
        phases_at_share = []

        def at_share(uploader):
            record = json.loads(self.env.journal_files()[0].read_text())
            phases_at_share.append((record["phase"], record["submitted"]))

        self.fake.instagram_module.SHARE_HOOK = at_share
        result = self.publish()
        self.assertEqual(result["status"], "published", result["message"])
        self.assertEqual(phases_at_share, [("submitting", True)])
        record = json.loads(self.env.journal_files()[0].read_text())
        submitting = [h for h in record["history"] if h["phase"] == "submitting"]
        self.assertEqual(len(submitting), 1)
        self.assertIn("submission_unknown", submitting[0]["note"])

    def test_unknown_result_status_unconfirmed(self):
        self.scenario.mode = "unknown_status"
        result = self.publish()
        self.assertEqual(result["status"], "unconfirmed", result["message"])
        self.assertFalse(result["retry_safe"])
        self.assertTrue(result["submitted"])
        self.assertIn("share_pending", result["message"])
        self.assertEqual(self.uploader.upload_calls, 1)

    def test_missing_result_file_failed(self):
        self.scenario.mode = "missing_file"
        result = self.publish()
        self.assertEqual(result["status"], "failed", result["message"])
        self.assertTrue(result["retry_safe"])
        self.assertFalse(result["submitted"])
        self.assertIn("upstream result file status: missing", result["verification"]["evidence"])

    def test_session_save_failure_after_confirmation_published(self):
        self.scenario.mode = "save_session_fail"
        result = self.publish()
        self.assertEqual(result["status"], "published")
        self.assertEqual(result["post_url"], "https://www.instagram.com/reel/C0deXYZ/")

    def test_timeout_while_processing_unconfirmed(self):
        self.env.with_timeout(0.3)
        self.scenario.mode = "processing_hang"
        result = self.publish()
        self.assertEqual(result["status"], "unconfirmed")
        self.assertIn("timed out", result["message"])
        self.assertEqual(self.uploader.upload_calls, 1)
        self.assertEqual(os.getcwd(), self.cwd)

    def test_cancel_while_processing(self):
        self.scenario.mode = "processing_hang"

        async def go():
            task = asyncio.create_task(publisher.publish(
                self.env.settings, "instagram", "default", self.video, "Sunset"))
            while not self.fake.instagram_module.INSTANCES or not self.fake.instagram_module.INSTANCES[0].share_clicks:
                await asyncio.sleep(0.01)
            await asyncio.sleep(0.05)
            task.cancel()
            await task

        with redirect_stderr(io.StringIO()), self.assertRaises(asyncio.CancelledError):
            asyncio.run(go())
        record = json.loads(self.env.journal_files()[0].read_text())
        self.assertEqual(record["status"], "unconfirmed")
        self.assertEqual(self.uploader.upload_calls, 1)
        self.assertEqual(os.getcwd(), self.cwd)


if __name__ == "__main__":
    unittest.main()

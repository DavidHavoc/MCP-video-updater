import asyncio
import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from social_upload_mcp import publisher
from social_upload_mcp.journal import Journal, file_sha256, fingerprint_for, publish_lock
from social_upload_mcp.models import AdapterOutcome, NotSubmittedError, SubmissionUnconfirmedError
from fakes import PublishEnv


class ScriptedAdapter:
    """Fake adapter that counts calls and runs a scripted behaviour."""

    def __init__(self, behaviour):
        self.behaviour = behaviour
        self.calls = 0
        self.args = None

    async def __call__(self, settings, prepared, video_path, session_file, tracker, headless):
        self.calls += 1
        self.args = (settings, prepared, video_path, session_file, tracker, headless)
        return await self.behaviour(tracker)

    def factory(self, platform):
        self.platform = platform
        return self


def confirmed(url="https://www.youtube.com/shorts/abcdefghijk"):
    async def behaviour(tracker):
        tracker.mark_submitting("click")
        return AdapterOutcome(confirmed=True, post_url=url, post_id="abcdefghijk", method="test",
                              evidence=["seen"])
    return behaviour


def raises(exc, *, after_submit):
    async def behaviour(tracker):
        if after_submit:
            tracker.mark_submitting("click")
        raise exc
    return behaviour


def hangs(*, after_submit, started: asyncio.Event | None = None):
    async def behaviour(tracker):
        if after_submit:
            tracker.mark_submitting("click")
        if started is not None:
            started.set()
        await asyncio.sleep(3600)
    return behaviour


class PublisherTestCase(unittest.TestCase):
    def setUp(self):
        self._env = PublishEnv()
        self.env = self._env.__enter__()
        self.video = self.env.video()

    def tearDown(self):
        self._env.__exit__(None, None, None)

    def publish(self, adapter, platform="youtube", video=None, title="My Short", account="default", **kwargs):
        async def go():
            return await publisher.publish(
                self.env.settings, platform, account, video or self.video, title,
                adapter_factory=adapter.factory, **kwargs,
            )
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            result = asyncio.run(go())
        self.assertEqual(out.getvalue(), "")
        json.dumps(result)  # JSON-serializable
        return result

    def record(self, result):
        return Journal(self.env.settings).get_record(result["submission_id"])


class RejectionTests(PublisherTestCase):
    def test_validation_error_rejected_without_adapter(self):
        adapter = ScriptedAdapter(confirmed())
        result = self.publish(adapter, title="x" * 101)
        self.assertEqual(result["status"], "rejected")
        self.assertTrue(result["retry_safe"])
        self.assertFalse(result["submitted"])
        self.assertIn("100", result["message"])
        self.assertEqual(adapter.calls, 0)
        self.assertEqual(self.env.journal_files(), [])

    def test_relative_path_and_bad_account_rejected(self):
        adapter = ScriptedAdapter(confirmed())
        self.assertEqual(self.publish(adapter, video="clip.mp4")["status"], "rejected")
        self.assertEqual(self.publish(adapter, account="../x")["status"], "rejected")
        self.assertEqual(self.publish(adapter, platform="facebook")["status"], "rejected")
        self.assertEqual(adapter.calls, 0)

    def test_missing_session_rejected_with_login_command(self):
        adapter = ScriptedAdapter(confirmed())
        result = self.publish(adapter, platform="tiktok", account="brand")
        self.assertEqual(result["status"], "rejected")
        self.assertEqual(result["login_command"], "social-upload login tiktok --account brand")
        self.assertIn("social-upload login tiktok --account brand", result["message"])
        self.assertTrue(result["retry_safe"])
        self.assertEqual(adapter.calls, 0)

    def test_publish_lock_busy_rejected(self):
        adapter = ScriptedAdapter(confirmed())
        with publish_lock(self.env.settings):
            result = self.publish(adapter)
        self.assertEqual(result["status"], "rejected")
        self.assertIn("another publish is in progress", result["message"])
        self.assertFalse(result["retry_safe"])
        self.assertEqual(adapter.calls, 0)
        self.assertEqual(self.env.journal_files(), [])

    def test_concurrent_calls_second_is_busy(self):
        started = asyncio.Event()

        async def slow(tracker):
            started.set()
            await asyncio.sleep(0.2)
            return AdapterOutcome(confirmed=False, message="nothing")

        first = ScriptedAdapter(slow)
        second = ScriptedAdapter(confirmed())
        other_video = self.env.video("other.mp4", b"other")

        async def go():
            task = asyncio.create_task(publisher.publish(
                self.env.settings, "youtube", "default", self.video, "A", adapter_factory=first.factory))
            await started.wait()
            busy = await publisher.publish(
                self.env.settings, "tiktok", "default", other_video, "B", adapter_factory=second.factory)
            return await task, busy

        with redirect_stderr(io.StringIO()):
            done, busy = asyncio.run(go())
        self.assertEqual(busy["status"], "rejected")
        self.assertEqual(second.calls, 0)
        self.assertEqual(done["status"], "failed")


class OutcomeMappingTests(PublisherTestCase):
    def test_confirmed_is_published(self):
        adapter = ScriptedAdapter(confirmed())
        result = self.publish(adapter, description="desc", hashtags=["fun"])
        self.assertEqual(result["status"], "published")
        self.assertEqual(result["post_url"], "https://www.youtube.com/shorts/abcdefghijk")
        self.assertEqual(result["post_id"], "abcdefghijk")
        self.assertTrue(result["submitted"])
        self.assertFalse(result["retry_safe"])
        self.assertEqual(result["verification"]["method"], "test")
        self.assertIn("seen", result["verification"]["evidence"])
        self.assertIn("#Shorts", result["caption_preview"])
        self.assertEqual(adapter.calls, 1)
        record = self.record(result)
        self.assertEqual(record["status"], "published")
        self.assertEqual([h["phase"] for h in record["history"]], ["started", "submitting", "published"])
        self.assertIsNotNone(record["finished_at"])
        self.assertEqual(result["journal_file"], record["journal_file"])
        self.assertNotIn("s3cr3t", json.dumps(result))
        self.assertNotIn("s3cr3t", json.dumps(record))

    def test_adapter_arguments(self):
        adapter = ScriptedAdapter(confirmed())
        self.publish(adapter, platform="tiktok", headless=True)
        settings, prepared, video_path, session_file, tracker, headless = adapter.args
        self.assertEqual(adapter.platform, "tiktok")
        self.assertEqual(prepared.platform, "tiktok")
        self.assertEqual(video_path, Path(self.video).resolve())
        self.assertEqual(session_file, settings.home / "sessions" / "tiktok" / "default.json")
        self.assertTrue(headless)
        adapter2 = ScriptedAdapter(confirmed())
        self.publish(adapter2, platform="instagram")
        self.assertEqual(adapter2.args[5], self.env.settings.headless)

    def test_exception_before_submit_is_failed(self):
        adapter = ScriptedAdapter(raises(RuntimeError("page broke"), after_submit=False))
        result = self.publish(adapter)
        self.assertEqual(result["status"], "failed")
        self.assertTrue(result["retry_safe"])
        self.assertFalse(result["submitted"])
        self.assertIn("page broke", result["message"])
        self.assertEqual(adapter.calls, 1)

    def test_not_submitted_error_is_failed(self):
        adapter = ScriptedAdapter(raises(NotSubmittedError("upload stuck"), after_submit=False))
        result = self.publish(adapter)
        self.assertEqual(result["status"], "failed")
        self.assertIn("upload stuck", result["message"])

    def test_exception_after_submit_is_unconfirmed(self):
        for exc in (RuntimeError("lost"), NotSubmittedError("claims nothing")):
            with self.subTest(exc=exc):
                adapter = ScriptedAdapter(raises(exc, after_submit=True))
                result = self.publish(adapter, video=self.env.video(f"{type(exc).__name__}.mp4", repr(exc).encode()))
                self.assertEqual(result["status"], "unconfirmed")
                self.assertFalse(result["retry_safe"])
                self.assertTrue(result["submitted"])
                self.assertIn("Do NOT retry", result["message"])
                self.assertIn(f"social-upload submissions resolve {result['submission_id']}", result["message"])
                self.assertEqual(adapter.calls, 1)

    def test_submission_unconfirmed_error_is_unconfirmed(self):
        adapter = ScriptedAdapter(raises(SubmissionUnconfirmedError("no redirect"), after_submit=False))
        result = self.publish(adapter)
        self.assertEqual(result["status"], "unconfirmed")
        self.assertFalse(result["retry_safe"])
        self.assertIn("no redirect", result["message"])

    def test_unconfirmed_outcome(self):
        async def behaviour(tracker):
            tracker.mark_submitting("click")
            return AdapterOutcome(confirmed=False, message="no id")
        result = self.publish(ScriptedAdapter(behaviour))
        self.assertEqual(result["status"], "unconfirmed")
        self.assertFalse(result["retry_safe"])

    def test_not_confirmed_without_submit_is_failed(self):
        async def behaviour(tracker):
            return AdapterOutcome(confirmed=False, message="never clicked")
        result = self.publish(ScriptedAdapter(behaviour))
        self.assertEqual(result["status"], "failed")
        self.assertTrue(result["retry_safe"])

    def test_adapter_stdout_goes_to_stderr(self):
        async def behaviour(tracker):
            print("upstream noise")
            return AdapterOutcome(confirmed=False)
        err = io.StringIO()
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            asyncio.run(publisher.publish(self.env.settings, "youtube", "default", self.video, "T",
                                          adapter_factory=ScriptedAdapter(behaviour).factory))
        self.assertEqual(out.getvalue(), "")
        self.assertIn("upstream noise", err.getvalue())


class TimeoutAndCancelTests(PublisherTestCase):
    def test_timeout_after_submit_is_unconfirmed(self):
        self.env.with_timeout(0.2)
        adapter = ScriptedAdapter(hangs(after_submit=True))
        result = self.publish(adapter)
        self.assertEqual(result["status"], "unconfirmed")
        self.assertIn("timed out", result["message"])
        self.assertFalse(result["retry_safe"])
        self.assertEqual(adapter.calls, 1)
        self.assertEqual(self.record(result)["status"], "unconfirmed")

    def test_timeout_before_submit_is_failed(self):
        self.env.with_timeout(0.2)
        adapter = ScriptedAdapter(hangs(after_submit=False))
        result = self.publish(adapter)
        self.assertEqual(result["status"], "failed")
        self.assertIn("timed out", result["message"])
        self.assertTrue(result["retry_safe"])
        self.assertEqual(adapter.calls, 1)

    def run_cancelled(self, after_submit):
        started = asyncio.Event()
        adapter = ScriptedAdapter(hangs(after_submit=after_submit, started=started))

        async def go():
            task = asyncio.create_task(publisher.publish(
                self.env.settings, "youtube", "default", self.video, "T", adapter_factory=adapter.factory))
            await started.wait()
            task.cancel()
            await task

        with redirect_stderr(io.StringIO()), self.assertRaises(asyncio.CancelledError):
            asyncio.run(go())
        self.assertEqual(adapter.calls, 1)
        files = self.env.journal_files()
        self.assertEqual(len(files), 1)
        return json.loads(files[0].read_text())

    def test_cancel_after_submit_records_unconfirmed_and_propagates(self):
        record = self.run_cancelled(after_submit=True)
        self.assertEqual(record["status"], "unconfirmed")
        self.assertFalse(record["retry_safe"])
        self.assertIn("cancelled", record["message"])

    def test_cancel_before_submit_records_failed(self):
        record = self.run_cancelled(after_submit=False)
        self.assertEqual(record["status"], "failed")
        self.assertTrue(record["retry_safe"])

    def test_lock_released_after_cancel(self):
        self.run_cancelled(after_submit=True)
        with publish_lock(self.env.settings):
            pass


class DuplicateGuardTests(PublisherTestCase):
    def test_second_publish_after_unconfirmed_rejected(self):
        first = ScriptedAdapter(raises(RuntimeError("lost"), after_submit=True))
        r1 = self.publish(first)
        self.assertEqual(r1["status"], "unconfirmed")
        second = ScriptedAdapter(confirmed())
        r2 = self.publish(second, title="Different caption", description="edited")
        self.assertEqual(r2["status"], "rejected")
        self.assertFalse(r2["retry_safe"])
        self.assertIn(r1["submission_id"], r2["message"])
        self.assertIn("unconfirmed", r2["message"])
        self.assertIn(f"social-upload submissions resolve {r1['submission_id']} --outcome not_published", r2["message"])
        self.assertEqual(r2["blocking_submission"]["submission_id"], r1["submission_id"])
        self.assertEqual(first.calls, 1)
        self.assertEqual(second.calls, 0)

    def test_renamed_copy_rejected(self):
        self.publish(ScriptedAdapter(raises(RuntimeError("lost"), after_submit=True)))
        copy = self.env.video("renamed.mov", Path(self.video).read_bytes())
        second = ScriptedAdapter(confirmed())
        self.assertEqual(self.publish(second, video=copy)["status"], "rejected")
        self.assertEqual(second.calls, 0)

    def test_published_blocks_and_names_url(self):
        self.publish(ScriptedAdapter(confirmed()))
        second = ScriptedAdapter(confirmed())
        result = self.publish(second)
        self.assertEqual(result["status"], "rejected")
        self.assertIn("https://www.youtube.com/shorts/abcdefghijk", result["message"])
        self.assertEqual(second.calls, 0)

    def test_other_platform_or_account_not_blocked(self):
        self.publish(ScriptedAdapter(confirmed()))
        self.env.write_session("youtube", "brand")
        self.assertEqual(self.publish(ScriptedAdapter(confirmed()), platform="tiktok")["status"], "published")
        self.assertEqual(self.publish(ScriptedAdapter(confirmed()), account="brand")["status"], "published")

    def test_failed_does_not_block(self):
        self.publish(ScriptedAdapter(raises(RuntimeError("x"), after_submit=False)))
        again = ScriptedAdapter(confirmed())
        self.assertEqual(self.publish(again)["status"], "published")
        self.assertEqual(again.calls, 1)

    def test_resolve_not_published_allows_new_publish(self):
        r1 = self.publish(ScriptedAdapter(raises(RuntimeError("lost"), after_submit=True)))
        Journal(self.env.settings).resolve(r1["submission_id"], "not_published")
        again = ScriptedAdapter(confirmed())
        r2 = self.publish(again)
        self.assertEqual(r2["status"], "published")
        self.assertEqual(again.calls, 1)
        self.assertNotEqual(r1["submission_id"], r2["submission_id"])

    def test_stale_started_record_blocks_and_becomes_unconfirmed(self):
        journal = Journal(self.env.settings)
        digest = file_sha256(Path(self.video).resolve())
        stale = journal.create(
            platform="youtube", account="default", video_path=Path(self.video), video_sha256=digest,
            fingerprint=fingerprint_for("youtube", "default", digest), caption_preview="c", warnings=[],
        )
        adapter = ScriptedAdapter(confirmed())
        result = self.publish(adapter)
        self.assertEqual(result["status"], "rejected")
        self.assertIn(stale["submission_id"], result["message"])
        self.assertEqual(adapter.calls, 0)
        self.assertEqual(journal.get_record(stale["submission_id"])["status"], "unconfirmed")


if __name__ == "__main__":
    unittest.main()

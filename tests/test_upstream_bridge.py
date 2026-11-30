import importlib
import asyncio
import io
import os
import sys
import types
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from social_upload_mcp import config, upstream
from support import TempDir, env_for, purge_upstream_modules, write_fake_upstream


class UpstreamBridgeTests(unittest.TestCase):
    def setUp(self):
        purge_upstream_modules()
        importlib.invalidate_caches()
        self._tmp = TempDir()
        self.tmp = self._tmp.__enter__()
        self.upstream_dir = write_fake_upstream(self.tmp / "upstream")
        self.settings = config.load_settings(
            env_for(self.tmp / "home", self.upstream_dir, SOCIAL_UPLOAD_CHROME_PATH="/fake/chrome")
        )
        self._orig_path = list(sys.path)

    def tearDown(self):
        purge_upstream_modules()
        sys.path[:] = self._orig_path
        self._tmp.__exit__(None, None, None)

    def test_prepare_injects_conf_and_links_stealth(self):
        upstream.prepare_upstream(self.settings)
        conf = sys.modules["conf"]
        self.assertEqual(conf.BASE_DIR, self.settings.home)
        self.assertEqual(conf.LOCAL_CHROME_PATH, "/fake/chrome")
        self.assertTrue(conf.LOCAL_CHROME_HEADLESS)
        self.assertFalse(conf.DEBUG_MODE)
        self.assertIsNone(conf.YT_PROXY)
        self.assertEqual(conf.BROWSER_LAUNCH_ARGS, [])
        self.assertEqual(conf.XHS_SERVER, "http://127.0.0.1:11901")

        link = self.settings.home / "utils" / "stealth.min.js"
        self.assertTrue(link.is_symlink())
        self.assertEqual(Path(os.readlink(link)), self.upstream_dir / "utils" / "stealth.min.js")
        self.assertEqual(sys.path[0], str(self.upstream_dir))
        self.assertTrue((self.settings.home / "cookies" / "tk_uploader").is_dir())

    def test_prepare_is_idempotent(self):
        upstream.prepare_upstream(self.settings)
        conf = sys.modules["conf"]
        upstream.prepare_upstream(self.settings)
        self.assertIs(sys.modules["conf"], conf)
        self.assertEqual(sys.path.count(str(self.upstream_dir)), 1)

    def test_prepare_rejects_second_home(self):
        upstream.prepare_upstream(self.settings)
        other = config.load_settings(env_for(self.tmp / "other-home", self.upstream_dir))
        with self.assertRaises(upstream.UpstreamError):
            upstream.prepare_upstream(other)

    def test_replaces_dangling_stealth_link(self):
        utils_dir = self.settings.home / "utils"
        utils_dir.mkdir(parents=True)
        (utils_dir / "stealth.min.js").symlink_to(self.tmp / "gone.js")
        upstream.prepare_upstream(self.settings)
        self.assertTrue((utils_dir / "stealth.min.js").exists())

    def test_foreign_conf_module_rejected(self):
        sys.modules["conf"] = types.ModuleType("conf")
        with self.assertRaises(upstream.UpstreamError) as ctx:
            upstream.prepare_upstream(self.settings)
        self.assertIn("conf", str(ctx.exception))

    def test_missing_upstream(self):
        settings = config.load_settings(env_for(self.tmp / "home", self.tmp / "missing"))
        with self.assertRaises(upstream.UpstreamMissingError) as ctx:
            upstream.prepare_upstream(settings)
        self.assertIn("git submodule update --init", str(ctx.exception))
        self.assertNotIn("conf", sys.modules)

    def test_import_never_writes_to_stdout(self):
        fake_stdout, fake_stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(fake_stdout), redirect_stderr(fake_stderr):
            module = upstream.import_upstream("uploader.youtube_uploader.main", self.settings)
            tk = upstream.import_upstream("uploader.tk_uploader.main_chrome", self.settings)
        self.assertEqual(fake_stdout.getvalue(), "")
        self.assertIn("upstream log import noise on stdout", fake_stderr.getvalue())
        self.assertTrue(hasattr(module, "cookie_auth"))
        self.assertTrue(hasattr(tk, "cookie_auth"))

    def test_stdout_to_stderr_context(self):
        fake_stdout, fake_stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(fake_stdout), redirect_stderr(fake_stderr):
            with upstream.stdout_to_stderr():
                print("runtime noise")
        self.assertEqual(fake_stdout.getvalue(), "")
        self.assertEqual(fake_stderr.getvalue(), "runtime noise\n")

    def test_overlapping_stdout_scopes_exit_out_of_order(self):
        fake_stdout, fake_stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(fake_stdout), redirect_stderr(fake_stderr):
            first = upstream.stdout_to_stderr()
            second = upstream.stdout_to_stderr()
            first.__enter__()
            second.__enter__()
            first.__exit__(None, None, None)  # A leaves while B is still running
            print("noise while B runs")
            self.assertIs(sys.stdout, fake_stderr)
            second.__exit__(None, None, None)
            self.assertIs(sys.stdout, fake_stdout)
        self.assertEqual(fake_stdout.getvalue(), "")
        self.assertEqual(fake_stderr.getvalue(), "noise while B runs\n")

    def test_concurrent_tasks_keep_stdout_redirected(self):
        fake_stdout, fake_stderr = io.StringIO(), io.StringIO()

        async def call(enter_delay, hold):
            await asyncio.sleep(enter_delay)
            with upstream.stdout_to_stderr():
                await asyncio.sleep(hold)
                print(f"noise {enter_delay}")

        async def main():
            # Task A enters first and exits first; B is still printing after A left.
            await asyncio.gather(call(0.0, 0.02), call(0.01, 0.05))

        with redirect_stdout(fake_stdout), redirect_stderr(fake_stderr):
            asyncio.run(main())
            self.assertIs(sys.stdout, fake_stdout)
        self.assertEqual(fake_stdout.getvalue(), "")
        self.assertEqual(sorted(fake_stderr.getvalue().splitlines()), ["noise 0.0", "noise 0.01"])


class LoguruSinkTests(unittest.TestCase):
    """Exercise _ensure_no_stdout_sinks with a fake loguru exposing the same internals."""

    def setUp(self):
        self._saved = sys.modules.get("loguru")
        self.removed, self.added = [], []
        test = self

        class FakeLogger:
            def __init__(self):
                stdout_sink = types.SimpleNamespace(_stream=sys.__stdout__)
                stderr_sink = types.SimpleNamespace(_stream=sys.stderr)
                file_sink = types.SimpleNamespace()
                self._core = types.SimpleNamespace(handlers={
                    1: types.SimpleNamespace(_sink=stdout_sink, levelno=20),
                    2: types.SimpleNamespace(_sink=stderr_sink, levelno=10),
                    3: types.SimpleNamespace(_sink=file_sink, levelno=20),
                })

            def remove(self, handler_id):
                test.removed.append(handler_id)
                del self._core.handlers[handler_id]

            def add(self, sink, **kwargs):
                test.added.append((sink, kwargs))
                return 99

        fake = types.ModuleType("loguru")
        fake.logger = FakeLogger()
        sys.modules["loguru"] = fake

    def tearDown(self):
        if self._saved is None:
            sys.modules.pop("loguru", None)
        else:
            sys.modules["loguru"] = self._saved

    def test_moves_stdout_sink_to_stderr(self):
        moved = upstream._ensure_no_stdout_sinks()
        self.assertEqual(moved, 1)
        self.assertEqual(self.removed, [1])
        self.assertEqual(self.added, [(sys.stderr, {"level": 20})])


if __name__ == "__main__":
    unittest.main()

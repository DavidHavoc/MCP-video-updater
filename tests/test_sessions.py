import asyncio
import importlib
import io
import json
import os
import stat
import sys
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

from social_upload_mcp import config, sessions, upstream
from support import TempDir, env_for, purge_upstream_modules, write_fake_upstream


def _write_state(path, cookies, **extra):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"cookies": cookies, "origins": [], **extra}), encoding="utf-8")


class SessionTestCase(unittest.TestCase):
    def setUp(self):
        purge_upstream_modules()
        importlib.invalidate_caches()
        self._tmp = TempDir()
        self.tmp = self._tmp.__enter__()
        self.upstream_dir = write_fake_upstream(self.tmp / "upstream")
        self.settings = config.load_settings(env_for(self.tmp / "home", self.upstream_dir))
        self._orig_path = list(sys.path)

    def tearDown(self):
        purge_upstream_modules()
        sys.path[:] = self._orig_path
        self._tmp.__exit__(None, None, None)

    def run_quiet(self, coro):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            result = asyncio.run(coro)
        self.assertEqual(out.getvalue(), "", "upstream output leaked to stdout")
        return result


class LayoutTests(SessionTestCase):
    def test_session_path_layout(self):
        path = sessions.session_path(self.settings, "youtube", "brand")
        self.assertEqual(path, self.settings.home / "sessions" / "youtube" / "brand.json")

    def test_session_path_rejects_traversal(self):
        with self.assertRaises(ValueError):
            sessions.session_path(self.settings, "youtube", "../evil")
        with self.assertRaises(ValueError):
            sessions.session_path(self.settings, "facebook", "default")

    def test_list_accounts(self):
        self.assertEqual(sessions.list_accounts(self.settings), [])
        _write_state(sessions.session_path(self.settings, "youtube", "default"), [])
        _write_state(sessions.session_path(self.settings, "tiktok", "brand"), [{"name": "secret"}])
        pending = self.settings.home / "sessions" / "instagram" / "default.abc.pending.json"
        _write_state(pending, [])
        accounts = sessions.list_accounts(self.settings)
        self.assertEqual([(a["platform"], a["account"]) for a in accounts],
                         [("youtube", "default"), ("tiktok", "brand")])
        for entry in accounts:
            self.assertEqual(set(entry), {"platform", "account", "path", "modified_at", "size"})
            self.assertNotIn("secret", json.dumps(entry))

    def test_secure_session_file(self):
        path = sessions.session_path(self.settings, "youtube", "default")
        _write_state(path, [])
        os.chmod(path, 0o644)
        sessions.secure_session_file(path)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(path.parent.stat().st_mode), 0o700)


class TikTokPrecheckTests(SessionTestCase):
    def test_valid_sessionid(self):
        path = self.tmp / "tk.json"
        _write_state(path, [{"name": "sessionid", "value": "abc", "domain": ".tiktok.com",
                             "expires": time.time() + 3600}])
        self.assertTrue(sessions.tiktok_session_precheck(path)[0])

    def test_session_cookie_without_expiry(self):
        path = self.tmp / "tk.json"
        _write_state(path, [{"name": "sessionid", "value": "abc", "domain": "www.tiktok.com", "expires": -1}])
        self.assertTrue(sessions.tiktok_session_precheck(path)[0])

    def test_expired(self):
        path = self.tmp / "tk.json"
        _write_state(path, [{"name": "sessionid", "value": "abc", "domain": ".tiktok.com",
                             "expires": time.time() - 10}])
        ok, detail = sessions.tiktok_session_precheck(path)
        self.assertFalse(ok)
        self.assertIn("expired", detail)

    def test_wrong_domain_or_missing(self):
        path = self.tmp / "tk.json"
        _write_state(path, [{"name": "sessionid", "value": "abc", "domain": ".nottiktok.com", "expires": -1}])
        self.assertFalse(sessions.tiktok_session_precheck(path)[0])
        _write_state(path, [])
        self.assertFalse(sessions.tiktok_session_precheck(path)[0])

    def test_invalid_json(self):
        path = self.tmp / "tk.json"
        path.write_text("not json")
        self.assertFalse(sessions.tiktok_session_precheck(path)[0])


class CheckSessionTests(SessionTestCase):
    def test_missing_file_does_not_import_upstream(self):
        with mock.patch.object(upstream, "import_upstream", side_effect=AssertionError("imported")):
            for platform in config.PLATFORMS:
                result = asyncio.run(sessions.check_session(self.settings, platform, "default"))
                self.assertFalse(result["exists"])
                self.assertFalse(result["valid"])
                self.assertEqual(result["login_command"], f"social-upload login {platform} --account default")
        self.assertNotIn("conf", sys.modules)

    def test_youtube_valid_via_upstream(self):
        path = sessions.session_path(self.settings, "youtube", "default")
        _write_state(path, [], fake_valid=True)
        result = self.run_quiet(sessions.check_session(self.settings, "youtube", "default"))
        self.assertTrue(result["valid"], result)
        main = sys.modules["uploader.youtube_uploader.main"]
        self.assertEqual(main.CALLS, [("cookie_auth", str(path))])

    def test_instagram_invalid_via_upstream(self):
        path = sessions.session_path(self.settings, "instagram", "default")
        _write_state(path, [], fake_valid=False)
        result = self.run_quiet(sessions.check_session(self.settings, "instagram", "default"))
        self.assertTrue(result["exists"])
        self.assertFalse(result["valid"])

    def test_tiktok_precheck_blocks_browser(self):
        path = sessions.session_path(self.settings, "tiktok", "default")
        _write_state(path, [], fake_valid=True)
        with mock.patch.object(upstream, "import_upstream", side_effect=AssertionError("imported")):
            result = asyncio.run(sessions.check_session(self.settings, "tiktok", "default"))
        self.assertFalse(result["valid"])
        self.assertIn("sessionid", result["detail"])

    def test_tiktok_valid(self):
        path = sessions.session_path(self.settings, "tiktok", "default")
        _write_state(path, [{"name": "sessionid", "value": "x", "domain": ".tiktok.com", "expires": -1}],
                     fake_valid=True)
        result = self.run_quiet(sessions.check_session(self.settings, "tiktok", "default"))
        self.assertTrue(result["valid"], result)

    def test_upstream_exception_reported(self):
        path = sessions.session_path(self.settings, "youtube", "default")
        _write_state(path, [])
        path.write_text("broken")  # fake cookie_auth raises JSONDecodeError
        result = self.run_quiet(sessions.check_session(self.settings, "youtube", "default"))
        self.assertFalse(result["valid"])
        self.assertIn("Session check failed", result["detail"])

    def test_missing_upstream_reported(self):
        settings = config.load_settings(env_for(self.tmp / "home", self.tmp / "nowhere"))
        _write_state(sessions.session_path(settings, "youtube", "default"), [])
        result = asyncio.run(sessions.check_session(settings, "youtube", "default"))
        self.assertFalse(result["valid"])
        self.assertIn("git submodule update --init", result["detail"])


class LoginTests(SessionTestCase):
    def test_youtube_login_uses_upstream_setup(self):
        result = self.run_quiet(sessions.login(self.settings, "youtube", "default"))
        path = sessions.session_path(self.settings, "youtube", "default")
        main = sys.modules["uploader.youtube_uploader.main"]
        self.assertEqual(main.CALLS[0], ("youtube_setup", str(path), True, True, False))
        self.assertTrue(result["login"]["success"])
        self.assertTrue(result["valid"])
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)


if __name__ == "__main__":
    unittest.main()

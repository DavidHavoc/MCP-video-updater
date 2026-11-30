import os
import stat
import unittest
from pathlib import Path

from social_upload_mcp import config
from support import TempDir


class LoadSettingsTests(unittest.TestCase):
    def test_defaults(self):
        settings = config.load_settings({})
        self.assertEqual(settings.home, Path("~/.social-upload-mcp").expanduser().resolve())
        self.assertEqual(settings.upstream_dir, config.REPO_ROOT / "vendor" / "social-auto-upload")
        self.assertFalse(settings.headless)
        self.assertEqual(settings.upload_timeout_sec, 1500)
        self.assertIsNone(settings.youtube_proxy)
        self.assertIsNone(settings.instagram_proxy)
        if Path(config.DEFAULT_CHROME_PATH).exists():
            self.assertEqual(settings.chrome_path, config.DEFAULT_CHROME_PATH)
        else:
            self.assertIsNone(settings.chrome_path)

    def test_env_overrides(self):
        with TempDir() as tmp:
            settings = config.load_settings(
                {
                    "SOCIAL_UPLOAD_HOME": str(tmp / "home"),
                    "SOCIAL_AUTO_UPLOAD_DIR": str(tmp / "upstream"),
                    "SOCIAL_UPLOAD_HEADLESS": "true",
                    "SOCIAL_UPLOAD_TIMEOUT_SEC": "60",
                    "SOCIAL_UPLOAD_CHROME_PATH": "/custom/chrome",
                    "SOCIAL_UPLOAD_YT_PROXY": "http://127.0.0.1:7890",
                    "SOCIAL_UPLOAD_INSTAGRAM_PROXY": "http://127.0.0.1:7891",
                }
            )
            self.assertEqual(settings.home, (tmp / "home").resolve())
            self.assertEqual(settings.upstream_dir, (tmp / "upstream").resolve())
            self.assertTrue(settings.headless)
            self.assertEqual(settings.upload_timeout_sec, 60)
            self.assertEqual(settings.chrome_path, "/custom/chrome")
            self.assertEqual(settings.youtube_proxy, "http://127.0.0.1:7890")
            self.assertEqual(settings.instagram_proxy, "http://127.0.0.1:7891")

    def test_home_tilde_expansion(self):
        settings = config.load_settings({"SOCIAL_UPLOAD_HOME": "~/somewhere-social"})
        self.assertEqual(settings.home, (Path.home() / "somewhere-social").resolve())

    def test_headless_values(self):
        for value, expected in [("1", True), ("yes", True), ("TRUE", True), ("0", False), ("no", False)]:
            self.assertEqual(config.load_settings({"SOCIAL_UPLOAD_HEADLESS": value}).headless, expected)

    def test_invalid_timeout(self):
        with self.assertRaises(ValueError):
            config.load_settings({"SOCIAL_UPLOAD_TIMEOUT_SEC": "soon"})
        with self.assertRaises(ValueError):
            config.load_settings({"SOCIAL_UPLOAD_TIMEOUT_SEC": "0"})


class EnsureHomeTests(unittest.TestCase):
    def test_creates_private_layout(self):
        with TempDir() as tmp:
            settings = config.load_settings({"SOCIAL_UPLOAD_HOME": str(tmp / "data")})
            home = config.ensure_home(settings)
            self.assertEqual(stat.S_IMODE(os.stat(home).st_mode), 0o700)
            for name in config.HOME_SUBDIRS:
                self.assertTrue((home / name).is_dir(), name)
            config.ensure_home(settings)  # idempotent


class AccountNameTests(unittest.TestCase):
    def test_valid_names(self):
        for name in ["default", "brand_1", "a.b-c", "A" * 64]:
            self.assertEqual(config.validate_account_name(name), name)

    def test_none_is_default(self):
        self.assertEqual(config.validate_account_name(None), config.DEFAULT_ACCOUNT)

    def test_invalid_names(self):
        for name in ["../x", "", "a/b", ".hidden", "-x", "A" * 65, "white space", "..", "a\\b"]:
            with self.subTest(name=name), self.assertRaises(ValueError):
                config.validate_account_name(name)

    def test_platform_validation(self):
        self.assertEqual(config.validate_platform("YouTube"), "youtube")
        with self.assertRaises(ValueError):
            config.validate_platform("facebook")


if __name__ == "__main__":
    unittest.main()

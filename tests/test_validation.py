import unittest
from pathlib import Path
from unittest import mock

from social_upload_mcp import validation as v
from support import TempDir


class HashtagTests(unittest.TestCase):
    def test_string_input(self):
        self.assertEqual(v.normalize_hashtags("#a, b  #c"), ["a", "b", "c"])

    def test_list_input(self):
        self.assertEqual(v.normalize_hashtags(["#Travel", " food ", "#"]), ["Travel", "food"])

    def test_none_and_empty(self):
        self.assertEqual(v.normalize_hashtags(None), [])
        self.assertEqual(v.normalize_hashtags(""), [])
        self.assertEqual(v.normalize_hashtags([]), [])

    def test_dedupe_case_insensitive_keeps_first(self):
        self.assertEqual(v.normalize_hashtags(["Cats", "#cats", "dogs", "CATS"]), ["Cats", "dogs"])

    def test_rejects_whitespace_inside(self):
        with self.assertRaises(v.ValidationError):
            v.normalize_hashtags(["two words"])

    def test_rejects_inner_hash(self):
        with self.assertRaises(v.ValidationError):
            v.normalize_hashtags(["a#b"])
        with self.assertRaises(v.ValidationError):
            v.normalize_hashtags("#a#b")

    def test_rejects_non_string(self):
        with self.assertRaises(v.ValidationError):
            v.normalize_hashtags([1])


class VideoPathTests(unittest.TestCase):
    def setUp(self):
        self._tmp = TempDir()
        self.dir = self._tmp.__enter__()

    def tearDown(self):
        self._tmp.__exit__(None, None, None)

    def _video(self, name: str, content: bytes = b"\x00\x00\x00\x18ftypmp42") -> Path:
        path = self.dir / name
        path.write_bytes(content)
        return path

    def test_valid_absolute(self):
        path = self._video("clip.mp4")
        self.assertEqual(v.validate_video_path(str(path), "youtube"), path.resolve())

    def test_tilde_path(self):
        with mock.patch.dict("os.environ", {"HOME": str(self.dir)}):
            self._video("clip.mov")
            self.assertEqual(v.validate_video_path("~/clip.mov", "instagram"), (self.dir / "clip.mov").resolve())

    def test_relative_rejected(self):
        with self.assertRaises(v.ValidationError) as ctx:
            v.validate_video_path("clip.mp4", "youtube")
        self.assertIn("absolute", str(ctx.exception))

    def test_missing_rejected(self):
        with self.assertRaises(v.ValidationError):
            v.validate_video_path(str(self.dir / "nope.mp4"), "tiktok")

    def test_directory_rejected(self):
        (self.dir / "folder.mp4").mkdir()
        with self.assertRaises(v.ValidationError):
            v.validate_video_path(str(self.dir / "folder.mp4"), "tiktok")

    def test_empty_rejected(self):
        path = self._video("empty.mp4", b"")
        with self.assertRaises(v.ValidationError):
            v.validate_video_path(str(path), "youtube")

    def test_extension_per_platform(self):
        mkv = self._video("clip.mkv")
        webm = self._video("clip.webm")
        self.assertEqual(v.validate_video_path(str(mkv), "youtube"), mkv.resolve())
        with self.assertRaises(v.ValidationError):
            v.validate_video_path(str(mkv), "instagram")
        with self.assertRaises(v.ValidationError):
            v.validate_video_path(str(mkv), "tiktok")
        self.assertEqual(v.validate_video_path(str(webm), "tiktok"), webm.resolve())
        with self.assertRaises(v.ValidationError):
            v.validate_video_path(str(webm), "instagram")

    def test_uppercase_extension(self):
        path = self._video("CLIP.MP4")
        self.assertEqual(v.validate_video_path(str(path), "instagram"), path.resolve())


class TitleTests(unittest.TestCase):
    def test_blank_rejected(self):
        for platform in ("youtube", "instagram", "tiktok"):
            with self.assertRaises(v.ValidationError):
                v.validate_title("   ", platform)

    def test_youtube_length(self):
        self.assertEqual(v.validate_title("x" * 100, "youtube"), "x" * 100)
        with self.assertRaises(v.ValidationError):
            v.validate_title("x" * 101, "youtube")
        self.assertEqual(v.validate_title("x" * 101, "tiktok"), "x" * 101)

    def test_youtube_angle_brackets(self):
        with self.assertRaises(v.ValidationError):
            v.validate_title("a <b>", "youtube")


class YouTubeCaptionTests(unittest.TestCase):
    def test_shorts_appended(self):
        post = v.build_youtube_post("My title", "Body text", ["travel", "#food"])
        self.assertEqual(post.upstream_title, "My title")
        self.assertEqual(post.upstream_description, "Body text\n\n#travel #food #Shorts")
        self.assertEqual(post.upstream_tags, ("travel", "food"))
        self.assertEqual(post.hashtags, ("travel", "food"))

    def test_no_duplicate_shorts(self):
        post = v.build_youtube_post("T", "", ["shorts", "cats"])
        self.assertEqual(post.upstream_description, "#shorts #cats")
        self.assertNotIn("Shorts", post.upstream_description)
        self.assertEqual(post.upstream_tags, ("cats",))

    def test_description_limit(self):
        with self.assertRaises(v.ValidationError):
            v.build_youtube_post("T", "x" * 5000, [])
        v.build_youtube_post("T", "x" * (5000 - len("\n\n#Shorts")), [])

    def test_title_too_long(self):
        with self.assertRaises(v.ValidationError):
            v.build_youtube_post("x" * 101, "", [])


class InstagramCaptionTests(unittest.TestCase):
    def test_caption_like_upstream(self):
        post = v.build_instagram_post("Title", "Desc", "a b")
        self.assertEqual(post.caption_preview, "Title\n\nDesc\n\n#a #b")
        self.assertEqual(post.upstream_description, "Desc")
        self.assertEqual(post.upstream_tags, ("a", "b"))

    def test_caption_skips_empty_parts(self):
        self.assertEqual(v.build_instagram_post("Title", "", None).caption_preview, "Title")
        self.assertEqual(v.build_instagram_post("Title", None, ["x"]).caption_preview, "Title\n\n#x")

    def test_caption_length_limit(self):
        v.build_instagram_post("T", "x" * (2200 - 3), [])
        with self.assertRaises(v.ValidationError):
            v.build_instagram_post("T", "x" * (2200 - 2), [])

    def test_hashtag_count_limit(self):
        v.build_instagram_post("T", "", [f"t{i}" for i in range(30)])
        with self.assertRaises(v.ValidationError):
            v.build_instagram_post("T", "", [f"t{i}" for i in range(31)])


class TikTokCaptionTests(unittest.TestCase):
    def test_description_in_title(self):
        post = v.build_tiktok_post("Title", "Desc", ["fyp", "cats"])
        self.assertEqual(post.upstream_title, "Title\n\nDesc")
        self.assertIn("Desc", post.caption_preview)
        self.assertEqual(post.caption_preview, "Title\n\nDesc #fyp #cats")
        self.assertEqual(post.upstream_tags, ("fyp", "cats"))

    def test_no_description(self):
        post = v.build_tiktok_post("Title", None, [])
        self.assertEqual(post.upstream_title, "Title")
        self.assertEqual(post.caption_preview, "Title")

    def test_length_limit(self):
        with self.assertRaises(v.ValidationError):
            v.build_tiktok_post("T", "x" * 2200, [])


class PreparePostTests(unittest.TestCase):
    def test_dispatch(self):
        self.assertEqual(v.prepare_post("instagram", title="T").platform, "instagram")
        with self.assertRaises(ValueError):
            v.prepare_post("facebook", title="T")

    def test_shorts_warnings_from_probe(self):
        with mock.patch.object(v, "probe_video", return_value={"width": 1920, "height": 1080, "duration": 200.0}):
            post = v.prepare_post("youtube", title="T", video_path=Path("/x.mp4"))
        self.assertEqual(len(post.warnings), 2)

    def test_probe_missing_ffprobe(self):
        with mock.patch.object(v.shutil, "which", return_value=None):
            self.assertIsNone(v.probe_video(Path("/x.mp4")))
            self.assertEqual(v.shorts_warnings(Path("/x.mp4")), [])

    def test_as_dict(self):
        data = v.prepare_post("tiktok", title="T", hashtags="a").as_dict()
        self.assertEqual(data["upstream_tags"], ["a"])


if __name__ == "__main__":
    unittest.main()

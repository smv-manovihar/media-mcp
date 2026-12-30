import io
import shutil
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from components.chat import PREVIEW_SIDE, _image_preview, _linkify_content, _without_repeats
from config import settings
from utils import file_link_server


class VideoStreamTest(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.base, ignore_errors=True)
        (self.base / "ok").mkdir()
        self.video = self.base / "ok" / "50% & more #1.mp4"
        self.data = bytes(range(256)) * 4000
        self.video.write_bytes(self.data)
        config = settings.Config(user_allowed_paths=[self.base / "ok"])
        patch = mock.patch.object(settings, "load_config", lambda: config)
        patch.start()
        self.addCleanup(patch.stop)

    def get(self, url, part=None):
        request = urllib.request.Request(url, headers={"Range": part} if part else {})
        try:
            with urllib.request.urlopen(request, timeout=5) as reply:
                return reply.status, reply.read(), reply.headers
        except urllib.error.HTTPError as error:
            error.close()
            return error.code, b"", error.headers

    def test_the_whole_video(self):
        status, body, headers = self.get(file_link_server.video_url(self.video))
        self.assertEqual((status, body == self.data, headers["Content-Type"]), (200, True, "video/mp4"))

    def test_only_the_part_the_browser_asks_for(self):
        url, size = file_link_server.video_url(self.video), len(self.data)
        for part, expected, where in (
            ("bytes=0-99", self.data[:100], f"bytes 0-99/{size}"),
            ("bytes=1000000-", self.data[1000000:], f"bytes 1000000-{size - 1}/{size}"),
            ("bytes=-50", self.data[-50:], f"bytes {size - 50}-{size - 1}/{size}"),
            ("bytes=10-99999999", self.data[10:], f"bytes 10-{size - 1}/{size}"),
        ):
            with self.subTest(part):
                status, body, headers = self.get(url, part)
                self.assertEqual((status, body == expected, headers["Content-Range"]), (206, True, where))
        self.assertEqual(self.get(url, f"bytes={size}-")[0], 416)

    def test_links_in_answers(self):
        good = f'<open path="{self.video.as_posix()}">'
        link = _linkify_content(good)
        self.assertRegex(link, '^<a target="_self".*/open[?]action=open.*</a>$')
        # Models sometimes put the tag in backticks, which showed the link as code.
        self.assertEqual(_linkify_content(f"See `{good}`."), f"See {link}.")
        self.assertEqual(_linkify_content(f"```\n{good}\n```"), link)
        self.assertEqual(_linkify_content(f"Write `use {good} here`"), f"Write `use {good} here`")
        self.assertEqual(_linkify_content('`<render path="D:/a.jpg">`'), '<render path="D:/a.jpg">')

        outside = self.base / "report.pptx"
        outside.write_text("x")
        tag = f'<reveal path="{outside.as_posix()}">'
        self.assertEqual(_linkify_content(tag), "**report.pptx**")
        self.addCleanup(file_link_server._attached.clear)
        file_link_server.allow_attached([str(outside)])
        self.assertIn("action=reveal", _linkify_content(tag))
        # What each link does is in its text, not only in the address.
        self.assertIn(">📂 Show report.pptx in folder</a>", _linkify_content(tag))
        self.assertIn(">📄 Open report.pptx</a>", _linkify_content(tag.replace("reveal", "open")))
        folder = f'<reveal path="{self.base.as_posix()}/ok">'
        self.assertIn(">📂 Open folder ok</a>", _linkify_content(folder))

    def test_an_answer_shows_the_same_file_only_once(self):
        for tag in ('<render path="D:/a/Sea.jpg">', '<img src="D:/a/Sea.jpg"/>', "<render>D:/a/Sea.jpg</render>",
                    '<video path="D:/a/Sea.jpg"></video>'):
            self.assertEqual(_without_repeats(f"It is {tag}."), f"It is {tag}.")
            self.assertEqual(_without_repeats(f"{tag} and {tag}"), f'{tag} and <open path="D:/a/Sea.jpg">')
        two = '<render path="D:/a.jpg"> and <render path="D:/b.jpg">'
        self.assertEqual(_without_repeats(two), two)

    def test_other_files_are_not_served(self):
        outside, document = self.base / "outside.mp4", self.base / "ok" / "notes.txt"
        for file in (outside, document):
            file.write_text("private")
            self.assertIsNone(file_link_server.video_url(file))
        url = file_link_server.video_url(self.video)
        start, _, token = url.partition("?")[0], None, url.rpartition("t=")[2]
        for path in (outside, document, self.base / "ok" / ".." / "outside.mp4", self.base / "ok"):
            query = urllib.parse.urlencode({"path": str(path), "t": token})
            self.assertEqual(self.get(f"{start}?{query}")[0], 404, path)
        self.assertEqual(self.get(url.replace(token, "wrong"))[0], 403)


class ImagePreviewTest(unittest.TestCase):
    def preview(self, name, image, **options):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / name
            image.save(path, **options)
            return Image.open(io.BytesIO(_image_preview(str(path), path.stat().st_mtime)))

    def test_large_photos_are_shrunk_and_turned_upright(self):
        exif = Image.Exif()
        exif[0x0112] = 6  # Taken with the camera on its side.
        shown = self.preview("a.jpg", Image.new("RGB", (4000, 2000), "red"), exif=exif)
        self.assertEqual((shown.size, shown.format), ((PREVIEW_SIDE // 2, PREVIEW_SIDE), "JPEG"))

    def test_transparency_is_kept_and_small_images_keep_their_size(self):
        shown = self.preview("a.png", Image.new("RGBA", (30, 20), (0, 0, 0, 0)))
        self.assertEqual((shown.size, shown.mode), ((30, 20), "RGBA"))
        self.assertEqual(self.preview("a.gif", Image.new("P", (30, 20))).mode, "RGB")


if __name__ == "__main__":
    unittest.main()

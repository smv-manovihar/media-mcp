import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image
from streamlit.testing.v1 import AppTest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from components import chat, file_rows
from components.file_rows import describe_size, file_kind


def page(paths):
    from components.chat import _display_user_files

    _display_user_files(paths, "test")


class FileRowTest(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.base, ignore_errors=True)
        (self.base / "a.pptx").write_text("x")
        (self.base / "b.pdf").write_text("x")
        Image.new("RGB", (40, 30)).save(self.base / "c.jpg")
        self.on_this_computer(True)

    def on_this_computer(self, answer):
        patch = mock.patch.object(chat, "is_this_computer", lambda: answer)
        patch.start()
        self.addCleanup(patch.stop)

    def show(self, *names):
        paths = [str(self.base / name) for name in names]
        app = AppTest.from_function(page, args=(paths if len(paths) > 1 else paths[0],), default_timeout=30).run()
        self.assertFalse(app.exception)
        return app

    def test_one_file_is_just_a_row(self):
        app = self.show("a.pptx")
        self.assertEqual((len(app.expander), app.button[0].label), (0, "**a.pptx** :gray[Presentation · 1 byte]"))

    def test_several_files_can_be_folded_away(self):
        app = self.show("a.pptx", "b.pdf", "c.jpg", "gone.txt")
        self.assertRegex(app.expander[0].label, r"^4 files :gray\[· .+\]$")
        buttons = app.expander[0].button
        self.assertEqual([b.label.split("**")[1] if b.label else "" for b in buttons], ["a.pptx", "", "b.pdf", "", "c.jpg", "", "gone.txt"])
        self.assertEqual([b.disabled for b in buttons], [False] * 6 + [True])
        self.assertIn("Moved or deleted", buttons[6].label)

    def test_photos_and_videos_are_only_loaded_when_opened(self):
        (self.base / "d.mp4").write_text("x")
        for name, kind in (("c.jpg", "Image"), ("d.mp4", "Video")):
            with mock.patch.object(chat, "_display_image_with_exif_fix") as photo, \
                    mock.patch.object(chat, "_render_video_player") as video:
                app = self.show(name)
                self.assertIn(f"**{name}** :gray[{kind}", app.button[0].label)
                self.assertEqual((photo.called, video.called), (False, False))
                app.button[0].click().run()
                self.assertFalse(app.exception)
                self.assertEqual((photo.called, video.called), (kind == "Image", kind == "Video"))
                self.assertIn("Open in app", [b.label for b in app.button])

    def test_a_click_opens_the_file(self):
        with mock.patch.object(file_rows, "open_path", return_value=(True, "")) as opened, \
                mock.patch.object(file_rows, "reveal_path", return_value=(False, "gone")) as shown:
            app = self.show("a.pptx")
            app.button[0].click().run()
            opened.assert_called_once_with(str(self.base / "a.pptx"))
            app.button[1].click().run()
            shown.assert_called_once_with(str(self.base / "a.pptx"))
            self.assertIn("gone", app.toast[0].value)

    def test_nothing_opens_from_another_computer(self):
        self.on_this_computer(False)
        app = self.show("a.pptx")
        self.assertEqual([b.disabled for b in app.button], [True])

    def test_a_copy_can_be_downloaded_from_another_computer(self):
        self.on_this_computer(False)
        with mock.patch.object(chat, "is_copy", lambda path: True):
            app = self.show("a.pptx")
        self.assertEqual((len(app.button), len(app.get("download_button"))), (0, 1))

    def test_a_name_is_not_read_as_markdown(self):
        (self.base / "a_[b]_c.txt").write_text("x")
        self.assertIn(r"**a\_\[b\]\_c.txt**", self.show("a_[b]_c.txt").button[0].label)

    def test_sizes(self):
        self.assertEqual([describe_size(n) for n in (5, 2048, 2.5 * 1024**2, 30 * 1024**2, 3 * 1024**3)],
                         ["5 bytes", "2 KB", "2.5 MB", "30 MB", "3.0 GB"])

    def test_kinds(self):
        names = ("a.JPG", "a.mp4", "a.PPTX", "a.csv", "a.pdf", "a.unknown", "a")
        self.assertEqual([file_kind(Path(n)) for n in names], ["image", "video", "slides", "table", "pdf", "other", "other"])


if __name__ == "__main__":
    unittest.main()

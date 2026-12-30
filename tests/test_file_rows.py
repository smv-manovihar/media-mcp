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


if __name__ == "__main__":
    unittest.main()

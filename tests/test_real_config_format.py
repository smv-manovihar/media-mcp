import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from utils.folder_guard import make_guard


class RealConfigFormatTest(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.base, ignore_errors=True)
        self.photos = self.base / "photos"
        self.private = self.base / "private"
        self.photos.mkdir()
        self.private.mkdir()
        (self.photos / "beach.jpg").write_text("beach")
        (self.private / "keys.json").write_text("secret")
        self.config = self.base / "config.json"

    def write(self, data):
        self.config.write_text(json.dumps(data), encoding="utf-8")

    def test_user_allowed_paths_from_project_config_shape(self):
        self.write({"system": {"allowed_paths": []}, "user": {"allowed_paths": [str(self.photos)]}})
        guard = make_guard(self.config)
        self.assertEqual(Path(guard(self.photos / "beach.jpg")).read_text(), "beach")
        with self.assertRaises(PermissionError):
            guard(self.private / "keys.json")

    def test_user_section_without_allowed_paths_is_wrong_format(self):
        self.write({"user": {"media_index_allowed_paths": [str(self.photos)]}})
        with self.assertRaises(Exception) as ctx:
            make_guard(self.config)(self.photos / "beach.jpg")
        self.assertEqual(ctx.exception.reason, "wrong format")

    def test_user_section_must_be_an_object(self):
        self.write({"user": [str(self.photos)]})
        with self.assertRaises(Exception) as ctx:
            make_guard(self.config)(self.photos / "beach.jpg")
        self.assertEqual(ctx.exception.reason, "wrong format")


if __name__ == "__main__":
    unittest.main()

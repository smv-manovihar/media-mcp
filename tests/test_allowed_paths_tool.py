import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from config import settings
from servers import files


class AllowedPathsToolTest(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.base, ignore_errors=True)
        patches = (
            mock.patch.object(settings, "CONFIG_FILE_PATH", self.base / "config.json"),
            mock.patch.object(settings, "DEFAULT_ALLOWED_PATHS", []),
        )
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        (self.base / "Photos").mkdir()

    def allow(self, count, folders=2):
        single = []
        for number in range(count):
            file = self.base / f"docs {number % folders}" / f"Report {number:03}.pdf"
            file.parent.mkdir(exist_ok=True)
            file.write_text("x")
            single.append(str(file))
        photos = str(self.base / "Photos")
        user = {"allowed_paths": [photos, *single], "media_index_allowed_paths": [photos]}
        (self.base / "config.json").write_text(json.dumps({"user": user}))

    def names(self, **arguments):
        return [Path(p).name for p in files.allowed_paths(**arguments)["allowed_paths"]]

    def test_many_files_are_counted(self):
        self.allow(500)
        result = files.allowed_paths()
        self.assertLess(len(json.dumps(result)), 1500)
        self.assertEqual(result["allowed_paths"][0], (self.base / "Photos").as_posix())
        self.assertEqual([entry["only_single_files"] for entry in result["allowed_paths"][1:]], [250, 250])
        self.assertIn("contains", result["note"])

    def test_pages(self):
        self.allow(120, folders=120)
        found, page = [], 0
        while not page or result["has_more"]:
            page += 1
            result = files.allowed_paths(page=page)
            self.assertLessEqual(len(result["allowed_paths"]), files.ALLOWED_PER_PAGE)
            self.assertEqual("media_indexed_paths" in result, page == 1)
            found += result["allowed_paths"]
        self.assertEqual((page, len(found)), (3, 121))

    def test_filter(self):
        self.allow(500)
        self.assertEqual(self.names(contains="report 04"), [f"Report 04{n}.pdf" for n in (0, 2, 4, 6, 8, 1, 3, 5, 7, 9)])
        in_folder = files.allowed_paths(contains=str(self.base / "docs 1") + "\\")
        self.assertEqual((len(in_folder["allowed_paths"]), in_folder["total_pages"]), (50, 5))
        # A path inside an allowed folder finds that folder.
        self.assertEqual(self.names(contains=str(self.base / "Photos" / "2024" / "cat.jpg")), ["Photos"])
        self.assertEqual(self.names(contains=str(self.base / "Photos 2")), [])


if __name__ == "__main__":
    unittest.main()

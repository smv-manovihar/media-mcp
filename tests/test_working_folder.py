"""The folder that a chat starts in: short paths, what the tools and the user are told, and photo search in it."""
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
_connect = sqlite3.connect
# Importing the database module opens the real one, so it gets one in memory instead.
with mock.patch("sqlite3.connect", lambda *_, **__: _connect(":memory:", check_same_thread=False)), \
        mock.patch("chromadb.PersistentClient"):
    from client import working_folder
from config.settings import Config
from servers import access, files
from utils.folder_filter import in_folder, nearest


class FolderTest(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.base, ignore_errors=True)
        self.goa = self.base / "Photos" / "Goa"
        self.goa.mkdir(parents=True)
        config = Config(user_allowed_paths=[self.base / "Photos"])
        patch = mock.patch.object(working_folder, "load_config", lambda: config)
        patch.start()
        self.addCleanup(patch.stop)

    def test_short_paths_count_from_it(self):
        full = lambda **args: working_folder.full_paths(args, self.goa)
        at = lambda name: (self.goa / name).as_posix()
        self.assertEqual(full(path="a.jpg", full_path=True), {"path": at("a.jpg"), "full_path": True})
        self.assertEqual(full(path=".")["path"], self.goa.as_posix())
        self.assertEqual(full(path="../b.jpg")["path"], (self.goa.parent / "b.jpg").as_posix())
        self.assertEqual(full(src=["a.jpg", "sub/b.jpg"], dest="old"), {"src": [at("a.jpg"), at("sub/b.jpg")], "dest": at("old")})
        self.assertEqual(full(moves=[{"src": "a", "dest": "b"}, "odd"]), {"moves": [{"src": at("a"), "dest": at("b")}, "odd"]})
        for path in (str(self.base / "x"), "~/x", "", "  ", None, 3):
            self.assertEqual(full(path=path)["path"], path)
        if os.name == "nt":
            self.assertEqual([full(path=path)["path"] for path in ("C:a", "/a", r"\\\\pc\\share")], ["C:a", "/a", r"\\\\pc\\share"])
        self.assertEqual(full(query="a.jpg", content="b.txt"), {"query": "a.jpg", "content": "b.txt"})  # Not paths.

    def test_only_a_folder_that_may_be_used(self):
        self.assertEqual(working_folder.check(f'"{self.goa}"'), self.goa)
        self.assertTrue(self.fails(self.base).outside)
        self.assertTrue(self.fails(self.goa / ".." / ".." / "away").outside)
        for text in (self.goa / "gone", "Goa", "", "  "):
            self.assertFalse(self.fails(text).outside)
        with mock.patch.object(working_folder, "holds_settings", lambda _: True):
            self.fails(self.goa)

    def fails(self, text):
        with self.assertRaises(working_folder.NotUsable) as caught:
            working_folder.check(str(text))
        return caught.exception

    def test_a_link_out_of_it_is_refused(self):
        away = self.base / "away"
        away.mkdir()
        try:
            os.symlink(away, self.goa / "link", target_is_directory=True)
        except OSError:
            self.skipTest("Links can't be made here")
        self.fails(self.goa / "link")

    def test_what_the_assistant_is_told(self):
        self.assertEqual(working_folder.describe(""), "")
        self.assertIn(self.goa.as_posix(), working_folder.describe(str(self.goa)))
        self.assertIn("can't be used", working_folder.describe(str(self.goa / "gone")))

    def test_what_the_tool_says(self):
        with access.answering("one"):
            self.assertIsNone(files.current_directory()["path"])
            access.open_folder("one", self.goa)
            self.assertEqual(files.current_directory(), {"path": self.goa.as_posix()})
            with access.answering("two"):
                self.assertIsNone(files.current_directory()["path"])
        with access.answering("one"):  # It ended with that answer.
            self.assertIsNone(files.current_directory()["path"])


class SearchTest(unittest.TestCase):
    def test_only_files_inside(self):
        db = _connect(":memory:")
        self.addCleanup(db.close)
        db.execute("CREATE TABLE files (path TEXT)")
        inside = os.path.join("D:", "100%_a")
        paths = [os.path.join(inside, "x.jpg"), os.path.join(inside.upper(), "s", "y.jpg"), os.path.join("D:", "100%_ab", "x.jpg"), os.path.join("D:", "100zza", "x.jpg")]
        db.executemany("INSERT INTO files VALUES (?)", [(path,) for path in paths])
        condition, start = in_folder(inside)
        self.assertEqual([row[0] for row in db.execute(f"SELECT f.path FROM files f WHERE {condition}", start)], paths[:2])
        condition, start = in_folder(None)
        self.assertEqual(len(db.execute(f"SELECT f.path FROM files f WHERE {condition}", start).fetchall()), 4)

    def test_looks_further_until_there_are_enough(self):
        matches, asked = [number for number in range(1000)], []

        def find(number):
            asked.append(number)
            return [match for match in matches[:number] if match % 100 == 99], min(number, len(matches))

        self.assertEqual(nearest(find, 3, "folder"), [99, 199, 299])
        self.assertEqual(asked, [3, 100, 600])
        self.assertEqual(len(nearest(find, 50, "folder")), 10)  # There are no more.
        asked.clear()
        nearest(find, 3, None)
        self.assertEqual(asked, [3])


if __name__ == "__main__":
    unittest.main()

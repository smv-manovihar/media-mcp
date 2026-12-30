import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from servers import files
from utils import database


class FileIndexTest(unittest.TestCase):
    """Moves, deletes and searches must keep the index in step with the disk."""

    def setUp(self):
        self.base = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.base, ignore_errors=True)
        db = database.SQLiteDB(str(self.base / "index.sqlite"))
        self.addCleanup(db.close_thread_conn)
        self.vectors = mock.Mock()
        for patch in (
            mock.patch.object(database, "db", db),
            mock.patch.object(database, "chroma_coll", self.vectors),
            mock.patch.object(files, "safe_path", lambda p, **_: Path(p)),
            mock.patch.object(files, "safe_paths", lambda p, **_: [Path(x) for x in ([p] if isinstance(p, str) else p)]),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        database._initialize_schema()

    def add(self, name, content=None, kind="document"):
        path = self.base / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content or name)
        with database.db.cursor() as cur:
            cur.execute(
                "INSERT INTO files (hash, path, file_type, added_at, updated_at) VALUES (?, ?, ?, '', '')",
                (f"hash of {content or name}", str(path), kind),
            )

    def indexed(self):
        with database.db.cursor() as cur:
            cur.execute("SELECT path FROM files ORDER BY path")
            return [Path(row[0]).relative_to(self.base).as_posix() for row in cur.fetchall()]

    def path(self, name):
        return str(self.base / name)

    def assertInStep(self, *expected):
        self.assertEqual(self.indexed(), sorted(expected))
        for name in expected:
            self.assertTrue((self.base / name).is_file(), f"{name} is indexed but not on disk")

    def test_moving_a_folder(self):
        self.add("trip/a.txt")
        self.add("trip/day 1/b.txt")
        self.add("trip-2025/c.txt")
        self.assertEqual(files.move(self.path("trip"), self.path("moved")), {"success": True})
        self.assertInStep("moved/a.txt", "moved/day 1/b.txt", "trip-2025/c.txt")

    def test_moving_a_folder_into_another(self):
        self.add("trip/a.txt")
        (self.base / "albums").mkdir()
        self.assertEqual(files.move(self.path("trip"), self.path("albums")), {"success": True})
        self.assertInStep("albums/trip/a.txt")

    def test_batch_moving_folders(self):
        self.add("trip/a.txt")
        self.add("trip-2025/b.txt")
        (self.base / "albums").mkdir()
        moves = [
            {"src": self.path("trip"), "dest": self.path("renamed")},
            {"src": self.path("trip-2025"), "dest": self.path("albums")},
        ]
        self.assertEqual(files.batch_move(moves), {"success": True})
        self.assertInStep("renamed/a.txt", "albums/trip-2025/b.txt")

    def test_moving_over_an_indexed_file(self):
        self.add("a.txt")
        self.add("b.txt")
        self.assertEqual(files.move(self.path("a.txt"), self.path("b.txt")), {"success": True})
        self.assertInStep("b.txt")
        self.assertEqual((self.base / "b.txt").read_text(), "a.txt")

    def test_moving_a_file_onto_itself(self):
        self.add("a.txt")
        files.move(self.path("a.txt"), self.path("a.txt"))
        self.assertInStep("a.txt")

    def test_deleting_a_folder_leaves_similar_names_alone(self):
        for name in ("trip/a.txt", "trip-2025/b.txt", "trip_1/c.txt", "tripX1/d.txt"):
            self.add(name)
        files.delete(self.path("trip"), recursive=True)
        self.assertInStep("trip-2025/b.txt", "trip_1/c.txt", "tripX1/d.txt")
        # "_" and "%" are wildcards in SQL, but ordinary characters in names.
        files.delete(self.path("trip_1"), recursive=True)
        self.assertInStep("trip-2025/b.txt", "tripX1/d.txt")

    def test_deleting_one_copy_keeps_the_other(self):
        self.add("a.jpg", "same", "image")
        self.add("copy.jpg", "same", "image")
        files.delete(self.path("copy.jpg"))
        self.assertInStep("a.jpg")
        self.vectors.delete.assert_not_called()
        files.delete(self.path("a.jpg"))
        self.assertInStep()
        self.vectors.delete.assert_called_once_with(ids=["hash of same"])

    def test_searching_a_folder(self):
        for name in ("trip/a.txt", "trip/day/b.txt", "trip-2025/c.txt"):
            self.add(name)
        found = files.search_files(self.path("trip"))
        self.assertEqual(sorted(Path(p).as_posix() for p in found.get("results", [])), ["a.txt", "day/b.txt"], found)
        found = files.search_files(self.path("trip"), recursive=False)
        self.assertEqual(found.get("results"), ["a.txt"], found)
        found = files.search_files(self.path("trip"), full_path=True)
        self.assertIn((self.base / "trip/day/b.txt").as_posix(), found["results"])

    def test_deleted_files_are_not_found(self):
        for number in range(5):
            self.add(f"trip/{number}.txt")
        (self.base / "trip/0.txt").unlink()  # Outside the app, so the index still has it.
        found = files.search_files(self.path("trip"), page_size=2)
        self.assertEqual((found["results"], found["total_matches"], found["total_pages"]), (["1.txt", "2.txt"], 4, 2))
        found = files.search_files(self.path("trip"), page_size=2, page=2)
        self.assertEqual((found["results"], found["has_more"]), (["3.txt", "4.txt"], False))


if __name__ == "__main__":
    unittest.main()

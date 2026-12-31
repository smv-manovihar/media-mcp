import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from config import settings
from utils import database, fileops_utils


class ScannerTest(unittest.TestCase):
    """Scans with a temporary index, real files and a stand-in for the vectors."""

    module = fileops_utils

    def setUp(self):
        self.base = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.base, ignore_errors=True)
        db = database.SQLiteDB(str(self.base / "index.sqlite"))
        self.addCleanup(db.close_thread_conn)
        self.photos = self.base / "photos"
        self.photos.mkdir()
        self.vectors = set()
        collection = mock.Mock()
        collection.upsert.side_effect = lambda ids, embeddings: self.vectors.update(ids)
        collection.get.side_effect = lambda ids, include: {"ids": [i for i in ids if i in self.vectors]}
        collection.delete.side_effect = lambda ids: self.vectors.difference_update(ids)
        for patch in (
            mock.patch.object(database, "db", db),
            mock.patch.object(database, "chroma_coll", collection),
            mock.patch.object(settings, "DEFAULT_EXCLUSIONS", ["skip"]),
            mock.patch.object(self.module, "load_config", settings.Config),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        database._initialize_schema()

    def indexed(self):
        with database.db.cursor() as cur:
            cur.execute("SELECT path FROM files ORDER BY path")
            return [Path(row[0]).relative_to(self.photos).as_posix() for row in cur.fetchall()]


class FileScannerTest(ScannerTest):
    def scan(self, prune=True):
        return fileops_utils.scan_files([str(self.photos)], prune=prune)

    def write(self, name, content="same"):
        path = self.photos / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(content)
        return path

    def test_deleting_a_copy_keeps_the_others(self):
        for prune in (True, False):
            with self.subTest(prune=prune):
                self.write("a.txt"), self.write("b.txt")
                copy = self.write("c.txt")
                self.scan(prune)
                self.assertEqual(self.indexed(), ["a.txt", "b.txt", "c.txt"])
                copy.unlink()
                self.assertEqual(self.scan(prune)["deleted"], 1)
                self.assertEqual(self.indexed(), ["a.txt", "b.txt"])

    def test_an_excluded_copy_does_not_affect_the_others(self):
        self.write("a.txt"), self.write("b/b.txt")
        self.scan()
        with mock.patch.object(settings, "DEFAULT_EXCLUSIONS", ["b"]):
            self.scan()
        self.assertEqual(self.indexed(), ["a.txt"])

    def test_exclusions_ignore_what_the_scanned_folder_is_in(self):
        root = self.base / "skip" / "library"
        (root / "skip").mkdir(parents=True)
        (root / "a.txt").write_text("a")
        (root / "skip" / "b.txt").write_text("b")
        for prune in (True, False, True):
            result = fileops_utils.scan_files([str(root)], prune=prune)
            with database.db.cursor() as cur:
                names = [Path(row[0]).name for row in cur.execute("SELECT path FROM files")]
            self.assertEqual(names, ["a.txt"], result)
        config = settings.Config(user_allowed_paths=[root])
        with mock.patch.object(fileops_utils, "load_config", lambda: config):
            self.assertEqual(fileops_utils.scan_files([], prune=True)["excluded"], 0)
            # A single file of such a folder.
            self.assertEqual(fileops_utils.scan_files([str(root / "a.txt")], prune=None)["found"], 1)

    def test_updating_one_file_leaves_the_others_alone(self):
        from servers import files

        gone, written = self.write("a.txt", "a"), self.write("b.txt", "b")
        self.scan()
        gone.unlink()
        files._reindex(written)
        self.assertEqual(self.indexed(), ["a.txt", "b.txt"])

    def test_removing_duplicates_updates_the_index(self):
        from utils.deduplication import clean_duplicate_uploads

        self.write("a.txt"), self.write("b.txt")
        self.scan()
        self.assertEqual(clean_duplicate_uploads(str(self.photos))["duplicates_removed"], 1)
        self.assertEqual(len(self.indexed()), 1)

    def test_a_moved_file(self):
        moved = self.write("a.txt")
        self.write("b.txt")
        self.scan()
        moved.rename(self.photos / "c.txt")
        self.scan()
        self.assertEqual(self.indexed(), ["b.txt", "c.txt"])

    def test_a_new_copy_of_a_file_that_then_changed(self):
        self.write("b.txt", "old")
        self.scan()
        self.write("a.txt", "old"), self.write("b.txt", "something new")
        self.scan()
        self.assertEqual(self.indexed(), ["a.txt", "b.txt"])

    def test_a_vector_store_problem_does_not_stop_the_scan(self):
        path = self.write("a.png")
        self.scan()
        path.unlink()
        with mock.patch.object(database.chroma_coll, "delete", side_effect=RuntimeError("busy")):
            self.assertEqual(self.scan()["deleted"], 1)
        self.assertEqual(self.indexed(), [])

    def test_a_second_scan_changes_nothing(self):
        self.write("a.txt"), self.write("b.txt")
        self.scan()
        result = self.scan()
        self.assertEqual((result["new"], result["updated"], result["deleted"]), (0, 0, 0))


class ImageScannerTest(ScannerTest):
    @classmethod
    def setUpClass(cls):
        from utils import image_search_utils

        cls.module = image_search_utils

    def setUp(self):
        super().setUp()
        patch = mock.patch.object(self.module, "embed", lambda paths: np.zeros((len(paths), 4)))
        patch.start()
        self.addCleanup(patch.stop)

    def scan(self, prune=True):
        return self.module.scan_images([str(self.photos)], prune=prune)

    def draw(self, name, color="red", size=(8, 8)):
        path = self.photos / name
        Image.new("RGB", size, color).save(path)
        return path

    def assertSearchable(self, **widths):
        """Exactly these images are indexed, with their current width and vector."""
        with database.db.cursor() as cur:
            cur.execute("SELECT f.path, i.width, f.hash FROM files f LEFT JOIN images i ON i.file_id = f.id")
            rows = cur.fetchall()
        self.assertEqual({Path(path).stem: width for path, width, _ in rows}, widths)
        self.assertEqual(self.vectors, {file_hash for _, _, file_hash in rows})

    def test_copies_are_all_indexed_and_stay_that_way(self):
        self.draw("a.png")
        self.scan()
        self.draw("b.png")
        self.scan()
        self.assertEqual(self.indexed(), ["a.png", "b.png"])
        result = self.scan()
        self.assertEqual(self.indexed(), ["a.png", "b.png"])
        self.assertEqual((result["new_media_count"], result["updated_media_count"]), (0, 0))

    def test_single_photos(self):
        for name in ("a.jpg", "b.jpg"):
            Image.new("RGB", (8, 8), "red" if name == "a.jpg" else "blue").save(self.photos / name)
        one = str(self.photos / "a.jpg")
        for paths in ([one], [one], [one, str(self.photos)]):  # Also when its folder is listed too.
            self.module.scan_images(paths, prune=True)
            self.assertEqual(self.indexed(), ["a.jpg"] if len(paths) == 1 else ["a.jpg", "b.jpg"])

    def test_deleting_a_copy_keeps_the_other_and_its_vector(self):
        for prune in (True, False):
            with self.subTest(prune=prune):
                original, copy = self.draw("a.png"), self.draw("b.png")
                self.scan(prune)
                copy.unlink()
                self.scan(prune)
                self.assertEqual(self.indexed(), ["a.png"])
                self.assertEqual(len(self.vectors), 1)
                original.unlink()
                self.scan(prune)
                self.assertEqual(self.indexed(), [])
                self.assertEqual(self.vectors, set())

    def test_an_edited_image(self):
        self.draw("a.png")
        self.scan()
        self.draw("a.png", "blue", size=(20, 8))
        self.assertEqual(self.scan()["updated_media_count"], 1)
        self.assertSearchable(a=20)

    def test_an_edited_image_that_the_file_scan_sees_first(self):
        self.draw("a.png")
        self.scan()
        self.draw("a.png", "blue", size=(20, 8))
        with mock.patch.object(fileops_utils, "load_config", settings.Config):
            fileops_utils.scan_files([str(self.photos)])
        self.scan()
        self.assertSearchable(a=20)

    def test_editing_one_copy_leaves_the_other_searchable(self):
        self.draw("a.png"), self.draw("b.png")
        self.scan()
        self.draw("b.png", "blue", size=(20, 8))
        self.scan()
        self.assertSearchable(a=8, b=20)
        self.assertEqual(len(self.vectors), 2)

    def test_images_that_lost_their_vector_are_repaired(self):
        self.draw("a.png"), self.draw("b.png", "blue")
        self.scan()
        self.vectors.clear()
        # A scan of one image must not start working through all the others.
        self.module.scan_images([str(self.photos / "a.png")])
        self.assertEqual(len(self.vectors), 1)
        self.scan()
        self.assertSearchable(a=8, b=8)

    def test_a_group_of_unreadable_images_does_not_block_the_rest(self):
        for i in range(8):
            self.draw(f"a{i}.png", (i, 0, 0))
        self.draw("b.png", "blue")

        def embed(paths):  # Like the real one, it fails before the model is loaded.
            if any(Path(p).name.startswith("a") for p in paths):
                raise OSError("broken image")
            return np.zeros((len(paths), 4))

        with mock.patch.object(self.module, "embed", embed), \
                mock.patch.object(self.module, "_model", None), \
                mock.patch.object(self.module, "get_model_and_processor"):
            self.assertEqual(self.scan()["skipped_media_count"], 8)
        self.assertEqual(len(self.vectors), 1)

    def test_one_unreadable_image_does_not_block_the_repair(self):
        self.draw("a.png"), self.draw("b.png", "blue")
        self.scan()
        self.vectors.clear()

        def embed(paths):
            if any(p.endswith("a.png") for p in paths):
                raise OSError("broken image")
            return np.zeros((len(paths), 4))

        with mock.patch.object(self.module, "embed", embed):
            self.assertEqual(self.scan()["skipped_media_count"], 1)
        self.assertEqual(len(self.vectors), 1)

    def test_a_moved_image(self):
        self.draw("a.png").rename(self.photos / "old.png")
        self.scan()
        (self.photos / "old.png").rename(self.photos / "new.png")
        self.scan()
        self.assertEqual(self.indexed(), ["new.png"])
        self.assertEqual(len(self.vectors), 1)


if __name__ == "__main__":
    unittest.main()

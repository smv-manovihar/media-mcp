"""What scans do for the library page: progress, cancelling, and not touching what they weren't asked about."""
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_scanners
from config import settings
from utils import database, fileops_utils


class LibraryScanTest(test_scanners.ScannerTest):
    @classmethod
    def setUpClass(cls):
        from utils import image_search_utils

        cls.module = image_search_utils

    def setUp(self):
        super().setUp()
        self.embedded = []
        self.patch("embed", self.embed)

    def patch(self, name, value):
        patch = mock.patch.object(self.module, name, value)
        patch.start()
        self.addCleanup(patch.stop)

    def embed(self, paths):
        if any("broken" in path for path in paths):
            raise OSError("broken image")
        self.embedded += paths
        return np.zeros((len(paths), 4))

    def draw(self, name, color="red", folder=None):
        path = (folder or self.photos) / name
        Image.new("RGB", (8, 8), color).save(path)
        return path

    def scan(self, **options):
        return self.module.scan_images([str(self.photos)], **{"prune": True, **options})

    def test_one_broken_image_does_not_stop_the_others(self):
        self.draw("a.png"), self.draw("broken.png", "blue"), self.draw("c.png", "green")
        result = self.scan()
        self.assertEqual((result["new_media_count"], result["skipped_media_count"]), (3, 1))
        self.assertEqual(len(self.vectors), 2)

    def test_unchanged_photos_are_not_read_again(self):
        self.draw("a.png")
        self.scan()
        with mock.patch.object(self.module.exif_utils, "get_exif_data") as read:
            self.assertEqual(self.scan()["updated_media_count"], 0)
        read.assert_not_called()

    def test_progress_and_cancelling_while_photos_are_analysed(self):
        for number in range(20):
            self.draw(f"{number}.png", (number * 10, 0, 0))
        cancel, steps = threading.Event(), []

        def progress(done, total, step):
            steps.append((done, total, step))
            if step.startswith("Analysing photos ("):
                cancel.set()

        self.scan(progress_callback=progress, cancel_event=cancel)
        self.assertEqual(len(self.embedded), 8)  # The first few, and then it stops.
        self.assertIn((8, 20, "Analysing photos (8/20)"), steps)

    def test_a_scan_leaves_photos_that_are_elsewhere_out_of_search(self):
        elsewhere = self.base / "documents"
        elsewhere.mkdir()
        self.draw("private.png", "blue", folder=elsewhere)
        with mock.patch.object(fileops_utils, "load_config", settings.Config):
            fileops_utils.scan_files([str(elsewhere)])  # Only for the assistant.
        self.draw("a.png")
        self.scan()
        self.assertEqual([Path(path).name for path in self.embedded], ["a.png"])

    def test_what_is_on_a_drive_that_is_gone_is_kept(self):
        self.draw("a.png")
        self.scan()
        listed = settings.Config(user_media_index_allowed_paths=[self.photos])
        self.photos.rename(self.base / "unplugged")
        for module in (self.module, fileops_utils):
            with mock.patch.object(module, "load_config", lambda: listed):
                scan = self.module.scan_images if module is self.module else fileops_utils.scan_files
                self.assertFalse(scan([str(self.base / "unplugged")], prune=True).get("error"))
        with database.db.cursor() as cur:
            self.assertEqual(cur.execute("SELECT COUNT(*) FROM files WHERE path LIKE '%photos%'").fetchone()[0], 1)

    def test_others_can_write_while_a_scan_runs(self):
        self.draw("a.png"), self.draw("b.png", "blue")
        self.scan()
        self.draw("a.png", "green"), self.draw("b.png", "black")  # Changes, so that the scan writes.
        written = []

        def progress(done, total, step):
            if step.startswith("Analysing"):
                other = database.SQLiteDB(database.db.path, timeout=1)
                with other.cursor() as cur:
                    cur.execute("INSERT INTO chat_sessions (id, title, created_at, updated_at) VALUES (?, 'x', '', '')",
                                (str(len(written)),))
                written.append(step)
                other.close_thread_conn()

        self.scan(progress_callback=progress)
        self.assertTrue(written)


if __name__ == "__main__":
    unittest.main()

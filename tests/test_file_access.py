import importlib
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from components import file_access
from config import settings
from config.settings import CONFIG_DIR, PROJECT_ROOT, Config
from servers import access, files
from utils.folder_guard import SettingsError, make_guard
from utils.mentions import find_paths


class TemporaryAccessTest(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.base, ignore_errors=True)
        for name in ("allowed", "private", "private-2"):
            (self.base / name).mkdir()
            (self.base / name / "note.txt").write_text(f"{name} text")
        self.note = self.base / "private" / "note.txt"
        self.config = self.base / "config.json"
        self.config.write_text(json.dumps({"allowed_paths": [str(self.base / "allowed")]}))
        for patch in (
            mock.patch.object(access, "_in_allowed_folder", make_guard(self.config)),
            mock.patch.object(access, "load_config", Config),  # Not what the user of this computer allows.
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def read(self, path):
        return str(files.read_file(str(path)))

    def test_a_single_file_can_be_allowed(self):
        other = self.note.with_name("other.txt")
        other.write_text("other text")
        near = self.note.with_name("note.txt.bak")
        near.write_text("backup")
        self.config.write_text(json.dumps({"allowed_paths": [str(self.note)]}))
        self.assertIn("private text", self.read(self.note))
        files.write_file(str(self.note), "changed", overwrite=True)
        self.assertEqual(self.note.read_text(), "changed")
        for path in (other, near, self.note.parent):
            self.assertFalse(access.can_read(path))
        self.assertIn("Access denied", str(files.list_directory(str(self.note.parent))))
        self.assertIn("Access denied", str(files.move(str(self.note), str(self.note.parent / "moved.txt"))))
        self.assertTrue(self.note.exists())

    def test_the_old_uploads_folder_is_not_allowed_by_itself(self):
        self.assertFalse(access.can_read(PROJECT_ROOT / "uploads" / "note.txt"))

    def test_it_ends_after_the_message(self):
        self.assertIn("Access denied", self.read(self.note))
        with access.allow_reading([self.note]):
            self.assertIn("private text", self.read(self.note))
        self.assertIn("Access denied", self.read(self.note))
        self.assertEqual(access._temporary, {})

    def test_it_ends_when_the_answer_fails(self):
        with self.assertRaises(KeyboardInterrupt), access.allow_reading([self.note]):
            raise KeyboardInterrupt
        self.assertFalse(access.can_read(self.note))

    def test_it_works_after_streamlit_reloads_the_code(self):
        # The page gets a new copy of the module, and the tools keep the old one.
        with mock.patch.dict(sys.modules):
            del sys.modules["servers.access"]
            reloaded = importlib.import_module("servers.access")
        self.assertIsNot(reloaded, access)
        with reloaded.allow_reading([self.note]):
            self.assertIn("private text", self.read(self.note))
        self.assertIn("Access denied", self.read(self.note))

    def test_it_covers_only_what_was_allowed(self):
        other = self.base / "private" / "other.txt"
        other.write_text("x")
        with access.allow_reading([self.note]):
            self.assertFalse(access.can_read(other))
            self.assertFalse(access.can_read(self.note.parent))
        with access.allow_reading([self.note.parent]):
            self.assertTrue(access.can_read(other))
            self.assertFalse(access.can_read(self.base / "private-2" / "note.txt"))
            self.assertFalse(access.can_read(self.base / "private" / ".." / "private-2" / "note.txt"))

    def test_nothing_can_be_changed(self):
        allowed = self.base / "allowed"
        with access.allow_reading([self.base / "private"]):
            for result in (
                files.write_file(str(self.note), "changed", overwrite=True),
                files.delete(str(self.note)),
                files.move(str(self.note), str(allowed)),
                files.batch_move([{"src": str(self.note), "dest": str(allowed / "b.txt")}]),
                files.create_directory(str(self.base / "private" / "new")),
                files.copy_file(str(allowed / "note.txt"), str(self.base / "private")),
                files.deduplicate_uploads(str(self.base / "private")),
            ):
                self.assertIn("not changing it", str(result))
        self.assertEqual(self.note.read_text(), "private text")
        self.assertEqual(os.listdir(self.note.parent), ["note.txt"])

    def test_two_messages_can_allow_the_same_file(self):
        with access.allow_reading([self.note]):
            with access.allow_reading([self.note, self.note]):
                pass
            self.assertTrue(access.can_read(self.note))
        self.assertFalse(access.can_read(self.note))

    def test_the_settings_stay_blocked(self):
        with access.allow_reading([PROJECT_ROOT, CONFIG_DIR / "config.json"]):
            self.assertTrue(access.can_read(PROJECT_ROOT / "README.md"))
            self.assertFalse(access.can_read(CONFIG_DIR / "config.json"))
        self.config.write_text("{broken")
        with access.allow_reading([self.note]), self.assertRaises(SettingsError):
            access.safe_path(self.note, reading=True)


class EnvFileTest(unittest.TestCase):
    """The app's .env holds API keys, also when a folder that holds it is allowed."""

    def setUp(self):
        base = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, base, ignore_errors=True)
        self.project = base / "app"
        (self.project / "sub").mkdir(parents=True)
        config = base / "config.json"
        config.write_text(json.dumps({"allowed_paths": [str(base)]}))
        for patch in (
            mock.patch.object(access, "_in_allowed_folder", make_guard(config)),
            mock.patch.object(access, "_project_dir", self.project),
            mock.patch.object(access, "load_config", Config),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        self.base = base

    def test_the_tools_cannot_use_it(self):
        for path in (self.project / ".env", self.project / "sub" / "prod.env",
                     self.project / ".env.local", self.base / ".env"):
            with self.subTest(path.name):
                path.write_text("API_KEY=x")
                for name in (str(path), f"{path}::$DATA", f"{path}."):
                    self.assertFalse(access.can_read(name), name)
                self.assertIn("Access denied", str(files.read_file(str(path))))
                self.assertIn("Access denied", str(files.copy_file(str(path), str(self.base / "copy.txt"))))

    def test_examples_and_other_folders_stay_usable(self):
        other = self.base / "other"
        other.mkdir()
        for path in (self.project / ".env.example", other / ".env", self.project / "environment.py"):
            path.write_text("x")
            self.assertTrue(access.can_read(path), path)


class NewSettingsTest(unittest.TestCase):
    def test_no_folder_is_allowed_before_the_user_chooses_one(self):
        base = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, base, ignore_errors=True)
        with mock.patch.object(settings, "CONFIG_FILE_PATH", base / "config.json"):
            config = settings.load_config()
        self.assertEqual((config.user_allowed_paths, config.user_media_index_allowed_paths), ([], []))


class ThisComputerTest(unittest.TestCase):
    def test_only_a_local_browser_can_give_permission(self):
        for address, expected in (
            (None, True), ("127.0.0.1", True), ("::1", True), ("::ffff:127.0.0.1", True),
            ("192.168.1.20", False), ("::ffff:192.168.1.20", False), ("unknown", False),
        ):
            with self.subTest(address), mock.patch.object(file_access.st, "context", mock.Mock(ip_address=address)):
                self.assertEqual(file_access.is_this_computer(), expected)


class MentionTest(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.base, ignore_errors=True)
        (self.base / "My Photos").mkdir()
        self.photo = self.base / "My Photos" / "beach day.jpg"
        self.note = self.base / "note.txt"
        for file in (self.photo, self.note):
            file.write_text("x")

    def test_paths_are_found(self):
        photo, note = self.photo, self.note
        for text, expected in (
            (f"{photo}", [photo]),
            (f"What is in {photo} please", [photo]),
            (f'Compare "{photo}" and "{note}".', [photo, note]),
            (f"Compare {photo} and {note}.", [photo, note]),
            (f"Read `{note}`, then ({note})!", [note]),
            (f"List {photo.parent}\nand thanks", [photo.parent]),
            (f"Read {note.as_posix()}", [note]),
        ):
            with self.subTest(text):
                self.assertEqual(find_paths(text), expected)

    def test_other_text_is_left_alone(self):
        for text in (
            "Hello, how are you?", f"{self.base / 'missing.txt'} hello", "See https://example.com/a/b",
            "note.txt", "either/or", r"\\server\share\file.txt", '"\\\\server\\share"', "", "C:\\<>|?*\0",
        ):
            with self.subTest(text):
                self.assertEqual(find_paths(text), [])


if __name__ == "__main__":
    unittest.main()

import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from components import chat
from config import settings
from utils import attachments, chat_store, database, file_link_server


class Uploaded:
    def __init__(self, name, content):
        self.name, self.content = name, content

    def getbuffer(self):
        return memoryview(self.content)


class AttachmentTest(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.base, ignore_errors=True)
        self.photos, self.copies, self.uploads = (self.base / n for n in ("photos", "copies", "uploads"))
        (self.photos / "2024").mkdir(parents=True)
        self.uploads.mkdir()
        db = database.SQLiteDB(str(self.base / "chats.sqlite"))
        self.addCleanup(db.close_thread_conn)
        for target, name, value in (
            (database, "db", db),
            (attachments, "ATTACHMENTS_DIR", self.copies),
            (attachments, "DEFAULT_UPLOADS_DIR", self.uploads),
            (attachments, "_places", lambda: [self.photos]),
            (chat, "is_this_computer", lambda: True),
        ):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        database._initialize_schema()

    def saved(self):
        return sorted(p.name for p in self.copies.rglob("*") if p.is_file())

    def test_the_original_is_used_without_writing_anything(self):
        original = self.photos / "2024" / "Cat.jpg"
        original.write_bytes(b"cat" * 1_000_000)
        (self.photos / "cat.jpg").write_bytes(b"dog" * 1_000_000)  # Same name and size.
        self.assertEqual(chat._locate(Uploaded("Cat.jpg", b"cat" * 1_000_000)), original)
        self.assertEqual((self.saved(), list(self.uploads.iterdir())), ([], []))

    def test_an_older_copy_is_only_the_last_choice(self):
        (self.uploads / "a.txt").write_bytes(b"text")
        self.assertEqual(attachments.find_original("a.txt", b"text"), self.uploads / "a.txt")
        (self.photos / "a.txt").write_bytes(b"text")
        with mock.patch.object(attachments, "_places", lambda: [self.base]):
            self.assertEqual(attachments.find_original("a.txt", b"text"), self.photos / "a.txt")

    def test_settings_are_never_used_in_place(self):
        (self.photos / "config.json").write_bytes(b"{}")
        with mock.patch.object(attachments, "holds_settings", lambda path: True):
            self.assertIsNone(attachments.find_original("config.json", b"{}"))

    def test_the_search_gives_up_in_time(self):
        (self.photos / "a.txt").write_bytes(b"text")
        with mock.patch.object(attachments, "SEARCH_SECONDS", -1):
            self.assertIsNone(attachments.find_original("a.txt", b"text"))

    def test_many_files_share_one_time_limit(self):
        (self.photos / "a.txt").write_bytes(b"text")
        self.assertEqual(chat._locate(Uploaded("a.txt", b"text"), until=0).parent.parent, self.copies)
        self.assertEqual(chat._locate(Uploaded("a.txt", b"text")), self.photos / "a.txt")

    def test_other_computers_do_not_search_this_one(self):
        (self.photos / "a.txt").write_bytes(b"text")
        with mock.patch.object(chat, "is_this_computer", lambda: False):
            path = chat._locate(Uploaded("a.txt", b"text"))
        self.assertEqual((path.parent.parent, path.name, path.read_bytes()), (self.copies, "a.txt", b"text"))

    def test_a_copy_lasts_as_long_as_its_chat(self):
        pasted = Uploaded("image.png", b"pasted")
        path = chat._locate(pasted)
        self.assertEqual(chat._locate(pasted), path)  # Saved once.
        first, second = chat_store.create_session("1"), chat_store.create_session("2")
        chat_store.add_message(first, "user", "Look", file_path=str(path))
        chat_store.add_message(second, "user", "Look", file_path=[str(path), "D:/other.png"])
        chat_store.delete_session(first)
        attachments.remove_unused_copies()
        self.assertEqual(self.saved(), [path.name])
        chat_store.delete_session(second)
        attachments.remove_unused_copies(attachments.UNUSED_AFTER)
        self.assertEqual(self.saved(), [path.name])  # Its message may still be coming.
        attachments.remove_unused_copies()
        self.assertEqual(list(self.copies.iterdir()), [])

    def test_a_name_cannot_leave_the_folder(self):
        self.assertEqual(attachments.save_copy("../../evil.txt", b"x").parent.parent, self.copies)

    def test_only_picked_files_stay_readable(self):
        picked, mentioned = self.photos / "picked.txt", self.photos / "mentioned.txt"
        for file in (picked, mentioned):
            file.write_text("x")
        messages = [
            {"role": "user", "content": f"Compare with {mentioned}", "file_path": [str(picked), str(mentioned)]},
            {"role": "assistant", "content": "Done", "file_path": str(mentioned)},
        ]
        self.assertEqual(chat._attached_files(messages), {picked})

    def test_an_attached_video_plays_from_outside_the_allowed_folders(self):
        video = self.photos / "clip.mp4"
        video.write_bytes(b"video")
        config = settings.Config(user_allowed_paths=[])
        with mock.patch.object(settings, "load_config", lambda: config):
            self.assertIsNone(file_link_server.video_url(video))
            self.addCleanup(file_link_server._attached.clear)
            file_link_server.allow_attached([str(video)])
            self.assertIn("/video?", file_link_server.video_url(video))


if __name__ == "__main__":
    unittest.main()

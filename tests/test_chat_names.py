import shutil
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from client import chat_names
from utils import chat_store, database


class Model:
    """Replies with the given name, once it is allowed to."""

    def __init__(self, reply):
        self.reply, self.prompts, self.go = reply, [], threading.Event()
        self.go.set()

    def invoke(self, prompt):
        self.prompts.append(prompt)
        self.go.wait(5)
        if isinstance(self.reply, Exception):
            raise self.reply
        return SimpleNamespace(text=self.reply)


class ChatNameTest(unittest.TestCase):
    def setUp(self):
        base = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, base, ignore_errors=True)
        db = database.SQLiteDB(str(base / "chats.sqlite"))
        self.addCleanup(db.close_thread_conn)
        self.model = Model("Beach Photos")
        for target, name, value in (
            (database, "db", db),
            (chat_names, "get_llm_model", lambda config: self.model),
        ):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        database._initialize_schema()
        self.chat = chat_store.create_session("find my {beach} photos")
        chat_store.add_message(self.chat, "user", "find my {beach} photos", file_path="D:/a/sea.jpg")
        chat_store.add_message(self.chat, "assistant", "Here they are")

    def wait(self):
        end = time.monotonic() + 5
        while chat_names.being_named():
            self.assertLess(time.monotonic(), end)
            time.sleep(0.01)

    def name(self):
        return chat_store.get_session(self.chat)["title"]

    def test_a_new_chat_is_named_once(self):
        self.assertTrue(chat_names.name_new_chat(self.chat))
        self.wait()
        self.assertEqual(self.name(), "Beach Photos")
        self.assertIn("user: find my {beach} photos\n(attached: sea.jpg)", self.model.prompts[0])
        self.assertFalse(chat_names.name_new_chat(self.chat))

    def test_a_typed_name_is_kept(self):
        self.model.go.clear()
        chat_names.name_new_chat(self.chat)
        chat_store.rename_session(self.chat, "Mine")
        self.model.go.set()
        self.wait()
        self.assertEqual(self.name(), "Mine")
        self.assertFalse(chat_names.name_new_chat(self.chat))

    def test_a_typed_name_is_replaced_when_asked(self):
        chat_store.rename_session(self.chat, "Mine")
        chat_names.suggest_name(self.chat)
        self.wait()
        self.assertEqual(self.name(), "Beach Photos")

    def test_the_latest_messages_decide(self):
        for number in range(4):
            chat_store.add_message(self.chat, "user", f"question {number}")
            chat_store.add_message(self.chat, "assistant", f"answer {number}")
        chat_names.suggest_name(self.chat)
        self.wait()
        prompt = self.model.prompts[0]
        self.assertNotIn("beach", prompt)
        self.assertNotIn("question 0", prompt)
        self.assertLess(prompt.index("question 1"), prompt.index("answer 3"))

    def test_a_greeting_waits_for_a_subject(self):
        self.model.reply = "-"
        chat_names.name_new_chat(self.chat)
        self.wait()
        self.assertEqual(self.name(), "find my {beach} photos")
        self.assertTrue(chat_names.name_new_chat(self.chat))
        self.wait()

    def test_a_failure_is_only_shown_when_asked(self):
        self.model.reply = RuntimeError("503")
        chat_names.name_new_chat(self.chat)
        self.wait()
        self.assertIsNone(chat_names.take_error(self.chat))
        chat_names.suggest_name(self.chat)
        self.wait()
        self.assertIn("couldn't name", chat_names.take_error(self.chat))
        self.assertIsNone(chat_names.take_error(self.chat))

    def test_a_name_typed_before_the_first_message_is_kept(self):
        chat = chat_store.create_session("New Chat")
        chat_store.rename_session(chat, "New Chat")
        chat_store.add_message(chat, "user", "hello there")
        self.assertEqual(chat_store.get_session(chat)["title"], "New Chat")

    def test_renaming_does_not_move_the_chat(self):
        before = chat_store.get_session(self.chat)["updated_at"]
        chat_store.rename_session(self.chat, "Mine")
        self.assertEqual(chat_store.get_session(self.chat)["updated_at"], before)

    def test_older_databases_are_updated(self):
        with database.db.cursor() as cur:
            cur.execute("ALTER TABLE chat_sessions DROP COLUMN named_by")
        database._initialize_schema()
        self.assertFalse(chat_store.is_named(self.chat))
        self.assertEqual(self.name(), "find my {beach} photos")

    def test_replies_are_cleaned(self):
        for reply, name in (
            ('"Beach Photos."', "Beach Photos"),
            ("**Title: Beach Photos**", "Beach Photos"),
            ("<think>Hmm\nwell</think>\n\n# Beach  Photos\nMore", "Beach Photos"),
            ("<think>cut off", ""),
            ("समुद्र की तस्वीरें", "समुद्र की तस्वीरें"),
            ("-", ""),
            ("", ""),
        ):
            with self.subTest(reply):
                self.assertEqual(chat_names.clean_name(reply), name)
        self.assertEqual(len(chat_names.clean_name("word " * 50)), chat_names.MAX_NAME)


if __name__ == "__main__":
    unittest.main()

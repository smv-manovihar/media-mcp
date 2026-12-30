import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import streamlit as st

from components import chat, sidebar
from components.chat import _format_llm_error
from utils import chat_store, database


class FailedAnswerTest(unittest.TestCase):
    def setUp(self):
        base = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, base, ignore_errors=True)
        db = database.SQLiteDB(str(base / "chats.sqlite"))
        self.addCleanup(db.close_thread_conn)
        patch = mock.patch.object(database, "db", db)
        patch.start()
        self.addCleanup(patch.stop)
        database._initialize_schema()
        self.chat = chat_store.create_session("Test")

    def failed(self):
        return [(m["content"][:12], m["failed"]) for m in chat_store.get_session_messages(self.chat)]

    def test_a_failed_answer_is_remembered_and_can_be_deleted(self):
        chat_store.add_message(self.chat, "user", "Hi")
        answer = chat_store.add_message(self.chat, "assistant", "Overloaded")
        chat_store.mark_failed(answer)
        self.assertEqual(self.failed(), [("Hi", False), ("Overloaded", True)])
        chat_store.delete_message(answer)
        self.assertEqual(self.failed(), [("Hi", False)])

    def test_older_databases_are_updated(self):
        for role, text in (
            ("user", "Model request failed (what does it mean?"),
            ("assistant", "Model request failed (GoogleAPIError): 503 UNAVAILABLE."),
            ("assistant", "A normal answer"),
        ):
            chat_store.add_message(self.chat, role, text)
        with database.db.cursor() as cur:
            cur.execute("ALTER TABLE chat_messages DROP COLUMN failed")
        database._initialize_schema()
        self.assertEqual([failed for _, failed in self.failed()], [False, True, False])

    def test_an_overloaded_model_is_explained(self):
        error = RuntimeError("503 UNAVAILABLE. {'error': {'code': 503}}")
        self.assertIn("overloaded right now", _format_llm_error(error))
        self.assertIn("bad key", _format_llm_error(RuntimeError("bad key")))


class OpenChatTest(unittest.TestCase):
    """Which chat is open after a click, a reload or a change in another tab."""

    def setUp(self):
        base = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, base, ignore_errors=True)
        db = database.SQLiteDB(str(base / "chats.sqlite"))
        self.addCleanup(db.close_thread_conn)
        self.address = {}
        self.state = type("State", (dict,), {"__getattr__": dict.__getitem__, "__setattr__": dict.__setitem__})()
        for target, name, value in (
            (database, "db", db),
            (st, "session_state", self.state),
            (st, "query_params", self.address),
        ):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        database._initialize_schema()
        self.old = chat_store.create_session("Old")
        chat_store.add_message(self.old, "user", "Hi")

    def reload(self):
        self.state.clear()
        chat.choose_chat()

    def click(self, kind, chat_id, **more):
        sidebar._on_chat_action({"type": kind, "id": chat_id, **more})
        chat.choose_chat()

    def test_opening_the_app_starts_a_new_chat(self):
        self.reload()
        self.assertNotEqual(self.state.active_session_id, self.old)
        self.assertEqual(self.state.messages, [])
        self.assertEqual(self.address["s"], self.state.active_session_id)

    def test_reloading_stays_in_the_chat(self):
        self.address["s"] = self.old
        self.reload()
        self.assertEqual((self.state.active_session_id, len(self.state.messages)), (self.old, 1))
        sidebar._new_chat()
        new = self.state.active_session_id
        self.assertNotEqual(new, self.old)
        self.reload()
        self.assertEqual((self.state.active_session_id, self.state.messages), (new, []))
        sidebar._new_chat()  # Already in one.
        self.assertEqual(self.state.active_session_id, new)

    def test_only_old_empty_chats_are_removed(self):
        other_tab, forgotten = chat_store.create_session("A"), chat_store.create_session("B")
        with database.db.cursor() as cur:
            cur.execute("UPDATE chat_sessions SET created_at = '2020' WHERE id IN (?, ?)", (forgotten, self.old))
        self.reload()
        self.assertTrue(chat_store.get_session(other_tab))
        self.assertTrue(chat_store.get_session(self.old))
        self.assertIsNone(chat_store.get_session(forgotten))

    def test_clicks_in_the_list(self):
        self.reload()
        second = chat_store.create_session("Second")
        chat_store.add_message(second, "user", "Hello")
        self.click("open", second)
        self.assertEqual((self.state.messages[0]["content"], self.address["s"]), ("Hello", second))
        self.click("rename", self.old, name="  My   *chat* ")
        self.assertEqual(chat_store.get_session(self.old)["title"], "My *chat*")
        self.click("rename", self.old, name=" ")
        self.assertEqual(chat_store.get_session(self.old)["title"], "My *chat*")
        self.click("delete", second)
        self.assertEqual(self.state.messages, [])
        self.assertNotIn(self.state.active_session_id, (self.old, second))
        self.click("open", second)  # Gone, so nothing changes.
        self.assertEqual(self.state.messages, [])

    def test_a_chat_deleted_in_another_tab(self):
        gone = chat_store.create_session("Gone")
        self.address["s"] = gone
        chat.choose_chat()
        chat_store.delete_session(gone)
        chat.choose_chat()
        self.assertNotIn(self.state.active_session_id, (gone, self.old))
        self.assertEqual((self.state.messages, self.address["s"]), ([], self.state.active_session_id))


if __name__ == "__main__":
    unittest.main()

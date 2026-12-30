"""The chat shows which messages were summed up, and what the model gets instead."""
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from streamlit.testing.v1 import AppTest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from utils import chat_store, database


def page(chat_id):
    import streamlit as st
    from components.chat import display_chat_history
    from utils import chat_store

    st.session_state.active_session_id = chat_id
    st.session_state.messages = chat_store.get_session_messages(chat_id)
    display_chat_history()


class SummaryShownTest(unittest.TestCase):
    def setUp(self):
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        db = database.SQLiteDB(str(folder / "chats.sqlite"))
        self.addCleanup(db.close_thread_conn)
        patch = mock.patch.object(database, "db", db)
        patch.start()
        self.addCleanup(patch.stop)
        database._initialize_schema()
        self.chat = chat_store.create_session("Test")
        self.ids = [
            chat_store.add_message(self.chat, "assistant" if n % 2 else "user", f"Message {n}") for n in range(6)
        ]

    def markers(self):
        """Message number -> the label and text of the summary in it."""
        app = AppTest.from_function(page, args=(self.chat,), default_timeout=60).run()
        self.assertFalse(app.exception)
        self.assertEqual(len(app.chat_message), 6)
        return {
            number: (box.label, box.markdown[0].value)
            for number, message in enumerate(app.chat_message)
            for box in message.expander
        }

    def test_it_is_in_the_last_message_that_was_summed_up(self):
        self.assertEqual(self.markers(), {})
        chat_store.set_summary(self.chat, "The user likes foxes.", self.ids[3])
        ((number, (label, text)),) = self.markers().items()
        self.assertEqual((number, text), (3, "The user likes foxes."))
        self.assertIn("4 messages", label)


if __name__ == "__main__":
    unittest.main()

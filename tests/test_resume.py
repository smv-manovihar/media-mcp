import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from langchain.agents import create_agent
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, AIMessageChunk, ToolMessage
from langchain_core.outputs import ChatGenerationChunk
from streamlit.testing.v1 import AppTest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from client.resume import Steps, load_steps, save_steps
from utils import chat_store, database


def call(number):
    return {"name": "note", "args": {"text": f"line {number}"}, "id": f"id{number}"}


class Model(GenericFakeChatModel):
    """Gives its answers in turn, or fails, and keeps what it was sent."""

    sent: list = []

    def bind_tools(self, tools, **_):
        return self

    def _stream(self, messages, *args, **kwargs):
        self.sent.append(messages)
        answer = next(self.messages)
        calls = [{**c, "args": json.dumps(c["args"]), "index": i} for i, c in enumerate(answer.tool_calls)]
        yield ChatGenerationChunk(message=AIMessageChunk(answer.content, tool_call_chunks=calls))


def answers(*wanted):
    for answer in wanted:
        if isinstance(answer, Exception):
            raise answer
        yield answer


def page(agents):
    import streamlit as st
    from components import chat

    chat.name_new_chat = lambda _: False
    chat.choose_chat()
    welcome, place = st.empty(), st.container()
    with place:
        spot = chat.display_chat_history()
    chat.handle_user_input(agents[0], welcome, place, spot)


class ResumeTest(unittest.TestCase):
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
        chat_store.add_message(self.chat, "user", "Write two lines")
        self.written, self.agents, self.models = [], [None], []

    def model(self, *wanted):
        def note(text: str) -> str:
            """Write a line."""
            self.written.append(text)
            return f"wrote {text}"

        # An error ends a generator, so each request after one needs a new model.
        self.models.append(Model(messages=answers(*wanted), sent=[]))
        self.agents[0] = create_agent(self.models[-1], [note])

    def open(self):
        app = AppTest.from_function(page, args=(self.agents,), default_timeout=30)
        app.query_params["s"] = self.chat
        return app.run()

    def press(self, app, key="retry_answer"):
        app.button(key=key).click().run()
        self.assertFalse(app.exception)
        return app

    def last(self):
        return chat_store.get_session_messages(self.chat)[-1]

    def test_it_goes_on_after_the_steps_that_are_done(self):
        overloaded = RuntimeError("503 overloaded")
        self.model(AIMessage("First", tool_calls=[call(1)]), overloaded)
        self.press(self.open())
        self.assertTrue(self.last()["failed"])

        self.model(AIMessage("Second", tool_calls=[call(2)]), overloaded)
        self.press(self.open())  # Also after closing the page.
        self.model(AIMessage("Both are written"))
        app = self.press(self.open())

        self.assertEqual(self.written, ["line 1", "line 2"])
        steps = [(m.type, m.content) for m in self.models[-1].sent[0]][2:]
        self.assertEqual(steps, [("ai", "First"), ("tool", "wrote line 1"), ("ai", "Second"), ("tool", "wrote line 2")])
        answer = self.last()
        self.assertEqual((answer["content"], answer["failed"], len(answer["tool_calls"])), ("Both are written", False, 2))
        self.assertEqual(len(chat_store.get_session_messages(self.chat)), 2)  # The errors are gone.
        self.assertEqual(len(app.button), 0)

    def test_starting_over(self):
        self.model(AIMessage("First", tool_calls=[call(1)]), RuntimeError("503 overloaded"))
        app = self.press(self.open())
        self.model(AIMessage("Hello"))
        self.press(app, "retry_from_start")
        self.assertEqual(len(self.models[-1].sent[0]), 2)
        self.assertEqual((self.last()["content"], self.last()["tool_calls"] or []), ("Hello", []))

    def test_a_failure_without_steps_only_offers_retry(self):
        self.model(RuntimeError("503 overloaded"))
        app = self.press(self.open())
        self.assertEqual([button.key for button in app.button], ["retry_answer"])


class StepsTest(unittest.TestCase):
    def test_tools_that_were_cut_off(self):
        asked = {"event": "on_chat_model_end", "data": {"output": AIMessage("", tool_calls=[call(1), call(2)])}}
        steps = Steps(2, [])
        steps.follow(asked)
        self.assertEqual(["wasn't run" in m.content for m in steps.finished()[1:]], [True, True])
        steps.follow({"event": "on_tool_start"})
        steps.follow({"event": "on_tool_end", "data": {"output": ToolMessage("done", tool_call_id="id1")}})
        first, second = steps.finished()[1:]
        self.assertEqual(first.content, "done")
        self.assertIn("may or may not have worked", second.content)

    def test_another_model_gets_no_extras(self):
        saved = save_steps([
            AIMessage([{"type": "text", "text": "Hm"}], tool_calls=[call(1)], additional_kwargs={"signature": "x"}),
            ToolMessage("done", tool_call_id="id1", artifact={"big": "copy"}),
        ])
        same, other = load_steps(saved, True)[0], load_steps(saved, False)[0]
        self.assertEqual(same.additional_kwargs, {"signature": "x"})
        self.assertEqual((other.additional_kwargs, other.content, other.tool_calls), ({}, "Hm", same.tool_calls))
        self.assertNotIn("big", saved)
        self.assertEqual(load_steps("broken", True), [])


if __name__ == "__main__":
    unittest.main()

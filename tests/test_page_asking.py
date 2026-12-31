"""The Streamlit app makes changes right away. Before deleting, the assistant asks in the chat."""
import asyncio
import sys
import unittest
from contextlib import aclosing
from pathlib import Path
from typing import Any, Dict, List
from unittest import mock

from langchain.agents import create_agent
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.tools import tool
from streamlit.testing.v1 import AppTest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from client import always, prompts, runner
from client.asking import AskFirst, Allowed, PageAsking, ask_user
from client.direct_images import ChatContext
from client.runner import Run
from components import chat as chat_page
from config.settings import Config
from servers import access, files
from tests.test_permissions import Folders
from tests.test_runner import Model
from utils import chat_store, database


@tool("delete")
def delete(path: str, recursive: bool = False) -> str:
    """Delete."""
    return str(files.delete(path, recursive))


@tool("move")
def move(src: str, dest: str) -> str:
    """Move."""
    return str(files.move(src, dest))


@tool("write_file")
def write_file(path: str, content: str, overwrite: bool = False) -> str:
    """Write."""
    return str(files.write_file(path, content, overwrite=overwrite))


@tool("list_directory")
def list_directory(path: str) -> str:
    """List."""
    return str(files.list_directory(path))


TOOLS = [delete, move, write_file, list_directory, ask_user]


def call(number, name, **args):
    return AIMessage("", tool_calls=[{"name": name, "args": args, "id": f"call {number}"}])


def calls(*several):
    return AIMessage("", tool_calls=[call_.tool_calls[0] for call_ in several])


class Watched(Model):
    seen: List[Any] = []
    offered: List[str] = []

    def bind_tools(self, tools, **kwargs):
        self.offered.extend(getattr(t, "name", "") for t in tools)
        return super().bind_tools(tools, **kwargs)

    def _stream(self, messages, *args, **kwargs):
        self.seen.append(messages)
        return super()._stream(messages, *args, **kwargs)


class PageFolders(Folders):
    def setUp(self):
        super().setUp()
        self.config = Config()
        hub = mock.Mock(
            tools=lambda: [], status=lambda _: None, only_looks=lambda name: name == "list_directory",
            is_builtin=lambda _: True,
        )
        for patch in (
            mock.patch.object(always, "load_config", lambda: self.config),
            mock.patch("client.agent.get_hub", lambda: hub),
            mock.patch.object(runner, "get_hub", lambda: hub),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        self.chat = chat_store.create_session("Test")
        chat_store.add_message(self.chat, "user", "Do it")
        self.a, self.b = self.make("a.txt", "b.txt")

    def agent(self, *answers):
        self.model = Watched(messages=iter(answers))
        return create_agent(self.model, TOOLS, middleware=[AskFirst()], context_schema=ChatContext)


class PageAskingTest(PageFolders):
    def answer(self, *answers, mode=""):
        messages = chat_store.get_session_messages(self.chat)[:1]
        run = Run(self.agent(*answers), self.chat, messages, asking=PageAsking("answer", "message", Allowed(mode=mode)))

        async def go():
            with access.answering("answer"):
                async with aclosing(run.events()) as events:
                    async for _ in events:
                        pass

        asyncio.run(asyncio.wait_for(go(), 30))
        return run

    def told(self):
        return [m.text for m in self.model.seen[-1] if isinstance(m, ToolMessage)]

    def test_changes_are_made_right_away(self):
        folder = self.make("Goa/")[0]
        both = calls(call(1, "move", src=self.a, dest=folder), call(2, "write_file", path=self.b, content="new", overwrite=True))
        run = self.answer(both, AIMessage("Done"))
        self.assertFalse(run.message["failed"])
        self.assertTrue((Path(folder) / "a.txt").exists())
        self.assertEqual(Path(self.b).read_text(), "new")
        self.assertNotIn("ask_user", self.model.offered)

    def test_a_delete_that_the_user_agreed_to_in_the_chat_runs(self):
        run = self.answer(call(1, "delete", path=self.a), AIMessage("Done"))
        self.assertFalse(run.message["failed"])
        self.assertEqual(sorted(self.files()), ["b.txt"])

    def test_a_chat_that_changes_nothing_keeps_to_that(self):
        for mode, words in (("look", "only look"), ("deny", "allowed before")):
            with self.subTest(mode):
                self.answer(call(1, "delete", path=self.a), AIMessage("No"), mode=mode)
                self.assertIn(words, self.told()[0])
                self.assertEqual(sorted(self.files()), ["a.txt", "b.txt"])

    def test_without_a_page_nothing_is_changed(self):
        messages = chat_store.get_session_messages(self.chat)[:1]
        agent = self.agent(call(1, "delete", path=self.a), call(2, "list_directory", path=str(self.base)), AIMessage("No"))

        async def go():
            async with aclosing(Run(agent, None, messages).events()) as events:
                async for _ in events:
                    pass

        asyncio.run(go())
        self.assertEqual(sorted(self.files()), ["a.txt", "b.txt"])
        self.assertIn("nobody who can say yes", self.told()[0])
        self.assertIn("a.txt", self.told()[1])

    def test_the_assistant_is_told_to_ask_before_deleting(self):
        said = prompts.build_system_prompt()
        self.assertIn("Never delete right away", said)
        self.assertNotIn("The app shows the user what a tool is about to", said)
        self.assertNotIn("Never delete right away", prompts.build_system_prompt(asks=True))  # That page asks itself.


def page():
    import streamlit as st

    from components import chat

    chat.choose_chat()
    with st.container():
        retry_spot = chat.display_chat_history() if st.session_state.messages else None
    chat.handle_user_input(st.session_state.agent, st.empty(), st.container(), retry_spot)


class StreamlitTest(PageFolders):
    """The real page functions, with a pretend model."""

    def setUp(self):
        super().setUp()
        for patch in (
            mock.patch.object(chat_page, "name_new_chat", lambda _: False),
            mock.patch.object(chat_page, "read_session_param", lambda: self.chat),
            mock.patch.object(chat_page, "sync_session_url", lambda _: None),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        with database.db.cursor() as cur:
            cur.execute("DELETE FROM chat_messages")

    def open(self, *answers):
        app = AppTest.from_function(page, default_timeout=60)
        app.session_state["agent"] = self.agent(*answers)
        app.run()
        app.chat_input[0].set_value("Delete a.txt").run()
        self.assertFalse(app.exception)
        return app

    def keys(self, app):
        return [button.key for button in app.button]

    def test_no_buttons_are_in_the_way(self):
        app = self.open(call(1, "delete", path=self.a), AIMessage("Done"))
        self.assertEqual(sorted(self.files()), ["b.txt"])
        self.assertEqual([key for key in self.keys(app) if key and "change" in key], [])
        self.assertEqual(chat_store.get_session_messages(self.chat)[-1]["content"], "Done")


if __name__ == "__main__":
    unittest.main()
